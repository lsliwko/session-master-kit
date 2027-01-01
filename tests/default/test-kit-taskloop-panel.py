#!/usr/bin/env python3
"""The dashboard's Task Loop panel: every Task Loop setting stands in it and nowhere else, with the same routes and saved values.
The page checks read the files; the behaviour checks run app.js with a local server stub under node (skipped without node)."""
import json, pathlib, re, shutil, subprocess, sys, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import kit  # noqa: E402,F401  (shared test helper: keeps a direct run away from the caller's folders)
sys.path.pop(0)

ASSETS = pathlib.Path(__file__).resolve().parents[2] / "session-master-kit/assets/v2"
PAGE, APP, CSS = ((ASSETS / name).read_text(encoding="utf-8") for name in ("index.html", "app.js", "app.css"))


def part(start, end):
	"""Return the page text between two markers."""
	return PAGE.split(start, 1)[1].split(end, 1)[0]


PANEL = part('<div data-panel="task-loop"', '<div data-panel="context"')
REST = PAGE.replace(PANEL, "")


class Page(unittest.TestCase):
	"""The task loop panel in the page and style sources."""
	def has(self, *texts):
		"""Assert that the panel contains every given text."""
		for text in texts:
			self.assertIn(text, PANEL)

	def test_settings_stand_only_in_the_panel(self):
		"""The task loop settings are in their own panel only, not elsewhere on the page."""
		for text in ("Automatically get the next task", "LOOP_SECTIONS", "Event notices", "addNudge()", "data-nudge", "setLoopProvider",
		             "Project agent limit", "max_parallel", "data-loop-status", "r.enabled", "setNudgeUnit"):
			self.assertIn(text, PANEL)
			self.assertNotIn(text, REST)
		for text in ("task-loop-settings", "openNudges", "'nudges'", "rule.task_loop_enabled", "suggest-doc-consolidations",
		             "Suggest similar document consolidations", "saveNudges"):
			self.assertNotIn(text, PAGE)
		for text in ("openNudges", "saveNudges", "'nudges'"):
			self.assertNotIn(text, APP)
		tasks = part('data-panel="tasks"', 'data-panel="task-loop"') if PAGE.index('data-panel="tasks"') < PAGE.index('data-panel="task-loop"') else part('data-panel="tasks"', 'data-panel="questions"')
		self.assertNotIn("task_loop", tasks)
		# The two manual consolidation actions stay with the databases.
		self.assertIn('id="run-consolidation-check"', REST)
		self.assertIn('id="consolidation-history"', REST)

	def test_frame_height_and_no_pause_button(self):
		"""The panel has its frame, save and cancel buttons and no pause or start button."""
		self.has(""":class="panelClass('task-loop')" x-show="!isHidden('task-loop')" :data-dirty="loopDirty() ? '1' : null">""",
		         """openModal('panel', { pid: 'task-loop' })""", 'class="card-body panel-body"', '@submit.prevent="saveLoop()"',
		         'novalidate @submit.prevent',
		         '@click="cancelLoop()">Cancel changes</button>', 'type="submit" class="btn btn-sm btn-primary" :disabled="busy || !loopDirty()">Save changes</button>',
		         ':disabled="busy || !loopDirty()" @click="cancelLoop()"', "Settings for this project")
		self.assertNotRegex(PANEL, r"(?i)\b(pause|resume|start loop|stop loop)\b")

	def test_status_and_configuration_facts(self):
		"""The panel shows the loop's state, heartbeat, configuration and messages."""
		self.has("""x-text="obs().state === 'stale' ? 'Heartbeat stale' : obs().late ? 'Heartbeat late' : cap(obs().state)\"""",
		         """obs().state === 'running' && !obs().late ? 'bg-green-lt' : obs().state === 'stopped' ? 'bg-secondary-lt' : 'bg-orange-lt'""",
		         """x-show="obs().stop_requested && obs().state !== 'stopped'">Stop requested<""",
		         """x-text="obs().beat_text ? 'Last heartbeat: ' + obs().beat_text + ' ago' : 'No heartbeat time'\"""",
		         """x-text="d('task-loop').task_loop.label\"""", """loop.config.require_quota === true ? 'On' : loop.config.require_quota === false ? 'Off' : 'Default'""",
		         """fmtGap(loop.config.interval_seconds) + ' interval · keep awake ' + (loop.config.keep_awake ? 'on' : 'off')""",
		         """'Stop gap ' + fmtGap(loop.config.stop_gap_seconds) + ' · first inbox repeat ' + fmtGap(loop.config.inbox_gap_seconds) + ' · stall fallback ' + fmtGap(loop.config.stall_seconds)""",
		         'x-text="status().reason"', 'x-text="status().recurring_error"', "status().warnings || []", "status().recurring || []",
		         "status().hints", "openQuestion(p.question)")

	def test_rows_keep_every_control(self):
		"""Provider switches and reminder rows keep all their controls."""
		self.has(""":checked="loop.edits[pc.id] ?? !!pc.task_loop_enabled\"""", '@change="setLoopProvider(pc, $event.target.checked)"',
		         'x-for="pc in catalog()"', 'x-text="pc.label"', 'x-for="section in LOOP_SECTIONS.slice(0, 2)"',
		         """r.id === 'task_review' ? 'Task review' : r.title || r.text || 'New reminder'""", '<summary>Edit text</summary>',
		         'x-init="$el.open = !r.text"', 'maxlength="3500" required x-model="r.text"',
		         '@click="loop.rows = loop.rows.filter(item => item.id !== r.id)">Delete</button>', 'x-text="loop.errors.providers"',
		         'data-loop-error x-show="loop.errors.rows" x-text="loop.errors.rows"', "Runs on the next loop tick after the interval.",
		         'x-show="!loop.rows && !loop.errors.rows">Loading reminders…')
		for text in ('x-model="r.enabled"', 'x-text="r.source"', "x-text=\"r.timing || 'Every'\"", ':title="intervalRange(r)"', '@input="r.amount =',
		             '$el.setCustomValidity(nudgeError(r))', "r.min_seconds ? [60, 3600] : [1, 60, 3600]", 'x-text="nudgeError(r)"',
		             "setNudgeUnit(r, Number($event.target.value))"):
			self.assertEqual(PANEL.count(text), 2, text)	# once for reminders and tasks, once for the event notices

	def test_controls_and_sections_show_only_when_they_apply(self):
		"""Controls are disabled while busy, and sections and errors show only when needed."""
		self.has(':disabled="busy" @change="setLoopProvider(pc, $event.target.checked)"',
		         '''x-show="loop.rows && (section.kind === 'reminder' || loop.rows.some(r => r.kind === section.kind))">''',
		         'role="alert" x-show="loop.errors.providers" x-text="loop.errors.providers"',
		         '<section data-nudges="special" x-show="loop.rows">', '''filter(item => item.kind === 'special')" :key="r.id">''')
		self.assertNotIn("d('tasks')", PANEL)
		for rule in (".loop-title { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }",
		             ".loop-timing { display: flex;"):
			self.assertIn(rule, CSS)

	def test_columns_stack_when_narrow(self):
		"""The style sheet stacks the panel columns and wraps rows on narrow screens."""
		for rule in (".loop-columns { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 26rem), 1fr));",
		             ".loop-providers { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr));",
		             ".loop-row { display: flex; flex-wrap: wrap;", ".loop-facts { display: flex; flex-wrap: wrap;"):
			self.assertIn(rule, CSS)


