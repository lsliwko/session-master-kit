"""Headless Chrome checks of the "Use for reviews" ticks in the provider limits dialog and of the Context window warning when no
reviewer has allowance left, at 1280 px in both colour modes. SMK_REVIEW_SHOTS=DIR saves pictures (with SMK_REVIEW_SHOTS_ONLY=1 the
pictures alone). Skips without Node, Chrome or the CDN libraries."""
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
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const url = process.argv[2];
const shots = process.env.SMK_REVIEW_SHOTS, only = process.env.SMK_REVIEW_SHOTS_ONLY === '1';
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('SKIP Chrome not installed'); process.exit(0); }
const profile = mkdtempSync(join(tmpdir(), 'smk-review-ticks-'));
const chrome = spawn(chromePath, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--no-first-run',
  '--user-data-dir=' + profile, 'about:blank'], { stdio: 'ignore', detached: true });
const endChrome = () => {
  try { process.kill(-chrome.pid, 'SIGKILL'); } catch (_) { try { chrome.kill('SIGKILL'); } catch (_) {} }
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); } catch (_) {}
};
process.on('exit', endChrome);
for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(sig, () => { endChrome(); process.exit(1); });
const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws, seq = 0;
const pending = new Map(), errors = [];
const send = (method, params = {}) => new Promise(r => { pending.set(++seq, r); ws.send(JSON.stringify({ id: seq, method, params })); });
const js = async expression => (await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })).result?.result?.value;
const waitFor = async (expression, ms = 8000) => { for (const end = Date.now() + ms * 5; Date.now() < end; await sleep(100)) if (await js(expression)) return true; return false; };
const check = (name, ok, detail = '') => console.log((ok ? 'PASS ' : 'FAIL ') + name + ' | ' + detail);
const D = 'Alpine.$data(document.body)', M = "document.querySelector('.modal.show')", BOX = M + "?.querySelector('#use-for-reviews')", LIMIT = M + "?.querySelector('#limit-review')";
const api = (method, path, body) => js(`fetch('/api/v2${path}', {method: '${method}', headers: {'Content-Type': 'application/json'}, body: ${JSON.stringify(JSON.stringify(body || {}))}}).then(r => r.ok)`);
const shoot = async (name, expression) => {
  if (!shots) return;
  const clip = await js(`(() => { const e = ${expression}; if (!e) return null; e.scrollIntoView({block: 'center'}); const r = e.getBoundingClientRect(); return {x: r.x + scrollX, y: r.y + scrollY, width: r.width, height: r.height, scale: 1}; })()`);
  if (!clip) return;
  const shot = await send('Page.captureScreenshot', { format: 'png', clip, captureBeyondViewport: true });
  writeFileSync(join(shots, name + '.png'), Buffer.from(shot.result.data, 'base64'));
};
const open = async id => {
  await js(`${D}.openRules(${D}.catalog().find(p => p.id === '${id}'))`);
  await waitFor(`!!${LIMIT}`);
  await sleep(500);
};
const close = async () => { await js(`${D}.pristine = null; ${D}.closeModal()`); await waitFor(`!${M}`); await sleep(400); };
const refresh = async () => { await js(`${D}.refresh()`); await sleep(1500); };

