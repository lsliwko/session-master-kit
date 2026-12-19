"""Headless Chrome check of the dashboard guided tour: every step forward and back, Escape, a hidden panel, two viewports, both themes.

Chrome is driven over the DevTools protocol by a Node script with no npm packages. Skips without Node, Chrome or the CDN libraries.
SMK_TOUR_SCREENSHOTS=DIR keeps one picture per step (`WIDTH-THEME-STEP.png`)."""
import hashlib
import os
import shutil
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib as D  # noqa: E402
import itlib  # noqa: E402

SCRIPT = r"""
// Usage: node tour.mjs URL. Prints `PASS|FAIL name | detail`; `NOCHROME` / `NOCDN` when the page cannot be checked.
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const url = process.argv[2];
const shots = process.env.SMK_TOUR_SCREENSHOTS;
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(3); }
const profile = mkdtempSync(join(tmpdir(), 'smk-tour-'));
const chrome = spawn(chromePath, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', '--disable-background-networking', '--disable-gpu', 'about:blank'], { stdio: 'ignore', detached: true });
function endChrome() {
  try { process.kill(-chrome.pid, 'SIGKILL'); } catch (_) { try { chrome.kill('SIGKILL'); } catch (_) {} }
  try { rmSync(profile, { recursive: true, force: true }); } catch (_) {}
}
process.on('exit', endChrome);
for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(sig, () => { endChrome(); process.exit(1); });
const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws; let seq = 0; const pending = new Map(); let loads = 0; let errors = [];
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
  for (let t = 0; t < ms; t += 100) { if (await js(expr) === true) return true; await sleep(100); }
  return false;
}
async function key(value, virtual, code = value) {
  const fields = { key: value, code, windowsVirtualKeyCode: virtual };
  await send('Input.dispatchKeyEvent', { type: 'keyDown', text: value === 'Enter' ? '\r' : '', ...fields });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', ...fields });
}
const KEYS = { right: ['ArrowRight', 39], left: ['ArrowLeft', 37], esc: ['Escape', 27], enter: ['Enter', 13] };
const press = k => key(KEYS[k][0], KEYS[k][1]);
async function open(w, h, theme) {
  await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: theme }] });
  errors = []; loads = 0;
  await send('Page.navigate', { url });
  for (let t = 0; t < 20000 && loads < 1; t += 100) await sleep(100);
  if (!await waitFor(`!!window.Alpine && !!document.querySelector('[data-panel="tasks"] .list-group-item')`, 20000)) return false;
  await js(`document.documentElement.dataset.bsTheme = '${theme}'`);
  const size = await js(`[innerWidth, innerHeight].join('x')`);
  check(`${w}x${h} ${theme} viewport size`, size === `${w}x${h}`, size);
  return true;
}
// The state the tour must leave alone.
const STATE = `JSON.stringify({scroll: [scrollX, scrollY], menu: Alpine.$data(document.body).menuOpen, layout: Alpine.$data(document.body).layout, theme: Alpine.$data(document.body).theme})`;
const CARD = `(() => { const c = document.querySelector('.tour-card'); return c ? JSON.stringify({title: c.querySelector('.tour-title').textContent, text: c.querySelector('.tour-text').textContent, count: c.querySelector('.tour-count').textContent, next: c.querySelector('.btn-primary').textContent}) : ''; })()`;
// Card inside the viewport, ring shown and not overlapped by the card.
const GEOMETRY = `(() => {
  const c = document.querySelector('.tour-card').getBoundingClientRect(), g = document.querySelector('.tour-ring'), r = g.getBoundingClientRect();
  const inside = c.left >= 0 && c.top >= 0 && c.right <= innerWidth + 0.5 && c.bottom <= innerHeight + 0.5;
  const shown = g.style.display === 'block' && r.width > 0 && r.height > 0;
  const overlap = Math.min(c.right, r.right) - Math.max(c.left, r.left) > 1 && Math.min(c.bottom, r.bottom) - Math.max(c.top, r.top) > 1;
  return JSON.stringify({sy: scrollY, ch: document.querySelector('.tour-card').offsetHeight, tr: JSON.stringify(document.querySelector(window.TOURSEL || '#nope')?.getBoundingClientRect()), inside, shown, overlap, ring: [r.left, r.top, r.width, r.height].map(Math.round), card: [c.left, c.top, c.width, c.height].map(Math.round)});
})()`;
async function shot(w, theme, i) {
  if (!shots) return;
  await sleep(350);
  const s = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  writeFileSync(join(shots, `${w}-${theme}-${String(i).padStart(2, '0')}.png`), Buffer.from(s.result.data, 'base64'));
}
async function openMenu(w) {
  if (w <= 576) await js(`Alpine.$data(document.body).menuOpen || document.querySelector('.menu-toggle').click()`);
  await sleep(200);
}
async function start(w) {
  await openMenu(w);
  return js(`(() => { const b = document.querySelector('.tour-button'); if (!b || !b.getClientRects().length) return false; b.focus(); b.click(); return true; })()`);
}

async function tour(w, h, theme) {
  const name = `${w}x${h} ${theme}`;
  if (!await open(w, h, theme)) { check(name + ' page loads', false); return; }
  await js(`window.scrollTo(0, 120)`);
  await openMenu(w);
  const before = await js(STATE);
  check(name + ' button is shown', await js(`(() => { const b = document.querySelector('.tour-button'); if (!b || !b.getClientRects().length) return false; b.focus(); b.click(); return true; })()`));
  check(name + ' tour card opens', await waitFor(`!!document.querySelector('.tour-card')`, 3000));
  const card = await js(`(() => { const c = document.querySelector('.tour-card'); return c && c.getAttribute('role') === 'dialog' && !!c.getAttribute('aria-labelledby') && document.activeElement && c.contains(document.activeElement); })()`);
  check(name + ' card is a dialog and holds the focus', card === true);
  const seen = [];
  for (let i = 1; i < 30; i++) {
    await sleep(400);
    const c = JSON.parse(await js(CARD) || 'null');
    if (!c) break;
    await js(`window.TOURSEL = ${JSON.stringify(['#top','.needs-strip','[data-panel="questions"]','[data-panel="tasks"]','[data-panel="context"]','[data-panel="providers"]','[data-panel="usage-recent"]','#top .ms-auto'][i - 1])}`);
    const g = JSON.parse(await js(GEOMETRY));
    seen.push(c.title);
    check(`${name} step ${i} "${c.title}" fits`, g.inside && g.shown && !g.overlap && c.count === `${i} of ${c.count.split(' of ')[1]}` && c.text.length <= 160, JSON.stringify(g) + ' ' + c.count);
    if (!/^\d+ of \d+$/.test(c.count)) check(name + ' counter format', false, c.count);
    await shot(w, theme, i);
    if (i === 3) {	// back and forward again
      await press('left'); await sleep(400);
      const b = JSON.parse(await js(CARD));
      check(name + ' Left goes back', b.count.startsWith('2 of'), b.count);
      await press('right'); await sleep(400);
    }
    if (c.next === 'Done') { await press('enter'); break; }
    await press(i % 2 ? 'right' : 'enter');
  }
  await sleep(300);
  check(name + ' every panel step ran', seen.length >= 7, seen.join(' | '));
  check(name + ' tour ends and removes its parts', await js(`!document.querySelector('.tour-card, .tour-ring, .tour-dim')`));
  check(name + ' focus returns to the button', await js(`document.activeElement === document.querySelector('.tour-button')`));
  const after = await js(STATE);
  check(name + ' scroll, menu, layout and theme are as before', after === before, before + ' -> ' + after);
  check(name + ' no console errors', errors.length === 0, errors.join(' ; ').slice(0, 300));
}

async function buttonLook(w, h, theme) {
  const name = `${w}x${h} ${theme}`;
  if (!await open(w, h, theme)) { check(name + ' page loads', false); return; }
  await openMenu(w);
  const m = JSON.parse(await js(`(() => {
    const t = document.querySelector('.tour-button'), r = [...document.querySelectorAll('#top .btn')].find(b => b.textContent.trim() === 'Refresh');
    const tb = t.getBoundingClientRect(), rb = r.getBoundingClientRect(), l = t.querySelector('.tour-label'), lr = l.getBoundingClientRect();
    const inner = lr.width ? lr : t.querySelector('svg').getBoundingClientRect();
    return JSON.stringify({th: tb.height, rh: rb.height, tf: getComputedStyle(l).fontSize, rf: getComputedStyle(r).fontSize, dy: Math.abs((inner.top + inner.bottom) / 2 - (tb.top + tb.bottom) / 2), box: [tb.left, tb.top, tb.width, tb.height]});
  })()`));
  check(name + ' Tour button is as tall as Refresh', Math.abs(m.th - m.rh) <= 1, `${m.th} vs ${m.rh}`);
  check(name + ' label has the font size of Refresh', m.tf === m.rf, `${m.tf} vs ${m.rf}`);
  check(name + ' label is vertically centred', m.dy <= 1.5, String(m.dy));
  if (shots) {
    const s = await send('Page.captureScreenshot', { format: 'png', clip: { x: Math.max(0, m.box[0] - 150), y: Math.max(0, m.box[1] - 20), width: 360, height: m.box[3] + 40, scale: 3 } });
    writeFileSync(join(shots, `button-${w}-${theme}.png`), Buffer.from(s.result.data, 'base64'));
  }
}

async function escapeAndHidden(w, h, theme) {
  const name = `${w}x${h} ${theme}`;
  if (!await open(w, h, theme)) { check(name + ' page loads', false); return; }
  const full = await (async () => { await start(w); await sleep(300); const n = Number((await js(CARD)).match(/of (\d+)/)[1]); await press('esc'); return n; })();
  check(name + ' Escape closes', await waitFor(`!document.querySelector('.tour-card')`, 2000));
  // a hidden panel is skipped (only its element is hidden: no data, setting or layout changes)
  await js(`document.querySelector('[data-panel="providers"]').style.display = 'none'`);
  await start(w); await sleep(300);
  const titles = [];
  for (let i = 0; i < 30; i++) {
    const c = JSON.parse(await js(CARD) || 'null');
    if (!c) break;
    titles.push(c.title);
    if (i === 0) check(name + ' hidden panel: one step less', Number(c.count.match(/of (\d+)/)[1]) === full - 1, c.count + ' vs ' + full);
    await press('right'); await sleep(120);
  }
  check(name + ' hidden panel is skipped', titles.length > 0 && !titles.includes('Providers and quota'), titles.join(' | '));
  check(name + ' no console errors', errors.length === 0, errors.join(' ; ').slice(0, 300));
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
  await send('Page.navigate', { url });
  for (let t = 0; t < 20000 && loads < 1; t += 100) await sleep(100);
  if (!await waitFor(`!!window.Alpine && !!window.bootstrap && !!window.echarts`, 15000)) { console.log('NOCDN libraries did not load'); }
  else {
    for (const theme of ['dark', 'light']) { await tour(1280, 720, theme); await tour(390, 844, theme); }
    for (const theme of ['dark', 'light']) for (const [w, h] of [[1280, 720], [800, 720], [390, 844]]) await buttonLook(w, h, theme);
    await escapeAndHidden(1280, 720, 'dark');
    await escapeAndHidden(390, 844, 'light');
  }
} catch (e) {
  console.log('FAIL tour browser run | ' + e.message);
} finally {
  ws?.close();
  endChrome();
  process.exit(0);
}
"""


