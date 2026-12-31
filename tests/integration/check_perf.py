"""The speed log with a real server: one panel made slow on purpose (a sleep in the copied kit) shows up in the log, the report, the
warning and the Speed panel, and a time-out of the page is counted. The minute and the warning time of the copy are shortened.
The browser part skips without Node, Chrome or the CDN libraries. SMK_PERF_SCREENSHOTS=DIR keeps pictures of the panel."""
import glob
import json
import os
import shutil
import sys
import time
import urllib.request
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_dashboard_browser as B  # noqa: E402
import dash_lib as D  # noqa: E402
from itlib import Skip, wrap  # noqa: E402


def _edit(path, old, new):
	with open(path, encoding="utf-8") as f:
		text = f.read()
	assert text.count(old) == 1, "the kit changed: %r in %s" % (old, path)
	with open(path, "w", encoding="utf-8") as f:
		f.write(text.replace(old, new))


def _slow_fixture():
	"""A fixture of its own whose Questions panel takes 1.5 s, with a 2 s "minute", a warning after 8 s and a limit of 1 s."""
	D.stop()
	f = D.fixture()
	_edit(os.path.join(f.KIT, "smk", "dashboard", "api_panels.py"), "def _panel_questions(snap, _args):\n", "def _panel_questions(snap, _args):\n\ttime.sleep(1.5)\n")
	perf = os.path.join(f.KIT, "smk", "upkeep", "perf.py")
	_edit(perf, "MINUTE = 60.0", "MINUTE = 2.0")
	_edit(perf, "WARN_AFTER = 600", "WARN_AFTER = 8")
	_edit(perf, "DEFAULT_LIMIT = 5.0", "DEFAULT_LIMIT = 1.0")
	return f


def _post(body):
	base = D.server()
	request = urllib.request.Request(base + "/api/v2/perf", json.dumps(body).encode(), {"Content-Type": "application/json", "Origin": base})
	with urllib.request.urlopen(request, timeout=100) as r:
		return r.status


def _rows(f):
	rows = []
	for path in glob.glob(os.path.join(f.STATE, "perf", "*.jsonl")):
		with open(path, encoding="utf-8") as stream:
			rows += [json.loads(line) for line in stream]
	return rows


def _posts(f):
	try:
		with open(os.path.join(f.STATE, "master-inbox.jsonl"), encoding="utf-8") as stream:
			return [e["text"] for e in map(json.loads, stream) if e.get("from") == "speed-watch"]
	except OSError:
		return []


def _server():
	f = _slow_fixture()
	try:
		server = D.api("/meta")["server_id"]
		end = time.time() + 225
		while time.time() < end and not _posts(f):
			D.api("/panels?ids=questions,tasks")
			assert _post({"server_id": server, "page": "0123abcd", "refresh": [1600], "timeouts": {"questions": 1}}) == 200
		posts = _posts(f)
		assert len(posts) == 1 and "Dashboard slow" in posts[0] and "questions (95th percentile 1.5 s)" in posts[0], "warning: %s" % posts
		time.sleep(3)
		rows = [r for r in _rows(f) if "questions" in r["s"]]
		assert rows and max(r["s"]["questions"][4] for r in rows) >= 1500, "log: no slow questions line"
		code, out = f.cli("perf")
		line = next((ln for ln in out.splitlines() if ln.startswith("questions ")), "")
		assert code == 0 and "1.5" in line and "Time-outs:" in out, "report: %s" % out[-900:]
		got = json.loads(f.cli("perf", "--json", check=True)[1])["period"]
		assert got["panels"][0]["name"] == "questions" and got["timeouts"] >= 1 and got["server"]["rss_mb"], got["panels"][:2]
		time.sleep(2)
		speed = D.api("/panels?ids=speed")["panels"]["speed"]["data"]
		assert speed["rows"][0]["name"] == "questions" and speed["timeouts"] >= 1, speed
		return "warned: " + posts[0]
	finally:
		D.stop()


