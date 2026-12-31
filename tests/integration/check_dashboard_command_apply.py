"""Headless Chrome check of the Apply buttons of kit commands and of Give up: layout at 1280 px, dark and light, both presses.
Skips without Node, Chrome or the CDN libraries. SMK_DASHBOARD_SCREENSHOTS=DIR keeps screenshots."""
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib as D  # noqa: E402
import itlib  # noqa: E402

SCRIPT = r"""
import { spawn } from 'node:child_process';
import { existsSync, rmSync, writeFileSync } from 'node:fs';
const [url, profile, shots] = process.argv.slice(2);
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(3); }
const chrome = spawn(chromePath, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', '--disable-background-networking', '--disable-gpu', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'], detached: true });
process.on('exit', () => { try { process.kill(-chrome.pid, 'SIGKILL'); rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); } catch (_) {} });
for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(sig, () => process.exit(1));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const port = await new Promise(resolve => { let text = ''; chrome.stderr.on('data', d => { text += d; const m = text.match(/ws:\/\/127\.0\.0\.1:(\d+)\//); if (m) resolve(m[1]); }); });
const target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page');
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise(r => ws.addEventListener('open', r));
let seq = 0; const pending = new Map(); const errors = [];
ws.addEventListener('message', e => { const m = JSON.parse(e.data); if (m.id) pending.get(m.id)(m); else if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.text); });
const send = (method, params = {}) => new Promise(r => { pending.set(++seq, r); ws.send(JSON.stringify({ id: seq, method, params })); });
const js = async code => (await send('Runtime.evaluate', { expression: code, returnByValue: true, awaitPromise: true })).result.result.value;
const waitFor = async (code, ms = 20000) => { for (const end = Date.now() + ms * 5; Date.now() < end; await sleep(100)) if (await js(code)) return true; return false; };
const check = (name, ok, detail = '') => console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${ok ? '' : ' | ' + detail}`);
await send('Runtime.enable'); await send('Page.enable');
const app = 'Alpine.$data(document.body)';
// The lines which ask for a command are put into the loaded data: the fixture has no damaged pause file or unwritten ledger copies.
const fake = `(() => { const s = ${app}; s.layout.refresh = 0;
  const d = s.d, hidden = s.isHidden;
  s.isHidden = function (id) { return ['ledger', 'speed', 'queue', 'task-loop'].includes(id) ? false : hidden.call(this, id); };
  s.d = function (id) { const v = d.call(this, id);
    if (id === 'ledger') return { files: [{ id: 'x', name: 'ledger', warnings: ['PROJECT COPIES: not written yet -> master.py ledger-copies'] }] };
    if (id === 'task-loop') return { ...(v || {}), task_loop: { ...((v || {}).task_loop || {}), warnings: ['task loop warning: unreadable pause file task-loop-pause ignored, loop on: master.py task-loop start repairs, stop rewrites'] } };
    if (id === 'speed') return { on: true, minutes: 1, now: {}, day: {}, first: {}, routes: [] };
    return v; };
  s.queue.data = { paused: false, service: true, machines: [], counts: { waiting: 0, running: 1, done_24h: 0, failed_24h: 0 },
    jobs: [{ id: 7, title: 'A job whose machine does not answer', state: 'running', machine: 'box', give_up: true, allowed: ['box'], refused: [] }] };
  s.queueStale = () => false; s.loadQueue = async () => {};
  return true; })()`;
const PANEL = { 'ledger-copies': 'ledger', 'task-loop-start': 'task-loop', perf: 'speed' };
const box = n => `document.querySelector('[data-panel="${PANEL[n]}"] [data-command="${n}"]')`;
const open = async w => {
  await send('Emulation.setDeviceMetricsOverride', { width: w, height: 900, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url });
  if (!await waitFor(`!!window.Alpine && !!document.querySelector('[data-panel="queue"]') && !!Alpine.$data(document.body).meta.server_id`)) { console.log('NOCDN page libraries'); process.exit(3); }
  await sleep(1500);
  await js(fake);
  return waitFor(Object.keys(PANEL).map(n => `!!${box(n)}`).join(' && '));
};
for (const w of [1280]) {
  check(`${w}: buttons shown`, await open(w));
  for (const theme of ['light', 'dark']) {
    await js(`document.documentElement.dataset.bsTheme = '${theme}'`);
    for (const name of Object.keys(PANEL)) {
      await js(`${box(name)}.querySelector('[data-command-preview]').click()`);
      // perf is always offered; the other two are refused by the server, which does not see the faked lines
      check(`${w} ${theme} ${name}: answer to the first press`, await waitFor(name === 'perf' ? `(${box(name)}.querySelector('[data-command-plan]') || {}).innerText?.includes('master.py perf')`
        : `${box(name)}.querySelector('[data-command-error]').innerText.includes('no longer asks')`), await js(`${box(name)}.innerText`));
      await sleep(300);
      const sizes = await js(`(() => { const p = ${box(name)}.closest('.card'); const out = Array.from(p.querySelectorAll('[data-command] *')).filter(e => e.getBoundingClientRect().right > p.getBoundingClientRect().right + 1).length; return [document.documentElement.scrollWidth, window.innerWidth, out]; })()`);
      check(`${w} ${theme} ${name}: no overflow`, sizes[0] <= sizes[1] && sizes[2] === 0, JSON.stringify(sizes));
      if (shots) {
        const clip = await js(`(() => { const r = ${box(name)}.closest('.card').getBoundingClientRect(); return { x: r.left, y: r.top + scrollY, width: r.width, height: Math.min(r.height, 700), scale: 1 }; })()`);
        writeFileSync(`${shots}/command-${name}-${w}-${theme}.png`, Buffer.from((await send('Page.captureScreenshot', { clip, captureBeyondViewport: true })).result.data, 'base64'));
      }
    }
    await js(`${box('perf')}.querySelector('[data-command-cancel]').click()`);
    const give = `document.querySelector('[data-panel="queue"] [data-give-up]')`;
    check(`${w} ${theme}: give up button shown and inside`, await js(`!!${give} && ${give}.offsetParent !== null && ${give}.getBoundingClientRect().right <= window.innerWidth`));
    await js(`${give}.click()`);
    check(`${w} ${theme}: the dialog names the command`, await waitFor(`document.body.innerText.includes('queue cancel 7 --give-up')`));
    await sleep(400);
    if (shots) writeFileSync(`${shots}/command-give-up-${w}-${theme}.png`, Buffer.from((await send('Page.captureScreenshot', {})).result.data, 'base64'));
    await js(`Alpine.$data(document.body).closeModal()`);
    await sleep(300);
  }
}
await js(`${box('perf')}.querySelector('[data-command-preview]').click()`);
await waitFor(`!!${box('perf')}.querySelector('[data-command-apply]')`);
await js(`${box('perf')}.querySelector('[data-command-apply]').click()`);
check('the result of the run is shown', await waitFor(`/Exit code \\d/.test((${box('perf')}.querySelector('[data-command-result]') || {}).innerText || '')`, 40000), await js(`${box('perf')}.innerText`));
check('no page errors', errors.length === 0, errors.join('; '));
ws.close(); process.exit(0);
"""


