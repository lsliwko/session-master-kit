"""Headless Chrome check of the dashboard panel "Machines and queue": cards, queue order, buttons, the cancel question, the log, the empty and
fault states, at 1280 px in both themes and by keyboard. The browser answers /api/v2/queue itself with example data. Skips without Node,
Chrome or the CDN libraries. SMK_QUEUE_SCREENSHOTS=DIR keeps pictures of the whole panel (`panel-WIDTH-THEME.png`)."""
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import itlib  # noqa: E402

SCRIPT = r"""
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const url = process.argv[2], example = JSON.parse(readFileSync(process.argv[3], 'utf8'));
const shots = process.env.SMK_QUEUE_SCREENSHOTS;
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(3); }
const profile = mkdtempSync(join(tmpdir(), 'smk-queue-'));
const chrome = spawn(chromePath, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', '--disable-background-networking', '--disable-gpu', 'about:blank'], { stdio: 'ignore', detached: true });
function endChrome() {
  try { process.kill(-chrome.pid, 'SIGKILL'); } catch (_) { try { chrome.kill('SIGKILL'); } catch (_) {} }
  try { rmSync(profile, { recursive: true, force: true }); } catch (_) {}
}
process.on('exit', endChrome);
for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(sig, () => { endChrome(); process.exit(1); });
const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws; let seq = 0; const pending = new Map(); let loads = 0; let errors = [];
let answer = example, status = 200, posted = [], reads = 0, spans = [];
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
const check = (name, ok, detail = '') => console.log(`${ok ? 'PASS' : 'FAIL'} ${name} | ${String(detail).replace(/\s+/g, ' ').slice(0, 400)}`);
async function waitFor(expr, ms = 10000) {
  for (let t = 0; t < ms * 5; t += 100) { if (await js(expr) === true) return true; await sleep(100); }
  return false;
}
// The queue of the check: the browser answers its requests, the rest goes to the real server.
function fake(p) {
  const u = new URL(p.request.url);
  let code = status, data = answer;
  if (p.request.method === 'POST') { posted.push(JSON.parse(p.request.postData)); code = 200; data = { message: 'done' }; }
  else if (u.pathname.endsWith('/log')) { code = 200; data = { job: 9, text: 'log of job ' + u.searchParams.get('job') + '\nall 120 tests passed' }; }
  else { reads++; spans.push(u.searchParams.get('range')); }
  const body = JSON.stringify(code === 200 ? { ok: true, data, version: 'x' } : { ok: false, error: { code: 'not_found', message: 'no such API resource' } });
  send('Fetch.fulfillRequest', { requestId: p.requestId, responseCode: code, responseHeaders: [{ name: 'Content-Type', value: 'application/json' }], body: Buffer.from(body).toString('base64') });
}
const PANEL = `document.querySelector('[data-panel="queue"]')`;
const IN = sel => `${PANEL}.querySelector('${sel}')`;
const seen = sel => `(() => { const e = ${IN(sel)}; return !!e && e.getClientRects().length > 0; })()`;
const text = sel => js(`(${IN(sel)}?.innerText || '').replace(/\\s+/g, ' ')`);
const dialog = `document.getElementById('dlg').classList.contains('show')`;
const refresh = () => js(`Alpine.$data(document.body).refresh().then(() => true)`);
async function open(theme) {
  errors = []; loads = 0;
  await send('Page.navigate', { url });
  for (let t = 0; t < 20000 && loads < 1; t += 100) await sleep(100);
  await waitFor(`!!window.Alpine && !!${PANEL}`, 30000);
  await js(`${PANEL}?.scrollIntoView()`);	// a panel off the screen asks for nothing
  const ok = await waitFor(`!!${IN('[data-job="11"]')}`, 30000);
  await js(`document.documentElement.dataset.bsTheme = '${theme}'`);
  return ok;
}
async function button(sel) {
  await js(`${IN(sel)}.click()`);
  await sleep(100);
}
async function dialogButton(sel) {
  await waitFor(dialog, 5000);
  await sleep(400);
  await js(`document.querySelector('#dlg ${sel}').click()`);
  await waitFor(`!${dialog}`, 5000);
  await sleep(300);
}
async function key(name, code, keyCode, extra = {}) {
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: name, code, windowsVirtualKeyCode: keyCode, ...extra });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: name, code, windowsVirtualKeyCode: keyCode });
}
async function picture(name) {
  if (!shots) return;
  // The whole panel: on the page it has its chosen height and scrolls.
  await js(`(() => { const p = ${PANEL}; p.style.gridRow = 'auto'; p.querySelector('.card').style.height = 'auto'; const b = p.querySelector('.panel-body'); b.style.flex = 'none'; b.style.overflow = 'visible'; b.style.background = 'none'; p.parentElement.style.gridAutoRows = 'auto'; })()`);
  await sleep(500);
  const r = await js(`(() => { const e = ${PANEL}.querySelector('.card'); e.scrollIntoView(); const b = e.getBoundingClientRect(); return JSON.stringify([b.left + scrollX, b.top + scrollY, b.width, b.height]); })()`);
  const [x, y, width, height] = JSON.parse(r);
  const s = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x, y, width, height, scale: 1 } });
  writeFileSync(join(shots, name + '.png'), Buffer.from(s.result.data, 'base64'));
}

async function run(w, h, theme) {
  const name = `${w} ${theme}`;
  answer = structuredClone(example); status = 200; posted = [];
  await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
  if (!await open(theme)) { check(name + ' panel shows the queue', false, await text('.card-body') + errors.join('; ')); return; }
  const cards = JSON.parse(await js(`JSON.stringify(Array.from(${PANEL}.querySelectorAll('[data-machine]'), m => [m.dataset.machine, m.querySelector('[data-state]').innerText, m.querySelector('[data-pause]').innerText, m.innerText.replace(/\\s+/g, ' ')]))`));
  check(name + ' cards: states and buttons', JSON.stringify(cards.map(c => c.slice(0, 3))) === JSON.stringify([['box', 'Busy', 'Pause'], ['desk', 'Free', 'Pause'], ['mini', 'Too full', 'Pause'], ['shelf', 'Offline', 'Pause'], ['spare', 'Paused', 'Resume']]), JSON.stringify(cards.map(c => c.slice(0, 3))));
  check(name + ' cards: numbers, reasons, running jobs', cards[0][3].includes('6.80 of 8.00 allowed') && cards[0][3].includes('12.50 of 16.00 GB') && cards[0][3].includes('180.00 GB (needs 20.00)') && cards[0][3].includes('2 of 2')
    && /Running: Test pack, Python 3\.12 · \d+m/.test(cards[0][3]) && cards[2][3].includes('The disk is too full') && cards[2][3].includes('Used only when no other machine can.') && /Last seen 20\d\d-/.test(cards[3][3]) && !cards[3][3].includes('Load'), JSON.stringify(cards.map(c => c[3])));
  check(name + ' no warning on a healthy queue', !await js(seen('[data-queue-fault]')) && !await js(seen('[data-queue-paused]')) && !await js(seen('[data-queue-down]')) && !await js(seen('[data-queue-nomachines]')) && !await js(seen('[data-queue-empty]')), await text('.card-body'));
  await waitFor(seen('[data-queue-use]'), 8000);
  const use = await text('[data-use="box"]');
  check(name + ' use of the machines: processor hours, finding, curves', use.includes('Used today: 61.5 of 96 processor hours, 12.3 idle while jobs waited')
    && use.includes('slow disk') && use.includes('SSD nvme0n1, KB/s') && await js(`${IN('[data-use="box"]')}.querySelectorAll('path.use-line').length`) === 7, use);
  await button('[data-range="7d"]');
  await sleep(300);
  check(name + ' another range is asked for', await js(`${IN('[data-range="7d"]')}.getAttribute('aria-pressed')`) === 'true' && spans.includes('7d'), spans.join());
  const order = await js(`Array.from(${PANEL}.querySelectorAll('[data-job]'), j => j.dataset.job).join()`);
  check(name + ' queue order', order === '11,12,13,15,14,10,9,8,7', order);
  const buttons = await js(`Array.from(${PANEL}.querySelectorAll('[data-job]'), j => j.dataset.job + ':' + Array.from(j.querySelectorAll('.btn-list button')).filter(b => b.getClientRects().length).map(b => b.innerText).join('+')).join()`);
  check(name + ' buttons of each row', buttons === '11:Cancel,12:Cancel,13:Cancel,15:To the front+Cancel,14:To the front+Cancel,10:Run again,9:Run again,8:Run again,7:Run again', buttons);
  const why = await text('[data-job="14"]');
  check(name + ' why a job waits and where it may run', why.includes('Waits: a place on a machine that may run it') && why.includes('May run on: Test box') && why.includes('Not on Desk computer: it needs Linux')
    && (await text('[data-job="15"]')).includes('No machine may run it now.'), why);
  const wide = await js(`[${PANEL}.querySelector('.panel-body'), ...${PANEL}.querySelectorAll('[data-machine], [data-job]')].filter(e => e.scrollWidth > e.clientWidth + 1).length + (document.documentElement.scrollWidth > innerWidth ? 100 : 0)`);
  check(name + ' nothing sticks out sideways', wide === 0, String(wide));

  await button('[data-job="11"] [data-cancel]');
  check(name + ' cancel asks', await waitFor(dialog, 5000) && (await js(`document.getElementById('dlg').innerText`)).includes('Test pack, Python 3.12') && posted.length === 0);
  await dialogButton('.modal-footer [data-bs-dismiss]');
  check(name + ' keep it sends nothing', posted.length === 0, JSON.stringify(posted));
  await button('[data-job="11"] [data-cancel]');
  await dialogButton('.modal-footer .btn-primary');
  await sleep(500);
  await button('[data-job="14"] [data-first]');
  await waitFor(`!${IN('[data-job="10"] [data-retry]')}.disabled`, 5000);
  await button('[data-job="10"] [data-retry]');
  await waitFor(`!${IN('[data-machine="box"] [data-pause]')}.disabled`, 5000);
  await button('[data-machine="box"] [data-pause]');
  await waitFor(`!${IN('[data-machine="spare"] [data-pause]')}.disabled`, 5000);
  await button('[data-machine="spare"] [data-pause]');
  await sleep(500);
  const sent = JSON.stringify(posted.map(p => [p.action, p.job ?? p.machine, !!p.server_id]));
  check(name + ' one action per click', sent === JSON.stringify([['cancel', 11, true], ['first', 14, true], ['retry', 10, true], ['pause_machine', 'box', true], ['resume_machine', 'spare', true]]), sent);

  const agents = await js(`Array.from(${PANEL}.querySelectorAll('[data-agent-row]'), r => r.dataset.agentRow + ':' + Array.from(r.querySelectorAll('.btn-list button')).filter(b => b.getClientRects().length).map(b => b.innerText + (b.disabled ? '-' : '')).join('+')).join()`);
  check(name + ' next agents: order and buttons', agents === '21:Up-+Down+To the top-+Hold+Remove,22:Up+Down+To the top+Hold+Remove,23:Up+Down+To the top+Release+Remove,24:Up+Down-+To the top+Remove', agents);
  check(name + ' next agents: why each waits', (await text('[data-agent-row="21"]')).includes('Load 11.8 with 1 young agent, limit 11') && (await text('[data-agent-row="22"]')).startsWith('Reminder')
    && (await text('[data-agent-row="24"]')).includes('The master must release it.') && !await js(seen('[data-agents-held]')), await text('[data-queue-agents]'));
  const wideAgents = await js(`Array.from(${PANEL}.querySelectorAll('[data-agent-row], [data-agent-row] *')).filter(e => e.scrollWidth > e.clientWidth + 1 && e.clientWidth).length`);
  check(name + ' next agents: nothing sticks out', wideAgents === 0, String(wideAgents));
  posted = [];
  for (const [row, sel] of [[22, 'up'], [21, 'down'], [23, 'top'], [21, 'hold'], [23, 'hold']]) {
    await waitFor(`!${IN(`[data-agent-row="${row}"] [data-${sel}]`)}.disabled`, 5000);
    await button(`[data-agent-row="${row}"] [data-${sel}]`);
  }
  await waitFor(`!${IN('[data-agent-row="24"] [data-remove]')}.disabled`, 5000);
  await button('[data-agent-row="24"] [data-remove]');
  await dialogButton('.modal-footer .btn-primary');
  await sleep(500);
  const moved = JSON.stringify(posted.map(p => [p.action, p.job, p.where ?? '']));
  check(name + ' next agents: one action per click', moved === JSON.stringify([['move', 22, 'up'], ['move', 21, 'down'], ['move', 23, 'top'], ['hold', 21, ''], ['release', 23, ''], ['cancel', 24, '']]), moved);

  // Keyboard: Tab reaches the job title, Enter opens the log, Escape closes it and the focus comes back.
  await js(`${IN('[data-job="10"] [data-retry]')}.focus()`);
  await key('Tab', 'Tab', 9);
  check(name + ' Tab reaches the job title', await js(`document.activeElement === ${IN('[data-job="9"] [data-log]')}`) === true, await js(`document.activeElement.outerHTML`));
  await key('Enter', 'Enter', 13, { text: '\r' });
  check(name + ' Enter opens the log', await waitFor(`${dialog} && (document.querySelector('#dlg .queue-log')?.innerText || '').includes('log of job 9')`, 8000), await js(`document.getElementById('dlg').innerText`));
  await sleep(400);
  await key('Escape', 'Escape', 27);
  check(name + ' Escape closes it, focus returns', await waitFor(`!${dialog} && document.activeElement === ${IN('[data-job="9"] [data-log]')}`, 5000));
  await key('Tab', 'Tab', 9);
  check(name + ' Tab goes on to the buttons', await js(`document.activeElement === ${IN('[data-job="9"] [data-retry]')}`) === true, await js(`document.activeElement.outerHTML`));
  if (shots) { await open(theme); await picture(`panel-${w}-${theme}`); await open(theme); }

  answer = { now: example.now, paused: true, machines: [], jobs: [], counts: { waiting: 0, running: 0 } };
  await refresh();
  check(name + ' empty queue in words', await waitFor(seen('[data-queue-nomachines]'), 5000) && await js(seen('[data-queue-empty]')) && await js(seen('[data-queue-paused]'))
    && await js(`${PANEL}.querySelectorAll('[data-job], [data-machine]').length`) === 0, await text('.card-body'));
  answer = structuredClone(example); answer.agents.hold = 'by hand'; await refresh();
  check(name + ' next agents: all held', await waitFor(seen('[data-agents-held]'), 5000), await text('[data-queue-agents]'));
  answer = { ...structuredClone(example), service: false }; await refresh();
  check(name + ' service not running: said, buttons still work', await waitFor(seen('[data-queue-down]'), 5000) && await js(`!!${IN('[data-job="11"] [data-cancel]')} && !${IN('[data-job="11"] [data-cancel]')}.disabled`) === true, await text('.card-body'));
  answer = structuredClone(example); await refresh();
  status = 404; await refresh();
  check(name + ' service gone: last data kept, buttons off', await waitFor(seen('[data-queue-fault]'), 5000) && (await text('[data-queue-fault]')).includes('could not be read')
    && await js(`!!${IN('[data-job="11"]')} && Array.from(${PANEL}.querySelectorAll('[data-pause], .btn-list button')).every(b => b.disabled)`) === true, await text('[data-queue-fault]'));
  await js(`document.documentElement.dataset.bsTheme = '${theme}'`);
  loads = 0;
  await send('Page.navigate', { url });  for (let t = 0; t < 20000 && loads < 1; t += 100) await sleep(100);	// else the old page answers the next wait
  await waitFor(`!!window.Alpine && !!${PANEL}`, 30000);
  await js(`${PANEL}?.scrollIntoView()`);
  check(name + ' unreadable from the start: plain words', await waitFor(`!!window.Alpine && !!${PANEL} && ${seen('[data-queue-fault]')}`, 30000) && (await text('.card-body')).trim() === 'The queue could not be read, so there is nothing to show.', await text('.card-body'));
  const bad = errors.filter(e => !e.includes('/api/v2/queue'));
  check(name + ' no page errors', bad.length === 0, bad.join('; '));
}

try {
  let target;
  for (let i = 0; i < 150 && !target; i++) {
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
    if (m.method === 'Fetch.requestPaused') fake(m.params);
    if (m.method === 'Page.loadEventFired') loads++;
    if (m.method === 'Runtime.exceptionThrown') errors.push('exception: ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
    if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') errors.push('console.error: ' + m.params.args.map(a => a.value ?? a.description).join(' '));
    if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error') errors.push('log: ' + m.params.entry.text + ' ' + (m.params.entry.url || ''));
  });
  for (const d of ['Page', 'Runtime', 'Log']) await send(d + '.enable');
  await send('Fetch.enable', { patterns: [{ urlPattern: '*/api/v2/queue*' }] });
  await send('Page.navigate', { url });
  for (let t = 0; t < 20000 && loads < 1; t += 100) await sleep(100);
  if (!await waitFor(`!!window.Alpine && !!window.bootstrap && !!window.echarts`, 30000)) { console.log('NOCDN libraries did not load'); }
  else for (const theme of ['dark', 'light']) for (const [w, h] of [[1280, 900]]) await run(w, h, theme);
} catch (e) {
  console.log('FAIL queue browser run | ' + e.message);
} finally {
  ws?.close();
  endChrome();
  process.exit(0);
}
"""


