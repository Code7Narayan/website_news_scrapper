/* News Distribution Bot page. Self-contained: it only needs the dashboard login (token in localStorage)
   and the page container #dist-root; everything it shows comes from /api/v1/distribution. */
(function () {
  'use strict';
  const API = '/api/v1/distribution';
  const $ = (id) => document.getElementById(id);
  const h = (v) => (v === null || v === undefined ? '' : String(v)).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const safeUrl = (u) => (/^https?:\/\//i.test(u || '') ? h(u) : '#');
  const cut = (s, n) => (s && s.length > n ? `${s.slice(0, n)}…` : s || '');
  const when = (iso) => (iso ? new Date(iso).toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—');
  const badge = (text, kind) => `<span class="badge ${kind || ''}">${h(text)}</span>`;
  const PAGE = 25;

  const S = { tab: 'news', filter: 'all', search: '', page: 0, histPage: 0, platform: '', overview: null, cfg: null, loaded: {}, timer: null, built: false };

  /* ── plumbing ─────────────────────────────────────────── */
  async function api(path, options = {}) {
    const token = localStorage.getItem('nse_token') || '';
    const init = { method: options.method || 'GET', headers: { Authorization: `Bearer ${token}` } };
    if (options.body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(options.body); }
    try {
      const response = await fetch(API + path, init);
      const data = await response.json().catch(() => ({}));
      if (!response.ok) { toast(typeof data.detail === 'string' ? data.detail : `Request failed (${response.status})`, true); return null; }
      return data;
    } catch (e) { toast('Could not reach the server', true); return null; }
  }
  let toastTimer;
  function toast(message, bad) {
    const el = $('toast');
    if (!el) return;
    el.textContent = message;
    el.className = `toast${bad ? ' bad' : ''}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), 4500);
  }
  const notice = (el, text, kind) => { el.className = `notice ${kind || ''}`; el.textContent = text; };
  const ago = (iso) => {
    if (!iso) return '';
    const seconds = Math.round((new Date(iso) - Date.now()) / 1000), abs = Math.abs(seconds);
    const unit = abs < 90 ? `${abs} s` : abs < 5400 ? `${Math.round(abs / 60)} min` : `${Math.round(abs / 3600)} h`;
    return seconds >= 0 ? `in ${unit}` : `${unit} ago`;
  };

  /* ── page skeleton ────────────────────────────────────── */
  function build() {
    $('dist-root').innerHTML = `
      <div class="card dist-control" id="dist-control"></div>
      <div id="dist-warnings"></div>
      <div class="stats dist-stats" id="dist-stats"></div>
      <div class="dist-tabs" role="tablist">
        ${[['news', 'News'], ['history', 'History'], ['activity', 'Live activity'], ['settings', 'Settings']]
          .map(([id, label]) => `<button role="tab" data-dtab="${id}" class="dist-tab">${label}<span class="count hidden" id="dist-count-${id}"></span></button>`).join('')}
      </div>
      <div id="dist-pane"></div>`;
    S.built = true;
  }

  /* ── bot controls and numbers ─────────────────────────── */
  function renderControl() {
    const o = S.overview, b = o.bot;
    const state = !b.running ? ['stopped', 'Stopped'] : b.paused ? ['paused', 'Paused'] : b.busy ? ['busy', 'Working'] : ['running', 'Running'];
    const lr = b.last_run;
    const last = b.last_run_at ? `Last run ${ago(b.last_run_at)}${lr ? `: ${lr.published || 0} published, ${lr.failed || 0} failed` : ''}` : 'No run yet';
    const next = b.running && !b.paused ? (b.auto_publish ? (b.next_run ? `Next run ${ago(b.next_run)}` : 'Next run is being scheduled') : 'Automatic publishing is off: nothing is posted until you turn it on') : '';
    $('dist-control').innerHTML = `
      <div class="dist-state" data-state="${state[0]}"><i></i><div><strong>${state[1]}</strong>
        <div class="muted small-text">${h([next, last, b.in_window ? '' : 'Outside the publishing hours'].filter(Boolean).join(' · '))}</div></div></div>
      <div class="dist-buttons">
        <label class="dist-switch" title="Share news to Telegram"><input type="checkbox" id="dist-plat-telegram" ${o.telegram.enabled ? 'checked' : ''}><span>Telegram</span></label>
        ${b.running ? '<button class="btn danger" data-dact="stop">Stop bot</button>' : '<button class="btn primary" data-dact="start">Start bot</button>'}
        ${b.running ? `<button class="btn" data-dact="${b.paused ? 'resume' : 'pause'}">${b.paused ? 'Resume' : 'Pause'}</button>` : ''}
        <button class="btn" data-dact="run" ${b.busy ? 'disabled' : ''}>Run now</button>
        <label class="dist-switch" title="When on, the bot posts new news by itself every ${b.interval_minutes} minutes">
          <input type="checkbox" id="dist-auto" ${b.auto_publish ? 'checked' : ''}><span>Automatic publishing</span></label>
      </div>`;
    const warnings = [];
    if (o.telegram.enabled && !o.telegram.ready) warnings.push(['bad', `Telegram is not ready: ${o.telegram.problem}.`, 'settings']);
    $('dist-warnings').innerHTML = warnings.map(([kind, text, goto]) => `<div class="notice ${kind}">${h(text)}${goto ? `<button class="btn small" data-dtab="${goto}">Open settings</button>` : ''}</div>`).join('');
    const st = o.stats;
    $('dist-stats').innerHTML = [
      ['Eligible news', st.total_eligible, `published, rating ${o.rating}`, 'blue'],
      ['Pending', st.pending, `shown in the News tab`, 'violet'],
      ['Published', st.published, 'to Telegram', 'green'],
      ['Failed', st.failed, st.failed ? 'needs a look' : 'all good', st.failed ? 'red' : 'teal'],
      ['Telegram', st.telegram_published, `${st.telegram_failed} failed`, 'blue'],
    ].map(([label, value, sub, tone]) => `<div class="stat" data-tone="${tone}"><span>${label}</span><strong>${value}</strong><small>${h(sub)}</small></div>`).join('');
  }

  async function refreshOverview() {
    const d = await api('/overview');
    if (!d) return false;
    S.overview = d;
    renderControl();
    return true;
  }

  /* ── tabs ─────────────────────────────────────────────── */
  function setTab(tab) {
    S.tab = tab;
    document.querySelectorAll('.dist-tab').forEach((t) => t.classList.toggle('active', t.dataset.dtab === tab));
    loadTab();
  }
  const loadTab = () => ({ news: loadNews, whatsapp: loadQueue, history: loadHistory, activity: loadActivity, settings: loadSettings }[S.tab] || (() => {}))();

  /* news */
  const TG = { published: ['Published', 'good'], failed: ['Failed', 'bad'], sending: ['Sending…', 'info'], '': ['Not sent', ''] };
  const WA = { posted: ['Posted', 'good'], queued: ['Ready to post', 'warn'], skipped: ['Skipped', ''], '': ['Not prepared', ''] };
  const OVERALL = { published: ['Published', 'good'], failed: ['Failed', 'bad'], pending: ['Pending', 'warn'] };

  function platformCell(name, sub, map) {
    const [label, kind] = map[sub.status] || [sub.status, ''];
    const note = sub.status === 'failed' ? `<div class="dist-err">${h(cut(sub.last_error, 140))}${sub.needs_check ? ' Check the channel first.' : sub.permanent ? ' Needs attention.' : sub.next_retry_at ? ` Retry ${ago(sub.next_retry_at)}.` : ''}</div>`
      : sub.published_at && sub.status === 'published' ? `<div class="muted small-text">${when(sub.published_at)}</div>` : '';
    return `<div class="dist-plat"><span class="dist-plat-name">${name}</span>${badge(label, kind)}${note}</div>`;
  }

  function newsCard(i) {
    const [olabel, okind] = OVERALL[i.overall] || [i.overall, ''];
    const failedTg = i.telegram.status === 'failed';
    return `<article class="dist-news">
      <div class="dist-thumb">${i.image_url ? `<img loading="lazy" src="${safeUrl(i.image_url)}" alt="" onerror="this.remove()">` : '<span>No image</span>'}</div>
      <div class="dist-news-main">
        <div class="dist-title"><button class="link" data-dact="preview" data-id="${i.id}">${h(i.title)}</button>${badge(olabel, okind)}</div>
        <p class="dist-summary">${h(cut(i.summary, 220))}</p>
        <div class="dist-meta">
          ${i.category ? `<span class="chip cat">${h(i.category)}${i.subcategory ? ` › ${h(i.subcategory)}` : ''}</span>` : ''}
          <span class="chip">Rating ${h(i.rating)}</span>${i.symbol ? `<span class="chip stock">${h(i.symbol)}</span>` : ''}
          <span class="muted">${h(when(i.published_at))}</span>
          <a href="${safeUrl(i.url)}" target="_blank" rel="noopener noreferrer">Open article ↗</a>
        </div>
        <div class="dist-plats">${platformCell('Telegram', i.telegram, TG)}</div>
      </div>
      <div class="dist-actions">
        <button class="btn small" data-dact="preview" data-id="${i.id}">Preview</button>
        ${failedTg ? `<button class="btn small primary" data-dact="retry-telegram" data-id="${i.id}">Retry Telegram</button>` : ''}
        ${!failedTg && i.telegram.status !== 'published' && i.telegram.status !== 'sending' ? `<button class="btn small primary" data-dact="publish-telegram" data-id="${i.id}">Publish to Telegram</button>` : ''}
      </div>
    </article>`;
  }

  async function loadNews() {
    const pane = $('dist-pane');
    if (!pane.querySelector('#dist-news-list')) {
      pane.innerHTML = `<div class="toolbar">
          <input class="grow" type="search" id="dist-search" placeholder="Search headline or stock symbol" value="${h(S.search)}" aria-label="Search">
          <select id="dist-filter" aria-label="Show">
            ${[['all', 'All eligible news'], ['pending', 'Pending'], ['published', 'Published'], ['failed', 'Failed']].map(([v, l]) => `<option value="${v}" ${S.filter === v ? 'selected' : ''}>${l}</option>`).join('')}
          </select><button class="btn" data-dact="refresh">Refresh</button></div>
        <div class="card flush"><div id="dist-news-list"></div>
          <div class="table-foot"><span id="dist-news-total"></span><div class="pager" id="dist-news-pager"></div></div></div>`;
    }
    const q = new URLSearchParams({ filter: S.filter, search: S.search, limit: PAGE, offset: S.page * PAGE });
    const d = await api(`/news?${q}`);
    if (!d || S.tab !== 'news') return;
    $('dist-news-list').innerHTML = d.items.length ? d.items.map(newsCard).join('')
      : '<div class="empty-state">No news here. Only published news with the chosen rating appears; change the filter or the rating in Settings.</div>';
    $('dist-news-total').textContent = `${d.total} news`;
    pager('dist-news-pager', d.total, S.page, (p) => { S.page = p; loadNews(); });
  }

  function pager(id, total, page, load) {
    const count = Math.max(1, Math.ceil(total / PAGE)), el = $(id);
    el.innerHTML = count > 1 ? `<button class="btn small" ${page ? '' : 'disabled'}>Previous</button><span>Page ${page + 1} of ${count}</span><button class="btn small" ${page + 1 < count ? '' : 'disabled'}>Next</button>` : '';
    const b = el.querySelectorAll('button');
    if (b.length) { b[0].onclick = () => load(page - 1); b[1].onclick = () => load(page + 1); }
  }

  /* WhatsApp queue */
  async function loadQueue() {
    const d = await api('/whatsapp/queue');
    if (!d || S.tab !== 'whatsapp') return;
    const link = d.channel_link;
    $('dist-pane').innerHTML = `<div class="notice soft">${h(d.note)} ${link ? `<a href="${safeUrl(link)}" target="_blank" rel="noopener noreferrer">Open your channel ↗</a>` : ''}</div>`
      + (d.items.length ? d.items.map((i) => `<div class="card dist-wa">
          <div class="dist-wa-head"><strong>${h(i.title)}</strong>${badge('Ready to post', 'warn')}</div>
          <textarea readonly rows="7" id="wa-text-${i.id}">${h(i.pack.text)}</textarea>
          <div class="row">
            <button class="btn small primary" data-dact="copy" data-id="${i.id}">Copy text</button>
            <a class="btn small" href="${safeUrl(i.pack.share_link)}" target="_blank" rel="noopener noreferrer">Open WhatsApp with this text</a>
            ${i.pack.image_url ? `<a class="btn small" href="${safeUrl(i.pack.image_url)}" target="_blank" rel="noopener noreferrer">Open image</a>` : ''}
            <span class="grow"></span>
            <button class="btn small" data-dact="wa-posted" data-id="${i.id}">Mark as posted</button>
            <button class="btn small quiet" data-dact="wa-skipped" data-id="${i.id}">Skip</button>
          </div></div>`).join('') : '<div class="card"><div class="empty-state">Nothing is waiting. New posts appear here when the bot prepares them.</div></div>');
  }

  /* history */
  async function loadHistory() {
    const pane = $('dist-pane');
    if (!pane.querySelector('#dist-history')) {
      pane.innerHTML = `<div class="toolbar"><select id="dist-hplat" aria-label="Platform"><option value="">All platforms</option><option value="telegram">Telegram</option></select>
        <button class="btn" data-dact="refresh">Refresh</button></div>
        <div class="card flush"><div class="scroll"><table class="table"><thead><tr><th>When</th><th>Platform</th><th>News</th><th>Result</th><th>By</th><th>Detail</th></tr></thead><tbody id="dist-history"></tbody></table></div>
        <div class="table-foot"><span id="dist-history-total"></span><div class="pager" id="dist-history-pager"></div></div></div>`;
      $('dist-hplat').value = S.platform;
    }
    const d = await api(`/history?platform=${S.platform}&limit=${PAGE}&offset=${S.histPage * PAGE}`);
    if (!d || S.tab !== 'history') return;
    $('dist-history').innerHTML = d.items.length ? d.items.map((e) => `<tr><td class="nowrap">${when(e.at)}</td><td>${e.platform === 'telegram' ? 'Telegram' : 'WhatsApp'}</td>
      <td class="headline">${h(cut(e.title, 90))} <span class="muted">#${e.news_id}</span></td><td>${badge(e.ok ? 'Success' : 'Failed', e.ok ? 'good' : 'bad')}</td><td>${h(e.trigger)}</td><td>${h(e.error || '')}</td></tr>`).join('')
      : '<tr><td colspan="6" class="empty">No publishing activity yet.</td></tr>';
    $('dist-history-total').textContent = `${d.total} entries`;
    pager('dist-history-pager', d.total, S.histPage, (p) => { S.histPage = p; loadHistory(); });
  }

  /* live activity */
  async function loadActivity() {
    const pane = $('dist-pane');
    if (!pane.querySelector('#dist-log')) pane.innerHTML = '<div class="card flush"><div id="dist-log" class="dist-log"></div></div>';
    const d = await api('/logs?limit=120');
    if (!d || S.tab !== 'activity') return;
    const kind = { ERROR: 'bad', WARNING: 'warn', INFO: 'info' };
    $('dist-log').innerHTML = d.items.length ? d.items.map((l) => `<div class="log-line"><span class="muted">${when(l.at)}</span><span>${badge(l.level.toLowerCase(), kind[l.level])}</span><span>${l.news_id ? `<span class="muted">#${l.news_id}</span> ` : ''}${h(l.message)}</span></div>`).join('')
      : '<div class="empty-state">No activity yet.</div>';
  }

  /* settings */
  const GROUPS = [
    ['Telegram', 'blue', ['dist_telegram_enabled', 'dist_telegram_bot_token', 'dist_telegram_chat_id', 'dist_telegram_send_image']],
    ['Schedule', 'violet', ['dist_interval_minutes', 'dist_max_per_run', 'dist_window_start', 'dist_window_end', 'dist_max_age_hours']],
    ['Retries and pace', 'amber', ['dist_max_retries', 'dist_retry_minutes', 'dist_delay_seconds']],
    ['Which news and which link', 'teal', ['dist_rating', 'dist_site_url', 'dist_article_path', 'dist_skip_default_image']],
  ];
  const HELP = {
    dist_telegram_bot_token: 'From @BotFather in Telegram. Stored encrypted and never shown again.',
    dist_telegram_chat_id: 'Your channel as @name, or its numeric id. The bot must be an administrator of the channel with permission to post.',
    dist_whatsapp_channel_link: 'Optional: your channel link, https://whatsapp.com/channel/… . WhatsApp offers no official way to post to a Channel automatically, so posts are prepared for you to send.',
    dist_rating: 'Select one or more ratings. Only published news matching the selected ratings is sent.',
    dist_max_age_hours: 'Automatic posting only considers news published within this many hours, so old news is never posted in bulk. You can still publish older news by hand.',
    dist_window_start: 'Both times empty means any time of day. Server time, 24-hour.', dist_article_path: 'Where an article lives on the website; {slug} is replaced by the article\'s slug.',
    dist_max_retries: 'Temporary problems (network, Telegram rate limits) are retried this many times; permission errors are not.',
  };

  function field(s, value) {
    if (s.type === 'multi_choice') {
      const selected = new Set(String(value || '').toUpperCase() === 'ALL'
        ? s.options : String(value || '').split(',').map((v) => v.trim().toUpperCase()));
      return `<div class="field"><span>${h(s.label)}</span>
        <div data-dkey="${h(s.key)}" data-multi-choice style="display:flex;gap:14px;flex-wrap:wrap;margin-top:8px">
          ${s.options.map((option) => `<label class="check" style="margin:0"><input type="checkbox" value="${h(option)}" ${selected.has(option) ? 'checked' : ''}><span>Rating ${h(option)}</span></label>`).join('')}
        </div>
        ${HELP[s.key] ? `<small>${h(HELP[s.key])}</small>` : ''}
      </div>`;
    }
    const a = `data-dkey="${h(s.key)}"`;
    let input;
    if (s.type === 'bool') input = `<select ${a}><option value="true" ${value === 'true' ? 'selected' : ''}>Yes</option><option value="false" ${value !== 'true' ? 'selected' : ''}>No</option></select>`;
    else if (s.type === 'choice') input = `<select ${a}>${s.options.map((o) => `<option ${o === value ? 'selected' : ''}>${h(o)}</option>`).join('')}</select>`;
    else if (s.type === 'int') input = `<input ${a} type="number" min="${s.options[0]}" max="${s.options[1]}" value="${h(value)}">`;
    else if (s.type === 'time') input = `<input ${a} type="time" value="${h(value)}">`;
    else if (s.type === 'secret') input = `<input ${a} type="password" autocomplete="new-password" value="" placeholder="${s.is_set ? 'A token is saved. Leave empty to keep it' : 'Paste the bot token'}">`;
    else input = `<input ${a} type="${s.type === 'url' ? 'url' : 'text'}" value="${h(value)}">`;
    return `<label class="field"><span>${h(s.label)}</span>${input}${HELP[s.key] ? `<small>${h(HELP[s.key])}</small>` : ''}</label>`;
  }

  async function loadSettings() {
    const d = await api('/config');
    if (!d || S.tab !== 'settings') return;
    S.cfg = d.values;
    const schema = Object.fromEntries(d.schema.map((s) => [s.key, s]));
    $('dist-pane').innerHTML = `<form id="dist-form"><div class="dist-groups">${GROUPS.map(([title, tone, keys]) => `<div class="card" data-tone="${tone}"><h2>${title}</h2>${keys.filter((k) => schema[k]).map((k) => field(schema[k], d.values[k])).join('')}
        ${title === 'Telegram' ? `<div class="row"><button type="button" class="btn small" data-dact="test-telegram">Test connection</button>
          <label class="check"><input type="checkbox" id="dist-test-send"> <span>also post a test message to the channel</span></label></div><div class="notice hidden" id="dist-test-telegram"></div>` : ''}
        ${title.startsWith('WhatsApp') ? '<div class="row"><button type="button" class="btn small" data-dact="test-whatsapp">Check setup</button></div><div class="notice hidden" id="dist-test-whatsapp"></div>' : ''}
      </div>`).join('')}</div><div class="row sticky"><button class="btn primary" type="submit">Save settings</button></div></form>`;
  }

  async function saveSettings(e) {
    e.preventDefault();
    const updates = {};
    let hasRating = true;
    document.querySelectorAll('#dist-form [data-multi-choice]').forEach((group) => {
      const values = Array.from(group.querySelectorAll('input[type="checkbox"]:checked')).map((input) => input.value);
      if (!values.length) { toast('Select at least one news rating', true); hasRating = false; return; }
      const value = values.join(',');
      if (value !== (S.cfg[group.dataset.dkey] || 'B')) updates[group.dataset.dkey] = value;
    });
    if (!hasRating) return;
    document.querySelectorAll('#dist-form [data-dkey]:not([data-multi-choice])').forEach((i) => {
      if (i.value !== (S.cfg[i.dataset.dkey] || '')) updates[i.dataset.dkey] = i.value.trim();
    });
    if (!Object.keys(updates).length) { toast('No changes to save'); return; }
    const d = await api('/config', { method: 'PUT', body: { updates } });
    if (d) { toast('Settings saved'); loadSettings(); refreshOverview(); }
  }

  /* ── preview ──────────────────────────────────────────── */
  async function preview(id) {
    const d = await api(`/news/${id}/preview`);
    if (!d) return;
    const n = d.news, t = d.telegram, w = d.whatsapp;
    $('modal-title').textContent = 'Preview before publishing';
    $('modal-body').innerHTML = `
      <div class="dist-preview">
        <div><h2>Telegram</h2>
          <div class="dist-bubble">${t.image_url ? `<img src="${safeUrl(t.image_url)}" alt="" onerror="this.remove()">` : ''}
            <strong>${h(n.title)}</strong><p>${h(cut(n.summary, 700))}</p>
            <a href="${safeUrl(n.url)}" target="_blank" rel="noopener noreferrer">🔗 Read the full story</a></div>
          <details><summary>Exact message (${t.html.length} of ${t.limit} characters)</summary><pre class="dist-raw">${h(t.html)}</pre></details></div>
      </div>
      <div class="row end"><button class="btn" data-dclose>Close</button>
        ${n.telegram.status !== 'published' ? `<button class="btn primary" data-dact="publish-telegram" data-id="${n.id}" data-close="1">Publish to Telegram</button>` : ''}</div>`;
    $('modal').classList.remove('hidden');
  }
  const closeModal = () => { $('modal').classList.add('hidden'); $('modal-body').innerHTML = ''; };

  /* ── actions ──────────────────────────────────────────── */
  async function publish(id, platforms) {
    const d = await api(`/news/${id}/publish`, { method: 'POST', body: { platforms } });
    if (d) toast(platforms.includes('telegram') ? 'Published to Telegram' : 'WhatsApp post prepared');
    refreshAll();
  }

  async function act(el) {
    const a = el.dataset.dact, id = Number(el.dataset.id);
    if (el.dataset.close) closeModal();
    if (a === 'start') {
      const tgEl = $('dist-plat-telegram'), waEl = $('dist-plat-whatsapp');
      if (tgEl && waEl) {
        await api('/config', { method: 'PUT', body: { updates: { dist_telegram_enabled: tgEl.checked ? 'true' : 'false', dist_whatsapp_enabled: waEl.checked ? 'true' : 'false' } } });
      }
      const d = await api('/bot/start', { method: 'POST' }); if (d) toast(d.message); refreshAll();
    }
    else if (a === 'stop' || a === 'pause' || a === 'resume') { const d = await api(`/bot/${a}`, { method: 'POST' }); if (d) toast(d.message); refreshAll(); }
    else if (a === 'run') { const d = await api('/bot/run', { method: 'POST' }); if (d) { toast('Run started'); setTimeout(refreshAll, 1500); } }
    else if (a === 'refresh') refreshAll();
    else if (a === 'preview') preview(id);
    else if (a === 'publish-telegram') publish(id, ['telegram']);
    else if (a === 'publish-whatsapp') publish(id, ['whatsapp']);
    else if (a === 'retry-telegram' || a === 'retry-whatsapp') { const d = await api(`/news/${id}/retry`, { method: 'POST', body: { platform: a.split('-')[1] } }); if (d) toast('Done'); refreshAll(); }
    else if (a === 'copy') {
      const area = $(`wa-text-${id}`);
      try { await navigator.clipboard.writeText(area.value); toast('Copied. Paste it into your WhatsApp channel.'); } catch (e) { area.select(); document.execCommand('copy'); toast('Copied'); }
    } else if (a === 'wa-posted' || a === 'wa-skipped') { const d = await api(`/news/${id}/whatsapp`, { method: 'POST', body: { status: a.slice(3) } }); if (d) toast(d.message); refreshAll(); }
    else if (a === 'test-telegram') {
      const box = $('dist-test-telegram');
      notice(box, 'Testing…');
      const d = await api('/test/telegram', { method: 'POST', body: { send_message: $('dist-test-send').checked } });
      if (!d) { box.classList.add('hidden'); return; }
      notice(box, d.success ? `Working: @${d.bot} can post to "${d.channel}"${d.message_id ? ' (test message sent)' : ''}.` : d.error, d.success ? 'good' : 'bad');
      refreshOverview();
    } else if (a === 'test-whatsapp') {
      const box = $('dist-test-whatsapp'), d = await api('/test/whatsapp', { method: 'POST' });
      if (d) notice(box, d.problem ? d.problem : `${d.note}${d.valid_link ? ' Channel link looks valid.' : ' No channel link saved yet.'}`, d.problem ? 'bad' : 'good');
    }
  }

  /* ── wiring ───────────────────────────────────────────── */
  function wire() {
    const root = $('dist-root');
    root.addEventListener('click', (e) => {
      const tab = e.target.closest('[data-dtab]');
      if (tab) return setTab(tab.dataset.dtab);
      const el = e.target.closest('[data-dact]');
      if (el) act(el);
    });
    root.addEventListener('change', async (e) => {
      if (e.target.id === 'dist-auto') { const d = await api('/bot/auto', { method: 'POST', body: { enabled: e.target.checked } }); if (d) toast(d.message); refreshAll(); }
      else if (e.target.id === 'dist-plat-telegram' || e.target.id === 'dist-plat-whatsapp') {
        const key = e.target.id === 'dist-plat-telegram' ? 'dist_telegram_enabled' : 'dist_whatsapp_enabled';
        const d = await api('/config', { method: 'PUT', body: { updates: { [key]: e.target.checked ? 'true' : 'false' } } });
        if (d) toast(`${e.target.id === 'dist-plat-telegram' ? 'Telegram' : 'WhatsApp'} ${e.target.checked ? 'enabled' : 'disabled'}`);
        refreshAll();
      }
      else if (e.target.id === 'dist-filter') { S.filter = e.target.value; S.page = 0; loadNews(); }
      else if (e.target.id === 'dist-hplat') { S.platform = e.target.value; S.histPage = 0; loadHistory(); }
    });
    let t; root.addEventListener('input', (e) => { if (e.target.id === 'dist-search') { clearTimeout(t); t = setTimeout(() => { S.search = e.target.value.trim(); S.page = 0; loadNews(); }, 350); } });
    root.addEventListener('submit', (e) => { if (e.target.id === 'dist-form') saveSettings(e); });
    document.addEventListener('click', (e) => {            // buttons inside the preview dialog
      if (e.target.closest('[data-dclose]')) closeModal();
      else { const el = e.target.closest('#modal-body [data-dact]'); if (el) act(el); }
    });
  }

  async function refreshAll() {
    if (document.body.dataset.view !== 'distribution') return;
    await refreshOverview();
    if (S.tab !== 'settings') loadTab();
  }

  function show() {
    if (!S.built) { build(); wire(); }
    setTab(S.tab);
    refreshOverview();
    clearInterval(S.timer);
    S.timer = setInterval(() => {
      if (document.body.dataset.view !== 'distribution') { clearInterval(S.timer); return; }
      const typing = ['INPUT', 'SELECT', 'TEXTAREA'].includes((document.activeElement || {}).tagName);
      refreshOverview();
      if (!typing && S.tab !== 'settings' && $('modal').classList.contains('hidden')) loadTab();
    }, 6000);
  }

  window.Distribution = { show };
})();
