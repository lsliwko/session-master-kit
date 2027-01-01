"""Dashboard panels work on demand, seen from the browser: the page asks only for what is on the screen. Needs node and Chrome (SKIP
without them or when the page libraries do not load).

Covered: a first view asks for the panels on the screen and the small data of the top strip only; a hidden panel and a panel scrolled
away are not asked for; a panel scrolled into view loads at once, without a timed refresh; with every panel hidden only the strip is
read, so that a new panel with a loader of its own fails here; a tab in the background asks for nothing and catches up when shown."""
import importlib.util
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_dashboard_browser as B  # noqa: E402
import dash_lib as D  # noqa: E402

STEPS = r"""
const asked = [];	// every API read of the page since the last clear: 'panels:<spec>' or the path
const APP = 'Alpine.$data(document.body)';
const during = async ms => { asked.length = 0; await sleep(ms); return [...new Set(asked)].sort(); };
const every = async (seconds) => js(`(() => { const v = ${APP}; v.layout.refresh = ${seconds}; v.schedule(); })()`);
// The panels within the margin of the screen, measured apart from the page's own function.
const near = () => js(`[...document.querySelectorAll('[data-panel]')].filter(e => { const r = e.getBoundingClientRect(); return r.height > 0 && r.bottom > -200 && r.top < innerHeight + 200; }).map(e => e.dataset.panel)`);
const data = id => ({ 'task-loop': 'tasks', 'usage-recent': 'usage' })[id] || id;
const STRIP = ['context', 'questions', 'tasks'];
const PLAIN = new Set(['/meta', '/view-settings', '/kit/update']);	// reads of no panel
const panelReads = list => list.filter(x => !PLAIN.has(x));

async function steps() {
  ws.addEventListener('message', ev => {
  const m = JSON.parse(ev.data);
  if (m.method !== 'Network.requestWillBeSent') return;
  const u = new URL(m.params.request.url), path = u.pathname.replace('/api/v2', '');
  if (!u.pathname.startsWith('/api/')) return;
  if (path === '/panels') for (const id of u.searchParams.get('ids').split(',')) asked.push('panels:' + id.split(':')[0] + (id === 'providers:strip' ? ':strip' : ''));
  else asked.push(path);
});
  await send('Network.enable');
  if (!await open(1280, 720)) { console.log('NOCDN no task rows'); return; }
  await every(1);
  await sleep(2500);
  const shown = await near(), first = panelReads(await during(3000));
  const allowed = new Set([...STRIP, ...shown.map(data)].map(x => 'panels:' + x));
  if (shown.includes('task-loop')) allowed.add('/task-loop/nudges').add('/task-loop/today');
  if (!shown.includes('providers')) allowed.add('panels:providers:strip');
  check('asks only for the screen and the strip', first.every(x => allowed.has(x)) && STRIP.every(x => first.includes('panels:' + x)), JSON.stringify({ shown, first }));
  check('a panel far below is not asked for', !shown.includes('ledger') && !first.includes('panels:ledger') && !first.includes('panels:projects'), JSON.stringify(first));

  await js(`document.querySelector('[data-panel="sqlite"]').scrollIntoView({block: 'start', behavior: 'instant'})`);
  await sleep(1000);
  const seen = await during(3000);
  await js(`${APP}.toggleHidden('sqlite')`);
  await sleep(1500);
  const hidden = await during(3000);
  check('a hidden panel is not asked for', seen.includes('panels:sqlite') && !hidden.includes('panels:sqlite')
    && hidden.includes('panels:tasks'), JSON.stringify({ seen, hidden }));
  await js(`(() => { ${APP}.toggleHidden('sqlite'); window.scrollTo({top: 0, behavior: 'instant'}); })()`);

  await every(0);
  await sleep(1000);
  asked.length = 0;
  await js(`document.querySelector('[data-panel="ledger"]').scrollIntoView({block: 'start', behavior: 'instant'})`);
  await sleep(1500);
  check('a panel scrolled into view loads at once', asked.includes('panels:ledger'), JSON.stringify([...new Set(asked)]));
  await js(`window.scrollTo({top: 0, behavior: 'instant'})`);
  await sleep(1000);
  await every(1);
  await sleep(1500);
  const away = await during(3000);
  check('a panel scrolled away is not asked for', !away.includes('panels:ledger') && away.includes('panels:tasks'), JSON.stringify(away));

  // The queue panel has a read of its own: only while it is on the screen. The speed panel is hidden until it is chosen.
  await js(`document.querySelector('[data-panel="queue"]').scrollIntoView({block: 'start', behavior: 'instant'})`);
  await sleep(1500);
  const queueSeen = await during(3000);
  await js(`window.scrollTo({top: 0, behavior: 'instant'})`);
  await sleep(1500);
  const queueAway = await during(3000);
  check('the queue panel asks only while it is on the screen', queueSeen.includes('/queue') && (shown.includes('queue') || !queueAway.includes('/queue')),
    JSON.stringify({ queueSeen, queueAway }));
  check('a panel that was not chosen is not asked for', !queueSeen.includes('panels:speed') && !queueAway.includes('panels:speed'), JSON.stringify(queueSeen));

  const all = await js(`${APP}.PANELS.map(p => p.id)`);
  await js(`${APP}.act('POST', '/questions', { text: 'Waits for the master' })`);
  await js(`(() => { const v = ${APP}; v.layout.hidden = v.PANELS.map(p => p.id); })()`);
  await sleep(2000);
  js(`${APP}.progressRows = {}`);	// a visible row would read its question again
  const closed = panelReads(await during(4000));
  const strip = [...STRIP.map(x => 'panels:' + x), 'panels:providers:strip'];
  check('with every panel closed only the strip is read', closed.every(x => strip.includes(x)), JSON.stringify(closed));
  const missing = await js(`${APP}.PANELS.map(p => p.id).filter(id => !document.querySelector('[data-panel="' + id + '"]'))`);
  check('every panel has its place in the page, where the rule looks', missing.length === 0 && all.length > 0, JSON.stringify(missing));
  await js(`${APP}.layout.hidden = []`);

  await js(`(() => { Object.defineProperty(document, 'hidden', {configurable: true, get: () => true}); document.dispatchEvent(new Event('visibilitychange')); })()`);
  await sleep(1500);
  asked.length = 0;
  await js(`(async () => { await ${APP}.refresh(); window.scrollTo(0, 600); })()`);
  await sleep(3000);
  check('a tab in the background asks for nothing', asked.length === 0, JSON.stringify(asked));
  asked.length = 0;
  await js(`(() => { delete document.hidden; document.dispatchEvent(new Event('visibilitychange')); })()`);
  await sleep(1500);
  check('the tab catches up when it is shown again', asked.includes('panels:tasks'), JSON.stringify([...new Set(asked)]));

  // The view of another project (read by refreshMachine): a reload there ends and asks for that project's panels.
  await every(0);
  await sleep(1000);
  await js(`(() => { ${APP}.machineKey = 'elsewhere'; })()`);
  asked.length = 0;
  const done = await js(`${APP}.refresh().then(() => 'ok', e => String(e))`);
  await sleep(1500);
  check('a reload in the view of another project reads that project', done === 'ok' && asked.includes('panels:context'), JSON.stringify({ done, asked }));

  // Panel reads replaced in the page: held back, answered without a panel, or timed out.
  await js(`(async () => { const v = ${APP}; v.machineKey = ''; await v.refresh(); })()`);
  await sleep(1500);
  await js(`(() => { const v = ${APP}, real = window.api, wanted = v.wantedPanels;
    window.nap = ms => new Promise(go => setTimeout(go, ms));
    const t = window.t = { sent: [], mode: '', gates: [] };
    t.demand = id => { v.wantedPanels = () => ({ shown: [id], ids: [id] }); };
    t.open = () => { t.mode = ''; t.gates.splice(0).forEach(go => go()); };
    t.end = () => { t.open(); window.api = real; v.wantedPanels = wanted; };
    window.api = async (method, path, ...rest) => {
      if (method !== 'GET' || !path.startsWith('/panels?')) return real(method, path, ...rest);
      const ids = new URLSearchParams(path.split('?')[1]).get('ids');
      t.sent.push(ids);
      if (t.mode === 'timeout') throw new ApiFailure(0, 'timeout', 'planted');
      if (t.mode === 'hold') await new Promise(go => t.gates.push(go));
      const answer = await real(method, path, ...rest);
      if (t.mode === 'no tasks') delete answer.panels.tasks;
      return answer;
    }; })()`);

  const waiting = (middle) => js(`(async () => { const v = ${APP}, t = window.t; t.sent.length = 0; t.mode = 'hold'; t.demand('models'); const first = v.poll(); ${middle}
    t.open(); await first; await nap(1500); return [...t.sent]; })()`).then(found => Array.isArray(found) ? found : [JSON.stringify(found)]);
  const next = await waiting(`t.demand('usage-recent'); v.poll(); await nap(150); t.demand('notes'); v.poll(); await nap(150);`);
  check('after a slow read only the newest demand is asked', next.join() === 'models,notes', JSON.stringify(next));
  const gone = await waiting(`t.demand('usage-recent'); v.poll(); await nap(150); t.demand('models');`);
  check('a panel scrolled away during a slow read is not asked for', !gone.some(ids => ids.split(',').some(id => id.split(':')[0] === 'usage')), JSON.stringify(gone));
  const unseen = await waiting(`t.demand('usage-recent'); v.poll(); await nap(150);
    Object.defineProperty(document, 'hidden', {configurable: true, get: () => true}); document.dispatchEvent(new Event('visibilitychange'));`);
  check('a tab hidden during a slow read asks for nothing more', unseen.join() === 'models', JSON.stringify(unseen));
  const back = await js(`(async () => { const t = window.t; t.sent.length = 0; delete document.hidden; document.dispatchEvent(new Event('visibilitychange')); await nap(1500); return [...t.sent]; })()`);
  check('and asks for it when shown again', back.some(ids => ids.startsWith('usage')), JSON.stringify(back));

  const timed = await js(`(async () => { const v = ${APP}, t = window.t; t.demand('tasks'); measured.on = true; measured.filled = false; measured.all = []; measured.refresh = [];
    t.mode = 'no tasks'; await v.poll(); const failed = { filled: measured.filled, all: measured.all.length };
    measured.filled = true; await v.poll(); failed.refresh = measured.refresh.length;
    t.mode = ''; measured.filled = false; await v.poll();
    return { failed, filled: measured.filled, all: measured.all.length }; })()`);
  check('a poll with a missing panel is not timed', !timed.failed.filled && timed.failed.all === 0 && timed.failed.refresh === 0 && timed.filled && timed.all === 1,
    JSON.stringify(timed));
  const late = await js(`(async () => { const v = ${APP}, t = window.t; measured.timeouts = {}; measured.timedOut = 0; t.mode = 'timeout';
    await v.load(['tasks', 'questions', 'context'], 'live', 1000); const out = { requests: measured.timedOut, panels: Object.keys(measured.timeouts).sort() }; t.end(); return out; })()`);
  check('a timed-out request counts once and names its panels', late.requests === 1 && late.panels.join() === 'context,questions,tasks', JSON.stringify(late));
}
"""
_RESULT = {}


