'use strict';

const { chromium } = require('playwright');
const dns = require('dns').promises;
const net = require('net');
const config = require('./config');
const logger = require('./logger');

const DIAG_HEADERS = [
  'server',
  'cf-ray',
  'cf-mitigated',
  'x-cache',
  'x-akamai-request-id',
  'x-sucuri-id',
  'via',
  'retry-after',
  'content-type',
  'location',
  'www-authenticate',
];

function extractDiagHeaders(headers) {
  const out = {};
  for (const name of DIAG_HEADERS) {
    if (headers && headers[name]) {
      out[name] = String(headers[name]).slice(0, 200);
    }
  }
  return out;
}

const CHROMIUM_ARGS = [
  '--no-sandbox',
  '--disable-setuid-sandbox',
  '--disable-dev-shm-usage',
  '--disable-gpu',
  '--no-first-run',
  '--no-default-browser-check',
  '--disable-background-networking',
];

function isPrivateIp(ip) {
  if (net.isIPv4(ip)) {
    const parts = ip.split('.').map(Number);
    if (parts[0] === 10 || parts[0] === 127 || parts[0] === 0) return true;
    if (parts[0] === 169 && parts[1] === 254) return true;
    if (parts[0] === 172 && parts[1] >= 16 && parts[1] <= 31) return true;
    if (parts[0] === 192 && parts[1] === 168) return true;
    if (parts[0] >= 224) return true;
    return false;
  }
  if (net.isIPv6(ip)) {
    const norm = ip.toLowerCase();
    return norm === '::1' || norm.startsWith('fc') || norm.startsWith('fd') || norm.startsWith('fe80');
  }
  return true;
}

async function assertPublicUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch (_) {
    const err = new Error(`Invalid URL: ${String(rawUrl).slice(0, 200)}`);
    err.errorType = 'invalid_article';
    throw err;
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    const err = new Error(`Unsupported URL scheme: ${parsed.protocol}`);
    err.errorType = 'invalid_article';
    throw err;
  }
  if (config.allowPrivateHosts) return;

  if (net.isIP(parsed.hostname)) {
    if (isPrivateIp(parsed.hostname)) {
      const err = new Error(`Blocked non-public IP: ${parsed.hostname}`);
      err.errorType = 'access_denied';
      throw err;
    }
    return;
  }

  let records;
  try {
    records = await dns.lookup(parsed.hostname, { all: true });
  } catch (dnsErr) {
    const err = new Error(`DNS lookup failed for ${parsed.hostname}: ${dnsErr.message}`);
    err.errorType = 'network_error';
    err.transient = true;
    throw err;
  }
  for (const rec of records) {
    if (isPrivateIp(rec.address)) {
      const err = new Error(`Blocked non-public address for ${parsed.hostname}`);
      err.errorType = 'access_denied';
      throw err;
    }
  }
}

class BrowserManager {
  constructor() {
    this.browser = null;
    this.launchPromise = null;
    this.currentMode = config.browserMode;
    this.launchCount = 0;
    this.crashCount = 0;
    this.lastError = null;
    this.shuttingDown = false;
    this.lastHitByHost = new Map();
  }

