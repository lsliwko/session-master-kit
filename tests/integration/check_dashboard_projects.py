"""Headless Chrome check of the dashboard panel "Projects": the rows at 1280 and 390 px in both themes, the checkbox with its question, and
what is saved. A fake git answers for the folders. Skips without Node, Chrome or the CDN libraries.
SMK_PROJECTS_SCREENSHOTS=DIR keeps pictures of the panel and the question (`WIDTH-THEME-NAME.png`)."""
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

const url = process.argv[2], config = process.argv[3];
const shots = process.env.SMK_PROJECTS_SCREENSHOTS;
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(3); }
const profile = mkdtempSync(join(tmpdir(), 'smk-projects-'));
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
const PANEL = `document.querySelector('[data-panel="projects"]')`;
const BOX = key => `${PANEL}.querySelector('[data-project="${key}"] input')`;
// A panel off the screen asks for nothing: bring it onto the screen first.
const onScreen = () => waitFor(`!!window.Alpine && !!${PANEL}`, 30000).then(() => js(`${PANEL}?.scrollIntoView()`));
const ready = async () => (await onScreen(), waitFor(`!!window.Alpine && !!${PANEL} && ${PANEL}.querySelectorAll('[data-project]').length === 4 && !${PANEL}.textContent.includes('reading')`, 30000));
async function shot(name, selector) {
  if (!shots) return;
  await sleep(500);
  if (selector.startsWith('#dlg')) {
    const v = await send('Page.captureScreenshot', { format: 'png' });
    return writeFileSync(join(shots, name + '.png'), Buffer.from(v.result.data, 'base64'));
  }
  const r = await js(`(() => { const e = document.querySelector('${selector}'); e.scrollIntoView(); const b = e.getBoundingClientRect(); return JSON.stringify([b.left + scrollX, b.top + scrollY, b.width, b.height]); })()`);
  const [x, y, width, height] = JSON.parse(r);
  const s = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x, y, width, height, scale: 1 } });
  writeFileSync(join(shots, name + '.png'), Buffer.from(s.result.data, 'base64'));
}
const saved = () => readFileSync(config, 'utf8');
async function panel(w, h, theme) {
  const name = `${w} ${theme}`, original = saved();
  await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
  errors = []; loads = 0;
  await send('Page.navigate', { url });
  for (let t = 0; t < 20000 && loads < 1; t += 100) await sleep(100);
  if (!await ready()) { check(name + ' panel shows four projects', false, await js(`${PANEL}?.textContent`)); return; }
  await js(`document.documentElement.dataset.bsTheme = '${theme}'`);
  const rows = JSON.parse(await js(`JSON.stringify(Array.from(${PANEL}.querySelectorAll('[data-project]'), r => [r.dataset.project, r.innerText.replace(/\\s+/g, ' '), r.querySelector('input').checked, r.querySelector('input').disabled]))`));
  check(name + ' order and boxes', JSON.stringify(rows.map(r => [r[0], r[2], r[3]])) === JSON.stringify([['home', false, false], ['one', false, false], ['denied', false, true], ['listed', false, true]]), JSON.stringify(rows));
  check(name + ' texts', rows[0][1].includes('Last commit: no repository') && /Last commit: 2026-01-0\d \d\d:\d\d/.test(rows[1][1]) && rows[1][1].includes('SMK commits and pushes here')
    && rows[2][1].includes('Last commit: no commits') && rows[2][1].includes('"deny"') && rows[3][1].includes('No folder'), JSON.stringify(rows.map(r => r[1])));
  const wide = await js(`[${PANEL}.querySelector('.card-body'), ...${PANEL}.querySelectorAll('[data-project]')].filter(e => e.scrollWidth > e.clientWidth).length + (document.documentElement.scrollWidth > innerWidth ? 100 : 0)`);
  check(name + ' nothing sticks out sideways', wide === 0, String(wide));
  await shot(`${w}-${theme}-panel`, '[data-panel="projects"] .card');
  await js(`${BOX('one')}.click()`);
  check(name + ' asks before switching on', await waitFor(`document.getElementById('dlg').classList.contains('show')`, 5000));
  const asked = await js(`document.getElementById('dlg').innerText`);
  check(name + ' the question names the repository', asked.includes('First project') && asked.includes('a-folder-with-a-rather-long-name'), asked);
  check(name + ' box waits for the server', await js(`${BOX('one')}.checked`) === false && saved() === original);
  await shot(`${w}-${theme}-confirm`, '#dlg .modal-content');
  await js(`document.querySelector('#dlg .modal-footer [data-bs-dismiss]').click()`);
  await sleep(700);
  check(name + ' cancel changes nothing', await js(`${BOX('one')}.checked`) === false && saved() === original);
  await js(`${BOX('one')}.click()`);
  await waitFor(`document.getElementById('dlg').classList.contains('show')`, 5000);
  await sleep(400);
  await js(`document.querySelector('#dlg .modal-footer .btn-primary').click()`);
  check(name + ' confirmed: box ticked', await waitFor(`${BOX('one')}.checked === true`, 15000));
  check(name + ' confirmed: one value saved', saved() === original.replace('"git": "read-only"', '"git": "commit"'), saved());
  await sleep(700);
  await js(`${BOX('one')}.click()`);
  check(name + ' off without a question', await waitFor(`${BOX('one')}.checked === false`, 15000) && saved() === original && await js(`document.getElementById('dlg').classList.contains('show')`) === false, saved());
  check(name + ' no page errors', errors.length === 0, errors.join('; '));
  writeFileSync(config, original.replace('First project', 'Renamed project').replace('"git": "read-only"', '"git": "deny"'));
  await js(`${BOX('one')}.click()`);
  await waitFor(`document.getElementById('dlg').classList.contains('show')`, 5000);
  await sleep(400);
  await js(`document.querySelector('#dlg .modal-footer .btn-primary').click()`);
  check(name + ' refused save: error shown', await waitFor(`document.body.innerText.includes('The settings file changed')`, 10000));
  check(name + ' refused save: row read again', await waitFor(`${PANEL}.textContent.includes('Renamed project')`, 8000) && await js(`${BOX('one')}.checked`) === false);
  writeFileSync(config, original);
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
  else for (const theme of ['dark', 'light']) for (const [w, h] of [[1280, 900], [390, 844]]) await panel(w, h, theme);
} catch (e) {
  console.log('FAIL projects browser run | ' + e.message);
} finally {
  ws?.close();
  endChrome();
  process.exit(0);
}
"""

FAKE = """#!%s
import sys
if sys.argv[-2:-1] != ["-1"]:
	sys.exit(1)
