'use strict';

const fs = require('fs');
const path = require('path');

const ROOT_DIR = path.resolve(__dirname, '..');
const SECRET_FILE = path.join(ROOT_DIR, '.scraper_secret');

function loadDotEnv() {
  const envPath = path.join(ROOT_DIR, '.env');
  if (!fs.existsSync(envPath)) return;
  const lines = fs.readFileSync(envPath, 'utf8').split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    const eq = line.indexOf('=');
    if (eq <= 0) continue;
    const key = line.slice(0, eq).trim();
    let val = line.slice(eq + 1).trim();
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
      val = val.slice(1, -1);
    }
    if (!(key in process.env)) {
      process.env[key] = val;
    }
  }
}

loadDotEnv();

function loadSecret() {
  if (process.env.SCRAPER_SERVICE_SECRET) {
    return process.env.SCRAPER_SERVICE_SECRET.trim();
  }
  try {
    if (fs.existsSync(SECRET_FILE)) {
      return fs.readFileSync(SECRET_FILE, 'utf8').trim();
    }
  } catch (_) {
    // Ignore unreadable secret file
  }
  return '';
}

function intEnv(name, fallback, min, max) {
  const parsed = Number.parseInt(process.env[name] || '', 10);
  if (Number.isNaN(parsed)) return fallback;
  return Math.max(min, Math.min(max, parsed));
}

function boolEnv(name, fallback) {
  const raw = process.env[name];
  if (raw === undefined || raw === '') return fallback;
  return !['false', '0', 'no', 'off'].includes(String(raw).trim().toLowerCase());
}

const config = {
  host: process.env.SCRAPER_SERVICE_HOST || '127.0.0.1',
  port: intEnv('SCRAPER_SERVICE_PORT', 3200, 1024, 65535),
  secret: loadSecret(),
  browserMode: (process.env.SCRAPER_BROWSER_MODE || 'headless').toLowerCase() === 'headed' ? 'headed' : 'headless',
  navigationTimeoutMs: intEnv('SCRAPER_NAVIGATION_TIMEOUT_MS', 30000, 5000, 120000),
  extractionTimeoutMs: intEnv('SCRAPER_EXTRACTION_TIMEOUT_MS', 20000, 5000, 120000),
  retryCount: intEnv('SCRAPER_RETRY_COUNT', 2, 0, 5),
  maxArticles: intEnv('SCRAPER_MAX_ARTICLES', 10, 1, 50),
  requestDelayMs: intEnv('SCRAPER_REQUEST_DELAY_MS', 2000, 0, 30000),
  maxPageBytes: intEnv('SCRAPER_MAX_PAGE_BYTES', 8 * 1024 * 1024, 1024 * 1024, 25 * 1024 * 1024),
  respectRobots: boolEnv('SCRAPER_RESPECT_ROBOTS', true),
  userAgent:
    process.env.SCRAPER_USER_AGENT ||
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
  robotsToken: process.env.SCRAPER_ROBOTS_TOKEN || 'NSEFlowBot',
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || '',
  allowPrivateHosts: boolEnv('SCRAPER_ALLOW_PRIVATE_HOSTS', false),
};

module.exports = config;
