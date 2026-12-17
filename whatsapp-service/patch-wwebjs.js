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
  console.log('[patch-wwebjs] Utils.js already patched.');
} else if (!content.includes(target)) {
  console.warn('[patch-wwebjs] Target line not found in Utils.js; skipping.');
} else {
  content = content.replace(target, replacement);
  fs.writeFileSync(utilsPath, content, 'utf8');
  console.log('[patch-wwebjs] Successfully patched Utils.js for WhatsApp Channel mediaMetadata.');
}

// Patch LocalAuth.js so Windows EBUSY file-lock errors during logout() do not crash the Node process.
const localAuthPath = path.join(
  __dirname,
  'node_modules',
  'whatsapp-web.js',
  'src',
  'authStrategies',
  'LocalAuth.js'
);

if (fs.existsSync(localAuthPath)) {
  let la = fs.readFileSync(localAuthPath, 'utf8');
  const laTarget = `                .catch((e) => {
                    throw new Error(e);
                });`;
  const laReplacement = `                .catch((e) => {
                    if (e && (e.code === 'EBUSY' || e.code === 'EPERM' || e.code === 'ENOTEMPTY')) {
                        console.warn('[LocalAuth] Ignoring file lock during logout:', e.message);
                        return;
                    }
                    throw new Error(e);
                });`;
  if (la.includes("e.code === 'EBUSY'")) {
    console.log('[patch-wwebjs] LocalAuth.js already patched.');
  } else if (la.includes(laTarget)) {
    la = la.replace(laTarget, laReplacement);
    fs.writeFileSync(localAuthPath, la, 'utf8');
    console.log('[patch-wwebjs] Successfully patched LocalAuth.js for Windows EBUSY safety.');
  } else {
    console.warn('[patch-wwebjs] Target block not found in LocalAuth.js; skipping.');
  }
}
