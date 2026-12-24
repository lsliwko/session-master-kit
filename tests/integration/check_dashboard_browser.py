"""Headless Chrome checks for view preferences, panel rendering with fixture data, console errors, overflow and refresh.

Chrome is driven over the DevTools protocol by a Node script with no npm packages. The view check blocks CDN requests.
Checks skip without Node or Chrome. Panel rendering also needs the CDN libraries."""
import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib as D  # noqa: E402

os.environ.setdefault("DASHFIX_PLUGINS", "task_progress")	# the Task Loop panel shows the loop status (and the recurring rows) only with the plugin
MARKER = "Refresh marker task"
MASTER_SESSION = "browser-master"
_RESULT = {}

SCRIPT = r"""
// Usage: node dash_browser.mjs URL. Prints `PASS|FAIL name | detail`; `NOCHROME` / `NOCDN reason` when the page cannot be checked.
// After the load checks it prints `CHANGE` and waits for a line on stdin (the fixture was changed), then refreshes once.
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

const url = process.argv[2];
const marker = process.argv[3];
const viewOnly = process.argv.includes('--view-only');
const screenshots = process.env.SMK_DASHBOARD_SCREENSHOTS;
const readScreenshots = process.env.SMK_QUESTION_READ_SCREENSHOTS;
const titleScreenshots = process.env.SMK_QUESTION_TITLE_SCREENSHOTS;
const pictureScreenshots = process.env.SMK_QUESTION_PICTURE_SCREENSHOTS;
const continuousScreenshots = process.env.SMK_QUESTION_CONTINUOUS_SCREENSHOTS;
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(3); }
const profile = mkdtempSync(join(tmpdir(), 'smk-browser-'));
// The mock keychain and the basic password store keep Chrome away from the macOS keychain (no dialog). Chrome gets its own process group,
// so one group kill ends it and its helpers; the group and the profile are removed on every exit path, also on a signal.
const chrome = spawn(chromePath, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', '--disable-background-networking', '--disable-gpu', 'about:blank'], { stdio: 'ignore', detached: true });
console.log(`CHROME ${chrome.pid} ${profile}`);
function endChrome() {
  try { process.kill(-chrome.pid, 'SIGKILL'); } catch (_) { try { chrome.kill('SIGKILL'); } catch (_) {} }
  try { rmSync(profile, { recursive: true, force: true }); } catch (_) {}
}
process.on('exit', endChrome);
let lastCheck = 'none';	// a stopped run names the last finished check on stderr
for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(sig, () => { console.error(`stopped after check: ${lastCheck}`); endChrome(); process.exit(1); });
const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws; let seq = 0; const pending = new Map(); let loads = 0; let errors = [];
const lines = createInterface({ input: process.stdin })[Symbol.asyncIterator]();

function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise(resolve => pending.set(id, resolve));
}
async function js(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.result && r.result.exceptionDetails) return { error: String(r.result.exceptionDetails.exception?.description || r.result.exceptionDetails.text) };
  return r.result && r.result.result ? r.result.result.value : undefined;
}
const check = (name, ok, detail = '') => { lastCheck = name; console.log(`${ok ? 'PASS' : 'FAIL'} ${name} | ${detail}`); };
async function waitFor(expr, ms) {
  for (let t = 0; t < ms; t += 200) { if (await js(expr) === true) return true; await sleep(200); }
  return false;
}
async function open(w, h) {
  await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
  errors = []; loads = 0;
  await send('Page.navigate', { url });
  for (let t = 0; t < 20000 && loads < 1; t += 100) await sleep(100);
  // the data panels are drawn once the first refresh finished
  return await waitFor(`!!document.querySelector('[data-panel="tasks"]') && document.querySelectorAll('[data-panel="tasks"] .list-group-item').length > 0`, 15000);
}
const PANELS = `Array.from(document.querySelectorAll('[data-panel]')).filter(e => e.offsetParent !== null)`;

async function checkView() {
  await send('Network.enable');
  await send('Network.setBlockedURLs', { urls: ['https://*'] });
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: 'light' }] });
  async function loadView() {
    loads = 0;
    await send('Page.navigate', { url });
    for (let t = 0; t < 15000 && !loads; t += 100) await sleep(100);
    return js(`(async () => {
      window.Alpine = { data: (_, factory) => { window.view = factory(); }, raw: x => x };	// no proxies without Alpine: raw is the value itself
      document.dispatchEvent(new Event('alpine:init'));
      view.meta = (await (await fetch('/api/v2/meta')).json()).data;
      view.loadLayout();
      return [view.theme, view.layout.refresh, view.layout.hidden, localStorage.getItem('smk-v2-theme')];
    })()`);
  }
  await loadView();
  check('view first visit starts with empty browser preferences', await js(`localStorage.length === 0`));
  const dialog = await js(`(async () => {
    const original = window.fetch, requests = [];
    window.fetch = (path, init) => { requests.push(path); return original(path, init); };
    view.openModal = (kind, data) => { view.modal = {kind, ...data}; };
    await view.openTask(1);
    const first = requests.length === 1 && !view.modal.task.history && !view.modal.task.trace;
    await Promise.all([view.loadTaskHistory(), view.loadTaskHistory()]);
    await view.loadTaskHistory();
    const loaded = requests.length === 2 && Array.isArray(view.modal.task.history) && !!view.modal.task.trace;
    await view.openTask(2);
    const pending = view.loadTaskHistory();
    view.modal = {kind: 'question'};
    await pending;
    window.fetch = original;
    return {first, loaded, detached: !view.modal.task};
  })()`);
  check('view task opens without history', dialog.first, JSON.stringify(dialog));
  check('view task expansions share one history read', dialog.loaded);
  check('view delayed history leaves a new dialog alone', dialog.detached);
  check('view leaves unlisted panels in their original order after the defaults', await js(`(() => {
    window.Sortable = {create() {}};
    const grid = document.getElementById('grid');
    for (const id of ['plugin-first', 'plugin-second']) {
      const panel = document.createElement('div');
      panel.dataset.panel = id;
      grid.prepend(panel);
    }
    view.mountGrid();
    const ids = Array.from(grid.querySelectorAll(':scope > [data-panel]'), el => el.dataset.panel);
    return ids[0] === 'questions' && ids.slice(-2).join() === 'plugin-second,plugin-first';
  })()`));
  const seeded = await js(`fetch('/api/v2/view-settings', {method: 'PATCH', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({theme: 'dark', layout: {refresh: 0, hidden: ['models']}})}).then(r => r.ok)`);
  const fresh = await loadView();
  check('view first load adopts project layout and theme', seeded && JSON.stringify(fresh) === '["dark",0,["models"],"dark"]', JSON.stringify(fresh));
  await js(`localStorage.setItem('smk-v2-theme', 'light'); localStorage.setItem(view.storageKey(), JSON.stringify({refresh: 60, hidden: ['notes']}));`);
  const existing = await loadView();
  check('view existing browser preferences win', JSON.stringify(existing) === '["light",60,["notes"],"light"]', JSON.stringify(existing));
  await js(`(() => {
    window.writes = 0;
    const fetchOriginal = window.fetch;
    window.fetch = (url, init) => { if (url === '/api/v2/view-settings' && init?.method === 'PATCH') writes++; return fetchOriginal(url, init); };
    view.$nextTick = () => {};
    view.schedule = () => {};
    view.layout.refresh = 30;
    view.layout.opts.tasks = {project: 'fixture label'};
    view.saveLayout();
    view.toggleTheme();
  })()`);
  const recorded = await waitFor(`fetch('/api/v2/view-settings').then(r => r.json()).then(r => r.data?.layout?.refresh === 30)`, 4000);
  check('view changes use one debounced write and store filter digests', recorded && await js(`(async () => {
    const saved = (await (await fetch('/api/v2/view-settings')).json()).data;
    return writes === 1 && saved.theme === 'dark' && /^[0-9a-f]{64}$/.test(saved.layout.opts.tasks.project.sha256)
      && JSON.parse(localStorage.getItem(view.storageKey())).opts.tasks.project === 'fixture label';
  })()`));
  await js(`localStorage.clear()`);
  await loadView();
  check('view restores a saved filter when its label appears in panel data', await js(`(async () => {
    view.panels.tasks = {data: {open: [{project: 'fixture label'}], recent_done: []}};
    await view.restoreViewFilters();
    return view.opt('tasks', 'project') === 'fixture label';
  })()`));
  const refresh = await js(`(async () => {
    const results = {}, nativeTimer = window.setTimeout, nativeFetch = window.fetch;
    let mode, expire;
    view.meta.projects = {home: 'Home'};
    view.layout.opts.tasks = {project: 'home'};
    view.modal = {kind: 'addQuestion', answer: 'typed draft'};
    view.$nextTick = () => {};
    view.layout.refresh = 0;
    // Fire only the selected read's timer, before headers or while consuming its body.
    window.setTimeout = (fn, ms, ...args) => {
      if (ms === 30000 || ms === 90000) { expire = fn; return 0; }
      return nativeTimer(fn, ms, ...args);
    };
    window.fetch = async (url, {signal}) => {
      const ids = new URL(url, location.href).searchParams.get('ids').split(',');
      const abort = expire;
      if (ids.includes('tasks')) {
        if (mode === 'network') throw new TypeError('disconnected');
        if (mode === 'headers') { abort(); signal.throwIfAborted(); }
        if (mode === 'server') return new Response(JSON.stringify({error:{message:'server busy'}}), {status:503});
      }
      if (mode === 'body' && ids.includes('providers')) return {json() { abort(); signal.throwIfAborted(); }};
      const panels = Object.fromEntries(ids.map(id => [id, {version: mode, data: {open: [], recent_done: []}}]));
      return new Response(JSON.stringify({ok:true, data:{generated_at:mode, panels}}));
    };
    try {
      mode = 'first';
      await view.refresh();
      const cached = view.loaded('tasks');
      for (mode of ['headers', 'body', 'network', 'server', 'recovered']) {
        await view.refresh();
        if (mode === 'headers' || mode === 'body') {
          results[mode] = view.online && view.timedOut && view.error.includes('timed out') && view.generatedAt === 'first';
          if (mode === 'headers') results.cache = !!cached && view.loaded('tasks') === cached && !view.tasksRefreshing;
        } else if (mode === 'network') results.offline = !view.online && !view.timedOut;
        else if (mode === 'server') results.server = view.online && !view.timedOut && view.error === 'server busy';
        else results.recovered = view.online && !view.timedOut && !view.error && view.generatedAt === mode;
      }
      results.draft = view.modal.answer === 'typed draft' && view.opt('tasks', 'project') === 'home';
      return results;
    } finally { window.fetch = nativeFetch; window.setTimeout = nativeTimer; }
  })()`);
  for (const key of ['headers', 'body', 'cache', 'offline', 'server', 'recovered', 'draft'])
    check('view refresh ' + key, refresh[key] === true, JSON.stringify(refresh));
  const concurrent = await js(`(async () => {
    const nativeFetch = window.fetch, requests = [], results = {};
    view.layout.hidden = ['refusals'];
    let release, held, round = 1;
    function hold() { held = new Promise(resolve => { release = resolve; }); }
    hold();
    window.fetch = async url => {
      const query = new URL(url, location.href).searchParams, ids = query.get('ids').split(',');
      const stats = ids.includes('providers'), n = round;
      requests.push({ids, stats, n, known:query.get('known'), project:query.get('project')});
      if (stats) await held;
      if (stats && n === 3) return {ok:false,status:503,json:async () => ({error:{message:'stats busy'}})};
      const panels = Object.fromEntries(ids.map(id => [id, {version:'v'+n, data:{n,open:[],recent_done:[]}}]));
      return {ok:true, json:async () => ({ok:true, data:{generated_at:'round'+n, panels}})};
    };
    try {
      const initial = view.refresh();
      await new Promise(resolve => setTimeout(resolve, 0));
      const before = view.generatedAt;
      round = 2;
      const tick = view.poll();
      await new Promise(resolve => setTimeout(resolve, 0));
      results.progress = ['tasks','questions','sqlite'].every(k => view.d(k)?.n === 2);
      results.scoped = requests.some(r => r.n === 2 && r.ids.includes('tasks') && r.project === null && r.known.includes('tasks=v1'));
      results.single = requests.filter(r => r.stats).length === 1 && !requests.some(r => r.ids.includes('refusals'));
      results.time = view.generatedAt === before;
      release();
      await Promise.all([initial, tick]);
      results.order = view.d('context')?.n === 2 && view.d('providers')?.n === 1 && view.generatedAt === 'round1';
      round = 3;
      await view.poll();
      hold();
      round = 4;
      const retry = view.poll();
      await new Promise(resolve => setTimeout(resolve, 0));
      results.failure = view.error === 'stats busy' && view.d('tasks')?.n === 4 && view.generatedAt === 'round1';
      round = 5;
      const newer = view.refresh();
      await new Promise(resolve => setTimeout(resolve, 0));
      results.bounded = requests.filter(r => r.n >= 4 && r.stats).length === 1 && view.d('tasks')?.n === 5;
      release();
      await Promise.all([retry, newer]);
      results.recovery = !view.error && view.d('providers')?.n === 5 && view.generatedAt === 'round5';
      return results;
    } finally { release(); window.fetch = nativeFetch; }
  })()`);
  for (const key of ['progress', 'scoped', 'single', 'time', 'order', 'failure', 'bounded', 'recovery'])
    check('view independent refresh ' + key, concurrent[key] === true, JSON.stringify(concurrent));
  await loadView();
  const versions = await js(`(async () => {
    const results = {};
    const original = view.meta;
    const next = { ...original, page_version: 'new-page' };
    let probes = 0, reloads = 0;
    view.reloadPage = () => { reloads++; };
    view.layout.refresh = 0;
    window.fetch = async () => { probes++; return new Response(JSON.stringify({ok: true, data: next})); };
    Object.defineProperty(document, 'hidden', {value: true, configurable: true});
    view.versionCheckedAt = performance.now() - 60001;
    await view.checkVersion();
    results.hidden = probes === 0;
    Object.defineProperty(document, 'hidden', {value: false, configurable: true});
    view.modal = {kind: 'question', answer: 'typed draft'};
    await view.checkVersion();
    await view.checkVersion();
    results.dialog = view.newVersion && probes === 1 && reloads === 0 && view.modal.answer === 'typed draft';
    view.modal = {kind: null};
    view.versionCheckedAt = performance.now() - 60001;
    await view.checkVersion();
    results.off = probes === 2 && reloads === 1;
    view.planned = false;
    view.serverChanged(next);
    results.loop = view.newVersion && reloads === 1;
    view.serverChanged({ ...original, server_id: 'new-process' });
    results.server = reloads === 2;
    return results;
  })()`);
  check('view version probe waits for a visible tab', versions.hidden === true, JSON.stringify(versions));
  check('view open dialog retains its text and delays a reload', !!versions.dialog);
  check('view version probe reloads with automatic refresh off', versions.off === true);
  check('view cached page receives one automatic reload for a server value', !!versions.loop);
  check('view a changed server id also reloads', versions.server === true);
  await loadView();
  const exports = await js(`(async () => {
    Object.assign(view.meta, {projects: {}, project_folder: 'demo', project_name: 'Demo'});
    view.layout.opts.questions = {limit: 0};
    const row = (id, project, enabled) => ({id, project, topic: 'Review', revision: 1, decision_export: {enabled}});
    let enabled = false;
    const reload = () => {
      view.panels.questions = {data: {open: [row(1, 'demo', false), row(2, 'Demo', enabled)], other: []}};
      view.refreshQuestion();
    };
    reload();
    view.modal = {kind: 'question', question: row(2, 'Demo', false), answer: 'draft'};
    window.fetch = async (url, init) => {
      if (url !== '/api/v2/questions/2/export' || init.method !== 'POST') throw Error('unexpected request');
      enabled = JSON.parse(init.body).auto === 'on';
      return new Response(JSON.stringify({ok: true, data: {decision_export: {enabled}}}));
    };
    view.refresh = () => {}; // Observe the saved state before delivering the next panel.
    const state = () => view.questionGroups().map(g => g.rows[0].decision_export.enabled).concat(view.modal.question.decision_export.enabled);
    await view.toggleDecisionExport(view.modal.question, {checked: true});
    const saved = state();
    reload();
    const refreshed = state();
    await view.toggleDecisionExport(view.questionRow(2), {checked: false});
    reload();
    return [saved, refreshed, state(), view.modal.answer];
  })()`);
  check('view export switches keep distinct stored projects across refresh',
    JSON.stringify(exports) === '[[false,true,true],[false,true,true],[false,false,false],"draft"]', JSON.stringify(exports));
  await loadView();
  const filters = await js(`(() => {
    view.meta.projects = {home: 'Home', other: 'Other'};
    view.layout.opts.tasks = {group: 'paused', project: 'home'};
    view.layout.opts.questions = {project: 'other'};
    view.panels[view.panelKey({id:'tasks'})] = {data: {open: ['paused', 'postrelease', 'open', 'paused'].map((state, id) =>
      ({id, state, project_id: id === 3 ? 'other' : 'home'}))}};
    view.panels[view.panelKey({id:'questions'})] = {data: {open: [{id: 1, project_id: 'home'}, {id: 2, project_id: 'other'}],
      other: [{id: 3, turn: 'closed', project_id: 'other', bookmarked: true}]}};
    const ids = rows => rows.map(r => r.id).join();
    const paused = ids(view.tasksShown()) === '0,1' && view.taskCounts().paused === 2 && view.tasksHiddenText().startsWith('1 of 3');
    const open = ids(view.questionsShown());
    view.layout.opts.questions.onlyBookmarks = true;
    const chips = !view.showCategory({project: 'Code', category: 'code'}) && view.showCategory({project: 'Code', category: 'test'});
    return {paused, chips, questions: open === '2' && ids(view.questionsShown()) === '3'};
  })()`);
  for (const key of ['paused', 'chips', 'questions']) check('view filtered rows ' + key, filters[key] === true, JSON.stringify(filters));
  const pinned = await js(`(() => {
    const opts = view.layout.opts.questions = {project: 'other', limit: 1};
    const item = (id, topic, extra) => ({id, topic, project_id: 'other', turn: 'author', ...extra});
    view.panels[view.panelKey({id:'questions'})] = {data: {
      open: [item(1, 'A'), item(2, 'B', {read: true, master_replied: true, bookmarked: true, reply_at: '2026-01-02T11:00:00Z'}),
             item(3, 'A', {approval: true, master_replied: true}), item(4, '', {master_replied: true, reply_at: '2026-01-02T09:00:00Z'})],
      other: [item(5, 'A', {turn: 'answered', reply_at: '2026-01-02T12:00:00+02:00'}), item(6, 'A', {turn: 'answered', project_id: 'home'}),
              item(7, 'B', {turn: 'closed'})]
    }};
    const groups = () => view.questionGroups().map(g => g.topic + ':' + g.rows.map(q => q.id).join()).join('|');
    const limited = groups(), count = view.limitText(view.questionsShown(), 'questions', 'questions');
    opts.limit = 0;
    const all = groups();
    opts.onlyBookmarks = true;
    const bookmarks = groups();
    opts.onlyBookmarks = false;
    view.showClosed = true;
    const closed = groups();
    view.showClosed = false;
    view.questionSearch = {project: view.projectChoice('questions'), items: [4, 1, 2, 5].map(id => view.questionRow(id))};
    view.showSearchResults = true;
    const search = view.limited(view.questionsShown(), 'questions').map(q => q.id).join();
    return {limited, count, all, bookmarks, closed, search};
  })()`);
  check('view pins unread replies newest first and preserves search ranking',
    pinned.limited === ':5,4|A:1' && pinned.count === 'Showing 3 of 5 questions' &&
    pinned.all === ':5,4|A:1,3|B:2' && pinned.bookmarks === 'B:2' && pinned.closed === 'B:7' &&
    pinned.search === '4,1,2,5', JSON.stringify(pinned));
  await loadView();
  const beyond = await js(`(() => {
    view.layout.opts.questions = {project: 'other'};
    const rows = Array.from({length: 40}, (_, i) => ({id: i + 1, title: i === 34 ? 'Needle row' : 'Item ' + (i + 1), topic: 'T', project_id: 'other', turn: 'author'}));
    view.panels[view.panelKey({id: 'questions'})] = {data: {open: rows, other: []}};
    const ids = qs => qs.map(q => q.id).join();
    view.questionQuery = 'needle';
    const found = ids(view.questionsMatching()) === '35' && view.questionGroups().some(g => g.rows.some(q => q.id === 35)) && view.questionRows().length === 26;
    view.questionQuery = 'item';
    const capped = view.questionsMatching().length === 25;
    view.questionQuery = '';
    const reset = ids(view.questionRows()) === ids(rows.slice(0, 25));
    view.questionSearch = {project: view.projectChoice('questions'), items: rows.slice().reverse()};
    view.showSearchResults = true;
    view.questionQuery = 'needle';
    const search = ids(view.questionsMatching()) === '35';
    view.questionQuery = '';
    return {found, capped, reset, search};
  })()`);
  check('view quick filter finds a question beyond the row limit and limits the matches', Object.values(beyond).every(Boolean), JSON.stringify(beyond));
  await loadView();
  await js(`view.modal = {kind: 'question', question: {id: 7, revision: 1}, answer: 'unsent', topic: 'old', option: 'a'}; view.saveDialog()`);
  await loadView();
  await js(`(async () => {
    view.openModal = (kind, data) => {view.modal = {kind, ...data};};
    window.fetch = async () => new Response(JSON.stringify({ok:true, data:{id:7, revision:2, topic:'new', messages:[], options:[]}}));
    await view.restoreDialog();
  })()`);
  check('view reload restores unsent text but discards stale choices', await waitFor(
    `view.modal.question?.id === 7 && view.modal.answer === 'unsent' && view.modal.topic === 'new' &&
      view.modal.option === '' && !sessionStorage.getItem(view.dialogKey())`, 3000));
  await js(`(async () => {
    let n = 0;
    window.fetch = async url => new Response(JSON.stringify({ok:true, data:url.endsWith('/output')
      ? {lines: Array.from({length: ++n}, (_, i) => 'line ' + i)} : {running: true}}));
    await view.openAgent({name:'worker', run_id:'sample'});
    view.modal.text = 'keep typing';
  })()`);
  check('view agent output grows without resetting the message draft', await waitFor(
    `view.modal.output?.lines.slice(0, 2).join() === 'line 0,line 1' && view.modal.text === 'keep typing'`, 8000));
}

try {
  // A busy machine can need far more than the usual second to start Chrome: wait up to 90 s while the Chrome process lives.
  let target;
  const running = () => chrome.exitCode === null && chrome.signalCode === null;
  for (const end = Date.now() + 90000; !target && running() && Date.now() < end;) {
    await sleep(200);
    try {
      const port = Number(readFileSync(join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]);
      if (port) target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page');
    } catch (_) {}
  }
  if (!target) throw new Error(running() ? 'Chrome did not start within 90 s' : `Chrome did not start (exited: ${chrome.exitCode ?? chrome.signalCode})`);
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise(r => ws.addEventListener('open', r));
  ws.addEventListener('message', ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
    if (m.method === 'Page.loadEventFired') loads++;
    // A native alert/confirm/prompt blocks every later evaluate: dismiss it and fail the whole run with its text.
    if (m.method === 'Page.javascriptDialogOpening') {
      console.log(`FAIL ${viewOnly ? 'view browser run' : 'browser run'} | native ${m.params.type} dialog "${m.params.message}" opened after check: ${lastCheck}`);
      ws.send(JSON.stringify({ id: ++seq, method: 'Page.handleJavaScriptDialog', params: { accept: false } }));
    }
    if (m.method === 'Runtime.exceptionThrown') errors.push('exception: ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
    if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') errors.push('console.error: ' + m.params.args.map(a => a.value ?? a.description).join(' '));
    if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error') errors.push('log: ' + m.params.entry.text + ' ' + (m.params.entry.url || ''));
  });
  for (const d of ['Page', 'Runtime', 'Log']) await send(d + '.enable');

  if (viewOnly) await checkView();
  else await checkPanels();
} catch (e) {
  console.log('FAIL ' + (viewOnly ? 'view browser run' : 'browser run') + ' | ' + e.message);
} finally {
  if (chrome.exitCode === null && chrome.signalCode === null) {
    const exited = new Promise(r => chrome.once('exit', r));
    try { ws?.send(JSON.stringify({ id: ++seq, method: 'Browser.close' })); } catch (_) {}
    await Promise.race([exited, sleep(1500)]);
    if (chrome.exitCode === null && chrome.signalCode === null) chrome.kill('SIGKILL');
    await Promise.race([exited, sleep(1500)]);
  }
  ws?.close();
  rmSync(profile, { recursive: true, force: true, maxRetries: 5 });
  process.exit(0);
}

async function checkPanels() {
  const loaded = await open(1280, 720);
  const notice = await js(`(() => { const n = document.getElementById('cdn-notice'); return n && !n.hidden ? n.textContent : ''; })()`);
  if (notice) { console.log('NOCDN ' + notice); return; }
  const defaultLayout = {
    order: await js(`Alpine.$data(document.body).PANELS.filter(p => !p.hidden).map(p => p.id)`),
    hidden: ['models', 'refusals', 'test-timings', 'locks', 'processes', 'notes'].sort(),
    heights: {questions: 'large', tasks: 'large', 'task-loop': 'large', context: 'large', providers: 'large', 'usage-recent': 'medium', 'usage-history': 'medium',
      efficiency: 'medium', 'task-groups': 'medium', sqlite: 'medium', activities: 'medium', agents: 'medium', ledger: 'medium', projects: 'medium'},
    wide: ['task-loop', 'sqlite'], ranges: ['24h', '14d'], taskGroup: 'active', recentOpen: true, taskLimit: 0, nonClosedOnly: false,
    runningOnly: true, showAll: false, onlyBookmarks: false, refreshConfigured: true, filtersClear: true,
  };
  const fresh = await readLayout();
  check('default layout: fresh panel order, widths and options', JSON.stringify(fresh) === JSON.stringify(defaultLayout), JSON.stringify(fresh));
  check('default layout: opening the page does not save preferences', await js(`(async () => {
    const {data} = await (await fetch('/api/v2/view-settings')).json();
    return !Object.keys(data).length && !localStorage.getItem(Alpine.$data(document.body).storageKey());
  })()`));
  const sizes = [[1280, 720], [390, 844]];
  for (const [w, h] of sizes) {
    const L = `${w}x${h}`;
    const ok = (w === 1280 && h === 720) ? loaded : await open(w, h);
    check(`${L}: page loads and fills the panels`, ok, ok ? '' : 'no task rows within 15 s');
    const ids = JSON.parse(await js(`JSON.stringify(Alpine.$data(document.body).PANELS.map(p => p.id))`));
    const shown = JSON.parse(await js(`JSON.stringify(${PANELS}.map(e => e.dataset.panel))`));
    const startHidden = ['models', 'refusals', 'test-timings', 'locks', 'processes', 'notes'];
    const missing = ids.filter(id => !shown.includes(id) && !id.startsWith('usage-') && !startHidden.includes(id));
    const usage = ids.filter(id => id.startsWith('usage-') && !shown.includes(id));
    check(`${L}: panels hidden by default stay out of the page`, startHidden.every(id => !shown.includes(id)) && ids.length - shown.length === startHidden.length, shown.join(','));
    check(`${L}: every panel is rendered`, missing.length === 0 && usage.length === 0, 'missing: ' + missing.concat(usage).join(',') + ' of ' + ids.join(','));
    const text = id => js(`(document.querySelector('[data-panel="${id}"]') || {}).innerText || ''`);
    check(`${L}: tasks panel shows the fixture tasks`, /Alpha open task/.test(await text('tasks')) && /Eta open task with tokens/.test(await text('tasks')), (await text('tasks')).slice(0, 80).replace(/\n/g, ' '));
    check(`${L}: questions panel shows the fixture questions`, /Ship it/.test(await text('questions')), (await text('questions')).slice(0, 80).replace(/\n/g, ' '));
    for (let i = 0; i < 60 && !/t2-beta-job/.test(await text('agents')); i++) await sleep(250);	// the statistics come in a later request
    check(`${L}: agents panel shows the fixture agents`, /t2-beta-job/.test(await text('agents')), (await text('agents')).slice(0, 80).replace(/\n/g, ' '));
    const bad = await js(`${PANELS}.filter(e => /NaN|undefined|\\[object/.test(e.innerText)).map(e => e.dataset.panel).join(',')`);
    check(`${L}: no NaN/undefined text in a panel`, bad === '', bad);
    const originalTheme = await js(`document.documentElement.dataset.bsTheme`);
    if (w === 390) await js(`document.querySelector('.menu-toggle').click()`);
    for (const theme of ['light', 'dark']) {
      const wideRaw = await js(`(() => {
        document.documentElement.dataset.bsTheme = '${theme}';
        const sticking = Array.from(document.querySelectorAll('body *')).filter(e => {
          const r = e.getBoundingClientRect();
          return r.width > 0 && r.right > window.innerWidth + 1 && !e.closest('.table-responsive, .modal, .dropdown-menu, [style*="overflow"], .panel-body');
        }).slice(0, 3).map(e => {
          const region = e.closest('[data-panel], nav, header');
          return (region?.dataset.panel || region?.getAttribute('aria-label') || '') + ' ' + e.tagName.toLowerCase() + ' ' + e.textContent.trim().slice(0, 60);
        }).join(' ; ');
        return JSON.stringify({doc: document.documentElement.scrollWidth, win: window.innerWidth, theme: document.documentElement.dataset.bsTheme, sticking});
      })()`);
      if (typeof wideRaw !== 'string') throw new Error('overflow probe failed: ' + JSON.stringify(wideRaw));
      const wide = JSON.parse(wideRaw);
      check(`${L} ${theme}: no horizontal page overflow`, wide.theme === theme && wide.doc <= wide.win && wide.sticking === '',
        `theme ${wide.theme} document ${wide.doc} window ${wide.win} ${wide.sticking}`);
      const tiles = await js(`(${panelLayout})(${w === 390 ? 1 : 2})`);
      check(`${L} ${theme}: default layout panels stack in ${w === 390 ? 'one column' : 'two columns'} without gaps`, tiles === '', tiles);
      const clipped = await js(`(${selectorLayout})()`);
      check(`${L} ${theme}: project selector layout has no clipping or overlap`, clipped === '', clipped);
      await checkPanelControls(L, theme);
      if (theme === 'light') {
        await checkSemanticSearch(L);
        await checkConsolidations(L);
        await checkTaskLoop(L);
        await checkEmbeddingModel(L);
        await checkQuestionSearch(L);
      }
      await checkDecisionExport(L, theme);
      await checkMasterModelWarning(L, theme);
      await checkReadReceipt(w, L, theme);
      await checkQuestionTitle(w, L, theme);
      await checkReplyAsks(w, L, theme);
      await checkQuestionPictures(L, theme);
      await checkCompactions(L, theme);
      await checkFastCopies(L, theme);
      await checkSaveNote(L, theme);
      await checkTokenTotals(L, theme);
      await checkLimitsDialog(L, theme);
      await checkRecurringRow(L, theme);
      await checkTaskBars(L, theme);
      await checkQuestionContinuous(w, L, theme);
      await checkQuickFilter(L, theme);
    }
    if (w === 1280) {
      await checkProjects();
      await checkHomeName();
      await checkLimitsReload();
    }
    await js(`document.documentElement.dataset.bsTheme = ${JSON.stringify(originalTheme)}`);
    check(`${L}: no script or console error`, errors.length === 0, errors.slice(0, 3).join(' ; '));
  }
  await open(1280, 720);
  const before = await js(`document.body.innerText.includes(${JSON.stringify(marker)})`);
  // open() waits for tasks. Providers arrive in the second refresh phase.
  const beforeWarning = await waitFor(`!!document.querySelector('[data-master-model-warning]')`, 15000);
  console.log('CHANGE');
  const answer = await lines.next();
  await js(`window.__noReload = true`);
  await js(`Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === 'Refresh').click()`);
  const seen = await waitFor(`document.body.innerText.includes(${JSON.stringify(marker)})`, 10000);
  const same = await js(`window.__noReload === true`);
  check('refresh shows the changed task without a reload', before === false && seen && same === true, `before ${before}, after ${seen}, same page ${same}, reply ${answer.value}`);
  const cleared = await waitFor(`!document.querySelector('[data-master-model-warning]')`, 10000);
  check('master model warning clears on refresh after a top request', beforeWarning && cleared && same === true);
  check('changed page: no script or console error', errors.length === 0, errors.slice(0, 3).join(' ; '));
  await checkLayoutReset(defaultLayout);
}

function panelLayout(columns) {
  const r = Array.from(document.querySelectorAll('#grid > [data-panel]')).filter(e => e.offsetHeight)
    .map(e => ({id: e.dataset.panel, b: e.firstElementChild.getBoundingClientRect()}));
  const bad = r.filter(x => columns === 2 && ![224, 464, 704, 944].includes(Math.round(x.b.height)))
    .map(x => x.id + ' height ' + Math.round(x.b.height));
  const lefts = new Set(r.map(p => Math.round(p.b.left) + 5));
  if (lefts.size !== columns) bad.push('columns ' + lefts.size);
  // Full-width panels belong to both columns.
  for (const x of lefts) {
    const col = r.filter(p => p.b.left < x && p.b.right > x).sort((p, q) => p.b.top - q.b.top);
    if (col[0].b.top !== r[0].b.top) bad.push(col[0].id + ' starts below the top of the grid');
    for (let i = 1; i < col.length; i++) {
      const gap = col[i].b.top - col[i - 1].b.bottom;
      if (Math.abs(gap - 16) > 1) bad.push(col[i - 1].id + ' -> ' + col[i].id + ' gap ' + Math.round(gap));
    }
  }
  return bad.join(', ');
}

async function readLayout() {
  return js(`(() => {
    const v = Alpine.$data(document.body);
    const cards = ${PANELS};
    const panel = id => document.querySelector('[data-panel="' + id + '"]');
    return {
      order: cards.map(e => e.dataset.panel),
      hidden: [...v.layout.hidden].sort(),
      heights: Object.fromEntries(cards.map(e => [e.dataset.panel, (e.className.match(/panel-(small|medium|large|extra-large)/) || [])[1]])),
      wide: cards.filter(e => e.classList.contains('panel-wide')).map(e => e.dataset.panel),
      ranges: ['usage-recent', 'usage-history'].map(id => panel(id).querySelector('[aria-label="Range"]').value),
      taskGroup: v.taskFilter(), recentOpen: panel('tasks').querySelector('.panel-body details').open, taskLimit: v.rowLimit('tasks'),
      nonClosedOnly: panel('tasks').querySelector('.task-filter [role="switch"]').checked,
      runningOnly: panel('processes').querySelector('input').checked,
      showAll: panel('providers').querySelector('input').checked, onlyBookmarks: v.opt('questions', 'onlyBookmarks', false),
      refreshConfigured: v.refreshInterval() === v.meta.refresh_seconds,
      filtersClear: Array.from(document.querySelectorAll('.project-select')).every(e => !e.value) &&
        !v.opt('tasks', 'onlyProvider', '') && v.opt('activities', 'model', 'all') === 'all' &&
        ['usage-recent', 'usage-history'].every(id => v.opt(id, 'provider', 'all') === 'all'),
    };
  })()`);
}

async function checkLayoutReset(defaultLayout) {
  const layout = {
    order: (await js(`Alpine.$data(document.body).PANELS.map(p => p.id)`)).reverse(), hidden: ['models'], refresh: 0,
    opts: {tasks: {wide: true, limit: 10, group: 'all', recentOpen: false, showRecent: false},
      'usage-history': {range: '7d'}, processes: {runningOnly: false}},
  };
  const seeded = await js(`(async () => {
    localStorage.removeItem(Alpine.$data(document.body).storageKey());
    localStorage.removeItem('smk-v2-theme');
    return (await fetch('/api/v2/view-settings', {method: 'PATCH', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({theme: 'dark', layout: ${JSON.stringify(layout)}})})).ok;
  })()`);
  const loaded = await open(1280, 720);
  const saved = await readLayout();
  check('default layout: saved order, visibility and options take precedence', seeded && loaded &&
    JSON.stringify(saved.order) === JSON.stringify(layout.order.filter(id => !layout.hidden.includes(id))) &&
    saved.wide.includes('tasks') && saved.ranges[1] === '7d' && saved.taskGroup === 'all' &&
    !saved.recentOpen && saved.nonClosedOnly && saved.taskLimit === 10 && !saved.runningOnly && !saved.refreshConfigured, JSON.stringify(saved));
  await js(`(() => {
    window.layoutBeforeReset = true;
    document.getElementById('dlg').addEventListener('shown.bs.modal', () => { window.resetReady = true; }, {once: true});
    Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === 'Panels').click();
    Array.from(document.querySelectorAll('button')).find(b => b.getAttribute('@click') === 'resetLayout()').click();
  })()`);
  const modal = await waitFor(`window.resetReady === true`, 3000);
  if (modal) await js(`document.querySelector('#dlg button[x-text="modal.okLabel"]').click()`);
  const reset = modal && await waitFor(`!window.layoutBeforeReset && !!window.Alpine &&
    Array.from(document.querySelectorAll('#grid > [data-panel]'))[0]?.dataset.panel === 'questions' &&
    !!document.querySelector('[data-panel="tasks"] .list-group-item')`, 15000);
  const restored = reset && await readLayout();
  check('default layout: Reset layout restores the fresh panel order, widths and options',
    JSON.stringify(restored) === JSON.stringify(defaultLayout), reset ? JSON.stringify(restored) :
      `confirmation shown: ${modal}; console: ${errors.slice(0, 3).join(', ')}`);
  check('default layout: reset clears saved overrides and keeps the theme', reset && await js(`(async () => {
    const {data} = await (await fetch('/api/v2/view-settings')).json();
    return Object.keys(data.layout).length === 0 && data.theme === 'dark' &&
      document.documentElement.dataset.bsTheme === 'dark';
  })()`));
  await checkHiddenDefaults(defaultLayout);
}

// Panels that start hidden: show one, a saved empty hidden list, 1280 and 390 px, both colour modes.
async function checkHiddenDefaults(defaultLayout) {
  const shownIds = () => js(`JSON.stringify(${PANELS}.map(e => e.dataset.panel).sort())`).then(JSON.parse);
  const savedHidden = () => js(`(async () => (await (await fetch('/api/v2/view-settings')).json()).data.layout?.hidden ?? null)()`);
  const start = [...defaultLayout.hidden];
  const visible = [...defaultLayout.order].sort();
  const gaps = async (w, label) => {
    for (const theme of ['light', 'dark']) {
      await js(`document.documentElement.dataset.bsTheme = '${theme}'`);
      const tiles = await js(`(${panelLayout})(${w === 390 ? 1 : 2})`);
      const overflow = await js(`document.documentElement.scrollWidth <= window.innerWidth`);
      check(`default layout ${label} ${w} px ${theme}: panels stack without gaps or overflow`, tiles === '' && overflow === true, tiles);
      if (screenshots) {	// the whole page, to look at gaps by eye
        await js(`Alpine.$data(document.body).toasts = []`);
        const shot = await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: true});
        writeFileSync(join(screenshots, `t551-${label.replace(/ /g, '-')}-${w}-${theme}.png`), Buffer.from(shot.result.data, 'base64'));
      }
    }
  };
  // Fresh: the Panels menu lists the hidden panels unchecked; showing one leaves the other five hidden.
  check('default layout: Panels menu lists every panel, the six hidden ones unchecked', await js(`(() => {
    const boxes = Array.from(document.querySelectorAll('.dropdown-menu label.dropdown-item'));
    const off = boxes.filter(l => !l.querySelector('input').checked).map(l => l.textContent.trim()).sort();
    return boxes.length === Alpine.$data(document.body).PANELS.length &&
      JSON.stringify(off) === JSON.stringify(Alpine.$data(document.body).PANELS.filter(p => p.hidden).map(p => p.title).sort());
  })()`));
  await js(`(() => { const l = Array.from(document.querySelectorAll('.dropdown-menu label.dropdown-item')).find(l => l.textContent.trim() === 'Processes'); l.querySelector('input').click(); })()`);
  const one = await waitFor(`!!document.querySelector('[data-panel="processes"]')?.offsetParent && !document.querySelector('[data-panel="processes"]').classList.contains('panel-waiting')`, 8000);
  const afterOne = await shownIds();
  const expectOne = [...visible, 'processes'].sort();
  await waitFor(`fetch('/api/v2/view-settings').then(r => r.json()).then(r => Array.isArray(r.data.layout?.hidden))`, 5000);
  const hiddenOne = await savedHidden();
  check('default layout: showing one hidden panel shows only that panel and saves the other five',
    one && JSON.stringify(afterOne) === JSON.stringify(expectOne) &&
    JSON.stringify([...(hiddenOne || [])].sort()) === JSON.stringify(start.filter(id => id !== 'processes').sort()),
    JSON.stringify([afterOne, hiddenOne]));
  await gaps(1280, 'one shown');
  await js(`document.documentElement.dataset.bsTheme = 'dark'`);
  const reloaded = await open(1280, 720);
  const afterReload = await shownIds();
  check('default layout: the shown panel stays shown after a reload', reloaded && JSON.stringify(afterReload) === JSON.stringify(expectOne), JSON.stringify(afterReload));
  // Saved empty hidden list: everything visible, even the panels that start hidden.
  const seeded = await js(`(async () => {
    localStorage.removeItem(Alpine.$data(document.body).storageKey());
    return (await fetch('/api/v2/view-settings', {method: 'PATCH', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({layout: {hidden: []}})})).ok;
  })()`);
  await open(1280, 720);
  const everything = await js(`Alpine.$data(document.body).PANELS.map(p => p.id).sort()`);
  const all = await shownIds();
  const stored = await savedHidden();
  check('default layout: a saved empty hidden list shows every panel', seeded && JSON.stringify(all) === JSON.stringify(everything) && Array.isArray(stored) && stored.length === 0, JSON.stringify(all));
  await gaps(1280, 'empty hidden list');
  await open(390, 844);
  await gaps(390, 'empty hidden list');
  // Back to the default: reset again, then the fresh default shows at 390 px.
  await js(`(async () => { localStorage.removeItem(Alpine.$data(document.body).storageKey());
    await fetch('/api/v2/view-settings', {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({layout: {}})}); })()`);
  await open(390, 844);
  const narrow = await shownIds();
  check('default layout 390 px: only the default panels are shown', JSON.stringify(narrow) === JSON.stringify(visible), JSON.stringify(narrow));
  await gaps(390, 'fresh');
}

async function checkDecisionExport(size, theme) {
  const shootRow = async (tag, expr) => {	// a clip of the row around the control, only with SMK_DASHBOARD_SCREENSHOTS
    if (!screenshots) return;
    await js(`(${expr})?.scrollIntoView({block: 'center'})`);
    await sleep(500);
    const r = await js(`(() => { const e = ${expr}; const b = (e?.closest('form') || e?.parentElement)?.getBoundingClientRect(); return b ? JSON.stringify({x: Math.max(0, b.left + scrollX - 8), y: Math.max(0, b.top + scrollY - 8), width: Math.min(innerWidth, b.width + 16), height: b.height + 16}) : null; })()`);
    if (!r) return;
    const shot = await send('Page.captureScreenshot', {format: 'png', clip: {...JSON.parse(r), scale: 1}});
    writeFileSync(join(screenshots, `export-${size}-${theme}-${tag}.png`), Buffer.from(shot.result.data, 'base64'));
  };
  const name = `${size} ${theme}: decision export`;
  const group = `[...document.querySelectorAll('[data-panel="questions"] label')].find(e => e.innerText.trim() === 'Export decisions' && e.title.includes('decisions-Q1.md'))`;
  const dialog = `document.querySelector('.modal.show #conversation-topic')?.form.querySelector('input[type="checkbox"]')`;
  const checked = (label, value) => `(${label})?.querySelector('input')?.checked === ${value}`;
  const fits = `e => { const r = e?.getBoundingClientRect(); return !!r && r.width > 0 && r.left >= 0 && r.right <= innerWidth; }`;
  const initial = await js(`(${checked(group, false)}) && (${group}).title.includes('decisions-Q1.md') && (${fits})(${group})`);
  check(name + ' group defaults off and fits', initial === true, JSON.stringify(initial));
  const sw = await js(`(${group})?.classList.contains('form-switch') && (${group})?.querySelector('input').getAttribute('role') === 'switch'`);
  check(name + ' is a switch', sw === true, JSON.stringify(sw));
  await shootRow('group-off', group);
  await js(`(${group})?.querySelector('input').click()`);
  const link = `[...document.querySelectorAll('[data-panel="questions"] a')].find(e => e.textContent.includes('Ship it'))`;
  await waitFor(`(${checked(group, true)}) && !(${group})?.querySelector('input').disabled`, 5000);
  await shootRow('group-on', group);
  if (size.startsWith('1280') && theme === 'light') {
    await open(1280, 720);
    const restored = await waitFor(checked(group, true), 5000);
    check(name + ' persists after reload', restored);
    await js(`document.documentElement.dataset.bsTheme = 'light'`);
  }
  await js(`(${link})?.click()`);
  const together = await waitFor(`(${dialog})?.checked === true && ${checked(group, true)}`, 5000);
  await shootRow('dialog-on', dialog);
  const titleAndFit = await js(`(${dialog})?.closest('label').title === (${group})?.title && (${fits})((${dialog})?.closest('label'))`);
  check(name + ' dialog shares the filename and checked state', together && titleAndFit === true);
  await js(`(${dialog})?.click()`);
  const off = await waitFor(`(${dialog})?.checked === false && ${checked(group, false)} && !(${dialog})?.disabled`, 5000);
  await shootRow('dialog-off', dialog);
  check(name + ' turning off in dialog updates the group', off);
  const closeModals = async () => {
    for (let i = 0; i < 4 && (await js(`!!document.querySelector('.modal.show, .modal-backdrop')`)); i++) {
      await js(`document.querySelector('.modal.show .btn-close')?.click()`);
      await waitFor(`!document.querySelector('.modal.show, .modal-backdrop')`, 1500);
    }
  };
  await closeModals();
  // A topic whose questions are all green has no group header: its export switch is only in the dialog.
  const green = JSON.stringify('Export green topic');
  const greenLink = `[...document.querySelectorAll('[data-panel="questions"] a.fw-bold')].find(e => e.textContent.endsWith(${green}))`;
  // Opening it at an earlier size marked it as read, which puts it back into its topic group.
  await js(`(async () => {
    const v = Alpine.$data(document.body), q = v.panels[v.panelKey({id: 'questions'})].data.other.concat(v.panels[v.panelKey({id: 'questions'})].data.open).find(q => q.title === ${green});
    if (!q?.read) return;
    await api('PATCH', '/questions/' + q.id + '/read', {read: false, revision: q.revision});
    await v.refresh();
  })()`);
  await waitFor(`(() => { const v = Alpine.$data(document.body); return v.panels[v.panelKey({id: 'questions'})].data.other.concat(v.panels[v.panelKey({id: 'questions'})].data.open).find(q => q.title === ${green})?.read !== true; })()`, 6000);
  // Asked before the click: opening marks the question as read, and its topic then has a heading.
  const noHeader = await js(`!Alpine.$data(document.body).questionGroups().some(g => g.topic === ${green})`);
  await js(`(${greenLink})?.click()`);
  const greenOpen = await waitFor(`(${dialog})?.checked === false && !(${dialog})?.disabled`, 5000);
  await js(`(${dialog})?.click()`);
  const greenOn = await waitFor(`(${dialog})?.checked === true && !(${dialog})?.disabled`, 5000);
  await js(`(${dialog})?.click()`);
  const greenOff = await waitFor(`(${dialog})?.checked === false && !(${dialog})?.disabled`, 5000);
  check(name + ' dialog switch works for an all-green topic', greenOpen && noHeader === true && greenOn && greenOff, JSON.stringify([greenOpen, noHeader, greenOn, greenOff]));
  await closeModals();
}

async function checkMasterModelWarning(size, theme) {
  const result = await js(`(() => {
    const warnings = document.querySelectorAll('[data-master-model-warning]');
    const warning = warnings[0];
    if (warnings.length !== 1 || !warning.checkVisibility()) return {count: warnings.length};
    const row = warning.closest('.list-group-item');
    const icon = warning.querySelector('[aria-hidden="true"]');
    const text = warning.querySelector('[x-text]');
    const range = document.createRange();
    range.selectNodeContents(text);
    const box = warning.getBoundingClientRect();
    const lines = Array.from(range.getClientRects());
    const fits = lines.length > 0 && lines.every(r => r.left >= box.left && r.right <= box.right && r.top >= box.top && r.bottom <= box.bottom);
    return {count: warnings.length, master: row.querySelector('.bg-purple-lt')?.textContent,
      icon: icon?.textContent.trim(), alert: warning.classList.contains('alert-warning'), text: text.textContent,
      fits: fits && box.left >= 0 && box.right <= innerWidth};
  })()`);
  const ok = result.count === 1 && result.master === 'Master' && result.icon && result.alert && result.fits &&
    result.text.includes('claude-sonnet-5-5 (mid tier)') && result.text.includes('opus or fable') && result.text.includes('/model');
  check(`${size} ${theme}: master model warning fits on the master provider row`, !!ok, JSON.stringify(result));
  if (ok && screenshots) {
    await js(`(async () => {
      document.querySelector('[data-panel="providers"]').scrollIntoView({block: 'start', behavior: 'instant'});
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    })()`);
    const inView = await js(`(() => {
      const warning = document.querySelector('[data-master-model-warning]');
      const r = warning.getBoundingClientRect();
      return r.top >= 0 && r.bottom <= innerHeight && warning.contains(document.elementFromPoint(r.left + 15, r.top + 8));
    })()`);
    if (!inView) throw new Error('Providers warning is outside the screenshot viewport');
    const shot = await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false});
    writeFileSync(join(screenshots, `t499-providers-${size}-${theme}.png`), Buffer.from(shot.result.data, 'base64'));
  }
}

async function shoot(name) {
  if (!screenshots) return;
  await js(`Alpine.$data(document.body).toasts = []`);
  await sleep(200);
  const shot = await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false});
  writeFileSync(join(screenshots, name + '.png'), Buffer.from(shot.result.data, 'base64'));
}

async function checkPanelControls(size, theme) {
  const toggle = `document.querySelector('.task-filter [role="switch"]')`;
  const recent = `document.querySelector('[data-panel="tasks"] .panel-body details')`;
  const visible = `!${toggle}.checked && ${recent}.offsetHeight > 0`;
  const shown = await waitFor(visible, 3000);
  await js(`${toggle}.scrollIntoView({block: 'center', behavior: 'instant'}); ${toggle}.click()`);
  const hidden = await waitFor(`${toggle}.checked && !${recent}.offsetHeight && Alpine.$data(document.body).opt('tasks', 'showRecent') === false`, 3000);
  await shoot(`tasks-filter-${size}-${theme}`);
  await js(`${toggle}.click()`);
  const restored = await waitFor(visible, 3000);
  check(`${size} ${theme}: tasks panel switch hides and restores completed tasks`, shown && hidden && restored, JSON.stringify({shown, hidden, restored}));
  const aligned = await js(`(() => {
    const star = document.querySelector('[data-panel="questions"] .question-bookmark');
    star.scrollIntoView({block: 'center', behavior: 'instant'});
    const box = star.getBoundingClientRect(), action = star.nextElementSibling.firstElementChild.getBoundingClientRect();
    const hits = (x, y) => document.elementFromPoint(box.left + x, box.top + y) === star;
    return box.width >= 44 && hits(1, 43) && hits(43, 43) && box.right <= action.left &&
      Math.abs(box.top + box.height / 2 - action.top - action.height / 2) < 1;
  })()`);
  check(`${size} ${theme}: questions panel bookmark target fits beside the action`, aligned === true, JSON.stringify(aligned));
  await shoot(`questions-bookmark-${size}-${theme}`);
}

// "Viewing B · Saving to A" beside Add task / Ask master: only when the project filter and the target differ.
async function checkSaveNote(size, theme) {
  const D = `Alpine.$data(document.body)`;
  const note = `(document.querySelector('.modal.show .modal-footer .me-auto') || {}).offsetParent ? document.querySelector('.modal.show .modal-footer .me-auto').textContent.trim() : ''`;
  async function modal(open) {
    await js(`${D}.${open}`);
    await waitFor(`!!document.querySelector('.modal.show .modal-footer')`, 4000);
    await sleep(400);
  }
  async function pick(panel, filter, target, field) {
    await js(`${D}.setOpt('${panel}', 'project', '${filter}')`);
    await js(`${D}.${field} = '${target}'`);
    await sleep(150);
    return js(note);
  }
  await js(`${D}.setOpt('tasks', 'project', ''); ${D}.setOpt('questions', 'project', '')`);
  await modal(`openTaskForm()`);
  check(`${size} ${theme}: save note task form shows nothing without a filter`, await js(note) === '');
  check(`${size} ${theme}: save note task form shows nothing for the same project`, await pick('tasks', 'other', 'other', 'modal.form.project') === '');
  check(`${size} ${theme}: save note task form shows nothing for an unassigned target`, await pick('tasks', 'other', '(master decides)', 'modal.form.project') === '');
  const text = await pick('tasks', 'other', 'home', 'modal.form.project');
  check(`${size} ${theme}: save note task form names both projects`, /^Viewing other · Saving to .+/.test(text) && !/Saving to other/.test(text), text);
  const fits = await js(`(() => {
    const e = document.querySelector('.modal.show .modal-footer .me-auto'), m = document.querySelector('.modal.show .modal-content').getBoundingClientRect(), r = e.getBoundingClientRect();
    const b = Array.from(document.querySelectorAll('.modal.show .modal-footer button')).map(x => x.getBoundingClientRect());
    return r.left >= m.left && r.right <= m.right && innerWidth >= document.documentElement.scrollWidth && b.every(x => x.right <= m.right + 1 && x.left >= m.left - 1)
      && b.every(x => x.bottom <= innerHeight) && e.scrollWidth <= e.clientWidth + 1;
  })()`);
  check(`${size} ${theme}: save note task form fits beside the buttons`, fits === true, String(fits));
  await shoot(`t544-save-note-task-${size}-${theme}`);
  const typed = await js(`${D}.modal.form.title = 'Typed draft'; ${D}.setOpt('tasks', 'project', 'home'); ${D}.modal.form.title`);
  check(`${size} ${theme}: save note keeps the typed draft and target`, typed === 'Typed draft' && await js(`${D}.modal.form.project`) === 'home');
  await js(`${D}.closeModal()`);
  await sleep(500);
  await modal(`openModal('addQuestion', { answer: '', project: 'home', topic: '' })`);
  await js(`${D}.setOpt('questions', 'project', 'other')`);
  await sleep(150);
  const q = await js(note);
  check(`${size} ${theme}: save note question form names both projects`, /^Viewing other · Saving to .+/.test(q), q);
  await shoot(`t544-save-note-question-${size}-${theme}`);
  check(`${size} ${theme}: save note question form shows nothing for the same project`, await pick('questions', 'home', 'home', 'modal.project') === '');
  await js(`${D}.closeModal()`);
  await sleep(500);
  await js(`${D}.setOpt('tasks', 'project', ''); ${D}.setOpt('questions', 'project', '')`);
}

// Provider "Limits" dialog: low-reserve fields below Instructions, saved values, plain text, low mark, fit.
function limitsConst() {
  const d = `Alpine.$data(document.body)`;
  return { text: 'only: art <b>bold</b> "quoted" & \'single\'', d, provider: `(${d}.providerRows().find(p => p.id === 'claude') || ${d}.providerRows()[0])` };
}
async function limitsApi(method, path, body) {
  return js(`fetch('/api/v2${path}', {method: '${method}', headers: {'Content-Type': 'application/json'}, body: ${JSON.stringify(JSON.stringify(body || {}))}}).then(r => r.ok)`);
}
async function limitsPrepare(quota) {
  const id = await js(`${limitsConst().provider}.id`);
  await limitsApi('PATCH', '/settings', { provider_rules: { [id]: { low_below_pct: null, low_instructions: '' } } });
  if (quota === null) await limitsApi('DELETE', `/providers/${id}/quota`);
  else await limitsApi('PUT', `/providers/${id}/quota`, { remaining_pct: quota, window: await js(`${limitsConst().d}.meta.quota_windows[0]`) });
  await js(`${limitsConst().d}.refresh()`);
  await sleep(600);
  return id;
}
async function limitsOpen() {
  await js(`${limitsConst().d}.openRules(${limitsConst().provider})`);
  await waitFor(`!!document.querySelector('.modal.show textarea')`, 4000);
  await sleep(500);
}
async function limitsClose() {
  await js(`${limitsConst().d}.closeModal()`);
  await sleep(500);
}
async function limitsType(label, value) {
  return js(`(() => {
    const group = Array.from(document.querySelectorAll('.modal.show label.form-label')).find(l => l.textContent.trim() === ${JSON.stringify(label)}).parentElement;
    const el = group.querySelector('input, textarea');
    el.value = ${JSON.stringify(value)};
    el.dispatchEvent(new Event('input', { bubbles: true }));
    return el.value;
  })()`);
}
async function checkLimitsDialog(size, theme) {
  const id = await limitsPrepare(8);
  await limitsOpen();
  const m = `document.querySelector('.modal.show')`;
  check(`${size} ${theme}: limits dialog opens from the Limits button`, await js(`!!Array.from(document.querySelectorAll('[data-panel="providers"] button')).find(b => b.textContent.trim() === 'Limits') && ${m}.querySelector('.modal-title').textContent.startsWith('Provider limits')`));
  const order = await js(`(() => {
    const top = t => { const l = Array.from(${m}.querySelectorAll('label.form-label')).find(x => x.textContent.trim() === t); return l ? l.getBoundingClientRect().top + ${m}.querySelector('.modal-body').scrollTop : null; };
    const instr = top('Instructions'), low = top('Low below (%)'), text = top('Low-reserve instructions');
    return {instr, low, text, ok: instr !== null && low !== null && text !== null && low > instr && text > instr};
  })()`);
  check(`${size} ${theme}: limits dialog shows both low-reserve fields below Instructions`, order.ok === true, JSON.stringify(order));
  const cache = await js(`(async () => {
    const d = ${limitsConst().d}, out = {rows: ['master', 'agent'].map(role => !!${m}.querySelector('#cache-' + role)?.checkVisibility()), button: []};
    const i = d.modal.limits.findIndex(r => r.role === 'agent'), kept = d.modal.limits[i].cache;
    for (const [offered, recommended, in_use] of [[true, null, null], [true, '1h', '1h'], [true, '1h', null], [false, '5m', null]]) {
      d.modal.limits[i].cache = {offered, recommended, in_use, chosen: null, reason: '', note: ''};
      await d.$nextTick();
      await new Promise(r => setTimeout(r, 200));	// x-show shows an element a frame later
      out.button.push(!!${m}.querySelector('[aria-label="Apply the recommended ' + d.modal.limits[i].label + ' cache lifetime"]')?.checkVisibility());
    }
    d.modal.limits[i].cache = kept;
    return out;
  })()`);
  check(`${size} ${theme}: limits dialog shows the cache lifetime of master and sub-agents`, cache.rows.every(Boolean), JSON.stringify(cache));
  check(`${size} ${theme}: limits cache lifetime has an Apply button only for another recommended value`, cache.button.join() === 'false,false,true,false', JSON.stringify(cache));
  await limitsType('Low below (%)', '10');
  const typed = await limitsType('Low-reserve instructions', limitsConst().text);
  check(`${size} ${theme}: limits dialog keeps typed special characters as text`, typed === limitsConst().text, typed);
  await js(`${m}.querySelector('.modal-footer .btn-primary').click()`);
  await waitFor(`!document.querySelector('.modal.show')`, 5000);
  const saved = await waitFor(`${limitsConst().provider}.low_below_pct === 10 && /low now/.test(${limitsConst().provider}.low_now || '')`, 6000);
  check(`${size} ${theme}: limits saved values reach the provider row data`, saved && await js(`${limitsConst().provider}.low_instructions`) === limitsConst().text, saved ? '' : JSON.stringify(await js(`(({low_below_pct, low_now, low_instructions}) => ({low_below_pct, low_now, low_instructions}))(${limitsConst().provider})`)));
  await limitsOpen();
  const again = await js(`(() => {
    const field = t => Array.from(${m}.querySelectorAll('label.form-label')).find(x => x.textContent.trim() === t).parentElement.querySelector('input, textarea');
    return { pct: field('Low below (%)').value, text: field('Low-reserve instructions').value, bold: ${m}.querySelectorAll('b').length };
  })()`);
  check(`${size} ${theme}: limits dialog shows the saved values again`, again.pct === '10' && again.text === limitsConst().text && again.bold === 0, JSON.stringify(again));
  check(`${size} ${theme}: limits text with markup is plain text on the provider row`, await js(`!document.querySelector('[data-panel="providers"] b')`));
  const mark = await js(`(() => {
    const e = Array.from(${m}.querySelectorAll('.text-danger')).find(x => /low now/.test(x.textContent));
    if (!e) return null;
    const r = e.getBoundingClientRect(), c = ${m}.querySelector('.modal-content').getBoundingClientRect(), field = e.parentElement.getBoundingClientRect();
    return { text: e.textContent.trim(), visible: e.checkVisibility(), inside: r.left >= c.left && r.right <= c.right && r.right <= field.right + 1 };
  })()`);
  check(`${size} ${theme}: limits low mark shows for a provider below its value`, !!mark && mark.visible && mark.inside && /^low now: 8 % left$/.test(mark.text), JSON.stringify(mark));
  const fit = await js(`(() => {
    const c = ${m}.querySelector('.modal-content').getBoundingClientRect(), bad = [];
    Array.from(${m}.querySelectorAll('.modal-body *')).forEach(e => {
      if (!e.checkVisibility()) return;
      const r = e.getBoundingClientRect();
      if (r.width && (r.left < c.left - 1 || r.right > c.right + 1)) bad.push('outside ' + e.tagName + ' ' + e.textContent.trim().slice(0, 30));
      if (/^(LABEL|BUTTON|H6|SPAN)$/.test(e.tagName) && e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).display !== 'inline') bad.push('cut ' + e.tagName + ' ' + e.textContent.trim().slice(0, 30));
    });
    ['Low below (%)', 'Low-reserve instructions'].forEach(t => { const l = Array.from(${m}.querySelectorAll('label.form-label')).find(x => x.textContent.trim() === t); const f = l.parentElement.querySelector('input, textarea'); if (f.scrollWidth > f.clientWidth + 1 && f.tagName === 'INPUT') bad.push('field ' + t); });
    const foot = Array.from(${m}.querySelectorAll('.modal-footer button')).map(b => b.getBoundingClientRect());
    foot.forEach(b => { if (b.right > c.right + 1 || b.left < c.left - 1) bad.push('footer button outside'); });
    if (document.documentElement.scrollWidth > innerWidth) bad.push('page overflow');
    return bad.join('; ');
  })()`);
  check(`${size} ${theme}: limits dialog has no overflow or cut labels`, fit === '', fit);
  // the low fields and their help line in view for the screenshot
  await js(`(async () => { const m = ${m}; const t = Array.from(m.querySelectorAll('label.form-label')).find(x => x.textContent.trim() === 'Low-reserve instructions'); t.scrollIntoView({block: 'center', behavior: 'instant'}); m.querySelector('.modal-body').scrollTop = m.querySelector('.modal-body').scrollHeight; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); })()`);
  await shoot(`t548-limits-${size}-${theme}`);
  await js(`${m}.scrollTo && ${m}.scrollTo(0, 0); ${m}.querySelector('.modal-body').scrollTop = 0`);
  await sleep(200);
  await shoot(`t548-limits-top-${size}-${theme}`);
  await limitsClose();
  await limitsPrepare(null);
  await js(`${limitsConst().d}.refresh()`);
  await sleep(400);
  check(`${size} ${theme}: limits dialog is clean again without values`, await js(`${limitsConst().provider}.low_below_pct == null && !${limitsConst().provider}.low_now && !!${limitsConst().d}.providerRows().length`), id);
}

// Recurring tasks row of the Task Loop panel (T549): shown when configured, inside the panel, nothing cut, readable in both themes.
async function checkRecurringRow(size, theme) {
  const row = await js(`(() => {
    const panel = document.querySelector('[data-panel="task-loop"]');
    const el = panel && Array.from(panel.querySelectorAll('div')).find(e => e.children.length === 0 && /^Recurring kit-enhancements: /.test(e.textContent));
    if (!el) return null;
    const r = el.getBoundingClientRect(), c = panel.getBoundingClientRect();
    return {text: el.textContent, visible: el.offsetParent !== null && r.width > 0, inside: r.left >= c.left - 1 && r.right <= c.right + 1, cut: el.scrollWidth > el.clientWidth + 1,
      wrapped: r.height > 40, color: getComputedStyle(el).color, bg: getComputedStyle(panel).backgroundColor};
  })()`);
  check(`${size} ${theme}: recurring row shows on/off and the next run`, !!row && row.visible && /: on( · T\d+ open)?( · next [\d-]+ [\d:]+| · next now)?$/.test(row.text), JSON.stringify(row));
  check(`${size} ${theme}: recurring row fits the panel (no overflow, no cut text)`, !!row && row.inside && !row.cut, JSON.stringify(row));
  await js(`document.querySelector('[data-panel="task-loop"]').scrollIntoView({block: 'start', behavior: 'instant'})`);
  await sleep(300);
  await shoot(`t549-recurring-${size}-${theme}`);
}

// The saved low-reserve values survive a real page reload.
async function checkLimitsReload() {
  await limitsPrepare(8);
  await limitsOpen();
  await limitsType('Low below (%)', '12');
  await limitsType('Low-reserve instructions', limitsConst().text);
  await js(`document.querySelector('.modal.show .modal-footer .btn-primary').click()`);
  await waitFor(`!document.querySelector('.modal.show')`, 5000);
  await sleep(500);
  const ready = await open(1280, 720);
  await waitFor(`${limitsConst().d}.providerRows().length > 0`, 8000);
  await limitsOpen();
  const v = await js(`(() => {
    const field = t => Array.from(document.querySelectorAll('.modal.show label.form-label')).find(x => x.textContent.trim() === t).parentElement.querySelector('input, textarea');
    return [field('Low below (%)').value, field('Low-reserve instructions').value];
  })()`);
  check('limits values are still shown after a page reload', ready && v[0] === '12' && v[1] === limitsConst().text, JSON.stringify(v));
  await limitsClose();
  await limitsPrepare(null);
}

// Token totals line under the task-group table: measured, estimated, unassigned, duplicates dropped.
async function checkTokenTotals(size, theme) {
  const sel = `document.querySelector('[data-panel="task-groups"]')`;
  const found = await waitFor(`!!${sel} && /measured/.test(${sel}.innerText)`, 8000);
  check(`${size} ${theme}: token totals line shows measured and estimated`, found && await js(`/measured .+ estimated .+ unassigned/.test(${sel}.innerText)`), found ? '' : 'no totals line');
  if (!found) return;
  const fit = await js(`(() => {
    const body = ${sel}.querySelector('.panel-body'), card = ${sel}.getBoundingClientRect();
    const lines = Array.from(body.querySelectorAll('div[title]')).filter(e => /measured/.test(e.textContent));
    return lines.length > 0 && lines.every(e => { const r = e.getBoundingClientRect(); return r.right <= card.right + 1 && e.scrollWidth <= e.clientWidth + 1; });
  })()`);
  check(`${size} ${theme}: token totals line has no overflow`, fit === true, String(fit));
  const edge = await js(`(() => {
    const first = ${sel}.querySelector('tbody td'), line = Array.from(${sel}.querySelectorAll('div[title]')).find(e => /measured/.test(e.textContent)).parentElement;
    const cell = first.getBoundingClientRect().left + parseFloat(getComputedStyle(first).paddingLeft);
    const text = line.getBoundingClientRect().left + parseFloat(getComputedStyle(line).paddingLeft);
    return {cell, text, below: parseFloat(getComputedStyle(line).paddingBottom)};
  })()`);
  check(`${size} ${theme}: token totals line starts at the table text edge`, Math.abs(edge.cell - edge.text) <= 1, JSON.stringify(edge));
  check(`${size} ${theme}: token totals line keeps room below`, edge.below >= 8, JSON.stringify(edge));
  await js(`(async () => { const b = ${sel}.querySelector('.panel-body'); b.scrollTop = b.scrollHeight; const line = Array.from(b.querySelectorAll('div[title]')).find(e => /measured/.test(e.textContent)); line.scrollIntoView({block: 'center', behavior: 'instant'}); await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); })()`);
  await shoot(`t544-token-totals-${size}-${theme}`);
}

// A running task needs a verified worker for clock-derived progress. An idle task has no bar.
async function checkTaskBars(size, theme) {
  const name = `${size} ${theme}: task progress bar`;
  await js(`(() => { const a = Alpine.$data(document.body); a.setOpt?.('tasks', 'limit', 100); a.setOpt?.('tasks', 'hidePaused', false); })()`);
  const rowOf = (title) => `[...document.querySelectorAll('[data-panel="tasks"] .list-group-item')].find(e => e.querySelector('a.fw-bold')?.textContent.endsWith(${JSON.stringify(title)}))`;
  const probe = async (title) => js(`(() => {
    const row = ${rowOf(title)}; if (!row) return null;
    const bar = row.querySelector('.task-progress'), fill = row.querySelector('.progress-bar');
    const box = bar && bar.getBoundingClientRect(), card = row.getBoundingClientRect();
    return {shown: !!bar && bar.offsetWidth > 0 && bar.offsetHeight > 0, text: bar ? bar.innerText.trim() : '', cls: fill ? fill.className : '',
      width: fill ? fill.style.width : '', title: bar ? bar.title : '', fits: !box || box.width === 0 || (box.right <= card.right + 1 && box.left >= card.left - 1)};
  })()`);
  await waitFor(`!!(${rowOf('Bar started')})`, 8000);
  const want = {
    'Bar started': (r) => r.shown && /^0%|^[0-9]+%/.test(r.text) && /est\. from similar tasks/.test(r.text) && /blue/.test(r.cls),
    'Bar review': (r) => r.shown && /purple/.test(r.cls) && /similar/.test(r.text),
    'Bar paused': (r) => r.shown && /similar/.test(r.text),
    'Bar blocked': (r) => r.shown && /similar/.test(r.text),
    'Bar typed': (r) => r.shown && /from the time estimate/.test(r.text) && !/similar/.test(r.text),
    'Bar over': (r) => r.shown && /over the estimate/.test(r.text) && parseInt(r.width) <= 99,
    'Bar unverified': (r) => r.shown && r.text === 'No verified progress · no verified worker' && r.width === '0%',
    'Bar idle': (r) => !r.shown,
  };
  for (const [title, test] of Object.entries(want)) {
    const r = await probe(title);
    check(`${name}: ${title}`, r !== null && test(r) && r.fits, JSON.stringify(r));
  }
  await js(`${rowOf('Bar started')}?.scrollIntoView({block: 'center', behavior: 'instant'})`);
  await shoot(`t555-task-bars-${size}-${theme}`);
}

async function keyPress(k) {
  for (const type of ['keyDown', 'keyUp']) await send('Input.dispatchKeyEvent', { type, key: k, code: k, windowsVirtualKeyCode: k === 'Enter' ? 13 : 27, text: k === 'Enter' ? '\r' : undefined });
}

async function checkFastCopies(size, theme) {
  const name = `${size} ${theme}: fast copies label`;
  const label = `document.querySelector('[data-panel="context"] .fast-copies')`;
  const found = await waitFor(`!!${label} && ${label}.offsetWidth > 0`, 8000);
  check(name + ' is shown next to the compaction count', found && await js(`/^Fast copies: (on|off|unknown)$/.test(${label}.textContent.trim())`), found ? await js(`${label}.textContent`) : 'missing');
  if (!found) return;
  const info = await js(`(() => {
    const l = ${label}, r = l.getBoundingClientRect(), panel = l.closest('.panel-body').getBoundingClientRect();
    const peer = Array.from(l.parentElement.querySelectorAll('.badge')).find(b => b !== l && b.offsetWidth > 0);
    return { tip: l.title, focusable: l.tabIndex === 0, fits: r.left >= panel.left - 1 && r.right <= Math.min(panel.right, innerWidth) + 1 && document.documentElement.scrollWidth <= innerWidth,
      sameSize: !peer || getComputedStyle(peer).fontSize === getComputedStyle(l).fontSize, aria: l.getAttribute('aria-label') };
  })()`);
  check(name + ' has the copy-on-write tooltip, takes the focus, matches its neighbour and fits the panel',
    /copy-on-write/.test(info.tip) && /Needs APFS/.test(info.tip) && info.focusable && info.fits && info.sameSize && /^Fast copies: /.test(info.aria), JSON.stringify(info));
  for (const state of [{ state: 'on', reason: '' }, { state: 'off', reason: 'the copies folder is on another volume, so agents get full copies.' }, { state: 'unknown', reason: '' }]) {
    const out = await js(`(async () => {
      const ctx = Alpine.$data(document.querySelector('[data-panel="context"]')).panels.context.data.context;
      ctx.fast_copies = ${JSON.stringify(state)};
      await Alpine.nextTick();	// the render of this value; no panel poll can answer within this task
      const l = ${label}, r = l.getBoundingClientRect();
      return { text: l.textContent.trim(), tip: l.title, fits: r.right <= innerWidth + 1 && document.documentElement.scrollWidth <= innerWidth };
    })()`);
    const want = 'Fast copies: ' + state.state;
    check(`${name} ${state.state}: text, reason in the tooltip, no overflow`,
      out && out.text === want && out.fits && (state.state !== 'off' || out.tip.includes('Off: ' + state.reason)), JSON.stringify(out));
    if (process.env.SMK_FAST_SHOTS && state.state !== 'unknown') {
      const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
      writeFileSync(join(process.env.SMK_FAST_SHOTS, `fast-copies-${size}-${theme}-${state.state}.png`), Buffer.from(shot.result.data, 'base64'));
    }
  }
}

async function checkCompactions(size, theme) {
  const name = `${size} ${theme}: compaction history`;
  const button = `document.querySelector('[data-panel="context"] button[aria-label$="show history"]:not([aria-label*=" of "])')`;
  const found = await waitFor(`!!${button} && ${button}.offsetWidth > 0`, 8000);
  check(name + ' button replaces the count where a history exists', found && await js(`${button}.getAttribute('aria-label') === '61 compactions, show history'`));
  if (!found) return;
  await js(`${button}.focus()`);
  await keyPress('Enter');
  const shown = await waitFor(`!!document.querySelector('#dlg.show .modal-title')?.textContent.startsWith('Compactions') && !!document.querySelector('#dlg.show tbody tr')`, 6000);
  await waitFor(`document.getElementById('dlg').contains(document.activeElement)`, 3000);	// the fade-in has ended
  await sleep(400);
  const info = shown ? await js(`(() => {
    const dlg = document.querySelector('#dlg.show'), table = dlg.querySelector('.table-responsive'), box = dlg.querySelector('.modal-dialog').getBoundingClientRect();
    const canvas = dlg.querySelector('#chart-compactions canvas');
    return { rows: dlg.querySelectorAll('tbody tr').length, head: dlg.querySelector('[role=status]').textContent, first: dlg.querySelector('tbody tr').innerText,
      scrolls: table.scrollHeight > table.clientHeight, fits: box.left >= 0 && box.right <= innerWidth + 1 && document.documentElement.scrollWidth <= innerWidth,
      chart: !!canvas && canvas.width > 0, named: dlg.getAttribute('aria-label') };
  })()`) : {};
  check(name + ' opens with Enter: headline, chart, newest-first table that scrolls inside the dialog',
    shown && info.rows === 61 && /^61 compactions · average .* → .* tokens dropped in total/.test(info.head) && info.scrolls && info.fits && info.chart && /^Compactions/.test(info.named),
    JSON.stringify(info));
  const groups = shown ? await js(`Array.from(document.querySelectorAll('#dlg.show section[data-kind]'), (s) => s.querySelector('h6').textContent + ' = ' + s.querySelectorAll('tbody tr').length)`) : [];
  check(name + ' lists auto, self, manual and unknown apart, each with its count',
    JSON.stringify(groups) === JSON.stringify(['Auto-compaction · 40 = 40', 'Self-compaction · 10 = 10', 'Manual · 10 = 10', 'Unknown · 1 = 1']), JSON.stringify(groups));
  const cells = shown ? await js(`JSON.stringify(Array.from(document.querySelectorAll('#dlg.show section[data-kind]'), (s) => [s.dataset.kind,
    s.querySelector('thead th:nth-child(6)').style.display !== 'none', s.querySelector('tbody tr td:nth-child(6)').style.display !== 'none',
    s.querySelector('h6 + div').style.display !== 'none']))`) : '';
  check(name + ' shows the trigger only for unknown entries and no empty-list text beside rows',
    cells === JSON.stringify([['auto', false, false, false], ['self', false, false, false], ['manual', false, false, false], ['unknown', true, true, false]]), cells);
  const made = shown ? await js(`(() => {
    const groups = Alpine.$data(document.querySelector('#dlg.show section[data-kind]')).compactionGroups;
    const run = (kinds, entries) => groups({ summary: { kinds: kinds }, entries: entries })
      .map((g) => [g.title, g.empty, g.entries.map((e) => e.n)]);
    return JSON.stringify([run({ auto: 5, self: 0, manual: 2, unknown: 0 }, [{ kind: 'auto', n: 1 }, { kind: 'auto', n: 2 }]),
      run({ auto: 0, self: 0, manual: 0, unknown: 3 }, [{ kind: 'unknown', n: 3 }])]);
  })()`) : '';
  const older = 'Older than the entries listed.';
  check(name + ' groups a truncated list with the counts of all entries, and unknown only when there is one',
    made === JSON.stringify([[['Auto-compaction · 5', older, [1, 2]], ['Self-compaction · 0', 'None.', []], ['Manual · 2', older, []]],
      [['Auto-compaction · 0', 'None.', []], ['Self-compaction · 0', 'None.', []], ['Manual · 0', 'None.', []], ['Unknown · 3', older, [3]]]]), made);
  if (process.env.SMK_COMPACTION_SHOTS && shown) {
    await js(`(() => { const d = document.getElementById('dlg'); d.style.transition = 'none'; d.style.opacity = '1';
      d.querySelector('.modal-dialog').style.transition = 'none'; d.querySelector('.modal-dialog').style.transform = 'none';
      document.querySelector('.smk-toasts').style.display = 'none'; })()`);
    await sleep(300);
    const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    writeFileSync(join(process.env.SMK_COMPACTION_SHOTS, `t540-compactions-${size}-${theme}.png`), Buffer.from(shot.result.data, 'base64'));
  }
  await keyPress('Escape');
  const closed = await waitFor(`!document.querySelector('#dlg.show')`, 3000);
  const focused = closed && await waitFor(`document.activeElement === ${button}`, 3000);
  check(name + ' closes with Escape and returns the focus to the button', closed && focused,
    `closed ${closed} focus on ${closed ? await js(`document.activeElement.outerHTML.slice(0, 80)`) : ''}`);
}

async function checkTaskLoop(size) {
  const result = await js(`(async () => {
    const view = Alpine.$data(document.body), original = window.fetch;
    const panel = document.querySelector('[data-panel="task-loop"]');
    if (!panel || !panel.offsetWidth) return 'missing Task Loop panel';
    const get = selector => panel.querySelector(selector);
    const changed = (selector, value) => {
      const el = get(selector);
      el.value = value;
      el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', {bubbles:true}));
    };
    let rows = [
      {id:'task_review', kind:'reminder', source:'plugin: task_progress', text:'Review open tasks', enabled:true, seconds:3600, timing:'Every'},
      {id:'task:sync', kind:'task', source:'user', title:'Daily sync', text:'Sync <b>tasks</b>', enabled:false, seconds:86400, min_seconds:300, timing:'Every'},
      {id:'task:odd', kind:'task', source:'user', title:'Odd', text:'Odd', enabled:true, seconds:3601, min_seconds:300, timing:'Every'},
      {id:'stalled', kind:'special', source:'plugin: task_progress', text:'Stalled tasks', enabled:true, seconds:0.25, timing:'After inactivity of'},
      {id:'doc_consolidation', kind:'special', source:'system', text:'Suggest similar documents', enabled:true, seconds:null, timing:'Daily'},
      {id:'plugin:sample:remind', kind:'special', source:'plugin: sample', text:'Remind', enabled:true, seconds:1, timing:'Minimum interval'},
      {id:'ready', kind:'special', source:'plugin: task_progress', text:'Ready tasks', enabled:true, seconds:1800, timing:'Repeat every'},
      {id:'unhandled_answer', kind:'special', source:'plugin: task_progress', text:'Unhandled answers', enabled:true, seconds:90, timing:'After'},
      {id:'task:review', kind:'special', source:'system', title:'Question review', text:'Question review', enabled:true, seconds:3601, min_seconds:300, timing:'Every'}
    ];
    let writes = 0;
    window.fetch = async (url, init) => {
      if (url !== '/api/v2/task-loop/nudges') return original(url, init);
      if (init.method === 'PATCH') {
        if (!writes++) return new Response(JSON.stringify({ok:false,error:{message:'Try again'}}), {status:400});
        const {changes, deleted} = JSON.parse(init.body), old = rows;
        rows = old.filter(r => !deleted.includes(r.id)).map(r => ({...r, ...changes.find(c => c.id === r.id)})).concat(changes.filter(c => !old.some(r => r.id === c.id)));
      }
      return new Response(JSON.stringify({ok:true, data:{rows}}));
    };
    try {
      view.loop.rows = view.loop.saved = null;
      view.loop.edits = {};
      await view.loadLoop();
      // The page shows the sections after a timer, not with nextTick; a timed refresh may also supersede that read.
      for (let t = 0; t < 200 && !rows.every(row => get('[data-nudge="' + row.id + '"] [data-nudge-source]')?.offsetWidth); t++) await new Promise(resolve => setTimeout(resolve, 25));
      const body = get('.panel-body');
      if (view.loopDirty() || !get('button[type=submit]').disabled) return 'panel state';
      for (const row of rows) {
        const label = get('[data-nudge="' + row.id + '"] [data-nudge-source]');
        if (!label?.offsetWidth || label.textContent !== row.source) return 'missing source ' + row.id;
      }
      if (body.scrollWidth > body.clientWidth || body.querySelector('b')) return 'overflow or rendered markup';
      if (body.querySelectorAll('[data-nudge] > input[type=checkbox]').length !== 9 || get('[data-nudges=special] button') ||
          get('[data-nudges=special] textarea') || get('[data-nudge=doc_consolidation] input[type=number]')) return 'controls';
      get('[data-nudge=task_review] button').click();
      get('[data-nudges=reminder] > button').click();
      await Alpine.nextTick();
      if (get('[data-nudges=reminder] [data-nudge-source]').textContent !== 'user') return 'new reminder source';
      changed('[data-nudges=reminder] textarea', 'Follow up');
      changed('[data-nudges=reminder] select', '60');
      changed('[data-nudges=reminder] input[type=number]', '45');
      get('[data-nudge=doc_consolidation] input').click();
      get('[data-nudges=task] input[type=checkbox]').click();
      // [row, unit to choose or null, number to type or null, number shown, explanation shown]; '*' marks the chosen unit.
      const units = id => [...get('[data-nudge="' + id + '"] select').options].map(o => o.textContent + (o.selected ? '*' : '')).join();
      const short = 'Too short: a scheduled task needs 5 minutes or more between runs.', plugin = 'plugin:sample:remind';
      if (units('task:sync') !== 'minutes,hours*' || units('task:odd') !== 'minutes*,hours' || units(plugin) !== 'seconds*,minutes,hours' ||
          units('ready') !== 'seconds,minutes*,hours' || units('unhandled_answer') !== 'seconds*,minutes,hours' || units('task:review') !== 'minutes*,hours') return 'units';
      if (get('[data-nudge="task:sync"] [data-nudge-error]').getAttribute('role') !== 'alert') return 'explanation is not announced';
      for (const [id, unit, typed, shown, why] of [
        ['task:sync', null, null, '24', ''], ['task:sync', 60, null, '1440', ''], ['task:sync', null, '4', '4', short],
        ['task:sync', 3600, null, '0.0667', short], ['task:sync', 60, '', '', 'Enter a number.'], ['task:sync', 3600, null, '', 'Enter a number.'],
        ['task:sync', null, '1.5', '1.5', ''], ['task:sync', 60, null, '90', ''], ['task:sync', null, '5', '5', ''],
        ['task:sync', 3600, null, '0.0833', ''], ['task:sync', 60, null, '5', ''], ['task:sync', null, '4.98', '4.98', short],
        ['task:sync', null, '7', '7', ''], ['task:sync', 3600, null, '0.1167', ''], ['task:sync', 60, null, '7', ''],
        ['task:sync', 3600, '0.1667', '0.1667', ''], ['task:sync', 60, null, '10', ''],
        ['task:review', null, null, '60.0167', ''], ['task:review', null, '4', '4', short], ['task:review', null, '10', '10', ''],
        ['ready', null, null, '30', ''], ['ready', null, '1.51', '1.51', ''], ['ready', null, '0', '0', 'Too short: use 1 second or more.'], ['ready', null, '30', '30', ''], ['unhandled_answer', null, null, '90', ''],
        ['task:odd', null, null, '60.0167', ''], ['task:odd', 3600, null, '1.0003', ''],
        ['stalled', null, null, '0.25', ''], ['stalled', 60, null, '0.0042', ''], ['stalled', 1, null, '0.25', ''],
        ['stalled', null, '1', '1', ''], ['stalled', null, '0.5', '0.5', 'Too short: use 1 second or more.'], ['stalled', null, '0.25', '0.25', ''],
        [plugin, null, '1.5', '1.5', 'Use whole seconds.'], [plugin, null, '0', '0', 'Too short: use 1 second or more.'], [plugin, null, '1', '1', '']]) {
        const row = '[data-nudge="' + id + '"] ', field = get(row + 'input[type=number]'), note = get(row + '[data-nudge-error]');
        if (unit) changed(row + 'select', String(unit));
        await Alpine.nextTick();
        if (typed !== null) changed(row + 'input[type=number]', typed);
        let got;
        for (let t = 0; t < 40; t++) {	// the explanation appears after a timer of the page
          await new Promise(resolve => setTimeout(resolve, 25));
          got = JSON.stringify([field.value, note.offsetWidth ? note.textContent : '', field.validationMessage, body.scrollWidth > body.clientWidth]);
          if (got === JSON.stringify([shown, why, why, false])) break;
        }
        if (got !== JSON.stringify([shown, why, why, false])) return 'interval ' + JSON.stringify([id, unit, typed, got]);
      }
      if (get('[data-nudge=doc_consolidation] [data-nudge-error]').offsetWidth) return 'explanation without a number';
      await Alpine.nextTick();
      if (!view.loopDirty() || !get('form').checkValidity()) return 'edit state';
      get('button[type=submit]').click();
      while (view.busy) await new Promise(resolve => setTimeout(resolve, 25));
      if (get('[data-loop-error]').textContent !== 'Reminders and notices not saved: Try again' || !view.loopDirty()) return 'lost edit';
      get('button[type=submit]').click();
      while (view.busy) await new Promise(resolve => setTimeout(resolve, 25));
      if (view.loopDirty()) return 'still unsaved';
      const added = rows.find(r => r.id.startsWith('custom_'));
      if (writes !== 2 || rows.length !== 9 || rows.some(r => 'amount' in r || 'unit' in r) || !added || added.seconds !== 2700 || added.text !== 'Follow up' ||
          !['task:sync 600', 'task:odd 3601', 'stalled 0.25', 'plugin:sample:remind 1', 'task:review 600', 'ready 1800', 'unhandled_answer 90'].every(want => rows.some(r => r.id + ' ' + r.seconds === want)) ||
          !rows.find(r => r.id === 'task:sync').enabled || rows.find(r => r.id === 'doc_consolidation').enabled) return JSON.stringify(rows);
      return '';
    } finally { window.fetch = original; view.loop.rows = view.loop.saved = null; view.loadLoop(); }
  })()`);
  check(size + ': Task Loop panel protected rows, edits, schedules and retry', result === '', JSON.stringify(result));
}
async function checkConsolidations(size) {
  const result = await js(`(async () => {
    const view = Alpine.$data(document.body), original = window.fetch;
    const link = document.querySelector('#consolidation-history'), dlg = document.querySelector('#dlg');
    if (!link) return 'missing history link';
    const entry = {task: 19, ts: '2026-01-02 03:04', master: 'Reviewer', kept: 'guide.md',
      sources: ['intro.md', 'docs/' + 'a'.repeat(120) + '.md'], result: 'Merged <b>examples</b>'};
    const path = '/api/v2/sqlite/consolidations' + view.projectParam('sqlite', true);
    let requests = 0;
    window.fetch = async (url, init) => {
      if (url !== path || init.method !== 'GET') return original(url, init);
      return new Response(JSON.stringify({ok:true, data:{entries: requests++ ? [entry] : []}}));
    };
    try {
      for (const populated of [false, true]) {
        const shown = new Promise(resolve => dlg.addEventListener('shown.bs.modal', resolve, {once:true}));
        link.click();
        await shown;
        await Alpine.nextTick();
        const body = dlg.querySelector('.modal-body');
        if (dlg.getAttribute('aria-label') !== 'Consolidation history') return 'dialog name';
        if (body.scrollWidth > body.clientWidth || body.querySelector('b')) return 'overflow or rendered markup';
        const expected = populated ? ['T19', entry.ts, entry.master, entry.kept, ...entry.sources, entry.result] : ['No document consolidations'];
        if (!expected.every(value => body.innerText.includes(value))) return body.innerText || 'empty';
        const hidden = new Promise(resolve => dlg.addEventListener('hidden.bs.modal', resolve, {once:true}));
        dlg.querySelector('.btn-close').click();
        await hidden;
      }
      return requests === 2 ? '' : 'request count ' + requests;
    } finally { window.fetch = original; }
  })()`);
  check(size + ': consolidation history loads on demand and renders empty and populated records safely', result === '', result);
}
async function checkSemanticSearch(size) {
  const name = size + ': question search and docs semantic switches';
  await waitFor("!!document.querySelector('#semantic-questions') && !!Alpine.$data(document.body).d('providers')", 6000);
  const result = await js(`(async () => {
    const view = Alpine.$data(document.body), ask = view.askConfirm;
    const docs = document.querySelector('#semantic-docs'), questions = document.querySelector('#semantic-questions');
    if (!docs || docs.checked || !questions?.checked) return 'defaults';
    let prompt;
    view.askConfirm = (title, body) => { prompt = body; };
    try {
      for (const [box, d, q, expected] of [
        [docs, true, true, 're-embed Questions and docs in'],
        [questions, true, false, 're-embed docs in'],
        [docs, false, false, 'No re-embedding'],
        [questions, false, true, 're-embed Questions in']
      ]) {
        box.click();
        while (view.busy) await new Promise(resolve => setTimeout(resolve, 25));
        await view.refresh();
        await Alpine.nextTick();
        const panel = view.d('sqlite');
        if (panel.semantic_docs !== d || panel.semantic_questions !== q ||
            docs.checked !== d || questions.checked !== q) return box.id + ' refresh';
        if (!!document.querySelector('[data-question-search] button') !== (d || q)) return 'setup ' + d + q;
        view.confirmEmbeddingModel({label:'Ollama', embed_model_setting:'ollama_embed_model'}, 'test-model');
        if (!prompt?.includes(expected)) return prompt || 'no prompt';
      }
      return true;
    } finally {
      view.askConfirm = ask;
    }
  })()`);
  check(name, result === true, JSON.stringify(result));
}

async function checkEmbeddingModel(size) {
  await waitFor("!!Alpine.$data(document.body).d('providers')", 6000);
  const result = await js(`(async () => {
    const view = Alpine.$data(document.body), save = view.settings, opts = view.layout.opts.providers;
    const settings = view.d('providers').settings, original = settings.ollama_embed_model;
    const dialog = document.querySelector('#dlg'), writes = [];
    view.layout.opts.providers = { ...opts, showAll: true };
    view.settings = async body => { writes.push(body.ollama_embed_model); return body; };
    await Alpine.nextTick();
    const field = document.querySelector('#ollama-embed-model');
    const submit = async value => {
      field.value = value;
      field.dispatchEvent(new Event('input', { bubbles: true }));
      await Alpine.nextTick();
      field.form.requestSubmit();
      await Alpine.nextTick();
    };
    const event = name => new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(name)), 3000);
      dialog.addEventListener(name, () => { clearTimeout(timer); resolve(); }, { once: true });
    });
    const respond = async (model, confirm, expected) => {
      const shown = event('shown.bs.modal');
      await submit(model);
      await shown;
      const body = dialog.querySelector('.modal-body');
      const ok = expected.every(text => body.textContent.includes(text)) && !body.querySelector('b') &&
        body.scrollWidth <= body.clientWidth + 1;
      const hidden = event('hidden.bs.modal');
      const button = dialog.querySelector(confirm ? '.modal-footer .btn-primary' : '.modal-footer [data-bs-dismiss]');
      button.click();
      if (confirm) button.click();
      await hidden;
      await Alpine.nextTick();
      return ok;
    };
    try {
      if (!field || !original) return 'no model field';
      await submit(' ' + original + ' ');
      if (writes.length || view.modal.kind) return 'unchanged model';
      if (!await respond('<b>draft</b>', false, [original, '<b>draft</b>']) || writes.length ||
          settings.ollama_embed_model !== original) return 'cancel';
      if (!await respond(' next-model ', true, [original, 'next-model', 're-embed Questions in', 'cached']) ||
          field.value !== 'next-model' || writes.join() !== 'next-model') return 'confirm';
      if (!await respond('', true, ['next-model', 'keyword search only']) || field.value !== '' ||
          writes.length !== 2 || writes[1] !== '') return 'disable';
      return true;
    } finally {
      view.settings = save;
      settings.ollama_embed_model = original;
      view.layout.opts.providers = opts;
    }
  })()`);
  check(size + ': question search model confirmation, cancel, single save and disable', result === true, JSON.stringify(result));
}

async function checkQuestionSearch(size) {
  const name = size + ': question search';
  await waitFor("!!document.querySelector('[data-question-search] button')", 6000);
  const setup = await js(`(async () => {
    const view = Alpine.$data(document.body), original = view.act;
    const state = view.d('sqlite').question_search, button = () => document.querySelector('[data-question-search] button');
    const initial = state.needs_setup;
    let sent = 0;
    const fold = document.querySelector('[data-sqlite-maintenance]');
    try {
      await Alpine.nextTick();
      if (initial && !fold.querySelector('summary').innerText.includes('setup needed')) return 'summary';
      fold.open = true;
      if (button()?.innerText !== 'Ask Master for installation') return false;
      view.act = async (method, path, body) => {
        if (method === 'POST' && path === '/sqlite/ask-master' && body.server_id === view.meta.server_id) sent++;
        return {};
      };
      button().click();
      await Alpine.nextTick();
      button().click();
      if (sent !== 1 || !button().disabled || button().innerText !== 'Request sent') return false;
      state.needs_setup = false;
      await Alpine.nextTick();
      return !button() && !fold.querySelector('summary').innerText.includes('setup needed');
    } finally { view.act = original; state.needs_setup = initial; fold.open = false; }
  })()`);
  check(name + ' offers setup only when needed and posts once', setup === true, JSON.stringify(setup));
  const panel = 'document.querySelector(\'[data-panel="questions"]\')';
  const searchButton = `[...(${panel}).querySelectorAll('button')].find(b => b.textContent.trim() === 'Search')`;
  const toggle = `[...(${panel}).querySelectorAll('label')].find(l => l.textContent.trim() === 'Last search').querySelector('input')`;
  const titleRows = root => `[...(${root}).querySelectorAll('.list-group-item a.fw-bold')].map(a => a.textContent.trim())`;
  const dialog = "document.querySelector('#dlg.show')";
  const normal = await js(titleRows(panel));
  await js(`${searchButton}.click()`);
  const opened = await waitFor(`!!${dialog}?.querySelector('#question-search-query')`, 4000);
  check(name + ' opens the search dialog', opened);
  if (!opened) return;
  const fits = await js(`(() => {
    const body = ${dialog}.querySelector('.modal-body');
    const bounds = body.getBoundingClientRect();
    return body.scrollWidth <= body.clientWidth + 1 && [...body.querySelectorAll('textarea, button')].every(el => {
      const r = el.getBoundingClientRect();
      return r.left >= bounds.left && r.right <= bounds.right + 1 && r.width > 0;
    });
  })()`);
  check(name + ' dialog layout fits', fits);
  const query = 'Ship yes';
  await js(`(() => {
    const field = document.getElementById('question-search-query');
    field.value = ${JSON.stringify(query)};
    field.dispatchEvent(new Event('input', {bubbles:true}));
  })()`);
  await waitFor(`!document.getElementById('question-search-query').form.querySelector('button').disabled`, 2000);
  await js(`document.getElementById('question-search-query').form.querySelector('button').click()`);
  const ready = await waitFor(`${titleRows(dialog + ".querySelector('.modal-body')")}.some(t => t.startsWith('Q3 '))`, 6000);
  const ranked = ready ? await js(titleRows(dialog)) : [];
  check(name + ' ranks matches and includes closed questions', ready && ranked[0]?.startsWith('Q1 ') && ranked.some(t => t.startsWith('Q3 ')),
    ready ? JSON.stringify(ranked) : await js(`JSON.stringify(Alpine.$data(document.body).modal)`));
  await js(`${dialog}.querySelector('.btn-close').click()`);
  await waitFor(`!${dialog}`, 4000);
  const inPanel = await waitFor(`${toggle}.checked && JSON.stringify(${titleRows(panel)}) === ${JSON.stringify(JSON.stringify(ranked))}`, 4000);
  check(name + ' displays the same ranked list in the panel', inPanel);
  await js(`${toggle}.click()`);
  const restored = await waitFor(`JSON.stringify(${titleRows(panel)}) === ${JSON.stringify(JSON.stringify(normal))}`, 4000);
  check(name + ' restores the normal list with its original priority', restored);
  await js(`${toggle}.click()`);
  const cached = await waitFor(`JSON.stringify(${titleRows(panel)}) === ${JSON.stringify(JSON.stringify(ranked))}`, 4000);
  check(name + ' toggles back to the last ranked results', cached);
  const unchanged = await js(`(async () => {
    const view = Alpine.$data(document.body), original = window.fetch;
    let searches = 0;
    window.fetch = (path, init) => {
      if (String(path).includes('/questions/search?')) searches++;
      return original(path, init);
    };
    try {
      await view.refresh();
      return searches === 0 && view.inQuestionSearch() && JSON.stringify(${titleRows(panel)}) === ${JSON.stringify(JSON.stringify(ranked))};
    } finally { window.fetch = original; }
  })()`);
  check(name + ' refresh keeps results without another search', unchanged);
  const selector = `(${panel}).querySelector('.project-select')`;
  const scoped = await js(`(() => {
    const select = ${selector}, other = [...select.options].find(o => o.value && o.value !== select.value);
    if (!other) return false;
    select.value = other.value;
    select.dispatchEvent(new Event('change', {bubbles:true}));
    return true;
  })()`);
  const hidden = scoped && await waitFor(`${toggle}.disabled && !${toggle}.checked`, 4000);
  check(name + ' previous results are restricted to the searched project scope', hidden);
  await js(`(() => { const select = ${selector}; select.value = ''; select.dispatchEvent(new Event('change', {bubbles:true})); })()`);
  await waitFor(`${toggle}.checked && JSON.stringify(${titleRows(panel)}) === ${JSON.stringify(JSON.stringify(ranked))}`, 4000);
  if (cached && ranked.length) {
    await js(`(${panel}).querySelector('.list-group-item a.fw-bold').click()`);
    const detail = await waitFor(`Alpine.$data(document.body).modal.kind === 'question' && Alpine.$data(document.body).modal.question.id === 1`, 5000);
    check(name + ' opens the matched conversation', detail);
    if (detail) {
      await js(`${dialog}.querySelector('.btn-close').click()`);
      await waitFor(`!${dialog}`, 4000);
    }
  }
  await js(`if (${toggle}.checked) ${toggle}.click()`);
}

async function checkReadReceipt(width, size, theme) {
  const name = `${size} ${theme}: read receipt`;
  const panel = 'document.querySelector(\'[data-panel="questions"]\')';
  const title = JSON.stringify(`Reply for ${width} ${theme}`);
  const row = `[...${panel}.querySelectorAll('.list-group-item')].find(e => e.querySelector('a.fw-bold')?.textContent.endsWith(${title}))`;
  const action = `(${row})?.querySelector('button[aria-label^="Mark as"]')`;
  const state = `(${row})?.querySelector('.question-state button')`;
  const first = `(${row})?.parentElement === ${panel}.querySelector('.list-group')`;
  const counts = `JSON.stringify((({answers, questions, needs}) => [answers, questions, needs])(Alpine.$data(document.body).overview()))`;
  const [answers, open, needs] = JSON.parse(await js(counts));
  const tab = `Number(document.title.match(/^\\((\\d+)\\)/)?.[1] || 0)`;
  const started = await js(`(() => {
    const state = ${state};
    if (!state?.classList.contains('btn-success') || state.innerText !== 'Answered' || !(${first})) return false;
    ${panel}.scrollIntoView({block: 'start'});
    state.scrollIntoView({block: 'nearest'});
    state.focus();
    return true;
  })()`);
  if (started) await key('Tab', 9);
  const nameOK = started && await js(`document.activeElement === ${action} && /^Mark as Read for Q\\d+$/.test((${action}).ariaLabel)`);
  check(name + ' row is reachable by Tab and has a question-specific name', nameOK);
  if (!nameOK) return;
  await key('Enter', 13);
  const marked = await waitFor(`(${action})?.textContent === 'Mark as Unread' &&
    (${state})?.classList.contains('btn-primary') && (${state})?.innerText === 'Answered' && !(${first}) &&
    ${counts} === '${JSON.stringify([answers - 1, open, needs - 1])}' && ${tab} === ${needs - 1}`, 6000);
  check(name + ' Enter moves the read reply to its topic group and clears its counts', marked,
    marked ? '' : await js(`JSON.stringify({text: (${action})?.textContent, first: ${first}, counts: ${counts},
      expected: [${answers - 1}, ${open}, ${needs - 1}], tab: ${tab}, state: (${state})?.className})`));
  if (!marked) return;
  const rowFits = await js(`(() => {
    const button = ${action}, bounds = (${row}).getBoundingClientRect(), r = button.getBoundingClientRect();
    return r.left >= bounds.left && r.right <= Math.min(bounds.right, innerWidth) &&
      r.top >= bounds.top && r.bottom <= bounds.bottom && button.scrollWidth <= button.clientWidth + 1;
  })()`);
  check(name + ' row action fits within the row', rowFits);
  if (readScreenshots && width === 1280 && theme === 'light') await readScreenshot('questions-panel', action);

  await js(`(() => {
    window.readDialogShown = false;
    document.querySelector('#dlg').addEventListener('shown.bs.modal', () => { window.readDialogShown = true; }, {once: true});
    (${state}).click();
  })()`);
  const dialog = `document.querySelector('#dlg.show .modal-header')`;
  const control = `[...(${dialog}?.querySelectorAll('button') || [])].find(b => b.innerText.startsWith('Mark as '))`;
  const shown = await waitFor(`window.readDialogShown === true && (${dialog})?.innerText.includes('Answered') && (${control})?.innerText === 'Mark as Unread' &&
    !!document.querySelector('#dlg.show textarea[aria-label="Message"]')?.offsetWidth`, 5000);
  const dialogFits = shown && await js(`(() => {
    const button = ${control}, h = (${dialog}).getBoundingClientRect(), r = button.getBoundingClientRect();
    return r.left >= Math.max(0, h.left) && r.right <= Math.min(innerWidth, h.right) &&
      r.top >= h.top && r.bottom <= h.bottom && button.scrollWidth <= button.clientWidth + 1;
  })()`);
  check(name + ' dialog opens read with a follow-up field and visible action', dialogFits);
  if (shown) {
    await js(`(${control}).focus()`);
    const keyState = await js(`({busy: Alpine.$data(document.body).busy, read: Alpine.$data(document.body).modal.question?.read})`);
    // The page holds the answer of this read write until the check releases it: meanwhile the control shows it is unavailable,
    // keeps the focus and a second Space sends nothing.
    await js(`(() => {
      const real = window.fetch;
      window.readWrites = 0;
      window.readHeld = new Promise(resolve => { window.releaseRead = resolve; });
      window.fetch = (url, init) => {
        if (init?.method !== 'PATCH' || !/\\/read$/.test(String(url))) return real(url, init);
        window.readWrites++;
        return real(url, init).then(async r => { await window.readHeld; return r; });
      };
      window.realFetch = real;
    })()`);
    await key(' ', 32, 'Space');
    const pending = await waitFor(`Alpine.$data(document.body).busy && window.readWrites === 1`, 3000);
    const looks = await js(`(() => { const b = ${control}; return {focused: document.activeElement === b, aria: b?.getAttribute('aria-disabled'), opacity: b && Number(getComputedStyle(b).opacity)}; })()`);
    if (pending) await key(' ', 32, 'Space');
    const writes = await js(`window.readWrites`);
    await js(`window.fetch = window.realFetch; window.releaseRead()`);
    check(name + ' a running read write shows the control unavailable, keeps its focus and ignores a second Space',
      pending && looks.focused && looks.aria === 'true' && looks.opacity < 1 && writes === 1, JSON.stringify({pending, ...looks, writes}));
    await waitFor(`!Alpine.$data(document.body).busy`, 30000);	// a slow write on a loaded machine: the page's own end of the request
    const undone = await waitFor(`(${control})?.innerText === 'Mark as Read' && document.activeElement === (${control}) &&
      (${state})?.classList.contains('btn-success') && (${state})?.innerText === 'Answered' && (${first}) && ${counts} === '${JSON.stringify([answers, open, needs])}'`, 6000);
    check(name + ' Space marks unread in the dialog and restores row and counts', undone,
      undone ? '' : await js(`JSON.stringify({atKey: ${JSON.stringify(keyState)}, text: (${control})?.innerText, focused: document.activeElement === (${control}),
        focus: document.activeElement?.id || document.activeElement?.innerText?.slice(0, 30) || document.activeElement?.tagName,
        row: (${state})?.className, first: ${first}, counts: ${counts}, expected: [${answers}, ${open}, ${needs}],
        busy: Alpine.$data(document.body).busy, hiding: Alpine.$data(document.body).hiding, kind: Alpine.$data(document.body).modal.kind,
        dialog: Alpine.$data(document.body).modal.question?.id, read: Alpine.$data(document.body).modal.question?.read, error: Alpine.$data(document.body).modal.error})`));
    if (undone && readScreenshots && width === 1280 && theme === 'light') await readScreenshot('question-dialog', control);
  }
  await js(`document.querySelector('#dlg.show .btn-close')?.click()`);
  await waitFor(`!Alpine.$data(document.body).modal.kind`, 4000);
}

async function checkQuestionContinuous(width, size, theme) {
  const name = `${size} ${theme}: question continuous`;
  const app = 'Alpine.$data(document.body)', text = `Continuous for ${width} ${theme}`;
  const panel = 'document.querySelector(\'[data-panel="questions"]\')';
  const row = `[...${panel}.querySelectorAll('.list-group-item')].find(e => e.querySelector('a.fw-bold')?.textContent.endsWith(${JSON.stringify(text)}))`;
  const box = `document.querySelector('#dlg.show .modal-header input[type="checkbox"]')`;
  const closeButton = `[...document.querySelectorAll('#dlg.show .modal-footer button')].find(b => b.textContent.trim() === 'Close question')`;
  const shot = async (label) => {
    if (!continuousScreenshots) return;
    const data = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    writeFileSync(join(continuousScreenshots, `continuous-${label}-${size}-${theme}.png`), Buffer.from(data.result.data, 'base64'));
  };
  const fits = (part) => `(() => {
    const dlg = document.querySelector('#dlg.show .modal-content'), area = dlg.querySelector(${JSON.stringify(part)}), bounds = dlg.getBoundingClientRect();
    return [...area.querySelectorAll('label, input, button, .modal-title')].filter(e => e.offsetWidth).every(e => {
      const r = e.getBoundingClientRect();
      return r.left >= bounds.left - 1 && r.right <= bounds.right + 1 && r.right <= innerWidth + 1;
    }) && area.scrollWidth <= area.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth;
  })()`;
  const api = (n) => `fetch('/api/v2/questions/${n}').then(r => r.json()).then(r => [r.data.continuous, r.data.revision, r.data.turn])`;
  // Ask master closes the dialog; a click while it still fades in would be lost, so wait until it is shown.
  await js(`window.addShown = false; document.querySelector('#dlg').addEventListener('shown.bs.modal', () => { window.addShown = true; }, {once: true})`);
  await js(`[...${panel}.querySelectorAll('button')].find(b => b.textContent.trim() === '+ Add question').click()`);
  const form = await waitFor(`window.addShown === true && !!document.querySelector('#dlg.show #question-continuous')?.offsetWidth`, 4000);
  check(name + ' new-question form offers Continuous', form);
  if (!form) return;
  await js(`(() => { const t = document.querySelector('#question-text'); t.value = ${JSON.stringify(text)}; t.dispatchEvent(new Event('input', {bubbles: true})); document.querySelector('#question-continuous').click(); })()`);
  check(name + ' form fits the dialog', await js(fits('.modal-body')));
  await shot('form');
  await js(`[...document.querySelectorAll('#dlg.show .modal-footer button')].find(b => b.textContent.trim() === 'Ask master').click()`);
  const listed = await waitFor(`!${app}.modal.kind && !!(${row})?.querySelector('.badge.bg-azure-lt')?.offsetWidth`, 8000);
  check(name + ' the new question shows the continuous marker in the list', listed);
  if (!listed) return;
  check(name + ' marker fits the row', await js(`(() => {
    const r = (${row}).getBoundingClientRect(), b = (${row}).querySelector('.badge.bg-azure-lt').getBoundingClientRect();
    return b.left >= r.left - 1 && b.right <= Math.min(r.right, innerWidth) + 1;
  })()`));
  const id = await js(`Number((${row}).querySelector('a.fw-bold').textContent.match(/^Q(\\d+)/)[1])`);
  await js(`${app}.openQuestion(${id})`);
  const ticked = await waitFor(`(${box})?.checked === true && !(${box}).disabled && !(${closeButton})?.offsetWidth`, 6000);
  check(name + ' dialog shows Continuous ticked and no Close question button', ticked,
    ticked ? '' : JSON.stringify(await js(`[${app}.modal.question?.continuous, ${app}.modal.question?.can_set_continuous, !!(${box}), (${box})?.checked, !!(${closeButton})?.offsetWidth]`)));
  if (!ticked) return;
  check(name + ' header fits the dialog', await js(fits('.modal-header')));
  await shot('dialog');
  const [, before] = await js(api(id));
  await js(`(${box}).click()`);
  const badge = `(${row})?.querySelector('.badge.bg-azure-lt')`;
  const cleared = await waitFor(`(${box})?.checked === false && !(${badge})?.offsetWidth`, 6000);
  const after = await js(api(id));
  check(name + ' unticking saves at once and drops the list marker', cleared && after[0] === false && after[1] === before + 1, JSON.stringify([before, after]));
  await js(`(${box}).click()`);
  const again = await waitFor(`(${box})?.checked === true && !!(${badge})?.offsetWidth`, 6000);
  check(name + ' ticking again saves at once', again && (await js(api(id)))[0] === true);
  await js(`(${box}).click()`);	// leave the fixture question unflagged for the next size
  check(name + ' flag cleared at the end', await waitFor(`(${box})?.checked === false`, 6000) && (await js(api(id)))[0] === false);
  await js(`document.querySelector('#dlg.show .btn-close')?.click()`);
  await waitFor(`!${app}.modal.kind`, 4000);
}

// Quick filter of the Tasks and Questions lists: one matcher, page only (no request), refresh keeps the field, hidden rows keep their state.
// A function, not a const: the checks run before this part of the script is reached.
function quickRules() { return [
  ['Heal', ['healing wave'], true], ['HEAL', ['Healing wave'], true], ['wave', ['Healing wave'], true], ['ave', ['Healing wave'], false],
  ['threat table', ['Threat table rows'], true], ['threattable', ['Threat table rows'], true], ['tablerows', ['Threat table rows'], true], ['T hreat', ['Threat'], true],
  ['x, wave', ['Healing wave'], true], ['x,y', ['Healing wave'], false], [', ,', ['Healing wave'], true], ['', ['Healing wave'], true], ['  ', [], true], ['x', [null, ''], false],
  ['*ling*', ['Healing wave'], true], ['*ling', ['Healing wave'], false], ['heal*', ['Healing wave'], true], ['wave*', ['Healing wave'], false],
  ['h?aling*', ['Healing wave'], true], ['h?ling*', ['Healing wave'], false], ['healingwav?', ['Healing wave'], true], ['?', ['ab'], false],
  ['v1.2', ['Release v1.2'], true], ['v1x2', ['Release v1.2'], false], ['*1.2', ['Release v1.2'], true], ['*1x2', ['Release v1.2'], false],
  ['(draft)', ['Plan (draft)'], true], ['draft', ['Plan (draft)'], true], ['*(draft)', ['Plan (draft)'], true], ['*(dr', ['Plan (draft)'], false],
  ['[x]', ['Box [x] done'], true], ['*[x]*', ['Box [x] done'], true], ['*[a-z]*', ['Box [x] done'], false],
  ['c++', ['Use c++ here'], true], ['*c++*', ['Use c++ here'], true], ['*c+*', ['Use ccc'], false], ['^use', ['Use it'], false], ['*a|b*', ['a'], false], ['a\\b', ['a\\b'], true],
  ['661', ['Q661', 661], true], ['q661', ['Q661', 661], true], ['66', ['Q661', 661], true], ['61', ['Q661', 661], false], ['T1307', ['T1307', 1307], true], ['1307', ['T1307', 1307], true],
  ['Q661, *heal*', ['Q12', 12, 'Healing'], true], ['zó', ['Gęś zółta'], true], ['ółta', ['Gęś zółta'], false],
]; }
async function checkQuickFilter(size, theme) {
  const name = `${size} ${theme}: quick filter`, app = 'Alpine.$data(document.body)';
  if (size.startsWith('1280') && theme === 'light') {
    const rules = quickRules();
    const wrong = await js(`JSON.stringify(${JSON.stringify(rules)}.filter(([text, fields, want]) => quickFilter(text)(fields) !== want))`);
    check(`quick filter rule table (${rules.length} rules)`, wrong === '[]', wrong);
  }
  const type = async (field, text) => { await js(`(${field}).focus(); (${field}).select()`); await send('Input.insertText', { text }); };
  // Counts fetch calls while typing; the timed refresh is stopped meanwhile so only the field can cause one.
  const quiet = async (fn) => {
    await js(`clearTimeout(${app}.timer); window.__quickFetches = 0; window.__quickFetch = window.fetch; window.fetch = (...a) => { window.__quickFetches++; return window.__quickFetch(...a); }`);
    try { await fn(); await sleep(300); return await js(`window.__quickFetches`); } finally { await js(`window.fetch = window.__quickFetch; ${app}.schedule()`); }
  };
  // A dialog left open by an earlier check would take the focus and the keys.
  await js(`${app}.modal.kind && ${app}.closeModal()`);
  await waitFor(`!${app}.modal.kind`, 4000);
  for (const panel of ['tasks', 'questions']) {
    const root = `document.querySelector('[data-panel="${panel}"]')`, field = `${root}.querySelector('.quick-filter input')`;
    const rows = `[...${root}.querySelectorAll('.list-group-item a.fw-bold')].filter(a => a.offsetParent !== null).map(a => a.textContent.trim().split(' ')[0])`;
    const label = `${name} ${panel}`;
    const present = await js(`!!(${field}) && /Filter/.test((${field}).placeholder) && /\\*/.test((${field}).getAttribute('aria-label')) && /,|Commas/.test((${field}).title)`);
    check(label + ' field with placeholder, aria-label and title', present);
    if (!present) continue;
    const all = await js(rows), title = await js(`${root}.querySelector('.card-title').textContent`);
    const target = all.find(r => /^[QT]\d+$/.test(r)), other = all.find(r => r !== target && r[0] === target?.[0]);
    if (!target) { check(label + ' finds a row', false, JSON.stringify(all)); continue; }
    // The page's own list of matching rows, then the drawn rows must be exactly those and include both typed numbers.
    const model = panel === 'tasks' ? `${app}.limited(${app}.tasksShown(), 'tasks').map(t => 'T' + t.id)` : `${app}.questionsMatching().map(q => 'Q' + q.id)`;
    const same = `JSON.stringify([...(${rows})].sort()) === JSON.stringify([...(${model})].sort())`;
    const fetches = await quiet(() => type(field, target + (other ? ', ' + other.toLowerCase() : '')));
    const narrowed = await waitFor(`${same} && (${rows}).includes(${JSON.stringify(target)})${other ? ` && (${rows}).includes(${JSON.stringify(other)})` : ''}`, 3000);
    const shown = await js(rows);
    check(label + ' narrows the list while typing, commas = any term', narrowed && (shown.length < all.length || all.length <= 2), JSON.stringify([shown, all]));
    check(label + ' typing sends no request', fetches === 0, String(fetches));
    if (panel === 'questions') {
      check(label + ' keeps the count in the list head', await js(`${root}.querySelector('.card-title').textContent`) === title);
      check(label + ' hides empty topic groups', await js(`[...${root}.querySelectorAll('.list-group')].filter(g => g.offsetParent !== null).every(g => [...g.querySelectorAll('a.fw-bold')].some(a => a.offsetParent !== null))`));
    }
    await js(`${root}.scrollIntoView({block: 'start', behavior: 'instant'})`);
    await shoot(`quick-filter-${panel}-${size}-${theme}`);
    const typed = await js(`(${field}).value`);
    await js(`(${field}).setSelectionRange(2, 2); window.__quickPage = true`);
    await js(`${app}.refresh()`);
    await sleep(500);
    const kept = await js(`document.activeElement === (${field}) && (${field}).value === ${JSON.stringify(typed)} && (${field}).selectionStart === 2 && window.__quickPage === true`);
    check(label + ' a data reload keeps focus, caret, text and the narrowed list', kept && JSON.stringify(await js(rows)) === JSON.stringify(shown), JSON.stringify(await js(`[document.activeElement?.tagName, document.activeElement?.textContent.trim().slice(0, 40), ${app}.modal.kind, (${field}).value, (${field}).selectionStart]`)));
    await key('Enter', 13);
    await sleep(200);
    check(label + ' Enter stays in the field and opens nothing', await js(`!${app}.modal.kind && document.activeElement === (${field}) && (${field}).value === ${JSON.stringify(typed)}`));
    await key('Escape', 27);
    const cleared = await waitFor(`(${field}).value === '' && ${app}.${panel === 'tasks' ? 'taskQuery' : 'questionQuery'} === '' && JSON.stringify(${rows}) === ${JSON.stringify(JSON.stringify(all))}`, 3000);
    check(label + ' Escape clears and shows every row again', cleared && await js(`!${app}.modal.kind && document.activeElement === (${field})`));
    await type(field, 'zz-no-such-row-qq');
    check(label + ' says when nothing matches', await waitFor(`/No matching ${panel}\\./.test(${root}.innerText) && !(${rows}).length`, 3000));
    const button = `${root}.querySelector('.quick-filter button')`;
    await js(`(${button}).click()`);
    check(label + ' × clears and gives the focus back', await waitFor(`(${field}).value === '' && document.activeElement === (${field}) && !(${button}).offsetWidth`, 3000));
  }
  // Hidden question rows keep their state; a half-written answer survives the filter and a refresh.
  const panel = 'document.querySelector(\'[data-panel="questions"]\')';
  const preview = `[...${panel}.querySelectorAll('[x-data="questionPreview"]')].find(b => b.offsetParent !== null)`;
  // x-show shows an element again on the next animation frame, so each state is polled.
  const kept = await js(`(async () => {
    const view = ${app}, box = ${preview};
    if (!box) return 'no preview row';
    const until = async (ok) => { for (let i = 0; i < 40 && !ok(); i++) await new Promise(r => setTimeout(r, 50)); return ok(); };
    clearTimeout(view.timer);
    try {
      Alpine.$data(box).expanded = true;
      view.questionQuery = 'zz-no-such-row-qq';
      const hidden = await until(() => box.isConnected && box.offsetParent === null);
      view.questionQuery = '';
      const back = await until(() => box.isConnected && box.offsetParent !== null);
      return hidden && back && Alpine.$data(box).expanded === true ? '' : JSON.stringify([hidden, back, box.isConnected, Alpine.$data(box).expanded]);
    } finally { view.schedule(); }
  })()`);
  check(name + ' hidden question rows keep their state', kept === '', kept);
  const id = await js(`${app}.questionsShown().find(q => q.turn === 'author')?.id`);
  if (id) {
    await js(`${app}.openQuestion(${id})`);
    const area = `document.querySelector('#dlg.show textarea[aria-label="Message"]')`;
    if (await waitFor(`!!(${area})?.offsetWidth`, 5000)) {
      await js(`(${area}).focus()`);
      await send('Input.insertText', { text: 'Half-written answer' });
      await js(`(async () => { ${app}.questionQuery = 'zz-no-such-row-qq'; await ${app}.refresh(); })()`);
      await sleep(500);
      check(name + ' half-written answer survives the filter and a data reload', await js(`${app}.modal.kind === 'question' && ${app}.modal.question.id === ${id} && (${area}).value === 'Half-written answer'`));
      await js(`${app}.questionQuery = ''; ${app}.closeModal()`);
      await waitFor(`!${app}.modal.kind`, 4000);
    } else check(name + ' half-written answer survives the filter and a data reload', false, 'no answer field');
  }
  // The last search results are narrowed too.
  if (await js(`${app}.hasQuestionSearch() && ${app}.questionSearch.items.length > 1`)) {
    const results = `[...${panel}.querySelectorAll('.list-group-item a.fw-bold')].filter(a => a.offsetParent !== null).map(a => a.textContent.trim().split(' ')[0])`;
    await js(`${app}.showSearchResults = true`);
    const before = await waitFor(`(${results}).length > 1`, 3000);
    const first = await js(`'Q' + ${app}.questionSearch.items[0].id`);
    const count = await js(`(${results}).length`);
    await js(`${app}.questionQuery = ${JSON.stringify(first)}`);
    const want = `JSON.stringify(${app}.questionSearch.items.filter(q => ${app}.questionMatch(q)).map(q => 'Q' + q.id))`;
    const narrowed = before && await waitFor(`(${results}).length < ${count} && (${results})[0] === ${JSON.stringify(first)} && JSON.stringify(${results}) === ${want}`, 3000);
    check(name + ' narrows the last search results', narrowed, JSON.stringify(await js(results)));
    await js(`${app}.questionQuery = ''; ${app}.showSearchResults = false`);
  }
}

async function checkQuestionTitle(width, size, theme) {
  const name = `${size} ${theme}: question title`;
  const original = `Reply for ${width} ${theme}`, renamed = original + ' (renamed)';
  const app = 'Alpine.$data(document.body)';
  const id = await js(`(() => {
    const link = [...document.querySelectorAll('[data-panel="questions"] a.fw-bold')].find(a => a.textContent.endsWith(${JSON.stringify(original)}));
    return link ? Number(link.textContent.match(/^Q(\\d+)/)[1]) : 0;
  })()`);
  if (!id) { check(name + ' question found', false, original); return; }
  const title = `document.querySelector('#dlg.show .modal-header .modal-title')`;
  const pencil = `document.querySelector('#dlg.show button[aria-label="Edit title"]')`;
  const input = `document.querySelector('#dlg.show #question-title')`;
  const shot = async (label) => {
    if (!titleScreenshots) return;
    const data = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    writeFileSync(join(titleScreenshots, `title-${label}-${size}-${theme}.png`), Buffer.from(data.result.data, 'base64'));
  };
  const fits = `(() => {
    const dlg = document.querySelector('#dlg.show .modal-content'), head = dlg.querySelector('.modal-header'), box = dlg.getBoundingClientRect();
    return [...head.querySelectorAll('input, button, .modal-title')].filter(e => e.offsetWidth).every(e => {
      const r = e.getBoundingClientRect();
      return r.left >= box.left - 1 && r.right <= box.right + 1 && r.right <= innerWidth + 1;
    }) && head.scrollWidth <= head.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth;
  })()`;
  const close = async () => {
    await js(`document.querySelector('#dlg.show .btn-close')?.click()`);
    await waitFor(`!${app}.modal.kind`, 4000);
  };
  await js(`(() => { window.titleDialogShown = false; document.querySelector('#dlg').addEventListener('shown.bs.modal', () => { window.titleDialogShown = true; }, {once: true}); })()`);
  await js(`${app}.openQuestion(${id})`);
  const shown = await waitFor(`!!(${pencil})?.offsetWidth && (${title})?.innerText.includes(${JSON.stringify(original)})`, 6000);
  const dump = shown ? '' : JSON.stringify(await js(`(() => ({id: ${id}, text: document.body.innerText.slice(-300), kind: ${app}.modal.kind, err: ${app}.modal.error, show: !!document.querySelector('#dlg.show')}))()`));
  check(name + ' dialog shows an edit pencil next to the title', shown, dump);
  if (!shown) return close();
  await shot('view');
  // The pencil is clicked while the dialog may still fade in: the focus that the dialog sets once it is shown must not leave the field.
  await waitFor(`!(${pencil})?.disabled`, 30000);	// the pencil is disabled while an earlier write still runs
  const clickState = await js(`({busy: ${app}.busy, disabled: (${pencil}).disabled})`);
  await js(`(${pencil}).click()`);
  const editing = await waitFor(`window.titleDialogShown === true && document.activeElement === (${input}) && (${input}).value === ${JSON.stringify(original)} && !(${title}).offsetWidth`, 3000);
  check(name + ' pencil opens the field with the title selected and focused', editing, editing ? '' : JSON.stringify(await js(`({atClick: ${JSON.stringify(clickState)}, shown: window.titleDialogShown, focus: document.activeElement?.id || document.activeElement?.tagName, value: (${input})?.value, inputW: (${input})?.offsetWidth, titleW: (${title}).offsetWidth, edit: ${app}.modal.titleEdit, busy: ${app}.busy, hiding: ${app}.hiding, kind: ${app}.modal.kind, dialog: ${app}.modal.question?.id, error: ${app}.modal.error})`)));
  if (!editing) return close();
  check(name + ' edit row fits the dialog', await js(fits));
  await js(`(() => { const i = ${input}; i.value = 'discarded'; i.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  await shot('edit');
  await key('Escape', 27);
  const cancelled = await waitFor(`!(${input})?.offsetWidth && (${title}).innerText.includes(${JSON.stringify(original)}) && !!document.querySelector('#dlg.show')`, 3000);
  check(name + ' Esc cancels without closing the dialog or changing the title', cancelled, cancelled ? '' : JSON.stringify(await js(`({dlg: !!document.querySelector('#dlg.show'), inputW: (${input})?.offsetWidth, titleW: (${title})?.offsetWidth, text: (${title})?.innerText, edit: ${app}.modal.titleEdit, err: ${app}.modal.error, kind: ${app}.modal.kind})`)));
  await js(`(${title}).querySelector('span:nth-child(2)').click()`);
  const byClick = await waitFor(`document.activeElement === (${input})`, 3000);
  check(name + ' a click on the title opens the field too', byClick);
  await js(`(() => { const i = ${input}; i.value = '   '; i.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  check(name + ' an empty title cannot be saved', await js(`(() => { const b = [...document.querySelectorAll('#dlg.show form button')].find(x => x.textContent === 'Save'); return !!b && b.disabled; })()`));
  const before = await js(`fetch('/api/v2/questions/${id}').then(r => r.json()).then(r => r.data.revision)`);
  await js(`(() => { const i = ${input}; i.value = ${JSON.stringify(renamed)}; i.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  await key('Enter', 13);
  const saved = await waitFor(`(${title}).offsetWidth > 0 && (${title}).innerText.includes(${JSON.stringify(renamed)}) && !(${input})?.offsetWidth`, 6000);
  const after = await js(`fetch('/api/v2/questions/${id}').then(r => r.json()).then(r => [r.data.revision, r.data.title, r.data.turn])`);
  check(name + ' Enter saves the new title in the open dialog and the ledger', saved && after[1] === renamed && after[0] === before + 1, JSON.stringify([before, after]) + (saved ? '' : ' ' + JSON.stringify(await js(`({dlg: !!document.querySelector('#dlg.show'), inputW: (${input})?.offsetWidth, titleW: (${title})?.offsetWidth, text: (${title})?.innerText, edit: ${app}.modal.titleEdit, err: ${app}.modal.error, kind: ${app}.modal.kind})`))));
  check(name + ' the questions list shows it', await waitFor(`[...document.querySelectorAll('[data-panel="questions"] a.fw-bold')].some(a => a.textContent === 'Q${id} ' + ${JSON.stringify(renamed)})`, 8000));
  check(name + ' title row fits the dialog', await js(fits));
  await shot('saved');
  await js(`(${pencil}).click()`);
  await waitFor(`document.activeElement === (${input})`, 3000);
  await js(`(() => { const i = ${input}; i.value = ${JSON.stringify(original)}; i.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  await key('Enter', 13);
  check(name + ' the title can be restored', await waitFor(`(${title}).innerText.includes(${JSON.stringify(original)}) && !(${title}).innerText.includes('renamed')`, 6000));
  await js(`document.querySelector('#dlg.show .btn-close')?.click()`);
  await waitFor(`!${app}.modal.kind`, 4000);
}

async function key(value, virtual, code = value) {
  const fields = { key: value, code, windowsVirtualKeyCode: virtual };
  if (value === 'Tab' || value === 'Escape') await send('Input.dispatchKeyEvent', { type: 'rawKeyDown', ...fields });
  else await send('Input.dispatchKeyEvent', { type: 'keyDown', text: value === 'Enter' ? '\r' : value, ...fields });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', ...fields });
}

async function readScreenshot(name, target) {
  await js(`(() => {
    const button = ${target}, options = {block: 'center', behavior: 'instant'};
    button.scrollIntoView(options);
    button.closest('[data-panel="questions"]')?.scrollIntoView(options);
  })()`);
  const visible = await waitFor(`(() => {
    const button = ${target};
    const r = button.getBoundingClientRect();
    return r.top >= 0 && r.bottom <= innerHeight && button.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
  })()`, 3000);
  if (!visible) throw new Error(name + ' control is outside the screenshot viewport');
  const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  writeFileSync(join(readScreenshots, name + '.png'), Buffer.from(shot.result.data, 'base64'));
}

async function checkQuestionPictures(size, theme) {
  const name = `${size} ${theme}: question pictures`;
  const ids = JSON.parse(await js(`(async () => {
    const {open} = await (await fetch('/api/v2/questions')).json().then(r => r.data);
    const find = title => open.find(q => q.title === title)?.id;
    return JSON.stringify({first: find('Pictures first'), second: find('Pictures second'), quiet: find('Pictures quiet'),
      two: find('Two alternatives'), three: find('Three alternatives'), all: find('One proposal')});
  })()`));
  const body = '#dlg.show .question-pictures';
  const imgs = `[...document.querySelectorAll('#dlg.show .question-pictures img')]`;
  const expected = {first: [2, 0], second: [1, 2], quiet: [0, 1], two: [2, 0], three: [3, 0], all: [2, 0]};
  for (const [kind, [shown, earlierCount]] of Object.entries(expected)) {
    await js(`Alpine.$data(document.body).openQuestion(${ids[kind]})`);
    const opened = await waitFor(`!!document.querySelector('#dlg.show .modal-title') && Alpine.$data(document.body).modal.question?.id === ${ids[kind]}`, 4000);
    check(name + ` ${kind} dialog opens`, opened);
    if (!opened) continue;
    const loaded = await waitFor(`(${imgs}).length === ${shown} && (${imgs}).every(i => i.complete && i.naturalWidth > 0)`, 5000);
    check(name + ` ${kind} shows ${shown} new picture(s)`, loaded, JSON.stringify(await js(`(${imgs}).length`)));
    if (['two', 'three', 'all'].includes(kind)) {
      const hint = "document.querySelector('#dlg.show #review-hint')";
      const choices = "[...document.querySelectorAll('#dlg.show .question-picture button')].filter(b => b.offsetWidth)";
      const approve = `(${hint}).nextElementSibling`;
      const state = await js(`(() => {
        const h = ${hint}, b = ${approve}, buttons = ${choices};
        const fits = e => {
          const r = e.getBoundingClientRect(), grid = e.closest('.question-pictures');
          return e.offsetWidth && e.scrollWidth <= e.clientWidth && r.right <= innerWidth &&
            (!grid || r.bottom <= grid.getBoundingClientRect().bottom + 1);
        };
        return [b.disabled, h.offsetWidth ? h.innerText : '', buttons.map(e => e.innerText).join(), [b, ...buttons].every(fits)];
      })()`);
      const want = kind === 'all' ? [false, '', '', true] : [true, 'Choose a picture first', 'Choose A,Choose B,Choose C'.split(',').slice(0, shown).join(), true];
      check(name + ` ${kind} approval controls`, JSON.stringify(state) === JSON.stringify(want), JSON.stringify(state));
      if (kind !== 'all') {
        await js(`${choices}[1]?.click()`);
        check(name + ` ${kind} choosing B enables approval`, await waitFor(`!(${approve}).disabled && !(${hint}).offsetWidth && ${choices}[1]?.innerText === 'Selected B'`, 2000));
        await js("Alpine.$data(document.body).modal.option = ''");
      }
    }
    const line = await js(`(() => {
      const d = document.querySelector('#dlg.show details[data-test="earlier-pictures"]');
      return d && d.offsetParent !== null ? {text: d.querySelector('summary').innerText, open: d.open, images: d.querySelectorAll('img').length} : null;
    })()`);
    if (earlierCount) {
      check(name + ` ${kind} earlier line is closed and loads nothing`, !!line && line.text === `Earlier pictures (${earlierCount})` && !line.open && line.images === 0, JSON.stringify(line));
    } else {
      check(name + ` ${kind} has no earlier line`, line === null, JSON.stringify(line));
    }
    const fits = await js(`(() => {
      const m = document.querySelector('#dlg.show .modal-dialog').getBoundingClientRect();
      return m.left >= 0 && m.right <= innerWidth + 1 && document.documentElement.scrollWidth <= innerWidth + 1;
    })()`);
    check(name + ` ${kind} fits the viewport`, fits === true);
    if (pictureScreenshots) await pictureShot(`${kind}-${size}-${theme}-closed`);
    if (earlierCount) {
      await js(`document.querySelector('#dlg.show details[data-test="earlier-pictures"] summary').click()`);
      const all = await waitFor(`(${imgs}).length === ${shown + earlierCount} && (${imgs}).every(i => i.complete && i.naturalWidth > 0)`, 5000);
      check(name + ` ${kind} opening the line loads the earlier pictures`, all, JSON.stringify(await js(`(${imgs}).length`)));
      if (pictureScreenshots) await pictureShot(`${kind}-${size}-${theme}-open`);
    }
    await sleep(700);	// a dialog still fading in ignores hide()
    await js(`Alpine.$data(document.body).closeModal()`);
    const closed = await waitFor(`!document.querySelector('.modal.show, .modal-backdrop') && Alpine.$data(document.body).modal.kind === null`, 4000);
    check(name + ` ${kind} dialog closes`, closed, closed ? '' : await js(`JSON.stringify({kind: Alpine.$data(document.body).modal.kind, cls: document.getElementById('dlg').className, hiding: Alpine.$data(document.body).hiding, bd: document.querySelectorAll('.modal-backdrop').length})`));
  }
  await js(`document.activeElement?.blur()`);
}

async function pictureShot(label) {
  await sleep(300);
  const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  writeFileSync(join(pictureScreenshots, label + '.png'), Buffer.from(shot.result.data, 'base64'));
}

async function checkReplyAsks(width, size, theme) {
  const name = `${size} ${theme}: reply asks`;
  const title = JSON.stringify(`Decision for ${width} ${theme}`);
  const row = `[...document.querySelectorAll('[data-panel="questions"] .list-group-item')].find(e => e.querySelector('a.fw-bold')?.textContent.endsWith(${title}))`;
  const counter = `document.querySelector('[title="Questions that wait for your answer"]')`;
  // An earlier check may have opened this question, which marks it as read: the receipt checks below start unread.
  await js(`(async () => {
    const v = Alpine.$data(document.body), q = v.panels[v.panelKey({id: 'questions'})].data.open.find(q => q.title === ${title});
    if (!q?.read) return;
    await api('PATCH', '/questions/' + q.id + '/read', {read: false, revision: q.revision});
    await v.refresh();
  })()`);
  await waitFor(`(() => { const v = Alpine.$data(document.body); return v.panels[v.panelKey({id: 'questions'})].data.open.find(q => q.title === ${title})?.read !== true; })()`, 6000);
  const openCount = await js(`parseInt(${counter}.innerText, 10)`);
  const tabCount = `Number(document.title.match(/^\\((\\d+)\\)/)?.[1] || 0)`;
  const tabBefore = await js(tabCount);
  const unreadOpen = await js(`Alpine.$data(document.body).overview().unreadQuestions`);
  const ready = await js(`(() => {
    const row = ${row};
    const answer = row?.querySelector('.question-state button.btn-primary');
    if (answer?.innerText !== 'Answer' || !row.innerText.includes('Needs your choice')) return false;
    if (!answer || !row.innerText.includes('Which format?\\n(a) Brief\\n(b) Detailed')) return false;
    window.replyDialogShown = false;
    document.querySelector('#dlg').addEventListener('shown.bs.modal', () => { window.replyDialogShown = true; }, {once: true});
    answer.click();
    return true;
  })()`);
  check(name + ' shows the Answer button alongside the active prompt', ready && openCount > 2 && tabBefore > 0, `${openCount} ${tabBefore}`);
  if (!ready) return;
  const dialog = '#dlg.show';
  const shown = await waitFor(`window.replyDialogShown === true &&
    document.querySelector('${dialog} .modal-title span:nth-child(2)')?.textContent === ${title} &&
    !!document.querySelector('${dialog} [role="log"]')?.innerText.includes('Which format?\\n(a) Brief\\n(b) Detailed')`, 4000);
  const fits = shown && await js(`(() => {
    const modal = document.querySelector('${dialog} .modal-dialog');
    const bounds = modal.getBoundingClientRect();
    const buttons = [...modal.querySelectorAll('button')].map(b => b.innerText);
    return bounds.left >= 0 && bounds.right <= innerWidth + 1 &&
      buttons.includes('Accept default (OK)') && buttons.includes('(b) Detailed');
  })()`);
  check(name + ' opens the transcript, options and default within the viewport', fits,
    fits ? '' : await js(`JSON.stringify({shown: window.replyDialogShown, text: document.querySelector('#dlg.show')?.innerText.slice(0, 200),
      error: Alpine.$data(document.body).modal.error})`));
  if (!fits) {
    await js(`document.querySelector('#dlg.show .btn-close')?.click()`);
    await waitFor(`!Alpine.$data(document.body).modal.kind`, 4000);
    return;
  }
  const readButton = `[...document.querySelectorAll('${dialog} .modal-header button')].find(b => b.innerText.startsWith('Mark as '))`;
  const quiet = await waitFor(`(${readButton})?.innerText === 'Mark as Unread' &&
    (${row})?.querySelector('.question-state button.btn-primary')?.innerText === 'Answer' && parseInt(${counter}.innerText, 10) === ${openCount} &&
    ${tabCount} === ${tabBefore - 1} && Alpine.$data(document.body).overview().unreadQuestions === ${unreadOpen - 1}`, 6000);
  check(name + ' read receipt quiets the author turn and preserves the open count', quiet);
  await js(`(${readButton})?.click()`);
  await waitFor(`(${readButton})?.innerText === 'Mark as Read' && ${tabCount} === ${tabBefore}`, 6000);
  await js(`[...document.querySelectorAll('${dialog} button')].find(b => b.innerText === 'Accept default (OK)').click()`);
  await js(`[...document.querySelectorAll('${dialog} button')].find(b => b.innerText === 'Submit answer').click()`);
  const cleared = await waitFor(`parseInt(${counter}.innerText, 10) === ${openCount - 1} &&
    ${tabCount} === ${tabBefore - 1} &&
    !!(${row})?.innerText.includes('Waiting for master') && !(${row})?.querySelector('.question-state button.btn-primary, .question-state button.btn-outline-primary') &&
    !!document.querySelector('${dialog} textarea[aria-label="Message"]')?.offsetWidth &&
    [...document.querySelectorAll('${dialog} button')].some(b => b.offsetWidth && b.innerText === 'Send follow-up')`, 6000);
  check(name + ' clears the counters and keeps the conversation ready for a follow-up', cleared,
    cleared ? '' : await js(`JSON.stringify({counter: ${counter}.innerText, tab: document.title,
      row: (${row})?.innerText, dialog: Alpine.$data(document.body).modal.kind, error: Alpine.$data(document.body).modal.error})`));
  await js(`document.querySelector('#dlg.show .btn-close')?.click()`);
  await waitFor(`!Alpine.$data(document.body).modal.kind`, 4000);
}

function selectorLayout() {
  const visible = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
  const issues = [];
  for (const region of document.querySelectorAll('#top, .card-header')) {
    const controls = Array.from(region.querySelectorAll('select, button, .card-title, .navbar-brand, .form-check')).filter(visible);
    if (!controls.some(e => e.matches('.project-select'))) continue;
    const name = region.closest('[data-panel]')?.dataset.panel || 'top bar';
    const box = region.getBoundingClientRect();
    controls.forEach((e, i) => {
      const r = e.getBoundingClientRect();
      if (r.left < Math.max(0, box.left) - 1 || r.right > Math.min(innerWidth, box.right) + 1 ||
          r.top < box.top - 1 || r.bottom > box.bottom + 1 || r.width < 1) issues.push(name + ': clipped ' + e.outerHTML.slice(0, 90));
      for (const other of controls.slice(i + 1)) {
        const q = other.getBoundingClientRect();
        if (Math.min(r.right, q.right) - Math.max(r.left, q.left) > 1 &&
            Math.min(r.bottom, q.bottom) - Math.max(r.top, q.top) > 1) issues.push(name + ': overlapping controls');
      }
    });
  }
  return issues.join(', ');
}

async function checkProjects() {
  const fixtures = {
    context: ['t9-running-job', 'other-running-job'],
    efficiency: ['3.0k · $0.03', '5.0k · $0.05'],
    'usage-recent': null, 'usage-history': null,
    'task-groups': ['code', 'board'],
    agents: ['t5-eps-job', 't2-beta-job'],
    activities: ['reading docs', 'searching fixture'],
    tasks: ['Alpha open task', 'Beta doing task'],
    questions: ['Ship it', 'Other project question'],
    models: ['claude-sonnet-5-5', 'claude-opus-5-5'],
    processes: ['t9-running-job', 'other-running-job'],
    locks: ['home.txt', 'other.txt'],
    sqlite: ['Code search\tFixture Home', 'Code search\tother'],
    refusals: ['home-refusal', 'other-refusal'],
    'test-timings': ['home-pack', 'other-pack'],
  };
  const ids = Object.keys(fixtures);
  await js(`window.projectProbe = {
    panel: id => document.querySelector('[data-panel="' + id + '"]'),
    get top() { return document.querySelector('#top .project-select'); },
    select(id) { return id ? this.panel(id).querySelector('.project-select') : this.top; },
    change(id, value) { const e = this.select(id); e.value = value; e.dispatchEvent(new Event('change', {bubbles: true})); },
    text(id) { return this.panel(id).querySelector('.panel-body').innerText.trim(); },
    chart(id) {
      const option = selector => echarts.getInstanceByDom(this.panel(id).querySelector(selector))?.getOption();
      const bars = option('.chart')?.series?.map(s => s.data);
      const heat = option('.chart-heat')?.series?.[0].data.map(c => [c.value[5], ...c.value.slice(1, 4)]);	// [5] is the hour of the cell; [0] is its column, which starts at the first bar
      return bars && heat ? JSON.stringify([bars, heat]) : '';
    },
    ids: ${JSON.stringify(ids)}
  }`);
  const probe = expr => js(`(p => ${expr})(projectProbe)`);
  // The meta data lists project names, so a selector's value is the name; the API takes the key.
  const option = project => project === 'home' ? 'Fixture Home' : project;
  const wait = expr => waitFor(`(p => ${expr})(projectProbe)`, 3500);
  // Six panels start hidden: show them all (in memory) for the selector checks.
  await js(`(async () => { const v = Alpine.$data(document.body); v.layout.hidden = []; await v.refresh(); })()`);
  await wait(`p.ids.every(id => !p.panel(id).classList.contains('panel-waiting') && p.panel(id).offsetParent !== null)`);
  const actual = await probe(`[...document.querySelectorAll('[data-panel] .project-select')].filter(e => e.offsetWidth).map(e => e.closest('[data-panel]').dataset.panel).sort()`);
  check('project selectors cover all 15 panels', JSON.stringify(actual) === JSON.stringify([...ids].sort()), (actual || []).join(', '));
  const initial = await probe(`Object.fromEntries(p.ids.map(id => [id, p.text(id)]))`);
  const chartRanges = await probe(`Object.fromEntries(['usage-recent', 'usage-history'].map(id =>
    [id, p.panel(id).querySelector('[aria-label="Range"]').value]))`);
  const scopedCharts = {};
  for (const project of ['', 'home', 'other']) {
    scopedCharts[project] = await js(`(async () => Object.fromEntries(await Promise.all(
      Object.entries(${JSON.stringify(chartRanges)}).map(async ([id, range]) => {
        const {data} = await (await fetch('/api/v2/usage/tokens?range=' + range + '&provider=all${project ? '&project=' + project : ''}')).json();
        const bars = ['input', 'cache_creation', 'output'].map(key => data.series.map(b => b[key]));
        return [id, JSON.stringify([bars, data.heatmap.cells.map(c => [c[0], c[1], c[2], c[4]])])];
      }))))()`);
  }
  const allCharts = scopedCharts[''];
  check('project selector charts show fixture data', await wait(`Object.entries(${JSON.stringify(allCharts)}).every(([id, chart]) => p.chart(id) === chart)`));
  check('panel Guard savings shows only potential savings', /Potential savings/i.test(initial.efficiency) && !/Verified saved|Verified savings/i.test(initial.efficiency));
  for (const id of ids) {
    const key = JSON.stringify(id);
    const read = `p.text(${key})`;
    const chart = `p.chart(${key})`;
    const [home, other] = fixtures[id] || [];
    const scoped = {};
    for (const [project, include, exclude] of [['other', other, home], ['home', home, other]]) {
      await probe(`p.change(${key}, '${option(project)}')`);
      const ready = fixtures[id] ? `${read}.includes(${JSON.stringify(include)}) && !${read}.includes(${JSON.stringify(exclude)})`
        : `${chart} === ${JSON.stringify(scopedCharts[project][id])} && ${read} !== ${JSON.stringify(initial[id])}`;
      scoped[project] = await wait(`p.select(${key}).value === '${option(project)}' && p.top.value === '__mixed__' &&
        p.ids.filter(id => id !== ${key}).every(id => p.select(id).value === '') && !!(${ready})`);
      scoped[project + 'Text'] = await probe(read);
    }
    await probe(`p.change(${key}, '')`);
    const all = fixtures[id] ? (id === 'efficiency' ? `${read}.includes('8.0k · $0.08')` :
      `${read}.includes(${JSON.stringify(home)}) && ${read}.includes(${JSON.stringify(other)})`)
      : `${read} === ${JSON.stringify(initial[id])} && ${chart} === ${JSON.stringify(allCharts[id])}`;
    const reset = await wait(`p.top.value === '' && p.select(${key}).value === '' && ${all}`);
    const differs = fixtures[id] ? scoped.homeText !== scoped.otherText : scopedCharts.home[id] !== scopedCharts.other[id];
    check('project selector changes and resets ' + id, scoped.other && scoped.home && reset && differs,
      `other ${scoped.other}, home ${scoped.home}, all ${reset}` +
        (scoped.other && scoped.home ? '' : ` | other: ${scoped.otherText.slice(0, 220)} | home: ${scoped.homeText.slice(0, 220)}`));
  }
  for (const project of ['other', 'home', '']) {
    await probe(`p.change(null, '${option(project)}')`);
    const expected = project ? Object.fromEntries(Object.entries(fixtures).filter(([, m]) => m)
      .map(([id, m]) => [id, project === 'home' ? m : [...m].reverse()])) : { ...fixtures, efficiency: ['8.0k · $0.08'] };
    const expression = `((markers, charts) => p.ids.filter(id => p.select(id).value !== '${option(project)}' ||
      p.panel(id).classList.contains('panel-waiting') ||
      (markers[id] ? markers[id].some((marker, i) => p.text(id).includes(marker) !== (!'${project}' || i === 0)) :
        !charts[id] || p.chart(id) !== charts[id])))(${JSON.stringify(expected)}, ${JSON.stringify(scopedCharts[project])})`;
    const ok = await wait(`p.top.value === '${option(project)}' && ${expression}.length === 0`);
    check('project selectors global ' + (project || 'All'), ok, (await probe(expression)).join(', '));
  }
  await js(`(() => { const v = Alpine.$data(document.body); v.layout.hidden = v.PANELS.filter(p => p.hidden).map(p => p.id); v.saveLayout(); })()`);
}

async function checkHomeName() {
  const homepage = await js(`({
    title: document.title,
    options: [...document.querySelectorAll('.project-select option[value="Fixture Home"]')].map(e => e.textContent),
    task: [...document.querySelectorAll('[data-panel="tasks"] .list-group-item')].find(e => e.innerText.includes('Alpha open task')).innerText,
    question: [...document.querySelectorAll('[data-panel="questions"] .list-group-item')].find(e => e.innerText.includes('Ship it')).innerText,
  })`);
  check('home name in dashboard title, selectors and existing rows',
    homepage.title.includes('Fixture Home') && homepage.options.length === 16 && homepage.options.every(x => x.includes('Fixture Home')) &&
    homepage.task.includes('Fixture Home') && homepage.question.includes('Fixture Home'), JSON.stringify(homepage).slice(0, 350));
  for (const [panel, button] of [['tasks', '+ Add task'], ['questions', '+ Add question']]) {
    await js(`[...document.querySelectorAll('[data-panel="${panel}"] button')].find(e => e.textContent.trim() === '${button}').click()`);
    const selected = await waitFor(`[...document.querySelectorAll('.modal.show select')].some(e => e.selectedOptions[0]?.textContent === '${panel === 'tasks' ? 'Fixture Home' : 'Master decides'}')`, 2500);
    check('home name defaults in ' + button + ' dialog', selected);
    await js(`document.querySelector('.modal.show .btn-close').click()`);
    await waitFor(`!document.querySelector('.modal.show, .modal-backdrop')`, 4000);
  }
  const labels = await js(`(async () => {
    const task = await api('POST', '/tasks', {title: 'Default dashboard task'});
    const question = await api('POST', '/questions', {text: 'Default dashboard question'});
    const t = await api('GET', '/tasks/' + task.task_id);
    const q = await api('GET', '/questions/' + question.question_id);
    return [t.project, q.project];
  })()`);
  check('home name is stored by dashboard task and question creation', JSON.stringify(labels) === '["Fixture Home","Fixture Home"]', JSON.stringify(labels));
}
"""


