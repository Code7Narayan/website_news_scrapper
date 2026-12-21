'use strict';

const config = require('./config');
const logger = require('./logger');
const { checkRobots } = require('./robots');
const { validateArticle } = require('./extractors/common');
const businessStandard = require('./extractors/businessStandard');
const moneycontrol = require('./extractors/moneycontrol');

const EXTRACTORS = {
  'business-standard': businessStandard,
  moneycontrol,
};

function resolvePublisher(publisherHint, url) {
  if (publisherHint && EXTRACTORS[publisherHint]) {
    return EXTRACTORS[publisherHint];
  }
  if (url) {
    try {
      const host = new URL(url).hostname.toLowerCase();
      if (host.includes('business-standard.com')) return businessStandard;
      if (host.includes('moneycontrol.com')) return moneycontrol;
    } catch (_) {}
  }
  return null;
}

function getAllCategories() {
  return {
    ...businessStandard.CATEGORIES,
    ...moneycontrol.CATEGORIES,
  };
}

function classifyError(err) {
  const errorType = err.errorType || 'network_error';
  const statusCode = err.statusCode || null;
  return {
    status: statusForError(errorType, statusCode),
    errorType,
    message: String(err.message || err).slice(0, 400),
    statusCode,
    transient: Boolean(err.transient),
  };
}

function statusForError(errorType, statusCode) {
  if (statusCode === 403 || statusCode === 401) return 'forbidden';
  if (errorType === 'access_denied' || errorType === 'robots_restricted') return 'blocked';
  if (errorType === 'timeout') return 'timeout';
  return 'error';
}

async function withRetries(fn, retryCount, label) {
  let lastErr;
  for (let attempt = 0; attempt <= retryCount; attempt += 1) {
    try {
      return await fn(attempt);
    } catch (err) {
      lastErr = err;
      const shouldRetry = Boolean(err.transient) && attempt < retryCount;
      if (!shouldRetry) throw err;
      const backoffMs = Math.min(8000, 1000 * Math.pow(2, attempt));
      logger.warn(`Retrying ${label} after transient failure`, {
        attempt: attempt + 1,
        maxRetries: retryCount,
        backoffMs,
        errorType: err.errorType,
        error: err.message,
      });
      await new Promise((resolve) => setTimeout(resolve, backoffMs));
    }
  }
  throw lastErr;
}

class ScraperOrchestrator {
  constructor(browserManager) {
    this.browserManager = browserManager;
  }

  async discoverListing(params) {
    const extractor = resolvePublisher(params.publisher, params.url);
    if (!extractor) {
      return {
        ok: false,
        status: 'blocked',
        errorType: 'invalid_article',
        error: 'Unsupported publisher (only business-standard and moneycontrol are supported)',
        links: [],
      };
    }

    const targetUrl = params.url || (extractor.CATEGORIES[params.categoryId] && extractor.CATEGORIES[params.categoryId].url);
    if (!targetUrl) {
      return {
        ok: false,
        errorType: 'invalid_article',
        error: 'Missing listing URL or valid categoryId',
        links: [],
      };
    }

    const robots = await checkRobots(targetUrl);
    if (!robots.allowed) {
      const errorType = robots.errorType || 'robots_restricted';
      return {
        ok: false,
        status: robots.status || statusForError(errorType, robots.statusCode || null),
        errorType,
        error: robots.reason,
        statusCode: robots.statusCode || null,
        transient: Boolean(robots.transient),
        links: [],
      };
    }

    const retryCount = params.retryCount !== undefined ? Number(params.retryCount) : config.retryCount;
    const maxArticles = params.maxArticles !== undefined ? Number(params.maxArticles) : config.maxArticles;

    try {
      const page = await withRetries(
        () =>
          this.browserManager.fetchPage(targetUrl, {
            navigationTimeoutMs: params.navigationTimeoutMs,
            extractionTimeoutMs: params.extractionTimeoutMs,
            browserMode: params.browserMode,
            waitForSelector: extractor.WAIT_FOR_LISTING_SELECTOR,
            crawlDelayMs: robots.crawlDelayMs || 0,
          }),
        retryCount,
        `discover:${targetUrl}`
      );

      const links = extractor.extractListing(page.html, page.url);
      if (!links || links.length === 0) {
        return {
          ok: false,
          errorType: 'selector_error',
          error: 'No valid article links discovered on listing page',
          links: [],
        };
      }

      return {
        ok: true,
        status: 'success',
        publisher: extractor.PUBLISHER,
        url: page.url,
        totalFound: links.length,
        links: links.slice(0, Math.max(1, maxArticles)),
      };
    } catch (err) {
      const info = classifyError(err);
      return {
        ok: false,
        status: info.status,
        publisher: extractor.PUBLISHER,
        url: targetUrl,
        errorType: info.errorType,
        error: info.message,
        statusCode: info.statusCode,
        transient: info.transient,
        links: [],
      };
    }
  }

