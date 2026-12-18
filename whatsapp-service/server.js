'use strict';

const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const express = require('express');
const QRCode = require('qrcode');
const { Client, LocalAuth, MessageMedia } = require('whatsapp-web.js');

const PORT = Number(process.env.WA_SERVICE_PORT || 3100);
const HOST = process.env.WA_SERVICE_HOST || '127.0.0.1';
const SECRET_FILE = path.join(__dirname, '.wa_secret');
function loadSecret() {
  if (process.env.WA_SERVICE_SECRET) return process.env.WA_SERVICE_SECRET;
  try {
    if (fs.existsSync(SECRET_FILE)) {
      return fs.readFileSync(SECRET_FILE, 'utf8').trim();
    }
  } catch (_) {
    // Ignore unreadable secret file
  }
  return '';
}
const SECRET = loadSecret();
const AUTH_DIR = path.join(__dirname, '.wwebjs_auth');
const CACHE_DIR = path.join(__dirname, '.wwebjs_cache');
const CLIENT_ID = 'news-channel-bot';
const SESSION_DIR = path.join(AUTH_DIR, `session-${CLIENT_ID}`);
const LOCK_FILES = ['SingletonLock', 'SingletonSocket', 'SingletonCookie', 'lockfile', 'DevToolsActivePort'];
const DEFAULT_USER_AGENT =
  process.env.WA_USER_AGENT ||
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';

const app = express();
app.use(express.json({ limit: '15mb' }));

// Protect all endpoints (except /health) with internal shared secret when configured.
app.use((req, res, next) => {
  if (req.path === '/health') return next();
  if (SECRET && req.get('X-Internal-Secret') !== SECRET) {
    return res.status(401).json({ error: 'Unauthorized internal request' });
  }
  return next();
});

const state = {
  status: 'disconnected', // disconnected | initializing | qr | authenticated | ready | error
  connected: false,
  phone: null,
  pushname: null,
  qrDataUrl: null,
  qrUpdatedAt: null,
  lastError: null,
  intentionalDisconnect: false,
  reconnectTimer: null,
  reconnectAttempts: 0,
};

let client = null;
let initPromise = null;

function clearReconnectTimer() {
  if (state.reconnectTimer) {
    clearTimeout(state.reconnectTimer);
    state.reconnectTimer = null;
  }
}

function scheduleReconnect() {
  if (state.intentionalDisconnect || state.reconnectTimer) return;
  state.reconnectAttempts += 1;
  const delayMs = Math.min(300000, 10000 * Math.pow(2, Math.min(state.reconnectAttempts - 1, 4)));
  state.reconnectTimer = setTimeout(() => {
    state.reconnectTimer = null;
    if (!state.intentionalDisconnect && !state.connected) {
      startClient().catch((err) => {
        state.status = 'error';
        state.lastError = err?.message || 'Reconnection failed';
      });
    }
  }, delayMs);
}

function cleanupStaleBrowserLocks() {
  if (process.platform === 'win32') {
    try {
      const psCmd = `Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.CommandLine -like '*session-${CLIENT_ID}*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }`;
      execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', psCmd], {
        stdio: 'ignore',
        timeout: 5000,
      });
    } catch (_) {
      // No matching orphaned browser process or PowerShell unavailable
    }
  } else {
    try {
      execFileSync('pkill', ['-f', SESSION_DIR], { stdio: 'ignore' });
    } catch (_) {
      // No matching orphaned browser process or pkill unavailable
    }
  }
  if (!fs.existsSync(SESSION_DIR)) return;
  for (const name of LOCK_FILES) {
    const lockPath = path.join(SESSION_DIR, name);
    try {
      fs.rmSync(lockPath, { force: true });
    } catch (_) {
      // Ignore if lock file cannot be removed
    }
  }
}