def _page(node):
	"""Run in a process of its own: a fixture, its server and the browser."""
	import dash_lib as D
	fix = D.fixture()
	import queue_example
	for name in ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SESSION_MASTER_PROJECT_ID"):
		fix.ENV.pop(name, None)
	base = D.server()
	tmp = os.path.realpath(fix.TMP)
	script, data = os.path.join(tmp, "queue.mjs"), os.path.join(tmp, "queue.json")
	with open(script, "w", encoding="utf-8") as f:
		f.write(SCRIPT)
	with open(data, "w", encoding="utf-8") as f:
		json.dump(queue_example.queue(), f)
	try:
		subprocess.run([node, script, base + "/", data], timeout=2800, check=False)
	finally:
		D.stop()


def _c_queue():
	"""The panel in both viewports and themes."""
	node = shutil.which("node")
	if not node:
		return "SKIP", "node not installed"
	p = itlib.spawn([sys.executable, "-I", os.path.abspath(__file__), node], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	try:
		out, err = p.communicate(timeout=2900)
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
	if not rows:
		return "FAIL", "no result lines: " + err.decode("utf-8", "replace")[-600:]
	if bad:
		return "FAIL", "; ".join(b[5:600] for b in bad[:6])
	return "PASS", "%d browser results" % len(rows)


_c_queue.time_limit = 3000

CHECKS = [("dashboard_queue_browser", _c_queue)]

if __name__ == "__main__":
	_page(sys.argv[1])