async function main() {
  let target;
  for (const end = Date.now() + 90000; !target && Date.now() < end;) {
    await sleep(200);
    try {
      const port = Number(readFileSync(join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]);
      if (port) target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page');
    } catch (_) {}
  }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise(r => ws.addEventListener('open', r));
  ws.addEventListener('message', ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
  });
  for (const d of ['Page', 'Runtime']) await send(d + '.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url });
  if (!await waitFor('!!window.Alpine', 30000)) { console.log('SKIP the page or its CDN libraries did not load'); return; }
  if (!await waitFor(`${D}.catalog && ${D}.catalog().length > 1`, 30000)) { check('the page lists its providers', false, errors.join(' ; ')); return; }
  await api('PATCH', '/settings', { enabled_providers: ['claude', 'gpt'] });
  await refresh();
  for (const theme of ['dark', 'light']) {
    await js(`document.documentElement.dataset.bsTheme = '${theme}'`);
    await open('claude');
    await shoot(`dialog-ticked-${theme}`, `${M}.querySelector('.modal-content')`);
    if (only) { await close(); continue; }
    check(`${theme}: the box stands beside the reviews limit, ticked, the limit is open`, await js(`!!${BOX} && ${BOX}.checked && !${LIMIT}.disabled && ${BOX}.closest('.row') === ${LIMIT}.closest('.row')`));
    const value = await js(`${LIMIT}.value`);
    await js(`${BOX}.click()`);
    await sleep(200);
    check(`${theme}: an unticked provider greys the limit and keeps its value`, await js(`${LIMIT}.disabled`) && await js(`${LIMIT}.value`) === value, value);
    await shoot(`dialog-unticked-${theme}`, `${M}.querySelector('.modal-content')`);
    await js(`${M}.querySelector('.modal-footer .btn-primary').click()`);
    check(`${theme}: Save limits closes the dialog`, await waitFor(`!${M}`));
    await refresh();
    await open('claude');
    check(`${theme}: the tick is saved`, await js(`!${BOX}.checked && ${LIMIT}.disabled`));
    await close();
    await open('gpt');
    check(`${theme}: the last ticked enabled provider cannot be unticked, and says why`, await js(`${BOX}.checked && ${BOX}.disabled && /stays ticked/.test(${M}.querySelector('#use-for-reviews-hint').textContent)`));
    await close();
    await open('gemini');
    check(`${theme}: a provider that is off says that its tick has no effect`, await js(`/no effect/.test(${M}.querySelector('#use-for-reviews-hint').textContent)`));
    await close();
    await api('PATCH', '/settings', { provider_rules: { claude: { use_for_reviews: true } } });
    await refresh();
  }
  await api('PATCH', '/settings', { provider_rules: { gpt: { use_for_reviews: false } } });
  await api('PUT', '/providers/claude/quota', { remaining_pct: 0, window: 'weekly', resets_at: '2999-01-01T10:00' });
  const warning = "document.querySelector('[data-review-allowance]')";
  for (const theme of ['dark', 'light']) {
    await js(`document.documentElement.dataset.bsTheme = '${theme}'`);
    await refresh();
    const seen = await waitFor(`!!${warning}`);
    if (!only) check(`${theme}: Context window warns that no reviewer has allowance left`, seen && await js(`/waits? in the queue/.test(${warning}.textContent) && /resets /.test(${warning}.textContent)`), await js(`${warning}?.textContent.replace(/\\s+/g, ' ')`));
    await shoot(`context-window-${theme}`, `document.querySelector('[data-panel="context"]')`);
  }
  if (!only) {
    await api('PUT', '/providers/claude/quota', { remaining_pct: 80, window: 'weekly' });
    await refresh();
    check('the warning goes when the allowance is back', await waitFor(`!${warning}`));
    check('no script errors', !errors.length, errors.join(' ; '));
  }
  console.log('END');
}
try { await main(); } catch (e) { check('browser run', false, e.message); }
const gone = new Promise(r => chrome.once('exit', r));
endChrome();
await gone;
process.exit(0);
"""


def review_ticks():
	"""-> (status, detail) of the browser run."""
	node = shutil.which("node")
	if not node:
		return "SKIP", "node not installed"
	base = D.server()
	path = os.path.join(itlib.TMP or tempfile.gettempdir(), "dash_review_ticks.mjs")
	with open(path, "w", encoding="utf-8") as f:
		f.write(SCRIPT)
	p = itlib.spawn([node, path, base + "/"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	try:
		out, err = p.communicate(timeout=3000)
	finally:
		itlib.kill(p)
		D.stop_server()
		if not itlib.TMP:
			os.remove(path)
	rows = out.decode("utf-8", "replace").splitlines()
	if rows and rows[0].startswith("SKIP "):
		return "SKIP", rows[0][5:]
	failed = [row for row in rows if row.startswith("FAIL")]
	if p.returncode or failed or rows[-1:] != ["END"]:	# without the last line it stopped on the way
		return "FAIL", "; ".join(failed) or "stopped after %d checks %s" % (len(rows), err.decode("utf-8", "replace")[-400:])
	return "PASS", "%d checks" % (len(rows) - 1)


CHECKS = [("dashboard_review_ticks_browser", review_ticks)]

if __name__ == "__main__":
	status, detail = review_ticks()
	print(status, detail)
	sys.exit(status == "FAIL")
