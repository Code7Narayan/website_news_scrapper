'use strict';

const fs = require('fs');
const path = require('path');

const utilsPath = path.join(
  __dirname,
  'node_modules',
  'whatsapp-web.js',
  'src',
  'util',
  'Injected',
  'Utils.js'
);

if (!fs.existsSync(utilsPath)) {
  console.log('[patch-wwebjs] Utils.js not found, skipping.');
  process.exit(0);
}

let content = fs.readFileSync(utilsPath, 'utf8');
const target = 'mediaMetadata: msg.avParams(),';
const replacement = `mediaMetadata: (() => {
                                  if (typeof msg.avParams === 'function') return msg.avParams();
                                  try {
                                      const mod = window.require('WAWebMediaMetadata');
                                      if (mod && typeof mod.mediaMetadata === 'function') return mod.mediaMetadata(msg);
                                      if (typeof mod === 'function') return mod(msg);
                                  } catch (_) {}
                                  return {};
                              })(),`;

if (content.includes("window.require('WAWebMediaMetadata')")) {
  console.log('[patch-wwebjs] Already patched.');
  process.exit(0);
}

if (!content.includes(target)) {
  console.warn('[patch-wwebjs] Target line not found in Utils.js; skipping.');
  process.exit(0);
}

content = content.replace(target, replacement);
fs.writeFileSync(utilsPath, content, 'utf8');
console.log('[patch-wwebjs] Successfully patched Utils.js for WhatsApp Channel mediaMetadata.');
