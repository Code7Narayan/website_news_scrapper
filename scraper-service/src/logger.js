'use strict';

function formatMeta(meta) {
  if (!meta || typeof meta !== 'object' || Object.keys(meta).length === 0) return '';
  try {
    return ' ' + JSON.stringify(meta);
  } catch (_) {
    return '';
  }
}

function write(level, message, meta) {
  const ts = new Date().toISOString();
  const line = `[${ts}] [${level}] [scraper-service] ${message}${formatMeta(meta)}`;
  if (level === 'ERROR') {
    console.error(line);
  } else if (level === 'WARN') {
    console.warn(line);
  } else {
    console.log(line);
  }
}

module.exports = {
  info: (msg, meta) => write('INFO', msg, meta),
  warn: (msg, meta) => write('WARN', msg, meta),
  error: (msg, meta) => write('ERROR', msg, meta),
  debug: (msg, meta) => {
    if (process.env.SCRAPER_DEBUG === 'true') {
      write('DEBUG', msg, meta);
    }
  },
};
