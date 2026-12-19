/* WhatsApp Channel Automation page.
   Completely independent of Telegram and News Distribution Bot. */
(function () {
  'use strict';

  const API = '/api/v1/whatsapp-automation';
  const $ = (id) => document.getElementById(id);
  const h = (v) =>
    (v === null || v === undefined ? '' : String(v)).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }[c]));
  const when = (iso) =>
    iso
      ? new Date(iso).toLocaleString('en-IN', {
          day: '2-digit',
          month: 'short',
          hour: '2-digit',
          minute: '2-digit',
        })
      : '—';

  const S = {
    overview: null,
    channels: [],
    logs: [],
    fallback: [],
    logFilter: '',
    timer: null,
    built: false,
  };

  let toastTimer;
  function toast(message, bad) {
    const el = $('toast');
    if (!el) return;
    el.textContent = message;
    el.className = `toast${bad ? ' bad' : ''}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), 4500);
  }

  async function api(path, options = {}) {
    const token = localStorage.getItem('nse_token') || '';
    const init = {
      method: options.method || 'GET',
      headers: { Authorization: `Bearer ${token}` },
    };
    if (options.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(options.body);
    }
    try {
      const res = await fetch(API + path, init);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        toast(typeof data.detail === 'string' ? data.detail : `Request failed (${res.status})`, true);
        return null;
      }
      return data;
    } catch (_) {
      toast('Cannot reach the server', true);
      return null;
    }
  }

  function build() {
    const root = $('wa-root');
    if (!root) return;
    root.innerHTML = `
      <div class="notice soft" style="margin-bottom:14px">
        <strong>Unofficial WhatsApp Web Automation Notice:</strong>
        Uses self-hosted <code>whatsapp-web.js</code> (no paid API). Meta may restrict accounts for automated posting or change WhatsApp Web protocols without notice, and Channel support is not officially guaranteed. Keep intervals conservative.
      </div>

      <div class="card dist-control" id="wa-control"></div>

      <div class="stats" id="wa-stats" style="margin-bottom:14px"></div>

      <div class="two top" style="margin-bottom:14px">
        <div class="card" data-tone="blue" id="wa-auth-card">
          <h2>1. WhatsApp Authentication (QR)</h2>
          <div id="wa-auth-body"></div>
        </div>

        <div class="card" data-tone="green" id="wa-channel-card">
          <h2>2. Channel Detection &amp; Selection</h2>
          <div id="wa-channel-body"></div>
        </div>
      </div>

      <div class="two top" style="margin-bottom:14px">
        <form class="card" id="wa-config-form">
          <h2>3. Automation Schedule &amp; Safety</h2>
          <div id="wa-config-body"></div>
        </form>

        <div class="card" id="wa-test-card">
          <h2>4. Manual Test Publishing &amp; Send by Rating</h2>
          <p class="muted" style="margin-top:0">Pick a rating to fetch published news or send a custom test message.</p>
          <div class="row" style="gap:8px;margin-bottom:8px">
            <select id="wa-test-rating" aria-label="Rating">
              <option value="B">Rating B</option>
              <option value="A">Rating A</option>
              <option value="C">Rating C</option>
              <option value="D">Rating D</option>
              <option value="ALL">All Ratings (A-D)</option>
            </select>
            <button type="button" class="btn small" id="wa-load-eligible">Fetch News</button>
          </div>
          <label class="field">
            <span>Select eligible article (optional — blank = latest)</span>
            <select id="wa-test-article-id">
              <option value="">-- Latest eligible article --</option>
            </select>
          </label>
          <label class="field" style="margin-top:8px">
            <span>Custom test message (optional)</span>
            <textarea id="wa-test-text" rows="2" placeholder="Leave blank to send a default test message"></textarea>
          </label>
          <div class="row" style="gap:8px;flex-wrap:wrap;margin-top:10px">
            <button type="button" class="btn" id="wa-test-custom">Send Custom Test</button>
            <button type="button" class="btn primary" id="wa-test-article">Publish Selected / Latest Article</button>
          </div>
          <div class="notice hidden" id="wa-test-result" style="margin-top:10px"></div>
        </div>
      </div>

      <div class="card flush" style="margin-bottom:14px">
        <div class="card-head">
          <h2>5. Publishing History &amp; Error Logs</h2>
          <div class="row" style="gap:8px">
            <select id="wa-log-filter" aria-label="Filter status">
              <option value="">All statuses</option>
              <option value="published">Published</option>
              <option value="failed">Failed</option>
              <option value="sending">Sending</option>
            </select>
            <button type="button" class="btn small" id="wa-retry-all">Retry All Failed</button>
            <button type="button" class="btn small" id="wa-refresh-logs">Refresh</button>
          </div>
        </div>
        <div class="scroll">
          <table class="table">
            <thead>
              <tr>
                <th>Article</th>
                <th>Channel</th>
                <th>Status</th>
                <th>Attempts</th>
                <th>Image</th>
                <th>Published / Updated</th>
                <th>Error / Note</th>
                <th></th>
              </tr>
            </thead>
            <tbody id="wa-logs-body"></tbody>
          </table>
        </div>
      </div>

      <div class="card flush" id="wa-fallback-card">
        <div class="card-head">
          <h2>6. Manual Fallback Queue</h2>
          <button type="button" class="btn small" id="wa-load-fallback">Load Pending Posts</button>
        </div>
        <div id="wa-fallback-body" style="padding:14px" class="muted">
          If automatic WhatsApp Web publishing stops working, click "Load Pending Posts" to copy formatted posts and share manually.
        </div>
      </div>
    `;
    bindEvents();
    S.built = true;
  }

  function bindEvents() {
    $('wa-log-filter').addEventListener('change', (e) => {
      S.logFilter = e.target.value;
      loadLogs();
    });
    $('wa-refresh-logs').addEventListener('click', () => {
      refreshOverview();
      loadLogs();
    });
    $('wa-retry-all').addEventListener('click', async () => {
      const d = await api('/retry-all', { method: 'POST' });
      if (d) {
        toast(d.message);
        refreshOverview();
        loadLogs();
      }
    });
    $('wa-test-custom').addEventListener('click', () => runTest('custom'));
    $('wa-test-article').addEventListener('click', () => runTest('article'));
    $('wa-load-eligible').addEventListener('click', loadEligibleForTest);
    $('wa-test-rating').addEventListener('change', loadEligibleForTest);
    $('wa-load-fallback').addEventListener('click', loadFallback);

    $('wa-config-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const selectedRatings = Array.from(document.querySelectorAll('[data-wa-rating]:checked')).map((input) => input.value);
      if (!selectedRatings.length) { toast('Select at least one news rating', true); return; }
      const updates = {
        wa_enabled: $('wa-cfg-enabled').checked ? 'true' : 'false',
        wa_send_image: $('wa-cfg-image').checked ? 'true' : 'false',
        wa_skip_default_image: $('wa-cfg-skip-default').checked ? 'true' : 'false',
        wa_rating: Array.from(document.querySelectorAll('[data-wa-rating]:checked')).map((input) => input.value).join(','),
        wa_max_age_hours: $('wa-cfg-age').value,
        wa_interval_minutes: $('wa-cfg-interval').value,
        wa_max_per_run: $('wa-cfg-maxrun').value,
        wa_delay_seconds: $('wa-cfg-delay').value,
        wa_max_retries: $('wa-cfg-retries').value,
      };
      const d = await api('/config', { method: 'PUT', body: { updates } });
      if (d) {
        toast(d.message);
        refreshOverview();
      }
    });
  }

  async function loadEligibleForTest() {
    const rating = $('wa-test-rating').value || 'B';
    const d = await api(`/eligible?rating=${encodeURIComponent(rating)}&limit=30`);
    if (!d) return;
    const sel = $('wa-test-article-id');
    const items = d.items || [];
    sel.innerHTML = `<option value="">-- Latest eligible (${items.length} found for ${h(rating)}) --</option>` +
      items.map((a) => `<option value="${h(a.id)}">#${h(a.id)} [${h(a.rating)}] ${h(a.title.slice(0, 70))}</option>`).join('');
  }

  async function runTest(mode) {
    const out = $('wa-test-result');
    out.className = 'notice';
    out.textContent = 'Publishing test to WhatsApp Channel…';
    const pickedId = $('wa-test-article-id').value;
    const body = {
      mode,
      rating: $('wa-test-rating').value || 'B',
      news_id: pickedId ? Number(pickedId) : null,
      custom_text: $('wa-test-text').value || '',
    };
    const d = await api('/test-publish', { method: 'POST', body });
    if (!d) {
      out.className = 'notice bad';
      out.textContent = 'Test publish failed. Check connection and Channel permissions.';
      return;
    }
    out.className = 'notice good';
    out.textContent = `${d.message}${d.message_id ? ` (ID: ${d.message_id})` : ''}`;
    refreshOverview();
    loadLogs();
  }

  function renderControl() {
    const o = S.overview;
    if (!o) return;
    const wa = o.whatsapp || {};
    const wk = o.worker || {};
    const ch = o.channel || {};
    const st = o.stats || {};

    const connBadge = wa.connected
      ? '<span class="badge good">Connected</span>'
      : wa.status === 'qr'
      ? '<span class="badge warn">Scan QR Code</span>'
      : wa.status === 'initializing' || wa.status === 'authenticated'
      ? '<span class="badge info">Connecting…</span>'
      : '<span class="badge bad">Disconnected</span>';

    const autoBadge = wk.enabled
      ? '<span class="badge good">Auto Publishing ON</span>'
      : '<span class="badge">Auto Publishing OFF</span>';

    $('wa-control').innerHTML = `
      <div class="dist-state">
        <div>
          <strong>WhatsApp Channel Automation</strong> ${connBadge} ${autoBadge}
          <div class="muted small-text" style="margin-top:4px">
            Channel: ${ch.id ? `<strong>${h(ch.name || ch.id)}</strong> (<code>${h(ch.id)}</code>)` : 'Not selected'}
            · Check every ${h(wk.interval_minutes)} min
            ${wk.next_run ? `· Next check: ${when(wk.next_run)}` : ''}
          </div>
        </div>
      </div>
      <div class="dist-buttons">
        <button type="button" class="btn primary" id="wa-btn-run" ${wk.busy ? 'disabled' : ''}>${wk.busy ? 'Running…' : 'Run Now'}</button>
        <button type="button" class="btn danger" id="wa-btn-emergency">Emergency Disconnect</button>
      </div>
    `;

    $('wa-btn-run').addEventListener('click', async () => {
      const d = await api('/run', { method: 'POST' });
      if (d) {
        toast(d.message);
        setTimeout(() => { refreshOverview(); loadLogs(); }, 1500);
      }
    });
    $('wa-btn-emergency').addEventListener('click', async () => {
      await api('/config', { method: 'PUT', body: { updates: { wa_enabled: 'false' } } });
      await api('/disconnect', { method: 'POST', body: { clear_session: false } });
      toast('Emergency disconnect executed and auto-publishing disabled.');
      refreshOverview();
    });

    const curRating = (o.config && o.config.wa_rating) || 'B';
    $('wa-stats').innerHTML = [
      [`Pending (Rating ${curRating})`, st.pending_count ?? 0, 'published & eligible', 'violet'],
      ['Published to Channel', st.published_count ?? 0, 'delivered once', 'green'],
      ['Failed', st.failed_count ?? 0, st.failed_count ? 'ready to retry' : 'all clear', st.failed_count ? 'red' : 'teal'],
      ['Last Published', st.last_published_at ? when(st.last_published_at) : 'Never', 'UTC -> local time', 'blue'],
    ]
      .map(([label, val, sub, tone]) => `<div class="stat" data-tone="${tone}"><span>${h(label)}</span><strong>${h(val)}</strong><small>${h(sub)}</small></div>`)
      .join('');
  }

  function renderAuth() {
    const wa = (S.overview && S.overview.whatsapp) || {};
    const el = $('wa-auth-body');
    let html = `<p class="muted" style="margin-top:0">Status: <strong>${h(wa.status || 'unknown')}</strong>${wa.phone ? ` · Linked: +${h(wa.phone)} (${h(wa.pushname || '')})` : ''}</p>`;
    if (wa.last_error) {
      html += `<div class="notice bad" style="margin-bottom:10px">${h(wa.last_error)}</div>`;
    }
    if (!wa.qr_data_url && (wa.status === 'initializing' || wa.status === 'authenticated')) {
      html += `<div class="notice soft" style="margin-bottom:10px">${wa.status === 'authenticated' ? 'Authenticated! Loading your WhatsApp session and channels…' : 'Starting WhatsApp Web &amp; generating QR code… please wait a few seconds.'}</div>`;
    }
    if (wa.qr_data_url) {
      html += `
        <div style="text-align:center;margin:12px 0">
          <img src="${wa.qr_data_url}" alt="WhatsApp Web QR Code" style="width:240px;height:240px;border:1px solid #ddd;border-radius:8px;padding:6px;background:#fff">
          <div class="muted small-text" style="margin-top:6px">Open WhatsApp → Settings → Linked Devices → Link a Device</div>
        </div>
      `;
    }
    html += `
      <div class="row" style="gap:8px;flex-wrap:wrap">
        ${!wa.connected ? '<button type="button" class="btn primary" id="wa-connect">Connect / Show QR</button>' : ''}
        <button type="button" class="btn" id="wa-reconnect">Reconnect</button>
        ${wa.connected ? '<button type="button" class="btn" id="wa-disconnect">Disconnect</button>' : ''}
        <button type="button" class="btn danger" id="wa-logout">Logout &amp; Clear Session</button>
      </div>
    `;
    el.innerHTML = html;

    const btnConn = $('wa-connect');
    if (btnConn) btnConn.addEventListener('click', async () => {
      btnConn.disabled = true;
      btnConn.textContent = 'Starting…';
      await api('/connect', { method: 'POST' });
      await refreshOverview();
      schedulePoll(2000);
    });
    $('wa-reconnect').addEventListener('click', async () => {
      await api('/reconnect', { method: 'POST' });
      await refreshOverview();
      schedulePoll(2000);
    });
    const btnDisc = $('wa-disconnect');
    if (btnDisc) btnDisc.addEventListener('click', async () => { await api('/disconnect', { method: 'POST', body: { clear_session: false } }); refreshOverview(); });
    $('wa-logout').addEventListener('click', async () => {
      await api('/disconnect', { method: 'POST', body: { clear_session: true } });
      toast('WhatsApp session cleared.');
      refreshOverview();
    });
  }

  function renderChannels() {
    const o = S.overview || {};
    const wa = o.whatsapp || {};
    const ch = o.channel || {};
    const el = $('wa-channel-body');

    let html = `
      <p class="muted" style="margin-top:0">
        Selected: ${ch.id ? `<strong>${h(ch.name || ch.id)}</strong> (<code>${h(ch.id)}</code>)` : 'None selected'}
      </p>
      <div class="row" style="gap:8px;margin-bottom:10px">
        <button type="button" class="btn" id="wa-detect-channels" ${wa.connected ? '' : 'disabled'}>Detect Channels</button>
      </div>
    `;

    if (!wa.connected) {
      html += `<div class="muted small-text">Connect WhatsApp first to list Channels owned/administered by your account.</div>`;
    } else if (S.channels.length) {
      html += `<div style="display:flex;flex-direction:column;gap:8px">`;
      for (const c of S.channels) {
        const selected = c.id === ch.id;
        html += `
          <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 10px;border:1px solid #e2e8f0;border-radius:8px">
            <div>
              <strong>${h(c.name)}</strong> ${selected ? '<span class="badge good">Selected</span>' : ''}
              <div class="muted small-text"><code>${h(c.id)}</code>${c.subscriber_count !== null ? ` · ${h(c.subscriber_count)} followers` : ''} ${c.is_readonly ? '· Read-only' : ''}</div>
            </div>
            <button type="button" class="btn small ${selected ? '' : 'primary'}" data-pick-ch="${h(c.id)}" data-pick-name="${h(c.name)}" ${c.is_readonly ? 'disabled' : ''}>
              ${selected ? 'Selected' : 'Select'}
            </button>
          </div>
        `;
      }
      html += `</div>`;
    } else {
      html += `<div class="muted small-text">Click "Detect Channels" to load your WhatsApp Channels.</div>`;
    }

    el.innerHTML = html;
    $('wa-detect-channels').addEventListener('click', loadChannels);
    el.querySelectorAll('[data-pick-ch]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const d = await api('/channel', {
          method: 'POST',
          body: { channel_id: btn.dataset.pickCh, channel_name: btn.dataset.pickName },
        });
        if (d) {
          toast(d.message);
          refreshOverview();
          loadLogs();
        }
      });
    });
  }

  function renderConfig() {
    const cfg = (S.overview && S.overview.config) || {};
    const rating = cfg.wa_rating || 'B';
    const selectedRatings = new Set(String(rating).toUpperCase() === 'ALL'
      ? ['A', 'B', 'C', 'D'] : String(rating).split(',').map((value) => value.trim().toUpperCase()));
    $('wa-config-body').innerHTML = `
      <label class="check"><input type="checkbox" id="wa-cfg-enabled" ${cfg.wa_enabled === 'true' ? 'checked' : ''}> Enable automatic publishing (Status = Published)</label>
      <label class="check"><input type="checkbox" id="wa-cfg-image" ${cfg.wa_send_image !== 'false' ? 'checked' : ''}> Include featured image above caption</label>
      <label class="check"><input type="checkbox" id="wa-cfg-skip-default" ${cfg.wa_skip_default_image !== 'false' ? 'checked' : ''}> Skip default placeholder image (uncheck to always send an image)</label>
      <div class="two" style="margin-top:10px;gap:10px">
        <div class="field"><span>News ratings to publish</span>
          <div style="display:flex;gap:14px;flex-wrap:wrap;margin-top:8px">
            ${['A', 'B', 'C', 'D'].map((value) => `<label class="check" style="margin:0"><input type="checkbox" data-wa-rating value="${value}" ${selectedRatings.has(value) ? 'checked' : ''}><span>Rating ${value}</span></label>`).join('')}
          </div>
          <small>Select one or more ratings. Published news matching any selected rating can be sent automatically.</small>
        </div>
        <label class="field"><span>Max age hours (0 = any age)</span><input type="number" min="0" max="8760" id="wa-cfg-age" value="${h(cfg.wa_max_age_hours ?? '0')}"></label>
        <label class="field"><span>Interval (minutes)</span><input type="number" min="1" max="1440" id="wa-cfg-interval" value="${h(cfg.wa_interval_minutes || '10')}"></label>
        <label class="field"><span>Max posts per run</span><input type="number" min="1" max="20" id="wa-cfg-maxrun" value="${h(cfg.wa_max_per_run || '3')}"></label>
        <label class="field"><span>Delay between posts (sec)</span><input type="number" min="2" max="60" id="wa-cfg-delay" value="${h(cfg.wa_delay_seconds || '5')}"></label>
        <label class="field"><span>Max retries</span><input type="number" min="0" max="10" id="wa-cfg-retries" value="${h(cfg.wa_max_retries || '3')}"></label>
      </div>
      <div class="row" style="margin-top:12px">
        <button type="submit" class="btn primary">Save Automation Settings</button>
      </div>
    `;
  }

  function renderLogs() {
    const body = $('wa-logs-body');
    if (!S.logs.length) {
      body.innerHTML = '<tr><td colspan="8" class="empty">No WhatsApp delivery logs yet.</td></tr>';
      return;
    }
    const badgeMap = {
      published: 'good',
      failed: 'bad',
      sending: 'info',
      pending: 'warn',
    };
    body.innerHTML = S.logs
      .map(
        (r) => `
      <tr>
        <td><strong>#${h(r.news_id)}</strong> ${h(r.news_title)}</td>
        <td>${h(r.channel_name || r.channel_id)}</td>
        <td><span class="badge ${badgeMap[r.status] || ''}">${h(r.status)}</span></td>
        <td>${h(r.attempts)}</td>
        <td>${r.sent_with_image ? 'Yes' : 'Text'}</td>
        <td>${when(r.published_at || r.updated_at)}</td>
        <td class="muted small-text">${h(r.error_message || '—')}</td>
        <td>${r.status === 'failed' ? `<button type="button" class="btn small" data-wa-retry="${h(r.news_id)}">Retry</button>` : ''}</td>
      </tr>`
      )
      .join('');

    body.querySelectorAll('[data-wa-retry]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const d = await api(`/retry/${btn.dataset.waRetry}`, { method: 'POST' });
        if (d) {
          toast(d.message);
          refreshOverview();
          loadLogs();
        }
      });
    });
  }

  async function loadChannels() {
    const d = await api('/channels');
    if (d) {
      S.channels = d.channels || [];
      if (!S.channels.length) toast('No WhatsApp Channels found on this account.');
      renderChannels();
    }
  }

  async function loadLogs() {
    const q = S.logFilter ? `?status=${encodeURIComponent(S.logFilter)}` : '';
    const d = await api(`/logs${q}`);
    if (d) {
      S.logs = d.items || [];
      renderLogs();
    }
  }

  async function loadFallback() {
    const d = await api('/fallback');
    if (!d) return;
    const items = d.items || [];
    const el = $('wa-fallback-body');
    if (!items.length) {
      el.innerHTML = '<div class="muted">No pending Category B articles right now.</div>';
      return;
    }
    el.innerHTML = items
      .map(
        (item) => `
      <div style="border:1px solid #e2e8f0;border-radius:8px;padding:10px;margin-bottom:10px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px">
          <strong>#${h(item.news_id)} ${h(item.title)}</strong>
          <div class="row" style="gap:6px">
            <button type="button" class="btn small" data-copy-wa="${h(item.news_id)}">Copy Text</button>
            <a class="btn small primary" href="${h(item.share_link)}" target="_blank" rel="noopener">Open WhatsApp</a>
          </div>
        </div>
        <pre style="white-space:pre-wrap;margin:0;font-size:12px;background:#f8fafc;padding:8px;border-radius:6px">${h(item.text)}</pre>
      </div>`
      )
      .join('');
    el.querySelectorAll('[data-copy-wa]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const found = items.find((i) => String(i.news_id) === btn.dataset.copyWa);
        if (found && navigator.clipboard) {
          navigator.clipboard.writeText(found.text);
          toast('Copied post text to clipboard.');
        }
      });
    });
  }

  async function refreshOverview() {
    const d = await api('/overview');
    if (!d) return;
    S.overview = d;
    renderControl();
    renderAuth();
    renderChannels();
    if (!document.activeElement || !document.activeElement.id.startsWith('wa-cfg-')) {
      renderConfig();
    }
    const status = (d.whatsapp && d.whatsapp.status) || '';
    if (document.body.dataset.view === 'whatsapp') {
      schedulePoll(status === 'initializing' || status === 'authenticated' ? 2000 : 5000);
    }
  }

  function schedulePoll(ms) {
    clearTimeout(S.timer);
    S.timer = setTimeout(() => {
      if (document.body.dataset.view === 'whatsapp') {
        refreshOverview();
      }
    }, ms);
  }

  function show() {
    if (!S.built) build();
    refreshOverview();
    loadLogs();
    loadEligibleForTest();
    schedulePoll(5000);
  }

  window.WhatsAppAutomation = { show };
})();