def main():
	node = shutil.which("node")
	if not node:
		print("SKIP needs node")
		return 0
	D.fixture()
	with tempfile.TemporaryDirectory(prefix="smk-command-apply-") as tmp:
		script = os.path.join(tmp, "check.mjs")
		with open(script, "w") as out:
			out.write(SCRIPT)
		url = D.server() + "/"
		done = subprocess.run([node, script, url, os.path.join(tmp, "profile"), os.environ.get("SMK_DASHBOARD_SCREENSHOTS", "")],
		                      capture_output=True, text=True, timeout=1200)
		print(done.stdout, end="")
		if done.returncode == 3:
			print("SKIP the page cannot be checked")
			return 0
		if done.returncode:
			print(done.stderr[-3000:])
		return 1 if done.returncode or "FAIL " in done.stdout else 0


def _c_command_apply():
	"""The same check for run.py, in a process of its own (main changes the fixture's PATH)."""
	p = itlib.spawn([sys.executable, "-I", os.path.abspath(__file__)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	try:
		out, err = p.communicate(timeout=1400)
	except subprocess.TimeoutExpired:
		itlib.kill(p)
		return "FAIL", "browser run timed out"
	text = out.decode("utf-8", "replace")
	rows = text.splitlines()
	bad = [r[5:600] for r in rows if r.startswith("FAIL")]
	if bad or p.returncode:
		return "FAIL", "; ".join(bad[:6]) or err.decode("utf-8", "replace")[-600:]
	skip = [r[5:] for r in rows if r.startswith("SKIP")]
	if skip:
		return "SKIP", skip[0]
	return "PASS", "%d browser results" % sum(r.startswith("PASS") for r in rows)


_c_command_apply.time_limit = 1500

CHECKS = [("check_dashboard_command_apply", _c_command_apply)]


if __name__ == "__main__":
	sys.exit(main())