  async scrapeArticle(params) {
    const extractor = resolvePublisher(params.publisher, params.url);
    if (!extractor) {
      return {
        ok: false,
        errorType: 'invalid_article',
        error: 'Unsupported publisher (only business-standard and moneycontrol are supported)',
        article: null,
      };
    }
    if (!params.url) {
      return {
        ok: false,
        errorType: 'invalid_article',
        error: 'Missing article URL',
        article: null,
      };
    }
    if (!extractor.isValidArticleUrl(params.url)) {
      return {
        ok: false,
        errorType: 'invalid_article',
        error: `URL does not match ${extractor.PUBLISHER} article pattern`,
        article: null,
      };
    }

    const robots = await checkRobots(params.url);
    if (!robots.allowed) {
      const errorType = robots.errorType || 'robots_restricted';
      return {
        ok: false,
        status: robots.status || statusForError(errorType, robots.statusCode || null),
        errorType,
        error: robots.reason,
        statusCode: robots.statusCode || null,
        transient: Boolean(robots.transient),
        article: null,
      };
    }

    const retryCount = params.retryCount !== undefined ? Number(params.retryCount) : config.retryCount;
    const minChars = params.minChars !== undefined ? Number(params.minChars) : 300;

    try {
      const page = await withRetries(
        () =>
          this.browserManager.fetchPage(params.url, {
            navigationTimeoutMs: params.navigationTimeoutMs,
            extractionTimeoutMs: params.extractionTimeoutMs,
            browserMode: params.browserMode,
            waitForSelector: extractor.WAIT_FOR_ARTICLE_SELECTOR,
            crawlDelayMs: robots.crawlDelayMs || 0,
          }),
        retryCount,
        `article:${params.url}`
      );

      const article = extractor.extractArticle(page.html, page.url);
      if (article.access && article.access.status === 'blocked') {
        return {
          ok: false,
          status: 'forbidden',
          errorType: 'access_denied',
          error: article.access.reason,
          statusCode: 403,
          transient: false,
          article,
        };
      }

      if (article.access && article.access.status !== 'free') {
        // Return the partial/paywalled metadata so Python pipeline can record S.RESTRICTED cleanly
        return {
          ok: true,
          status: 'blocked',
          restricted: true,
          article,
        };
      }

      const problem = validateArticle(article, minChars);
      if (problem) {
        return {
          ok: false,
          status: 'error',
          errorType: problem.errorType,
          error: problem.reason,
          transient: false,
          article,
        };
      }

      return {
        ok: true,
        status: 'success',
        restricted: false,
        article,
      };
    } catch (err) {
      const info = classifyError(err);
      return {
        ok: false,
        status: info.status,
        publisher: extractor.PUBLISHER,
        url: params.url,
        errorType: info.errorType,
        error: info.message,
        statusCode: info.statusCode,
        transient: info.transient,
        article: null,
      };
    }
  }

  async scrapeSource(params) {
    const startedAt = Date.now();
    const discovery = await this.discoverListing(params);
    const stats = {
      discovered: discovery.totalFound || 0,
      attempted: 0,
      extracted: 0,
      restricted: 0,
      duplicates: 0,
      failed: 0,
      errorsByType: {},
    };

    if (!discovery.ok) {
      stats.errorsByType[discovery.errorType] = 1;
      return {
        ok: false,
        publisher: discovery.publisher || params.publisher || '',
        url: discovery.url || params.url || '',
        errorType: discovery.errorType,
        error: discovery.error,
        statusCode: discovery.statusCode || null,
        transient: Boolean(discovery.transient),
        durationMs: Date.now() - startedAt,
        stats,
        articles: [],
        failures: [],
      };
    }

    const seenUrls = new Set();
    const seenFingerprints = new Set();
    const articles = [];
    const failures = [];

    for (const link of discovery.links) {
      if (seenUrls.has(link.url)) {
        stats.duplicates += 1;
        continue;
      }
      seenUrls.add(link.url);
      stats.attempted += 1;

      const res = await this.scrapeArticle({
        ...params,
        publisher: discovery.publisher,
        url: link.url,
      });

      if (!res.ok) {
        stats.failed += 1;
        stats.errorsByType[res.errorType] = (stats.errorsByType[res.errorType] || 0) + 1;
        failures.push({
          url: link.url,
          title: link.title || '',
          errorType: res.errorType,
          error: res.error,
          statusCode: res.statusCode || null,
        });
        continue;
      }

      const art = res.article;
      if (art.fingerprint && seenFingerprints.has(art.fingerprint)) {
        stats.duplicates += 1;
        continue;
      }
      if (art.fingerprint) {
        seenFingerprints.add(art.fingerprint);
      }

      if (res.restricted) {
        stats.restricted += 1;
      } else {
        stats.extracted += 1;
      }
      articles.push(art);
    }

    return {
      ok: true,
      publisher: discovery.publisher,
      url: discovery.url,
      durationMs: Date.now() - startedAt,
      stats,
      articles,
      failures,
    };
  }
}

module.exports = {
  ScraperOrchestrator,
  resolvePublisher,
  getAllCategories,
};