  async throttle(hostname, extraDelayMs = 0) {
    const delay = Math.max(config.requestDelayMs, extraDelayMs);
    if (delay <= 0) return;
    const prev = this.lastHitByHost.get(hostname) || 0;
    const waitMs = prev + delay - Date.now();
    if (waitMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, waitMs));
    }
    this.lastHitByHost.set(hostname, Date.now());
  }

  async ensureBrowser(browserMode) {
    const wantedMode = browserMode === 'headed' ? 'headed' : 'headless';
    if (this.browser && this.browser.isConnected() && this.currentMode === wantedMode) {
      return this.browser;
    }
    if (this.browser && this.currentMode !== wantedMode) {
      await this.closeBrowser();
    }
    if (this.launchPromise) {
      return this.launchPromise;
    }

    this.launchPromise = (async () => {
      const launchOptions = {
        headless: wantedMode !== 'headed',
        args: CHROMIUM_ARGS,
      };
      if (config.executablePath) {
        launchOptions.executablePath = config.executablePath;
      }

      logger.info('Launching Chromium browser', { mode: wantedMode });
      let browser;
      try {
        browser = await chromium.launch(launchOptions);
      } catch (launchErr) {
        if (!config.executablePath && /Executable doesn't exist/i.test(launchErr.message)) {
          let launched = false;
          for (const channel of ['chrome', 'msedge']) {
            try {
              logger.warn(`Playwright Chromium binary missing; falling back to system ${channel}`);
              browser = await chromium.launch({ ...launchOptions, channel });
              launched = true;
              break;
            } catch (_) {}
          }
          if (!launched) throw launchErr;
        } else {
          throw launchErr;
        }
      }
      this.browser = browser;
      this.currentMode = wantedMode;
      this.launchCount += 1;
      this.lastError = null;

      browser.on('disconnected', () => {
        if (!this.shuttingDown && this.browser === browser) {
          this.crashCount += 1;
          this.lastError = 'Browser disconnected unexpectedly';
          logger.warn('Chromium browser disconnected unexpectedly; will relaunch on next request', {
            crashCount: this.crashCount,
          });
          this.browser = null;
        }
      });

      return browser;
    })();

    try {
      return await this.launchPromise;
    } catch (err) {
      this.lastError = err.message;
      const wrapped = new Error(`Browser launch failed: ${err.message}`);
      wrapped.errorType = 'browser_error';
      wrapped.transient = true;
      throw wrapped;
    } finally {
      this.launchPromise = null;
    }
  }

  async restart(browserMode) {
    logger.info('Restarting Chromium browser gracefully');
    await this.closeBrowser();
    return this.ensureBrowser(browserMode || this.currentMode);
  }

  async fetchPage(url, options = {}) {
    await assertPublicUrl(url);

    const navigationTimeoutMs = options.navigationTimeoutMs || config.navigationTimeoutMs;
    const extractionTimeoutMs = options.extractionTimeoutMs || config.extractionTimeoutMs;
    const browserMode = options.browserMode || config.browserMode;
    const waitForSelector = options.waitForSelector || null;
    const hostname = new URL(url).hostname;

    await this.throttle(hostname, options.crawlDelayMs || 0);

    const browser = await this.ensureBrowser(browserMode);
    let context = null;
    try {
      const contextOptions = {
        locale: 'en-IN',
        timezoneId: 'Asia/Kolkata',
        viewport: { width: 1366, height: 768 },
      };
      if (config.userAgent) {
        contextOptions.userAgent = config.userAgent;
      }
      context = await browser.newContext(contextOptions);

      await context.route('**/*', async (route) => {
        const req = route.request();
        const type = req.resourceType();
        if (type === 'image' || type === 'media' || type === 'font') {
          return route.abort();
        }
        try {
          await assertPublicUrl(req.url());
        } catch (_) {
          return route.abort();
        }
        return route.continue();
      });

      const page = await context.newPage();
      page.setDefaultNavigationTimeout(navigationTimeoutMs);
      page.setDefaultTimeout(extractionTimeoutMs);

      const response = await page.goto(url, {
        waitUntil: 'domcontentloaded',
        timeout: navigationTimeoutMs,
      });

      const status = response ? response.status() : 0;
      const headers = response ? response.headers() : {};

      if (status >= 400) {
        const diagHeaders = extractDiagHeaders(headers);
        let bodySnippet = '';
        try {
          const rawText = await page.evaluate(() => (document.body ? document.body.innerText : '') || document.title || '');
          bodySnippet = String(rawText).replace(/\s+/g, ' ').trim().slice(0, 300);
        } catch (_) {}
        logger.warn('HTTP error in browser navigation', {
          status,
          requestedUrl: url.slice(0, 240),
          finalUrl: (page.url() || url).slice(0, 240),
          headers: diagHeaders,
          bodySnippet,
        });
      }

      if (status === 401 || status === 402 || status === 403 || status === 451) {
        const err = new Error(`HTTP ${status} access denied by ${hostname}`);
        err.errorType = 'access_denied';
        err.statusCode = status;
        err.transient = false;
        throw err;
      }
      if (status === 408 || status === 425 || status === 429 || status >= 500) {
        const err = new Error(`HTTP ${status} from ${hostname}`);
        err.errorType = 'network_error';
        err.statusCode = status;
        err.transient = true;
        throw err;
      }
      if (status >= 400) {
        const err = new Error(`HTTP ${status} from ${hostname}`);
        err.errorType = 'network_error';
        err.statusCode = status;
        err.transient = false;
        throw err;
      }

      if (waitForSelector) {
        try {
          await page.waitForSelector(waitForSelector, { timeout: Math.min(8000, extractionTimeoutMs) });
        } catch (_) {
          // Non-fatal: page may use fallback selectors or JSON-LD
        }
      }

      try {
        await page.waitForLoadState('networkidle', { timeout: Math.min(5000, extractionTimeoutMs) });
      } catch (_) {
        // Non-fatal: many news sites keep background analytics open
      }

      const html = await page.content();
      if (Buffer.byteLength(html, 'utf8') > config.maxPageBytes) {
        const err = new Error('Rendered page exceeded maximum byte size');
        err.errorType = 'invalid_article';
        throw err;
      }

      return {
        url: page.url() || url,
        status,
        headers,
        html,
      };
    } catch (err) {
      if (err.errorType) throw err;

      const msg = String(err.message || err);
      if (/timeout/i.test(msg)) {
        const wrapped = new Error(`Navigation/extraction timeout for ${url}: ${msg.split('\n')[0]}`);
        wrapped.errorType = 'timeout';
        wrapped.transient = true;
        throw wrapped;
      }
      if (/target closed|browser has been closed|crashed|connection/i.test(msg)) {
        this.lastError = msg.split('\n')[0];
        const wrapped = new Error(`Browser error on ${url}: ${this.lastError}`);
        wrapped.errorType = 'browser_error';
        wrapped.transient = true;
        // Proactively close broken browser so next call launches a fresh instance
        await this.closeBrowser();
        throw wrapped;
      }

      const wrapped = new Error(`Network/browser failure for ${url}: ${msg.split('\n')[0]}`);
      wrapped.errorType = 'network_error';
      wrapped.transient = true;
      throw wrapped;
    } finally {
      if (context) {
        await context.close().catch(() => {});
      }
    }
  }

  async closeBrowser() {
    if (this.browser) {
      try {
        await this.browser.close();
      } catch (_) {
        // Ignore close errors
      }
      this.browser = null;
    }
  }

  async shutdown() {
    this.shuttingDown = true;
    await this.closeBrowser();
  }

  health() {
    return {
      connected: Boolean(this.browser && this.browser.isConnected()),
      mode: this.currentMode,
      launchCount: this.launchCount,
      crashCount: this.crashCount,
      lastError: this.lastError,
    };
  }
}

module.exports = {
  BrowserManager,
  assertPublicUrl,
};
