(function() {
  const data = JSON.parse(document.getElementById('smk-data').textContent);
  const taskProgressPageLoadMs = Date.now();
  (data.tasks || []).forEach(function(t) { t._progressElapsedAtLoad = Number(t.elapsed_seconds || 0); });
  const modal = document.getElementById('smk-modal');
  const titleEl = document.getElementById('smk-modal-title');
  const subEl = document.getElementById('smk-modal-sub');
  const bodyEl = document.getElementById('smk-modal-body');
  const closeBtn = document.getElementById('smk-modal-close');
  const badgeEl = document.getElementById('smk-refresh-badge');
  const refreshSel = document.getElementById('smk-refresh-select');
  let origBadge = badgeEl ? badgeEl.textContent : '';
  let refreshSeconds = data.auto_refresh ? (data.refresh_seconds || 5) : 0;
  let modalOpen = false;
  let openTaskId = null;
  let panelsMenuOpen = false;
  let settingsPanelOpen = null;
  let draggingCard = null;
  let refreshTimer = null;
  // Dialog that is reopened after an unplanned page load (manual reload, browser tab discard): {kind, id}.
  let restorableDialog = null;
  let plannedReload = false;
  const OPEN_DIALOG_KEY = 'smk_open_dialog';

  // Reload the page on purpose (after a completed action or an auto-refresh): no reload warning, no dialog restore.
  function reloadPage() {
    plannedReload = true;
    window.location.reload();
  }

  // True while any dialog, popover or menu of the dashboard is visible.
  function anyDialogOpen() {
    if (modalOpen || panelsMenuOpen || settingsPanelOpen) return true;
    if (modal && modal.classList.contains('open')) return true;
    return Array.prototype.some.call(document.querySelectorAll('[role="dialog"], dialog[open]'), function(el) {
      return el.getAttribute('aria-hidden') !== 'true' && el.getClientRects().length > 0;
    });
  }

  // Remember the open question/task dialog and its typed input so the next page load can reopen it.
  function saveOpenDialog() {
    if (!restorableDialog || !modalOpen) return;
    const values = {};
    bodyEl.querySelectorAll('input[id],textarea[id],select[id]').forEach(function(el) {
      values[el.id] = (el.type === 'checkbox' || el.type === 'radio') ? el.checked : el.value;
    });
    try {
      sessionStorage.setItem(OPEN_DIALOG_KEY, JSON.stringify({kind: restorableDialog.kind, id: restorableDialog.id, values: values}));
    } catch (e) { /* Storage may be disabled; the reload warning still applies. */ }
  }

  // An unplanned page load while a dialog is open asks the browser to confirm, and keeps the dialog for the next load.
  window.addEventListener('beforeunload', function(ev) {
    if (plannedReload || !anyDialogOpen()) return;
    saveOpenDialog();
    ev.preventDefault();
    ev.returnValue = '';
  });
  window.addEventListener('pagehide', function() {
    if (!plannedReload) saveOpenDialog();
  });

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function fmtDur(sec) {
    if (sec == null) return '—';
    const neg = sec < 0;
    const s = Math.round(Math.abs(sec));
    let txt;
    if (s < 60) txt = s + 's';
    else {
      const d = Math.floor(s / 86400);
      const h = Math.floor((s % 86400) / 3600);
      const m = Math.floor((s % 3600) / 60);
      const parts = [];
      if (d) parts.push(d + 'd');
      if (h) parts.push(h + 'h');
      if (m || !parts.length) parts.push(m + 'm');
      txt = parts.slice(0, 2).join(' ');
    }
    return neg ? '-' + txt : txt;
  }

  function formatRefreshLabel(sec) {
    if (!sec || sec <= 0) return 'auto-refresh off';
    if (sec >= 60 && sec % 60 === 0) return 'auto-refresh ' + (sec / 60) + 'm';
    return 'auto-refresh ' + sec + 's';
  }

  function applyRefreshInterval(sec, persist) {
    const n = parseInt(sec, 10);
    refreshSeconds = (!isNaN(n) && n >= 0) ? n : 5;
    if (refreshTimer) { clearInterval(refreshTimer); refreshTimer = null; }
    if (refreshSel) refreshSel.value = String(refreshSeconds);
    if (badgeEl) {
      origBadge = origBadge.replace(/auto-refresh [^·]+/, formatRefreshLabel(refreshSeconds) + ' ');
      if (!modalOpen) badgeEl.textContent = origBadge;
    }
    if (persist) writeCookie('smk_refresh_sec', String(refreshSeconds), 31536000);
    if (data.auto_refresh && refreshSeconds > 0) {
      refreshTimer = setInterval(function() {
        const ae = document.activeElement;
        const editing = ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.tagName === 'SELECT');
        if (!anyDialogOpen() && !draggingCard && !editing && !pendingInstructions()) reloadPage();
      }, refreshSeconds * 1000);
    }
  }

  const restart = document.getElementById('smk-restart');
  const upgrade = document.getElementById('smk-upgrade');
  if (restart && upgrade) {
    function showUpgradeTask(id) {
      upgrade.textContent = 'Upgrade queued' + (id ? ' · T' + id : '');
      upgrade.disabled = true;
    }
    fetch('/api/kit-update', {cache: 'no-store'}).then(r => r.json()).then(info => {
      if (!info.available) return;
      upgrade.title = 'Queue a task to upgrade the local kit from ' + info.installed + ' to ' + info.latest;
      if (info.task_id) showUpgradeTask(info.task_id);
      upgrade.hidden = false;
    }).catch(() => { /* Offline dashboards remain usable. */ });
    upgrade.addEventListener('click', async function() {
      upgrade.disabled = true;
      try {
        const response = await fetch('/api/kit-upgrade', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({server_id: restart.dataset.server})
        });
        const result = await response.json();
        if (!response.ok || !result.ok) throw new Error(result.error || 'Could not queue upgrade');
        showUpgradeTask(result.task_id);
      } catch (error) {
        upgrade.disabled = false;
        window.alert(error.message);
      }
    });
  }
  const shutdown = document.getElementById('smk-shutdown');
  if (shutdown) shutdown.addEventListener('click', async function() {
    if (!window.confirm('Are you sure you want to shut down the dashboard server?')) return;
    shutdown.disabled = true;
    try {
      const response = await fetch('/api/shutdown', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({server_id: shutdown.dataset.server})
      });
      if (!response.ok) throw new Error((await response.json()).error || 'Shutdown failed');
      document.title = 'Dashboard stopped';
    } catch (error) {
      shutdown.disabled = false;
      window.alert(error.message);
    }
  });
  if (restart) restart.addEventListener('click', async function() {
    restart.disabled = true;
    restart.textContent = 'Restarting…';
    clearInterval(refreshTimer);
    try {
      const response = await fetch('/api/restart', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({server_id: restart.dataset.server})
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Restart failed');
      for (let i = 0; i < 60; i++) {
        await new Promise(resolve => setTimeout(resolve, i === 0 ? 1000 : 250));
        try {
          const status = await fetch('/api/server-id', {cache: 'no-store'});
          if (status.ok && (await status.json()).server_id !== restart.dataset.server) {
            reloadPage();
            return;
          }
        } catch (_) { /* The listener is being replaced. */ }
      }
      throw new Error('Dashboard did not reconnect. Check the server log.');
    } catch (error) {
      restart.disabled = false;
      restart.textContent = 'Restart';
      window.alert(error.message);
      startRefresh();
    }
  });

  function startRefresh() {
    const saved = readCookie('smk_refresh_sec');
    if (saved !== '' && !isNaN(parseInt(saved, 10))) {
      applyRefreshInterval(parseInt(saved, 10), false);
    } else {
      applyRefreshInterval(refreshSeconds, false);
    }
  }

  function pendingInstructions() {
    const el = document.getElementById('smk-gs-deleg-instr');
    return el && el.value !== el.defaultValue;
  }
  let originalInputs = '';
  function modalInputs() {
    return JSON.stringify(Array.from(bodyEl.querySelectorAll('input,textarea,select'), el => [el.value, el.checked]));
  }
  function closeModal() {
    if (modalOpen && originalInputs !== modalInputs() && !window.confirm('Discard unsaved changes?')) return;
    if (document.activeElement && modal.contains(document.activeElement) && typeof document.activeElement.blur === 'function') {
      document.activeElement.blur();
    }
    modalOpen = false;
    stopAgentPoll();
    openTaskId = null;
    restorableDialog = null;
    modal.classList.remove('open');
    modal.setAttribute('aria-hidden', 'true');
    if (badgeEl) badgeEl.textContent = origBadge;
  }

  function fmtK(n) {
    const v = Number(n || 0);
    if (v >= 1000000) return (v / 1000000).toFixed(1) + 'M';
    if (v >= 1000) return Math.round(v / 1000) + 'k';
    return String(Math.round(v));
  }

  function openTask(id) {
    const t = (data.tasks || []).find(function(x) { return String(x.id) === String(id); });
    if (!t) return;
    openTaskId = String(t.id);
    const state = t.state || 'idle';
    const imp = (t.importance || 'medium').toLowerCase();
    const pct = Math.max(0, Math.min(100, Number(t.progress_pct || 0)));
    const progressSourceLabel = t.progress_source === 'explicit' ? 'reported' : (t.progress_source === 'time' ? 'estimate-derived' : (t.progress_source || 'none'));
    const barCls = (t.overdue || state === 'failed') ? 'danger' : (state === 'blocked' ? 'warn' : ((state === 'done' || state === 'review') ? 'ok' : (state === 'in_progress' ? 'accent' : 'idle')));
    const estTxt = t.est_seconds != null ? fmtDur(t.est_seconds) + (t.initial_est_seconds != null && t.initial_est_seconds !== t.est_seconds ? ' (initial ' + fmtDur(t.initial_est_seconds) + ')' : '') : 'no estimate';
    const remTxt = t.overdue && t.remaining_seconds != null ? '<span class="overdue">Overdue +' + esc(fmtDur(Math.abs(t.remaining_seconds))) + '</span>' : esc(fmtDur(t.remaining_seconds));

    titleEl.innerHTML = 'T' + esc(t.id) + ' · ' + esc(t.title) + ' <span class="pill imp-' + esc(imp) + '">' + esc(imp.toUpperCase()) + '</span> <span class="pill pill-' + esc(state) + '">' + esc(state.replace('_', ' ').toUpperCase()) + '</span>';
    subEl.textContent = 'Ledger status: ' + (t.ledger_status || 'open') + (t.updated_by ? ' · last updated by ' + t.updated_by : '');

    let html = '<div class="meter"><div id="task-detail-progress-bar" class="' + barCls + '" style="width:' + pct + '%"></div></div>';
    if (t.excerpt) {
      html += '<div class="detail-section task-excerpt"><div class="detail-label">' + (state === 'done' ? 'Completion summary' : 'Recent progress') + '</div><div class="detail-body">' + esc(t.excerpt) + '</div></div>';
    }
    html += '<div class="kv-grid" style="margin-top:8px">';
    html += '<div class="kv-k">Importance</div><div><span class="pill imp-' + esc(imp) + '">' + esc(imp.toUpperCase()) + '</span></div>';
    html += '<div class="kv-k">Progress</div><div><b id="task-detail-progress-value">' + (progressSourceLabel === 'none' && !pct ? '—' : pct + '%') + '</b> <span class="muted">(' + esc(progressSourceLabel) + ')</span></div>';
    if (t.override_provider || t.override_model) {
      const ovLabel = [t.override_provider, t.override_model].filter(Boolean).join(' / ');
      html += '<div class="kv-k">Model Override</div><div><span class="pill pill-override">' + esc(ovLabel) + '</span> <span class="muted">(overrides Providers Settings routing)</span></div>';
    }
    if (t.completed_model) {
      const mMeta = [];
      if (t.completed_provider) mMeta.push(t.completed_provider);
      if (t.completed_session) mMeta.push(t.completed_session);
      if (t.completed_tier) mMeta.push('tier ' + t.completed_tier);
      mMeta.push(t.completed_by === 'agent' ? 'sub-agent' : 'master');
      html += '<div class="kv-k">Completed By</div><div><span class="pill pill-model">' + esc(t.completed_model) + '</span>' + (mMeta.length ? ' <span class="muted">(' + esc(mMeta.join(' · ')) + ')</span>' : '') + '</div>';
    }
    if (t.models && t.models.length && !t.completed_by) {
      const models = t.models.map(function(m) { return (m.provider ? m.provider + ':' : '') + m.model; });
      html += '<div class="kv-k">Contributing Models</div><div>' + models.map(function(m) { return '<span class="pill pill-model">' + esc(m) + '</span>'; }).join(' ') + '</div>';
    }
    if (t.quality != null) html += '<div class="kv-k">Quality</div><div><span class="pill">Q: ' + esc(t.quality) + '/5</span></div>';
    if (t.complexity) html += '<div class="kv-k">Complexity</div><div><span class="pill">' + esc(t.complexity.replace('_', ' ')) + '</span></div>';
    if (t.confidence || t.confidence_note) html += '<div class="kv-k">Confidence</div><div>' + esc(t.confidence || '') + (t.confidence_note ? ' — ' + esc(t.confidence_note) : '') + '</div>';
    if (t.tokens_total > 0) {
      const isEst = (t.tokens_source === 'session' || t.tokens_source === 'session-share');
      const pfx = isEst ? '~' : '';
      const tBits = [];
      if (t.tokens_fresh != null) tBits.push('fresh ' + fmtK(t.tokens_fresh));
      if (t.tokens_output != null) tBits.push('out ' + fmtK(t.tokens_output));
      if (t.tokens_est_usd >= 0.005) tBits.push('est. $' + Number(t.tokens_est_usd).toFixed(2));
      if (t.tokens_source === 'ledger') tBits.push('recorded in ledger');
      else if (t.tokens_source === 'session') tBits.push('completing session');
      else if (t.tokens_source === 'session-share') tBits.push('1/' + (t.tokens_session_tasks || 1) + ' session share');
      if ((t.tokens_agents || []).length) tBits.push('agents: ' + t.tokens_agents.join(', '));
      html += '<div class="kv-k">Tokens Used</div><div><b>' + esc(pfx + fmtK(t.tokens_total)) + '</b> <span class="muted">(' + esc(pfx + Number(t.tokens_total).toLocaleString()) + (tBits.length ? ' · ' + esc(tBits.join(' · ')) : '') + ')</span></div>';
    }
    const mEntries = Object.entries(t.tokens_models || {}).filter(function(kv) { return kv[0] && kv[0] !== '?'; }).sort(function(a, b) { return b[1] - a[1]; });
    if (mEntries.length > 1) {
      html += '<div class="kv-k">Models Used</div><div>' + mEntries.map(function(kv) { return '<span class="pill pill-model">' + esc(kv[0]) + '</span> <span class="muted">' + esc(fmtK(kv[1])) + '</span>'; }).join(' · ') + '</div>';
    }
    html += '<div class="kv-k">Estimate</div><div>' + esc(estTxt) + '</div>';
    html += '<div class="kv-k">Elapsed</div><div>' + esc(fmtDur(t.elapsed_seconds || 0)) + '</div>';
    html += '<div class="kv-k">Remaining</div><div>' + remTxt + '</div>';
    html += '<div class="kv-k">Est. Completion</div><div><b>' + esc(t.eta_display || '—') + '</b>' + (t.eta_iso ? ' <span class="muted">(' + esc(t.eta_iso) + ')</span>' : '') + '</div>';
    if (t.note) html += '<div class="kv-k">Progress Note</div><div>' + esc(t.note) + '</div>';
    html += '</div>';

    if (t.task) {
      html += '<div class="detail-section"><div class="detail-label">Task Description</div><div class="detail-body">' + esc(t.task) + '</div></div>';
    }
    const extraFields = (t.fields || []).filter(function(f) { return f.key !== 'Task'; });
    if (extraFields.length) {
      html += '<div class="detail-section"><div class="detail-label">Ledger Fields</div><div class="kv-grid">';
      extraFields.forEach(function(f) { html += '<div class="kv-k">' + esc(f.key) + '</div><div class="detail-body">' + esc(f.value) + '</div>'; });
      html += '</div></div>';
    }
    if ((t.history || []).length) {
      html += '<div class="detail-section"><div class="detail-label">Estimate &amp; Status History (latest first)</div>';
      html += '<table><tr><th>Time</th><th>By</th><th>State</th><th>%</th><th>Est</th><th>Rem</th><th>Note</th></tr>';
      t.history.forEach(function(h) {
        html += '<tr><td>' + esc(h.time) + '</td><td>' + esc(h.actor) + '</td><td>' + esc(h.state) + '</td><td>' + (h.progress_pct != null ? esc(h.progress_pct) + '%' : '—') + '</td><td>' + esc(fmtDur(h.est_seconds)) + '</td><td>' + esc(fmtDur(h.remaining_seconds)) + '</td><td>' + esc(h.note) + '</td></tr>';
      });
      html += '</table></div>';
    }
    html += '<div class="detail-section"><div class="detail-label">Update Estimate (Master or Sub-Agent)</div>';
    html += '<div class="cmd-box">python3 -I session-master-kit/master.py t-est ' + esc(t.id) + ' --state in_progress --pct 50 --remaining 30m --by agent-name --note "milestone"</div></div>';
    if (data.auto_refresh && state !== 'done') {
      const startDis = state === 'in_progress' ? ' disabled' : '';
      const prioDis = imp === 'critical' ? ' disabled' : '';
      html += '<div class="detail-section"><div class="q-actions">'
        + (t.editable ? '<button type="button" id="smk-modal-edit-task-btn" class="btn-primary">Edit T' + esc(t.id) + '</button>' : '')
        + '<button type="button" id="smk-modal-start-task-btn" class="btn-success"' + startDis + '>Start T' + esc(t.id) + '</button>'
        + '<button type="button" id="smk-modal-prio-task-btn" class="btn-warn"' + prioDis + '>Prioritize T' + esc(t.id) + '</button>'
        + (state === 'paused' || state === 'prerelease'
          ? '<button type="button" id="smk-modal-resume-task-btn" class="btn-success">Resume T' + esc(t.id) + '</button>'
          : '<button type="button" id="smk-modal-pause-task-btn" class="btn-warn">Pause T' + esc(t.id) + '</button>')
        + '<button type="button" id="smk-modal-close-task-btn" class="btn-danger">Close Task T' + esc(t.id) + '</button>'
        + '<span id="smk-modal-task-action-status" class="q-status"></span>'
        + '</div></div>';
    }

    bodyEl.innerHTML = html;
    const modalTaskSt = document.getElementById('smk-modal-task-action-status');
    const editTaskBtn = document.getElementById('smk-modal-edit-task-btn');
    if (editTaskBtn) editTaskBtn.addEventListener('click', () => openAddTaskModal(t));
    const modalStartTaskBtn = document.getElementById('smk-modal-start-task-btn');
    if (modalStartTaskBtn) {
      modalStartTaskBtn.addEventListener('click', function() { triggerTaskAction('start', t.id, modalStartTaskBtn, modalTaskSt); });
    }
    const modalPrioTaskBtn = document.getElementById('smk-modal-prio-task-btn');
    if (modalPrioTaskBtn) {
      modalPrioTaskBtn.addEventListener('click', function() { triggerTaskAction('prioritize', t.id, modalPrioTaskBtn, modalTaskSt); });
    }
    ['pause', 'resume'].forEach(function(act) {
      const btn = document.getElementById('smk-modal-' + act + '-task-btn');
      if (btn) btn.addEventListener('click', function() { triggerTaskAction(act, t.id, btn, modalTaskSt); });
    });
    const modalCloseTaskBtn = document.getElementById('smk-modal-close-task-btn');
    if (modalCloseTaskBtn) {
      modalCloseTaskBtn.addEventListener('click', function() { openCloseItemModal('task', t.id); });
    }
    originalInputs = modalInputs();
    modalOpen = true;
    restorableDialog = {kind: 'task', id: t.id};
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
  }

  function updateEstimateProgress() {
    const nowMs = Date.now();
    (data.tasks || []).forEach(function(t) {
      const state = t.state || 'idle';
      const estimate = Number(t.est_seconds);
      if (t.progress_source !== 'time' || (state !== 'in_progress' && state !== 'review') || !Number.isFinite(estimate) || estimate <= 0) return;
      const elapsed = Math.max(0, Number(t._progressElapsedAtLoad || 0) + (nowMs - taskProgressPageLoadMs) / 1000);
      const pct = Math.max(0, Math.min(99, Math.round(elapsed * 100 / estimate)));
      t.progress_pct = pct;
      t.elapsed_seconds = elapsed;
      const bar = document.getElementById('task-progress-bar-' + String(t.id));
      const label = document.getElementById('task-progress-label-' + String(t.id));
      if (bar) bar.style.width = pct + '%';
      if (label) label.textContent = pct + '%';
      if (modalOpen && openTaskId === String(t.id)) {
        const detailBar = document.getElementById('task-detail-progress-bar');
        const detailValue = document.getElementById('task-detail-progress-value');
        if (detailBar) detailBar.style.width = pct + '%';
        if (detailValue) detailValue.textContent = pct + '%';
      }
    });
  }
  setInterval(updateEstimateProgress, 1000);

  function fmtBytes(n) {
    let v = Number(n || 0);
    if (v < 1024) return Math.round(v) + ' B';
    const units = ['KB', 'MB', 'GB', 'TB'];
    for (let i = 0; i < units.length; i++) {
      v /= 1024;
      if (v < 1024 || i === units.length - 1) {
        return (v < 10 ? v.toFixed(2) : (v < 100 ? v.toFixed(1) : v.toFixed(0))) + ' ' + units[i];
      }
    }
    return v.toFixed(1) + ' TB';
  }

  function fmtMs(ms) {
    if (ms == null) return '—';
    const v = Number(ms);
    if (isNaN(v)) return '—';
    if (v < 10) return v.toFixed(2) + ' ms';
    if (v < 100) return v.toFixed(1) + ' ms';
    return Math.round(v) + ' ms';
  }

  // Console dialog with the recent output of one running sub-agent; polls /api/agent-output while open, stops on close.
  let agentPoll = null;
  function stopAgentPoll() {
    if (agentPoll) { clearInterval(agentPoll); agentPoll = null; }
  }
  function openAgentOutput(name) {
    stopAgentPoll();
    titleEl.textContent = 'Agent output · ' + name;
    subEl.textContent = 'Recent transcript tail, newest last';
    bodyEl.innerHTML = '<pre id="smk-agent-console" class="agent-console" tabindex="0" role="log" aria-live="off" aria-label="Recent agent output"></pre>'
      + '<div id="smk-agent-console-note" class="agent-console-note muted"></div>';
    const pre = document.getElementById('smk-agent-console');
    const note = document.getElementById('smk-agent-console-note');
    pre.textContent = 'Loading…';
    function load() {
      fetch('/api/agent-output?name=' + encodeURIComponent(name), {cache: 'no-store'}).then(function(r) {
        return r.json().then(function(d) { return {ok: r.ok, d: d}; });
      }).then(function(res) {
        if (!modalOpen || agentPoll === null) return;
        if (!res.ok) { pre.textContent = (res.d && res.d.error) || 'Agent not found.'; note.textContent = ''; return; }
        const d = res.d;
        const atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 24;
        pre.textContent = (d.lines || []).join('\n') || '(no output recorded yet)';
        if (atBottom || !pre.dataset.shown) pre.scrollTop = pre.scrollHeight;
        pre.dataset.shown = '1';
        note.textContent = (d.source === 'status' ? 'Status file tail (no transcript yet)' : 'Transcript tail')
          + (d.truncated ? ' · older lines cut' : '') + ' · refreshed ' + (d.generated_at || '');
      }).catch(function(err) {
        if (modalOpen && agentPoll !== null) note.textContent = 'Refresh failed: ' + err;
      });
    }
    agentPoll = setInterval(load, 3000);
    load();
    originalInputs = modalInputs();
    modalOpen = true;
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
  }

  function openSqliteDb(name) {
    const sq = data.sqlite || {};
    const db = (sq.dbs || []).find(function(x) { return String(x.name) === String(name); });
    if (!db) return;
    const st = db.status || 'ok';
    const stCls = st === 'error' ? 'pill-failed' : (st === 'warn' ? 'pill-blocked' : 'pill-done');
    titleEl.innerHTML = 'SQLite · <code>' + esc(db.name) + '</code> <span class="pill ' + stCls + '">' + esc(st.toUpperCase()) + '</span>';
    subEl.textContent = (db.path || '') + (db.mtime ? ' · updated ' + db.mtime : '');

    let html = '<div class="kv-grid">';
    html += '<div class="kv-k">Total Size</div><div><b>' + esc(fmtBytes(db.total_bytes)) + '</b> <span class="muted">(DB ' + esc(fmtBytes(db.size_bytes)) + ' · WAL ' + esc(fmtBytes(db.wal_bytes)) + ' · SHM ' + esc(fmtBytes(db.shm_bytes)) + ')</span></div>';
    html += '<div class="kv-k">Pages / Freelist</div><div>' + esc(String(db.page_count || 0)) + ' × ' + esc(String(db.page_size || 0)) + ' B · freelist ' + esc(String(db.freelist_count || 0)) + ' (' + esc(fmtBytes(db.wasted_bytes)) + ', ' + esc(String(db.wasted_pct || 0)) + '%)</div>';
    html += '<div class="kv-k">Journal / Pragma</div><div><code>' + esc(db.journal_mode || 'unknown') + '</code> · user_version ' + esc(String(db.user_version || 0)) + ' · auto_vacuum ' + esc(String(db.auto_vacuum || 0)) + '</div>';
    html += '<div class="kv-k">Schema</div><div><b>' + esc(String(db.total_rows || 0)) + '</b> rows · ' + esc(String(db.table_count || 0)) + ' tables · ' + esc(String(db.index_count || 0)) + ' indexes' + ((db.fts_tables || []).length ? (' · FTS: <code>' + esc((db.fts_tables || []).join(', ')) + '</code>') : '') + '</div>';
    if (db.query_count > 0) {
      html += '<div class="kv-k">Recorded Queries</div><div><b>' + esc(String(db.query_count)) + '</b> queries (errors: ' + esc(String(db.error_count || 0)) + ') · avg <b>' + esc(fmtMs(db.avg_query_ms)) + '</b> · p95 ' + esc(fmtMs(db.p95_query_ms)) + ' · min ' + esc(fmtMs(db.min_query_ms)) + ' · max ' + esc(fmtMs(db.max_query_ms)) + '</div>';
      html += '<div class="kv-k">Last Query</div><div><code>' + esc(db.last_op || '—') + '</code> · ' + esc(fmtMs(db.last_query_ms)) + (db.last_query_at ? (' <span class="muted">at ' + esc(db.last_query_at) + '</span>') : '') + '</div>';
    } else {
      html += '<div class="kv-k">Recorded Queries</div><div class="muted">0 recorded CLI queries yet (run doc-search.py / code-search.py to record timings)</div>';
    }
    html += '<div class="kv-k">Live Read Probe</div><div>last <b>' + esc(fmtMs(db.probe_ms)) + '</b> · avg ' + esc(fmtMs(db.probe_avg_ms)) + ' · p95 ' + esc(fmtMs(db.probe_p95_ms)) + ' <span class="muted">(' + esc(String(db.probe_samples || 0)) + ' samples)</span></div>';
    if (db.error) {
      html += '<div class="kv-k">Error</div><div style="color:var(--danger)">' + esc(db.error) + '</div>';
    }
    html += '</div>';

    if ((db.tables || []).length) {
      html += '<div class="detail-section"><div class="detail-label">Tables (' + db.tables.length + ')</div>';
      html += '<table><tr><th>Table</th><th>Rows</th></tr>';
      db.tables.forEach(function(t) {
        html += '<tr><td><code>' + esc(t.name) + '</code></td><td>' + esc(String(t.rows)) + '</td></tr>';
      });
      html += '</table></div>';
    }
    if ((db.indexes || []).length) {
      html += '<div class="detail-section"><div class="detail-label">Indexes (' + db.indexes.length + ')</div>';
      html += '<div class="detail-body"><code>' + esc(db.indexes.join(', ')) + '</code></div></div>';
    }
    if ((db.recent_queries || []).length) {
      html += '<div class="detail-section"><div class="detail-label">Recent Queries (latest first)</div>';
      html += '<table><tr><th>Time</th><th>Tool</th><th>Op</th><th>Duration</th><th>Status</th></tr>';
      db.recent_queries.forEach(function(q) {
        html += '<tr><td>' + esc(q.time || '—') + '</td><td>' + esc(q.tool || '—') + '</td><td><code>' + esc(q.op || 'query') + '</code></td><td><b>' + esc(fmtMs(q.ms)) + '</b></td><td>' + (q.ok ? '<span class="pill pill-done">OK</span>' : '<span class="pill pill-failed">ERR</span>') + '</td></tr>';
      });
      html += '</table></div>';
    }

    bodyEl.innerHTML = html;
    originalInputs = modalInputs();
    modalOpen = true;
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
  }

  function openQuestion(id) {
    const q = (data.questions || []).find(function(x) { return String(x.id) === String(id); });
    if (!q) return;
    titleEl.innerHTML = 'Q' + esc(q.id) + ' · ' + esc(q.title) + ' <span class="pill pill-blocked">' + esc((q.status || 'open').toUpperCase()) + '</span>';
    subEl.textContent = (q.asked ? 'Asked: ' + q.asked : '') + (q.board ? ' · Board: ' + q.board : '');

    let html = '';
    if (q.question) {
      html += '<div class="detail-section" style="margin-top:0;border-top:none;padding-top:0"><div class="detail-label">Question</div><div class="detail-body">' + esc(q.question) + '</div></div>';
    }
    if (q.default) {
      html += '<div class="detail-section"><div class="detail-label">Default (bare "OK")</div><div class="detail-body"><b>' + esc(q.default) + '</b></div></div>';
    }
    if ((q.tasks || []).length) {
      html += '<div class="detail-section"><div class="detail-label">Tasks</div><div class="detail-body">' + q.tasks.map(function(t) { return '<span class="clickable task-chip" role="button" tabindex="0" data-kind="task" data-id="' + esc(t) + '" title="Open task T' + esc(t) + '">T' + esc(t) + '</span>'; }).join(' ') + '</div></div>';
    }
    const extraFields = (q.fields || []).filter(function(f) { return f.key !== 'Question' && f.key !== 'Default (OK =)' && f.key !== 'Tasks'; });
    if (extraFields.length) {
      html += '<div class="detail-section"><div class="detail-label">Details</div><div class="kv-grid">';
      extraFields.forEach(function(f) { html += '<div class="kv-k">' + esc(f.key) + '</div><div class="detail-body">' + esc(f.value) + '</div>'; });
      html += '</div></div>';
    }
    if (data.auto_refresh) {
      const optMatches = String(q.question || '').match(/\([a-z]\)\s*[^()\n;]+/gi) || [];
      html += '<div class="detail-section"><div class="detail-label">Answer Question</div><div class="q-form">';
      if (q.default || optMatches.length) {
        html += '<div class="q-quick-opts">';
        if (q.default) {
          html += '<button type="button" class="reset-btn" data-q-fill="OK">Accept Default (OK)</button>';
        }
        optMatches.slice(0, 6).forEach(function(opt) {
          const clean = opt.trim().replace(/[?.!,;\s]+$/, '');
          const label = clean.length > 42 ? clean.slice(0, 40) + '…' : clean;
          html += '<button type="button" class="reset-btn" data-q-fill="' + esc(clean) + '">' + esc(label) + '</button>';
        });
        html += '</div>';
      }
      html += '<textarea id="smk-q-answer-input" name="q_answer" class="q-textarea" placeholder="Type your answer (or click an option above)..."></textarea>';
      html += '<div class="q-actions"><button type="button" id="smk-q-answer-submit" class="btn-primary">Submit Answer</button><button type="button" id="smk-modal-close-q-btn" class="btn-danger">Close Question</button><span id="smk-q-answer-status" class="q-status"></span></div>';
      html += '</div></div>';
    }
    html += '<div class="detail-section"><div class="detail-label">Answer via CLI</div>';
    html += '<div class="cmd-box">python3 -I session-master-kit/master.py q-answer ' + esc(q.id) + ' "answer text"</div></div>';

    bodyEl.innerHTML = html;
    const ansInput = document.getElementById('smk-q-answer-input');
    const ansBtn = document.getElementById('smk-q-answer-submit');
    const modalCloseQBtn = document.getElementById('smk-modal-close-q-btn');
    const ansStatus = document.getElementById('smk-q-answer-status');
    if (modalCloseQBtn) {
      modalCloseQBtn.addEventListener('click', function() { openCloseItemModal('question', q.id); });
    }
    bodyEl.querySelectorAll('button[data-q-fill]').forEach(function(b) {
      b.addEventListener('click', function() {
        if (ansInput) { ansInput.value = b.dataset.qFill; ansInput.focus(); }
      });
    });
    if (ansBtn && ansInput) {
      ansBtn.addEventListener('click', function() {
        const ans = ansInput.value.trim();
        if (!ans) {
          if (ansStatus) { ansStatus.className = 'q-status err'; ansStatus.textContent = 'Please enter an answer first.'; }
          ansInput.focus();
          return;
        }
        ansBtn.disabled = true;
        if (ansStatus) { ansStatus.className = 'q-status muted'; ansStatus.textContent = 'Saving answer...'; }
        fetch('/api/q-answer', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: q.id, answer: ans })
        }).then(function(resp) {
          return resp.json().then(function(j) { return { ok: resp.ok && j.ok, data: j }; });
        }).then(function(res) {
          if (res.ok) {
            if (ansStatus) { ansStatus.className = 'q-status ok'; ansStatus.textContent = 'Answered! Refreshing...'; }
            setTimeout(function() { reloadPage(); }, 350);
          } else {
            ansBtn.disabled = false;
            if (ansStatus) { ansStatus.className = 'q-status err'; ansStatus.textContent = (res.data && res.data.error) || 'Failed to save answer.'; }
          }
        }).catch(function(err) {
          ansBtn.disabled = false;
          if (ansStatus) { ansStatus.className = 'q-status err'; ansStatus.textContent = 'Request failed: ' + err; }
        });
      });
    }
    originalInputs = modalInputs();
    modalOpen = true;
    restorableDialog = {kind: 'question', id: q.id};
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
  }

  document.querySelectorAll('[data-comment-note]').forEach(button => {
    button.addEventListener('click', () => {
      const id = button.dataset.commentNote;
      titleEl.textContent = 'Comment on ' + id;
      subEl.textContent = 'Saved in the project improvement ledger';
      bodyEl.innerHTML = '<form class="t-form"><label for="smk-note-text">Comment or instruction</label>'
        + '<textarea id="smk-note-text" class="t-input" rows="5" maxlength="4000" required></textarea>'
        + '<div><button class="btn-primary" type="submit">Save comment</button></div><div role="status"></div></form>';
      const form = bodyEl.querySelector('form');
      const input = form.querySelector('textarea');
      form.addEventListener('submit', async ev => {
        ev.preventDefault();
        const save = form.querySelector('button');
        const status = form.querySelector('[role=status]');
        save.disabled = true;
        try {
          const response = await fetch('/api/improvement-comment', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({id, text: input.value, fence: data.master.fence_token, server_id: restart.dataset.server})
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || 'Comment failed');
          reloadPage();
        } catch (error) {
          status.textContent = error.message;
          save.disabled = false;
        }
      });
      originalInputs = modalInputs();
      modalOpen = true;
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      input.focus();
    });
  });

  function openAddTaskModal(editTask) {
    if (!data.auto_refresh) return;
    if (typeof closePanelSettings === 'function' && settingsPanelOpen) closePanelSettings();
    if (typeof setPanelsMenuOpen === 'function' && panelsMenuOpen) setPanelsMenuOpen(false);
    const m = data.master || {};
    const mName = m.name || '(none)';
    const mState = (m.state || (m.alive ? 'alive' : 'none')).toUpperCase();
    titleEl.innerHTML = 'New Task <span class="pill pill-in_progress">FOR MASTER TRIAGE</span>';
    subEl.textContent = 'Target master: ' + mName + ' (' + mState + ') · Added to open tasks & posted to master inbox';

    let html = '<div class="t-note-box">Submitted tasks are added to the project ledger and posted to the <b>master session inbox</b> so the master can review, estimate, clarify, or delegate them.</div>';
    html += '<form id="smk-t-form" class="t-form" style="margin-top:10px">';
    html += '<div class="t-field"><label for="smk-t-title">Task Title *</label><input id="smk-t-title" name="t_title" type="text" class="t-input" maxlength="200" required placeholder="Short imperative title (e.g. Add OAuth token refresh)"></div>';
    html += '<div class="t-field"><label for="smk-t-desc">Description / Context for Master</label><textarea id="smk-t-desc" name="t_desc" class="q-textarea" maxlength="4000" placeholder="Goals, constraints, files, or open questions for the master session to process &amp; decide..."></textarea></div>';
    html += '<div class="t-grid">';
    const selectedProject = projectFilter.value.slice(2) || data.project;
    const projects = new Set([data.project, ...data.tasks.map(t => t.project).filter(Boolean)]);
    html += '<div class="t-field"><label for="smk-t-project">Target project</label><input id="smk-t-project" class="t-input" list="smk-projects" maxlength="120" required value="' + esc(selectedProject) + '"><datalist id="smk-projects">';
    projects.forEach(name => { html += '<option value="' + esc(name) + '"></option>'; });
    html += '</datalist></div>';
    html += '<div class="t-field"><label for="smk-t-imp">Priority</label><select id="smk-t-imp" name="t_importance" class="t-select"><option value="critical">Critical</option><option value="high">High</option><option value="medium" selected>Medium</option><option value="low">Low</option></select></div>';
    html += '<div class="t-field"><label for="smk-t-cat">Category (optional)</label><select id="smk-t-cat" name="t_category" class="t-select"><option value="">(master decides)</option>';
    (data.task_categories || []).forEach(function(c) {
      html += '<option value="' + esc(c) + '">' + esc(c) + '</option>';
    });
    html += '</select></div>';
    if (data.has_task_progress) {
      html += '<div class="t-field"><label for="smk-t-est">Estimate (optional)</label><input id="smk-t-est" name="t_est" type="text" class="t-input" maxlength="30" placeholder="e.g. 30m, 2h"></div>';
    }
    const gsCatalog = (data.general_settings && data.general_settings.providers_catalog) || [];
    html += '<div class="t-field"><label for="smk-t-prov">Provider override (optional)</label><select id="smk-t-prov" name="t_provider" class="t-select"><option value="">(auto — Providers Settings)</option>';
    gsCatalog.forEach(function(pc) {
      const tags = [];
      if (pc.is_master) tags.push('master');
      else if (pc.enabled) tags.push('enabled');
      else if (pc.detected) tags.push('available');
      const pq = pc.quota || {};
      if (pq.remaining_pct != null) {
        const remS = Math.round(Number(pq.remaining_pct)) + '% left';
        tags.push(pq.status === 'exhausted' ? (remS + ' — exhausted') : (pq.status === 'low' ? (remS + ' — low') : remS));
      } else if (pc.is_local) {
        tags.push('local');
      }
      const noLocal = pc.is_local && !(pc.installed_models || []).length;
      if (noLocal) tags.push(pc.model_discovery === 'empty' ? 'no local models' : 'model probe unavailable');
      const suffix = tags.length ? (' [' + tags.join(', ') + ']') : '';
      html += '<option value="' + esc(pc.id) + '"' + (noLocal ? ' disabled' : '') + '>' + esc((pc.label || pc.id) + suffix) + '</option>';
    });
    html += '</select></div>';
    html += '<div class="t-field"><label for="smk-t-model">Model override (optional)</label><select id="smk-t-model" name="t_model" class="t-select"><option value="">(auto / provider default)</option></select>'
      + '<input id="smk-t-model-custom" type="text" class="t-input" maxlength="80" placeholder="Enter custom model id (e.g. o3, qwen2.5-coder:32b)" style="display:none;margin-top:4px"></div>';
    html += '</div>';
    html += '<div class="q-actions"><button type="submit" id="smk-t-submit" class="btn-primary">Submit to Master</button><span id="smk-t-status" class="q-status"></span></div>';
    html += '</form>';

    bodyEl.innerHTML = html;
    const formEl = document.getElementById('smk-t-form');
    const titleInp = document.getElementById('smk-t-title');
    const descInp = document.getElementById('smk-t-desc');
    const impSel = document.getElementById('smk-t-imp');
    const catInp = document.getElementById('smk-t-cat');
    const estInp = document.getElementById('smk-t-est');
    const provSel = document.getElementById('smk-t-prov');
    const modelSel = document.getElementById('smk-t-model');
    const modelCustomInp = document.getElementById('smk-t-model-custom');
    const subBtn = document.getElementById('smk-t-submit');
    const stEl = document.getElementById('smk-t-status');
    if (editTask) {
      titleEl.textContent = 'Edit T' + editTask.id;
      subEl.textContent = 'Only tasks that have never started can be edited.';
      bodyEl.querySelector('.t-note-box').hidden = true;
      openTaskId = null;
      bodyEl.scrollTop = 0;
      impSel.value = editTask.importance;
      catInp.value = editTask.category || '';
      if (editTask.category) catInp.options[0].disabled = true;
      if (estInp && editTask.est_seconds != null) {
        estInp.value = editTask.est_seconds % 60 ? editTask.est_seconds + 's' : (editTask.est_seconds / 60) + 'm';
        estInp.required = true;
      }
      const projectInp = document.getElementById('smk-t-project');
      if (projectInp) {
        projectInp.value = editTask.project || '';
        projectInp.required = !!editTask.project;
      }
      titleInp.value = editTask.title;
      descInp.value = editTask.task;
      subBtn.textContent = 'Save changes';
    }

    function populateModelOptions(selectedProv) {
      if (!modelSel) return;
      const prev = modelSel.value;
      let mhtml = '<option value="">(auto / provider default)</option>';
      function renderModelOpt(md, provId) {
        if (md.available !== true) return '';
        const pAttr = provId ? (' data-prov="' + esc(provId) + '"') : '';
        return '<option value="' + esc(md.name) + '"' + pAttr + '>' + esc(md.name) + '</option>';
      }
      if (selectedProv) {
        const pc = gsCatalog.find(function(x) { return x.id === selectedProv; });
        const details = (pc && pc.models_detail) || [];
        details.forEach(function(md) { mhtml += renderModelOpt(md, ''); });
      } else {
        const shown = gsCatalog.filter(function(pc) { return pc.enabled || pc.detected; });
        (shown.length ? shown : gsCatalog).forEach(function(pc) {
          const details = pc.models_detail || [];
          if (!details.length) return;
          const pq = pc.quota || {};
          let grpTag = '';
          if (pq.remaining_pct != null) {
            const remS = Math.round(Number(pq.remaining_pct)) + '% left';
            grpTag = ' (' + (pq.status === 'exhausted' ? (remS + ' — exhausted') : remS) + ')';
          } else if (pc.is_local) {
            grpTag = ' (local)';
          }
          mhtml += '<optgroup label="' + esc((pc.label || pc.id) + grpTag) + '">';
          details.forEach(function(md) { mhtml += renderModelOpt(md, pc.id); });
          mhtml += '</optgroup>';
        });
      }
      mhtml += '<option value="__custom__">Custom model...</option>';
      modelSel.innerHTML = mhtml;
      if (prev && Array.from(modelSel.options).some(function(o) { return o.value === prev; })) {
        modelSel.value = prev;
      } else {
        modelSel.value = '';
      }
      if (modelCustomInp) modelCustomInp.style.display = (modelSel.value === '__custom__') ? '' : 'none';
    }
    if (editTask && editTask.override_provider) provSel.value = editTask.override_provider;
    populateModelOptions(provSel.value);
    if (editTask && editTask.override_model) {
      modelSel.value = editTask.override_model;
      if (!modelSel.value) {
        modelSel.value = '__custom__';
        modelCustomInp.value = editTask.override_model;
        modelCustomInp.style.display = '';
      }
    }
    // Omit unchanged scheduling and routing fields, including unavailable model overrides.
    const initialProvider = provSel.value;
    const initialEstimate = estInp ? estInp.value : '';
    if (provSel) provSel.addEventListener('change', function() {
      populateModelOptions(provSel.value);
    });
    if (modelSel) modelSel.addEventListener('change', function() {
      const isCust = modelSel.value === '__custom__';
      if (modelCustomInp) {
        modelCustomInp.style.display = isCust ? '' : 'none';
        if (isCust) setTimeout(function() { modelCustomInp.focus(); }, 10);
      }
      const opt = modelSel.options[modelSel.selectedIndex];
      if (!isCust && opt && opt.dataset && opt.dataset.prov && provSel && !provSel.value) {
        provSel.value = opt.dataset.prov;
      }
    });

    function submitTask(ev) {
      if (ev) ev.preventDefault();
      const title = titleInp ? titleInp.value.trim() : '';
      const description = descInp ? descInp.value.trim() : '';
      const importance = impSel ? impSel.value : 'medium';
      const project = document.getElementById('smk-t-project').value;
      const category = catInp ? catInp.value.trim() : '';
      const est = estInp ? estInp.value.trim() : '';
      const provider = provSel ? provSel.value.trim() : '';
      const rawModel = modelSel ? modelSel.value : '';
      const model = (rawModel === '__custom__') ? (modelCustomInp ? modelCustomInp.value.trim() : '') : rawModel.trim();
      if (!title) {
        if (stEl) { stEl.className = 'q-status err'; stEl.textContent = 'Please enter a task title.'; }
        if (titleInp) titleInp.focus();
        return;
      }
      if (subBtn) subBtn.disabled = true;
      const changes = {};
      if (editTask) {
        if (importance !== editTask.importance) changes.importance = importance;
        if (est !== initialEstimate) changes.est = est;
        if (category && category !== editTask.category) changes.category = category;
        if (provider !== initialProvider || model !== editTask.override_model) Object.assign(changes, {provider, model});
        const projectInp = document.getElementById('smk-t-project');
        if (projectInp && projectInp.value !== editTask.project) changes.project = projectInp.value;
      }
      if (stEl) { stEl.className = 'q-status muted'; stEl.textContent = editTask ? 'Saving changes...' : 'Submitting task to master...'; }
      fetch(editTask ? '/api/t-edit' : '/api/t-add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(editTask ? {id: editTask.id, version: editTask.edit_version, title, description, ...changes} : { title: title, description: description, project: project, importance: importance, category: category, est: est, provider: provider, model: model })
      }).then(function(resp) {
        return resp.json().then(function(j) { return { ok: resp.ok && j.ok, data: j }; });
      }).then(function(res) {
        if (res.ok) {
          if (!editTask && projectFilter.value && projectFilter.value !== 'p:' + project.trim()) {
            try { sessionStorage.removeItem(projectFilterKey); } catch (e) {}
          }
          if (stEl) { stEl.className = 'q-status ok'; stEl.textContent = (res.data && res.data.message) ? (res.data.message + ' Refreshing...') : 'Task submitted! Refreshing...'; }
          setTimeout(function() { reloadPage(); }, 450);
        } else {
          if (subBtn) subBtn.disabled = false;
          if (stEl) { stEl.className = 'q-status err'; stEl.textContent = (res.data && res.data.error) || 'Failed to add task.'; }
        }
      }).catch(function(err) {
        if (subBtn) subBtn.disabled = false;
        if (stEl) { stEl.className = 'q-status err'; stEl.textContent = 'Request failed: ' + err; }
      });
    }

    if (formEl) formEl.addEventListener('submit', submitTask);
    if (descInp) {
      descInp.addEventListener('keydown', function(ev) {
        if ((ev.metaKey || ev.ctrlKey) && ev.key === 'Enter') submitTask(ev);
      });
    }
    originalInputs = modalInputs();
    modalOpen = true;
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
    if (titleInp) setTimeout(function() { titleInp.focus(); }, 10);
  }
  const addTaskBtn = document.getElementById('smk-add-task-btn');
  if (addTaskBtn) {
    addTaskBtn.addEventListener('click', function(ev) {
      ev.stopPropagation();
      openAddTaskModal();
    });
  }

  function openCloseItemModal(kind, id) {
    if (!data.auto_refresh) return;
    if (typeof closePanelSettings === 'function' && settingsPanelOpen) closePanelSettings();
    if (typeof setPanelsMenuOpen === 'function' && panelsMenuOpen) setPanelsMenuOpen(false);
    const isTask = kind === 'task';
    const item = isTask
      ? (data.tasks || []).find(function(x) { return String(x.id) === String(id); })
      : (data.questions || []).find(function(x) { return String(x.id) === String(id); });
    const label = (isTask ? 'T' : 'Q') + String(id);
    const itemTitle = item ? (item.title || '') : '';
    titleEl.innerHTML = 'Close ' + (isTask ? 'Task ' : 'Question ') + esc(label);
    subEl.textContent = itemTitle;

    let html = '<form id="smk-close-item-form" class="t-form">';
    if (isTask) {
      html += '<div class="t-field"><label for="smk-close-outcome">Outcome</label><select id="smk-close-outcome" name="close_outcome" class="t-select">';
      html += '<option value="done" selected>Done (completed)</option>';
      html += '<option value="cancelled">Cancelled</option>';
      html += '<option value="superseded">Superseded</option>';
      html += '<option value="duplicate">Duplicate</option>';
      html += '<option value="failed">Failed</option>';
      html += '</select></div>';
      html += '<div class="t-field"><label for="smk-close-note">Closing Note / Result (optional)</label><input id="smk-close-note" name="close_note" type="text" class="t-input" maxlength="1000" placeholder="Closed from dashboard"></div>';
    } else {
      if (item && item.default) {
        html += '<div class="q-quick-opts"><button type="button" class="reset-btn" id="smk-close-q-default">Accept Default (OK)</button></div>';
      }
      html += '<div class="t-field"><label for="smk-close-note">Closing Answer / Reason (optional)</label><input id="smk-close-note" name="close_note" type="text" class="t-input" maxlength="1000" placeholder="Closed from dashboard"></div>';
    }
    html += '<div class="q-actions"><button type="submit" id="smk-close-submit" class="btn-danger">Close ' + esc(label) + '</button><button type="button" id="smk-close-cancel" class="reset-btn">Cancel</button><span id="smk-close-status" class="q-status"></span></div>';
    html += '</form>';

    bodyEl.innerHTML = html;
    const formEl = document.getElementById('smk-close-item-form');
    const outSel = document.getElementById('smk-close-outcome');
    const noteInp = document.getElementById('smk-close-note');
    const defBtn = document.getElementById('smk-close-q-default');
    const subBtn = document.getElementById('smk-close-submit');
    const cancelBtn = document.getElementById('smk-close-cancel');
    const stEl = document.getElementById('smk-close-status');
    if (cancelBtn) cancelBtn.addEventListener('click', closeModal);
    if (defBtn && noteInp) {
      defBtn.addEventListener('click', function() { noteInp.value = 'OK'; noteInp.focus(); });
    }
    if (formEl) {
      formEl.addEventListener('submit', function(ev) {
        ev.preventDefault();
        if (subBtn) subBtn.disabled = true;
        if (stEl) { stEl.className = 'q-status muted'; stEl.textContent = 'Closing ' + label + '...'; }
        const endpoint = isTask ? '/api/t-close' : '/api/q-close';
        const payload = isTask
          ? { id: id, outcome: outSel ? outSel.value : 'done', result: noteInp ? noteInp.value.trim() : '' }
          : { id: id, reason: noteInp ? noteInp.value.trim() : '' };
        fetch(endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        }).then(function(resp) {
          return resp.json().then(function(j) { return { ok: resp.ok && j.ok, data: j }; });
        }).then(function(res) {
          if (res.ok) {
            if (stEl) { stEl.className = 'q-status ok'; stEl.textContent = (res.data && res.data.message) ? (res.data.message + ' Refreshing...') : (label + ' closed! Refreshing...'); }
            setTimeout(function() { reloadPage(); }, 350);
          } else {
            if (subBtn) subBtn.disabled = false;
            if (stEl) { stEl.className = 'q-status err'; stEl.textContent = (res.data && res.data.error) || ('Failed to close ' + label + '.'); }
          }
        }).catch(function(err) {
          if (subBtn) subBtn.disabled = false;
          if (stEl) { stEl.className = 'q-status err'; stEl.textContent = 'Request failed: ' + err; }
        });
      });
    }
    originalInputs = modalInputs();
    modalOpen = true;
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
    if (noteInp) setTimeout(function() { noteInp.focus(); }, 10);
  }

  function triggerTaskAction(action, id, btnEl, statusEl) {
    if (!data.auto_refresh) return;
    const isStart = action === 'start';
    const endpoint = '/api/t-' + action;
    const origText = btnEl ? btnEl.textContent : '';
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = {reset: 'Resetting...', start: 'Starting...', pause: 'Pausing...', resume: 'Resuming...'}[action] || 'Bumping...';
    }
    if (statusEl) {
      statusEl.className = 'q-status muted';
      statusEl.textContent = ({start: 'Starting T', pause: 'Pausing T', resume: 'Resuming T'}[action] || 'Prioritizing T') + id + '...';
    }
    fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: id })
    }).then(function(resp) {
      return resp.json().then(function(j) { return { ok: resp.ok && j.ok, data: j }; });
    }).then(function(res) {
      if (res.ok) {
        if (statusEl) {
          statusEl.className = 'q-status ok';
          statusEl.textContent = ((res.data && res.data.message) || 'Updated!') + ' Refreshing...';
        }
        setTimeout(function() { reloadPage(); }, 300);
      } else {
        if (btnEl) { btnEl.disabled = false; btnEl.textContent = origText; }
        const errMsg = (res.data && res.data.error) || ('Failed to ' + action + ' T' + id);
        if (statusEl) { statusEl.className = 'q-status err'; statusEl.textContent = errMsg; }
        else if (action === 'reset') window.alert(errMsg);
      }
    }).catch(function(err) {
      if (btnEl) { btnEl.disabled = false; btnEl.textContent = origText; }
      if (statusEl) { statusEl.className = 'q-status err'; statusEl.textContent = 'Request failed: ' + err; }
    });
  }

  document.addEventListener('click', function(ev) {
    const resetBtn = ev.target.closest('[data-reset-task]');
    if (resetBtn) {
      if (!resetBtn.disabled) triggerTaskAction('reset', resetBtn.dataset.resetTask, resetBtn, null);
      return;
    }
    const editBtn = ev.target.closest('[data-edit-task]');
    if (editBtn) {
      const task = data.tasks.find(t => String(t.id) === editBtn.dataset.editTask);
      if (task && task.editable) openAddTaskModal(task);
      return;
    }
    const startTaskBtn = ev.target && ev.target.closest ? ev.target.closest('.item-start-btn[data-start-task]') : null;
    if (startTaskBtn) {
      ev.stopPropagation();
      if (!startTaskBtn.disabled) triggerTaskAction('start', startTaskBtn.dataset.startTask, startTaskBtn, null);
      return;
    }
    const prioTaskBtn = ev.target && ev.target.closest ? ev.target.closest('.item-prio-btn[data-prio-task]') : null;
    if (prioTaskBtn) {
      ev.stopPropagation();
      if (!prioTaskBtn.disabled) triggerTaskAction('prioritize', prioTaskBtn.dataset.prioTask, prioTaskBtn, null);
      return;
    }
    const pauseBtn = ev.target && ev.target.closest ? ev.target.closest('[data-pause-task], [data-resume-task]') : null;
    if (pauseBtn) {
      ev.stopPropagation();
      if (!pauseBtn.disabled) {
        const resuming = pauseBtn.dataset.resumeTask !== undefined;
        triggerTaskAction(resuming ? 'resume' : 'pause', resuming ? pauseBtn.dataset.resumeTask : pauseBtn.dataset.pauseTask, pauseBtn, null);
      }
      return;
    }
    const closeItemBtn = ev.target && ev.target.closest ? ev.target.closest('.item-close-btn[data-close-kind]') : null;
    if (closeItemBtn) {
      ev.stopPropagation();
      openCloseItemModal(closeItemBtn.dataset.closeKind, closeItemBtn.dataset.closeId);
      return;
    }
    const card = ev.target.closest('.clickable[data-kind]');
    if (card) {
      if (card.dataset.kind === 'task') openTask(card.dataset.id);
      else if (card.dataset.kind === 'question') openQuestion(card.dataset.id);
      else if (card.dataset.kind === 'sqlite') openSqliteDb(card.dataset.id);
      else if (card.dataset.kind === 'agent') openAgentOutput(card.dataset.id);
    }
  });
  document.addEventListener('keydown', function(ev) {
    if (ev.key === 'Escape' && modalOpen) { closeModal(); return; }
    if ((ev.key === 'Enter' || ev.key === ' ') && document.activeElement && document.activeElement.matches('.clickable[data-kind]')) {
      ev.preventDefault();
      const card = document.activeElement;
      if (card.dataset.kind === 'task') openTask(card.dataset.id);
      else if (card.dataset.kind === 'question') openQuestion(card.dataset.id);
      else if (card.dataset.kind === 'sqlite') openSqliteDb(card.dataset.id);
      else if (card.dataset.kind === 'agent') openAgentOutput(card.dataset.id);
    }
  });
  closeBtn.addEventListener('click', closeModal);

  // Dialogs are modal: the page behind is inert, focus stays inside, and only the dialog's own controls or Escape close it.
  let focusBeforeModal = null;
  function setPageInert(inert, keep) {
    Array.prototype.forEach.call(document.body.children, function(el) {
      if (el !== keep && el.tagName !== 'SCRIPT') el.inert = inert;
    });
  }
  function focusableIn(root) {
    return Array.prototype.filter.call(
      root.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'),
      function(el) { return !el.disabled && el.getClientRects().length > 0; });
  }
  new MutationObserver(function() {
    const open = modal.classList.contains('open');
    if (open && !modal.dataset.modalActive) {
      modal.dataset.modalActive = '1';
      focusBeforeModal = document.activeElement;
      setPageInert(true, modal);
      const target = bodyEl.querySelector('textarea, input, select') || closeBtn;
      if (target && !modal.contains(document.activeElement)) target.focus();
    } else if (!open && modal.dataset.modalActive) {
      delete modal.dataset.modalActive;
      setPageInert(false, modal);
      if (focusBeforeModal && document.contains(focusBeforeModal) && typeof focusBeforeModal.focus === 'function') focusBeforeModal.focus();
      focusBeforeModal = null;
    }
  }).observe(modal, {attributes: true, attributeFilter: ['class']});
  // Keep Tab / Shift+Tab inside the open dialog (main dialog first, then a panel settings popover).
  document.addEventListener('keydown', function(ev) {
    if (ev.key !== 'Tab') return;
    const root = modal.classList.contains('open') ? modal : document.querySelector('.panel-settings-pop');
    if (!root) return;
    const items = focusableIn(root);
    if (!items.length) { ev.preventDefault(); return; }
    const first = items[0];
    const last = items[items.length - 1];
    if (!root.contains(document.activeElement)) { ev.preventDefault(); first.focus(); }
    else if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
  });
  function setChartMode(mode) {
    const isAll = mode === 'all';
    document.querySelectorAll('.chart-prov-view').forEach(function(v) {
      const f = v.querySelector('.chart-mode-fresh');
      const a = v.querySelector('.chart-mode-all');
      if (f) f.style.display = isAll ? 'none' : '';
      if (a) a.style.display = isAll ? '' : 'none';
    });
    document.querySelectorAll('.chart-tab').forEach(function(btn) {
      btn.classList.toggle('active', btn.dataset.chartMode === (isAll ? 'all' : 'fresh'));
    });
    try { sessionStorage.setItem('smk_chart_mode', isAll ? 'all' : 'fresh'); } catch (e) {}
    writeCookie('smk_chart_mode', isAll ? 'all' : 'fresh', 31536000);
    if (settingsPanelOpen === 'chart-24h') {
      const psSel = document.querySelector('.panel-settings-pop select[data-ps-key="mode"]');
      if (psSel) psSel.value = isAll ? 'all' : 'fresh';
    }
    updateSettingsBtnState('chart-24h');
  }
  function setChartProvider(prov) {
    const sel = document.getElementById('smk-chart-provider');
    const views = document.querySelectorAll('.chart-prov-view');
    let matched = false;
    views.forEach(function(v) {
      const hit = v.dataset.chartProv === prov;
      if (hit) matched = true;
    });
    const target = matched ? prov : 'all';
    views.forEach(function(v) {
      v.style.display = v.dataset.chartProv === target ? '' : 'none';
    });
    if (sel) sel.value = target;
    writeCookie('smk_chart_provider', target, 31536000);
    if (settingsPanelOpen === 'chart-24h') {
      const psSel = document.querySelector('.panel-settings-pop select[data-ps-key="provider"]');
      if (psSel) psSel.value = target;
    }
    updateSettingsBtnState('chart-24h');
  }
  // Keep each chart range independent and cookie-persisted while sharing the provider/series controls.
  function setTokenChartRange(chartKey, range) {
    const choices = ['24h', 'weekly', '2weeks', 'monthly'];
    const fallback = chartKey === 'upper' ? '24h' : 'weekly';
    const target = choices.indexOf(range) >= 0 ? range : fallback;
    const group = document.querySelector('.chart-range-group[data-chart-group="' + chartKey + '"]');
    if (!group) return;
    group.querySelectorAll('.chart-range-view').forEach(function(view) {
      view.style.display = view.dataset.chartRange === target ? '' : 'none';
    });
    const selector = document.querySelector('.chart-range-select[data-chart-range-select="' + chartKey + '"]');
    if (selector) selector.value = target;
    const panelId = chartKey === 'upper' ? 'chart-24h' : 'chart-history';
    const card = document.querySelector('.card[data-panel-id="' + panelId + '"]');
    const title = card && card.querySelector('.token-chart-title');
    const labels = {'24h': 'Last 24h', weekly: 'Weekly', '2weeks': '2 Weeks', monthly: 'Monthly'};
    if (title) title.textContent = 'Token Usage (' + labels[target] + ')';
    writeCookie('smk_chart_range_' + chartKey, target, 31536000);
  }
  document.querySelectorAll('.chart-range-select').forEach(function(sel) {
    sel.addEventListener('change', function() { setTokenChartRange(sel.dataset.chartRangeSelect, sel.value); });
  });
  document.querySelectorAll('.chart-tab').forEach(function(btn) {
    btn.addEventListener('click', function() { setChartMode(btn.dataset.chartMode); });
  });
  const chartProvSel = document.getElementById('smk-chart-provider');
  if (chartProvSel) {
    chartProvSel.addEventListener('change', function() { setChartProvider(chartProvSel.value); });
  }

  // Drag-and-drop panel reordering & per-panel settings persisted in cookies
  const COOKIE_NAME = 'smk_panel_order';
  const HIDDEN_COOKIE = 'smk_hidden_panels';
  const SETTINGS_COOKIE = 'smk_panel_settings';
  const grid = document.getElementById('smk-grid');
  const SCROLL_STATE_KEY = 'smk_scroll_v1:' + encodeURIComponent(data.project_key || data.project || window.location.pathname);
  const projectFilter = document.getElementById('smk-task-project');
  const projectFilterKey = 'smk_task_project:' + data.project_key;
  try {
    projectFilter.value = sessionStorage.getItem(projectFilterKey) || '';
    if (projectFilter.selectedIndex < 0) {
      projectFilter.value = '';
      sessionStorage.removeItem(projectFilterKey);
    }
  } catch (e) {}
  projectFilter.addEventListener('change', function() {
    try { sessionStorage.setItem(projectFilterKey, projectFilter.value); } catch (e) {}
    applyPanelSettings('tasks');
    applyPanelSettings('questions');
    projectFilter.closest('.card').querySelector('.card-body').scrollTop = 0;
  });
  // Paused tasks are shown (dimmed, after the active ones) unless "Hide paused" is ticked; the choice survives reloads.
  const hidePaused = document.getElementById('smk-hide-paused');
  const hidePausedKey = 'smk_hide_paused:' + data.project_key;
  try { hidePaused.checked = sessionStorage.getItem(hidePausedKey) === '1'; } catch (e) {}
  hidePaused.addEventListener('change', function() {
    try { sessionStorage.setItem(hidePausedKey, hidePaused.checked ? '1' : '0'); } catch (e) {}
    applyPanelSettings('tasks');
  });
  let savedScrollState = null;
  let scrollSaveTimer = null;
  let scrollRestoreReady = false;
  const panelsBtn = document.getElementById('smk-panels-btn');
  const panelsMenu = document.getElementById('smk-panels-menu');
  const MAX_HEIGHT_FIELD = { key: 'maxHeight', label: 'Max height (scroll)', type: 'select', def: '420', options: [['260', 'Compact (260px)'], ['420', 'Standard (420px)'], ['640', 'Tall (640px)'], ['0', 'Auto (no scroll)']] };
  const PANEL_SCHEMAS = {
    'context': [
      { key: 'subagentsLimit', label: 'Max subagents', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 0] },
      { key: 'showSubagents', label: 'Show subagents list', type: 'bool', def: true },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }
    ],
    'efficiency': [
      { key: 'showDetails', label: 'Show fresh / re-reads line', type: 'bool', def: true },
      { key: 'showColdCache', label: 'Show cold-cache warnings', type: 'bool', def: true },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }
    ],
    'chart-24h': [
      { key: 'mode', label: 'Series mode', type: 'select', def: 'fresh', sync: 'chartMode', options: [['fresh', 'Fresh (In / Out)'], ['all', 'All (+ Cache Read)']] },
      { key: 'provider', label: 'Provider filter', type: 'chartProvider', def: 'all', sync: 'chartProvider' },
      { key: 'showLegend', label: 'Show legend', type: 'bool', def: true },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: true }
    ],
    'task-groups': [
      { key: 'limit', label: 'Max rows', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 0] },
      { key: 'sortBy', label: 'Sort by', type: 'select', def: 'weekly', options: [['weekly', 'Weekly tokens (high)'], ['daily', 'Daily tokens (high)'], ['group', 'Group name (A-Z)']] },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }
    ],
    'agents': [
      { key: 'limit', label: 'Max rows', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 0] },
      { key: 'sortBy', label: 'Sort by', type: 'select', def: 'weekly', options: [['weekly', 'Weekly tokens (high)'], ['daily', 'Daily tokens (high)'], ['agent', 'Agent name (A-Z)']] },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }
    ],
    'activities': [
      { key: 'limit', label: 'Top N activities', type: 'number', min: 0, max: 30, def: 5, hint: '0 = all', presets: [5, 10, 20, 0] },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }
    ],
    'tasks': [
      { key: 'recentLimit', label: 'Last N completed tasks', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 25, 0] },
      { key: 'openLimit', label: 'Max open tasks', type: 'number', min: 0, max: 50, def: 0, hint: '0 = all', presets: [5, 10, 0] },
      { key: 'showRecent', label: 'Show recently completed', type: 'bool', def: true },
      { key: 'recentExpanded', label: 'Completed section', type: 'select', def: 'auto', options: [['auto', 'Auto (open if no open tasks)'], ['always', 'Always expanded'], ['never', 'Collapsed by default']] },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: true }
    ],
    'questions': [
      { key: 'limit', label: 'Max questions', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 0] },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }
    ],
    'procs': [
      { key: 'limit', label: 'Max rows', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [5, 10, 25, 0] },
      { key: 'runningOnly', label: 'Running only', type: 'bool', def: false },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }
    ],
    'locks': [
      { key: 'limit', label: 'Max locks', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [5, 10, 25, 0] },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }
    ],
    'general-settings': [
      { key: 'showAll', label: 'Show undetected providers', type: 'bool', def: false },
      { key: 'showUsageTable', label: 'Show usage by provider table', type: 'bool', def: true },
      { key: 'sortBy', label: 'Sort usage table by', type: 'select', def: 'provider', options: [['provider', 'Provider (A-Z)'], ['est_usd', 'Est. USD (high)'], ['fresh', 'Fresh tokens (high)'], ['total_in', 'Total In (high)'], ['sessions', 'Rows (high)']] },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: true }
    ],
    'guard-savings': [MAX_HEIGHT_FIELD, { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }],
    'sqlite': [
      { key: 'sortBy', label: 'Sort databases by', type: 'select', def: 'bytes', options: [['bytes', 'Size (largest)'], ['avg_ms', 'Avg query ms (slowest)'], ['queries', 'Query count (most)'], ['rows', 'Rows (most)'], ['name', 'Name (A-Z)']] },
      { key: 'showDetails', label: 'Show storage & probe summary', type: 'bool', def: true },
      MAX_HEIGHT_FIELD,
      { key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: true }
    ]
  };
  function readCookie(name) {
    const m = document.cookie.match(new RegExp('(?:^|; )' + name.replace(/[.$?*|{}()[\]\\/+^]/g, '\\$&') + '=([^;]*)'));
    return m ? decodeURIComponent(m[1]) : '';
  }
  function writeCookie(name, val, maxAgeSec) {
    document.cookie = name + '=' + encodeURIComponent(val) + '; path=/; max-age=' + maxAgeSec + '; SameSite=Lax';
  }
  function readScrollState() {
    try {
      const value = JSON.parse(sessionStorage.getItem(SCROLL_STATE_KEY) || 'null');
      return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
    } catch (e) { return null; }
  }
  function restoreCardScroll(card) {
    if (!savedScrollState || !card || card.classList.contains('panel-hidden')) return;
    const panelId = card.dataset.panelId;
    const body = card.querySelector(':scope > .card-body');
    const position = savedScrollState.panels && savedScrollState.panels[panelId];
    if (!body || !position || !body.getClientRects().length) return;
    const top = Number(position.top);
    const left = Number(position.left);
    if (isFinite(top)) body.scrollTop = Math.max(0, top);
    if (isFinite(left)) body.scrollLeft = Math.max(0, left);
  }
  function restoreScrollState() {
    if (!grid || !savedScrollState) return;
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(restoreCardScroll);
    const x = Number(savedScrollState.x);
    const y = Number(savedScrollState.y);
    window.scrollTo(isFinite(x) ? Math.max(0, x) : 0, isFinite(y) ? Math.max(0, y) : 0);
  }
  function saveScrollState() {
    if (!grid || !scrollRestoreReady) return;
    const panels = {};
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(card) {
      const panelId = card.dataset.panelId;
      const body = card.querySelector(':scope > .card-body');
      if (!panelId || !body) return;
      if (card.classList.contains('panel-hidden')) {
        const previous = savedScrollState && savedScrollState.panels && savedScrollState.panels[panelId];
        if (previous) panels[panelId] = previous;
        return;
      }
      panels[panelId] = {top: body.scrollTop, left: body.scrollLeft};
    });
    savedScrollState = {x: window.scrollX || 0, y: window.scrollY || 0, panels: panels};
    try { sessionStorage.setItem(SCROLL_STATE_KEY, JSON.stringify(savedScrollState)); } catch (e) {}
  }
  function scheduleScrollSave() {
    if (!scrollRestoreReady || scrollSaveTimer) return;
    scrollSaveTimer = window.setTimeout(function() {
      scrollSaveTimer = null;
      saveScrollState();
    }, 120);
  }
  savedScrollState = readScrollState();
  const DETAILS_STATE_KEY = 'smk_details_v1';
  const programmaticDetailsOpen = new WeakMap();
  function readDetailsState() {
    try {
      const value = JSON.parse(localStorage.getItem(DETAILS_STATE_KEY) || '{}');
      return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    } catch (e) { return {}; }
  }
  function saveDetailsState(details, isOpen) {
    const id = details && details.dataset.detailsId;
    if (!id) return;
    const state = readDetailsState();
    state[id] = !!isOpen;
    try { localStorage.setItem(DETAILS_STATE_KEY, JSON.stringify(state)); } catch (e) {}
  }
  function clearDetailsState(id) {
    if (!id) return;
    const state = readDetailsState();
    if (!Object.prototype.hasOwnProperty.call(state, id)) return;
    delete state[id];
    try { localStorage.setItem(DETAILS_STATE_KEY, JSON.stringify(state)); } catch (e) {}
  }
  function setDetailsOpen(details, isOpen) {
    if (!details) return;
    const want = !!isOpen;
    if (details.open === want) return;
    programmaticDetailsOpen.set(details, want);
    details.open = want;
  }
  document.querySelectorAll('details').forEach(function(details, idx) {
    if (!details.dataset.detailsId) {
      const card = details.closest('.card[data-panel-id]');
      details.dataset.detailsId = (card ? card.dataset.panelId : 'page') + ':details:' + idx;
    }
    const state = readDetailsState();
    if (Object.prototype.hasOwnProperty.call(state, details.dataset.detailsId)) setDetailsOpen(details, !!state[details.dataset.detailsId]);
    details.addEventListener('toggle', function() {
      if (programmaticDetailsOpen.has(details)) {
        const expected = programmaticDetailsOpen.get(details);
        programmaticDetailsOpen.delete(details);
        if (details.open === expected) return;
      }
      saveDetailsState(details, details.open);
    });
  });
  function readPanelSettings() {
    const raw = readCookie(SETTINGS_COOKIE);
    if (!raw) return {};
    try {
      const parsed = JSON.parse(raw);
      return (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) ? parsed : {};
    } catch (e) {
      return {};
    }
  }
  function savePanelSettings(obj) {
    const cleaned = {};
    Object.keys(obj || {}).forEach(function(pid) {
      const schema = PANEL_SCHEMAS[pid] || [];
      const cur = obj[pid] || {};
      const diff = {};
      schema.forEach(function(f) {
        if (f.sync) return;
        if (Object.prototype.hasOwnProperty.call(cur, f.key) && cur[f.key] !== f.def) {
          diff[f.key] = cur[f.key];
        }
      });
      if (Object.keys(diff).length) cleaned[pid] = diff;
    });
    if (Object.keys(cleaned).length) {
      writeCookie(SETTINGS_COOKIE, JSON.stringify(cleaned), 31536000);
    } else {
      writeCookie(SETTINGS_COOKIE, '', 0);
    }
  }
  function getPanelConfig(panelId) {
    const schema = PANEL_SCHEMAS[panelId] || [];
    const saved = readPanelSettings()[panelId] || {};
    const cfg = {};
    schema.forEach(function(f) {
      if (f.sync === 'chartMode') {
        const activeTab = document.querySelector('.chart-tab.active');
        cfg[f.key] = activeTab ? (activeTab.dataset.chartMode || f.def) : (readCookie('smk_chart_mode') || f.def);
      } else if (f.sync === 'chartProvider') {
        const sel = document.getElementById('smk-chart-provider');
        cfg[f.key] = sel ? (sel.value || f.def) : (readCookie('smk_chart_provider') || f.def);
      } else if (Object.prototype.hasOwnProperty.call(saved, f.key)) {
        cfg[f.key] = saved[f.key];
      } else {
        cfg[f.key] = f.def;
      }
    });
    return cfg;
  }
  function hasCustomPanelSettings(panelId) {
    const saved = readPanelSettings()[panelId];
    if (saved && Object.keys(saved).length > 0) return true;
    if (panelId === 'chart-24h') {
      const cfg = getPanelConfig('chart-24h');
      if (cfg.mode !== 'fresh' || cfg.provider !== 'all') return true;
    }
    return false;
  }
  function setPanelSetting(panelId, key, val) {
    const schema = PANEL_SCHEMAS[panelId] || [];
    const field = schema.find(function(f) { return f.key === key; });
    if (!field) return;
    if (field.sync === 'chartMode') {
      setChartMode(String(val));
      updateSettingsBtnState(panelId);
      return;
    }
    if (field.sync === 'chartProvider') {
      setChartProvider(String(val));
      updateSettingsBtnState(panelId);
      return;
    }
    const all = readPanelSettings();
    const cur = Object.assign({}, all[panelId] || {});
    if (field.type === 'number') {
      let n = parseInt(val, 10);
      if (isNaN(n)) n = field.def;
      if (field.min != null && n < field.min) n = field.min;
      if (field.max != null && n > field.max) n = field.max;
      cur[key] = n;
    } else if (field.type === 'bool') {
      cur[key] = !!val;
    } else {
      cur[key] = String(val);
    }
    all[panelId] = cur;
    savePanelSettings(all);
    if (panelId === 'tasks' && key === 'recentExpanded') {
      clearDetailsState('tasks-recent');
    }
    applyPanelSettings(panelId);
  }
  function resetPanelSettings(panelId) {
    const all = readPanelSettings();
    delete all[panelId];
    savePanelSettings(all);
    if (panelId === 'tasks') {
      clearDetailsState('tasks-recent');
    }
    if (panelId === 'chart-24h') {
      setChartMode('fresh');
      setChartProvider('all');
    }
    applyPanelSettings(panelId);
  }
  function updateSettingsBtnState(panelId) {
    if (!grid) return;
    const card = grid.querySelector(':scope > .card[data-panel-id="' + panelId + '"]');
    if (!card) return;
    const btn = card.querySelector(':scope > .panel-settings-btn');
    if (btn) btn.classList.toggle('has-custom', hasCustomPanelSettings(panelId));
  }
  function setLimitNote(container, shown, total, panelId, noun, emptyMsg) {
    if (!container) return;
    Array.from(container.querySelectorAll(':scope > .panel-limit-note')).forEach(function(n) { n.remove(); });
    if (total <= 0) return;
    let msg = '';
    if (shown === 0 && emptyMsg) {
      msg = emptyMsg;
    } else if (shown < total) {
      msg = 'Showing ' + shown + ' of ' + total + ' ' + noun;
    }
    if (!msg) return;
    const div = document.createElement('div');
    div.className = 'panel-limit-note muted';
    div.innerHTML = '<span>' + esc(msg) + '</span><span>·</span><button type="button" class="link-btn" data-open-settings="' + esc(panelId) + '">⚙ settings</button>';
    container.appendChild(div);
  }
  function sortTableRows(table, cmp) {
    if (!table) return;
    const tbody = table.tBodies && table.tBodies[0] ? table.tBodies[0] : table;
    const rows = Array.from(table.querySelectorAll('tr.data-row'));
    if (rows.length < 2) return;
    rows.sort(cmp);
    rows.forEach(function(r) { tbody.appendChild(r); });
  }
  function applyLimitToItems(items, limit) {
    const cap = (limit && limit > 0) ? limit : items.length;
    let shown = 0;
    items.forEach(function(el, idx) {
      const show = idx < cap;
      el.style.display = show ? '' : 'none';
      if (show) shown += 1;
    });
    return shown;
  }
  function projectMatches(items) {
    // 10.9.0: items of other projects are hidden while a project is selected; "All projects" keeps everything
    const selected = projectFilter.value;
    return items.filter(function(el) {
      const match = !selected || selected === 'p:' + el.dataset.project;
      if (!match) el.style.display = 'none';
      return match;
    });
  }
  function projectHiddenNote(container, items) {
    // 10.10.0: say how many items the project filter hides, with a link back to "All projects"
    if (!container) return;
    Array.from(container.querySelectorAll(':scope > .project-hidden-note')).forEach(function(n) { n.remove(); });
    const selected = projectFilter.value;
    if (!selected) return;
    const counts = {};
    let hidden = 0;
    items.forEach(function(el) {
      if (selected === 'p:' + el.dataset.project) return;
      hidden += 1;
      const name = el.dataset.project || '(none)';
      counts[name] = (counts[name] || 0) + 1;
    });
    if (!hidden) return;
    const parts = Object.keys(counts).sort().map(function(k) { return k + ': ' + counts[k]; });
    const div = document.createElement('div');
    div.className = 'project-hidden-note muted';
    div.innerHTML = '<span>' + hidden + ' hidden by the project filter (' + esc(parts.join(', ')) + ')</span><span>·</span><button type="button" class="link-btn">Show all projects</button>';
    div.querySelector('button').addEventListener('click', function() {
      projectFilter.value = '';
      try { sessionStorage.removeItem(projectFilterKey); } catch (e) {}
      applyPanelSettings('tasks');
      applyPanelSettings('questions');
    });
    container.appendChild(div);
  }
  function applyPanelSettings(panelId) {
    if (!grid) return;
    const card = grid.querySelector(':scope > .card[data-panel-id="' + panelId + '"]');
    if (!card) return;
    const cfg = getPanelConfig(panelId);
    const body = card.querySelector(':scope > .card-body') || card;
    if (Object.prototype.hasOwnProperty.call(cfg, 'wide')) {
      card.classList.toggle('card-wide', !!cfg.wide);
    }
    if (Object.prototype.hasOwnProperty.call(cfg, 'maxHeight') && body !== card) {
      const mh = parseInt(cfg.maxHeight, 10);
      body.style.maxHeight = (mh > 0) ? (mh + 'px') : 'none';
    }
    if (panelId === 'tasks') {
      const openWrap = card.querySelector('.tasks-open-list');
      const openItems = openWrap ? Array.from(openWrap.querySelectorAll(':scope > .task-item')) : [];
      const selected = projectFilter.value;
      const matching = openItems.filter(function(el) {
        const match = (!selected || selected === 'p:' + el.dataset.project) && !(hidePaused.checked && (el.dataset.state === 'paused' || el.dataset.state === 'prerelease'));
        if (!match) el.style.display = 'none';
        return match;
      });
      if (openItems.length) document.getElementById('smk-open-count').textContent =
        (selected || hidePaused.checked) ? matching.length + ' of ' + openItems.length : openItems.length;
      const openShown = applyLimitToItems(matching, cfg.openLimit);
      setLimitNote(openWrap, openShown, matching.length, 'tasks', 'open tasks');
      projectHiddenNote(openWrap, openItems);

      const recentDetails = card.querySelector('.tasks-recent-details');
      if (recentDetails) {
        recentDetails.style.display = cfg.showRecent ? '' : 'none';
        const savedDetails = readDetailsState();
        if (Object.prototype.hasOwnProperty.call(savedDetails, recentDetails.dataset.detailsId)) setDetailsOpen(recentDetails, !!savedDetails[recentDetails.dataset.detailsId]);
        else if (cfg.recentExpanded === 'always') setDetailsOpen(recentDetails, true);
        else if (cfg.recentExpanded === 'never') setDetailsOpen(recentDetails, false);
        else setDetailsOpen(recentDetails, openItems.length === 0);
        const recentList = recentDetails.querySelector('.tasks-recent-list');
        const recentAll = recentList ? Array.from(recentList.querySelectorAll(':scope > .task-item')) : [];
        const recentItems = projectMatches(recentAll);
        const recentShown = applyLimitToItems(recentItems, cfg.recentLimit);
        const summary = recentDetails.querySelector('.tasks-recent-summary');
        if (summary) {
          summary.textContent = (recentShown < recentAll.length)
            ? ('Recently Completed (' + recentShown + ' of ' + recentAll.length + ')')
            : ('Recently Completed (' + recentAll.length + ')');
        }
        setLimitNote(recentList, recentShown, recentItems.length, 'tasks', 'completed tasks');
      }
    } else if (panelId === 'context') {
      const wrap = card.querySelector('.subctx-wrap');
      if (wrap) {
        wrap.style.display = cfg.showSubagents ? '' : 'none';
        const rows = Array.from(wrap.querySelectorAll(':scope > .subctx-row'));
        const shown = applyLimitToItems(rows, cfg.subagentsLimit);
        const title = wrap.querySelector('.subctx-title');
        if (title) title.textContent = 'Subagents (' + (shown < rows.length ? shown + ' of ' : '') + rows.length + ')';
        setLimitNote(wrap, shown, rows.length, 'context', 'subagents');
      }
    } else if (panelId === 'efficiency') {
      const det = card.querySelector('.eff-details-line');
      if (det) det.style.display = cfg.showDetails ? '' : 'none';
      const cold = card.querySelector('.cold-cache-line');
      if (cold) cold.style.display = cfg.showColdCache ? '' : 'none';
    } else if (panelId === 'general-settings') {
      const list = body.querySelector('#smk-gs-providers');
      if (list) {
        const items = Array.from(list.querySelectorAll(':scope > .gs-prov-row'));
        let shown = 0;
        items.forEach(function(item) {
          const active = item.dataset.gsActive === '1';
          const vis = cfg.showAll || active;
          item.style.display = vis ? '' : 'none';
          if (vis) shown += 1;
        });
        setLimitNote(list, shown, items.length, 'general-settings', 'providers');
      }
      const bpWrap = body.querySelector('.gs-by-prov-wrap');
      if (bpWrap) bpWrap.style.display = (cfg.showUsageTable === false) ? 'none' : '';
      const bpTable = body.querySelector('table.gs-by-prov-table');
      sortTableRows(bpTable, function(a, b) {
        if (cfg.sortBy === 'est_usd') return parseFloat(b.dataset.usd || 0) - parseFloat(a.dataset.usd || 0);
        if (cfg.sortBy === 'fresh') return parseInt(b.dataset.fresh || 0, 10) - parseInt(a.dataset.fresh || 0, 10);
        if (cfg.sortBy === 'total_in') return parseInt(b.dataset.totalIn || 0, 10) - parseInt(a.dataset.totalIn || 0, 10);
        if (cfg.sortBy === 'sessions') return parseInt(b.dataset.sessions || 0, 10) - parseInt(a.dataset.sessions || 0, 10);
        return String(a.dataset.prov || '').localeCompare(String(b.dataset.prov || ''));
      });
    } else if (panelId === 'sqlite') {
      const table = card.querySelector('table');
      sortTableRows(table, function(a, b) {
        if (cfg.sortBy === 'avg_ms') return parseFloat(b.dataset.avgMs || 0) - parseFloat(a.dataset.avgMs || 0);
        if (cfg.sortBy === 'queries') return parseInt(b.dataset.queries || 0, 10) - parseInt(a.dataset.queries || 0, 10);
        if (cfg.sortBy === 'rows') return parseInt(b.dataset.rows || 0, 10) - parseInt(a.dataset.rows || 0, 10);
        if (cfg.sortBy === 'name') return String(a.dataset.db || '').localeCompare(String(b.dataset.db || ''));
        return parseInt(b.dataset.bytes || 0, 10) - parseInt(a.dataset.bytes || 0, 10);
      });
      const det = card.querySelector('.sq-details-line');
      if (det) det.style.display = cfg.showDetails ? '' : 'none';
    } else if (panelId === 'chart-24h') {
      card.querySelectorAll('.chart-legend').forEach(function(el) {
        el.style.display = cfg.showLegend ? '' : 'none';
      });
    } else if (panelId === 'task-groups') {
      const table = card.querySelector('table');
      sortTableRows(table, function(a, b) {
        if (cfg.sortBy === 'daily') return parseInt(b.dataset.daily || 0, 10) - parseInt(a.dataset.daily || 0, 10);
        if (cfg.sortBy === 'group') return String(a.dataset.group || '').localeCompare(String(b.dataset.group || ''));
        return parseInt(b.dataset.weekly || 0, 10) - parseInt(a.dataset.weekly || 0, 10);
      });
      const rows = table ? Array.from(table.querySelectorAll('tr.data-row')) : [];
      const shown = applyLimitToItems(rows, cfg.limit);
      setLimitNote(body, shown, rows.length, 'task-groups', 'task groups');
    } else if (panelId === 'agents') {
      const table = card.querySelector('table');
      sortTableRows(table, function(a, b) {
        if (cfg.sortBy === 'daily') return parseInt(b.dataset.daily || 0, 10) - parseInt(a.dataset.daily || 0, 10);
        if (cfg.sortBy === 'agent') return String(a.dataset.agent || '').localeCompare(String(b.dataset.agent || ''));
        return parseInt(b.dataset.weekly || 0, 10) - parseInt(a.dataset.weekly || 0, 10);
      });
      const rows = table ? Array.from(table.querySelectorAll('tr.data-row')) : [];
      const shown = applyLimitToItems(rows, cfg.limit);
      setLimitNote(body, shown, rows.length, 'agents', 'agents');
    } else if (panelId === 'activities') {
      const values = data.activity_ranges[activityModel.value][activityRange.value] || [];
      const maxWeight = Math.max(1, ...values.map(row => row[1]));
      body.innerHTML = values.map(([name, weight]) =>
        '<div class="bar-row"><span class="lbl" title="' + esc(name) + '">' + esc(name) + '</span>' +
        '<div class="bar-wrap"><div class="bar" style="width:' + Math.max(2, Math.floor(weight * 100 / maxWeight)) + '%"></div></div>' +
        '<span class="val" title="' + weight + '">' + fmtK(weight) + '</span></div>'
      ).join('') || '<p class="muted">No activity stats for this selection.</p>';
      const rows = Array.from(body.querySelectorAll(':scope > .bar-row'));
      const shown = applyLimitToItems(rows, cfg.limit);
      setLimitNote(body, shown, rows.length, 'activities', 'activities');
    } else if (panelId === 'questions') {
      const allItems = Array.from(body.querySelectorAll(':scope > .task-item'));
      const items = projectMatches(allItems);
      const shown = applyLimitToItems(items, cfg.limit);
      const qCount = document.getElementById('smk-question-count');
      if (qCount && allItems.length) qCount.textContent = projectFilter.value ? items.length + ' of ' + allItems.length : allItems.length;
      setLimitNote(body, shown, items.length, 'questions', 'questions');
      projectHiddenNote(body, allItems);
    } else if (panelId === 'procs') {
      const table = card.querySelector('table');
      const rows = table ? Array.from(table.querySelectorAll('tr.data-row')) : [];
      const cap = (cfg.limit && cfg.limit > 0) ? cfg.limit : rows.length;
      let shown = 0;
      rows.forEach(function(row) {
        const ok = !cfg.runningOnly || (row.dataset.state || '').toUpperCase() === 'RUNNING';
        const visible = ok && shown < cap;
        row.style.display = visible ? '' : 'none';
        if (visible) shown += 1;
      });
      setLimitNote(body, shown, rows.length, 'procs', 'processes', cfg.runningOnly ? ('No running processes (' + rows.length + ' total)') : '');
    } else if (panelId === 'locks') {
      const items = Array.from(card.querySelectorAll('ul > li.data-row'));
      const shown = applyLimitToItems(items, cfg.limit);
      setLimitNote(body, shown, items.length, 'locks', 'file locks');
    }
    updateSettingsBtnState(panelId);
  }
  function applyAllPanelSettings() {
    if (!grid) return;
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(card) {
      applyPanelSettings(card.dataset.panelId);
    });
  }
  function closePanelSettings() {
    if (!grid) return;
    grid.querySelectorAll('.panel-settings-pop').forEach(function(el) { el.remove(); });
    document.querySelectorAll('.dialog-backdrop').forEach(function(el) { el.remove(); });
    grid.querySelectorAll('.panel-settings-btn.active').forEach(function(b) {
      b.classList.remove('active');
      b.setAttribute('aria-expanded', 'false');
    });
    settingsPanelOpen = null;
  }
  function openPanelSettings(card) {
    if (!card) return;
    const panelId = card.dataset.panelId;
    if (settingsPanelOpen === panelId) {
      closePanelSettings();
      return;
    }
    closePanelSettings();
    if (panelsMenuOpen) setPanelsMenuOpen(false);
    const schema = PANEL_SCHEMAS[panelId] || [];
    if (!schema.length) return;
    const cfg = getPanelConfig(panelId);
    const pop = document.createElement('div');
    pop.className = 'panel-settings-pop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', panelLabel(card) + ' settings');
    let html = '<div class="ps-head"><span class="ps-title">' + esc(panelLabel(card)) + '</span><button type="button" class="reset-btn" data-ps-reset="1">Reset</button><button type="button" class="reset-btn" data-ps-done>Done</button></div>';
    schema.forEach(function(f) {
      const val = cfg[f.key];
      const fname = 'ps-' + panelId + '-' + f.key;
      if (f.type === 'number') {
        html += '<div class="ps-row"><div class="ps-row-inline"><span class="ps-label" style="margin:0">' + esc(f.label) + (f.hint ? '<span class="ps-hint">(' + esc(f.hint) + ')</span>' : '') + '</span>';
        html += '<input type="number" name="' + esc(fname) + '" class="ps-input" data-ps-key="' + esc(f.key) + '" min="' + (f.min != null ? f.min : 0) + '" max="' + (f.max != null ? f.max : 100) + '" value="' + esc(val) + '"></div>';
        if (f.presets && f.presets.length) {
          html += '<div class="ps-presets">';
          f.presets.forEach(function(p) {
            const active = Number(val) === Number(p) ? ' active' : '';
            html += '<button type="button" class="ps-chip' + active + '" data-ps-preset-key="' + esc(f.key) + '" data-ps-preset-val="' + esc(p) + '">' + (p === 0 ? 'All' : esc(p)) + '</button>';
          });
          html += '</div>';
        }
        html += '</div>';
      } else if (f.type === 'bool') {
        html += '<div class="ps-row"><label><input type="checkbox" name="' + esc(fname) + '" data-ps-key="' + esc(f.key) + '"' + (val ? ' checked' : '') + '><span>' + esc(f.label) + '</span></label></div>';
      } else if (f.type === 'select' || f.type === 'chartProvider') {
        let opts = f.options || [];
        if (f.type === 'chartProvider') {
          const provSel = document.getElementById('smk-chart-provider');
          if (provSel) {
            opts = Array.from(provSel.options).map(function(o) { return [o.value, o.textContent]; });
          } else {
            opts = [['all', 'All Providers']];
          }
        }
        html += '<div class="ps-row"><span class="ps-label">' + esc(f.label) + '</span><select name="' + esc(fname) + '" class="ps-select" data-ps-key="' + esc(f.key) + '">';
        opts.forEach(function(o) {
          const selAttr = String(val) === String(o[0]) ? ' selected' : '';
          html += '<option value="' + esc(o[0]) + '"' + selAttr + '>' + esc(o[1]) + '</option>';
        });
        html += '</select></div>';
      }
    });
    pop.innerHTML = html;
    pop.addEventListener('click', function(ev) { ev.stopPropagation(); });
    pop.querySelectorAll('input[data-ps-key]').forEach(function(inp) {
      const k = inp.dataset.psKey;
      const evName = inp.type === 'checkbox' ? 'change' : 'input';
      inp.addEventListener(evName, function() {
        const v = inp.type === 'checkbox' ? inp.checked : inp.value;
        setPanelSetting(panelId, k, v);
        if (inp.type === 'number') {
          const nv = parseInt(inp.value, 10);
          pop.querySelectorAll('button[data-ps-preset-key="' + k + '"]').forEach(function(ch) {
            ch.classList.toggle('active', !isNaN(nv) && Number(ch.dataset.psPresetVal) === nv);
          });
        }
      });
    });
    pop.querySelectorAll('select[data-ps-key]').forEach(function(sel) {
      sel.addEventListener('change', function() {
        setPanelSetting(panelId, sel.dataset.psKey, sel.value);
      });
    });
    pop.querySelectorAll('button[data-ps-preset-key]').forEach(function(btn) {
      btn.addEventListener('click', function() {
        const k = btn.dataset.psPresetKey;
        const v = parseInt(btn.dataset.psPresetVal, 10);
        setPanelSetting(panelId, k, v);
        const inp = pop.querySelector('input[data-ps-key="' + k + '"]');
        if (inp) inp.value = String(v);
        pop.querySelectorAll('button[data-ps-preset-key="' + k + '"]').forEach(function(ch) {
          ch.classList.toggle('active', ch === btn);
        });
      });
    });
    pop.querySelector('[data-ps-done]').addEventListener('click', closePanelSettings);
    const rst = pop.querySelector('button[data-ps-reset]');
    if (rst) {
      rst.addEventListener('click', function() {
        resetPanelSettings(panelId);
        closePanelSettings();
        openPanelSettings(card);
      });
    }
    card.appendChild(pop);
    // Modal popover: a backdrop under it blocks the rest of the page; Done, Reset or Escape close it.
    pop.setAttribute('aria-modal', 'true');
    const backdrop = document.createElement('div');
    backdrop.className = 'dialog-backdrop';
    backdrop.addEventListener('click', function(ev) { ev.stopPropagation(); });
    document.body.appendChild(backdrop);
    const firstControl = focusableIn(pop)[0];
    if (firstControl) firstControl.focus();
    const btn = card.querySelector(':scope > .panel-settings-btn');
    if (btn) {
      btn.classList.add('active');
      btn.setAttribute('aria-expanded', 'true');
    }
    settingsPanelOpen = panelId;
  }
  function readHiddenSet() {
    const raw = readCookie(HIDDEN_COOKIE);
    return new Set(raw ? raw.split(',').filter(Boolean) : []);
  }
  function saveHiddenSet(set) {
    writeCookie(HIDDEN_COOKIE, Array.from(set).join(','), 31536000);
  }
  function panelLabel(card) {
    const h = card.querySelector('h2');
    if (!h) return card.dataset.panelId || 'Panel';
    const clone = h.cloneNode(true);
    clone.querySelectorAll('span.muted').forEach(function(s) { s.remove(); });
    return (clone.textContent || card.dataset.panelId || 'Panel').trim();
  }
  function applyHiddenPanels(hiddenSet) {
    if (!grid) return;
    saveScrollState();
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(card) {
      const hide = hiddenSet.has(card.dataset.panelId);
      const wasHidden = card.classList.contains('panel-hidden');
      card.classList.toggle('panel-hidden', hide);
      if (!hide && wasHidden && scrollRestoreReady) restoreCardScroll(card);
    });
    if (panelsBtn) {
      panelsBtn.textContent = hiddenSet.size ? ('Panels (' + hiddenSet.size + ' hidden) ▾') : 'Panels ▾';
    }
  }
  function allowPanelHide(pid) {
    if (pid === settingsPanelOpen || (pid === 'general-settings' && pendingInstructions())) {
      return window.confirm('Hide this panel while editing its settings?');
    }
    return true;
  }
  function renderPanelsMenu() {
    if (!grid || !panelsMenu) return;
    const hiddenSet = readHiddenSet();
    const cards = Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]'));
    let html = '<div class="panels-menu-title"><span>Visible panels</span><button type="button" class="reset-btn" id="smk-show-all-panels">Show all</button></div>';
    cards.forEach(function(card) {
      const id = card.dataset.panelId;
      const checked = hiddenSet.has(id) ? '' : ' checked';
      html += '<label><input type="checkbox" data-toggle-panel="' + esc(id) + '"' + checked + '><span>' + esc(panelLabel(card)) + '</span></label>';
    });
    panelsMenu.innerHTML = html;
    const showAllBtn = document.getElementById('smk-show-all-panels');
    if (showAllBtn) {
      showAllBtn.addEventListener('click', function() {
        const empty = new Set();
        saveHiddenSet(empty);
        applyHiddenPanels(empty);
        renderPanelsMenu();
      });
    }
    panelsMenu.querySelectorAll('input[data-toggle-panel]').forEach(function(cb) {
      cb.addEventListener('change', function() {
        const hs = readHiddenSet();
        if (!cb.checked && !allowPanelHide(cb.dataset.togglePanel)) { cb.checked = true; return; }
        if (!cb.checked && settingsPanelOpen === cb.dataset.togglePanel) closePanelSettings();
        if (cb.checked) hs.delete(cb.dataset.togglePanel);
        else hs.add(cb.dataset.togglePanel);
        saveHiddenSet(hs);
        applyHiddenPanels(hs);
      });
    });
  }
  function setPanelsMenuOpen(open) {
    panelsMenuOpen = !!open;
    if (panelsMenu) panelsMenu.classList.toggle('open', panelsMenuOpen);
    if (panelsBtn) panelsBtn.setAttribute('aria-expanded', panelsMenuOpen ? 'true' : 'false');
    if (panelsMenuOpen) renderPanelsMenu();
  }
  function attachCloseButtons() {
    if (!grid) return;
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(card) {
      const pid = card.dataset.panelId;
      if (PANEL_SCHEMAS[pid] && !card.querySelector(':scope > .panel-settings-btn')) {
        const sbtn = document.createElement('button');
        sbtn.type = 'button';
        sbtn.className = 'panel-settings-btn';
        sbtn.title = 'Panel settings';
        sbtn.setAttribute('aria-label', panelLabel(card) + ' settings');
        sbtn.setAttribute('aria-expanded', 'false');
        sbtn.innerHTML = '&#9881;';
        sbtn.addEventListener('click', function(ev) {
          ev.stopPropagation();
          openPanelSettings(card);
        });
        card.appendChild(sbtn);
      }
      if (card.querySelector(':scope > .panel-close')) return;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'panel-close';
      btn.title = 'Hide panel';
      btn.setAttribute('aria-label', 'Hide ' + panelLabel(card));
      btn.innerHTML = '&times;';
      btn.addEventListener('click', function(ev) {
        ev.stopPropagation();
        if (!allowPanelHide(pid)) return;
        if (settingsPanelOpen === pid) closePanelSettings();
        const hs = readHiddenSet();
        hs.add(pid);
        saveHiddenSet(hs);
        applyHiddenPanels(hs);
        if (panelsMenuOpen) renderPanelsMenu();
      });
      card.appendChild(btn);
    });
  }
  function savePanelOrder() {
    if (!grid) return;
    const ids = Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).map(function(el) { return el.dataset.panelId; });
    writeCookie(COOKIE_NAME, ids.join(','), 31536000);
  }
  function restorePanelOrder() {
    if (!grid) return;
    const raw = readCookie(COOKIE_NAME);
    if (!raw) return;
    const order = raw.split(',').filter(Boolean);
    const byId = {};
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(el) {
      byId[el.dataset.panelId] = el;
    });
    order.forEach(function(id) {
      if (byId[id]) grid.appendChild(byId[id]);
    });
  }
  const activityRange = document.getElementById('smk-activity-range');
  const activityModel = document.getElementById('smk-activity-model');
  Object.keys(data.activity_ranges).filter(Boolean).sort().forEach(model => {
    activityModel.add(new Option(model === '?' ? 'Unknown model' : model, model));
  });
  for (const [select, key] of [[activityRange, 'smk_activity_range'], [activityModel, 'smk_activity_model']]) {
    const saved = readCookie(key);
    if (saved && Array.from(select.options).some(o => o.value === saved)) select.value = saved;
    select.addEventListener('change', () => {
      writeCookie(key, select.value, 31536000);
      applyPanelSettings('activities');
    });
  }
  if (grid) {
    restorePanelOrder();
    attachCloseButtons();
    applyHiddenPanels(readHiddenSet());
    const savedChartProv = readCookie('smk_chart_provider');
    if (savedChartProv) setChartProvider(savedChartProv);
    setTokenChartRange('upper', readCookie('smk_chart_range_upper') || '24h');
    setTokenChartRange('lower', readCookie('smk_chart_range_lower') || 'weekly');
    const savedChartMode = readCookie('smk_chart_mode') || (function() { try { return sessionStorage.getItem('smk_chart_mode'); } catch (e) { return ''; } })();
    if (savedChartMode) setChartMode(savedChartMode);
    applyAllPanelSettings();
    grid.addEventListener('scroll', scheduleScrollSave, true);
    window.addEventListener('scroll', scheduleScrollSave, {passive: true});
    window.addEventListener('pagehide', function() {
      if (scrollSaveTimer) { window.clearTimeout(scrollSaveTimer); scrollSaveTimer = null; }
      saveScrollState();
    });
    window.requestAnimationFrame(function() {
      window.requestAnimationFrame(function() {
        restoreScrollState();
        scrollRestoreReady = true;
      });
    });
    function findCard(node) {
      const el = node && node.nodeType === 1 ? node : (node && node.parentElement);
      const c = el && el.closest ? el.closest('.card[data-panel-id]') : null;
      return (c && c.parentElement === grid) ? c : null;
    }
    grid.addEventListener('dragstart', function(ev) {
      const origin = ev.target && ev.target.nodeType === 1 ? ev.target : (ev.target && ev.target.parentElement);
      if (origin && origin.closest && origin.closest('button, select, input, textarea, a, .panel-settings-pop')) {
        ev.preventDefault();
        return;
      }
      if (settingsPanelOpen) closePanelSettings();
      const card = findCard(ev.target);
      if (!card) return;
      draggingCard = card;
      card.classList.add('dragging');
      if (ev.dataTransfer) {
        ev.dataTransfer.effectAllowed = 'move';
        ev.dataTransfer.setData('text/plain', card.dataset.panelId || '');
      }
    });
    grid.addEventListener('dragover', function(ev) {
      if (!draggingCard) return;
      const target = findCard(ev.target);
      if (!target || target === draggingCard) return;
      ev.preventDefault();
      if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
      grid.querySelectorAll(':scope > .card.drag-over').forEach(function(el) {
        if (el !== target) el.classList.remove('drag-over');
      });
      target.classList.add('drag-over');
    });
    grid.addEventListener('dragleave', function(ev) {
      const target = findCard(ev.target);
      if (target && !target.contains(ev.relatedTarget)) target.classList.remove('drag-over');
    });
    grid.addEventListener('drop', function(ev) {
      if (!draggingCard) return;
      const target = findCard(ev.target);
      if (!target || target === draggingCard) return;
      ev.preventDefault();
      target.classList.remove('drag-over');
      const cards = Array.from(grid.children);
      const fromIdx = cards.indexOf(draggingCard);
      const toIdx = cards.indexOf(target);
      if (fromIdx >= 0 && toIdx >= 0) {
        grid.insertBefore(draggingCard, fromIdx < toIdx ? target.nextSibling : target);
        savePanelOrder();
      }
    });
    grid.addEventListener('dragend', function() {
      if (draggingCard) draggingCard.classList.remove('dragging');
      grid.querySelectorAll(':scope > .card.drag-over').forEach(function(el) { el.classList.remove('drag-over'); });
      draggingCard = null;
    });
  }
  if (panelsBtn) {
    panelsBtn.addEventListener('click', function(ev) {
      ev.stopPropagation();
      setPanelsMenuOpen(!panelsMenuOpen);
    });
  }
  document.addEventListener('click', function(ev) {
    const openSettingsBtn = ev.target && ev.target.closest ? ev.target.closest('button[data-open-settings]') : null;
    if (openSettingsBtn && grid) {
      ev.stopPropagation();
      const targetCard = grid.querySelector(':scope > .card[data-panel-id="' + openSettingsBtn.dataset.openSettings + '"]');
      if (targetCard) openPanelSettings(targetCard);
      return;
    }
    if (panelsMenuOpen && panelsMenu && !panelsMenu.contains(ev.target) && ev.target !== panelsBtn) {
      setPanelsMenuOpen(false);
    }
  });
  document.addEventListener('keydown', function(ev) {
    if (ev.key === 'Escape' && panelsMenuOpen) setPanelsMenuOpen(false);
    if (ev.key === 'Escape' && settingsPanelOpen) closePanelSettings();
  });
  const resetBtn = document.getElementById('smk-reset-layout');
  if (resetBtn) {
    resetBtn.addEventListener('click', function() {
      scrollRestoreReady = false;
      if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
      window.scrollTo(0, 0);
      writeCookie(COOKIE_NAME, '', 0);
      writeCookie(HIDDEN_COOKIE, '', 0);
      writeCookie(SETTINGS_COOKIE, '', 0);
      try { localStorage.removeItem(DETAILS_STATE_KEY); } catch (e) {}
      if (scrollSaveTimer) { window.clearTimeout(scrollSaveTimer); scrollSaveTimer = null; }
      try { sessionStorage.removeItem(projectFilterKey); } catch (e) {}
      try { sessionStorage.removeItem(SCROLL_STATE_KEY); } catch (e) {}
      savedScrollState = null;
      writeCookie('smk_chart_mode', '', 0);
      writeCookie('smk_chart_provider', '', 0);
      writeCookie('smk_chart_range_upper', '', 0);
      writeCookie('smk_chart_range_lower', '', 0);
      writeCookie('smk_activity_range', '', 0);
      writeCookie('smk_activity_model', '', 0);
      try { sessionStorage.removeItem('smk_chart_mode'); } catch (e) {}
      reloadPage();
    });
  }
  if (refreshSel) {
    refreshSel.addEventListener('change', function() {
      applyRefreshInterval(refreshSel.value, true);
    });
  }
  (function initGeneralSettings() {
    const listEl = document.getElementById('smk-gs-providers');
    const policyEl = document.getElementById('smk-gs-policy');
    const statusEl = document.getElementById('smk-gs-status');
    const resetGsBtn = document.getElementById('smk-gs-reset');
    const warnInp = document.getElementById('smk-gs-warn-pct');
    const blockInp = document.getElementById('smk-gs-block-pct');
    const skipExCb = document.getElementById('smk-gs-skip-ex');
    const delegInstrEl = document.getElementById('smk-gs-deleg-instr');
    const delegSaveBtn = document.getElementById('smk-gs-instr-save');
    if (!listEl || !data.auto_refresh) return;
    const catalogById = {};
    ((data.general_settings && data.general_settings.providers_catalog) || []).forEach(function(pc) {
      catalogById[pc.id] = pc;
    });
    function updatePolicyUi(gs) {
      if (!gs) return;
      (gs.providers_catalog || []).forEach(function(pc) { catalogById[pc.id] = pc; });
      const enabled = gs.enabled_providers || [];
      listEl.querySelectorAll('input[data-gs-prov]').forEach(function(cb) {
        cb.checked = enabled.indexOf(cb.dataset.gsProv) !== -1;
      });
      (gs.providers_catalog || []).forEach(function(pc) {
        const instr = (pc.instructions || '').trim();
        const complexity = (pc.complexity || '').trim();
        const rulesBtn = listEl.querySelector('[data-gs-rules-button="' + pc.id + '"]');
        if (rulesBtn) rulesBtn.classList.toggle('active', Boolean(instr || complexity));
        const rEl = listEl.querySelector('.gs-prov-rules[data-gs-rules-prov="' + pc.id + '"]');
        if (rEl) {
          let rhtml = '';
          if (complexity) {
            const complexityLabel = ((gs.complexity_levels || []).find(function(level) { return level.id === complexity; }) || { label: complexity }).label;
            rhtml += '<span class="gs-cplx-chip">Complexity: ' + esc(complexityLabel) + '</span>';
          }
          if (instr) {
            const shortI = instr.length <= 90 ? instr : (instr.slice(0, 87) + '...');
            rhtml += '<span class="gs-rule-note" title="' + esc(instr) + '">&ldquo;' + esc(shortI) + '&rdquo;</span>';
          }
          rEl.innerHTML = rhtml;
          rEl.style.display = rhtml ? '' : 'none';
        }
      });
      if (delegInstrEl && !pendingInstructions() && document.activeElement !== delegInstrEl) {
        delegInstrEl.value = gs.delegation_instructions || '';
        delegInstrEl.defaultValue = delegInstrEl.value;
      }
      const labels = enabled.map(function(id) { return (catalogById[id] && catalogById[id].label) || id; });
      const warns = gs.quota_warnings || [];
      const warnSuffix = warns.length ? (' · ⚠ ' + warns.join('; ')) : '';
      if (policyEl) {
        policyEl.className = (gs.cross_provider_allowed ? 'gs-policy multi' : 'gs-policy') + (warns.length ? ' warn' : '');
        policyEl.textContent = (gs.cross_provider_allowed
          ? ('Multi-provider enabled: master session can use models from ' + labels.join(', ') + '.')
          : ('Master provider only (default): using models from ' + (labels.join(', ') || gs.master_provider || 'master') + '.')) + warnSuffix;
      }
    }
    function saveGeneralSettings(payload, onDone) {
      if (statusEl) { statusEl.className = 'q-status muted'; statusEl.textContent = 'Saving...'; }
      fetch('/api/general-settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }).then(function(resp) {
        return resp.json().then(function(j) { return { ok: resp.ok && j.ok, data: j }; });
      }).then(function(res) {
        if (res.ok && res.data && res.data.general_settings) {
          data.general_settings = res.data.general_settings;
          if (delegInstrEl && payload.delegation_instructions === delegInstrEl.value.trim()) delegInstrEl.defaultValue = delegInstrEl.value;
          updatePolicyUi(res.data.general_settings);
          if (statusEl) { statusEl.className = 'q-status ok'; statusEl.textContent = 'Saved'; }
        } else {
          if (statusEl) { statusEl.className = 'q-status err'; statusEl.textContent = (res.data && res.data.error) || 'Failed to save'; }
        }
        if (typeof onDone === 'function') onDone(res);
      }).catch(function(err) {
        if (statusEl) { statusEl.className = 'q-status err'; statusEl.textContent = 'Error: ' + err; }
        if (typeof onDone === 'function') onDone({ ok: false, data: { error: String(err) } });
      });
    }
    function openModelTiersModal(pid) {
      const pc = catalogById[pid];
      if (!pc) return;
      const defaults = data.general_settings.default_model_tiers[pid];
      const tiers = ['light', 'mid', 'top', 'deep'];
      titleEl.textContent = 'Model Tiers · ' + pc.label;
      subEl.textContent = 'Use mid for routine work. Top and deep require a linked task and a justification for registered briefs.';
      let html = '<form id="smk-tiers-form" class="t-form"><div class="t-grid">';
      tiers.forEach(function(tier) {
        html += '<div class="t-field"><label for="smk-pr-' + tier + '">' + tier + '</label>'
          + '<input type="text" required maxlength="120" class="t-input" id="smk-pr-' + tier + '" value="' + esc(pc.model_tiers[tier]) + '"></div>';
      });
      html += '</div><div class="q-actions"><button type="submit" id="smk-pr-save" class="btn-primary">Save Tiers</button>'
        + '<button type="button" id="smk-pr-reset-tiers" class="reset-btn">Use project defaults</button>'
        + '<span id="smk-pr-status" class="q-status"></span></div></form>';
      bodyEl.innerHTML = html;
      const form = document.getElementById('smk-tiers-form');
      const status = document.getElementById('smk-pr-status');
      const save = document.getElementById('smk-pr-save');
      let reset = false;
      document.getElementById('smk-pr-reset-tiers').addEventListener('click', function() {
        reset = true;
        tiers.forEach(function(tier) { document.getElementById('smk-pr-' + tier).value = defaults[tier]; });
      });
      form.addEventListener('submit', function(ev) {
        ev.preventDefault();
        if (save.disabled) return;
        const changes = {};
        tiers.forEach(function(tier) {
          const value = document.getElementById('smk-pr-' + tier).value.trim();
          if (reset || value !== catalogById[pid].model_tiers[tier]) changes[tier] = value;
        });
        const submitted = modalInputs();
        save.disabled = true;
        status.textContent = 'Saving...';
        saveGeneralSettings({ model_tiers: { [pid]: changes } }, function(res) {
          if (!form.isConnected) return;
          save.disabled = false;
          if (res.ok) {
            originalInputs = submitted;
            if (modalInputs() === submitted) closeModal();
            else status.textContent = 'Saved. New edits are pending.';
          } else {
            status.className = 'q-status err';
            status.textContent = (res.data && res.data.error) || 'Failed to save';
          }
        });
      });
      originalInputs = modalInputs();
      modalOpen = true;
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
    }
    function openProviderRulesModal(pid) {
      const pc = catalogById[pid];
      if (!pc) return;
      const gs = data.general_settings || {};
      titleEl.textContent = 'Provider Rules · ' + pc.label;
      subEl.textContent = 'All providers can handle any task. Configure limits and delegation instructions for ' + pc.label + '.';
      let html = '<form id="smk-pr-form" class="t-form">';
      html += '<button type="button" id="smk-pr-default" class="reset-btn">Use default instructions and complexity</button>';
      html += '<div class="t-grid">';
      [['master_context','Master context'],['agent_context','Sub-agent context']].forEach(function(pair) {
        html += '<div class="t-field"><label for="smk-pr-' + pair[0] + '">' + pair[1] + ' (tokens)</label>'
          + '<input type="number" min="1" step="1" required class="t-input" id="smk-pr-' + pair[0] + '" value="' + esc(pc[pair[0]]) + '"></div>';
      });
      html += '</div><label><input type="checkbox" id="smk-pr-loop"' + (pc.task_loop_enabled ? ' checked' : '') + '> Automatically get the next task</label>';
      html += '<div class="t-field"><label for="smk-pt-complexity">Task Complexity Level</label><select id="smk-pt-complexity" class="t-select"><option value="">(not set)</option>';
      (gs.complexity_levels || []).forEach(function(level) {
        html += '<option value="' + esc(level.id) + '"' + (pc.complexity === level.id ? ' selected' : '') + '>' + esc(level.label) + '</option>';
      });
      html += '</select></div>';
      html += '<div class="t-field"><label for="smk-pr-instr">Free-text instructions for ' + esc(pc.label) + '</label>'
        + '<textarea id="smk-pr-instr" class="t-textarea" rows="3" maxlength="2000" placeholder="e.g. Use for backend coding, refactoring, and writing tests; avoid UI/image tasks.">' + esc(pc.instructions || '') + '</textarea></div>';
      html += '<div class="q-actions"><button type="submit" id="smk-pr-save" class="btn-primary">Save Rules</button>'
        + '<button type="button" id="smk-pr-clear" class="reset-btn">Clear Rules</button>'
        + '<span id="smk-pr-status" class="q-status"></span></div></form>';
      bodyEl.innerHTML = html;
      const formEl = document.getElementById('smk-pr-form');
      const saveBtn = document.getElementById('smk-pr-save');
      const instrEl = document.getElementById('smk-pr-instr');
      const complexityEl = document.getElementById('smk-pt-complexity');
      const dfltBtn = document.getElementById('smk-pr-default');
      const clearBtn = document.getElementById('smk-pr-clear');
      const stEl = document.getElementById('smk-pr-status');
      if (dfltBtn) dfltBtn.addEventListener('click', function() {
        const dflts = (data.general_settings && data.general_settings.default_provider_rules) || {};
        const d = dflts[pid];
        if (!d) return;
        if (instrEl && d.instructions) instrEl.value = d.instructions;
        if (complexityEl) complexityEl.value = d.complexity || '';
      });
      function submitRules(ruleObj) {
        if (saveBtn.disabled) return;
        saveBtn.disabled = clearBtn.disabled = true;
        const submitted = modalInputs();
        if (stEl) { stEl.className = 'q-status muted'; stEl.textContent = 'Saving...'; }
        ['master_context','agent_context'].forEach(function(key) {
          const value = Number(document.getElementById('smk-pr-' + key).value);
          if (value !== catalogById[pid][key]) ruleObj[key] = value;
        });
        ruleObj.task_loop_enabled = document.getElementById('smk-pr-loop').checked;
        const prPayload = {};
        prPayload[pid] = ruleObj;
        saveGeneralSettings({ provider_rules: prPayload }, function(res) {
          if (!formEl.isConnected) return;
          saveBtn.disabled = clearBtn.disabled = false;
          if (res.ok) {
            originalInputs = submitted;
            if (modalInputs() === submitted) closeModal();
            else stEl.textContent = 'Saved. New edits are pending.';
          } else {
            if (stEl) { stEl.className = 'q-status err'; stEl.textContent = (res.data && res.data.error) || 'Failed to save'; }
          }
        });
      }
      if (formEl) formEl.addEventListener('submit', function(ev) {
        ev.preventDefault();
        submitRules({ instructions: instrEl.value.trim(), complexity: complexityEl.value });
      });
      if (clearBtn) clearBtn.addEventListener('click', function() {
        instrEl.value = '';
        complexityEl.value = '';
        submitRules({ instructions: '', complexity: '' });
      });
      originalInputs = modalInputs();
      modalOpen = true;
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
      if (instrEl) setTimeout(function() { instrEl.focus(); }, 10);
    }
    function openQuotaModal(pid) {
      const pc = catalogById[pid];
      if (!pc) return;
      const q = pc.quota || {};
      titleEl.innerHTML = 'Provider Quota · ' + esc(pc.label);
      subEl.textContent = q.detail || 'Record observed remaining quota % (e.g. from /usage)';
      const curRem = (q.remaining_pct != null) ? String(q.remaining_pct) : '';
      const curWin = q.window || 'weekly';
      let html = '<form id="smk-pq-form" class="t-form">';
      html += '<div class="t-grid">';
      html += '<div class="t-field"><label for="smk-pq-pct">Remaining % (0-100)</label><input id="smk-pq-pct" type="number" min="0" max="100" step="0.5" class="t-input" value="' + esc(curRem) + '" placeholder="e.g. 1 or 85"></div>';
      html += '<div class="t-field"><label for="smk-pq-win">Window</label><select id="smk-pq-win" class="t-select">';
      const winOpts = ['weekly', 'daily', '5h', 'rolling', 'monthly'];
      if (curWin && winOpts.indexOf(curWin) === -1) winOpts.push(curWin);
      winOpts.forEach(function(w) {
        html += '<option value="' + esc(w) + '"' + (curWin === w ? ' selected' : '') + '>' + esc(w) + '</option>';
      });
      html += '</select></div>';
      html += '<div class="t-field"><label for="smk-pq-reset">Resets at (optional ISO)</label><input id="smk-pq-reset" type="text" class="t-input" value="' + esc(q.resets_at || '') + '" placeholder="e.g. 2026-12-18T00:00"></div>';
      html += '</div>';
      html += '<div class="q-actions"><button type="submit" id="smk-pq-save" class="btn-primary">Save Quota</button>'
        + '<button type="button" id="smk-pq-clear" class="reset-btn">Clear Override</button>'
        + '<span id="smk-pq-status" class="q-status"></span></div></form>';
      bodyEl.innerHTML = html;
      const fEl = document.getElementById('smk-pq-form');
      const pctEl = document.getElementById('smk-pq-pct');
      const winEl = document.getElementById('smk-pq-win');
      const rstEl = document.getElementById('smk-pq-reset');
      const clrBtn = document.getElementById('smk-pq-clear');
      const stEl = document.getElementById('smk-pq-status');
      function sendQuota(body) {
        if (stEl) { stEl.className = 'q-status muted'; stEl.textContent = 'Saving...'; }
        fetch('/api/provider-quota', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body)
        }).then(function(r) { return r.json().then(function(j) { return { ok: r.ok && j.ok, data: j }; }); })
          .then(function(res) {
            if (res.ok) {
              if (stEl) { stEl.className = 'q-status ok'; stEl.textContent = (res.data.message || 'Saved!') + ' Refreshing...'; }
              setTimeout(function() { reloadPage(); }, 300);
            } else {
              if (stEl) { stEl.className = 'q-status err'; stEl.textContent = (res.data && res.data.error) || 'Failed'; }
            }
          }).catch(function(err) {
            if (stEl) { stEl.className = 'q-status err'; stEl.textContent = 'Error: ' + err; }
          });
      }
      if (fEl) fEl.addEventListener('submit', function(ev) {
        ev.preventDefault();
        sendQuota({ provider: pid, remaining_pct: pctEl ? pctEl.value : '', window: winEl ? winEl.value : 'weekly', resets_at: rstEl ? rstEl.value.trim() : '' });
      });
      if (clrBtn) clrBtn.addEventListener('click', function() {
        sendQuota({ provider: pid, clear: true });
      });
      originalInputs = modalInputs();
      modalOpen = true;
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
      if (pctEl) setTimeout(function() { pctEl.focus(); }, 10);
    }
    listEl.querySelectorAll('input[data-gs-prov]').forEach(function(cb) {
      cb.addEventListener('change', function() {
        const checked = Array.from(listEl.querySelectorAll('input[data-gs-prov]:checked')).map(function(el) { return el.dataset.gsProv; });
        if (!checked.length) {
          cb.checked = true;
          if (statusEl) { statusEl.className = 'q-status err'; statusEl.textContent = 'Select at least one provider.'; }
          return;
        }
        const payload = { enabled_providers: checked, follow_master_only: false };
        const pc = catalogById[cb.dataset.gsProv];
        if (cb.checked && pc && !pc.is_master && !(pc.instructions || '').trim() && !(pc.complexity || '').trim()) {
          payload.apply_default_rules = [cb.dataset.gsProv];
        }
        saveGeneralSettings(payload);
      });
    });
    const defaultsGsBtn = document.getElementById('smk-gs-defaults');
    if (defaultsGsBtn) {
      defaultsGsBtn.addEventListener('click', function() {
        saveGeneralSettings({ apply_default_rules: true });
      });
    }
    document.querySelectorAll('[data-gs-tiers-prov]').forEach(function(btn) {
      btn.addEventListener('click', function(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        openModelTiersModal(btn.dataset.gsTiersProv);
      });
    });
    document.querySelectorAll('[data-gs-rules-button]').forEach(function(btn) {
      btn.addEventListener('click', function(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        openProviderRulesModal(btn.dataset.gsRulesButton);
      });
    });
    document.querySelectorAll('.gs-quota-btn[data-gs-quota-prov]').forEach(function(btn) {
      btn.addEventListener('click', function(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        openQuotaModal(btn.dataset.gsQuotaProv);
      });
    });
    function saveDelegationInstructions() {
      if (!delegInstrEl) return;
      saveGeneralSettings({ delegation_instructions: delegInstrEl.value.trim() });
    }
    if (delegSaveBtn) delegSaveBtn.addEventListener('click', saveDelegationInstructions);
    if (delegInstrEl) delegInstrEl.addEventListener('keydown', function(ev) {
      if ((ev.metaKey || ev.ctrlKey) && ev.key === 'Enter') {
        ev.preventDefault();
        saveDelegationInstructions();
      }
    });
    function saveThresholds() {
      saveGeneralSettings({
        quota_thresholds: {
          warn_below_pct: warnInp ? Number(warnInp.value) : 20,
          block_below_pct: blockInp ? Number(blockInp.value) : 5,
          skip_exhausted: skipExCb ? Boolean(skipExCb.checked) : true
        }
      });
    }
    if (warnInp) warnInp.addEventListener('change', saveThresholds);
    if (blockInp) blockInp.addEventListener('change', saveThresholds);
    if (skipExCb) skipExCb.addEventListener('change', saveThresholds);
    if (resetGsBtn) {
      resetGsBtn.addEventListener('click', function() {
        saveGeneralSettings({ follow_master_only: true });
      });
    }
  })();

  // Reopen the question/task dialog that was open when the page unloaded unexpectedly, with its typed input.
  (function restoreOpenDialog() {
    let saved = null;
    try {
      saved = JSON.parse(sessionStorage.getItem(OPEN_DIALOG_KEY) || 'null');
      sessionStorage.removeItem(OPEN_DIALOG_KEY);
    } catch (e) { return; }
    if (!saved || saved.id == null) return;
    if (saved.kind === 'question') openQuestion(saved.id);
    else if (saved.kind === 'task') openTask(saved.id);
    if (!modalOpen) return;
    Object.keys(saved.values || {}).forEach(function(id) {
      const el = document.getElementById(id);
      if (!el || !bodyEl.contains(el)) return;
      if (el.type === 'checkbox' || el.type === 'radio') el.checked = !!saved.values[id];
      else el.value = saved.values[id];
    });
  })();
  startRefresh();
})();
