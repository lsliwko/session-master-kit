// Session Master Kit dashboard v2: a thin Alpine.js client of /api/v2 (DASHBOARD-API.md).
// Layout: Tabler (Bootstrap 5) cards and modals; charts: ECharts; panel drag order: SortableJS.
'use strict';

const API = '/api/v2';
const LIBS = { Alpine: 'Alpine.js', bootstrap: 'Tabler', echarts: 'ECharts', Sortable: 'SortableJS' };
const CDN_HOST = 'cdn.jsdelivr.net';
const charts = new Map();	// chart DOM id -> ECharts instance (kept outside Alpine's reactive state)
if (!window.bootstrap && window.tabler) window.bootstrap = window.tabler.bootstrap;	// Tabler's bundle exports Bootstrap as tabler.bootstrap

// Libraries are checked after the page loaded; a missing one shows the notice and nothing else starts.
window.addEventListener('load', function () {
  const missing = Object.keys(LIBS).filter(function (k) { return !window[k]; }).map(function (k) { return LIBS[k]; });
  if (!getComputedStyle(document.documentElement).getPropertyValue('--tblr-primary')) missing.push('Tabler CSS');
  if (!missing.length) return;
  const el = document.getElementById('cdn-notice');
  el.textContent = 'Dashboard libraries could not load from ' + CDN_HOST + ' (' + missing.join(', ') + '); check the network.';
  el.hidden = false;
});

