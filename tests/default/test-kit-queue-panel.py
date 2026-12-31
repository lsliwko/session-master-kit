"""Dashboard panel "Machines and queue": the page's own functions, run by node, and the saved view choices of the panel."""
import ast
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401
import queue_example  # noqa: E402

ROOT = Path(sys.argv.pop() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2])
KIT = ROOT / "session-master-kit"
ASSETS = KIT / "assets" / "v2"
HARNESS = next(node.value.value for node in ast.parse(Path(__file__).with_name("test-kit-project-names.py").read_text(encoding="utf-8")).body
               if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PAGE_HARNESS")
# Every request is kept in `sent`; `serve(method, path, body)` -> [status, data, or the message of a refusal].
SERVE = """
const sent = [];
let serve = () => [200, DATA];
stub.fetch = async (url, init) => {
  const path = url.replace('/api/v2', ''), body = init.body && JSON.parse(init.body);
  sent.push([init.method, path, body || null]);
  const [status, data] = await serve(init.method, path, body);
  return {ok: status < 300, status, json: async () => status < 300 ? {ok: true, data: JSON.parse(JSON.stringify(data))} : {ok: false, error: {code: 'x', message: data}}};
};
stub.performance = performance;	// a refresh is timed
stub.document.removeEventListener = () => {};
// the queue panel lies on the screen while panelTop is small
let panelTop = 10;
stub.window.innerHeight = 800;
stub.document.querySelector = s => s === '[data-panel="queue"]' ? {getBoundingClientRect: () => ({height: 100, top: panelTop, bottom: panelTop + 100})} : null;
const view = () => {
  const p = page(META, {});
  p.meta = Object.assign({server_id: 's1'}, META);
  p.layout.hidden = [];
  p.$nextTick = () => {}; p.said = [];
  p.toast = (text, kind) => p.said.push([text, kind]);
  p.openModal = (kind, fields) => { p.modal = Object.assign({kind, error: ''}, fields); };
  return p;
};
(async () => {
"""
sys.path.insert(0, str(KIT))
# the page draws random bytes while it loads
HARNESS = HARNESS.replace("crypto: {subtle", "crypto: {getRandomValues: bytes => bytes, subtle")


class Panel(unittest.TestCase):
	"""The panel's functions."""

	def node(self, body):
		"""Run JavaScript with node and return the result; skip without node."""
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		with tempfile.TemporaryDirectory() as folder:
			script = Path(folder, "page.js")
			script.write_text(HARNESS + "const DATA = %s;\n" % json.dumps(queue_example.queue()) + SERVE + body + "\n})();", encoding="utf-8")
			done = subprocess.run([node, str(script), str(ASSETS / "app.js")], capture_output=True, text=True, timeout=300)
		self.assertEqual(done.returncode, 0, done.stderr)
		return json.loads(done.stdout)

	def test_scrolled_away_while_waiting_reads_nothing(self):
		"""A refresh that waits for the SQLite read under way asks no more once the panel is off the screen."""
		out = self.node("""
const p = view();
let shown = ['sqlite'], open;
const gate = new Promise(done => { open = done; }), asked = [];
p.wantedPanels = () => ({shown, ids: shown});
p.loadBatch = async specs => { asked.push(specs.join()); await gate; return {ok: true}; };
const first = p.poll();
++p.seq;	// what refresh() does; the harness stubs it
const second = p.poll();
shown = ['notes'];
const third = p.poll();
open();
await Promise.all([first, second, third]);
const away = asked.filter(s => s === 'sqlite').length;
shown = ['sqlite'];
await p.poll();
print([away, asked.filter(s => s === 'sqlite').length]);
""")
		self.assertEqual(out, [1, 2])

	def test_an_error_of_a_panel_off_the_screen_is_not_shown(self):
		"""The SQLite read times out after its panel was scrolled away and another panel was read."""
		out = self.node("""
const p = view();
let shown = ['sqlite'], open;
const gate = new Promise(done => { open = done; });
p.wantedPanels = () => ({shown, ids: shown});
p.loadBatch = async (specs, known, seq, query, ms, order, result) => {
  result.at = 'now';
  if (specs[0] !== 'sqlite') return true;
  await gate;
  result.timedOut = true; result.error = 'slow';
  return false;
};
const first = p.poll();
shown = ['notes'];
await new Promise(done => setTimeout(done));
const second = p.poll();
await second;
open();
await first;
print([p.timedOut, p.error]);
""")
		self.assertEqual(out, [False, ''])

	def test_order_and_words(self):
		"""Running first, waiting by place, finished newest first; states, results and times in words."""
		out = self.node("""
const p = view();
await p.loadQueue();
const parts = p.queueSections().map(s => [s.id, s.jobs.map(j => j.id)]);
const job = id => p.queueJob(id);
p.now = p.queue.at + 60000;
const running = p.queueWhen(job(11));
p.queue.error = 'x';
print({parts, running, frozen: p.queueWhen(job(11)), done: p.queueWhen(job(9)), waiting: p.queueWhen(job(13)),
  states: ['online', 'busy', 'offline', 'paused', 'over_limit'].map(s => p.queueState(s)[0]),
  results: [10, 9, 8, 7].map(id => p.queueResult(job(id))[0]), facts: [p.queueFacts(job(11)), p.queueFacts(job(12))]});
""")
		self.assertEqual(out["parts"], [["running", [11, 12]], ["waiting", [13, 15, 14]], ["finished", [10, 9, 8, 7]]])
		self.assertEqual(out["states"], ["Free", "Busy", "Offline", "Paused", "Too full"])
		self.assertEqual(out["results"], ["Failed (code 1)", "Done", "Lost", "Cancelled"])
		self.assertEqual(out["running"], "on Test box for 5m, usually 10m")
		self.assertEqual(out["frozen"], "on Test box for 4m, usually 10m", "the clock stops while the queue does not answer")
		self.assertIn("on Desk computer, took 5m, ended ", out["done"])
		self.assertTrue(out["waiting"].startswith("added "))
		self.assertEqual(out["facts"], ["#11 · Demo project · T40", "#12 · Demo project · attempt 2"])

	def test_measured_numbers_have_two_decimals(self):
		"""Load, memory and disk, also inside the reasons; places, job numbers and exit codes stay whole."""
		page = (ASSETS / "index.html").read_text(encoding="utf-8")
		names = ("load", "memory", "disk", "places", "reason", "why", "refused")
		texts = {n: html.unescape(re.search(r'data-%s\b.*?x-text="([^"]*)"' % n, page).group(1)) for n in names}
		out = self.node("""
const p = view(), texts = %s;
const box = {name: 'box', label: 'Test box', load1: 8.4, max_load: 5, mem_free_gb: 3, mem_total_gb: 16, disk_free_gb: 4.6, min_disk_gb: 5, slots_used: 1, slots: 2,
  reason: 'load 8.4, limit 5; 0.5 GB memory free, at least 1; 5 GB disk free, at least 5'};
p.queue.data = {machines: [box, {name: 'd', label: 'Desk', disk_free_gb: 0.254}], jobs: []};
const show = (name, scope) => new Function('s', 'with (s) { return (' + texts[name] + '); }')(Object.assign(Object.create(p), scope));
const job = {waiting_for: 'Test box: all 4 places are taken; Desk: 0 GB disk free, at least 5; waits for job 3'};
print([['load', 'memory', 'disk', 'places', 'reason'].map(n => show(n, {m: box})), show('why', {job}),
  show('refused', {no: {machine: 'box', why: 'has 16.0 GB memory, the job needs 32'}}),
  show('load', {m: {load1: null}})]);
""" % json.dumps(texts))
		self.assertEqual(out, [["8.40 of 5.00 allowed", "3.00 of 16.00 GB", "4.60 GB (needs 5.00)", "1 of 2",
		                        "load 8.40, limit 5.00; 0.50 GB memory free, at least 1.00; 4.60 GB disk free, at least 5.00"],
		                       "Waits: Test box: all 4 places are taken; Desk: 0.25 GB disk free, at least 5.00; waits for job 3",
		                       "Not on Test box: has 16.00 GB memory, the job needs 32.00", "— of — allowed"])

	def test_reasons_show_the_card_numbers(self):
		"""The planner's two decimals are the same number on the card and in the reason."""
		from smk.jobqueue import plan
		rows = plan.machines([{"name": "box", "max_load": 5, "min_mem_gb": 3}], {"jobs": []},
		                     {"box": {"ok": True, "load1": 6.25, "mem_free_gb": 2.455}}, {"fresh_seconds": 60})
		m = {k: v for k, v in rows[0].items() if not k.startswith("_")}
		page = (ASSETS / "index.html").read_text(encoding="utf-8")
		cards = [html.unescape(re.search(r'data-%s\b.*?x-text="([^"]*)"' % n, page).group(1)) for n in ("load", "memory")]
		out = self.node("""
const p = view(), m = %s;
p.queue.data = {machines: [m], jobs: []};
print([p.queueWhy(m.reason, m), p.queueWhy('box: ' + m.reason),
  ...%s.map((text) => new Function('s', 'with (s) { return (' + text + '); }')(Object.assign(Object.create(p), {m})).split(' of ')[0])]);
""" % (json.dumps(m), json.dumps(cards)))
		free = "%.2f" % 2.455
		reason = "load 6.25, limit 5.00; %s GB memory free, at least 3.00" % free
		self.assertEqual(out, [reason, "box: " + reason, "6.25", free])

	def test_requests_follow_the_page_refresh(self):
		"""The data come with the refresh, not while the panel is hidden, and never through /panels."""
		out = self.node("""
const p = view();
p.schedule = () => {}; p.loadLoop = async () => {}; const asked = [];
p.load = async ids => asked.push(...ids);
await p.poll();
const shown = sent.map(s => s[1]);
sent.length = 0; p.layout.hidden = ['queue'];
await p.poll();
print({shown, hidden: sent.length, asked: asked.filter(x => x === 'queue').length});
""")
		self.assertEqual(out, {"shown": ["/queue"], "hidden": 0, "asked": 0})

	def test_an_action_of_a_panel_out_of_sight_asks_nothing(self):
		"""The answer of a button arrives after the tab or the panel went out of sight: no read; it is read on return."""
		out = self.node("""
const p = view(), seen = [];
await p.loadQueue();
for (const away of ['tab', 'scroll', 'panel', 'none']) {
  p.shownPanels = ['queue']; p.pending = false; p.layout.hidden = []; panelTop = 10; stub.document.hidden = false; sent.length = 0;
  serve = method => {
    if (method === 'POST') { if (away === 'tab') stub.document.hidden = true; if (away === 'scroll') panelTop = 5000; if (away === 'panel') p.layout.hidden = ['queue']; }
    return [200, DATA];
  };
  await p.queueAction('pause', {});
  seen.push([sent.map(s => s[0]), p.pending, p.shownPanels.includes('queue'), p.queue.busy]);
}
print(seen);
""")
		self.assertEqual(out, [[["POST"], True, True, False], [["POST"], False, False, False], [["POST"], False, False, False],
		                       [["POST", "GET"], False, True, False]])

	def test_faults_keep_the_last_answer(self):
		"""A refused read, a broken answer and an older answer."""
		out = self.node("""
const p = view(), seen = [];
for (const answer of [[404, 'no such API resource'], [200, {machines: 1}], [200, DATA], [503, 'down']]) {
  serve = () => answer;
  await p.loadQueue();
  seen.push([!!p.queue.data, p.queue.error, p.queueStale()]);
}
let release;
serve = () => new Promise(r => { release = r; });
const old = p.loadQueue();
serve = () => [200, Object.assign({}, DATA, {paused: true})];
await p.loadQueue();
release([200, DATA]);
await old;
print({seen, paused: p.queue.data.paused});
""")
		self.assertEqual(out["seen"], [[False, "no such API resource", True], [False, "incomplete answer", True], [True, "", False], [True, "down", True]])
		self.assertTrue(out["paused"], "an older answer must not overwrite a newer one")

	def test_actions(self):
		"""Each button sends one action with the server id and reads again; cancel asks first; a refusal is shown."""
		out = self.node("""
const p = view();
await p.loadQueue(); sent.length = 0;
p.cancelJob(p.queueJob(11));
const asked = [p.modal.kind, p.modal.okLabel, p.modal.backLabel, p.modal.text, sent.length];
await p.modal.go();
await new Promise(r => setTimeout(r, 20));
await p.queueAction('first', {job: 14});
await p.queueAction('pause_machine', {machine: 'box'});
const calls = sent.slice();
serve = method => method === 'POST' ? [409, 'already finished'] : [200, DATA];
await p.queueAction('retry', {job: 9});
print({asked, calls, said: p.said, busy: p.queue.busy});
""")
		self.assertEqual(out["asked"], ["confirm", "Cancel job", "Keep it", '"Test pack, Python 3.12" is stopped now.', 0])
		post = lambda **fields: ["POST", "/queue/action", dict(server_id="s1", **fields)]
		read = ["GET", "/queue", None]
		self.assertEqual(out["calls"], [post(action="cancel", job=11), read, post(action="first", job=14), read, post(action="pause_machine", machine="box"), read])
		self.assertEqual(out["said"], [["already finished", "danger"]])
		self.assertFalse(out["busy"])

	def test_next_agents(self):
		"""What a row says, who may release it, and the actions of its buttons."""
		out = self.node("""
const p = view();
await p.loadQueue(); sent.length = 0;
const rows = p.queue.data.agents.rows;
const said = rows.map(r => [p.queueAgentFacts(r), p.queueAgentWhy(r)]);
p.removeAgent(rows[0]);
const asked = [p.modal.text, p.modal.okLabel, sent.length];
await p.modal.go();
await new Promise(r => setTimeout(r, 20));
print({said, asked, sent: sent[0][2]});
""")
		self.assertEqual(out["said"], [["#21 · Demo project · T42 · claude or gpt", "Load 11.8 with 1 young agent, limit 11"], ["#22 · Demo project", "Waits for T42"],
		                               ["#23 · Demo project · T42 · claude", "Held: by hand"],
		                               ["#24 · Demo project · T43 · claude", "Held: the brief changed since it was queued. The master must release it."]])
		self.assertEqual((out["asked"], out["sent"]), (['"parser-fix" leaves the queue.', "Remove", 0], {"server_id": "s1", "action": "cancel", "job": 21}))

	def test_log(self):
		"""The log is read for the job of the dialog; an empty one and a refusal are shown."""
		out = self.node("""
const p = view(), texts = [];
await p.loadQueue();
for (const answer of [[200, {job: 9, text: 'line 1\\nline 2'}], [200, {job: 9, text: ''}], [404, 'no such job']]) {
  serve = () => answer; sent.length = 0;
  await p.openQueueLog(p.queueJob(9));
  texts.push([p.modal.text, p.modal.error, p.modal.loading, sent[0][1]]);
}
print(texts);
""")
		self.assertEqual(out, [["line 1\nline 2", "", False, "/queue/log?job=9"], ["", "", False, "/queue/log?job=9"],
		                       ["", "The log could not be read: no such job", False, "/queue/log?job=9"]])

	def test_view_choices(self):
		"""Height, order and hiding of the panel are saved; it has no project filter."""
		from smk.dashboard import api_views
		self.assertIn("queue", api_views._VIEW_PANELS)
		self.assertNotIn("queue", api_views._PROJECT_PANELS)


class Server(unittest.TestCase):
	"""The handlers behind the page, on a queue folder of their own."""

	@classmethod
	def setUpClass(cls):
		sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
		import queue_fixture as fx
		saved = dict(os.environ)
		cls.addClassCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
		cls.q = fx.load(str(ROOT))
		env = fx.Env(cls.q).__enter__()
		env.machines([env.local("one"), env.local("two")])
		from smk.dashboard import api_core, queue_api
		cls.api, cls.core = queue_api, api_core

	def test_log_of_the_job_asked_for(self):
		for number, text in ((1, "first"), (12, "twelfth")):
			with open(self.q.store.log_file(number), "w") as f:
				f.write(text)
		for number, text in ((1, "first"), (12, "twelfth")):
			self.assertEqual(self.api.get_log(None, {"job": [str(number)]}), {"job": number, "text": text})

	def test_a_job_number_is_plain_digits(self):
		for bad in ("\u00b2", "\u0661", "", "1234567890", "-1", "1\n"):
			with self.subTest(bad):
				with self.assertRaises(self.core.ApiError) as raised:
					self.api.get_log(None, {"job": [bad]})
				self.assertEqual(raised.exception.status, 400)

	def test_pause_of_one_machine(self):
		from unittest.mock import patch
		with patch.object(self.core, "_require_server"):
			status, _ = self.api.post_action(None, {"action": "pause_machine", "machine": "one"})
		self.assertEqual(status, 200)
		state = self.q.store.load()
		self.assertEqual((state["paused_machines"], state["paused"]), (["one"], False))

	def test_order_and_holds_of_agent_rows(self):
		"""Move, hold and release through the page; a hold that is not by hand needs the master."""
		from unittest.mock import patch
		from smk.jobqueue import agent_job
		for name in ("a", "b", "c"):
			agent_job._hand_in(agent_job._row("agent", name, 1, {"job": name, "brief": "/x", "sha": "", "providers": [], "fence": 1}))
		first = self.q.store.load()["jobs"][0]["id"]

		def act(name, number, **more):
			with patch.object(self.core, "_require_server"):
				try:
					return self.api.post_action(None, dict({"action": name, "job": number}, **more))[0]
				except self.core.ApiError as ex:
					return ex.status
		order = lambda: [r["title"] for r in self.api.get_queue(None, {})["agents"]["rows"]]
		row = lambda: self.api.get_queue(None, {})["agents"]["rows"]
		self.assertEqual((act("move", first, where="down"), order()), (200, ["b", "a", "c"]))
		self.assertEqual((act("move", first + 2, where="top"), order()), (200, ["c", "b", "a"]))
		self.assertEqual((act("move", first, where="up"), order()), (200, ["c", "a", "b"]))
		self.assertEqual((act("move", first, where="aside"), act("move", first + 2, where="up")), (409, 409))
		self.assertEqual((act("hold", first), row()[1]["by_hand"], act("release", first), row()[1]["held"]), (200, True, 200, False))
		self.q.store.update(lambda s: self.q.store.job(s, first)["start"].update(held={"by": "brief", "why": "the brief changed"}))
		self.assertEqual((act("release", first), row()[1]["held"]), (409, True))


if __name__ == "__main__":
	unittest.main()
