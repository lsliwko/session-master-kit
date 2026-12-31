"""Headless Chrome check of the hints for missing developer tools: layout at 1280 px, dark and light, and both presses of Apply
with a fake package manager. Skips without Node, Chrome or the CDN libraries. SMK_DASHBOARD_SCREENSHOTS=DIR keeps screenshots."""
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
const panel = `document.querySelector('[data-panel="context"]')`;
const open = async w => {
  await send('Emulation.setDeviceMetricsOverride', { width: w, height: 900, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url });
  if (!await waitFor(`!!window.Alpine && !!document.querySelector('[data-panel="context"]')`)) { console.log('NOCDN page libraries'); process.exit(3); }
  return waitFor(`!!${panel}.querySelector('[data-tool-hint]')`);
};
for (const w of [1280]) {
  check(`${w}: hints shown`, await open(w));
  for (const theme of ['light', 'dark']) {
    await js(`document.documentElement.dataset.bsTheme = '${theme}'`);
    await js(`${panel}.querySelector('[data-tool="rg"] [data-tool-preview]')?.click()`);
    check(`${w} ${theme}: preview shows the command`, await waitFor(`(${panel}.querySelector('[data-tool="rg"] [data-tool-plan]') || {}).innerText?.includes('brew install ripgrep')`));
    await sleep(300);
    const sizes = await js(`(() => { const p = ${panel}; const out = Array.from(p.querySelectorAll('[data-tool-hint] *')).filter(e => e.getBoundingClientRect().right > p.getBoundingClientRect().right + 1).length; return [document.documentElement.scrollWidth, window.innerWidth, out]; })()`);
    check(`${w} ${theme}: no overflow`, sizes[0] <= sizes[1] && sizes[2] === 0, JSON.stringify(sizes));
    if (shots) {
      const clip = await js(`(() => { const r = ${panel}.getBoundingClientRect(); return { x: r.left, y: r.top + scrollY, width: r.width, height: r.height, scale: 1 }; })()`);
      writeFileSync(`${shots}/tool-hints-${w}-${theme}.png`, Buffer.from((await send('Page.captureScreenshot', { clip, captureBeyondViewport: true })).result.data, 'base64'));
    }
    await js(`${panel}.querySelector('[data-tool="rg"] [data-tool-cancel]').click()`);
  }
}
await js(`${panel}.querySelector('[data-tool="rg"] [data-tool-preview]').click()`);
await waitFor(`!!${panel}.querySelector('[data-tool-apply]')`);
await js(`${panel}.querySelector('[data-tool-apply]').click()`);
await sleep(1500);
await open(1280);
check('after Apply the result is shown', await waitFor(`(${panel}.querySelector('[data-tool-result]') || {}).innerText?.includes('exit code 0')`), await js(`${panel}.innerText`));
check('after Apply the hint of the tool is gone', !await js(`!!${panel}.querySelector('[data-tool="rg"]')`));
check('no page errors', errors.length === 0, errors.join('; '));
ws.close(); process.exit(0);
"""


def main():
	node = shutil.which("node")
	if sys.platform != "darwin" or not node:
		print("SKIP needs node and macOS (the Apply button with a fake brew)")
		return 0
	f = D.fixture()
	with tempfile.TemporaryDirectory(prefix="smk-tool-hints-") as tmp:
		bin_dir = os.path.join(tmp, "bin")
		os.mkdir(bin_dir)
		for name, body in (("sh", "exit 0\n"), ("brew", 'printf "#!/bin/sh\\n" > "%s/rg"; /bin/chmod +x "%s/rg"; echo installed\n' % (bin_dir, bin_dir))):
			path = os.path.join(bin_dir, name)
			with open(path, "w") as out:
				out.write("#!/bin/sh\n" + body)
			os.chmod(path, 0o755)
		# only the fake tools: no tool and no package manager of this machine is seen
		f.ENV.update(PATH=os.pathsep.join((bin_dir, "/usr/bin", "/bin", "/usr/sbin", "/sbin")), SHELL=os.path.join(bin_dir, "sh"))
		for name in ("SMK_NO_TOOL_HINTS", "CI"):
			f.ENV.pop(name, None)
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


def _c_tool_hints():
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


_c_tool_hints.time_limit = 1500

CHECKS = [("check_dashboard_tool_hints", _c_tool_hints)]


if __name__ == "__main__":
	sys.exit(main())