function fmtK(n) {
  n = Number(n || 0);
  if (Math.abs(n) >= 1e9) return (n / 1e9).toFixed(1) + 'B';
  if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(1) + 'M';
  if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(1) + 'k';
  return String(Math.round(n));
}
function fmtDur(s) {
  if (s == null || !isFinite(s)) return '—';
  s = Math.max(0, Math.round(s));
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? d + 'd ' + h + 'h' : h ? h + 'h ' + m + 'm' : m ? m + 'm' : s + 's';
}
function fmtBytes(n) {
  n = Number(n || 0);
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i ? n.toFixed(n < 10 ? 2 : 1) : Math.round(n)) + ' ' + u[i];
}
// Display label of a status, priority, category or similar tag: "in_progress" -> "In Progress", "prerelease" -> "Pre-release", "RUNNING" -> "Running".
// Model, project, agent and file names never go through it.
function cap(s) {
  s = String(s == null ? '' : s);
  if (s === 'prerelease') return 'Pre-release';
  if (s === s.toUpperCase()) s = s.toLowerCase();
  return s.replace(/_/g, ' ').replace(/\b[a-z]/g, function (c) { return c.toUpperCase(); });
}
function fmtUsd(n) { return '$' + Number(n || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
function total(rows, key) { return (rows || []).reduce(function (sum, r) { return sum + Number(r[key] || 0); }, 0); }
function fmtPct(n) { return n == null ? '—' : n + '%'; }
function fmtMs(ms) {
  if (ms == null || isNaN(Number(ms))) return '—';
  const v = Number(ms);
  return v < 10 ? v.toFixed(2) + ' ms' : v < 100 ? v.toFixed(1) + ' ms' : Math.round(v) + ' ms';
}

// Fixed panel heights, whole card. Each is a multiple of one grid row (app.css), so panels stack without gaps and nothing has to be measured.
const HEIGHTS = ['small', 'medium', 'large', 'extra_large'];

// Page panels (cards). `data` is the API panel id; chart panels add range and provider from their options. `height` defaults to medium.
const PANELS = [
  { id: 'context', title: 'Context window' },
  { id: 'efficiency', title: 'Efficiency', also: ['savings'] },	// also = further API panels shown inside this card
  { id: 'providers', title: 'Providers', height: 'extra_large', wide: true },
  { id: 'usage-recent', title: 'Token usage', data: 'usage', chart: true, range: '24h', wide: true },
  { id: 'usage-history', title: 'Token usage history', height: 'large', data: 'usage', chart: true, range: '7d', wide: true },
  { id: 'task-groups', title: 'Tokens by task group' },
  { id: 'agents', title: 'Tokens by agent' },
  { id: 'activities', title: 'Activities' },
  { id: 'tasks', title: 'Tasks', height: 'large', wide: true },
  { id: 'questions', title: 'Open questions' },
  { id: 'notes', title: 'Self-improvement notes', height: 'small' },
  { id: 'processes', title: 'Processes' },
  { id: 'locks', title: 'File locks', height: 'small' },
  { id: 'sqlite', title: 'SQLite', wide: true },
];

// Per-panel sort choices (panel options): id -> default and {choice: [field, 'asc'|'desc']}; labels for the options dialog.
const SORTS = {
  'task-groups': { def: 'weekly', label: 'Sort by', opts: [['weekly', 'Weekly tokens (high)'], ['daily', 'Daily tokens (high)'], ['group', 'Group name (A-Z)']],
    by: { weekly: ['weekly_tokens', 'desc'], daily: ['daily_tokens', 'desc'], group: ['group', 'asc'] } },
  agents: { def: 'weekly', label: 'Sort by', opts: [['weekly', 'Weekly tokens (high)'], ['daily', 'Daily tokens (high)'], ['agent', 'Agent name (A-Z)']],
    by: { weekly: ['weekly_tokens', 'desc'], daily: ['daily_tokens', 'desc'], agent: ['agent', 'asc'] } },
  providers: { def: 'provider', label: 'Sort usage table by', opts: [['provider', 'Provider (A-Z)'], ['est_usd', 'Est. USD (high)'], ['fresh', 'Fresh tokens (high)'], ['total_in', 'Total In (high)'], ['sessions', 'Sessions (high)']],
    by: { provider: ['label', 'asc'], est_usd: ['est_usd', 'desc'], fresh: ['fresh', 'desc'], total_in: ['total_in', 'desc'], sessions: ['sessions', 'desc'] } },
  sqlite: { def: 'bytes', label: 'Sort databases by', opts: [['bytes', 'Size (largest)'], ['avg_ms', 'Avg query ms (slowest)'], ['queries', 'Query count (most)'], ['rows', 'Rows (most)'], ['name', 'Name (A-Z)']],
    by: { bytes: ['total_bytes', 'desc'], avg_ms: ['avg_query_ms', 'desc'], queries: ['query_count', 'desc'], rows: ['total_rows', 'desc'], name: ['name', 'asc'] } },
};

class ApiFailure extends Error {
  constructor(status, code, message) { super(message); this.status = status; this.code = code; }
}

async function api(method, path, body) {
  const init = { method: method, headers: { Accept: 'application/json' } };
  if (body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body); }
  let resp;
  try { resp = await fetch(API + path, init); } catch (e) { throw new ApiFailure(0, 'network', 'dashboard server not reachable'); }
  const json = await resp.json().catch(function () { return null; });
  if (!resp.ok || !json || !json.ok) {
    const err = (json && json.error) || {};
    throw new ApiFailure(resp.status, err.code || 'error', err.message || ('HTTP ' + resp.status));
  }
  return json.data;
}

document.addEventListener('alpine:init', function () {
  Alpine.data('dash', function () {
    return {
      PANELS: PANELS, SORTS: SORTS, cap: cap, fmtK: fmtK, fmtDur: fmtDur, fmtBytes: fmtBytes, fmtUsd: fmtUsd, fmtMs: fmtMs, fmtPct: fmtPct, total: total, HEIGHTS: HEIGHTS,
      meta: { project: '', kit_version: '', providers: [], panels: [], usage_ranges: [], task_categories: [], task_priorities: [],
        task_outcomes: [], quota_windows: [], complexity_levels: [] },	// replaced by GET /meta
      panels: {}, receivedAt: {}, generatedAt: '', online: true, now: Date.now(),
      layout: { order: [], hidden: [], opts: {}, refresh: 5 },
      kitUpdate: null, toasts: [], modal: { kind: null }, busy: false, timer: null,
      pristine: null, skipConfirm: false, planned: false, hiding: false,	// dialog input snapshot (unsaved-change check), planned page reload
      theme: document.documentElement.dataset.bsTheme,	// Tabler colour mode; set in the page head
      pending: false,	// a timed refresh came due while the tab was hidden; done when it becomes visible

      async init() {
        if (!window.bootstrap || !window.echarts || !window.Sortable) return;
        try { this.meta = await api('GET', '/meta'); } catch (e) { this.toast(e.message, 'danger'); return; }
        this.loadLayout();
        this.$nextTick(() => this.mountGrid());
        setInterval(() => { this.now = Date.now(); }, 1000);
        window.addEventListener('resize', function () { charts.forEach(function (c) { c.resize(); }); });
        document.addEventListener('visibilitychange', () => { if (!document.hidden && this.pending) { this.pending = false; this.refresh(); } });
        const dlg = document.getElementById('dlg');
        dlg.addEventListener('hide.bs.modal', (ev) => {
          if (!this.skipConfirm && this.isDirty() && !confirm('Discard unsaved changes?')) ev.preventDefault();
          else this.hiding = true;
        });
        dlg.addEventListener('hidden.bs.modal', () => { this.modal = { kind: null }; this.pristine = null; this.hiding = false; });
        window.addEventListener('beforeunload', (ev) => {
          if (this.planned || !(this.isDirty() || document.querySelector('[data-dirty="1"]'))) return;
          ev.preventDefault();
          ev.returnValue = '';
        });
        window.addEventListener('pagehide', () => this.saveDialog());
        this.restoreDialog();
        this.refresh();
        api('GET', '/kit/update').then((d) => { this.kitUpdate = d; }).catch(function () {});
      },

      // ---- layout (browser localStorage, per project) ----
      storageKey() { return 'smk-v2-layout-' + this.meta.project_key; },
      loadLayout() {
        try { Object.assign(this.layout, JSON.parse(localStorage.getItem(this.storageKey()) || '{}')); } catch (e) { /* defaults */ }
        if (!this.layout.refresh && this.layout.refresh !== 0) this.layout.refresh = this.meta.refresh_seconds;
      },
      saveLayout() { localStorage.setItem(this.storageKey(), JSON.stringify(this.layout)); this.schedule(); },
      resetLayout() { localStorage.removeItem(this.storageKey()); this.planned = true; location.reload(); },
      resetPanel(id) {
        delete this.layout.opts[id];
        this.saveLayout();
        this.closeModal();
        this.refresh();
      },
      opt(id, key, dflt) { const o = this.layout.opts[id] || {}; return o[key] === undefined ? dflt : o[key]; },
      setOpt(id, key, value) {
        this.layout.opts[id] = Object.assign({}, this.layout.opts[id] || {}, { [key]: value });
        this.saveLayout();
        if (key === 'range' || key === 'provider') this.refresh();
        else this.$nextTick(() => this.drawCharts());
      },
      toggleTheme() {
        this.theme = this.theme === 'dark' ? 'light' : 'dark';
        document.documentElement.dataset.bsTheme = this.theme;
        localStorage.setItem('smk-v2-theme', this.theme);
        charts.forEach(function (c) { c.dispose(); });	// ECharts takes its theme at init
        charts.clear();
        this.$nextTick(() => this.drawCharts());
      },
      isHidden(id) { return this.layout.hidden.indexOf(id) >= 0; },
      toggleHidden(id) {
        this.layout.hidden = this.isHidden(id) ? this.layout.hidden.filter(function (x) { return x !== id; }) : this.layout.hidden.concat([id]);
        this.saveLayout();
        this.refresh();
      },
      isWide(p) { return this.opt(p.id, 'wide', !!p.wide); },
      processesShown() {
        const only = this.opt('processes', 'runningOnly', false), data = this.d('processes');
        return data ? data.rows.filter(function (r) { return !only || r.state === 'RUNNING'; }) : [];
      },
      panelHeight(p) { return this.opt(p.id, 'height', p.height || 'medium'); },
      panelClass(p) { return 'panel-' + this.panelHeight(p).replace('_', '-') + (this.isWide(p) ? ' panel-wide' : '') + (p.chart ? ' panel-chart' : ''); },
      mountGrid() {
        const grid = document.getElementById('grid');
        this.layout.order.forEach(function (id) { const el = grid.querySelector('[data-panel="' + id + '"]'); if (el) grid.appendChild(el); });
        Sortable.create(grid, {
          handle: '.card-header', draggable: '[data-panel]', animation: 150, filter: 'select,input,button,a,label', preventOnFilter: false,
          onEnd: () => {
            this.layout.order = Array.from(grid.querySelectorAll(':scope > [data-panel]')).map(function (el) { return el.dataset.panel; });
            this.saveLayout();
          },
        });
      },

      // ---- data refresh ----
      spec(p) {
        return p.data === 'usage' ? 'usage:' + this.opt(p.id, 'range', p.range) + ':' + this.opt(p.id, 'provider', 'all') : (p.data || p.id);
      },
      schedule() {
        clearTimeout(this.timer);
        if (this.layout.refresh > 0) this.timer = setTimeout(() => { if (document.hidden) this.pending = true; else this.refresh(); }, this.layout.refresh * 1000);
      },
      async refresh() {
        clearTimeout(this.timer);
        const specs = Array.from(new Set(PANELS.filter((p) => !this.isHidden(p.id)).flatMap((p) => [this.spec(p)].concat(p.also || []))));
        const known = specs.filter((s) => this.panels[s]).map((s) => s + '=' + this.panels[s].version);
        try {
          const res = await api('GET', '/panels?ids=' + encodeURIComponent(specs.join(',')) + '&known=' + encodeURIComponent(known.join(',')));
          Object.keys(res.panels).forEach((s) => {
            const p = res.panels[s];
            if (!p.unchanged) { this.panels[s] = p; this.receivedAt[s] = Date.now(); }
          });
          this.generatedAt = res.generated_at;
          this.online = true;
          this.$nextTick(() => this.drawCharts());
        } catch (e) {
          this.online = false;
        }
        this.schedule();
      },
      d(id) {
        const p = PANELS.find(function (x) { return x.id === id; });
        const entry = this.panels[this.spec(p)];
        return entry ? entry.data : null;
      },

      extra(spec) { return this.panels[spec] ? this.panels[spec].data : null; },	// data of an `also` panel

      // ---- charts ----
      drawCharts() {
        PANELS.filter((p) => p.chart && !this.isHidden(p.id)).forEach((p) => {
          const data = this.d(p.id);
          if (!data) return;
          const all = this.opt(p.id, 'mode', 'fresh') === 'all';
          const keys = all ? ['input', 'cache_creation', 'output', 'cache_read'] : ['input', 'cache_creation', 'output'];
          const names = { input: 'Input', cache_creation: 'Cache creation', output: 'Output', cache_read: 'Cache read' };
          const colors = { input: '#4299e1', cache_creation: '#0ca678', output: '#f76707', cache_read: '#ae3ec9' };
          this.chart('chart-' + p.id, {
            tooltip: { trigger: 'axis', valueFormatter: fmtK }, legend: { top: 0 },
            grid: { left: 50, right: 10, top: 30, bottom: 30 },
            xAxis: { type: 'category', data: data.series.map(function (b) { return b.label; }) },
            yAxis: { type: 'value', minInterval: 1, axisLabel: { formatter: fmtK } },
            series: keys.map(function (k) { return { name: names[k], type: 'bar', stack: 'tokens', itemStyle: { color: colors[k] }, data: data.series.map(function (b) { return b[k]; }) }; }),
          });
          // Colour by the square root of the hour's tokens (dimension 4) so one busy hour does not flatten the rest; tooltip and labels keep the true tokens.
          const dark = document.documentElement.dataset.bsTheme === 'dark';
          const top = Math.sqrt(Math.max(1, ...data.heatmap.cells.map(function (c) { return all ? c[3] : c[2]; })));
          const cells = data.heatmap.cells.map(function (c) {
            const tokens = all ? c[3] : c[2], share = Math.sqrt(tokens) / top;
            return { value: [c[0], c[1], tokens, c[4], Math.sqrt(tokens)], label: { color: dark ? (share < 0.6 ? '#ffffff' : '#0b1b2e') : (share < 0.5 ? '#1b2a4a' : '#ffffff') } };
          });
          const roomy = function () { return document.getElementById('heat-' + p.id).clientWidth >= 800; };	// 24 numbers do not fit a narrow chart
          this.chart('heat-' + p.id, {
            tooltip: { formatter: function (x) { return data.heatmap.rows[x.value[1]] + ' ' + String(x.value[0]).padStart(2, '0') + ':00 — ' + fmtK(x.value[2]) + ' tokens, ' + x.value[3] + ' requests'; } },
            grid: { left: 70, right: 10, top: 5, bottom: 25 },
            xAxis: { type: 'category', data: Array.from({ length: 24 }, function (_, h) { return String(h).padStart(2, '0'); }) },
            yAxis: { type: 'category', data: data.heatmap.rows, inverse: true },
            visualMap: { show: false, dimension: 4, min: 0, max: top, inRange: { color: dark ? ['#1b3a5c', '#3b82c4', '#9fd3ff'] : ['#e8f0fe', '#6b8fe8', '#1e3a8a'] } },
            series: [{ type: 'heatmap', data: cells, label: { show: data.heatmap.rows.length <= 7, formatter: function (x) { return roomy() ? fmtK(x.value[2]) : ''; }, fontSize: 9 } }],
          }, 30 + 22 * data.heatmap.rows.length);
        });
      },
      chart(id, option, height) {
        const el = document.getElementById(id);
        if (!el) return;
        if (height) el.style.height = height + 'px';
        let c = charts.get(id);
        if (!c || c.getDom() !== el) { c = echarts.init(el, document.documentElement.dataset.bsTheme === 'dark' ? 'dark' : null); charts.set(id, c); }
        c.setOption(Object.assign({ backgroundColor: 'transparent', animation: false }, option), true);
        c.resize();
      },

      // ---- feedback ----
      toast(text, kind) {
        const t = { id: Date.now() + Math.random(), text: text, kind: kind || 'success' };
        this.toasts.push(t);
        setTimeout(() => { this.toasts = this.toasts.filter(function (x) { return x.id !== t.id; }); }, 6000);
      },
      // Runs an API write, shows its message, refreshes the panels. Returns the data, or null on failure (message shown).
      async act(method, path, body, okText) {
        this.busy = true;
        try {
          const data = await api(method, path, body);
          this.toast(okText || (data && data.message) || 'Saved');
          this.refresh();
          return data || {};
        } catch (e) {
          if (this.modal.kind) this.modal.error = e.message; else this.toast(e.message, 'danger');
          return null;
        } finally { this.busy = false; }
      },

      // ---- modals ----
      openModal(kind, fields) {
        this.modal = Object.assign({ kind: kind, error: '' }, fields || {});
        this.pristine = null;
        this.skipConfirm = false;
        const el = document.getElementById('dlg'), mine = this.modal;
        const show = () => {
          bootstrap.Modal.getOrCreateInstance(el).show();
          setTimeout(() => { this.pristine = this.inputsState(); }, 50);
        };
        // A dialog still fading out (its "hidden" event comes later and resets the state): show the new one after it.
        if (this.hiding) el.addEventListener('hidden.bs.modal', () => { this.modal = mine; this.$nextTick(show); }, { once: true });
        else this.$nextTick(show);
      },
      closeModal() { this.skipConfirm = true; bootstrap.Modal.getOrCreateInstance(document.getElementById('dlg')).hide(); },
      // Typed input of the open dialog as one string; the panel-options dialog applies its choices at once and is never "unsaved".
      inputsState() {
        if (this.modal.kind === 'panel') return '';
        return JSON.stringify(Array.from(document.querySelectorAll('#dlg .modal-body input, #dlg .modal-body textarea, #dlg .modal-body select'), function (el) { return [el.value, el.checked]; }));
      },
      isDirty() { return this.modal.kind && this.pristine !== null && this.inputsState() !== this.pristine; },
      // The open task or question dialog (and the typed answer) survives a page reload.
      dialogKey() { return 'smk-v2-dialog-' + this.meta.project_key; },
      saveDialog() {
        if (this.planned) return;
        const m = this.modal;
        try {
          if (m.kind === 'task') sessionStorage.setItem(this.dialogKey(), JSON.stringify({ kind: 'task', id: m.task.id }));
          else if (m.kind === 'question') sessionStorage.setItem(this.dialogKey(), JSON.stringify({ kind: 'question', id: m.question.id, answer: m.answer }));
        } catch (e) { /* storage disabled: the unsaved-input warning still applies */ }
      },
      async restoreDialog() {
        let s = null;
        try { s = JSON.parse(sessionStorage.getItem(this.dialogKey()) || 'null'); sessionStorage.removeItem(this.dialogKey()); } catch (e) { /* none */ }
        if (!s) return;
        if (s.kind === 'task') await this.openTask(s.id);
        else if (s.kind === 'question') {
          await this.openQuestion(s.id);
          if (s.answer) setTimeout(() => { if (this.modal.kind === 'question') this.modal.answer = s.answer; }, 100);	// after the snapshot: counts as typed
        }
      },
      async submitModal(method, path, body, okText) {
        if (await this.act(method, path, body, okText)) this.closeModal();
      },

      // ---- tasks ----
      // Project filter of the Tasks panel: also applied to questions and recently completed tasks; no project = this repository's project.
      projectOf(x) { return x.project || this.meta.project; },
      inProject(x) {
        const p = this.opt('tasks', 'project', '');
        return !p || this.projectOf(x) === p;
      },
      catLabel(c) { return c === 'kit' ? 'Session Master Kit' : cap(c); },
      // The category chip is left out when the project tag already says the same.
      showCategory(t) { return !!t.category && this.catLabel(t.category) !== this.projectOf(t); },
      projectOptions() {
        const t = this.d('tasks'), q = this.d('questions');
        const items = (t ? t.open.concat(t.recent_done) : []).concat(q ? q.open : []);
        return Array.from(new Set(items.map((x) => this.projectOf(x)))).sort().map(function (n) { return { id: n, label: n }; });
      },
      tasksShown() {
        const d = this.d('tasks');
        if (!d) return [];
        const hidePaused = this.opt('tasks', 'hidePaused', false);
        return d.open.filter((t) => this.inProject(t) && !(hidePaused && ['paused', 'prerelease'].indexOf(t.state) >= 0));
      },
      recentShown() {
        const d = this.d('tasks');
        return d ? d.recent_done.filter((t) => this.inProject(t)) : [];
      },
      questionsShown() {
        const d = this.d('questions');
        return d ? d.open.filter((q) => this.inProject(q)) : [];
      },
      countTitle(label, shown, all) { return label + ' (' + (shown < all ? shown + ' of ' + all : all) + ')'; },
      taskPct(t) {
        const est = Number(t.est_seconds);
        if (t.progress_source !== 'time' || ['in_progress', 'review'].indexOf(t.state) < 0 || !(est > 0)) return t.progress_pct || 0;
        const elapsed = Number(t.elapsed_seconds || 0) + (this.now - (this.receivedAt.tasks || this.now)) / 1000;
        return Math.max(0, Math.min(99, Math.round(elapsed * 100 / est)));
      },
      stateColor(state) {
        return { in_progress: 'blue', review: 'purple', paused: 'yellow', done: 'green', blocked: 'red' }[state] || 'secondary';
      },
      prioColor(p) { return { critical: 'red', high: 'orange', medium: 'blue', low: 'secondary' }[p] || 'secondary'; },
      async openTask(id) {
        try { this.openModal('task', { task: await api('GET', '/tasks/' + id) }); } catch (e) { this.toast(e.message, 'danger'); }
      },
      isResumable(t) { return t.state === 'paused' || t.state === 'prerelease'; },
      taskAction(id, action) { return this.act('POST', '/tasks/' + id + '/' + action, {}).then((ok) => { if (ok && this.modal.kind === 'task') this.closeModal(); }); },
      reopenTask(t) { if (confirm('Reopen T' + t.id + ' ' + t.title + '?')) this.taskAction(t.id, 'reopen'); },
      async editTask(id) {
        try { this.openTaskForm(await api('GET', '/tasks/' + id)); } catch (e) { this.toast(e.message, 'danger'); }
      },
      // Ledger rows of the task dialog: label -> text (same facts as the classic dialog).
      taskRows(t) {
        const rows = [], state = t.state || 'idle', pct = this.taskPct(t);
        const src = { explicit: 'reported', time: 'estimate-derived' }[t.progress_source] || t.progress_source || 'none';
        rows.push(['Importance', cap(t.importance || 'medium')]);
        if (t.times) rows.push(['Project', t.times.project], ['Started', t.times.started], ['Completed', t.times.completed], ['Total time', t.times.total]);
        rows.push(['Progress', (src === 'none' && !pct ? '—' : pct + '%') + ' (' + cap(src) + ')']);
        if (t.override_provider || t.override_model) rows.push(['Model override', [t.override_provider, t.override_model].filter(Boolean).join(' / ') + ' (overrides Providers settings routing)']);
        if (t.completed_model) {
          const meta = [t.completed_provider, t.completed_session, t.completed_tier ? 'tier ' + t.completed_tier : '', t.completed_by === 'agent' ? 'sub-agent' : 'master'].filter(Boolean);
          rows.push(['Completed by', t.completed_model + ' (' + meta.join(' · ') + ')']);
        }
        if ((t.models || []).length && !t.completed_by) rows.push(['Contributing models', t.models.map(function (m) { return (m.provider ? m.provider + ':' : '') + m.model; }).join(', ')]);
        if (t.quality != null) rows.push(['Quality', 'Q: ' + t.quality + '/5']);
        if (t.complexity) rows.push(['Complexity', cap(t.complexity)]);
        if (t.confidence || t.confidence_note) rows.push(['Confidence', (t.confidence || '') + (t.confidence_note ? ' — ' + t.confidence_note : '')]);
        if (t.tokens_total > 0) {
          const pfx = t.tokens_source === 'session' || t.tokens_source === 'session-share' ? '~' : '', bits = [];
          if (t.tokens_fresh != null) bits.push('fresh ' + fmtK(t.tokens_fresh));
          if (t.tokens_output != null) bits.push('out ' + fmtK(t.tokens_output));
          if (t.tokens_est_usd >= 0.005) bits.push('est. $' + Number(t.tokens_est_usd).toFixed(2));
          if (t.tokens_source === 'ledger') bits.push('recorded in ledger');
          else if (t.tokens_source === 'session') bits.push('completing session');
          else if (t.tokens_source === 'session-share') bits.push('1/' + (t.tokens_session_tasks || 1) + ' session share');
          if ((t.tokens_agents || []).length) bits.push('agents: ' + t.tokens_agents.join(', '));
          rows.push(['Tokens used', pfx + fmtK(t.tokens_total) + ' (' + pfx + Number(t.tokens_total).toLocaleString() + (bits.length ? ' · ' + bits.join(' · ') : '') + ')']);
        }
        const used = Object.entries(t.tokens_models || {}).filter(function (kv) { return kv[0] && kv[0] !== '?'; }).sort(function (a, b) { return b[1] - a[1]; });
        if (used.length > 1) rows.push(['Models used', used.map(function (kv) { return kv[0] + ' ' + fmtK(kv[1]); }).join(' · ')]);
        rows.push(['Estimate', t.est_seconds != null ? fmtDur(t.est_seconds) + (t.initial_est_seconds != null && t.initial_est_seconds !== t.est_seconds ? ' (initial ' + fmtDur(t.initial_est_seconds) + ')' : '') : 'no estimate']);
        rows.push(['Elapsed', fmtDur(t.elapsed_seconds || 0)]);
        rows.push(['Remaining', t.overdue && t.remaining_seconds != null ? 'Overdue +' + fmtDur(Math.abs(t.remaining_seconds)) : fmtDur(t.remaining_seconds)]);
        rows.push(['Est. completion', (t.eta_display || '—') + (t.eta_iso ? ' (' + t.eta_iso + ')' : '')]);
        if (t.note) rows.push(['Progress note', t.note]);
        return rows;
      },
      openTaskForm(task) {
        const t = task || {};
        this.openModal('taskForm', {
          editing: task ? t.id : null, version: t.edit_version,
          form: { title: t.title || '', description: t.task || '', importance: t.importance || 'medium', category: t.category || '',
            est: '', project: t.project || this.meta.project, provider: t.override_provider || '', model: t.override_model || '' },
        });
      },
      providerModels(pid) {
        const pr = this.d('providers');
        const pc = pr && pr.providers.find(function (x) { return x.id === pid; });
        return pc ? (pc.models_detail || []).filter(function (m) { return m.available !== false; }).map(function (m) { return m.name; }) : [];
      },
      submitTaskForm() {
        const f = Object.assign({}, this.modal.form);
        if (!f.est) delete f.est;
        if (this.modal.editing) this.submitModal('PATCH', '/tasks/' + this.modal.editing, Object.assign(f, { version: this.modal.version }));
        else this.submitModal('POST', '/tasks', f);
      },
      openClose(kind, id) { this.openModal('close', { target: kind, id: id, outcome: 'done', text: '' }); },
      submitClose() {
        const m = this.modal;
        if (m.target === 'task') this.submitModal('POST', '/tasks/' + m.id + '/close', { outcome: m.outcome, result: m.text });
        else this.submitModal('POST', '/questions/' + m.id + '/close', { reason: m.text });
      },

      // ---- questions ----
      async openQuestion(id) {
        try { this.openModal('question', { question: await api('GET', '/questions/' + id), answer: '' }); } catch (e) { this.toast(e.message, 'danger'); }
      },

      // ---- providers ----
      catalog() { const pr = this.d('providers'); return pr ? pr.providers : []; },
      providerRows() {
        // API order = provider registry order; enabled state as the API returns it
        return this.catalog().filter((pc) => this.opt('providers', 'showAll', false) || pc.enabled || pc.detected || pc.is_master);
      },
      toggleProvider(pc, on) {
        const enabled = this.catalog().filter(function (x) { return x.id === pc.id ? on : x.enabled; }).map(function (x) { return x.id; });
        if (!enabled.length) { this.toast('Select at least one provider.', 'danger'); this.refresh(); return; }
        const body = { enabled_providers: enabled, follow_master_only: false };
        if (on && !pc.is_master && !(pc.instructions || '').trim() && !(pc.complexity || '').trim()) body.apply_default_rules = [pc.id];
        this.act('PATCH', '/settings', body);
      },
      settings(body, okText) { return this.act('PATCH', '/settings', body, okText); },
      openTiers(pc) {
        const pr = this.d('providers');
        this.openModal('tiers', { pc: pc, tiers: Object.assign({}, pc.model_tiers), defaults: (pr.settings.default_model_tiers || {})[pc.id] || {} });
      },
      openRules(pc) {
        const dflt = (this.d('providers').settings.default_provider_rules || {})[pc.id] || {};
        const rule = { instructions: pc.instructions || '', complexity: pc.complexity || '', master_context: pc.master_context,
          master_soft: pc.master_soft, agent_context: pc.agent_context, task_loop_enabled: !!pc.task_loop_enabled };
        const limits = (pc.model_limits || []).map(function (r) { return Object.assign({}, r, { orig_hard: r.hard, orig_soft: r.soft }); });
        this.openModal('rules', { pc: pc, dflt: dflt, rule: rule, orig: Object.assign({}, rule), limits: limits, note: '' });
      },
      // Saves only what the user changed: provider-wide fields (PATCH /settings) and typed per-model limits (POST .../context-limits).
      async submitRules(clear) {
        const m = this.modal, r = {};
        Object.keys(m.rule).forEach(function (k) {
          let v = m.rule[k];
          if (k === 'master_context' || k === 'master_soft' || k === 'agent_context') v = (v === '' || v == null) ? null : Number(v);
          if (v !== m.orig[k]) r[k] = v;
        });
        if (clear) { r.instructions = ''; r.complexity = ''; }
        const changed = m.limits.filter(function (x) { return Number(x.hard) !== x.orig_hard || Number(x.soft) !== x.orig_soft; });
        if (!Object.keys(r).length && !changed.length) { this.closeModal(); return; }
        this.busy = true;
        try {
          if (Object.keys(r).length) await api('PATCH', '/settings', { provider_rules: { [m.pc.id]: r } });
          let text = 'Saved';
          if (changed.length) {
            const models = {};
            changed.forEach(function (x) { models[x.model] = { hard: Number(x.hard), soft: Number(x.soft) }; });
            text = (await api('POST', '/providers/' + m.pc.id + '/context-limits', { models: models })).message || text;
          }
          this.toast(text); this.refresh(); this.closeModal();
        } catch (e) { m.error = e.message; } finally { this.busy = false; }
      },
      // The Apply button of one model: saves its recommended hard and soft limit at once; the dialog stays open with the new values.
      async applyLimits(r) {
        const m = this.modal, clean = !this.isDirty();
        this.busy = true;
        try {
          const res = await api('POST', '/providers/' + m.pc.id + '/context-limits', { models: { [r.model]: { recommended: true } } });
          const row = (res.models || []).find(function (x) { return x.model === r.model; });
          if (row) Object.assign(r, row, { orig_hard: row.hard, orig_soft: row.soft });
          m.note = res.message; m.error = '';
          this.refresh();
          if (clean) this.$nextTick(() => { this.pristine = this.inputsState(); });
        } catch (e) { m.error = e.message; } finally { this.busy = false; }
      },
      openQuota(pc) {
        const q = pc.quota || {};
        this.openModal('quota', { pc: pc, quota: { remaining_pct: q.remaining_pct == null ? '' : q.remaining_pct, window: q.window || 'weekly', resets_at: q.resets_at || '' } });
      },

      // ---- agents, notes, sqlite ----
      agentMeta(a) {
        const bits = [a.provider, a.model || ('model unrecorded' + (a.requested_model ? ' (requested ' + a.requested_model + ')' : ''))];
        if (a.effort) bits.push('effort ' + a.effort);
        if (a.inbox_unread) bits.push('Inbox: ' + a.inbox_unread + ' unread');
        return bits.filter(Boolean).join(' · ');
      },
      activeText(a) { return fmtDur(a.active_s) + ({ partial: ' (so far)', estimate: ' (est.)' }[a.active_basis] || ''); },
      // Current context size of the agent's session (last request) against its limit; tokens used in total (left out when unknown).
      contextText(a) { return 'Context ' + fmtK(a.last_tokens) + ' / ' + fmtK(a.cap) + (a.peak_tokens > a.last_tokens ? ' (peak ' + fmtK(a.peak_tokens) + ')' : ''); },
      tokensText(a) { return 'Tokens used ' + fmtK(a.tokens_total) + (a.tokens_fresh ? ' (fresh ' + fmtK(a.tokens_fresh) + ')' : ''); },
      timesText(x) { return x ? [x.project, (/^Added/.test(x.started) ? '' : 'Started ') + x.started, 'Completed ' + x.completed, 'Total ' + x.total].join(' · ') : ''; },
      async openAgent(agent) {
        const name = agent.name;
        this.openModal('agent', { name: name, agent: agent, output: null });
        const poll = async () => {
          if (this.modal.kind !== 'agent' || this.modal.name !== name) return;
          try { this.modal.output = await api('GET', '/agents/' + encodeURIComponent(name) + '/output'); this.modal.error = ''; } catch (e) { this.modal.error = e.message; }
          setTimeout(poll, 3000);
        };
        poll();
      },
      openComment(note) { this.openModal('comment', { note: note, text: '' }); },
      submitComment() {
        const n = this.d('notes');
        this.submitModal('POST', '/notes/' + this.modal.note.note_id + '/comments', { text: this.modal.text, fence: n.fence, server_id: this.meta.server_id }, 'Comment saved');
      },
      async openDb(name) {
        try { this.openModal('db', { db: await api('GET', '/sqlite/databases/' + encodeURIComponent(name)) }); } catch (e) { this.toast(e.message, 'danger'); }
      },

      // ---- server ----
      async restart() {
        if (!(await this.act('POST', '/server/restart', { server_id: this.meta.server_id }, 'Restarting…'))) return;
        this.planned = true;
        const old = this.meta.server_id;
        const wait = async () => {
          try { const m = await api('GET', '/meta'); if (m.server_id !== old) { location.reload(); return; } } catch (e) { /* still down */ }
          setTimeout(wait, 1000);
        };
        setTimeout(wait, 1000);
      },
      shutdown() {
        if (confirm('Stop the dashboard server?')) this.act('POST', '/server/shutdown', { server_id: this.meta.server_id }, 'Dashboard stopped');
      },
      upgrade() {
        this.act('POST', '/kit/upgrade', { server_id: this.meta.server_id }).then((d) => { if (d) this.kitUpdate = Object.assign({}, this.kitUpdate, d); });
      },
      limited(rows, id, key, dflt) { const n = this.opt(id, key || 'limit', dflt === undefined ? 25 : dflt); return n ? (rows || []).slice(0, n) : rows || []; },
      // "Showing N of M noun" when the row limit hides rows ("" otherwise).
      limitText(rows, id, noun, key, dflt) {
        const n = this.opt(id, key || 'limit', dflt === undefined ? 25 : dflt), total = (rows || []).length;
        return n && total > n ? 'Showing ' + n + ' of ' + total + ' ' + noun : '';
      },
      sorted(rows, id) {
        const s = SORTS[id];
        if (!s) return rows || [];
        const by = s.by[this.opt(id, 'sortBy', s.def)] || s.by[s.def], sign = by[1] === 'asc' ? 1 : -1;
        return (rows || []).slice().sort(function (a, b) {
          const restA = /^other \(\d+ more\)$/.test(a.agent), restB = /^other \(\d+ more\)$/.test(b.agent);	// the collected rest stays last
          if (restA !== restB) return restA ? 1 : -1;
          const x = a[by[0]], y = b[by[0]];
          return sign * (typeof x === 'string' || typeof y === 'string' ? String(x || '').localeCompare(String(y || '')) : Number(x || 0) - Number(y || 0));
        });
      },
      usageRows() {
        const pr = this.d('providers');
        if (!pr) return [];
        return pr.providers.filter(function (p) { return pr.by_provider[p.id]; }).map(function (p) { return Object.assign({ id: p.id, label: p.label }, pr.by_provider[p.id]); });
      },
      dbRows(db) {
        const rows = [];
        rows.push(['Total size', fmtBytes(db.total_bytes) + ' (DB ' + fmtBytes(db.size_bytes) + ' · WAL ' + fmtBytes(db.wal_bytes) + ' · SHM ' + fmtBytes(db.shm_bytes) + ')']);
        rows.push(['Pages / freelist', (db.page_count || 0) + ' × ' + (db.page_size || 0) + ' B · freelist ' + (db.freelist_count || 0) + ' (' + fmtBytes(db.wasted_bytes) + ', ' + (db.wasted_pct || 0) + '%)']);
        rows.push(['Journal / pragma', (db.journal_mode || 'unknown') + ' · user_version ' + (db.user_version || 0) + ' · auto_vacuum ' + (db.auto_vacuum || 0)]);
        rows.push(['Schema', (db.total_rows || 0) + ' rows · ' + (db.table_count || 0) + ' tables · ' + (db.index_count || 0) + ' indexes' + ((db.fts_tables || []).length ? ' · FTS: ' + db.fts_tables.join(', ') : '')]);
        if (db.query_count > 0) {
          rows.push(['Recorded queries', db.query_count + ' queries (errors: ' + (db.error_count || 0) + ') · avg ' + fmtMs(db.avg_query_ms) + ' · p95 ' + fmtMs(db.p95_query_ms) + ' · min ' + fmtMs(db.min_query_ms) + ' · max ' + fmtMs(db.max_query_ms)]);
          rows.push(['Last query', (db.last_op || '—') + ' · ' + fmtMs(db.last_query_ms) + (db.last_query_at ? ' at ' + db.last_query_at : '')]);
        } else rows.push(['Recorded queries', '0 recorded CLI queries yet (run doc-search.py / code-search.py to record timings)']);
        rows.push(['Live read probe', 'last ' + fmtMs(db.probe_ms) + ' · avg ' + fmtMs(db.probe_avg_ms) + ' · p95 ' + fmtMs(db.probe_p95_ms) + ' (' + (db.probe_samples || 0) + ' samples)']);
        if (db.error) rows.push(['Error', db.error]);
        return rows;
      },
    };
  });
});
