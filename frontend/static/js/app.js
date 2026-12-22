/* NewsFlow dashboard. Everything that comes from news sites is escaped before it reaches the DOM. */
(function () {
  'use strict';

  const API = '/api/v1';
  const PAGE = 25;
  const $ = (id) => document.getElementById(id);
  const h = (v) => (v === null || v === undefined ? '' : String(v))
    .replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const safeUrl = (u) => (/^https?:\/\//i.test(u || '') ? h(u) : '#');
  const when = (iso) => (iso ? new Date(iso).toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—');
  const cut = (s, n) => (s && s.length > n ? `${s.slice(0, n)}…` : s || '');
  const badge = (text, kind) => `<span class="badge ${kind || ''}">${h(text)}</span>`;
  const kv = (rows) => rows.map(([k, v]) => `<dt>${h(k)}</dt><dd>${h(v === null || v === undefined || v === '' ? '—' : v)}</dd>`).join('');
  const emptyRow = (cols, text) => `<tr><td colspan="${cols}" class="empty">${h(text)}</td></tr>`;
  const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

  let token = localStorage.getItem('nse_token') || '';
  let view = 'overview';
  let timer = null;
  let openItemId = null;
  let sites = [];
  const pages = { approvals: 0, news: 0 };

  /* ── API ──────────────────────────────────────────────── */
  const headers = () => ({ 'Content-Type': 'application/json', Authorization: `Bearer ${token}` });

  async function request(path, options = {}) {
    let response;
    try { response = await fetch(API + path, { headers: headers(), ...options }); } catch (e) { toast('Cannot reach the server', true); return null; }
    if (response.status === 401) { signOut(); return null; }
    return response;
  }

  async function api(path, options) {
    const response = await request(path, options);
    if (!response) return null;
    let data = {};
    try { data = await response.json(); } catch (e) { /* empty body */ }
    if (!response.ok) {
      const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join('; ') : data.detail;
      toast(detail || `Request failed (${response.status})`, true);
      return null;
    }
    return data;
  }
  const get = (path) => api(`/automation${path}`);
  const post = (path, body) => api(`/automation${path}`, { method: 'POST', body: body ? JSON.stringify(body) : undefined });
  const put = (path, body) => api(`/automation${path}`, { method: 'PUT', body: JSON.stringify(body) });

  let toastTimer;
  function toast(message, bad) {
    const el = $('toast');
    el.textContent = message;
    el.className = `toast${bad ? ' bad' : ''}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), 4500);
  }

  function notice(id, text, kind) {
    const el = $(id);
    el.className = `notice ${kind || ''}`;
    el.textContent = text;
  }

  /* ── session ──────────────────────────────────────────── */
  function showLogin() {
    $('app').classList.add('hidden');
    $('login-screen').classList.remove('hidden');
    stopProgress();
    closeModal();
  }

  function signOut() {
    if (token) fetch(`${API}/auth/logout`, { method: 'POST', headers: headers() }).catch(() => {});
    token = '';
    localStorage.removeItem('nse_token');
    clearInterval(timer);
    showLogin();
  }

  function start(user) {
    $('login-screen').classList.add('hidden');
    $('app').classList.remove('hidden');
    $('user-name').textContent = `${user.first_name || ''} ${user.last_name || ''}`.trim() || user.email;
    $('user-role').textContent = user.role || '';
    showView(view);
    clearInterval(timer);
    timer = setInterval(tick, 8000);
  }

  $('login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const button = $('login-btn'), error = $('login-error');
    error.classList.add('hidden');
    button.disabled = true;
    try {
      const r = await fetch(`${API}/auth/login`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: $('login-email').value.trim(), password: $('login-password').value }) });
      const data = await r.json().catch(() => ({}));
      if (r.ok) {
        token = data.token;
        localStorage.setItem('nse_token', token);
        $('login-password').value = '';
        start(data.user);
      } else {
        error.textContent = data.detail || 'Sign in failed';
        error.classList.remove('hidden');
      }
    } catch (err) {
      error.textContent = 'Cannot reach the server';
      error.classList.remove('hidden');
    }
    button.disabled = false;
  });
  $('logout-btn').addEventListener('click', signOut);

  /* ── navigation ───────────────────────────────────────── */
  const VIEWS = {
    overview: ['Overview', () => loadOverviewLists()], approvals: ['Approvals', () => loadApprovals()], news: ['News', () => loadNews()],
    websites: ['Websites', () => loadWebsites()], history: ['History', () => loadHistory()], settings: ['Settings', () => loadSettings()],
    distribution: ['News Distribution Bot', () => window.Distribution && window.Distribution.show()],
    whatsapp: ['WhatsApp Automation', () => window.WhatsAppAutomation && window.WhatsAppAutomation.show()],
  };

  function showView(name) {
    view = name;
    document.querySelectorAll('.nav-item').forEach((n) => n.classList.toggle('active', n.dataset.view === name));
    document.querySelectorAll('.view').forEach((v) => v.classList.toggle('active', v.id === `view-${name}`));
    $('page-title').textContent = VIEWS[name][0];
    document.body.dataset.view = name;
    $('content').scrollTop = 0;
    loadOverview();
    VIEWS[name][1]();
  }
  $('nav').addEventListener('click', (e) => { const item = e.target.closest('.nav-item'); if (item) showView(item.dataset.view); });
  document.querySelectorAll('[data-refresh]').forEach((b) => b.addEventListener('click', () => showView(view)));

  function tick() {
    if (!token) return;
    loadOverview();
    const idle = $('modal').classList.contains('hidden');
    if (view === 'overview' && idle) loadOverviewLists();
    if (view === 'news' && idle) loadNews();
    if (view === 'approvals' && idle && !document.querySelector('.pick:checked')) loadApprovals();
    if (view === 'websites' && idle && !['INPUT', 'SELECT', 'TEXTAREA'].includes((document.activeElement || {}).tagName)) loadWebsites();
  }

  /* ── overview & scheduler ─────────────────────────────── */
  /* ── progress of a run ────────────────────────────────── */
  let fast = null;          // quick refresh while something is running
  let expecting = 0;        // a run was just requested; wait this long for it to appear
  let wasRunning = false;
  let hideTimer;

  function drawProgress(percent, phase, detail, kind) {
    clearTimeout(hideTimer);
    $('progress').className = `progress ${kind || ''}`;
    $('progress-phase').textContent = phase;
    $('progress-detail').textContent = detail || '';
    $('progress-percent').textContent = `${percent}%`;
    $('progress-fill').style.width = `${percent}%`;
    $('progress-track').setAttribute('aria-valuenow', percent);
    $('hero-run').classList.remove('hidden');
    $('hero-run').className = `hero-run ${kind || ''}`;
    $('hero-phase').textContent = phase;
    $('hero-detail').textContent = detail || '';
    $('hero-percent').textContent = `${percent}%`;
    $('hero-fill').style.width = `${percent}%`;
  }

  function stopProgress() {
    clearInterval(fast);
    fast = null;
    expecting = 0;
    wasRunning = false;
    $('progress').classList.add('hidden');
    $('hero-run').classList.add('hidden');
  }

  function expectRun(label) {
    expecting = Date.now() + 15000;
    drawProgress(1, label, 'Preparing…');
    if (!fast) fast = setInterval(loadOverview, 1200);
  }

  function showProgress(d) {
    const running = d.worker.status === 'running';
    if (running) {
      const p = d.progress || {};
      drawProgress(p.percent || 3, p.phase || 'Working', p.detail || '');
      wasRunning = true;
      expecting = 0;
      if (!fast) fast = setInterval(loadOverview, 1200);
      return;
    }
    if (expecting > Date.now() && !wasRunning) return;
    if (!wasRunning && !expecting) return;
    const run = d.worker.last_run || {};
    const failed = run.error || run.ai_blocked;
    drawProgress(100, failed ? 'Stopped with a problem' : run.cancelled ? 'Run cancelled' : 'Run finished',
      run.ai_blocked || run.error || `${run.new || 0} new, ${run.published || 0} published, ${(run.duplicates || 0) + (run.already_uploaded || 0)} duplicates, ${run.filtered || 0} filtered`,
      failed ? 'failed' : 'done');
    clearInterval(fast);
    fast = null;
    expecting = 0;
    wasRunning = false;
    hideTimer = setTimeout(() => { $('progress').classList.add('hidden'); $('hero-run').classList.add('hidden'); }, 9000);
    if (view !== 'settings' && $('modal').classList.contains('hidden')) VIEWS[view][1]();
  }

  /* ── AI account errors ────────────────────────────────── */
  let aiError = null;

  function showAiError(problem) {
    showModal(problem.title, `<div class="notice bad">${h(problem.fix)}</div>
      <p class="muted">${problem.blocking === false ? 'The article is retried automatically on a later run.' : 'News stays queued and is written automatically once this is fixed.'}</p>
      <details class="section" open><summary>Exact message from the provider</summary><div class="error-detail">${h(problem.detail)}</div></details>
      <div class="row section"><button class="btn primary" data-goto="settings">Open AI settings</button><button class="btn" data-ai-test>Test connection</button></div>`);
  }

  function announceAiError(problem) {
    aiError = problem;
    if (!problem) return;
    const key = `${problem.code}|${problem.at}`;
    let seen = '';
    try { seen = localStorage.getItem('ai_error_seen') || ''; } catch (e) { /* storage unavailable */ }
    if (key !== seen && $('modal').classList.contains('hidden')) {
      try { localStorage.setItem('ai_error_seen', key); } catch (e) { /* storage unavailable */ }
      showAiError(problem);
    }
  }

  /* the four numbers; a click opens the matching list */
  const SKIPPED = ['duplicate', 'already_uploaded', 'restricted', 'invalid', 'low_score', 'legal_review', 'rejected', 'cancelled', 'expired'];
  const SKIP_NAMES = { duplicate: 'duplicates', already_uploaded: 'already on site', restricted: 'paywalled', invalid: 'filtered', low_score: 'low score drafts', legal_review: 'drafts to review', rejected: 'rejected', cancelled: 'cancelled', expired: 'expired' };

  async function loadOverview() {
    const d = await get('/overview');
    if (!d) return;
    const s = d.scheduler, w = d.worker, sys = d.system, running = w.status === 'running';
    $('sched-pill').className = `pill ${running ? 'busy' : s.enabled ? 'on' : ''}`;
    $('sched-text').textContent = running ? 'Working' : s.enabled ? 'Scheduler on' : 'Scheduler stopped';
    $('btn-start').classList.toggle('hidden', s.enabled);
    $('btn-stop').classList.toggle('hidden', !s.enabled);
    $('btn-cancel').classList.toggle('hidden', !running);
    $('btn-run').disabled = running;

    const n = (o, ...keys) => keys.reduce((total, k) => total + (o[`wf1_${k}`] || 0), 0);
    const pending = n(d.counts, 'pending');
    $('approval-count').textContent = pending;
    $('approval-count').classList.toggle('hidden', !pending);
    const manual = sys.approval_mode === 'manual';
    document.querySelector('[data-view="approvals"]').classList.toggle('hidden', !manual && !pending && view !== 'approvals');

    /* status card */
    $('hero').dataset.state = running ? 'running' : s.enabled ? 'on' : 'off';
    $('hero-title').textContent = running ? 'Scheduler is working' : s.enabled ? 'Scheduler is on' : 'Scheduler is stopped';
    const next = s.next_check ? `Next website check ${when(s.next_check)}` : '';
    $('hero-sub').textContent = running ? 'Collecting, checking and writing news. This page updates by itself.'
      : s.enabled ? `${next ? `${next} · ` : ''}${d.sources.enabled} website${d.sources.enabled === 1 ? '' : 's'} on, each on its own schedule${manual ? ' · approval is manual' : ''}`
      : 'No websites are being checked. Press Start scheduler (top right) to begin. Articles you approve are still written, given their image and published.';

    /* the numbers (last 24 hours) */
    const skipped = SKIPPED.reduce((total, k) => total + (d.counts_24h[`wf1_${k}`] || 0), 0);
    const reasons = SKIPPED.map((k) => [d.counts_24h[`wf1_${k}`] || 0, SKIP_NAMES[k]]).filter(([c]) => c).sort((a, b) => b[0] - a[0]).slice(0, 3).map(([c, name]) => `${c} ${name}`).join(' · ');
    const attention = n(d.counts_24h, 'failed', 'extract_failed') + n(d.counts, 'retry', 'extract_retry');
    $('stats').innerHTML = [
      ['Collected', d.collected_24h, 'new articles found', 'blue', ''],
      ['Published', n(d.counts_24h, 'published'), 'written and filed', 'green', 'published'],
      ['Skipped', skipped, reasons || 'nothing skipped', 'violet', ''],
      ['Needs attention', attention, attention ? 'failed or retrying' : 'all good', attention ? 'red' : 'teal', attention ? 'failed' : ''],
    ].map(([label, value, sub, tone, goto]) => `<${goto ? 'button' : 'div'} class="stat" data-tone="${tone}" ${goto ? `data-news-group="${goto}"` : ''}><span>${label} <em>last 24 h</em></span><strong>${value}</strong><small>${h(sub)}</small></${goto ? 'button' : 'div'}>`).join('');

    /* only what blocks the work; setup tips are one quiet line */
    const warnings = [];
    if (sys.ai_error) warnings.push([`${sys.ai_error.title}. ${sys.ai_error.fix}`, 'bad', true]);
    if (!sys.ai_generation_enabled) warnings.push(['AI writing is switched off in Settings, so news will wait.', 'bad']);
    else if (!sys.ai_key_configured && !sys.ai_error) warnings.push([`No API key is saved for ${sys.ai_provider}. Add one in Settings.`, 'bad']);
    if (!d.sources.enabled) warnings.push(['No website is switched on. Open Websites to turn some on.', 'bad']);
    const tips = [!sys.sitemap_configured && 'your website sitemap', !sys.image_path_configured && 'the image folder'].filter(Boolean);
    if (tips.length) warnings.push([`Optional setup in Settings: ${tips.join(' and ')}.`, 'soft']);
    $('warnings').innerHTML = warnings.map(([text, kind, details]) => `<div class="notice ${kind || ''}">${h(text)}${details ? '<button class="btn small" data-ai-details>Details</button>' : ''}</div>`).join('');

    /* one quiet line instead of the System and Last run lists */
    const run = w.last_run;
    const last = run ? `Last run ${when(w.heartbeat)}: ${run.new || 0} new, ${run.published || 0} published, ${(run.duplicates || 0) + (run.already_uploaded || 0) + (run.filtered || 0) + (run.restricted || 0)} skipped${run.error ? ' (error)' : ''}` : 'No run yet';
    $('foot-line').textContent = `${sys.database ? 'Database connected' : 'Database NOT connected'} · AI: ${sys.ai_provider}${sys.ai_key_configured ? '' : ' (no key)'} · ${last} · ${sys.disk_free_gb} GB free`;
    showProgress(d);
    announceAiError(sys.ai_error);
  }

  /* latest news and the websites, refreshed less often than the status */
  async function loadOverviewLists() {
    const [items, list] = await Promise.all([get('/items?limit=8'), get('/sources')]);
    if (items) {
      $('latest').innerHTML = items.items.length ? items.items.map((i) => `<button class="feed-row" data-open="${i.id}">
        <span class="feed-main"><span class="feed-title">${h(i.rewritten_title || i.title)}</span>
        <span class="feed-meta">${h(i.source_name)}${i.category ? ` · ${h(i.category)}` : ''} · ${when(i.updated_at)}</span></span>
        <span class="feed-side">${i.score === null || i.score === undefined ? '' : grade(i)}${statusBadge(i)}</span></button>`).join('')
        : '<div class="empty-state">No news yet. Press <b>Start scheduler</b> or <b>Run now</b>.</div>';
    }
    if (list) {
      sites = list.sources;
      const on = sites.filter((x) => x.enabled);
      const dot = (x) => (x.schedule && x.schedule.running ? 'busy' : !x.health ? 'idle' : x.health.ok ? 'ok' : 'bad');
      $('site-mini').innerHTML = on.length ? on.slice(0, 7).map((x) => `<div class="mini-site"><i class="dot ${dot(x)}"></i>
        <div><div class="mini-name">${h(x.name)}</div><div class="feed-meta">every ${everyText(x.schedule.interval_minutes)} · ${x.health ? `last ${when(x.health.checked_at)}` : 'not checked yet'}</div></div>
        <span class="feed-meta">${x.health && x.health.ok ? `+${x.health.new} new` : x.health ? 'failing' : ''}</span></div>`).join('')
        + (on.length > 7 ? `<div class="mini-more">and ${on.length - 7} more</div>` : '')
        : '<div class="empty-state">No website is on.</div>';
    }
  }

  $('btn-start').addEventListener('click', async () => {
    expectRun('Starting scheduler');
    const d = await post('/scheduler/start');
    if (!d) { stopProgress(); return; }
    toast(d.message);
    loadOverview();
  });
  $('btn-stop').addEventListener('click', async () => { const d = await post('/scheduler/stop'); if (d) { toast(d.message); loadOverview(); } });
  $('btn-run').addEventListener('click', async () => {
    expectRun('Starting run');
    const d = await post('/run');
    if (!d) { stopProgress(); return; }
    toast(d.message);
    loadOverview();
  });
  $('btn-cancel').addEventListener('click', async () => { const d = await post('/run/cancel'); if (d) toast(d.message); });

  /* ── news lists ───────────────────────────────────────── */
  const STATUS = {
    wf1_pending: ['Awaiting approval', 'warn'], wf1_approved: ['Approved', 'info'], wf1_processing: ['Processing', 'info'], wf1_retry: ['Will retry', 'warn'],
    wf1_published: ['Published', 'good'], wf1_duplicate: ['Duplicate', 'dup'], wf1_already_uploaded: ['Already on website', 'dup'], wf1_restricted: ['Paywalled', 'bad'],
    wf1_invalid: ['Unusable content', ''], wf1_low_score: ['Draft · low score', 'info'], wf1_legal_review: ['Draft · needs review', 'warn'], wf1_rejected: ['Rejected', ''], wf1_cancelled: ['Cancelled', ''], wf1_expired: ['Expired', ''],
    wf1_deleted: ['Deleted', ''], wf1_failed: ['Failed', 'bad'], wf1_extract_failed: ['Extraction failed', 'bad'], wf1_extract_retry: ['Retrying', 'warn'],
  };
  const statusBadge = (i) => {
    if (i.status === 'wf1_published' && i.website_status && i.website_status !== 'published') return badge('Uploaded as draft', 'info');
    if (i.status === 'wf1_invalid' && /^filtered/i.test(i.error || '')) return badge('Filtered headline');
    return badge(...(STATUS[i.status] || [i.status, '']));
  };
  const grade = (i) => (i.score === null || i.score === undefined ? '—'
    : `<span class="grade"><b class="${h(i.grade === 'NOISE' ? 'D' : i.grade)}">${h(i.grade === 'NOISE' ? 'D' : i.grade)}</b>${h(i.score)}</span>`);

  function pager(id, total, page, load) {
    const count = Math.max(1, Math.ceil(total / PAGE));
    const el = $(id);
    el.innerHTML = count > 1 ? `<button class="btn small" ${page ? '' : 'disabled'}>Previous</button><span>Page ${page + 1} of ${count}</span><button class="btn small" ${page + 1 < count ? '' : 'disabled'}>Next</button>` : '';
    const buttons = el.querySelectorAll('button');
    if (buttons.length) { buttons[0].onclick = () => load(page - 1); buttons[1].onclick = () => load(page + 1); }
  }

  async function loadApprovals(page = pages.approvals) {
    const d = await get(`/items?group=approval&limit=${PAGE}&offset=${page * PAGE}`);
    if (!d) return;
    if (page && !d.items.length) { loadApprovals(page - 1); return; }
    pages.approvals = page;
    $('approve-all').checked = false;
    $('approvals-body').innerHTML = d.items.length ? d.items.map((i) => `<tr>
      <td class="tight"><input type="checkbox" class="pick" value="${i.id}" aria-label="Select"></td>
      <td class="headline"><button class="link" data-open="${i.id}">${h(i.title)}</button><div class="sub"><a href="${safeUrl(i.url)}" target="_blank" rel="noopener noreferrer">Original article ↗</a></div></td>
      <td>${h(i.source_name)}</td><td>${h(i.category || '—')}</td><td class="nowrap">${when(i.published || i.created_at)}</td>
      <td class="tight"><div class="row" style="flex-wrap:nowrap"><button class="btn small primary" data-act="approve" data-id="${i.id}">Approve</button><button class="btn small danger" data-act="reject" data-id="${i.id}">Reject</button></div></td></tr>`).join('')
      : emptyRow(6, 'Nothing is waiting for approval.');
    $('approvals-total').textContent = `${d.total} waiting`;
    pager('approvals-pager', d.total, page, loadApprovals);
  }
  $('approve-all').addEventListener('change', (e) => document.querySelectorAll('.pick').forEach((c) => { c.checked = e.target.checked; }));
  const picked = () => [...document.querySelectorAll('.pick:checked')].map((c) => Number(c.value));
  $('approve-selected').addEventListener('click', () => act('approve', picked()));
  $('reject-selected').addEventListener('click', () => act('reject', picked()));

  /* ── generated news: article, picture, category, delete ───────────── */
  const selected = new Set();
  let newsRows = new Map();
  const DRAFT_STATUSES = ['wf1_low_score', 'wf1_legal_review'];
  const isDraft = (i) => DRAFT_STATUSES.includes(i.status) || (i.status === 'wf1_published' && i.website_status && i.website_status !== 'published');
  const liveOnSite = (i) => i.upload && i.website_status === 'published';

  function newsThumb(i) {
    if (i.image_file) return `<img class="news-thumb" loading="lazy" src="/media/generated/${h(i.image_file)}" alt="" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'news-thumb ph',textContent:'Image missing'}))">`;
    const text = i.image_pending ? 'Image after approval' : i.upload ? 'Website default image' : i.rewritten_title ? 'No image' : 'Not written yet';
    return `<div class="news-thumb ph" title="${h(text)}"><span>${h(text)}</span></div>`;
  }

  function newsRow(i) {
    const stocks = (i.stocks || []).slice(0, 4).map((s) => `<span class="chip stock">${h(s)}</span>`).join('');
    const written = Boolean(i.rewritten_title);
    const catList = Array.isArray(i.categories) && i.categories.length
      ? i.categories
      : (i.category ? [{ label: i.category, is_primary: true }] : []);
    const catChips = catList.map((c) => `<span class="chip cat${c.is_primary ? ' primary-cat' : ''}" title="${h(i.category_method ? `Placed by ${i.category_method}` : 'Section')}">${h(c.label || (c.subcategory ? `${c.category} › ${c.subcategory}` : c.category))}</span>`).join('');
    return `<article class="news-row${selected.has(i.id) ? ' picked' : ''}">
      <input type="checkbox" class="pick-news" value="${i.id}" aria-label="Select this news" ${selected.has(i.id) ? 'checked' : ''}>
      <button class="news-thumb-btn" data-open="${i.id}" aria-label="Open">${newsThumb(i)}</button>
      <div class="news-main">
        <button class="link news-title" data-open="${i.id}">${h(i.rewritten_title || i.title)}</button>
        <p class="news-summary">${written ? h(cut(i.summary, 230)) : '<span class="muted">The article has not been written yet. Source headline shown.</span>'}</p>
        <div class="news-meta">
          ${catChips}
          ${i.classification_status === 'uncertain' ? '<span class="chip warn" title="Classification needs review">Needs review</span>' : ''}
          ${i.ai_category ? `<span class="chip ai" title="Category chosen by the AI">${h(i.ai_category)}</span>` : ''}
          ${stocks}${i.sector ? `<span class="chip">${h(i.sector)}</span>` : ''}
          <span class="muted">${h(i.source_name)} · ${when(i.updated_at)}</span>
        </div>
        ${i.error && !written ? `<div class="news-note">${h(cut(i.error, 140))}</div>` : ''}
      </div>
      <div class="news-side">
        <div class="news-state">${statusBadge(i)}${grade(i)}</div>
        <div class="news-actions">
          <button class="btn small" data-open="${i.id}">View</button>
          ${isDraft(i) ? `<button class="btn small primary" data-act="publish" data-id="${i.id}">Publish</button>` : ''}
          <button class="btn small danger" data-delete="${i.id}">Delete</button>
        </div>
      </div>
    </article>`;
  }

  function updateBulkBar() {
    const n = selected.size;
    $('news-bulk').classList.toggle('hidden', !n);
    $('bulk-count').textContent = `${n} selected`;
    $('bulk-publish').classList.toggle('hidden', ![...selected].some((id) => newsRows.get(id) && isDraft(newsRows.get(id))));
    const all = $('news-all'), onPage = [...newsRows.keys()];
    all.checked = onPage.length > 0 && onPage.every((id) => selected.has(id));
    all.indeterminate = !all.checked && onPage.some((id) => selected.has(id));
  }

  async function loadNews(page = pages.news) {
    const q = new URLSearchParams({ limit: PAGE, offset: page * PAGE });
    if ($('news-group').value) q.set('group', $('news-group').value);
    if ($('news-source').value) q.set('source', $('news-source').value);
    if ($('news-search').value.trim()) q.set('search', $('news-search').value.trim());
    const [d, list] = await Promise.all([get(`/items?${q}`), sites.length ? null : get('/sources')]);
    if (list) { sites = list.sources; fillSourceFilter(); }
    if (!d) return;
    if (page !== pages.news) selected.clear();
    pages.news = page;
    newsRows = new Map(d.items.map((i) => [i.id, i]));
    [...selected].forEach((id) => { if (!newsRows.has(id)) selected.delete(id); });
    $('news-list').innerHTML = d.items.length ? d.items.map(newsRow).join('') : '<div class="empty-state">No news matches. Change the filter, or wait for the next run.</div>';
    $('news-total').textContent = `${d.total} item${d.total === 1 ? '' : 's'}`;
    pager('news-pager', d.total, page, loadNews);
    updateBulkBar();
  }

  document.addEventListener('change', (e) => {
    if (e.target.id === 'news-all') {
      newsRows.forEach((_, id) => (e.target.checked ? selected.add(id) : selected.delete(id)));
      document.querySelectorAll('.pick-news').forEach((c) => { c.checked = e.target.checked; c.closest('.news-row').classList.toggle('picked', e.target.checked); });
      updateBulkBar();
    } else if (e.target.classList.contains('pick-news')) {
      const id = Number(e.target.value);
      if (e.target.checked) selected.add(id); else selected.delete(id);
      e.target.closest('.news-row').classList.toggle('picked', e.target.checked);
      updateBulkBar();
    }
  });

  /* delete one or many: the dialog says exactly what will be removed */
  let pendingDelete = [];
  function confirmDelete(ids) {
    const rows = ids.map((id) => newsRows.get(id) || { id, title: `News #${id}` });
    const onSite = rows.filter((i) => i.upload);
    const live = rows.filter(liveOnSite).length;
    pendingDelete = ids;
    const names = rows.slice(0, 4).map((i) => `<li>${h(cut(i.rewritten_title || i.title, 90))}</li>`).join('') + (rows.length > 4 ? `<li class="muted">and ${rows.length - 4} more</li>` : '');
    showModal(rows.length === 1 ? 'Delete this news?' : `Delete ${rows.length} news items?`, `
      <ul class="delete-list">${names}</ul>
      <p class="muted">The article, its image and its record in this dashboard are removed. This cannot be undone. The same story is not collected again.</p>
      ${onSite.length ? `<label class="check delete-site"><input type="checkbox" id="delete-site" checked>
        <span><b>Also delete from the website</b><br><small>${onSite.length} of these ${onSite.length === 1 ? 'is' : 'are'} on your website (${live} live, ${onSite.length - live} draft${onSite.length - live === 1 ? '' : 's'}). Only articles this dashboard created are removed.</small></span></label>` : ''}
      ${live ? '<div class="notice bad">Live articles will disappear from your website.</div>' : ''}
      <div class="row end"><button class="btn" data-close-modal>Cancel</button><button class="btn danger" id="delete-go">Delete ${rows.length === 1 ? '' : rows.length}</button></div>`);
  }

  async function runDelete() {
    const box = $('delete-site');
    const button = $('delete-go');
    button.disabled = true;
    button.textContent = 'Deleting…';
    const d = await post('/items/delete', { ids: pendingDelete, remove_from_website: box ? box.checked : false });
    closeModal();
    if (!d) return;
    toast(d.errors.length ? `${d.message}. ${d.errors.length} could not be deleted: ${d.errors[0]}` : d.message, Boolean(d.errors.length && !d.deleted));
    pendingDelete.forEach((id) => selected.delete(id));
    showViewData();
  }

  $('bulk-delete').addEventListener('click', () => confirmDelete([...selected]));
  $('bulk-publish').addEventListener('click', () => act('publish', [...selected].filter((id) => newsRows.get(id) && isDraft(newsRows.get(id)))));
  $('bulk-clear').addEventListener('click', () => { selected.clear(); loadNews(pages.news); });
  document.addEventListener('click', (e) => {
    if (e.target.closest('[data-close-modal]')) closeModal();
    else if (e.target.closest('#delete-go')) runDelete();
    else if (e.target.closest('[data-delete]')) confirmDelete([Number(e.target.closest('[data-delete]').dataset.delete)]);
  });
  function fillSourceFilter() {
    const select = $('news-source'), value = select.value;
    select.innerHTML = '<option value="">All websites</option>' + sites.map((s) => `<option value="${h(s.id)}">${h(s.name)}</option>`).join('');
    select.value = value;
  }
  ['news-group', 'news-source'].forEach((id) => $(id).addEventListener('change', () => loadNews(0)));
  $('news-search').addEventListener('input', debounce(() => loadNews(0), 400));

  /* ── one news item ────────────────────────────────────── */
  function actionsFor(i) {
    const list = [];
    if (i.status === 'wf1_pending') list.push(['approve', 'Approve', 'primary'], ['reject', 'Reject', 'danger']);
    if ((i.status === 'wf1_published' && i.website_status && i.website_status !== 'published') || ['wf1_low_score', 'wf1_legal_review'].includes(i.status)) list.push(['publish', 'Publish on website', 'primary']);
    if (['wf1_approved', 'wf1_retry', 'wf1_extract_retry'].includes(i.status)) list.push(['cancel', 'Cancel', 'danger']);
    if (['wf1_failed', 'wf1_retry', 'wf1_cancelled', 'wf1_extract_failed', 'wf1_extract_retry', 'wf1_restricted', 'wf1_invalid'].includes(i.status)) list.push(['retry', 'Retry', 'primary']);
    if (['wf1_duplicate', 'wf1_already_uploaded', 'wf1_low_score', 'wf1_legal_review', 'wf1_rejected', 'wf1_expired'].includes(i.status)) list.push(['override', 'Send for approval again', '']);
    list.push(['delete', 'Delete', 'danger']);
    return list.map(([a, label, kind]) => (a === 'delete' ? `<button class="btn small danger" data-delete="${i.id}">Delete</button>` : `<button class="btn small ${kind}" data-act="${a}" data-id="${i.id}">${label}</button>`)).join('');
  }

  let taxonomyCache = null;
  async function loadTaxonomy() {
    if (!taxonomyCache) taxonomyCache = await get('/taxonomy');
    return taxonomyCache || { categories: [], subcategories: [] };
  }

  async function openItem(id) {
    const [i, tax] = await Promise.all([get(`/items/${id}`), loadTaxonomy()]);
    if (!i) return;
    const m = i.mapping || {}, up = i.upload, img = i.image || {}, imgStep = (i.steps || {}).image || {};
    newsRows.set(i.id, i);
    const assignedCats = Array.isArray(i.categories) && i.categories.length
      ? i.categories.map((c) => ({
          category_id: c.category_id,
          category: c.category,
          subcategory: c.subcategory || '',
          sub_category_id: c.sub_category_id || null,
          is_primary: Boolean(c.is_primary),
        }))
      : [];
    const catDisplay = assignedCats.length
      ? assignedCats.map((c) => (c.subcategory ? `${c.category} › ${c.subcategory}` : c.category)).join(', ')
      : i.category;
    const steps = Object.entries(i.steps).map(([name, s]) => `<span title="${h(s.detail)}">${badge(`${name}: ${s.state}`, { done: 'good', running: 'info', failed: 'bad' }[s.state])}</span>`).join('');
    const imgStatus = img.provider
      ? badge(`Provider: ${img.provider}`, img.provider === 'card' && img.note ? 'warn' : 'good')
      : (i.image_pending ? badge('Pending approval', 'info') : badge(imgStep.state ? `Image: ${imgStep.state}` : 'No image yet'));
    const imgSize = img.width && img.height ? `${img.width} × ${img.height} (3:2)` : '768 × 512 (3:2)';
    const imgNotice = img.note || (up && up.image_note) || (imgStep.state === 'failed' ? imgStep.detail : '');
    showModal(`News #${i.id}`, `
      <div class="row">${statusBadge(i)} ${grade(i)} ${actionsFor(i)} <a href="${safeUrl(i.url)}" target="_blank" rel="noopener noreferrer">Original article ↗</a></div>
      <dl class="kv section">${kv([['Website', i.source_name], ['Published under', catDisplay ? `${catDisplay}${i.category_method ? ` (${i.category_method})` : ''}` : ''], ['Access', `${i.access || '—'}${i.access_reason ? ` (${i.access_reason})` : ''}`], ['Publisher date', when(i.published)],
        ...(i.classification_status === 'uncertain' ? [['Classification', `Uncertain: ${i.classification_error || 'needs review'}`]] : []),
        ...(i.next_retry_at ? [['Next retry', when(i.next_retry_at)]] : []), ...(i.error ? [['Note', i.error]] : []),
        ...(i.duplicate ? [['Matches', `${Math.round(i.duplicate.score * 100)}%: ${i.duplicate.title}`]] : []),
        ...(up ? [['On website', `news #${up.news_id} · ${up.website_status || 'uploaded'} · ${up.category || 'default category'} · rating ${up.rating}`]] : [])])}</dl>
      ${steps ? `<div class="section row">${steps}</div>` : ''}
      ${i.draft.title ? `<div class="section"><h2>Rewritten article</h2><strong>${h(i.draft.title)}</strong><div class="article">${h(i.draft.summary)}\n\n${h(i.draft.body)}</div></div>` : ''}
      <div class="section">
        <div class="row"><h2>Image generation</h2> ${imgStatus} <span class="muted">${h(imgSize)}</span> <button class="btn small" id="regen-image-btn" type="button">Regenerate image</button></div>
        ${imgNotice ? `<div class="notice ${img.provider === 'card' || imgStep.state === 'failed' ? 'bad' : 'soft'} section">${h(imgNotice)}</div>` : ''}
        ${img.prompt ? `<details class="section"><summary>Prompt used (from article summary)</summary><div class="sub">${h(img.prompt)}</div></details>` : ''}
        ${i.has_image ? '<img class="article-image section" id="item-image" alt="Generated article image">' : '<p class="muted">No image file generated yet.</p>'}
      </div>
      <div class="section"><h2>Source</h2><strong>${h(i.title)}</strong><div class="sub">${h(i.summary)}</div>
        ${i.text ? `<details class="section"><summary>Extracted text (${i.text.length} characters)</summary><div class="article">${h(i.text)}</div></details>` : ''}</div>
      <form class="section grid-form" id="categories-form" data-id="${i.id}">
        <h2 class="wide">Categories &amp; Subcategories</h2>
        <div class="wide chips" id="cat-selected-chips"></div>
        <label class="field"><span>Category</span><select id="cat-pick">${(tax.categories || []).map((c) => `<option value="${c.id}">${h(c.name)}</option>`).join('')}</select></label>
        <label class="field"><span>Subcategory</span><input id="subcat-pick" list="subcat-list" autocomplete="off" placeholder="e.g. market, banking, economy"></label>
        <datalist id="subcat-list">${(tax.subcategories || []).map((s) => `<option value="${h(s)}">`).join('')}</datalist>
        <div class="wide row">
          <button class="btn small" type="button" id="cat-add-btn">Add category/subcategory</button>
          <button class="btn small primary" type="submit">Save categories</button>
        </div>
      </form>
      <form class="section grid-form" id="mapping-form" data-id="${i.id}">
        <h2 class="wide">Stock and sector</h2>
        <label class="field"><span>Primary stock symbol</span><input id="map-primary" list="stock-list" autocomplete="off" value="${h(m.primary ? m.primary.symbol : '')}"></label>
        <label class="field"><span>Sector</span><input id="map-sector" value="${h(m.sector || '')}"></label>
        <label class="field wide"><span>Related symbols (comma separated)</span><input id="map-related" list="stock-list" autocomplete="off" value="${h((m.related || []).map((s) => s.symbol).join(', '))}"></label>
        <datalist id="stock-list"></datalist>
        <div class="wide"><button class="btn small" type="submit">Save mapping</button></div>
      </form>
      <div class="section"><h2>History</h2><ul class="history-list">${(i.history || []).slice().reverse().map((e) => `<li>${when(`${e.at}Z`)} — ${h(e.event)}</li>`).join('')}</ul></div>`);
    openItemId = id;
    let draftCats = assignedCats.map((c) => ({ ...c }));
    const renderCatChips = () => {
      const box = $('cat-selected-chips');
      if (!box) return;
      box.innerHTML = draftCats.length
        ? draftCats.map((c, idx) => `<span class="chip cat${c.is_primary ? ' primary-cat' : ''}">${h(c.subcategory ? `${c.category} › ${c.subcategory}` : c.category)} <button type="button" class="chip-x" data-cat-rm="${idx}" aria-label="Remove">&times;</button></span>`).join('')
        : '<span class="muted small-text">No categories selected yet. Add one or more below.</span>';
    };
    renderCatChips();
    $('cat-add-btn')?.addEventListener('click', () => {
      const sel = $('cat-pick');
      if (!sel || !sel.value) return;
      const cid = Number(sel.value);
      const cname = sel.options[sel.selectedIndex]?.textContent || '';
      const sub = ($('subcat-pick')?.value || '').trim().toLowerCase();
      if (draftCats.some((c) => c.category_id === cid && c.subcategory === sub)) {
        toast('That category and subcategory is already selected');
        return;
      }
      draftCats.push({ category_id: cid, category: cname, subcategory: sub, is_primary: draftCats.length === 0 });
      if ($('subcat-pick')) $('subcat-pick').value = '';
      renderCatChips();
    });
    $('cat-selected-chips')?.addEventListener('click', (ev) => {
      const btn = ev.target.closest('[data-cat-rm]');
      if (!btn) return;
      const idx = Number(btn.dataset.catRm);
      draftCats.splice(idx, 1);
      if (draftCats.length && !draftCats.some((c) => c.is_primary)) draftCats[0].is_primary = true;
      renderCatChips();
    });
    $('categories-form')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (!draftCats.length) { toast('Select at least one category', true); return; }
      const res = await put(`/items/${id}/categories`, { assignments: draftCats });
      if (res) {
        toast('Categories saved');
        await openItem(id);
        showViewData();
      }
    });
    $('regen-image-btn')?.addEventListener('click', async () => {
      const btn = $('regen-image-btn');
      btn.disabled = true;
      btn.textContent = 'Generating…';
      const res = await post(`/items/${id}/regenerate-image`);
      if (res) {
        toast(res.message || 'Image regenerated');
        await openItem(id);
        showViewData();
      } else {
        btn.disabled = false;
        btn.textContent = 'Regenerate image';
      }
    });
    if (i.has_image) {
      const r = await request(`/automation/items/${id}/image`);
      if (openItemId !== id) return;
      if (r && r.ok) $('item-image').src = URL.createObjectURL(await r.blob());
      else $('item-image').replaceWith('The image file is no longer on this server.');
    }
  }

  async function act(action, ids) {
    if (!ids.length) { toast('Select at least one item', true); return; }
    const d = ids.length === 1 ? await post(`/items/${ids[0]}/${action}`) : await post(`/bulk/${action}`, { ids });
    if (!d) return;
    toast(d.errors && d.errors.length ? `${d.message}; ${d.errors[0]}` : d.message);
    if (openItemId) openItem(openItemId);
    showViewData();
  }
  const showViewData = () => { loadOverview(); if (view === 'approvals') loadApprovals(); if (view === 'news') loadNews(); };

  /* ── websites ─────────────────────────────────────────── */
  const everyText = (m) => (m % 1440 === 0 ? `${m / 1440} day` : m % 60 === 0 ? `${m / 60} h` : `${m} min`);
  const scheduleText = (s) => {
    const x = s.schedule || {};
    const next = x.running ? 'checking now' : (x.next_run ? when(x.next_run) : 'scheduler stopped');
    return `Every ${everyText(x.interval_minutes)}${x.custom ? '' : ' (default)'} · last ${x.last_run ? when(x.last_run) : 'never'} · next ${next}`;
  };

  async function loadWebsites() {
    const d = await get('/sources');
    if (!d) return;
    sites = d.sources;
    fillSourceFilter();
    const groups = new Map();
    sites.forEach((s) => { const key = s.category || 'No category'; if (!groups.has(key)) groups.set(key, []); groups.get(key).push(s); });
    const state = (s) => {
      if (!s.enabled) return badge('Off');
      if (!s.health) return badge('Not checked yet');
      return s.health.ok ? badge('Working', 'good') : badge('Failing', 'bad');
    };
    const tones = ['blue', 'violet', 'green', 'amber', 'teal', 'red'];
    $('site-groups').innerHTML = groups.size ? [...groups].map(([name, list], n) => `<div class="card flush site-group" data-tone="${tones[n % tones.length]}">
      <div class="group-head"><h2>${h(name)}</h2><span class="muted small-text">${list.filter((s) => s.enabled).length} of ${list.length} on</span></div>
      ${list.map((s) => {
        const scats = Array.isArray(s.categories) && s.categories.length ? s.categories : [];
        const catTags = scats.length ? `<div class="chips" style="margin-top:4px">${scats.map((c) => `<span class="chip cat">${h(c.label || (c.subcategory ? `${c.category} › ${c.subcategory}` : c.category))}</span>`).join('')}</div>` : '';
        const findText = `${s.name} ${s.url} ${s.category} ${scats.map((c) => `${c.category} ${c.subcategory}`).join(' ')}`.toLowerCase();
        return `<div class="site ${s.enabled ? '' : 'off'}" data-find="${h(findText)}">
        <input type="checkbox" class="switch" data-toggle="${h(s.id)}" ${s.enabled ? 'checked' : ''} aria-label="Use ${h(s.name)}">
        <div><div class="site-name">${h(s.name)}</div><div class="sub"><a href="${safeUrl(s.url)}" target="_blank" rel="noopener noreferrer">${h(s.url)}</a></div>
          ${catTags}
          ${s.enabled ? `<div class="sub">${h(scheduleText(s))}</div>` : ''}
          ${s.enabled && s.health && s.health.error ? `<div class="sub">${h(s.health.error)}</div>` : s.note ? `<div class="sub">${h(s.note)}</div>` : ''}</div>
        <div>${state(s)}</div>
        <div class="row">${s.enabled ? `<button class="btn small" data-checknow="${h(s.id)}">Check now</button>` : ''}<button class="btn small" data-test="${h(s.id)}">Test</button><button class="btn small" data-edit="${h(s.id)}">Edit</button><button class="btn small danger" data-remove="${h(s.id)}">Remove</button></div>
      </div>`;
      }).join('')}</div>`).join('') : '<div class="card empty">No websites yet. Add one or import your document.</div>';
    $('site-summary').textContent = `${sites.filter((s) => s.enabled).length} of ${sites.length} websites on`;
    filterSites();
    loadDestinations();
  }

  function filterSites() {
    const term = $('site-search').value.trim().toLowerCase();
    document.querySelectorAll('.site-group').forEach((group) => {
      let shown = 0;
      group.querySelectorAll('.site').forEach((row) => {
        const match = !term || row.dataset.find.includes(term);
        row.classList.toggle('hidden', !match);
        if (match) shown += 1;
      });
      group.classList.toggle('hidden', !shown);
    });
  }
  $('site-search').addEventListener('input', filterSites);

  async function loadDestinations() {
    const d = await get('/destinations');
    if (!d) return;
    if (!d.destinations.length) {
      $('category-map').innerHTML = '<div class="notice">No categories were found in your website database, so the configured default category is used.</div>';
      return;
    }
    $('category-map').innerHTML = `<div class="chips">${d.destinations.map((x) => `<span class="chip">${h(x.label)} <b>${x.articles}</b></span>`).join('')}</div>
      <form id="destination-form" class="row section"><label class="map-row"><span>When the content is unclear, publish under</span>
      <select id="destination-default">${d.destinations.map((x) => `<option ${x.label === d.default ? 'selected' : ''}>${h(x.label)}</option>`).join('')}</select></label>
      <button class="btn primary" type="submit">Save</button></form>
      <p class="muted small-text">Numbers are the articles already filed under each place. Nothing is created; a place you want must already exist on your website.</p>`;
  }

  const categoryList = () => `<datalist id="category-names">${[...new Set(sites.map((s) => s.category).filter(Boolean))].map((c) => `<option value="${h(c)}">`).join('')}</datalist>`;

  let siteDraftCats = [];

  async function siteForm(s) {
    const tax = await loadTaxonomy();
    const options = (list, current) => list.map(([v, label]) => `<option value="${v}" ${v === current ? 'selected' : ''}>${label}</option>`).join('');
    if (s && Array.isArray(s.categories) && s.categories.length) {
      siteDraftCats = s.categories.map((c) => ({ ...c }));
    } else if (s && s.category) {
      siteDraftCats = [{ category: s.category, subcategory: '', is_primary: true, label: s.category }];
    } else {
      siteDraftCats = [];
    }
    showModal(s ? 'Edit website' : 'Add website', `<form id="site-form" class="grid-form" data-id="${h(s ? s.id : '')}">
      <label class="field wide"><span>Page or feed address</span><input id="sf-url" type="url" required placeholder="https://example.com/markets/news" value="${h(s ? s.url : '')}"></label>
      <div class="field wide">
        <span>Categories &amp; Subcategories (multi-select)</span>
        <div class="chips" id="sf-cat-chips"></div>
        <div class="row" style="gap:8px;margin-top:6px;flex-wrap:wrap">
          <select id="sf-cat-pick" style="flex:1;min-width:160px">${(tax.categories || []).map((c) => `<option value="${c.id}">${h(c.name)}</option>`).join('')}</select>
          <input id="sf-subcat-pick" list="sf-subcat-list" autocomplete="off" placeholder="Subcategory (e.g. market, banking)" style="flex:1;min-width:160px">
          <datalist id="sf-subcat-list">${(tax.subcategories || []).map((sub) => `<option value="${h(sub)}">`).join('')}</datalist>
          <button class="btn small" type="button" id="sf-cat-add">Add</button>
        </div>
        <input id="sf-category" type="hidden" value="${h(s ? s.category : '')}">
      </div>
      <label class="field"><span>Name (optional)</span><input id="sf-name" value="${h(s ? s.name : '')}"></label>
      <label class="field"><span>Check this website every</span><select id="sf-interval">${[[0, 'Default (Settings)'], [5, '5 minutes'], [10, '10 minutes'], [15, '15 minutes'], [30, '30 minutes'], [60, '1 hour'], [120, '2 hours'], [180, '3 hours'], [360, '6 hours'], [720, '12 hours'], [1440, '1 day']].map(([v, label]) => `<option value="${v}" ${v === (s ? s.interval_minutes || 0 : 0) ? 'selected' : ''}>${label}</option>`).join('')}</select><small>Each website has its own schedule.</small></label>
      <label class="check wide"><input type="checkbox" id="sf-imgref" ${s && s.image_reference ? 'checked' : ''}><span>I have permission to use this website's article photos as a reference for our own images</span></label>
      <details class="wide"><summary>Advanced</summary><div class="grid-form">
        <label class="field"><span>Type</span><select id="sf-kind">${options([['html', 'Web page'], ['rss', 'RSS feed']], s ? s.kind : 'html')}</select><small>Detected automatically when checked.</small></label>
        <label class="field"><span>Page loading</span><select id="sf-render">${options([['auto', 'Automatic'], ['http', 'Plain request'], ['browser', 'Headless browser']], s ? s.render : 'auto')}</select></label>
        <label class="field wide"><span>Article link pattern (regular expression, optional)</span><input id="sf-pattern" value="${h(s ? s.link_pattern : '')}"></label>
      </div></details>
      <div class="wide row"><button class="btn primary" type="submit">${s ? 'Save' : 'Check and add'}</button></div>
      <div class="wide section" id="site-check"></div></form>`);

    const renderSiteCats = () => {
      const box = $('sf-cat-chips');
      if (!box) return;
      box.innerHTML = siteDraftCats.length
        ? siteDraftCats.map((c, idx) => `<span class="chip cat${c.is_primary ? ' primary-cat' : ''}">${h(c.label || (c.subcategory ? `${c.category} › ${c.subcategory}` : c.category))} <button type="button" class="chip-x" data-sf-cat-rm="${idx}" aria-label="Remove">&times;</button></span>`).join('')
        : '<span class="muted small-text">No categories selected yet. Add one or more below.</span>';
      if ($('sf-category')) {
        $('sf-category').value = siteDraftCats.length ? (siteDraftCats[0].label || siteDraftCats[0].category || '') : '';
      }
    };
    renderSiteCats();
    $('sf-cat-add')?.addEventListener('click', () => {
      const sel = $('sf-cat-pick');
      if (!sel || !sel.value) return;
      const cid = Number(sel.value);
      const cname = sel.options[sel.selectedIndex]?.textContent || '';
      const sub = ($('sf-subcat-pick')?.value || '').trim().toLowerCase();
      if (siteDraftCats.some((c) => (c.category_id === cid || (!c.category_id && c.category === cname)) && (c.subcategory || '') === sub)) {
        toast('That category and subcategory is already selected');
        return;
      }
      const label = sub ? `${cname} › ${sub}` : cname;
      siteDraftCats.push({ category_id: cid, category: cname, subcategory: sub, is_primary: siteDraftCats.length === 0, label });
      if ($('sf-subcat-pick')) $('sf-subcat-pick').value = '';
      renderSiteCats();
    });
    $('sf-cat-chips')?.addEventListener('click', (ev) => {
      const btn = ev.target.closest('[data-sf-cat-rm]');
      if (!btn) return;
      const idx = Number(btn.dataset.sfCatRm);
      siteDraftCats.splice(idx, 1);
      if (siteDraftCats.length && !siteDraftCats.some((c) => c.is_primary)) siteDraftCats[0].is_primary = true;
      renderSiteCats();
    });
  }

  const readSiteForm = () => ({
    url: $('sf-url').value.trim(),
    category: (siteDraftCats.length ? (siteDraftCats[0].label || siteDraftCats[0].category) : $('sf-category').value).trim(),
    categories: siteDraftCats.map((c) => ({ ...c })),
    name: $('sf-name').value.trim(),
    kind: $('sf-kind').value,
    render: $('sf-render').value,
    link_pattern: $('sf-pattern').value.trim(),
    interval_minutes: Number($('sf-interval').value) || 0,
    image_reference: $('sf-imgref').checked,
  });

  function checkReport(c) {
    const a = c.article;
    const head = c.usable ? '<div class="notice good">This website can be collected.</div>'
      : `<div class="notice bad">${c.blocked ? 'This publisher refuses automated access.' : 'This website cannot be used yet.'} ${h(c.problem)}</div>`;
    return head + `<dl class="kv">${kv([['Article links found', c.links], ['Newest article', a ? a.title : ''], ['Readable text', a ? `${a.characters} characters (${a.access})` : ''], ['Image', a ? (a.image ? 'Found' : 'None') : '']])}</dl>`;
  }

  async function saveSite(body) {
    const d = await post('/sources', body);
    if (!d) return false;
    toast(d.message);
    closeModal();
    loadWebsites();
    return true;
  }

  async function submitSite(form) {
    const id = form.dataset.id, existing = sites.find((s) => s.id === id), values = readSiteForm();
    if (!values.categories.length && !values.category) { toast('Select at least one category', true); return; }
    if (existing) { const { health, schedule, ...rest } = existing; saveSite({ ...rest, ...values, name: values.name || existing.name }); return; }
    const button = form.querySelector('button[type=submit]');
    button.disabled = true;
    $('site-check').innerHTML = '<p class="muted">Checking the website…</p>';
    const c = await post('/sources/check', values);
    button.disabled = false;
    if (!c) { if ($('site-check')) $('site-check').innerHTML = ''; return; }
    if (!$('site-check')) return;
    if (c.usable) { saveSite({ ...values, kind: c.kind, enabled: true }); return; }
    $('site-check').innerHTML = `${checkReport(c)}<div class="row section"><button class="btn" type="button" id="site-save-off">Save it switched off</button></div>`;
    $('site-save-off').onclick = () => saveSite({ ...values, kind: c.kind, enabled: false, note: (c.problem || '').slice(0, 200) });
  }

  async function testSite(id) {
    showModal('Testing website', '<p class="muted">Fetching the page and its newest article. Nothing is saved.</p>');
    const c = await post(`/sources/${encodeURIComponent(id)}/test`);
    if (!c) { closeModal(); return; }
    showModal(`Test: ${c.name}`, checkReport(c));
  }

  function importForm() {
    showModal('Import from document', `<p class="muted">Upload a Word document, or paste the list. A line without an address is treated as the category of the addresses below it.</p>
      <form id="import-form" class="section">
        <label class="field"><span>Word document (.docx)</span><input type="file" id="import-file" accept=".docx"></label>
        <label class="field"><span>Or paste the list</span><textarea id="import-text" placeholder="Commodity:&#10;https://example.com/commodities"></textarea></label>
        <button class="btn primary" type="submit">Read list</button>
      </form><div id="import-result" class="section"></div>`);
  }

  const toBase64 = (file) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });

  async function previewImport() {
    const file = $('import-file').files[0], text = $('import-text').value;
    if (!file && !text.trim()) { toast('Choose a document or paste a list', true); return; }
    if (file && file.size > 2 * 1024 * 1024) { toast('The document is larger than 2 MB', true); return; }
    const d = await post('/sources/import/preview', file ? { file_base64: await toBase64(file) } : { text });
    if (!d || !$('import-result')) return;
    const fresh = d.items.filter((r) => !r.exists).length;
    $('import-result').innerHTML = `<div class="scroll"><table class="table"><thead><tr><th>Website</th><th>Category</th><th></th></tr></thead><tbody>
      ${d.items.map((r, n) => `<tr><td class="headline">${h(r.name)}<div class="sub">${h(r.url)}</div></td><td><input data-row="${n}" value="${h(r.category)}" aria-label="Category"></td><td class="tight">${r.exists ? badge('Listed') : badge('New', 'info')}</td></tr>`).join('')}
      </tbody></table></div><div class="row section"><button class="btn primary" id="import-apply">${fresh ? `Add ${fresh} website(s) and check them` : 'Apply categories'}</button></div><div id="import-progress" class="section"></div>`;
    $('import-apply').onclick = async () => {
      const items = d.items.map((r, n) => ({ url: r.url, name: r.name, category: document.querySelector(`[data-row="${n}"]`).value.trim() }));
      $('import-apply').disabled = true;
      const done = await post('/sources/import', { items });
      if (!done) { $('import-apply').disabled = false; return; }
      toast(done.message);
      await checkImported(done.added);
      loadWebsites();
    };
  }

  /* new addresses start switched off; each one that can really be collected is switched on */
  async function checkImported(ids) {
    const list = await get('/sources');
    if (!list) return;
    const lines = [];
    const show = (extra) => { if ($('import-progress')) $('import-progress').innerHTML = `${lines.join('')}${extra || ''}`; };
    for (const [n, id] of ids.entries()) {
      if (!$('import-progress')) return;   // window closed: the rest stay off until tested
      const s = list.sources.find((x) => x.id === id);
      show(`<p class="muted">Checking ${n + 1} of ${ids.length}: ${h(s.name)}…</p>`);
      const c = await post(`/sources/${encodeURIComponent(id)}/test`);
      if (!c) return;
      const { health, schedule, ...fields } = s;
      await post('/sources', { ...fields, kind: c.kind, enabled: c.usable, note: c.usable ? '' : (c.problem || 'Could not be collected').slice(0, 200) });
      lines.push(`<div class="notice ${c.usable ? 'good' : 'bad'}">${h(s.name)}: ${c.usable ? 'working, switched on' : h(c.problem)}</div>`);
    }
    show(`<p class="muted">Finished checking ${ids.length} website(s).</p>`);
  }

  $('site-add').addEventListener('click', () => siteForm(null));
  $('site-import').addEventListener('click', importForm);
  $('site-reset').addEventListener('click', async () => {
    if (!confirm('Replace your website list with the default list?')) return;
    const d = await post('/sources/reset');
    if (d) { toast(d.message); loadWebsites(); }
  });

  /* ── history ──────────────────────────────────────────── */
  async function loadHistory() {
    const [runs, logs] = await Promise.all([get('/history'), get(`/logs?hours=${$('log-hours').value}&level=${$('log-level').value}`)]);
    if (runs) {
      $('runs-body').innerHTML = runs.runs.length ? runs.runs.map((r) => `<tr><td class="nowrap">${when(r.at)}</td><td>${h(r.summary.trigger || '')}</td><td class="nowrap">${h(r.summary.duration_sec ?? '')} s</td>
        <td>${r.level === 'ERROR' ? `${badge('Error', 'bad')} ` : ''}${h(r.message.replace(/^Run \([^)]*\) [\d.]+s: /, ''))}</td></tr>`).join('') : emptyRow(4, 'No runs yet.');
    }
    if (logs) {
      const kind = { ERROR: 'bad', WARNING: 'warn', INFO: 'info' };
      $('log').innerHTML = logs.items.length ? logs.items.map((l) => `<div class="log-line"><span class="muted">${when(l.created_at)}</span><span>${badge(l.level.toLowerCase(), kind[l.level])}</span>
        <span>${l.item_id ? `<button class="link" data-open="${l.item_id}">#${l.item_id}</button> ` : ''}${h(l.message)}</span></div>`).join('') : '<div class="empty">No log entries.</div>';
    }
  }
  ['log-level', 'log-hours'].forEach((id) => $(id).addEventListener('change', loadHistory));

  /* ── settings ─────────────────────────────────────────── */
  const MODELS = {
    groq: ['groq_model', 'qwen/qwen3.8-27b', ['qwen/qwen3.8-27b', 'llama-3.3-70b-versatile', 'openai/gpt-oss-120b']],
    gemini: ['gemini_model', 'gemini-2.5-flash', ['gemini-2.5-flash', 'gemini-2.5-pro', 'gemini-3.8-flash']],
    openai: ['openai_model', 'gpt-4o-mini', ['gpt-4o-mini', 'gpt-4o', 'gpt-4.1-mini']],
  };
  let ai = {};
  let aiModels = {};
  const provider = () => (document.querySelector('input[name=provider]:checked') || {}).value || 'groq';
  const value = (key) => (ai[key] && ai[key].value) || '';

  function showProvider() {
    const p = provider();
    $('ai-model').value = aiModels[p] || '';
    $('ai-model').placeholder = MODELS[p][1];
    if ($('ai-model-list')) {
      $('ai-model-list').innerHTML = (MODELS[p][2] || []).map((m) => `<option value="${h(m)}"></option>`).join('');
    }
    const saved = ai[`${p}_api_key_override`] && ai[`${p}_api_key_override`].is_set;
    $('ai-key-label').textContent = saved ? 'API key (a key is saved)' : 'API key';
    $('ai-key').value = '';
    $('ai-result').classList.add('hidden');
  }

  async function loadAi() {
    const d = await api('/settings');
    if (!d) return;
    ai = d;
    aiModels = { groq: value('groq_model') || value('grok_model'), gemini: value('gemini_model'), openai: value('openai_model') };
    $('ai-enabled').checked = (value('ai_generation_enabled') || 'true') === 'true';
    const radio = document.querySelector(`input[name=provider][value="${value('ai_provider') || 'groq'}"]`);
    (radio || document.querySelector('input[name=provider]')).checked = true;
    $('ai-score-model').value = value('final_scoring_model');
    showProvider();
  }
  document.querySelectorAll('input[name=provider]').forEach((r) => r.addEventListener('change', showProvider));
  $('ai-model').addEventListener('input', () => { aiModels[provider()] = $('ai-model').value.trim(); });

  async function saveAi() {
    const p = provider(), key = $('ai-key').value.trim();
    const updates = { ai_generation_enabled: String($('ai-enabled').checked), ai_provider: p, final_scoring_model: $('ai-score-model').value.trim() };
    Object.entries(MODELS).forEach(([name, [setting, fallback]]) => { updates[setting] = aiModels[name] || fallback; });
    updates.grok_model = updates.groq_model;
    if (!(await api('/settings', { method: 'PUT', body: JSON.stringify({ updates }) }))) return false;
    if (key && !(await api('/settings/ai-key', { method: 'PUT', body: JSON.stringify({ [`${p}_api_key`]: key }) }))) return false;
    await loadAi();
    loadOverview();
    return true;
  }
  $('ai-form').addEventListener('submit', async (e) => { e.preventDefault(); if (await saveAi()) toast('AI settings saved'); });
  async function testAi(which) {
    const d = await api('/settings/test-ai', { method: 'POST', body: JSON.stringify(which ? { provider: which } : {}) });
    if (!d) return null;
    if (d.success) {
      toast(`AI connection works: ${d.model}${d.requeued ? ` · ${d.requeued} failed article(s) queued again` : ''}`);
      loadOverview();
    } else {
      showAiError(d.explanation || { title: 'AI connection failed', fix: 'Check the provider, model and key in Settings, then test again.', detail: d.error });
    }
    return d;
  }
  $('ai-test').addEventListener('click', async () => {
    notice('ai-result', 'Testing the saved settings…');
    const d = await testAi(provider());
    if (!d) { $('ai-result').classList.add('hidden'); return; }
    notice('ai-result', d.success ? `Working: ${d.model}${d.latency_ms ? ` (${d.latency_ms} ms)` : ''}` : `Failed: ${d.explanation ? d.explanation.title : d.error}`, d.success ? 'good' : 'bad');
  });

  const SECTIONS = [
    ['Image Generation API', 'teal', ['wf1_image_provider', 'wf1_image_model', 'wf1_image_api_key', 'wf1_cloudflare_account_id']],
    ['Publishing & Media Storage', 'green', ['wf1_publish_status', 'wf1_image_dir', 'wf1_image_public_prefix']],
    ['Scheduler & Limits', 'violet', ['wf1_interval_minutes', 'wf1_max_process_per_run', 'wf1_max_new_per_source', 'wf1_max_age_hours']],
    ['Content Filtering', 'red', ['wf1_skip_phrases', 'wf1_filter_opinion', 'wf1_ai_opinion_check', 'wf1_min_publish_score', 'wf1_min_source_chars']],
    ['Duplicate Check & Sitemap', 'amber', ['target_sitemap_url', 'wf1_semantic_duplicates', 'wf1_summary_similarity', 'wf1_similarity_threshold']],
  ];
  const HELP = {
    target_sitemap_url: 'The sitemap of YOUR website, e.g. https://yourwebsite.com/sitemap.xml (often listed in yourwebsite.com/robots.txt). News already on your site in the last 48 hours is then not posted again.',
    wf1_skip_phrases: 'Comma separated. Headlines containing any of these are never collected.', wf1_min_publish_score: 'Importance score out of 100. Lower scoring news is not published.',
    wf1_filter_opinion: 'Skips articles that are one writer\'s opinion or personal analysis. News that merely quotes analysts is kept.', wf1_summary_similarity: 'Summaries are compared by meaning, so the same story under a different headline is found. Close ones are confirmed by the AI.',
    wf1_interval_minutes: 'Used for websites that have no interval of their own (Websites page).',
    wf1_min_source_chars: 'Shorter source articles are skipped, because the AI would have to pad them.',
    wf1_image_provider: 'card: drawn on this server, free. cloudflare: free picture made from the article (about 150 a day, free Cloudflare account). huggingface: free picture made from the article (small monthly credit). pexels: free stock photo found with keywords from the article. openai / gemini are paid. If a service fails, the card is used.',
    wf1_image_api_key: 'Cloudflare: an API token with Workers AI permission. Hugging Face: an access token (huggingface.co/settings/tokens). Pexels: the API key (pexels.com/api). Not needed for card, openai or gemini.',
    wf1_cloudflare_account_id: 'Only for the Cloudflare option: your account ID from dash.cloudflare.com.',
    wf1_image_model: 'Cloudflare: @cf/black-forest-labs/flux-2-klein-4b (recommended) or @cf/black-forest-labs/flux-1-schnell (blank = schnell). OpenAI/Gemini: leave blank for default.',
    wf1_image_dir: 'Folder your website serves, e.g. /var/www/site/admin/uploads/news', wf1_image_public_prefix: 'How the website refers to that folder, e.g. admin/uploads/news',
  };
  let loaded = {};

  function settingField(s, current) {
    const attrs = `data-key="${h(s.key)}"`;
    let input;
    if (s.type === 'bool') input = `<select ${attrs}><option value="true" ${current === 'true' ? 'selected' : ''}>Yes</option><option value="false" ${current !== 'true' ? 'selected' : ''}>No</option></select>`;
    else if (s.type === 'choice') input = `<select ${attrs}>${s.options.map((o) => `<option value="${h(o)}" ${o === current ? 'selected' : ''}>${h(o || 'default')}</option>`).join('')}</select>`;
    else if (s.type === 'int') input = `<input ${attrs} type="number" min="${s.options[0]}" max="${s.options[1]}" value="${h(current)}">`;
    else if (s.type === 'secret') input = `<input ${attrs} type="password" autocomplete="new-password" value="" placeholder="${s.is_set ? 'A key is saved. Leave empty to keep it' : 'Paste the key'}">`;
    else if (s.type === 'text') input = `<textarea ${attrs}>${h(current)}</textarea>`;
    else if (s.key === 'wf1_image_model') input = `<input ${attrs} type="text" list="wf1-image-models" placeholder="@cf/black-forest-labs/flux-2-klein-4b" value="${h(current)}"><datalist id="wf1-image-models"><option value="@cf/black-forest-labs/flux-2-klein-4b"></option><option value="@cf/black-forest-labs/flux-1-schnell"></option><option value="gpt-image-1"></option><option value="imagen-3.0-generate-002"></option></datalist>`;
    else input = `<input ${attrs} type="${s.type === 'url' ? 'url' : 'text'}" value="${h(current)}">`;
    return `<label class="field"><span>${h(s.label)}</span>${input}${HELP[s.key] ? `<small>${h(HELP[s.key])}</small>` : ''}</label>`;
  }

  async function loadSettings() {
    loadAi();
    const d = await get('/config');
    if (!d) return;
    loaded = d.values;
    const schema = Object.fromEntries(d.schema.map((s) => [s.key, s]));
    const used = new Set(['wf1_enabled', ...SECTIONS.flatMap(([, , keys]) => keys)]);
    const fields = (keys) => keys.filter((k) => schema[k]).map((k) => settingField(schema[k], d.values[k])).join('');
    $('settings-groups').innerHTML = SECTIONS.map(([title, tone, keys]) => `<div class="card" data-tone="${tone}"><h2>${title}</h2>${fields(keys)}</div>`).join('')
      + `<div class="card"><details style="margin:0"><summary>Advanced settings</summary>${fields(d.schema.map((s) => s.key).filter((k) => !used.has(k)))}</details></div>`;
    $('sitemap-result').classList.add('hidden');
  }

  $('settings-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const updates = {};
    document.querySelectorAll('#settings-groups [data-key]').forEach((i) => { if (i.value !== loaded[i.dataset.key]) updates[i.dataset.key] = i.value.trim(); });
    if (!Object.keys(updates).length) { toast('No changes to save'); return; }
    if (await put('/config', { updates })) { toast('Settings saved'); loadSettings(); loadOverview(); }
  });
  $('image-test').addEventListener('click', async () => {
    notice('sitemap-result', 'Making a sample picture with the saved image service…');
    $('image-test-preview')?.remove();
    const d = await post('/images/test');
    if (!d) { $('sitemap-result').classList.add('hidden'); return; }
    notice('sitemap-result', d.success ? (d.message || `Image service works (${d.provider}, ${d.size ? d.size.join('×') : '768×512'}, ${d.ms} ms${d.note ? `, ${d.note}` : ''}).`) : `Image service failed (${d.provider}): ${d.error}. The local card is used meanwhile.`, d.success ? 'good' : 'bad');
    if (d.preview || d.prompt) {
      const box = document.createElement('div');
      box.id = 'image-test-preview';
      box.className = 'section';
      box.innerHTML = `${d.prompt ? `<div class="sub"><strong>Prompt:</strong> ${h(d.prompt)}</div>` : ''}${d.preview ? `<img class="article-image section" src="${d.preview}" alt="Test generated image">` : ''}`;
      $('sitemap-result').insertAdjacentElement('afterend', box);
    }
  });
  $('sitemap-test').addEventListener('click', async () => {
    notice('sitemap-result', 'Reading the saved sitemap…');
    const d = await post('/sitemap/test');
    if (!d) { $('sitemap-result').classList.add('hidden'); return; }
    notice('sitemap-result', d.success ? `Read ${d.entries} entries from the last 48 hours.` : `Failed: ${d.error}`, d.success ? 'good' : 'bad');
  });

  /* ── modal & shared events ────────────────────────────── */
  function showModal(title, html) {
    openItemId = null;
    $('modal-title').textContent = title;
    $('modal-body').innerHTML = html;
    $('modal').classList.remove('hidden');
  }
  function closeModal() { $('modal').classList.add('hidden'); $('modal-body').innerHTML = ''; openItemId = null; }
  $('modal-close').addEventListener('click', closeModal);
  $('modal').addEventListener('mousedown', (e) => { if (e.target.id === 'modal') closeModal(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

  document.addEventListener('click', async (e) => {
    const el = e.target.closest('[data-open],[data-act],[data-test],[data-edit],[data-remove],[data-ai-details],[data-ai-test],[data-goto],[data-checknow],[data-news-group]');
    if (!el) return;
    if (el.hasAttribute('data-ai-details')) { if (aiError) showAiError(aiError); }
    else if (el.hasAttribute('data-ai-test')) { el.disabled = true; el.textContent = 'Testing…'; const d = await testAi(); if (d && d.success) closeModal(); }
    else if (el.dataset.goto) { closeModal(); showView(el.dataset.goto); }
    else if (el.dataset.newsGroup) { $('news-group').value = el.dataset.newsGroup; showView('news'); }
    else if (el.dataset.checknow) { const d = await post(`/sources/${encodeURIComponent(el.dataset.checknow)}/run`); if (d) { toast(d.message); setTimeout(loadWebsites, 800); } }
    else if (el.dataset.open) openItem(Number(el.dataset.open));
    else if (el.dataset.act) act(el.dataset.act, [Number(el.dataset.id)]);
    else if (el.dataset.test) testSite(el.dataset.test);
    else if (el.dataset.edit) siteForm(sites.find((s) => s.id === el.dataset.edit));
    else if (el.dataset.remove) {
      const s = sites.find((x) => x.id === el.dataset.remove);
      if (confirm(`Remove "${s.name}"?`) && await api(`/automation/sources/${encodeURIComponent(s.id)}`, { method: 'DELETE' })) { toast('Website removed'); loadWebsites(); }
    }
  });

  document.addEventListener('change', async (e) => {
    if (!e.target.dataset.toggle) return;
    const { health, schedule, ...s } = sites.find((x) => x.id === e.target.dataset.toggle);
    if (await post('/sources', { ...s, enabled: e.target.checked })) toast(`${s.name} switched ${e.target.checked ? 'on' : 'off'}`);
    loadWebsites();
  });

  document.addEventListener('input', debounce(async (e) => {
    if (!['map-primary', 'map-related'].includes(e.target.id)) return;
    const term = e.target.value.split(',').pop().trim();
    if (term.length < 2) return;
    const d = await get(`/stocks?q=${encodeURIComponent(term)}`);
    const prefix = e.target.value.includes(',') ? `${e.target.value.slice(0, e.target.value.lastIndexOf(',') + 1)} ` : '';
    if (d && $('stock-list')) $('stock-list').innerHTML = d.stocks.map((s) => `<option value="${h(prefix + s.symbol)}">${h(s.name)}</option>`).join('');
  }, 300));

  document.addEventListener('submit', async (e) => {
    if (e.target.id === 'site-form') { e.preventDefault(); submitSite(e.target); }
    else if (e.target.id === 'import-form') { e.preventDefault(); previewImport(); }
    else if (e.target.id === 'destination-form') {
      e.preventDefault();
      const d = await put('/destinations', { default: $('destination-default').value });
      if (d) { toast(d.message); loadDestinations(); }
    } else if (e.target.id === 'mapping-form') {
      e.preventDefault();
      const id = Number(e.target.dataset.id);
      const d = await put(`/items/${id}/mapping`, { primary: $('map-primary').value.trim(), sector: $('map-sector').value.trim(), related: $('map-related').value.split(',').map((x) => x.trim()).filter(Boolean) });
      if (d) { toast(d.applied_to_website ? 'Mapping saved and applied to the website' : 'Mapping saved'); openItem(id); }
    }
  });

  /* ── start ────────────────────────────────────────────── */
  (async function () {
    if (!token) { showLogin(); return; }
    const user = await api('/auth/me');
    if (user) start(user); else showLogin();
  })();
})();