def _png(path, color, size=(160, 100)):
	"""Write a small solid-colour PNG (stdlib only)."""
	import struct
	import zlib
	raw = b"".join(b"\0" + bytes(color) * size[0] for _ in range(size[1]))
	def chunk(kind, data):
		"""Return one PNG chunk: length, type, data and CRC."""
		return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
	with open(path, "wb") as out:
		out.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size[0], size[1], 8, 2, 0, 0, 0))
		          + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
	return path


def _picture_questions(f):
	"""Share read-only picture cases across viewports so read-receipt rows fit in the first 25 questions."""
	colors = [(200, 60, 60), (60, 160, 70), (60, 90, 200), (220, 170, 40), (150, 70, 190), (40, 170, 170)]
	names = []
	for i, color in enumerate(colors):
		names.append(os.path.basename(_png(os.path.join(f.PROJ, "preview-%d.png" % i), color)))
	def add(title, *pics, flags=()):
		"""Create a question with the given pictures through the CLI and return its number."""
		args = [x for p in pics for x in ("--picture", p)]
		out = f.cli("q-add", "--title", title, *flags, *args, "Review these pictures.", check=True)[1]
		return int(out.split("added Q")[1].split(":")[0])
	add("Two alternatives", *names[:2], flags=("--approval",))
	add("Three alternatives", *names[:3], flags=("--approval",))
	add("One proposal", *names[:2], flags=("--approval", "--all-pictures"))
	add("Pictures first", names[0], names[1])
	second = add("Pictures second", names[2], names[3])
	f.cli("q-answer", second, "ok", check=True)
	f.cli("q-reopen", second, "--picture", names[4], "Second look?", check=True)
	quiet = add("Pictures quiet", names[5])
	f.cli("q-answer", quiet, "ok", check=True)
	f.cli("q-reopen", quiet, "Again?", check=True)