function safeRemoveAuthDir() {
  if (!fs.existsSync(AUTH_DIR)) return;
  try {
    fs.rmSync(AUTH_DIR, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  } catch (err) {
    console.warn('[whatsapp-service] Could not fully remove auth dir:', err.message);
  }
}

function safeClearWebCache() {
  if (!fs.existsSync(CACHE_DIR)) return;
  try {
    fs.rmSync(CACHE_DIR, { recursive: true, force: true, maxRetries: 5, retryDelay: 150 });
  } catch (err) {
    console.warn('[whatsapp-service] Could not clear web cache:', err.message);
  }
}

function resolveExecutablePath() {
  if (process.env.PUPPETEER_EXECUTABLE_PATH) {
    return process.env.PUPPETEER_EXECUTABLE_PATH;
  }
  if (process.platform === 'linux') {
    const candidates = [
      '/usr/bin/chromium',
      '/usr/bin/chromium-browser',
      '/usr/bin/google-chrome',
      '/usr/bin/google-chrome-stable',
    ];
    for (const p of candidates) {
      if (fs.existsSync(p)) return p;
    }
    try {
      const pwDir = process.env.PLAYWRIGHT_BROWSERS_PATH || '/ms-playwright';
      if (fs.existsSync(pwDir)) {
        const dirs = fs.readdirSync(pwDir).filter((d) => d.startsWith('chromium-'));
        for (const d of dirs) {
          const bin = path.join(pwDir, d, 'chrome-linux', 'chrome');
          if (fs.existsSync(bin)) return bin;
        }
      }
    } catch (_) {
      // Fall back to Puppeteer default
    }
  }
  return undefined;
}

function buildClient() {
  const executablePath = resolveExecutablePath();
  const puppeteerTimeout = Number(process.env.WA_PUPPETEER_TIMEOUT_MS || 90000);
  const c = new Client({
    authStrategy: new LocalAuth({
      clientId: CLIENT_ID,
      dataPath: AUTH_DIR,
    }),
    userAgent: DEFAULT_USER_AGENT,
    bypassCSP: true,
    takeoverOnConflict: true,
    authTimeoutMs: Number(process.env.WA_AUTH_TIMEOUT_MS || 90000),
    puppeteer: {
      headless: true,
      timeout: puppeteerTimeout,
      protocolTimeout: Math.max(120000, puppeteerTimeout),
      ...(executablePath ? { executablePath } : {}),
      args: [
        '--no-sandbox',
        '--disable-setuid-sandbox',
        '--disable-dev-shm-usage',
        '--disable-gpu',
        '--no-first-run',
        '--no-default-browser-check',
        '--disable-extensions',
        '--disable-background-networking',
        '--disable-blink-features=AutomationControlled',
      ],
    },
  });

  c.on('loading_screen', (percent, message) => {
    console.log(`[whatsapp-service] Loading WhatsApp Web: ${percent}% ${message || ''}`);
  });

  c.on('change_state', (waState) => {
    console.log(`[whatsapp-service] State changed: ${waState}`);
  });

  c.on('qr', async (qr) => {
    try {
      state.qrDataUrl = await QRCode.toDataURL(qr, { width: 280, margin: 2 });
      state.qrUpdatedAt = new Date().toISOString();
      state.status = 'qr';
      state.connected = false;
      state.lastError = null;
      console.log('[whatsapp-service] QR code generated and ready for scan.');
    } catch (err) {
      state.status = 'error';
      state.lastError = `Failed to render QR code: ${err.message}`;
    }
  });

  c.on('authenticated', () => {
    console.log('[whatsapp-service] Authenticated.');
    state.status = 'authenticated';
    state.qrDataUrl = null;
    state.qrUpdatedAt = null;
    state.lastError = null;
  });

  c.on('auth_failure', (msg) => {
    console.error('[whatsapp-service] Auth failure:', msg);
    state.status = 'error';
    state.connected = false;
    state.qrDataUrl = null;
    state.lastError = `Authentication failed: ${msg || 'session rejected'}`;
  });

  c.on('ready', () => {
    console.log('[whatsapp-service] Client ready.');
    state.status = 'ready';
    state.connected = true;
    state.qrDataUrl = null;
    state.qrUpdatedAt = null;
    state.lastError = null;
    state.reconnectAttempts = 0;
    clearReconnectTimer();
    try {
      const info = c.info || {};
      state.phone = info.wid?.user || null;
      state.pushname = info.pushname || null;
    } catch (_) {
      // Non-fatal if info is not populated
    }
  });

  let handlingLogout = false;
  c.on('disconnected', async (reason) => {
    const wasIntentional = state.intentionalDisconnect;
    state.connected = false;
    state.status = 'disconnected';
    state.phone = null;
    state.pushname = null;
    state.qrDataUrl = null;
    state.qrUpdatedAt = null;
    state.lastError = reason ? `Disconnected: ${reason}` : 'Disconnected';
    if (client === c) {
      client = null;
      initPromise = null;
    }

    try {
      await c.destroy();
    } catch (_) {
      // Ignore destroy errors
    }
    cleanupStaleBrowserLocks();

    if (wasIntentional) return;

    if (reason === 'LOGOUT' && !handlingLogout) {
      handlingLogout = true;
      safeRemoveAuthDir();
      state.lastError = 'Previous WhatsApp session expired or logged out. Generating a new QR code...';
      startClient().catch((err) => {
        state.status = 'error';
        state.lastError = err?.message || 'Failed to start fresh QR session';
      });
      return;
    }

    scheduleReconnect();
  });

  return c;
}

async function startClient() {
  if (initPromise) return initPromise;
  if (client && state.connected) return;

  if (client) {
    const stale = client;
    client = null;
    try {
      await stale.destroy();
    } catch (_) {
      // Ignore destroy errors on stale client
    }
  }

  cleanupStaleBrowserLocks();
  clearReconnectTimer();
  state.intentionalDisconnect = false;
  state.status = 'initializing';
  state.lastError = null;

  const newClient = buildClient();
  client = newClient;
  initPromise = newClient.initialize().catch(async (err) => {
    const errMsg = err?.message || String(err || 'Failed to initialize WhatsApp Web client');
    console.error('[whatsapp-service] initialize() failed:', errMsg);
    try {
      await newClient.destroy();
    } catch (_) {
      // Ignore destroy errors after failed init
    }
    cleanupStaleBrowserLocks();
    if (errMsg.includes('exceeded') || errMsg.includes('auth timeout')) {
      safeClearWebCache();
    }
    state.status = 'error';
    state.connected = false;
    state.lastError = errMsg.includes('exceeded')
      ? `${errMsg} — WhatsApp Web timed out loading. Click "Logout & Clear Session" then "Connect / Show QR" to retry with a fresh session.`
      : errMsg;
    if (client === newClient) client = null;
    initPromise = null;
    throw err;
  });
  return initPromise;
}

async function stopClient({ logout = false, clearSession = false } = {}) {
  clearReconnectTimer();
  state.intentionalDisconnect = true;

  const active = client;
  client = null;
  initPromise = null;

  if (active) {
    try {
      if (logout) {
        await active.logout();
      }
    } catch (_) {
      // Continue to destroy even if logout throws
    }
    try {
      await active.destroy();
    } catch (_) {
      // Ignore destroy errors
    }
  }

  if (clearSession) {
    cleanupStaleBrowserLocks();
    safeRemoveAuthDir();
  } else {
    cleanupStaleBrowserLocks();
  }

  state.status = 'disconnected';
  state.connected = false;
  state.phone = null;
  state.pushname = null;
  state.qrDataUrl = null;
  state.qrUpdatedAt = null;
}

function isChannelId(id) {
  return typeof id === 'string' && id.endsWith('@newsletter');
}

function serializeChannel(ch) {
  const id = ch?.id?._serialized || (typeof ch?.id === 'string' ? ch.id : '');
  const meta = ch?.channelMetadata || ch?.__x_newsletterMetadata || {};
  const role = meta?.membershipType || (ch?.isReadOnly === false ? 'owner_or_admin' : null);
  const canPost = ch?.isReadOnly === false || role === 'owner' || role === 'admin' || ch?.isReadOnly === undefined;
  return {
    id,
    name: ch?.name || meta?.name || id,
    description: ch?.description || meta?.description || '',
    subscriber_count: typeof ch?.subscriberCount === 'number'
      ? ch.subscriberCount
      : (typeof meta?.subscribersCount === 'number' ? meta.subscribersCount : null),
    is_channel: true,
    is_readonly: Boolean(ch?.isReadOnly),
    role,
    can_post: canPost,
  };
}

app.get('/health', (_req, res) => {
  res.json({
    ok: true,
    status: state.status,
    connected: state.connected,
  });
});

app.get('/status', (_req, res) => {
  res.json({
    status: state.status,
    connected: state.connected,
    phone: state.phone,
    pushname: state.pushname,
    qr_data_url: state.qrDataUrl,
    qr_updated_at: state.qrUpdatedAt,
    last_error: state.lastError,
    session_exists: fs.existsSync(AUTH_DIR),
    library: 'whatsapp-web.js',
  });
});

app.post('/connect', async (_req, res) => {
  try {
    startClient().catch(() => {});
    res.json({ ok: true, status: state.status });
  } catch (err) {
    res.status(500).json({ ok: false, error: err.message });
  }
});

app.post('/disconnect', async (req, res) => {
  const clearSession = Boolean(req.body?.clear_session);
  const logout = Boolean(req.body?.logout ?? clearSession);
  await stopClient({ logout, clearSession });
  res.json({ ok: true, status: state.status });
});

app.post('/reconnect', async (_req, res) => {
  await stopClient({ logout: false, clearSession: false });
  startClient().catch(() => {});
  res.json({ ok: true, status: state.status });
});

app.get('/channels', async (_req, res) => {
  if (!client || !state.connected) {
    return res.status(503).json({
      ok: false,
      error: 'WhatsApp is not connected. Scan the QR code first.',
      channels: [],
    });
  }
  if (typeof client.getChannels !== 'function') {
    return res.status(501).json({
      ok: false,
      error: 'This version of whatsapp-web.js does not expose client.getChannels().',
      channels: [],
    });
  }
  try {
    const raw = await client.getChannels();
    const list = Array.isArray(raw) ? raw : [];
    const channels = list
      .map(serializeChannel)
      .filter((c) => isChannelId(c.id));
    return res.json({ ok: true, channels });
  } catch (err) {
    return res.status(502).json({
      ok: false,
      error: `Channel discovery failed in whatsapp-web.js: ${err.message}. WhatsApp Web may have changed its internal store or no channels are cached yet.`,
      channels: [],
    });
  }
});

async function fetchImageMedia(imageUrl) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20000);
  try {
    const res = await fetch(String(imageUrl), {
      signal: controller.signal,
      headers: {
        'User-Agent': DEFAULT_USER_AGENT,
        'Accept': 'image/avif,image/webp,image/apng,image/*,*/*;q=0.8',
      },
    });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} fetching image`);
    }
    const contentType = (res.headers.get('content-type') || '').split(';')[0].trim().toLowerCase();
    if (contentType.startsWith('text/')) {
      throw new Error(`Expected image, got ${contentType}`);
    }
    const mime = contentType.startsWith('image/') ? contentType : 'image/jpeg';
    const buf = Buffer.from(await res.arrayBuffer());
    if (!buf.length) {
      throw new Error('Empty image response');
    }
    const ext = mime.split('/')[1] || 'jpg';
    const filename = `news-image.${ext === 'jpeg' ? 'jpg' : ext}`;
    return new MessageMedia(mime, buf.toString('base64'), filename);
  } finally {
    clearTimeout(timer);
  }
}

app.post('/publish', async (req, res) => {
  if (!client || !state.connected) {
    return res.status(503).json({ ok: false, error: 'WhatsApp client is not connected' });
  }

  const {
    channel_id: channelId,
    text,
    image_url: imageUrl,
    image_base64: imageBase64,
    image_mime: imageMime,
    image_filename: imageFilename,
    fallback_to_text: fallbackToText = true,
  } = req.body || {};
  if (!isChannelId(channelId)) {
    return res.status(400).json({
      ok: false,
      error: 'Invalid destination: only WhatsApp Channels (@newsletter) are permitted, not personal chats or groups.',
    });
  }
  if (!text || !String(text).trim()) {
    return res.status(400).json({ ok: false, error: 'Message text is required' });
  }

  try {
    let targetChannel = null;
    if (typeof client.getChannels === 'function') {
      const channels = await client.getChannels();
      targetChannel = (channels || []).find((c) => (c?.id?._serialized || c?.id) === channelId) || null;
    }
    if (!targetChannel) {
      return res.status(404).json({
        ok: false,
        error: `Selected Channel (${channelId}) was not found in the authenticated account's channels. Refresh channels or verify admin access.`,
      });
    }
    if (targetChannel.isReadOnly === true) {
      return res.status(403).json({
        ok: false,
        error: 'The authenticated WhatsApp account does not have posting permissions (read-only) on this Channel.',
      });
    }

    const sendFn = typeof targetChannel.sendMessage === 'function'
      ? (content, opts) => targetChannel.sendMessage(content, opts)
      : (content, opts) => client.sendMessage(channelId, content, opts);

    let sent = null;
    let sentWithImage = false;
    let note = '';

    if (imageBase64 || imageUrl) {
      try {
        const media = imageBase64
          ? new MessageMedia(imageMime || 'image/jpeg', String(imageBase64), imageFilename || 'news-image.jpg')
          : await fetchImageMedia(imageUrl);
        sent = await sendFn(media, { caption: String(text) });
        sentWithImage = true;
      } catch (imgErr) {
        console.warn('[whatsapp-service] Image publish failed:', imgErr?.message || String(imgErr));
        if (!fallbackToText) {
          return res.status(502).json({
            ok: false,
            error: `Image publishing failed: ${imgErr?.message || String(imgErr)}`,
          });
        }
        note = `Image skipped (${imgErr?.message || String(imgErr)}); published as text.`;
        sent = await sendFn(String(text), { linkPreview: true });
      }
    } else {
      sent = await sendFn(String(text), { linkPreview: true });
    }

    const messageId = sent?.id?._serialized || sent?.id?.id || '';
    if (!sent) {
      return res.status(502).json({
        ok: false,
        error: 'WhatsApp Web returned an empty response when publishing to the Channel.',
      });
    }

    return res.json({
      ok: true,
      message_id: messageId,
      sent_with_image: sentWithImage,
      note,
    });
  } catch (err) {
    return res.status(502).json({
      ok: false,
      error: `Channel publish failed: ${err.message}`,
    });
  }
});

const server = app.listen(PORT, HOST, () => {
  console.log(`[whatsapp-service] Listening on http://${HOST}:${PORT}`);
  // Auto-resume existing saved session on startup if auth directory exists.
  if (fs.existsSync(AUTH_DIR)) {
    console.log('[whatsapp-service] Saved session detected, initializing client...');
    startClient().catch((err) => {
      console.error('[whatsapp-service] Auto-init failed:', err.message);
    });
  }
});

async function shutdown() {
  console.log('[whatsapp-service] Shutting down...');
  await stopClient({ logout: false, clearSession: false });
  server.close(() => process.exit(0));
}

process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);

process.on('unhandledRejection', (err) => {
  const msg = err?.message || String(err);
  console.error('[whatsapp-service] Unhandled rejection:', msg);
  if (msg.includes('EBUSY') || msg.includes('EPERM')) return;
  if (!state.connected) {
    state.status = 'error';
    state.lastError = msg;
  }
});

process.on('uncaughtException', (err) => {
  const msg = err?.message || String(err);
  console.error('[whatsapp-service] Uncaught exception:', msg);
  if (!state.connected) {
    state.status = 'error';
    state.lastError = msg;
  }
});