def script():
	"""The helpers and the Chrome start of the browser checks, with STEPS in place of their checks."""
	head = B.SCRIPT.split("async function checkView()")[0]
	start = B.SCRIPT[B.SCRIPT.index("\ntry {\n  // A busy machine"):]
	every_panel = "  await js(`(() => { const v = Alpine.$data(document.body); v.onScreen = id => !v.isHidden(id); return v.poll(); })()`);\n"
	assert every_panel in head, "open() of the browser script changed"
	head = head.replace(every_panel, "")	# here the page's own rule is what is checked
	entry = "  if (viewOnly) await checkView();\n  else await checkPanels();"
	assert entry in start, "the start of the browser script changed"
	return head + STEPS + start.replace(entry, "  await steps();")


def rows():
	if "rows" not in _RESULT:
		real, B.SCRIPT = B.SCRIPT, script()
		try:
			D.stop_server()
			_RESULT["rows"] = B._browser(shutil.which("node"), False)
		finally:
			B.SCRIPT = real
			D.stop_server()
	return _RESULT["rows"]


def run():
	if not shutil.which("node"):
		return "SKIP", "node not installed"
	found, err = rows()
	if found is None:
		return "SKIP", err
	bad = [line for line in found if line.startswith("FAIL")]
	if err or bad or len(found) < 9:
		return "FAIL", err or "; ".join(line[5:400] for line in bad) or "only %d results" % len(found)
	return "PASS", "%d browser results" % len(found)


