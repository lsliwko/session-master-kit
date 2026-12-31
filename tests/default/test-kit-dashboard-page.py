#!/usr/bin/env python3
"""Dashboard page behaviour: the commit switch, the question and agent windows, read replies, task blockers, the heat map and a task list
that could not be built whole.
Usage: python3 -I test-kit-dashboard-page.py [KIT_ROOT]"""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper; a direct run gets folders of its own)
sys.path.pop(0)

ROOT = Path(sys.argv.pop() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2])
KIT = ROOT / "session-master-kit"
ASSETS = KIT / "assets" / "v2"
HARNESS = next(node.value.value for node in ast.parse(Path(__file__).with_name("test-kit-project-names.py").read_text(encoding="utf-8")).body
               if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PAGE_HARNESS")
# A page whose requests are answered by `serve(method, path, body)` -> [status, data]; every request is kept in `sent`.
SERVE = """
const sent = [];
let serve = () => [200, {}];
stub.fetch = async (url, init) => {
  const path = url.replace('/api/v2', ''), body = init.body && JSON.parse(init.body);
  sent.push([init.method, path, body]);
  const [status, data] = await serve(init.method, path, body);
  return {ok: status < 300, status, json: async () => status < 300 ? {ok: true, data} : {ok: false, error: {code: 'conflict', message: data}}};
};
const view = () => {
  const p = page(META, {});
  p.$nextTick = () => {}; p.toast = (text, kind) => (p.said = p.said || []).push([text, kind || 'success']);
  p.openModal = (kind, fields) => { p.modal = Object.assign({kind, error: ''}, fields); };
  return p;
};
(async () => {
"""
sys.path.insert(0, str(KIT))


class Page(unittest.TestCase):
	"""The page's own functions, run by node."""

	def node(self, body):
		"""Run JavaScript with node and return the result; skip without node."""
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		with tempfile.TemporaryDirectory() as folder:
			script = Path(folder, "page.js")
			script.write_text(HARNESS + SERVE + body + "\n})();", encoding="utf-8")
			done = subprocess.run([node, str(script), str(ASSETS / "app.js")], capture_output=True, text=True, timeout=300)
		self.assertEqual(done.returncode, 0, done.stderr)
		return json.loads(done.stdout)

	def test_commit_switch(self):
		"""The saved rows show at once; an old stamp alone is sent again; a changed value is refused with a message."""
		out = self.node("""
const rows = (git, stamp) => [{key: 'beta', name: 'Beta', path: '/b', git, stamp}];
const run = async (now, box) => {
  const p = view(); sent.length = 0;
  serve = (method, path, body) => method === 'GET' ? [200, {rows: now}]
    : body.stamp === 'new' ? [200, {message: 'Saved: beta commit', rows: rows('commit', 'after')}] : [409, 'The settings file changed.'];
  p.askConfirm = (title, text, label, go) => { p.go = go; };
  p.panels.projects = {version: '1', data: {rows: rows('read-only', 'old')}};
  p.setCommit(p.panels.projects.data.rows[0], {checked: box});
  await p.go();
  return {posts: sent.filter(x => x[0] === 'POST').map(x => x[2].stamp), row: p.panels.projects.data.rows[0], said: p.said, busy: p.busy};
};
print({old: await run(rows('read-only', 'new'), true), real: await run(rows('deny', 'new'), true)});
""")
		self.assertEqual(out["old"]["posts"], ["old", "new"])
		self.assertEqual((out["old"]["row"]["git"], out["old"]["row"]["stamp"]), ("commit", "after"))
		self.assertEqual(out["old"]["said"], [["Saved: beta commit", "success"]])
		self.assertEqual(out["real"]["posts"], ["old"])
		self.assertEqual((out["real"]["row"]["git"], out["real"]["busy"]), ("deny", False))
		self.assertEqual(out["real"]["said"], [["The settings file changed.", "danger"]])

	def test_question_window(self):
		"""It opens before the conversation arrives, a late or closed one changes nothing, opening marks it as read, a failure can be retried."""
		out = self.node("""
const p = view();
p.panels.questions = {version: '1', data: {open: [{id: 4, title: 'Which', revision: 2, read: false}], other: []}};
let answer;
serve = method => method === 'PATCH' ? [200, {}] : new Promise(r => answer = r);
const thread = {id: 4, revision: 2, read: false, options: [], topic: '', messages: []};
const first = p.openQuestion(4);
const out = {waiting: [p.modal.kind, p.modal.title]};
await new Promise(r => setTimeout(r, 0)); answer([200, thread]); await first; await new Promise(r => setTimeout(r, 0));
out.loaded = p.modal.kind; out.marked = sent.filter(x => x[0] === 'PATCH'); out.row = p.panels.questions.data.open[0].read;
const second = p.openQuestion(4);
await new Promise(r => setTimeout(r, 0)); p.modal = {kind: null}; answer([200, thread]); await second;
out.closed = p.modal.kind;
const third = p.openQuestion(4);
await new Promise(r => setTimeout(r, 0)); answer([503, 'busy']); await third;
out.failed = [p.modal.kind, p.modal.error];
print(out);
""")
		self.assertEqual(out["waiting"], ["questionLoading", "Which"])
		self.assertEqual((out["loaded"], out["row"], out["closed"]), ("question", True, None))
		self.assertEqual(out["marked"], [["PATCH", "/questions/4/read", {"read": True, "revision": 2}]])
		self.assertEqual(out["failed"], ["questionLoading", "busy"])

	def test_replies(self):
		"""Unread replies stand on top; "Answered" is green until read; a new question starts as "Master decides"."""
		page = (ASSETS / "index.html").read_text(encoding="utf-8")
		click = page[:page.index(">+ Add question<")].rsplit('@click="', 1)[1].split('"')[0]
		out = self.node("""
const p = view();
const q = (id, read, turn = 'answered') => ({id, read, turn, topic: 'T1', title: 'x', rank: turn === 'author' ? [2, 2] : [1, 4]});
p.panels.questions = {version: '1', data: {open: [q(1, false, 'author')], other: [q(2, true), q(3, false)]}};
const out = {order: p.questionsShown().map(r => r.id),
  buttons: [q(3, false), q(2, true), q(1, false, 'author')].map(x => [p.questionAction(x), p.questionActionClass(x)])};
p.meta = {...META, default_project: 'Alpha App'};
vm.runInContext('(function (p) { with (p) { ' + %s + '; } })', stub)(p);
out.preset = p.modal.project;
print(out);
""" % json.dumps(click))
		self.assertEqual(out["order"], [3, 1, 2])
		self.assertEqual(out["buttons"], [["Answered", "btn-success"], ["Answered", "btn-primary"], ["Answer", "btn-primary"]])
		self.assertEqual(out["preset"], "(master decides)")

	def test_worker_output_and_blockers(self):
		"""A worker opens the output of its own run only; a task's open dependencies are the ones its label names."""
		out = self.node("""
const p = view();
p.panels.context = {version: '1', data: {context: {subagents: [{name: 'a', run_id: 'r1', project_id: 'home'}, {name: 'n', native_id: 'x', project_id: 'home'}]}}};
const t = {project_id: 'home', dependencies: [{ref: 'Q2', state: 'open'}, {ref: 'T3', state: 'met'}, {ref: 'T4', state: 'open'}]};
print({found: [{agent: 'a', run_id: 'r1'}, {agent: 'a', run_id: null}, {agent: 'a', run_id: 'r0'}, {agent: 'n'}, {agent: 'b'}].map(w => !!p.workerAgent(t, w)),
  other: !!p.workerAgent({project_id: 'beta'}, {agent: 'a'}), open: p.openDependencies(t).map(d => d.ref),
  machine: (p.machineKey = 'm', p.workerAgent(t, {agent: 'a'}))});
""")
		self.assertEqual(out, {"found": [True, True, False, False, False], "other": False, "open": ["Q2", "T4"], "machine": None})

	def test_heat_map(self):
		"""Each day of a longer range names its total; cells and tooltips say "500k"."""
		out = self.node("""
const p = view(), options = {};
const data = {bucket: '1d', series: [{label: 'Dec 23', input: 1}], heatmap: {rows: ['Dec 23', 'Dec 22'], cells: [[0, 0, 500000, 900000, 1], [1, 0, 1500000, 2000000, 1], [0, 1, 7, 9, 1]]}};
stub.document.getElementById = () => ({clientWidth: 900, clientHeight: 100, style: {}});
p.d = () => data; p.opt = (id, key, fallback) => fallback; p.isHidden = () => false;
p.panelKey = () => 'u'; p.panels = {u: {version: '1'}}; p.chart = (id, option) => { options[id.split('-')[0]] = option; };
p.drawCharts();
const heat = options.heat;
print({rows: heat.yAxis.data, cell: heat.series[0].label.formatter({value: [0, 0, 500000]}), tip: heat.tooltip.formatter({value: [0, 0, 500000, 3, 0, 0]}),
  bar: options.chart.tooltip.valueFormatter(500000), all: vm.runInContext('heatRows', stub)(data, true)});
""")
		self.assertEqual(out["rows"], ["Dec 23 · 2M", "Dec 22 · 7"])
		self.assertEqual((out["cell"], out["bar"]), ("500k", "500k"))
		self.assertIn(" 500k tokens", out["tip"])
		self.assertEqual(out["all"], ["Dec 23 · 2.9M", "Dec 22 · 9"])

	def test_filters_send_no_request(self):
		"""Project, provider and a loaded range change what a panel shows without asking the server; only a range not loaded yet is read."""
		out = self.node("""
const p = view(); sent.length = 0;
p.refresh = () => sent.push('refresh'); p.$nextTick = () => {};
const usage = n => ({bucket: '1h', series: {label: ['01:00'], fresh: [n]}, heatmap: {rows: [], cells: []}});
const chart = {by_provider: {all: usage(5), claude: usage(3)}, by_project: {beta: {by_provider: {all: usage(2), claude: usage(1)}}}};
p.panels['usage:24h:*'] = {version: '1', data: chart};
p.panels['usage:7d:*'] = {version: '1', data: chart};
p.panels.context = {version: '1', data: {context: {subagents: [{name: 'a'}, {name: 'b', project_id: 'beta'}]}, master: {}}};
p.setOpt('usage-recent', 'provider', 'claude');
p.setOpt('usage-recent', 'range', '7d');
const provider = p.d('usage-recent').series;
p.setOpt('usage-recent', 'project', 'Beta-Site');
p.setGlobalProject('Beta-Site');
const out = {sent: [...sent], provider, project: p.d('usage-recent').series, agents: p.d('context').context.subagents.map(a => a.name)};
p.setOpt('usage-recent', 'range', '30d');
out.unloaded = sent;
print(out);
""")
		self.assertEqual(out["sent"], [])
		self.assertEqual(out["provider"], [{"label": "01:00", "fresh": 3}])
		self.assertEqual(out["project"], [{"label": "01:00", "fresh": 1}])
		self.assertEqual(out["agents"], ["b"])
		self.assertEqual(out["unloaded"], ["refresh"])

	def test_removed_panels_leave_the_saved_layout(self):
		"""A layout of an older version in the browser loses the removed panels in the order, the hidden list and the options it saves next."""
		out = self.node("""
stub.viewSettings = {};
const p = factory();	// the page's own saveLayout
p.meta = {...META, project_key: 'k', refresh_seconds: 30}; p.schedule = () => {};
let stored = JSON.stringify({order: ['locks', 'tasks', 'agents'], hidden: ['locks', 'models', 'processes'], refresh: 5,
  opts: {activities: {project: 'Beta-Site', model: 'all'}, tasks: {limit: 10}, 'usage-history': {range: '14d'}}});
stub.localStorage.getItem = () => stored; stub.localStorage.setItem = (key, value) => stored = value;
let queued; p.queueView = (key, value) => queued = JSON.parse(value);
p.loadLayout(); p.saveLayout();
print({queued, stored: JSON.parse(stored)});
""")
		kept = {"order": ["tasks"], "hidden": ["models"], "refresh": 5, "opts": {"tasks": {"limit": 10}}}
		self.assertEqual((out["queued"], out["stored"]), (kept, kept))

	def test_narrowed_panels(self):
		"""Each provider has its own result; context sub-agents and unread count are the project's; an unknown project waits."""
		out = self.node("""
const p = view();
const usage = n => ({series: {label: ['01:00'], fresh: [n]}});
p.panels['usage:24h:*'] = {version: '1', data: {by_provider: {all: usage(5), claude: usage(3)}}};
const provider = ['claude', 'all'].map(x => { p.setOpt('usage-recent', 'provider', x); return p.d('usage-recent').series[0].fresh; });
const context = {context: {subagents: [{name: 'a'}, {name: 'b', project_id: 'beta'}]}, master: {inbox_unread: 7}, by_project: {beta: {inbox_unread: 2}}};
const beta = p.narrow('context', context, 'beta', '');
print({provider, agents: beta.context.subagents.map(a => a.name), unread: beta.master.inbox_unread,
  unknown: p.narrow('task-groups', {totals: 9, by_project: {beta: {}}}, 'gone', '')});
""")
		self.assertEqual(out, {"provider": [3, 5], "agents": ["b"], "unread": 2, "unknown": None})

	def test_sorting_choices(self):
		"""Saved header sorting is loaded; the options show the saved choice; resetting a panel or the layout drops it; a partial list says so."""
		out = self.node("""
const p = view(), out = {};
stub.localStorage.getItem = () => '{"providers": [0, 1], "sqlite": [1, 1]}';
p.meta = {...META, project_key: 'k'}; p.closeModal = () => {};
p.loadSorting(); out.loaded = p.tableSort;
p.resetPanel('providers'); out.panel = p.tableSort;
p.queueView = () => {}; p.flushView = async () => {}; stub.location.reload = () => {};
await p.doResetLayout(); out.layout = p.tableSort;
p.setOpt('providers', 'sortBy', 'fresh'); out.option = p.sortOption('providers');
p.modal = {db: {recent_queries: []}}; out.whole = p.partialNote('db-queries');
p.modal = {db: {recent_queries: [{}]}}; out.partial = p.partialNote('db-queries');
print(out);
""")
		self.assertEqual(out["loaded"], {"providers": [0, 1], "sqlite": [1, 1]})
		self.assertEqual((out["panel"], out["layout"]), ({"sqlite": [1, 1]}, {}))
		self.assertEqual((out["option"], out["whole"]), ("fresh", ""))
		self.assertEqual(out["partial"], "Sorting covers only the rows listed here")

	def test_changed_projects(self):
		"""A new projects version in a panel answer reads the list again; it is applied once, and a renamed filter is saved."""
		out = self.node("""
const p = view(), out = {asked: 0, saved: 0};
p.meta = {...META, projects_version: 'v1'};
p.serverChanged = () => false; p.restoreViewFilters = async () => {}; p.loadProjects = () => out.asked++;
let version = 'v1';
serve = () => [200, {panels: {x: {version: '1', data: {}}}, generated_at: 'now', projects_version: version}];
await p.loadBatch(['x'], [], p.seq, '', undefined, 1, {}); out.same = out.asked;
version = 'v2';
await p.loadBatch(['x'], [], p.seq, '', undefined, 2, {});
p.saveLayout = () => out.saved++;
p.setOpt('tasks', 'project', 'Beta-Site'); out.saved = 0;
const renamed = v => ({...META, projects_version: v, project_name: v, project_names: [{name: 'Gamma', key: 'beta', folder: true, aliases: []}]});
p.applyProjects(renamed('v2'));
out.filter = p.opt('tasks', 'project'); out.stored = out.saved;
p.applyProjects({...renamed('v2'), project_name: 'other'});
out.name = p.meta.project_name;
print(out);
""")
		self.assertEqual((out["same"], out["asked"]), (0, 1))
		self.assertEqual((out["filter"], out["stored"], out["name"]), ("Gamma", 1, "v2"))

	def test_mark_read_and_message_text(self):
		"""A read question is not marked again, a moved-on one stays unread; unchanged text is left alone; a file link opens its path."""
		out = self.node("""
const p = view(), out = {}; sent.length = 0;
const row = {id: 4, revision: 2, read: false};
p.panels.questions = {version: '1', data: {open: [row], other: []}}; p.modal = {};
await p.markOpenedRead({id: 4, revision: 2, read: true}); out.again = sent.length;
serve = () => { row.revision = 3; return [200, {}]; };
await p.markOpenedRead({id: 4, revision: 2, read: false}); out.read = row.read;
win.marked = {Marked: class { use() {} parse(source) { return source; } }};
let writes = 0; const element = {set innerHTML(v) { writes++; }};
p.showMarkdown(element, 'same', []); p.showMarkdown(element, 'same', []); out.writes = writes;
out.opened = []; p.openQuestionPath = (event, ref) => out.opened.push(ref);
p.markdownClick({target: {closest: () => ({dataset: {ref: 'docs/a.py'}})}});
p.markdownClick({target: {closest: () => null}});
print(out);
""")
		self.assertEqual(out, {"again": 0, "read": False, "writes": 1, "opened": ["docs/a.py"]})

	def test_joint_review(self):
		"""The tag names state, batch and planned start from the batch list; the switch keeps the tagged tasks only; no list without the file."""
		from smk.dashboard import api_panels
		with tempfile.TemporaryDirectory() as folder:
			data = Path(folder, "batches.json")
			data.write_text(json.dumps({"batches": {"3": {"state": "waiting", "changes": [{"job": "one", "tasks": [2]}]}}}), encoding="utf-8")

			def states():
				"""Stands for smk.upkeep.batch.task_states() over the same file."""
				found = json.loads(data.read_text(encoding="utf-8"))["batches"]
				return {t: {"batch": int(n), "state": b["state"], "start": 0} for n, b in found.items() for c in b["changes"] for t in c["tasks"]}
			with patch.dict(sys.modules, {"smk.upkeep.batch": SimpleNamespace(task_states=states)}):
				joint = api_panels._joint_review()
				data.unlink()
				self.assertEqual(api_panels._joint_review(), {})
		with patch.dict(sys.modules, {"smk.upkeep.batch": None}):
			self.assertEqual(api_panels._joint_review(), {})
		out = self.node("""
const p = view(); sent.length = 0;
p.refresh = () => sent.push('refresh');
p.panels.tasks = {version: '1', data: {open: [{id: 1, title: 'x'}, {id: 2, title: 'y'}], recent_done: [], joint_review: JOINT}};
const all = p.tasksMatching().map(t => t.id);
p.setOpt('tasks', 'onlyJoint', true);
const out = {all, only: p.tasksMatching().map(t => t.id), text: [p.jointText(1), p.jointText(2)], sent};
p.panels.tasks = {version: '2', data: {open: [], recent_done: [{id: 1}, {id: 2}], joint_review: JOINT}};
out.recent = p.recentShown().map(t => t.id);
p.showAllTasks();
out.cleared = p.recentShown().map(t => t.id);
p.panels.tasks = {version: '1', data: {open: [{id: 1, title: 'x'}, {id: 2, title: 'y'}], recent_done: [], joint_review: JOINT}};
p.openBatch(2);
out.batch = [p.modal.batch, p.modal.tasks, p.batchTaskText(2)];
print(out);
""".replace("JOINT", json.dumps(joint)))
		self.assertEqual((out["all"], out["only"], out["sent"]), ([1, 2], [2], []))
		self.assertEqual(out["text"], ["", "Joint review: waiting"])
		self.assertEqual(out["batch"], [3, [2], "T2 y"])
		self.assertEqual((out["recent"], out["cleared"]), ([2], [1, 2]))


class TaskList(unittest.TestCase):
	"""A part of the task list that cannot be built is named in the log once and marks the panel."""

	def test_incomplete(self):
		"""A task list part that fails marks the answer as incomplete."""
		from smk.dashboard import api_panels, shared, tasks

		def broken():
			"""Stand in for a block that fails to build."""
			raise ValueError("bad block")
		ledger = SimpleNamespace(ledger_events=lambda _a: [], task_bookmarks=lambda _e: set(), bookmarked_before=lambda _n: False, t_load=broken, t_num=int)
		read = dict(progress=({}, {}), model_overrides={})
		with patch.object(shared, "ledger", ledger, create=True), patch.object(sys, "stderr") as log:
			self.assertEqual(tasks._collect_recent_done_tasks(**read), [])
			tasks._collect_recent_done_tasks(**read)
			self.assertTrue(api_panels._panel_tasks({}, None).get("incomplete"))
			self.assertEqual(sum("task list" in str(c) for c in log.write.call_args_list), 1)
			ledger.t_load = lambda: ([], [], [])
			tasks._collect_recent_done_tasks(**read)
			self.assertNotIn("incomplete", api_panels._panel_tasks({}, None))


if __name__ == "__main__":
	unittest.main()