PAGE_JS = r"""
async function uiRun() {
  const panel = `document.querySelector('[data-panel="speed"]')`;
  const page = `Alpine.$data(document.querySelector('[x-data]'))`;
  await send('Page.navigate', { url });
  await open(1280, 900);
  if (await js(`!!(window.Alpine && window.bootstrap)`) !== true) { console.log('NOCDN libraries'); return; }
  check('speed the panel is hidden until it is chosen, also with a saved hidden list', await js(`(() => { const d = ${page}; d.layout.hidden = [];
    return d.isHidden('speed') && ${panel}.offsetParent === null; })()`) === true);
  await js(`Array.from(document.querySelectorAll('label.dropdown-item')).find(e => e.textContent.trim() === 'Speed').querySelector('input').click()`);
  check('speed the Panels menu shows it', await waitFor(`${panel}.offsetParent !== null`, 4000));
  check('speed the first load is measured', await js(`measured.on && measured.gotData && measured.first.length === 1`) === true, JSON.stringify(await js(`measured`)));
  await waitFor(`measured.all.length === 1`, 15000);
  check('speed all panels filled is measured', await js(`measured.all.length === 1`) === true, JSON.stringify(await js(`[measured, ${page}.seq, ${page}.online, ${page}.timedOut, performance.now()]`)));
  await js(`${page}.load(['questions'], 'probe', 1)`);
  check('speed a time-out of the page is counted', await js(`measured.timeouts.questions >= 1`) === true, JSON.stringify(await js(`measured.timeouts`)));
  await js(`setTimeout(() => { throw new TypeError('private words'); })`);
  await sleep(300);
  const errorRows = await js(`measured.errors`);
  check('speed a page error keeps kind and place only', errorRows.length === 1 && errorRows[0][0] === 'TypeError' && !JSON.stringify(errorRows).includes('private'), JSON.stringify(errorRows));
  await js(`sendMeasured()`);
  check('speed the bundle is taken and emptied', await js(`measured.errors.length === 0 && Object.keys(measured.timeouts).length === 0`) === true);
  await sleep(3000);	// a "minute" of the server
  await js(`${page}.refresh()`);
  check('speed the slow panel stands first', await waitFor(`${panel}.querySelector('tbody tr td')?.textContent === 'questions'`, 20000),
    JSON.stringify(await js(`${panel}.textContent.replace(/\\s+/g, ' ')`)));
  const shots = process.env.SMK_PERF_SCREENSHOTS;
  for (const [w, h] of [[1280, 900]]) {
    await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
    for (const theme of ['dark', 'light']) {
      await js(`(() => { const d = ${page}; if (d.theme !== '${theme}') d.toggleTheme(); ${panel}.scrollIntoView(); })()`);
      await sleep(600);
      const fits = await js(`(() => { const b = ${panel}.querySelector('.card-body'); return b.scrollWidth <= b.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth; })()`);
      check(`speed fits at ${w} px ${theme}`, fits === true);
      if (shots) {
        const clip = await js(`(() => { const r = ${panel}.getBoundingClientRect(); return { x: r.left + scrollX, y: r.top + scrollY, width: r.width, height: r.height, scale: 1 }; })()`);
        const got = await send('Page.captureScreenshot', { format: 'png', clip, captureBeyondViewport: true });
        writeFileSync(join(shots, `speed-${w}-${theme}.png`), Buffer.from(got.result.data, 'base64'));
      }
    }
  }
}
"""


def _browser():
	node = shutil.which("node")
	if not node:
		raise Skip("node not installed")
	f = _slow_fixture()
	try:
		head = B.SCRIPT[:B.SCRIPT.index("async function checkView")]
		main = B.SCRIPT[B.SCRIPT.index("try {\n  // A busy machine"):B.SCRIPT.index("async function checkPanels")]
		call = "if (viewOnly) await checkView();\n  else await checkPanels();"
		assert call in main, "the browser driver changed"
		with patch.object(B, "SCRIPT", head + PAGE_JS + main.replace(call, "await uiRun();")):
			rows, err = B._browser(node, False)
		if rows is None:
			raise Skip(err)
		bad = [r for r in rows if r.startswith("FAIL")]
		assert not err and not bad, "%s %s" % (err, "; ".join(bad)[:900])
		sent = [r["p"] for r in _rows(f) if "p" in r]
		assert any(p.get("to", {}).get("questions") for p in sent), "no time-out of the page in the log"
		assert any(p.get("err") for p in sent) and "private" not in json.dumps(sent), "page error"
		return "%d browser results" % len(rows)
	finally:
		D.stop()


_server.time_limit = _browser.time_limit = 1000
CHECKS = [("perf_server", wrap(_server)), ("perf_page", wrap(_browser))]
for _name, _fn in CHECKS:
	_fn.time_limit, _fn.fixture_group = 1000, ("perf",)