def _state_digest(root):
	"""A hash of the content of every file below ROOT, by path."""
	out = {}
	for base, dirs, files in os.walk(root):
		for name in files:
			path = os.path.join(base, name)
			try:
				with open(path, "rb") as f:
					out[path] = hashlib.sha256(f.read()).hexdigest()
			except OSError:
				pass
	return out


def _c_tour():
	"""The tour runs through all steps in both viewports and themes without changing the page state or any state file."""
	node = shutil.which("node")
	if not node:
		return "SKIP", "node not installed"
	# Keep periodic watchdog writes out of the fixture while comparing the full state tree.
	with patch.dict(os.environ, SESSION_MASTER_NO_TASK_LOOP="1"):
		base = D.server()
		fix = D.fixture()
	script = os.path.join(itlib.TMP, "dash_tour.mjs")
	with open(script, "w", encoding="utf-8") as f:
		f.write(SCRIPT)
	D.get("/api/v2/meta")
	before = _state_digest(fix.STATE)
	p = itlib.spawn([node, script, base + "/"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	try:
		out, err = p.communicate(timeout=240)
	except subprocess.TimeoutExpired:
		itlib.kill(p)
		return "FAIL", "browser run timed out"
	text = out.decode("utf-8", "replace")
	if "NOCHROME" in text:
		return "SKIP", "Chrome not installed"
	if "NOCDN" in text:
		return "SKIP", "dashboard libraries not reachable"
	rows = [r for r in text.splitlines() if r.startswith(("PASS", "FAIL"))]
	bad = [r for r in rows if r.startswith("FAIL")]
	after = _state_digest(fix.STATE)
	background = (".lock", ".flock", ".lease", ".guard", "-shm", "-wal", ".db")	# the server and the task loop write these on their own
	changed = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p) and not p.endswith(background) and not os.path.basename(p).startswith(("task-loop", "master-inbox")))
	if not rows:
		return "FAIL", "no result lines: " + err.decode("utf-8", "replace")[-300:]
	if bad and os.environ.get("SMK_TOUR_VERBOSE"):
		print("\n".join(bad))
	if bad:
		return "FAIL", "; ".join(b[5:240] for b in bad[:3]) + (" (+%d more)" % (len(bad) - 3) if len(bad) > 3 else "")
	if bad and os.environ.get("SMK_TOUR_VERBOSE"):
		print("\n".join(bad))
	if changed:
		return "FAIL", "state files changed during the tour: " + ", ".join(os.path.basename(p) for p in changed[:5])
	return "PASS", "%d browser results, no state file changed" % len(rows)


_c_tour.time_limit = 300

CHECKS = [("dashboard_tour_browser", _c_tour)]
