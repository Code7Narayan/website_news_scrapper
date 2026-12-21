'use strict';

const robotsParser = require('robots-parser');
const config = require('./config');
const logger = require('./logger');

const CACHE_TTL_MS = 15 * 60 * 1000;
const cache = new Map();

/**
 * Fetch and cache robots.txt for an origin, then check whether URL is permitted.
 * Never bypasses robots.txt restrictions; HTTP 401/403/5xx on robots.txt is treated conservatively as disallow.
 */
async function checkRobots(targetUrl) {
  if (!config.respectRobots) {
    return { allowed: true, reason: 'robots check disabled by config' };
  }

  let parsed;
  try {
    parsed = new URL(targetUrl);
  } catch (_) {
    return { allowed: false, reason: 'invalid URL', errorType: 'invalid_article' };
  }

  const origin = parsed.origin;
  const robotsUrl = `${origin}/robots.txt`;
  const now = Date.now();
  let entry = cache.get(origin);

  if (!entry || now - entry.fetchedAt > CACHE_TTL_MS) {
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 10000);
      const res = await fetch(robotsUrl, {
        method: 'GET',
        redirect: 'follow',
        signal: controller.signal,
        headers: {
          'User-Agent': config.userAgent || `Mozilla/5.0 (compatible; ${config.robotsToken}/2.0; news-monitor)`,
          Accept: 'text/plain,*/*;q=0.8',
        },
      });
      clearTimeout(timer);

      if (res.status === 401 || res.status === 403 || res.status >= 500) {
        logger.warn('robots.txt returned restrictive or server error status', {
          robotsUrl,
          status: res.status,
        });
        const parser = robotsParser(robotsUrl, 'User-agent: *\nDisallow: /\n');
        entry = { parser, fetchedAt: now, status: res.status };
      } else if (res.status >= 400) {
        // 404 or 410 means no robots.txt restrictions
        entry = { parser: null, fetchedAt: now, status: res.status };
      } else {
        const body = await res.text();
        const parser = robotsParser(robotsUrl, body);
        entry = { parser, fetchedAt: now, status: res.status };
      }
      cache.set(origin, entry);
    } catch (err) {
      logger.warn('Failed to fetch robots.txt', { robotsUrl, error: err.message });
      return {
        allowed: false,
        reason: `robots.txt unreachable for ${parsed.hostname}: ${err.message}`,
        errorType: 'network_error',
        transient: true,
      };
    }
  }

  if (!entry.parser) {
    return { allowed: true, reason: 'no robots.txt' };
  }

  const allowedSpecific = entry.parser.isAllowed(targetUrl, config.robotsToken);
  const allowedStar = entry.parser.isAllowed(targetUrl, '*');
  const allowed = allowedSpecific !== false && allowedStar !== false;

  if (!allowed) {
    return {
      allowed: false,
      reason: `Disallowed by robots.txt (${robotsUrl})`,
      errorType: 'robots_restricted',
      transient: false,
    };
  }

  const crawlDelay = entry.parser.getCrawlDelay(config.robotsToken) || entry.parser.getCrawlDelay('*');
  return {
    allowed: true,
    crawlDelayMs: crawlDelay ? Math.min(Number(crawlDelay) * 1000, 15000) : 0,
  };
}

function clearRobotsCache() {
  cache.clear();
}

module.exports = {
  checkRobots,
  clearRobotsCache,
};