def server_without_a_page():
	"""Run in a process of its own: the server is started and watched, nothing but one live panel is asked."""
	import json
	import socket
	import threading
	import time
	import urllib.request
	spec = importlib.util.spec_from_file_location("demand", os.path.join(os.path.dirname(HERE), "default", "test-kit-dashboard-on-demand.py"))
	demand = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(demand)
	m, Ran = demand.mods(), demand.Ran
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		port = s.getsockname()[1]
	os.environ["SESSION_MASTER_DASHBOARD_AUTO_RESTART"] = "0"
	with Ran() as ran:
		threading.Thread(target=m["server"].serve, args=(port,), daemon=True).start()
		base = "http://127.0.0.1:%d/api/" % port
		for _ in range(500):
			try:
				urllib.request.urlopen(base + "server-id", timeout=25).read()
				break
			except OSError:
				time.sleep(0.1)
		time.sleep(2)
		assert not ran.names, "computed without a page: %s" % ran.names
		body = urllib.request.urlopen(base + "v2/panels?ids=questions", timeout=300).read()
		assert json.loads(body)["ok"] and "collect" not in ran.names, ran.names


def no_page():
	"""A running server that no page asks computes no panel data."""
	code = "import sys; sys.argv = ['x', %r]; sys.path.insert(0, %r); import check_dashboard_on_demand as c; c.server_without_a_page()" % (D.ROOT, HERE)
	found = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=1200)
	return ("PASS", "nothing computed") if not found.returncode else ("FAIL", found.stderr[-600:])


run.time_limit = 1500
CHECKS = [("dashboard_on_demand_browser", run), ("dashboard_on_demand_no_page", no_page)]