def _bar_tasks(f):
	"""Create progress examples with and without evidence of a running worker."""
	ids = {}
	for title in ("Bar started", "Bar review", "Bar paused", "Bar blocked", "Bar typed", "Bar over", "Bar idle", "Bar unverified"):
		out = f.cli("t-add", "--title", title, "text of " + title, check=True)[1]
		ids[title] = int(out.split("added T")[1].split(":")[0])
	for title, state in (("Bar started", "in_progress"), ("Bar review", "review"), ("Bar paused", "in_progress"), ("Bar typed", "in_progress"), ("Bar over", "in_progress")):
		f.cli("t-est", ids[title], "--state", state, *(("--est", "1h") if title == "Bar typed" else ("--est", "1s") if title == "Bar over" else ()), check=True)
	f.cli("t-pause", ids["Bar paused"], check=True)
	f.cli("t-est", ids["Bar blocked"], "--state", "in_progress", check=True)	# work began, then it was blocked
	f.cli("t-est", ids["Bar blocked"], "--state", "blocked", check=True)
	f.cli("t-est", ids["Bar unverified"], "--state", "in_progress", check=True)
	# Use the isolated test process for the three rows that extrapolate from elapsed time.
	pc = D.tkit.load_path("bar_platform", D.tkit.kit_path("platform_compat", root=D.ROOT))
	tasks = ",".join(str(ids[title]) for title in ("Bar started", "Bar typed", "Bar over"))
	f.cli("agent-add", "--from", "datafix", "bar-worker", "Progress fixture", "--status", "docs/agent-status/bar-worker.md",
	      "--task", tasks, "--no-work-dir",
	      "--run-id", "bar-run", "--worker-pid", os.getpid(), "--worker-start", pc.process_row(os.getpid())["start"], check=True)
	import time
	time.sleep(2)


