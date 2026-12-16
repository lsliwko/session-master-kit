"""Headless Chrome checks for view preferences, panel rendering with fixture data, console errors, overflow and refresh.

Chrome is driven over the DevTools protocol by a Node script with no npm packages. The view check blocks CDN requests.
Checks skip without Node or Chrome. Panel rendering also needs the CDN libraries."""
import json
import os
import shutil
import subprocess
import sys
import threading
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib as D  # noqa: E402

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
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(3); }
const profile = mkdtempSync(join(tmpdir(), 'smk-browser-'));
const chrome = spawn(chromePath, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', '--disable-background-networking', '--disable-gpu', 'about:blank'], { stdio: 'ignore' });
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
const check = (name, ok, detail = '') => console.log(`${ok ? 'PASS' : 'FAIL'} ${name} | ${detail}`);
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
      window.Alpine = { data: (_, factory) => { window.view = factory(); } };
      document.dispatchEvent(new Event('alpine:init'));
      view.meta = (await (await fetch('/api/v2/meta')).json()).data;
      view.loadLayout();
      return [view.theme, view.layout.refresh, view.layout.hidden, localStorage.getItem('smk-v2-theme')];
    })()`);
  }
  await loadView();
  check('view first visit starts with empty browser preferences', await js(`localStorage.length === 0`));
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
}

try {
  let target;
  for (let i = 0; i < 60 && !target; i++) {
    await sleep(200);
    try {
      const port = Number(readFileSync(join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]);
      if (port) target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page');
    } catch (_) {}
  }
  if (!target) throw new Error('Chrome did not start');
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise(r => ws.addEventListener('open', r));
  ws.addEventListener('message', ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
    if (m.method === 'Page.loadEventFired') loads++;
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
  const sizes = [[1280, 720], [390, 844]];
  for (const [w, h] of sizes) {
    const L = `${w}x${h}`;
    const ok = (w === 1280 && h === 720) ? loaded : await open(w, h);
    check(`${L}: page loads and fills the panels`, ok, ok ? '' : 'no task rows within 15 s');
    const ids = JSON.parse(await js(`JSON.stringify(Alpine.$data(document.body).PANELS.map(p => p.id))`));
    const shown = JSON.parse(await js(`JSON.stringify(${PANELS}.map(e => e.dataset.panel))`));
    const missing = ids.filter(id => !shown.includes(id) && !id.startsWith('usage-'));
    const usage = ids.filter(id => id.startsWith('usage-') && !shown.includes(id));
    check(`${L}: every panel is rendered`, missing.length === 0 && usage.length === 0, 'missing: ' + missing.concat(usage).join(',') + ' of ' + ids.join(','));
    const text = id => js(`(document.querySelector('[data-panel="${id}"]') || {}).innerText || ''`);
    check(`${L}: tasks panel shows the fixture tasks`, /Alpha open task/.test(await text('tasks')) && /Eta open task with tokens/.test(await text('tasks')), (await text('tasks')).slice(0, 80).replace(/\n/g, ' '));
    check(`${L}: questions panel shows the fixture questions`, /Ship it/.test(await text('questions')), (await text('questions')).slice(0, 80).replace(/\n/g, ' '));
    for (let i = 0; i < 60 && !/t2-beta-job/.test(await text('agents')); i++) await sleep(250);	// the statistics come in a later request
    check(`${L}: agents panel shows the fixture agents`, /t2-beta-job/.test(await text('agents')), (await text('agents')).slice(0, 80).replace(/\n/g, ' '));
    const bad = await js(`${PANELS}.filter(e => /NaN|undefined|\\[object/.test(e.innerText)).map(e => e.dataset.panel).join(',')`);
    check(`${L}: no NaN/undefined text in a panel`, bad === '', bad);
    const tiles = await js(`(() => {
      const r = Array.from(document.querySelectorAll('#grid > [data-panel]')).filter(e => e.offsetHeight).map(e => ({ id: e.dataset.panel, b: e.firstElementChild.getBoundingClientRect() }));
      const bad = r.filter(x => innerWidth > 576 && ![224, 464, 704, 944].includes(Math.round(x.b.height))).map(x => x.id + ' height ' + Math.round(x.b.height));
      // per column: each panel starts 16 px below the one above it (full-width panels belong to every column)
      for (const x of new Set(r.map(p => Math.round(p.b.left) + 5))) {
        const col = r.filter(p => p.b.left < x && p.b.right > x).sort((p, q) => p.b.top - q.b.top);
        for (let i = 1; i < col.length; i++) if (Math.abs(col[i].b.top - col[i - 1].b.bottom - 16) > 1) bad.push(col[i - 1].id + ' -> ' + col[i].id + ' gap ' + Math.round(col[i].b.top - col[i - 1].b.bottom));
      }
      return bad.join(', ');
    })()`);
    check(`${L}: panels ${w > 576 ? 'have a fixed height and ' : ''}stack without gaps`, tiles === '', tiles);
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
      const clipped = await js(`(${selectorLayout})()`);
      check(`${L} ${theme}: project selector layout has no clipping or overlap`, clipped === '', clipped);
      await checkMasterModelWarning(L, theme);
    }
    if (w === 1280) {
      await checkProjects();
      await checkHomeName();
    }
    await js(`document.documentElement.dataset.bsTheme = ${JSON.stringify(originalTheme)}`);
    check(`${L}: no script or console error`, errors.length === 0, errors.slice(0, 3).join(' ; '));
  }
  await open(1280, 720);
  const before = await js(`document.body.innerText.includes(${JSON.stringify(marker)})`);
  const beforeWarning = await js(`!!document.querySelector('[data-master-model-warning]')`);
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
    sqlite: ['[Fixture Home] rag/code.sqlite', '[other] rag/projects/other/code.sqlite'],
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
      const heat = option('.chart-heat')?.series?.[0].data.map(c => c.value.slice(0, 4));
      return bars && heat ? JSON.stringify([bars, heat]) : '';
    },
    ids: ${JSON.stringify(ids)}
  }`);
  const probe = expr => js(`(p => ${expr})(projectProbe)`);
  const wait = expr => waitFor(`(p => ${expr})(projectProbe)`, 3500);
  const actual = await probe(`[...document.querySelectorAll('[data-panel] .project-select')].filter(e => e.offsetWidth).map(e => e.closest('[data-panel]').dataset.panel).sort()`);
  check('project selectors cover all 15 panels', JSON.stringify(actual) === JSON.stringify([...ids].sort()), (actual || []).join(', '));
  const initial = await probe(`Object.fromEntries(p.ids.map(id => [id, p.text(id)]))`);
  const chartRanges = { 'usage-recent': '24h', 'usage-history': '7d' };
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
      await probe(`p.change(${key}, '${project}')`);
      const ready = fixtures[id] ? `${read}.includes(${JSON.stringify(include)}) && !${read}.includes(${JSON.stringify(exclude)})`
        : `${chart} === ${JSON.stringify(scopedCharts[project][id])} && ${read} !== ${JSON.stringify(initial[id])}`;
      scoped[project] = await wait(`p.select(${key}).value === '${project}' && p.top.value === '__mixed__' &&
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
    await probe(`p.change(null, '${project}')`);
    const expected = project ? Object.fromEntries(Object.entries(fixtures).filter(([, m]) => m)
      .map(([id, m]) => [id, project === 'home' ? m : [...m].reverse()])) : { ...fixtures, efficiency: ['8.0k · $0.08'] };
    const expression = `((markers, charts) => p.ids.filter(id => p.select(id).value !== '${project}' ||
      p.panel(id).classList.contains('panel-waiting') ||
      (markers[id] ? markers[id].some((marker, i) => p.text(id).includes(marker) !== (!'${project}' || i === 0)) :
        !charts[id] || p.chart(id) !== charts[id])))(${JSON.stringify(expected)}, ${JSON.stringify(scopedCharts[project])})`;
    const ok = await wait(`p.top.value === '${project}' && ${expression}.length === 0`);
    check('project selectors global ' + (project || 'All'), ok, (await probe(expression)).join(', '));
  }
}

async function checkHomeName() {
  const homepage = await js(`({
    title: document.title,
    options: [...document.querySelectorAll('.project-select option[value="home"]')].map(e => e.textContent),
    task: [...document.querySelectorAll('[data-panel="tasks"] .list-group-item')].find(e => e.innerText.includes('Alpha open task')).innerText,
    question: [...document.querySelectorAll('[data-panel="questions"] .list-group-item')].find(e => e.innerText.includes('Ship it')).innerText,
  })`);
  check('home name in dashboard title, selectors and existing rows',
    homepage.title.includes('Fixture Home') && homepage.options.length === 16 && homepage.options.every(x => x.includes('Fixture Home')) &&
    homepage.task.includes('Fixture Home') && homepage.question.includes('Fixture Home'), JSON.stringify(homepage).slice(0, 350));
  for (const [panel, button] of [['tasks', '+ Add task'], ['questions', '+ Add question']]) {
    await js(`[...document.querySelectorAll('[data-panel="${panel}"] button')].find(e => e.textContent.trim() === '${button}').click()`);
    const selected = await waitFor(`[...document.querySelectorAll('.modal.show select')].some(e => e.selectedOptions[0]?.textContent === 'Fixture Home')`, 2500);
    check('home name defaults in ' + button + ' dialog', selected);
    await js(`document.querySelector('.modal.show .btn-close').click()`);
    await waitFor(`!document.querySelector('.modal.show')`, 2500);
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


def _project_files(f):
	"""Give both registered projects distinguishable fixture data in every scoped panel."""
	ledger = f.ENV["MASTER_LEDGER_FILE"]
	with open(ledger, encoding="utf-8") as stream:
		events = [json.loads(line) for line in stream if line.strip()]
	for event in events:
		event["project_id"] = "other" if event.get("kind") in ("t", "q") and str(event.get("id")) == "2" else "home"
	procs_path = os.path.join(f.STATE, "procs.json")
	with open(procs_path, encoding="utf-8") as stream:
		procs = json.load(stream)
	running = next(row for row in procs if row.get("agent") == "t9-running-job")
	procs.append(dict(running, agent="other-running-job", tasks=[2], project_id="other"))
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
		os.path.join(f.KIT, "session-master-config.json"): json.dumps(dict(f.CONFIG, project_name="Fixture Home", projects={"other": {"folder": "../other"}})),
		ledger: f.jsonl_text(events),
		procs_path: json.dumps(procs),
		os.path.join(f.STATE, "session-stats.jsonl"): f.jsonl_text(stats),
		os.path.join(f.STATE, "dashboard-view-settings.json"): None,
		lock_path: json.dumps(lock),
		os.path.join(f.TMP, MASTER_SESSION + ".jsonl"): _master_model_request("claude-sonnet-5-5"),
		os.path.join(f.STATE, "token-ledger.jsonl"): f.jsonl_text([
			dict(project_id=p, provider="claude", agent=job, model=model, result="good", tokens=n)
			for p, job, model, n in [("home", "t5-eps-job", "claude-sonnet-5-5", 5000), ("other", "t2-beta-job", "claude-opus-5-5", 1000)]]),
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
		os.makedirs(os.path.dirname(index), exist_ok=True)
		shutil.copyfile(os.path.join(f.STATE, "rag", "code.sqlite"), index)
		D.stop_server()
		try:
			with f.changed_files(_project_files(f)), patch.dict(f.ENV, CLAUDE_TRANSCRIPTS_DIR=f.TMP):
				try:
					rows, err = _browser(node, False)
				finally:
					D.stop_server()
		finally:
			os.unlink(index)
	result.update(lines=rows, err=err)
	return rows, err


def _browser(node, view_only):
	"""Drive Chrome against the current fixture server."""
	base = D.server()
	import itlib
	path = os.path.join(itlib.TMP, "dash_browser.mjs")
	with open(path, "w", encoding="utf-8") as f:
		f.write(SCRIPT)
	args = [node, path, base + "/", MARKER] + (["--view-only"] if view_only else [])
	p = itlib.spawn(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	timer = threading.Timer(150, p.kill)
	timer.start()
	rows = []
	try:
		for raw in p.stdout:
			line = raw.decode("utf-8", "replace").rstrip()
			if line.startswith(("NOCHROME", "NOCDN")):
				p.wait(10)
				reason = "Chrome not installed" if line.startswith("NOCHROME") else "CDN libraries did not load: " + line[6:140]
				return None, reason
			if line == "CHANGE":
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
	if code or not rows:
		err = "no output: " + p.stderr.read().decode("utf-8", "replace")[-300:]
		return [], err
	if getattr(itlib, "VERBOSE", False):
		print("  Browser fixture: " + base + "\n" + "\n".join("  " + row for row in rows))
	return rows, None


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
	return run


CHECKS = [
	("dashboard_browser_panels", _group("panel")),
	("dashboard_browser_errors", _group("error")),
	("dashboard_browser_overflow", _group("overflow")),
	("dashboard_browser_projects", _group("project selector")),
	("dashboard_browser_home_name", _group("home name")),
	("dashboard_browser_master_model", _group("master model warning")),
	("dashboard_browser_refresh", _group("refresh")),
	("dashboard_browser_view", _group("view", view_only=True)),
]
