"""Headless Chrome checks for view preferences, panel rendering with fixture data, console errors, overflow and refresh.

Chrome is driven over the DevTools protocol by a Node script with no npm packages. The view check blocks CDN requests.
Checks skip without Node or Chrome. Panel rendering also needs the CDN libraries."""
import os
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib as D  # noqa: E402

MARKER = "Refresh marker task"
_RESULT = {}

SCRIPT = r"""
// Usage: node dash_browser.mjs URL. Prints `PASS|FAIL name | detail`; `NOCHROME` / `NOCDN reason` when the page cannot be checked.
// After the load checks it prints `CHANGE` and waits for a line on stdin (the fixture was changed), then refreshes once.
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

const url = process.argv[2];
const marker = process.argv[3];
const viewOnly = process.argv.includes('--view-only');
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
    }
    await js(`document.documentElement.dataset.bsTheme = ${JSON.stringify(originalTheme)}`);
    check(`${L}: no script or console error`, errors.length === 0, errors.slice(0, 3).join(' ; '));
  }
  await open(1280, 720);
  const before = await js(`document.body.innerText.includes(${JSON.stringify(marker)})`);
  console.log('CHANGE');
  const answer = await lines.next();
  await js(`window.__noReload = true`);
  await js(`Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === 'Refresh').click()`);
  const seen = await waitFor(`document.body.innerText.includes(${JSON.stringify(marker)})`, 10000);
  const same = await js(`window.__noReload === true`);
  check('refresh shows the changed task without a reload', before === false && seen && same === true, `before ${before}, after ${seen}, same page ${same}, reply ${answer.value}`);
  check('changed page: no script or console error', errors.length === 0, errors.slice(0, 3).join(' ; '));
}
"""


def _run_browser(view_only=False):
	"""Run the browser script once against the fixture server (cached); return (result lines or None, skip reason or None)."""
	result = _RESULT.setdefault(view_only, {})
	if "lines" in result:
		return result["lines"], result.get("err")
	import shutil
	node = shutil.which("node")
	if not node:
		result.update(lines=None, err="node not installed")
		return None, result["err"]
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
				result.update(lines=None, err=reason)
				return None, reason
			if line == "CHANGE":
				D.fixture().cli("t-add", "--title", MARKER, "refresh text", check=True)
				p.stdin.write(b"changed\n")
				p.stdin.flush()
			elif line.startswith(("PASS ", "FAIL ")):
				rows.append(line)
		p.wait(10)
	finally:
		timer.cancel()
		itlib.kill(p)
	if not rows:
		err = "no output: " + p.stderr.read().decode("utf-8", "replace")[-300:]
		result.update(lines=[], err=err)
		return [], err
	result.update(lines=rows, err=None)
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
	("dashboard_browser_refresh", _group("refresh")),
	("dashboard_browser_view", _group("view", view_only=True)),
]