def _project_files(f):
	"""Give both registered projects distinguishable fixture data in every scoped panel."""
	ledger = f.ENV["MASTER_LEDGER_FILE"]
	with open(ledger, encoding="utf-8") as stream:
		events = [json.loads(line) for line in stream if line.strip()]
	for revision in events:
		for key, value in revision["put"].items():
			if key.split("/")[0] in ("T2", "Q2"):
				value["project_id"] = "other"
				if "project" in value:	# the page labels a row by its project name, not by the key
					value["project"] = "other"
			if key == "Q1":
				value["topic"] = "Delivery"
	procs_path = os.path.join(f.STATE, "procs.json")
	with open(procs_path, encoding="utf-8") as stream:
		procs = json.load(stream)
	stats = f.stats_rows()
	for row in stats:
		row["project_id"] = "other" if row["session"] == "agent-aaa" else "home"
	stats[1]["activities"] = {"searching fixture": {"calls": 1, "result_tokens": 10, "cost_weight": 400, "seconds": 1}}
	projects = ("home", "other")
	lock_path = os.path.join(f.STATE, "master.json")
	with open(lock_path, encoding="utf-8") as stream:
		lock = json.load(stream)
	lock["session_id"] = MASTER_SESSION
	return {
		os.path.join(f.KIT, "session-master-config.json"): json.dumps(dict(f.CONFIG, project_name="Fixture Home", projects={"other": {"folder": "../other"}}, task_loop={"recurring": [{"preset": "kit-enhancements"}]})),
		ledger: f.jsonl_text(events),
		procs_path: json.dumps(procs),
		os.path.join(f.STATE, "session-stats.jsonl"): f.jsonl_text(stats),
		os.path.join(f.STATE, "dashboard-view-settings.json"): None,
		lock_path: json.dumps(lock),
		os.path.join(f.TMP, MASTER_SESSION + ".jsonl"): _master_model_request("claude-sonnet-5-5") + "".join(
			json.dumps({"type": "system", "subtype": "compact_boundary", "uuid": "b%d" % i, "timestamp": "2026-12-14T%02d:%02d:00Z" % (i // 60 + 8, i % 60),
			            "compactMetadata": {"trigger": "auto" if i % 3 else "manual", "preTokens": 150000 + i * 100, "postTokens": 20000 + i * 50,
			                                "durationMs": 3000 + i}}) + "\n" + ("" if i % 3 else json.dumps(
			{"type": "user", "isCompactSummary": True, "parentUuid": "b%d" % i,
			 "origin": None if i % 6 else {"kind": "plugin", "name": "compact-on-request"}}) + "\n") for i in range(60)) + json.dumps(
			{"type": "system", "subtype": "compact_boundary", "timestamp": "2026-12-14T10:00:00Z"}) + "\n",
		os.path.join(f.STATE, "guard-savings.jsonl"): f.jsonl_text([
			dict(project_id=p, guard="tip", event_id=p, potential_tokens=n, potential_usd=n / 100000)
			for p, n in zip(projects, (3000, 5000))]),
		os.path.join(f.STATE, "file-locks.json"): json.dumps({
			p + ".txt": dict(owner=p, pid=os.getpid(), project_id=p) for p in projects}),
		os.path.join(f.STATE, "command-refusals.json"): json.dumps([
			dict(project_id=p, agent=p + "-refusal", tool="Read", gate="fixture") for p in projects]),
		os.path.join(f.STATE, "test-pack-timings.json"): json.dumps([
			dict(project_id=p, name=p + "-pack", source="local_pack", time=f.utc(-60), duration_s=1, result="passed")
			for p in projects]),
	}


def _master_model_request(model):
	"""Return one JSONL assistant request for the fixture master's transcript."""
	return json.dumps({"type": "assistant", "message": {"model": model}}) + "\n"


def _run_browser(view_only=False):
	"""Run the browser script once against the fixture server (cached); return (result lines or None, skip reason or None)."""
	result = _RESULT.setdefault(view_only, {})
	if "lines" in result:
		return result["lines"], result.get("err")
	node = shutil.which("node")
	if not node:
		result.update(lines=None, err="node not installed")
		return None, result["err"]
	if view_only:
		rows, err = _browser(node, True)
	else:
		f = D.fixture()
		index = os.path.join(f.STATE, "rag", "projects", "other", "code.sqlite")
		home_index = os.path.join(f.PROJ, ".smk", "db", "code.sqlite")	# a project's own index; a copy left in the state folder is not listed
		for copy in (index, home_index):
			os.makedirs(os.path.dirname(copy), exist_ok=True)
			shutil.copyfile(os.path.join(f.STATE, "rag", "code.sqlite"), copy)
		D.stop_server()
		try:
			with f.changed_files(_project_files(f)), patch.dict(f.ENV, CLAUDE_TRANSCRIPTS_DIR=f.TMP, SESSION_MASTER_SESSION_ID=MASTER_SESSION, SMK_ACTOR="master"):
				try:
					from ledger_fixture import add_runs
					add_runs(f.ENV["MASTER_LEDGER_FILE"], [
						dict(project_id=p, provider="claude", agent=job, model=model, result="good", tokens=n)
						for p, job, model, n in [("home", "t5-eps-job", "claude-sonnet-5-5", 5000), ("other", "t2-beta-job", "claude-opus-5-5", 1000)]])
					for width in (1280, 390):
						for theme in ("light", "dark"):
							topic = f"Plan {width} {theme}"
							out = f.ask(f"Decision for {width} {theme}", "home", topic)[1]
							n = out.splitlines()[-1].split()[0]
							f.cli("q-reply", n, "--ask", "--default", "b", "Which format? (a) Brief (b) Detailed", check=True)
							out = f.ask(f"Reply for {width} {theme}", "home", topic)[1]
							n = out.splitlines()[-1].split()[0]
							f.cli("q-reply", n, "The detailed format is ready to review.", check=True)
					# Q1 is master-opened, so it is pinned green; a question waiting for the master keeps the Delivery header and its switch.
					f.ask("Delivery follow-up", "home", "Delivery")
					out = f.ask("Export green topic", "home", "Export green")[1]
					f.cli("q-reply", out.splitlines()[-1].split()[0], "Done.", check=True)
					_picture_questions(f)
					_bar_tasks(f)
					# The simulated worker shares the master's PID. Add its second copy after the master writes progress.
					procs_path = os.path.join(f.STATE, "procs.json")
					with open(procs_path, encoding="utf-8") as stream:
						procs = json.load(stream)
					running = next(row for row in procs if row.get("agent") == "t9-running-job")
					procs.append(dict(running, agent="other-running-job", tasks=[2], project_id="other"))
					with open(procs_path, "w", encoding="utf-8") as stream:
						json.dump(procs, stream)
					rows, err = _browser(node, False)
				finally:
					D.stop_server()
		finally:
			os.unlink(index)
			os.unlink(home_index)
	result.update(lines=rows, err=err)
	return rows, err


_CHROMES = {}	# pid -> profile folder of every Chrome the browser script reported and that may still run


def end_chromes():
	"""Kill the process group of every reported headless Chrome and remove its smk-browser profile (never any other Chrome)."""
	for pid, profile in list(_CHROMES.items()):
		try:
			if os.path.basename(profile).startswith("smk-browser-"):
				D.tkit.signal_fixture(pid, getattr(signal, "SIGKILL", signal.SIGTERM), profile, group=hasattr(os, "killpg"))
		except OSError:
			pass
		if os.path.basename(profile).startswith("smk-browser-"):
			shutil.rmtree(profile, ignore_errors=True)
		_CHROMES.pop(pid, None)


def _end_on_signal(signum, frame):
	"""End the Chromes, then die from the signal as before."""
	end_chromes()
	signal.signal(signum, signal.SIG_DFL)
	signal.raise_signal(signum)


atexit.register(end_chromes)
if threading.current_thread() is threading.main_thread():
	for _sig in ("SIGTERM", "SIGHUP", "SIGINT"):
		if hasattr(signal, _sig) and signal.getsignal(getattr(signal, _sig)) in (signal.SIG_DFL, signal.default_int_handler):
			signal.signal(getattr(signal, _sig), _end_on_signal)


def _browser(node, view_only):
	"""Drive Chrome against the current fixture server."""
	base = D.server()
	import itlib
	path = os.path.join(itlib.TMP, "dash_browser.mjs")
	with open(path, "w", encoding="utf-8") as f:
		f.write(SCRIPT)
	args = [node, path, base + "/", MARKER] + (["--view-only"] if view_only else [])
	p = itlib.spawn(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	timer = threading.Timer(900, lambda: (p.terminate(), end_chromes()))
	timer.start()
	rows = []
	try:
		for raw in p.stdout:
			line = raw.decode("utf-8", "replace").rstrip()
			if line.startswith(("NOCHROME", "NOCDN")):
				p.wait(10)
				reason = "Chrome not installed" if line.startswith("NOCHROME") else "CDN libraries did not load: " + line[6:140]
				return None, reason
			if line.startswith("CHROME "):
				_, pid, profile = line.split(" ", 2)
				_CHROMES[int(pid)] = profile
			elif line == "CHANGE":
				D.fixture().cli("t-add", "--title", MARKER, "refresh text", check=True)
				with open(os.path.join(D.fixture().TMP, MASTER_SESSION + ".jsonl"), "a", encoding="utf-8") as transcript:
					transcript.write(_master_model_request("claude-opus-5-5"))
				p.stdin.write(b"changed\n")
				p.stdin.flush()
			elif line.startswith(("PASS ", "FAIL ")):
				rows.append(line)
		code = p.wait(10)
	finally:
		timer.cancel()
		itlib.kill(p)
		end_chromes()
	if code or not rows:
		err = "no output: " + p.stderr.read().decode("utf-8", "replace")[-300:]
		return [], err
	if getattr(itlib, "VERBOSE", False):
		print("  Browser fixture: " + base + "\n" + "\n".join("  " + row for row in rows))
	return rows, None


def _chrome_gone():
	"""Check that a terminated or killed browser run leaves no Chrome and no profile behind (PASS, SKIP without node or Chrome)."""
	import itlib
	import time
	node = shutil.which("node")
	if not node:
		return "SKIP", "node not installed"
	path = os.path.join(itlib.TMP, "dash_browser_kill.mjs")
	with open(path, "w", encoding="utf-8") as f:
		f.write(SCRIPT)
	detail = []
	for how in ("SIGTERM", "SIGKILL"):
		p = itlib.spawn([node, path, "http://127.0.0.1:9/", MARKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
		line = p.stdout.readline().decode("utf-8", "replace").strip()
		if line.startswith("NOCHROME"):
			return "SKIP", "Chrome not installed"
		assert line.startswith("CHROME "), "no CHROME line: " + line
		_, pid, profile = line.split(" ", 2)
		pid = int(pid)
		for _ in range(50):	# Chrome writes DevToolsActivePort once it runs
			if os.path.exists(os.path.join(profile, "DevToolsActivePort")):
				break
			time.sleep(0.2)
		p.send_signal(getattr(signal, how))
		p.wait(10)
		if how == "SIGKILL":	# node cannot clean up after SIGKILL: the Python side does it from the reported pid
			_CHROMES[pid] = profile
			end_chromes()
		for _ in range(30):
			try:
				os.killpg(pid, 0)
			except OSError:
				break
			time.sleep(0.2)
		else:
			D.tkit.signal_fixture(pid, signal.SIGKILL, profile, group=True)
			return "FAIL", "Chrome group %d still alive after %s" % (pid, how)
		if os.path.exists(profile):
			shutil.rmtree(profile, ignore_errors=True)
			return "FAIL", "profile %s left after %s" % (profile, how)
		detail.append(how)
	return "PASS", "no Chrome or profile left after " + " and ".join(detail)


def _group(pattern, view_only=False):
	"""Build a check passing when every browser result whose name contains PATTERN passed (SKIP without node, Chrome or CDN)."""
	def run():
		"""Evaluate the browser results of one topic."""
		rows, err = _run_browser(view_only)
		if rows is None:
			return "SKIP", err
		if err:
			return "FAIL", err
		if any(ln.startswith(("FAIL browser run", "FAIL view browser run")) for ln in rows):
			return "FAIL", next(ln for ln in rows if ln.startswith(("FAIL browser run", "FAIL view browser run")))
		mine = [ln for ln in rows if pattern in ln.split(" | ")[0]]
		assert mine, "no browser results for " + pattern
		bad = [ln for ln in mine if ln.startswith("FAIL")]
		if bad:
			return "FAIL", "; ".join(b[5:220] for b in bad[:3]) + (" (+%d more)" % (len(bad) - 3) if len(bad) > 3 else "")
		return "PASS", "%d browser results" % len(mine)
	run.time_limit = 400	# the one shared browser run needs about two minutes, its own timer ends it at 300 s
	run.fixture_group = ("browser", view_only)
	return run


CHECKS = [
	("dashboard_browser_no_leftover_chrome", _chrome_gone),
	("dashboard_browser_panels", _group("panel")),
	("dashboard_browser_layout", _group("default layout")),
	("dashboard_browser_errors", _group("error")),
	("dashboard_browser_overflow", _group("overflow")),
	("dashboard_browser_projects", _group("project selector")),
	("dashboard_browser_decision_export", _group("decision export")),
	("dashboard_browser_home_name", _group("home name")),
	("dashboard_browser_master_model", _group("master model warning")),
	("dashboard_browser_reply_asks", _group("reply asks")),
	("dashboard_browser_compactions", _group("compaction history")),
	("dashboard_browser_fast_copies", _group("fast copies")),
	("dashboard_browser_save_note", _group("save note")),
	("dashboard_browser_token_totals", _group("token totals")),
	("dashboard_browser_limits", _group("limits")),
	("dashboard_browser_recurring", _group("recurring row")),
	("dashboard_browser_task_bars", _group("task progress bar")),
	("dashboard_browser_question_read", _group("read receipt")),
	("dashboard_browser_question_title", _group("question title")),
	("dashboard_browser_question_search", _group("question search")),
	("dashboard_browser_question_pictures", _group("question pictures")),
	("dashboard_browser_refresh", _group("refresh")),
	("dashboard_browser_question_continuous", _group("question continuous")),
	("dashboard_browser_quick_filter", _group("quick filter")),
	("dashboard_browser_view", _group("view", view_only=True)),
]