with open(".git/answer") as f:
	answer = f.read()
if answer:
	print(answer)
else:
	sys.exit("fatal: your current branch does not have any commits yet")
"""


def _page(node):
	"""Run in a process of its own: a fixture with four projects, its server and the browser."""
	import dash_lib as D
	fix = D.fixture()
	for name in ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SESSION_MASTER_PROJECT_ID"):
		fix.ENV.pop(name, None)
	tmp = os.path.realpath(fix.TMP)
	config = os.path.join(fix.KIT, "session-master-config.json")
	with open(config, encoding="utf-8") as f:
		settings = json.load(f)
	projects = {}
	for key, name, folder, git, answer in (("one", "First project", "a-folder-with-a-rather-long-name-to-wrap-on-a-phone/and-another-part", "read-only",
	                                        "2026-01-02T03:04:05+00:00"), ("denied", "Second", "second", "deny", "")):
		path = os.path.join(tmp, folder)
		os.makedirs(os.path.join(path, ".git"))
		with open(os.path.join(path, ".git", "answer"), "w") as f:
			f.write(answer)
		projects[key] = {"name": name, "folder": path, "git": git}
	projects["listed"] = {"name": "Listed only"}
	programs = os.path.join(tmp, "fake-bin")
	os.makedirs(programs)
	with open(os.path.join(programs, "git"), "w") as f:
		f.write(FAKE % sys.executable)
	os.chmod(os.path.join(programs, "git"), 0o755)
	fix.ENV["PATH"] = programs + os.pathsep + fix.ENV["PATH"]
	base = D.server()	# the registry of the server reads the settings before the projects are there, as the panel reads them afresh
	with open(config, "w", encoding="utf-8") as f:
		f.write(json.dumps(dict(settings, projects=projects), indent=2))
	script = os.path.join(tmp, "projects.mjs")
	with open(script, "w", encoding="utf-8") as f:
		f.write(SCRIPT)
	try:
		subprocess.run([node, script, base + "/", config], timeout=240, check=False)
	finally:
		D.stop()


def _c_projects():
	"""The panel and its checkbox in both viewports and themes."""
	node = shutil.which("node")
	if not node:
		return "SKIP", "node not installed"
	p = itlib.spawn([sys.executable, "-I", os.path.abspath(__file__), node], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	try:
		out, err = p.communicate(timeout=260)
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
		return "FAIL", "; ".join(b[5:600] for b in bad[:4])
	return "PASS", "%d browser results" % len(rows)


_c_projects.time_limit = 300

CHECKS = [("dashboard_projects_browser", _c_projects)]

if __name__ == "__main__":
	_page(sys.argv[1])
