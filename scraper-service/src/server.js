'use strict';

const express = require('express');
const config = require('./config');
const logger = require('./logger');
const { BrowserManager } = require('./browser');
const { ScraperOrchestrator, getAllCategories } = require('./scraper');

const startedAt = Date.now();
const browserManager = new BrowserManager();
const orchestrator = new ScraperOrchestrator(browserManager);

const app = express();
app.use(express.json({ limit: '2mb' }));

// Protect internal endpoints with X-Internal-Secret when configured
app.use((req, res, next) => {
  if (req.path === '/health') return next();
  if (config.secret && req.get('X-Internal-Secret') !== config.secret) {
    logger.warn('Rejected unauthorized internal request', { path: req.path, ip: req.ip });
    return res.status(401).json({ ok: false, status: 'forbidden', error: 'Unauthorized internal request' });
  }
  return next();
});

// Structured request/response logging for scrape and control endpoints
app.use((req, res, next) => {
  if (req.path === '/health') return next();
  const reqStarted = Date.now();
  const body = req.body || {};
  logger.info('Incoming request', {
    method: req.method,
    path: req.path,
    publisher: body.publisher || null,
    categoryId: body.categoryId || null,
    url: body.url ? String(body.url).slice(0, 200) : null,
  });

  const origJson = res.json.bind(res);
  res.json = (payload) => {
    const p = payload && typeof payload === 'object' ? payload : {};
    logger.info('Outgoing response', {
      method: req.method,
      path: req.path,
      httpStatus: res.statusCode,
      ok: Boolean(p.ok),
      status: p.status || (p.ok ? 'success' : 'error'),
      errorType: p.errorType || null,
      linksCount: Array.isArray(p.links) ? p.links.length : undefined,
      textLen: p.article && typeof p.article.text === 'string' ? p.article.text.length : undefined,
      durationMs: Date.now() - reqStarted,
    });
    return origJson(payload);
  };
  return next();
});

app.get('/health', (_req, res) => {
  res.json({
    ok: true,
    service: 'nse-publisher-scraper-service',
    uptimeSec: Math.round((Date.now() - startedAt) / 1000),
    publishers: ['business-standard', 'moneycontrol'],
    categories: Object.keys(getAllCategories()),
    browser: browserManager.health(),
    defaults: {
      browserMode: config.browserMode,
      navigationTimeoutMs: config.navigationTimeoutMs,
      extractionTimeoutMs: config.extractionTimeoutMs,
      retryCount: config.retryCount,
      maxArticles: config.maxArticles,
      respectRobots: config.respectRobots,
    },
  });
});

app.post('/scrape/discover', async (req, res) => {
  try {
    const result = await orchestrator.discoverListing(req.body || {});
    res.json(result);
  } catch (err) {
    logger.error('Unhandled error in /scrape/discover', { error: err.message });
    res.status(500).json({ ok: false, errorType: 'browser_error', error: err.message });
  }
});

app.post('/scrape/article', async (req, res) => {
  try {
    const result = await orchestrator.scrapeArticle(req.body || {});
    res.json(result);
  } catch (err) {
    logger.error('Unhandled error in /scrape/article', { error: err.message });
    res.status(500).json({ ok: false, errorType: 'browser_error', error: err.message });
  }
});

app.post('/scrape/source', async (req, res) => {
  try {
    const result = await orchestrator.scrapeSource(req.body || {});
    res.json(result);
  } catch (err) {
    logger.error('Unhandled error in /scrape/source', { error: err.message });
    res.status(500).json({ ok: false, errorType: 'browser_error', error: err.message });
  }
});

app.post('/browser/restart', async (req, res) => {
  try {
    await browserManager.restart((req.body && req.body.browserMode) || config.browserMode);
    res.json({ ok: true, browser: browserManager.health() });
  } catch (err) {
    logger.error('Browser restart failed', { error: err.message });
    res.status(500).json({ ok: false, error: err.message });
  }
});

const server = app.listen(config.port, config.host, () => {
  logger.info(`Publisher scraper service listening on http://${config.host}:${config.port}`);
});

async function handleShutdown(signal) {
  logger.info(`Received ${signal}, shutting down gracefully`);
  server.close(async () => {
    await browserManager.shutdown();
    process.exit(0);
  });
  setTimeout(async () => {
    await browserManager.shutdown();
    process.exit(0);
  }, 5000).unref();
}

process.on('SIGINT', () => handleShutdown('SIGINT'));
process.on('SIGTERM', () => handleShutdown('SIGTERM'));