HARNESS = r"""
const vm = require('vm'), fs = require('fs');
let factory;
const hooks = {}, calls = [], focused = [], toasts = [];
const win = {addEventListener() {}, matchMedia: () => ({matches: false, addEventListener() {}}), location: {hash: '', search: '', pathname: '/'}};
const stub = {window: win, MutationObserver: class { observe() {} }, console, TextEncoder, TextDecoder, location: win.location, setTimeout, clearTimeout, setInterval() {},
  crypto: require('crypto').webcrypto, localStorage: {getItem: () => null, setItem() {}},
  document: {querySelector: () => null, getElementById: id => ({focus: () => focused.push(id)}), addEventListener(n, f) { hooks[n] = f; }, documentElement: {dataset: {}, setAttribute() {}}},
  Alpine: {data(n, f) { if (n === 'dash') factory = f; }, store() {}, directive() {}, magic() {}, raw: x => x}};
stub.performance = performance;	// a refresh is timed
stub.document.removeEventListener = () => {};
vm.createContext(stub);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), stub);
hooks['alpine:init']();
const get = text => vm.runInContext(text, stub);
let answer = async () => ({});
stub.answer = (method, path, body) => { calls.push([method, path, body && JSON.parse(JSON.stringify(body))]); return answer(method, path, body); };
vm.runInContext('api = (method, path, body) => answer(method, path, body)', stub);
const ROWS = () => [{id: 'task_review', kind: 'reminder', source: 'plugin: task_progress', enabled: true, text: 'go', seconds: 3600, timing: 'Every'},
  {id: 'ready', kind: 'special', source: 'plugin: task_progress', enabled: true, text: 'Ready', seconds: 1800, timing: 'Repeat every'},
  {id: 'finished', kind: 'special', source: 'system', enabled: true, text: 'Done', seconds: null, timing: 'On completion'}];
const CONFIG = {interval_seconds: 30, keep_awake: true};
function page() {
  const p = factory();
  p.$nextTick = f => f();
  p.toast = t => toasts.push(t); p.refresh = () => calls.push(['refresh']);
  p.onScreen = id => !p.isHidden(id);	// no page is drawn: every shown panel is on the screen
  p.panels.providers = {data: {providers: [{id: 'a', task_loop_enabled: true}, {id: 'b', task_loop_enabled: false}]}};
  return p;
}
const serve = async (method) => method === 'GET' ? {rows: ROWS(), config: CONFIG} : {rows: ROWS()};
const print = x => process.stdout.write(JSON.stringify(x));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Behaviour(unittest.TestCase):
	"""The task loop panel's script, run with node against a fake server."""
	def node(self, script):
		"""Run a script with the page harness in node and return its printed JSON."""
		out = subprocess.run(["node", "-", str(ASSETS / "app.js")], input=HARNESS + "(async () => {\n" + script + "\n})();",
		                     capture_output=True, text=True, timeout=150)
		self.assertEqual(out.returncode, 0, out.stderr)
		return json.loads(out.stdout)

	def test_panel_table_and_delays(self):
		"""The panel is listed after Tasks, with its sections and readable time gaps."""
		out = self.node("""
const panels = get('PANELS'), at = panels.findIndex(p => p.id === 'task-loop'), p = page();
print({panel: panels[at], before: panels[at - 1].id, sections: p.LOOP_SECTIONS, gaps: [30, 120, 179, 180, 200, 1200].map(p.fmtGap)});""")
		self.assertEqual(out["panel"], {"id": "task-loop", "title": "Task Loop", "data": "tasks", "height": "large", "wide": True})
		self.assertEqual(out["before"], "tasks")
		self.assertEqual(out["sections"], [{"kind": "reminder", "label": "Inbox reminders"}, {"kind": "task", "label": "Scheduled tasks"}])
		self.assertEqual(out["gaps"], ["30 s", "120 s", "179 s", "3 min", "200 s", "20 min"])

	def test_read_shows_saved_values_and_keeps_unsaved_ones(self):
		"""Loading shows saved rows, and later reads keep unsaved edits and report errors."""
		out = self.node("""
const p = page(); answer = serve;
await p.loadLoop();
const first = p.loop.rows.map(r => [r.amount, r.unit]), config = p.loop.config, clean = p.loopDirty(), same = p.loop.rows;
await p.loadLoop(); const kept = p.loop.rows === same;
p.loop.rows[0].amount = 2; const dirty = p.loopDirty();
calls.length = 0; await p.loadLoop(); const whileDirty = [calls.length, p.loop.rows[0].amount];
const h = page(); h.layout.hidden = ['task-loop']; calls.length = 0; await h.loadLoop(); const hidden = calls.length;
answer = async () => { throw new Error('down'); };
const e = page(); await e.loadLoop(); const error = e.loop.errors.rows;
answer = serve; await e.loadLoop(); const cleared = e.loop.errors.rows === undefined;
print({first, config, clean, kept, dirty, whileDirty, hidden, error, cleared});""")
		self.assertEqual(out["first"], [[1, 3600], [30, 60], [None, None]])
		self.assertEqual(out["config"], {"interval_seconds": 30, "keep_awake": True})
		self.assertEqual([out["clean"], out["kept"], out["dirty"]], [False, True, True])
		self.assertEqual(out["whileDirty"], [0, 2])
		self.assertEqual([out["hidden"], out["error"], out["cleared"]], [0, "down", True])

	def test_late_read_never_replaces_newer_data(self):
		"""A slow answer does not replace newer data or what was typed meanwhile."""
		out = self.node("""
const p = page(); let release;
const slow = text => new Promise(done => { release = () => done({rows: [{id: 'x', seconds: null, text}]}); });
answer = () => slow('old'); const a = p.loadLoop(), first = release;
answer = async () => ({rows: [{id: 'x', seconds: null, text: 'new'}]}); await p.loadLoop();
first(); await a; const late = p.loop.rows[0].text;
answer = () => slow('server'); const b = p.loadLoop(); p.loop.rows[0].text = 'typed'; release(); await b;
print({late, typed: p.loop.rows[0].text});""")
		self.assertEqual(out, {"late": "new", "typed": "typed"})

	def test_refresh_reads_the_panel_in_the_fast_phase(self):
		"""A refresh reads the panel once, together with the live data."""
		out = self.node("""
const p = page(), loads = []; let read = 0;
p.schedule = () => {}; p.load = async (ids, phase) => loads.push([phase, ids.includes('task-loop')]); p.loadLoop = async () => read++;
await p.poll(); print({loads, read});""")
		self.assertEqual(out, {"loads": [["questions", False], ["live", True], ["sqlite", False], ["stats", False]], "read": 1})

	def test_provider_switch_saves_only_what_changed(self):
		"""Saving sends only changed provider switches, and switching back leaves no change."""
		out = self.node("""
const p = page(); answer = serve; await p.loadLoop();
const [a, b] = p.catalog();
p.setLoopProvider(a, false); p.setLoopProvider(a, true); const undone = [Object.keys(p.loop.edits).length, p.loopDirty()];
p.setLoopProvider(b, true); const dirty = p.loopDirty();
calls.length = 0; await p.saveLoop();
print({undone, dirty, calls, b: b.task_loop_enabled, a: a.task_loop_enabled, edits: p.loop.edits, toasts, busy: p.busy});""")
		self.assertEqual([out["undone"], out["dirty"]], [[0, False], True])
		self.assertEqual(out["calls"], [["PATCH", "/settings", {"provider_rules": {"b": {"task_loop_enabled": True}}}], ["refresh"]])
		self.assertEqual([out["a"], out["b"], out["edits"], out["busy"]], [True, True, {}, False])
		self.assertEqual(out["toasts"], ["Task loop settings saved"])

	def test_rows_save_with_the_existing_route_and_cancel(self):
		"""Rows are saved through the reminder route, and cancel restores the saved values."""
		out = self.node("""
const p = page(); answer = serve; await p.loadLoop();
p.loop.rows[1].amount = 45; p.setLoopProvider(p.catalog()[0], false); p.loop.errors = {rows: 'x'};
p.cancelLoop(); const cancelled = [p.loop.rows[1].amount, p.loop.edits, p.loop.errors, p.loopDirty()];
p.loop.rows[1].amount = 45;
answer = async (m) => { const rows = ROWS(); rows[1].seconds = 2700; return {rows}; };
calls.length = 0; await p.saveLoop();
print({cancelled, calls, after: [p.loop.rows[1].amount, p.loopDirty()]});""")
		self.assertEqual(out["cancelled"], [30, {}, {}, False])
		self.assertEqual([c[:2] for c in out["calls"]], [["GET", "/task-loop/nudges"], ["PATCH", "/task-loop/nudges"], ["refresh"]])
		self.assertEqual(out["calls"][1][2], {"changes": [{"id": "ready", "seconds": 2700}], "deleted": []})
		self.assertEqual(out["after"], [45, False])

	def test_each_part_reports_its_own_failure(self):
		"""A failed save of rows or switches shows its own error and keeps only its changes."""
		out = self.node("""
const run = async failing => {
  const p = page(); answer = serve; await p.loadLoop();
  p.loop.rows[0].text = 'changed'; p.setLoopProvider(p.catalog()[1], true);
  answer = async (m, path) => { if (path === failing && m === 'PATCH') throw new Error('no'); return {rows: ROWS()}; };
  toasts.length = 0; calls.length = 0; await p.saveLoop();
  return {errors: p.loop.errors, paths: calls.map(c => c[1]), toasts: toasts.length, rows: p.loopRowsDirty(), edits: p.loop.edits, b: p.catalog()[1].task_loop_enabled};
};
print([await run('/task-loop/nudges'), await run('/settings')]);""")
		paths = ["/task-loop/nudges", "/task-loop/nudges", "/settings", None]
		self.assertEqual(out[0], {"errors": {"rows": "Reminders and notices not saved: no"}, "paths": paths, "toasts": 0, "rows": True, "edits": {}, "b": True})
		self.assertEqual(out[1], {"errors": {"providers": "Provider switches not saved: no"}, "paths": paths, "toasts": 0, "rows": False,
		                          "edits": {"b": True}, "b": False})

	def test_a_read_begun_before_the_save_is_dropped(self):
		"""A read started before a save does not overwrite the saved rows."""
		out = self.node("""
const p = page(); answer = serve; await p.loadLoop();
let release;
answer = () => new Promise(done => { release = () => done({rows: [{id: 'x', seconds: null, text: 'old'}]}); });
const read = p.loadLoop();
p.setLoopProvider(p.catalog()[1], true); answer = serve; await p.saveLoop();
release(); await read;
print(p.loop.rows[0].id);""")
		self.assertEqual(out, "task_review")

	def test_rows_stay_shown_after_a_save_the_server_answers_unchanged(self):
		"""The rows remain shown when a save gets the same values back from the server."""
		out = self.node("""
const p = page(); answer = serve; await p.loadLoop();
p.setNudgeUnit(p.loop.rows[0], 60); const dirty = p.loopDirty();
await p.saveLoop();
print({dirty, rows: p.loop.rows && p.loop.rows.map(r => [r.amount, r.unit]), after: p.loopDirty()});""")
		self.assertEqual(out, {"dirty": True, "rows": [[1, 3600], [30, 60], [None, None]], "after": False})

	def test_provider_error_goes_with_the_last_unsaved_switch(self):
		"""The provider error disappears once no unsaved switch remains."""
		out = self.node("""
const p = page(); answer = serve; await p.loadLoop(); const [a, b] = p.catalog();
p.setLoopProvider(a, false); p.setLoopProvider(b, true);
answer = async () => { throw new Error('no'); }; await p.saveLoop();
p.setLoopProvider(a, true); const one = p.loop.errors.providers;
p.setLoopProvider(b, false);
print({one, none: p.loop.errors.providers === undefined, dirty: p.loopDirty()});""")
		self.assertEqual(out, {"one": "Provider switches not saved: no", "none": True, "dirty": False})

	def test_outdated_failure_is_ignored_and_cancel_reads_again(self):
		"""A late failure of an older read is ignored, and cancel reads the rows again."""
		out = self.node("""
const p = page(); let fail;
answer = () => new Promise((done, no) => { fail = () => no(new Error('late')); }); const a = p.loadLoop(), first = fail;
answer = serve; await p.loadLoop(); first(); await a; const error = p.loop.errors.rows === undefined;
calls.length = 0; p.cancelLoop(); await new Promise(f => setTimeout(f, 10));
print({error, calls: calls.map(c => c.slice(0, 2))});""")
		self.assertEqual(out, {"error": True, "calls": [["GET", "/task-loop/nudges"]]})

	def test_save_locks_the_controls_and_starts_without_old_errors(self):
		"""Saving marks the page busy, clears old errors and reports success."""
		out = self.node("""
const p = page(); answer = serve; await p.loadLoop();
p.setLoopProvider(p.catalog()[1], true); p.loop.errors = {rows: 'old', providers: 'old'};
let release; answer = () => new Promise(done => { release = () => done({}); });
const save = p.saveLoop(); const during = [p.busy, p.loop.errors]; const seen = JSON.parse(JSON.stringify(during));
release(); await save;
print({seen, after: [p.busy, p.loop.errors], toasts});""")
		self.assertEqual(out, {"seen": [True, {}], "after": [False, {}], "toasts": ["Task loop settings saved"]})

	def test_bad_row_is_named_and_not_sent(self):
		"""An invalid row is named in the error message and nothing is sent."""
		out = self.node("""
const p = page(); answer = async (m) => m === 'GET' ? {rows: ROWS(), max_seconds: 5000} : {rows: ROWS()};
await p.loadLoop(); const range = p.intervalRange(p.loop.rows[0]), least = p.intervalRange({min_seconds: 300});
const run = async change => { p.cancelLoop(); await new Promise(f => setTimeout(f, 5)); change(p.loop.rows); calls.length = 0; await p.saveLoop(); return [p.loop.errors.rows, calls.filter(c => c[0] === 'PATCH').length]; };
print({range, least, long: await run(r => { r[0].amount = 2; }), blank: await run(r => { r[0].text = ' '; }), special: await run(r => { r[1].amount = 0; })});""")
		self.assertEqual([out["range"], out["least"]], ["From 1 to 5000 seconds", "From 300 to 5000 seconds"])
		lead = "Reminders and notices not saved: "
		self.assertEqual(out["long"], [lead + "go: Too long: use at most 5000 seconds.", 0])
		self.assertEqual(out["blank"], [lead + "New reminder: Enter the text.", 0])
		self.assertEqual(out["special"], [lead + "Ready: Too short: use 1 second or more.", 0])

	def test_save_sends_only_this_pages_changes_over_the_servers_rows(self):
		"""A save sends only this page's changes and deletions, not the server's other changes."""
		out = self.node("""
const p = page(); const mk = (id, text, seconds = 60) => ({id, kind: 'reminder', source: 'user', enabled: true, text, seconds});
let server = [mk('a', 'a'), mk('b', 'b'), mk('c', 'c'), mk('d', 'd'), mk('e', 'e', 3600), mk('g', 'untouched here, deleted elsewhere')], sent;
answer = async (m, path, body) => { if (m === 'PATCH') { sent = body; return {rows: server}; } return {rows: server}; };
await p.loadLoop();
p.loop.rows[0].text = 'mine'; p.loop.rows.splice(2, 1); p.loop.rows.push({...mk('new', 'n'), unit: 60, amount: 1});
p.setNudgeUnit(p.loop.rows.find(r => r.id === 'e'), 60);
p.loop.rows.find(r => r.id === 'd').text = 'kept';
p.loop.rows.find(r => r.id === 'b').enabled = false;
server = [mk('a', 'a'), mk('b', 'theirs'), mk('c', 'c'), mk('e', 'theirs', 3600), mk('f', 'added elsewhere')];
await p.saveLoop();
print(sent);""")
		whole = lambda id, text: {"id": id, "kind": "reminder", "source": "user", "enabled": True, "text": text, "seconds": 60}
		self.assertEqual(out, {"changes": [{"id": "a", "text": "mine"}, {"id": "b", "enabled": False}, whole("d", "kept"), whole("new", "n")], "deleted": ["c"]})

	def test_panel_reads_its_own_unfiltered_entry(self):
		"""The panel gets all projects' tasks even when the Tasks panel is filtered."""
		out = self.node("""
const p = page(), asked = []; p.schedule = () => {}; p.loadLoop = async () => {};
p.meta.project_names = [{name: 'Alpha', folder: true}, {name: 'Beta', folder: true}];
p.layout.opts = {tasks: {project: 'Alpha'}};
p.loadBatch = async (specs, v, seq, query) => { asked.push([specs.includes('tasks'), query]); };
await p.poll();
p.panels.tasks = {data: {open: [{id: 1, project: 'Alpha'}, {id: 2, project: 'Beta'}], recent_done: []}};
const ids = id => p.d(id).open.map(t => t.id);
print({reads: asked.filter(x => x[0]).map(x => x[1]), panel: ids('task-loop'), tasks: ids('tasks')});""")
		self.assertEqual(out, {"reads": [""], "panel": [1, 2], "tasks": [1]})

	def test_saved_panel_order_takes_new_panels_at_their_default_place(self):
		"""A saved panel order places panels it does not list at their default position."""
		out = self.node("""
const ids = get('PANELS').map(p => p.id);
const run = order => {
  const p = factory(), dom = [...ids, 'plugin-x'].map(id => ({dataset: {panel: id}})), shown = [...dom];
  const grid = {querySelectorAll: () => dom, appendChild: el => { shown.splice(shown.indexOf(el), 1); shown.push(el); }};
  stub.document.getElementById = () => grid; stub.Sortable = {create() {}};
  p.layout.order = order; p.mountGrid();
  return shown.map(el => el.dataset.panel);
};
const own = ids.filter(id => id !== 'task-loop').reverse();
const gone = ids.filter(id => !['task-loop', 'tasks', ids[0], ids[1]].includes(id));
print({ids, own, gone, a: run(own), b: run(gone), c: run([])});""")
		ids, own = out["ids"], out["own"]
		at = own.index("tasks") + 1
		self.assertEqual(out["a"], ["plugin-x"] + own[:at] + ["task-loop"] + own[at:])
		# No default predecessor present: the first new panel leads, the ones after it follow it.
		self.assertEqual(out["b"][:3], ["plugin-x", ids[0], ids[1]])
		self.assertEqual(out["b"][3:], [i for i in out["b"][3:] if i not in ids[:2]])
		self.assertEqual(sorted(out["b"][1:]), sorted(ids))
		self.assertEqual([i for i in out["b"] if i in out["gone"]], out["gone"])
		self.assertEqual(out["b"].index("task-loop"), out["b"].index("tasks") + 1)
		self.assertEqual(out["c"], ids + ["plugin-x"])

	def test_cron_line_is_explained_and_saved(self):
		"""A typed cron line is explained by the server and saved as the only change of its row."""
		out = self.node("""
const p = page(); const row = {id: 'task:a', kind: 'task', source: 'user', enabled: true, text: 't', seconds: 3600, timing: 'Every', cron: ''};
answer = async (method, path) => path.startsWith('/task-loop/cron') ? {words: 'At 09:00'} : {rows: [row]};
await p.loadLoop(); p.loop.rows[0].cron = '0 9 * * *'; await p.previewCron('0 9 * * *'); calls.length = 0; await p.saveLoop();
print({seen: p.loop.cronSeen, sent: calls.find(c => c[0] === 'PATCH')[2]});""")
		self.assertEqual(out["seen"], {"0 9 * * *": {"words": "At 09:00"}})
		self.assertEqual(out["sent"], {"changes": [{"id": "task:a", "cron": "0 9 * * *"}], "deleted": []})

	def test_new_reminder_and_provider_limits_dialog(self):
		"""A new reminder gets defaults and focus, and the provider dialog lists its fields."""
		out = self.node("""
const p = page(); answer = serve; await p.loadLoop();
p.addNudge(); const added = p.loop.rows[p.loop.rows.length - 1];
let dialog; p.openModal = (kind, fields) => { dialog = fields; p.modal = Object.assign({kind}, fields); };
p.panels.providers.data.settings = {};
p.openRules({id: 'a', task_loop_enabled: true, new_limits: [], limits: []});
print({added: [added.kind, added.enabled, added.amount, added.unit, /^custom_[0-9a-f]{12}$/.test(added.id)], focus: focused[0] === 'nudge-' + added.id,
  dirty: p.loopDirty(), rule: Object.keys(dialog.rule)});""")
		self.assertEqual(out["added"], ["reminder", True, 1, 3600, True])
		self.assertEqual([out["focus"], out["dirty"]], [True, True])
		self.assertEqual(out["rule"], ["instructions", "complexity", "low_below_pct", "low_instructions"])


if __name__ == "__main__":
	unittest.main()
