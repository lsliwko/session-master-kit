"""Integration check of the dashboard page (served at /) in a real headless Chrome: panels rendered with fixture data, no script or console error, no horizontal overflow at two window sizes, one refresh shows a changed task.

Chrome is driven over the DevTools protocol by a small Node script (embedded below, written to a temp file); no npm packages. SKIP without node, Chrome or the CDN libraries."""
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
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

const url = process.argv[2];
const marker = process.argv[3];
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(3); }
const port = 9600 + Math.floor(Math.random() * 300);
const profile = mkdtempSync(join(tmpdir(), 'smk-browser-'));
const chrome = spawn(chromePath, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, '--no-first-run', '--disable-gpu', 'about:blank'], { stdio: 'ignore' });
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

try {
  let target;
  for (let i = 0; i < 60 && !target; i++) {
    await sleep(200);
    try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page'); } catch (_) {}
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

  const loaded = await open(1280, 720);
  const notice = await js(`(() => { const n = document.getElementById('cdn-notice'); return n && !n.hidden ? n.textContent : ''; })()`);
  if (notice) { console.log('NOCDN ' + notice); process.exit(4); }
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
    check(`${L}: no script or console error`, errors.length === 0, errors.slice(0, 3).join(' ; '));
    const wideRaw = await js(`JSON.stringify({doc: document.documentElement.scrollWidth, win: window.innerWidth,
      sticking: Array.from(document.querySelectorAll('body *')).filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.right > window.innerWidth + 1 && !e.closest('.table-responsive, .modal, .dropdown-menu, [style*="overflow"], .panel-body'); }).slice(0, 3).map(e => e.tagName.toLowerCase() + '.' + (e.getAttribute('class') || '')).join(' ; ')})`);
    if (typeof wideRaw !== 'string') throw new Error('overflow probe failed: ' + JSON.stringify(wideRaw));
    const wide = JSON.parse(wideRaw);
    check(`${L}: no horizontal page overflow`, wide.doc <= wide.win + 1 && wide.sticking === '', `document ${wide.doc} window ${wide.win} ${wide.sticking}`);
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
} catch (e) {
  console.log('FAIL browser run | ' + e.message);
} finally {
  try { ws && ws.close(); } catch (_) {}
  chrome.kill('SIGKILL');
  try { rmSync(profile, { recursive: true, force: true }); } catch (_) {}
  process.exit(0);
}
"""


def _run_browser():
	"""Run the browser script once against the fixture server (cached); return (result lines or None, skip reason or None)."""
	if "lines" in _RESULT:
		return _RESULT["lines"], _RESULT.get("err")
	import shutil
	node = shutil.which("node")
	if not node:
		_RESULT.update(lines=None, err="node not installed")
		return None, _RESULT["err"]
	base = D.server()
	import itlib
	path = os.path.join(itlib.TMP, "dash_browser.mjs")
	with open(path, "w", encoding="utf-8") as f:
		f.write(SCRIPT)
	p = itlib.spawn([node, path, base + "/", MARKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	timer = threading.Timer(150, p.kill)
	timer.start()
	rows = []
	try:
		for raw in p.stdout:
			line = raw.decode("utf-8", "replace").rstrip()
			if line.startswith(("NOCHROME", "NOCDN")):
				p.kill()
				reason = "Chrome not installed" if line.startswith("NOCHROME") else "CDN libraries did not load: " + line[6:140]
				_RESULT.update(lines=None, err=reason)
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
		_RESULT.update(lines=[], err=err)
		return [], err
	_RESULT.update(lines=rows, err=None)
	return rows, None


def _group(pattern):
	"""Build a check passing when every browser result whose name contains PATTERN passed (SKIP without node, Chrome or CDN)."""
	def run():
		"""Evaluate the browser results of one topic."""
		rows, err = _run_browser()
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
]
