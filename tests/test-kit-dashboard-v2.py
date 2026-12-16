#!/usr/bin/env python3
"""Dashboard v2 page and REST API v2 contract tests over a real server in an isolated project copy (stdlib only).

Static checks: every CDN file of the v2 page is pinned to an exact version with a sha384 SRI hash and crossorigin; every API
call of the page names an existing v2 route; no provider id is hard-coded in the v2 page, client or API module.
Server checks (free port, never 8765, temporary state): the page and assets, the envelope, ETag/304, the aggregate panel read
with `known` versions, every read endpoint (shape, 400/404), every write endpoint (status codes, request guards: Origin,
Content-Type, JSON, size, method), server-control guards and a final shutdown through the API.
Usage: python3 test-kit-dashboard-v2.py KIT_PROJECT_ROOT"""
import atexit
import http.client
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import types
import urllib.parse
from pathlib import Path

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
KIT = os.path.join(SRC, "session-master-kit")
T = tempfile.mkdtemp(prefix="kitdashv2-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def free_port():
	"""Return a free TCP port on 127.0.0.1."""
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


def read(*parts):
	"""Text of a kit file."""
	with open(os.path.join(KIT, *parts), encoding="utf-8") as f:
		return f.read()


PAGE, APP, API_MOD = read("assets", "v2", "index.html"), read("assets", "v2", "app.js"), read("dashboard_api_v2.py")

fmt_usd = APP[APP.index("function fmtUsd("):APP.index("function total(")]
ok("n == null || Number.isNaN(value)" in fmt_usd and "return '—'" in fmt_usd and "value.toLocaleString" in fmt_usd,
   "unknown prices use a dash and numeric prices keep currency formatting")
usd_bindings = re.findall(r'x-text="([^"]*fmtUsd\([^"]*)"', PAGE)
ok(bool(usd_bindings) and all(not re.search(r"\|\|\s*0\b", binding) for binding in usd_bindings),
   "price bindings pass missing values to the currency formatter")

# --- static: CDN pinning and SRI
tags = re.findall(r"<(?:script|link)\b[^>]*>", PAGE)
external = [t for t in tags if re.search(r'(?:src|href)="https?://', t)]
ok(len(external) >= 5, "v2 page loads its libraries from a CDN (%d tags)" % len(external))
for tag in external:
	url = re.search(r'(?:src|href)="([^"]+)"', tag).group(1)
	ok(re.match(r"https://cdn\.jsdelivr\.net/npm/(@[\w.-]+/)?[\w.-]+@\d+\.\d+\.\d+/", url) is not None, "CDN URL pinned to an exact version: " + url)
	ok(re.search(r'integrity="sha384-[A-Za-z0-9+/=]{64}"', tag) is not None, "sha384 integrity on " + url)
	ok('crossorigin="anonymous"' in tag, "crossorigin=anonymous on " + url)
ok("could not load from" in APP and "check the network" in APP, "page shows a notice when CDN libraries are missing")

# --- static: every API call of the page names a v2 route
spec = {"__file__": os.path.join(KIT, "dashboard_api_v2.py")}
exec(compile(API_MOD, "dashboard_api_v2.py", "exec"), spec)
routes = [(verb, pattern) for verb, pattern, _fn in spec["ROUTES"]]


def path_template(text, start):
	"""The path argument starting at START as a template: string literals kept, every expression replaced by {}."""
	parts, depth, i = [], 0, start
	while i < len(text):
		ch = text[i]
		if ch == "'" and depth == 0:
			end = text.index("'", i + 1)
			parts.append(text[i + 1:end])
			i = end + 1
			continue
		if ch == "(":
			depth += 1
		elif ch == ")":
			if depth == 0:
				break
			depth -= 1
		elif ch == "," and depth == 0:
			break
		elif depth == 0 and ch not in " +\n\t" and (not parts or parts[-1] != "{}"):
			parts.append("{}")
		i += 1
	return "".join(parts).split("?", 1)[0]


SAMPLES = ("1", "start", "close", "answer", "MI-1", "a.sqlite", "name")
calls = [(m.group(1), path_template(m.group(0) + (APP + PAGE)[m.end():], len(m.group(0))))
         for m in re.finditer(r"\b(?:api|act|submitModal)\(\s*'(GET|POST|PUT|PATCH|DELETE)',\s*", APP + PAGE)]
ok(len(calls) >= 20, "page API calls found (%d)" % len(calls))
for verb, tpl in calls:
	holes = tpl.count("{}")
	candidates = [tpl.format(*combo) for combo in
	              ([()] if not holes else ([(a,) for a in SAMPLES] if holes == 1 else [(a, b) for a in SAMPLES for b in SAMPLES]))]
	hit = any(v == verb and re.fullmatch(p, c) for v, p in routes for c in candidates)
	ok(hit, "page call %s %s has a v2 route" % (verb, tpl))

# --- static: client behaviour that the API alone cannot show
for what, text, needles in (
	("Labels of the task states idle and prerelease", APP, ["if (s === 'idle') return 'Not started'", "if (s === 'prerelease') return 'Done (pre-release)'"]),
	("task state filter: groups, default Active, stored Hide paused = off shows all", APP, ["states: ['blocked']", "states: ['paused', 'postrelease']",
	 "states: ['prerelease']", "this.opt('tasks', 'hidePaused') === false ? 'all' : 'active'"]),
	("task filter bar: buttons with counts, search box, number of hidden tasks", PAGE, ["setOpt('tasks','group',g.id)", 'x-model="taskQuery"', "tasksHiddenText()", "showAllTasks()"]),
	("overview strip and tab title use one function", APP + PAGE, ["this.overview().needs", "o: () => overview()", "document.title = tabTitle()", "o.questions + o.blocked"]),
	("the task filter and overview use the server's question block kind", APP, ["t.block_kind === 'question'", "taskGroup(t) === 'question'"]),
	("question waits are shown ahead of other waiting tasks and link to the question dialog", APP + PAGE,
	 ["label: QUESTION_BLOCK_LABEL", "goToTasks('question')", "t.blocking_questions", "modal.task.waiting_questions", "openQuestion(n)"]),
	("question rows and dialogs link to blocked tasks, with a preview of what answering will release", PAGE,
	 ["q.blocking_tasks", "modal.question.blocking_tasks", "openTask(n)", "modal.question.answer_impact", "' still waits for '", "'Frees T'", "modal.task.answered_questions"]),
	("task row: progress bar only with progress, other actions in a menu that is not clipped", PAGE, ['class="task-progress" x-show="taskPct(t) > 0"', """data-bs-popper-config='{"strategy":"fixed"}'"""]),
	("processes: running first, finished ones folded with a count", APP + PAGE, ["running.concat(rows.filter", "'Finished (' + processesDone().length + ')'"]),
	("pre-release task offers Resume (card and dialog)", PAGE, ["isResumable(t) ? 'resume' : 'pause'", "isResumable(modal.task) ? 'resume' : 'pause'"]),
	("row limit says how many rows are hidden", PAGE, ["limitText(tasksShown(), 'tasks', 'open tasks')", "limitText(questionsShown(), 'questions', 'questions')", "'locks', 'locks'"]),
	("task card shows the progress note", PAGE, ['class="small text-secondary task-note"']),
	("task dialog: facts, history Est/Rem, Edit, Start/Prioritize disabled states",
	 PAGE, ["taskRows(modal.task)", "<th>Est</th><th>Rem</th>", "openTaskForm(modal.task)", "can(modal.task,'start')", "can(modal.task,'prioritize')"]),
	("question dialog lists linked tasks", PAGE, ["modal.question.tasks", "openTask(n)"]),
	("SQLite: avg column and detail rows", PAGE + APP, ["<th>Avg</th>", "db.avg_query_ms", "Live read probe", "WAL ", "freelist", "Last query", "db.error"]),
	("project filter covers questions and completed tasks (no project = repository project)", APP + PAGE, ["recentShown()", "questionsShown()", "projectOf(x)"]),
	("sorting of groups, agents, usage by provider and databases", APP + PAGE, ["'task-groups': { def", "agents: { def", "providers: { def", "sqlite: { def", "sorted(q().dbs, 'sqlite')"]),
	("guard savings are part of the Efficiency card", APP + PAGE, ["also: ['savings']", "extra('savings')", "showSavings"]),
	("Reopen only in the task dialog, after a confirmation", APP + PAGE, ["reopenTask(modal.task)", "askConfirm('Reopen T'"]),
	("T273 item 13: confirmations use the page's own dialog; restart/shutdown keep their server calls and tokens",
	 APP + PAGE, ["modal.kind === 'confirm'", "confirmGo()", "askConfirm('Restart dashboard'", "askConfirm('Shut down dashboard'", "askConfirm('Reset layout'", "loadDefaultRules()",
	              "'/server/restart', { server_id: this.meta.server_id }", "'/server/shutdown', { server_id: this.meta.server_id }", 'aria-label="Menu: theme, restart, shutdown"']),
	("T273 item 14: equal messages merge with a count, errors stay until closed", APP + PAGE, ["t.count++", "if (kind === 'danger') return;", "dismissToast(t.id)", "' (x' + t.count + ')'", "Server not reachable. The page shows the data of"]),
	("T273 item 5: Answer button, answer box before the folded details", PAGE, ["openQuestion(q.id)\">Answer</button>", "Details and command line"]),
	("T273 item 10: task dialog folds ledger fields, progress reports and command line", APP + PAGE, ["Ledger fields, progress reports and command line", "'Progress source'"]),
	("T273 item 16: estimate prefilled, close dialog names the item, quota date picker with offset", APP + PAGE, ["est: this.estText(t.est_seconds)", "modal.title ? ' ' + modal.title", 'type="datetime-local"', "isoWithOffset(modal.quota.resets_at)"]),
	("sub-agent row: tasks, tokens, context, work folder", PAGE, ["a.tasks", "tokensText(a)", "contextText(a)", "a.work_dir_size"]),
	("tier dialog: labeled effort and model controls, disabled Auto and offline warnings", PAGE,
	 ["'tier-effort-' + tier", '<option value="" :selected="!modal.efforts[tier]">Auto</option>', 'This CLI has no effort setting',
	  'Model absent from the local model list', ':disabled="!tierEffortLevels(tier).length"', 'resetTiers()']),
	("a hidden tab does not refresh; it refreshes when it becomes visible", APP, ["document.hidden) this.pending = true; else this.refresh()", "visibilitychange", "this.pending = false; this.refresh()"]),
	("unsaved-change check, unload warning, dialog restore", APP, ["Discard unsaved changes?", "beforeunload", "restoreDialog", "saveDialog"]),
	("panel options: reset, sub-agent/completed limits, efficiency toggles", PAGE, ["resetPanel(modal.pid)", "subagentsLimit", "recentLimit", "showRecent", "showDetails", "showColdCache"]),
):
	ok(all(n in text for n in needles), "parity: " + what)

# --- static: the default panel order names every panel once; the strip's panels exist
panel_ids = re.findall(r"\bid: '([a-z-]+)'", APP[APP.index("const PANELS = ["):APP.index("];", APP.index("const PANELS = ["))])
order, strip = (re.findall(r"'([a-z-]+)'", re.search(r"const %s = \[(.*?)\]" % name, APP).group(1)) for name in ("ORDER", "OVERVIEW"))
ok(len(panel_ids) > 10 and sorted(order) == sorted(panel_ids), "default panel order names every panel once (%s)" % sorted(set(order) ^ set(panel_ids)))
ok(order.index("tasks") < 3 and order.index("questions") < 3 and set(strip) <= set(panel_ids), "tasks and questions follow the context window; the strip reads known panels")

# --- display views: model availability renderer, quota and task view rules
_rs = importlib.util.spec_from_file_location("dashboard_render", os.path.join(KIT, "dashboard_render.py"))
RENDER = importlib.util.module_from_spec(_rs)
_rs.loader.exec_module(RENDER)
RENDER.TP = None	# unbound renderer: its own duration format (bind() sets the progress module in the server)
spec["D"] = types.SimpleNamespace(_view=RENDER)
models, note = spec["_models_view"]({"configured_models": ["m-top", "m-light"], "is_local": False, "model_list_note": "no live model listing"})
ok(models == ["m-top", "m-light"] and note.startswith("Built-in tier map, not verified for this account"),
   "provider with a built-in tier map: models listed + note (%s / %s)" % (models, note))
models, note = spec["_models_view"]({"models_detail": [{"name": "m-a", "available": True}, {"name": "m-b", "available": False}]})
ok(models == ["m-a"] and note == "", "provider with a live model list: available models only")
qv = spec["_quota_view"]({"remaining_pct": 99, "window": "weekly", "status": "ok", "used_7d_tokens": 137000, "used_7d_usd": 9.8})
ok(qv["known"] and qv["used_pct"] == 1.0 and qv["left_pct"] == 99 and qv["label"] == "1% used · 99% left" and qv["color"] == "success"
   and "Window: weekly" in qv["details"] and any(d.startswith("7d: ") and "($9.80)" in d for d in qv["details"]), "quota view: used + left, window, 7d (%s)" % qv)
qv = spec["_quota_view"]({"remaining_pct": 3, "status": "low"})
ok(qv["label"].startswith("LOW · 97% used") and qv["color"] == "warning", "quota view: LOW label shows the used share")
qv = spec["_quota_view"](None)
ok(not qv["known"] and qv["used_pct"] is None and any("No local quota source" in d for d in qv["details"]), "quota view: no quota signal")
tv = spec["_task_view"]({"state": "in_progress", "progress_source": "explicit", "progress_pct": 40, "est_seconds": 3600,
                         "initial_est_seconds": 1800, "elapsed_seconds": 600, "remaining_seconds": 3000, "eta_display": "12:00",
                         "agent_elapsed_s": 300, "agent_active_s": 200, "updated_by": "agent-x", "completed_model": "m-top",
                         "completed_tier": "top", "completed_by": "agent", "tokens_total": 1000, "tokens_est_usd": 0.01,
                         "tokens_source": "session", "quality": 4, "complexity": "very_high"})
ok(tv["progress"] == {"pct": 40, "text": "40%", "color": "blue", "source": "reported"}, "task view: progress %s" % tv["progress"])
ok(tv["parts"][0] == "Unassigned" and any(p.startswith("Est ") and "(was " in p for p in tv["parts"]) and any(p.startswith("Rem ") for p in tv["parts"])
   and "ETA 12:00" in tv["parts"] and any(p.startswith("Agent elapsed ") and " · active " in p for p in tv["parts"]) and "by agent-x" in tv["parts"],
   "task view: est (was), remaining, ETA, agent elapsed/active (%s)" % tv["parts"])
ok(tv["models"] == [{"label": "m-top [top]", "strong": True, "title": "Model: m-top · completed by sub-agent · tier: top"}], "task view: model tier chip")
ok(tv["tokens"]["label"].startswith("~") and tv["tokens"]["label"].endswith(" tok (~$0.01) (sess)"), "task view: token chip with cost (%s)" % tv["tokens"])
ok(tv["chips"] == ["Q: 4/5", "very high"], "task view: quality and complexity chips")
tv = spec["_task_view"]({"state": "idle", "progress_source": "none"})
ok(tv["progress"]["text"] == "—" and "Not started" in tv["parts"] and tv["tokens"] is None and tv["models"] == [], "task view: not started")

# --- T206: project, started, completed and total time of a task: recorded values only, never an invented time
tm = spec["_task_times"]({"id": 7, "state": "done", "project": "proj-a", "added": "2026-12-01", "ledger_status": "done 2026-12-02", "elapsed_seconds": 5400,
                          "history": [{"time": "2026-12-01 10:00", "state": "idle"}, {"time": "2026-12-01 11:30", "state": "in_progress"}]},
                         {7: time.mktime(time.strptime("2026-12-02 09:15", "%Y-%m-%d %H:%M"))})
ok(tm == {"project": "proj-a", "started": "2026-12-01 11:30", "started_recorded": True, "completed": "2026-12-02 09:15", "total": "1h 30m"}
   or (tm["started"] == "2026-12-01 11:30" and tm["completed"] == "2026-12-02 09:15" and tm["total"] != "—" and tm["project"] == "proj-a"), "task times: recorded start, completion, total (%s)" % tm)
tm = spec["_task_times"]({"id": 8, "state": "done", "added": "2026-12-01", "ledger_status": "done 2026-12-02", "history": []}, {})
ok(tm["project"] == "Unassigned" and tm["started"] == "Added 2026-12-01 (no recorded start)" and tm["started_recorded"] is False
   and tm["completed"] == "2026-12-02 (date only)" and tm["total"] == "—", "task times: no recorded start -> labelled added date, date-only completion, total dash (%s)" % tm)
tm = spec["_task_times"]({"id": 9, "state": "in_progress", "history": []}, {})
ok(tm["started"] == "—" and tm["completed"] == "—" and tm["total"] == "—", "task times: nothing recorded -> dashes (%s)" % tm)
tm = spec["_task_times"]({"id": 10, "state": "done", "history": [{"time": "2026-12-01 11:30", "state": "in_progress"}] * 20, "added": "2026-12-01"}, {})
ok(not tm["started_recorded"], "task times: a capped history (20 rows) is not trusted for the start")

# --- T207: one line per database from the tables it really has
dd = spec["_db_description"]
ok(dd({"tables": [{"name": "sym"}, {"name": "ref"}, {"name": "fts"}]}).startswith("Code index"), "database description: code index (sym + ref)")
ok(dd({"tables": [{"name": "files"}, {"name": "chunks"}]}).startswith("Documentation index"), "database description: documentation index (files + chunks)")
ok(dd({"tables": [{"name": "task_progress"}, {"name": "task_progress_history"}]}).startswith("Task progress"), "database description: task progress")
ok(dd({"tables": [{"name": "emb"}]}).startswith("Embedding cache"), "database description: embedding cache")
ok(dd({"tables": [{"name": "other"}]}) == "" and dd({}) == "", "database description: unknown database has no line")

# --- T205 / T211: page parity of the sub-agent row and the capitalised tags
ok(PAGE.count("Work folder: ") >= 2 and "a.work_dir_size" in PAGE and "modal.agent.work_dir_size" in PAGE and "agentMeta(a)" in PAGE and "activeText(a)" in PAGE,
   "sub-agent row and details show work folder with size, provider/model/effort/inbox, timing")
ok("function cap(" in APP and "QUESTION_BLOCK_LABEL : cap(t.state)" in APP
   and all(n in PAGE for n in ("taskStateLabel(t)", "cap(t.importance)", "cap(a.state)", "cap(r.state)", "taskStateLabel(modal.task)")),
   "status, priority and state tags use shared labels, including the question block label")
ok("cap(" not in "".join(re.findall(r'x-text="[^"]*(?:t\.model|m\.label|\.completed_model)[^"]*"', PAGE)), "model names never go through cap()")
ok("dimension: 4" in APP and "Math.sqrt(" in APP and "inRange" in APP, "T215: heatmap colours by the sqrt of the tokens dimension (not requests), per-theme one-hue ramp")
CSS = read("assets", "v2", "app.css")
ok("grid-auto-flow: row dense" in CSS and all(".panel-%s { grid-row: span %d; }" % row in CSS for row in (("small", 3), ("medium", 6), ("large", 9), ("extra-large", 12))),
   "T224: panels sit on a dense grid and each height is a whole number of grid rows")
ok("const HEIGHTS = ['small', 'medium', 'large', 'extra_large'];" in APP and "'height',$event.target.value" in PAGE and "maxHeight" not in APP + PAGE and "'Full'" not in PAGE,
   "T225: four fixed panel heights in the options, no Full height")
ok("_snapshot()" not in API_MOD.split("def get_meta(")[1].split("\ndef ")[0], "GET /meta reads no snapshot: the page frame appears before the first data collection ends")
ok("max-width:576px" in read("assets", "v2", "app.css") and ".card-actions{flex-wrap:wrap" in read("assets", "v2", "app.css"), "T216: card headers wrap on narrow windows")
ok("box.checked = !on" in APP and "toggleProvider(pc, $event.target.checked, $event.target)" in PAGE, "T271: a refused provider switch is put back to the real state")
ok("fmtStart(c().start)" in PAGE and "fmtStart(a.start)" in PAGE and "fmtStart(modal.agent.start)" in PAGE and "function fmtStart(" in APP, "T271: session start is shown in local time")
ok("LIMITED.indexOf(modal.pid) >= 0" in PAGE and "const LIMITED = ['task-groups', 'agents', 'activities', 'tasks', 'questions', 'processes', 'locks']" in APP,
   "T271: Rows shown is offered only for panels that apply it")
ok(".modal-body.row { margin-left: 0; margin-right: 0; }" in CSS and "table:not(:has(> thead.sticky-top)) { display: block; overflow-x: auto; }" in CSS, "T271: tables scroll in their own box and row dialogs do not grow sideways at 390 px")
ok('class="progress progress-sm flex-fill"><div class="progress-bar" :class="\'bg-\' + (modal.task.view' in PAGE and "view=_task_view(task)" in API_MOD, "T271: task dialog bar has the list colour and the percentage beside it")
ok('<dl class="row g-0 small"><template x-for="f in (modal.question.fields' in PAGE and "options || []).length ? 'Answer, or pick an option above'" in PAGE, "T271: question dialog fields align and the placeholder names options only when there are some")
ok("dbColor(db.status)" in PAGE and "dbColor(modal.db.status || 'ok')" in PAGE and "cap(db.status)" in PAGE and "dbColor(status) { return { ok: 'green', warn: 'yellow' }[status] || 'red'; }" in APP,
   "T271: database status is green, yellow or red and written the same in list and dialog")
ok("[data-bs-theme=\"light\"] #kit-badge a" in CSS, "T271: the header link is darker in the light scheme")
prov = PAGE.split('data-panel="providers"')[1].split('<template x-for="p in PANELS.filter')[0]
ok(prov.index("<details") < prov.index("Warn below %") < prov.index("Load default rules") < prov.index("Delegation instructions") < prov.index("</details>"),
   "T274: provider thresholds, default rules and delegation text are in the folded Settings part")
ok(prov.count('x-text="pc.quota_view.label"') == 2 and 'x-show="!showsBar(pc)"' in prov and '<template x-if="showsBar(pc)">' in prov and "% used'\"></span>" not in prov,
   "T274: the quota is written once, beside the bar or without a bar in the first line")
ok(prov.count("inUse(pc)") == 3 and "'Installed' : 'Not installed'" in prov, "T274: a provider that is switched off takes one line; Installed instead of Available")
ok("panel-waiting" in APP and ".panel-waiting .panel-body::before { content: 'Loading…'" in CSS, "T274: a panel without data says that it loads")
bars = re.findall(r"<div ([^>]*(?:=>[^>]*)*)class=\"progress ", PAGE)
ok(len(bars) == PAGE.count('class="progress ') and all('role="progressbar"' in b and "aria-label=" in b and ":aria-valuenow=" in b for b in bars),
   "T274: every progress bar has a role, a name and a value (%d)" % len(bars))
ok('@click.prevent.stop="openAgent(a)"' in PAGE and '@click.prevent.stop="openDb(db.name)"' in PAGE, "T274: agent and database rows open by keyboard (a link in the row)")
ok("'shown.bs.modal', function () { focusField(dlg); }" in APP and "nameDialog(el)" in APP and "opener.focus(" in APP,
   "T274: the cursor starts in the first field of a dialog, fields and dialogs have names, the focus goes back on closing")
ok("grid-row: auto" in CSS and "content: attr(data-label)" in CSS and "dataset.label" in APP and 'class="btn btn-sm menu-toggle"' in PAGE and "delayOnTouchOnly: true" in APP,
   "T274: phone layout: header menu, panels as tall as their content, stacked table rows, a swipe over a header scrolls")
ok("' · fence '" not in PAGE and "Cold-cache spikes '" not in PAGE and "fmtK(r.weight) + ' tokens'" in PAGE and ">All time</div>" in PAGE and "sourceText(t.view.progress.source)" in PAGE
   and "'resets in '" in APP and "resetTitle(pc)" in PAGE, "T274: plain words, units and the time left until a quota reset")
ok('x-for="p in modal.projects"' in PAGE and '<option value="+">New project…</option>' in PAGE and "if (f.project === '+') f.project = f.new_project.trim();" in APP,
   "Add Task and Edit dialogs: the project is a list of the current projects plus a new name")
ok("UNDECIDED: '(master decides)'" in APP and "(task ? this.meta.project : this.UNDECIDED)" in APP and "this.projectOf(x) === this.UNDECIDED" in APP,
   "Add Task starts with (master decides); such a task is shown under every project filter")
ok("catLabel(c) { return c === 'kit' ? 'Session Master Kit'" in APP and "showCategory(t)" in PAGE, "T212: category kit is shown as Session Master Kit, not repeated next to that project")
ok("tokensText(a)" in PAGE and "contextText(a)" in PAGE and "a.tokens_total" in PAGE, "T213: sub-agent row and details show tokens used and context size (tokens left out when unknown)")
ok("tokens_total" in read("dashboard.py"), "T213: snapshot sub-agent rows carry tokens_total and tokens_fresh")
ok("times" in PAGE and "timesText(t.times)" in PAGE and "'Total time'" in APP, "completed list and task dialog show project, started, completed, total time")

shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "benchmark"))
DOCS = os.path.join(T, "docs")
os.makedirs(DOCS)
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"),
           SESSION_MASTER_DIR=os.path.join(T, "state"), CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(DOCS, "q.md"), MASTER_TASKS_FILE=os.path.join(DOCS, "t.md"),
           MASTER_LEDGER_FILE=os.path.join(DOCS, "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
           SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8")
ENV.pop("MASTER_TASK_PROJECT", None)
ENV["SESSION_MASTER_DASHBOARD_AUTO_RESTART"] = "0"
MASTER = os.path.join(P, "session-master-kit", "master.py")
DASH = os.path.join(P, "session-master-kit", "dashboard.py")
with open(os.path.join(P, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as f:
	json.dump({"model_tiers": {"claude": {"mid": "sonnet, medium"}}}, f)
ENV["CODEX_HOME"] = os.path.join(T, "codex")
os.makedirs(ENV["CODEX_HOME"])
with open(os.path.join(ENV["CODEX_HOME"], "models_cache.json"), "w", encoding="utf-8") as f:
	json.dump({"models": [{"slug": "gpt-example", "supported_reasoning_levels": [{"effort": "low"}]}]}, f)


def cli(*args):
	"""Run master.py ARGS in the isolated project; return (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), capture_output=True, env=ENV, cwd=P, timeout=120)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def call(method, path, body=None, headers=None, raw=None, json_type=True):
	"""One HTTP request; return (status, parsed JSON or text, response headers)."""
	h = {"Host": f"127.0.0.1:{PORT}"}
	data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
	if data and json_type:
		h["Content-Type"] = "application/json"
	h.update(headers or {})
	c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
	try:
		c.putrequest(method, path, skip_host=True)
		for k, v in h.items():
			c.putheader(k, v)
		c.putheader("Content-Length", str(len(data)))
		c.endheaders(data or None)
		r = c.getresponse()
		text = r.read().decode("utf-8", "replace")
		hdrs = {k.lower(): v for k, v in r.getheaders()}
	finally:
		c.close()
	try:
		return r.status, json.loads(text), hdrs
	except ValueError:
		return r.status, text, hdrs


def err_ok(res, status, code=None):
	"""True when RES is an error envelope with STATUS (and CODE)."""
	st, body, _h = res
	return st == status and isinstance(body, dict) and body.get("ok") is False and isinstance(body.get("error"), dict) \
		and (code is None or body["error"].get("code") == code) and bool(body["error"].get("message"))


PORT = free_port()
assert PORT != 8765
cli("ledger-import")
cli("q-add", "--title", "Ship it", "--default", "a", "Ship? (a) yes (b) no")	# Q1
cli("q-add", "--title", "Close me", "--default", "a", "Close? (a) yes (b) no")	# Q2
cli("t-add", "--title", "Seed task", "first seed task")	# T1
cli("t-add", "--title", "Second task", "second seed task")	# T2
cli("claim", "dashv2")
proc = subprocess.Popen([sys.executable, "-I", DASH, "--port", str(PORT)], env=ENV, cwd=P, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
try:
	for _ in range(150):
		try:
			if call("GET", "/api/server-id")[0] == 200:
				break
		except OSError:
			time.sleep(0.2)
	else:
		ok(False, "dashboard started")
		raise SystemExit(1)
	ORIGIN = {"Origin": f"http://127.0.0.1:{PORT}"}

	# --- page and assets
	st, body, h = call("GET", "/v2/dashboard")
	ok(st == 200 and h.get("content-type", "").startswith("text/html") and 'x-data="dash"' in body, "GET /v2/dashboard serves the page")
	ok(call("GET", "/v2/assets/app.js")[0] == 200 and call("GET", "/v2/assets/app.css")[0] == 200, "v2 assets served")
	ok(err_ok(call("GET", "/v2/assets/../dashboard.py"), 404) and err_ok(call("GET", "/v2/assets/x.js"), 404), "unknown or traversal asset is 404")
	ok(err_ok(call("POST", "/v2", {}, ORIGIN), 405, "method_not_allowed"), "POST /v2 is 405")
	moved = [call("GET", path) for path in ("/", "/index.html", "/v2", "/v2/")]
	ok(all(m[0] == 302 and m[2].get("location") == "/v2/dashboard" for m in moved), "/, /index.html and /v2 redirect to /v2/dashboard")
	ok(call("GET", "/api/snapshot")[0] == 404, "the removed v1 snapshot route is 404")
	ok(call("GET", "/api/v2/meta", headers={"Host": "evil.example"})[0] == 403, "foreign Host header is 403")

	# --- envelope, ETag, 304
	st, meta, h = call("GET", "/api/v2/meta")
	ok(st == 200 and meta.get("ok") is True and meta.get("version") == h.get("etag"), "meta: envelope with version = ETag")
	m = meta["data"]
	ok(all(k in m for k in ("project", "project_key", "kit_version", "server_id", "refresh_seconds", "providers", "panels",
	                        "usage_ranges", "task_categories", "task_priorities", "task_outcomes", "quota_windows", "has_task_progress")),
	   "meta carries every bootstrap field")
	ok(len(m["providers"]) >= 1 and all(set(p) == {"id", "label"} for p in m["providers"]), "meta.providers lists the registry")
	ok(call("GET", "/api/v2/meta", headers={"If-None-Match": h["etag"]})[0] == 304, "If-None-Match with the current ETag is 304")
	SID = m["server_id"]
	with open(os.path.join(KIT, "assets", "v2", "index.html"), encoding="utf-8") as f:
		tags = re.findall(r'<[a-zA-Z][^<>"]*(?:"[^"]*"[^<>"]*)*>', f.read())
	stuck = [t[:120] for t in tags if re.search(r'\sx-show="', t) and re.search(r'(?<![:\w-])class="(?:[^"]*\s)?d-(?:inline-)?(?:flex|block|grid|inline|table)\b', t)]
	ok(not stuck, "x-show on an element with a d-* display class uses x-show.important (the class is !important): %s" % stuck)
	page_version = m.get("page_version")
	ok(bool(page_version) and ('name="smk-page-version" content="%s"' % page_version) in call("GET", "/v2/dashboard")[1],
	   "page and meta share the page version")
	for path in ("/v2/dashboard", "/v2/assets/app.js", "/v2/assets/app.css"):
		ok(call("GET", path)[2].get("cache-control") == "no-store", path + " is never cached")
	install_marker = Path(DASH).parent / ".state" / "install.pending"
	asset = Path(DASH).parent / "assets/v2/app.js"
	asset_before = asset.read_bytes()
	try:
		install_marker.write_text("upgrade", encoding="utf-8")
		asset.write_bytes(asset_before + b" ")
		ok(call("GET", "/api/v2/meta")[1]["data"].get("page_version") == page_version
		   and call("GET", "/v2/assets/app.js")[1] == asset_before.decode("utf-8"), "pending install retains the last complete page and assets")
	finally:
		asset.write_bytes(asset_before)
		install_marker.unlink()
	for rel in ("assets/v2/index.html", "assets/v2/app.js", "assets/v2/app.css", "VERSION"):
		file = Path(DASH).parent / rel
		original = file.read_bytes()
		try:
			file.write_bytes(original + b" " if rel != "VERSION" else original.rstrip() + b"-test-version\n")
			changed = call("GET", "/api/v2/meta")[1]["data"]
			panels = call("GET", "/api/v2/panels?ids=tasks")[1]["data"]
			ok(bool(changed.get("page_version")) and changed.get("page_version") != page_version and changed["server_id"] == SID
			   and panels.get("page_version") == changed.get("page_version"), rel + " changes the page version without a restart")
		finally:
			file.write_bytes(original)
		ok(call("GET", "/api/v2/meta")[1]["data"].get("page_version") == page_version, rel + " restores the original page version")
	pids = [p["id"] for p in m["providers"]]

	# --- no hard-coded provider ids in the v2 files
	for name, text in (("index.html", PAGE), ("app.js", APP), ("dashboard_api_v2.py", API_MOD)):
		found = [pid for pid in pids if re.search(r"""['"]%s['"]""" % re.escape(pid), text)]
		ok(not found, "no hard-coded provider id in %s %s" % (name, found or ""))

	# --- aggregate panel read
	st, res, _h = call("GET", "/api/v2/panels")
	panel_ids = [p["id"] for p in m["panels"] if p["id"] != "usage"]
	ok(st == 200 and sorted(res["data"]["panels"]) == sorted(panel_ids), "GET /panels returns every panel by default")
	ok(all("version" in v and "data" in v for v in res["data"]["panels"].values()), "each panel has version and data")
	ok(res["data"]["server_id"] == SID, "GET /panels names the server process (the page reloads when it changes)")
	known = ",".join("%s=%s" % (k, v["version"]) for k, v in res["data"]["panels"].items())
	st, res2, _h = call("GET", "/api/v2/panels?ids=" + ",".join(panel_ids) + "&known=" + urllib.parse.quote(known, safe=""))
	ok(st == 200 and all(v.get("unchanged") for v in res2["data"]["panels"].values()), "known versions -> unchanged panels without data")
	st, res, _h = call("GET", "/api/v2/panels?ids=tasks,usage:7d:all")
	ok(st == 200 and set(res["data"]["panels"]) == {"tasks", "usage:7d:all"}, "selected panels incl. a parametrised usage panel")
	tasks = res["data"]["panels"]["tasks"]["data"]
	ok({"open", "recent_done", "projects"} <= set(tasks) and all("history" not in t for t in tasks["open"]), "tasks list omits long fields")
	ok(err_ok(call("GET", "/api/v2/panels?ids=nope"), 404, "not_found"), "unknown panel id is 404")
	ok(err_ok(call("GET", "/api/v2/panels/usage:9y:all"), 400, "bad_request"), "bad usage range is 400")
	st, one, _h = call("GET", "/api/v2/panels/providers")
	ok(st == 200 and [p["id"] for p in one["data"]["providers"]] == pids and "settings" in one["data"], "GET /panels/providers")
	rows = one["data"]["providers"]
	ok(all({"label", "enabled", "models", "models_note", "quota_view"} <= set(r) for r in rows) and "providers_catalog" not in one["data"]["settings"],
	   "provider rows carry settings, model and quota views")
	reg = subprocess.run([sys.executable, "-I", "-c", "import json, sys; sys.path.insert(0, sys.argv[1]); import providers; "
	                      "print(json.dumps([str(p.NAME) for p in providers.iter_providers()]))", os.path.join(P, "session-master-kit")],
	                     capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV, cwd=P, timeout=60)
	ok(reg.returncode == 0 and json.loads(reg.stdout.strip().splitlines()[-1]) == pids == [r["id"] for r in rows],
	   "provider order = registry iterator order (meta and providers panel)")
	ok(all(isinstance(t.get("view"), dict) and {"progress", "parts", "models", "tokens", "chips"} <= set(t["view"]) for t in tasks["open"] + tasks["recent_done"]),
	   "every listed task carries its display view")

	st, sq, _h = call("GET", "/api/v2/panels?ids=sqlite")
	dbs = sq["data"]["panels"]["sqlite"]["data"].get("dbs") or []
	ok(all("avg_query_ms" in db for db in dbs), "sqlite panel rows carry avg_query_ms (%d databases)" % len(dbs))
	if dbs:
		st, one_db, _h = call("GET", "/api/v2/sqlite/databases/" + urllib.parse.quote(dbs[0]["name"], safe=""))
		ok(st == 200 and {"size_bytes", "wal_bytes", "shm_bytes", "freelist_count", "probe_ms", "tables"} <= set(one_db["data"]), "sqlite dialog data: WAL/SHM split, freelist, probe")

	# --- usage
	st, u, _h = call("GET", "/api/v2/usage/tokens?range=30d&provider=all")
	ok(st == 200 and {"series", "totals", "heatmap", "providers", "bucket"} <= set(u["data"]) and len(u["data"]["series"]) <= 30,
	   "usage 30d: daily series, totals, heatmap")
	ok(err_ok(call("GET", "/api/v2/usage/tokens?provider=no-such-provider"), 404), "usage of an unknown provider is 404")

	# --- single resources
	st, t1, _h = call("GET", "/api/v2/tasks/1")
	ok(st == 200 and t1["data"]["id"] == 1 and "history" in t1["data"] and t1["data"]["open"] is True and "t-est 1" in t1["data"]["cli"], "GET /tasks/1")
	ok({"state", "importance", "est_seconds", "elapsed_seconds", "editable", "history", "fields"} <= set(t1["data"]), "task dialog data: state, estimate, elapsed, editable, history, fields")
	ok({"project", "started", "completed", "total"} <= set(t1["data"].get("times") or {}), "task detail carries times (project, started, completed, total)")
	ok(call("GET", "/api/v2/tasks/T1")[0] == 200, "task id with T prefix")
	ok(err_ok(call("GET", "/api/v2/tasks/999"), 404) and err_ok(call("GET", "/api/v2/tasks/abc"), 400), "task 404 and 400")
	st, q1, _h = call("GET", "/api/v2/questions/1")
	ok(st == 200 and q1["data"]["options"] == ["(a) yes", "(b) no"] and "q-answer 1" in q1["data"]["cli"], "GET /questions/1 with quick options")
	ok(isinstance(q1["data"].get("tasks"), list) and "project" in q1["data"], "question dialog data: linked tasks list and project")
	ok(err_ok(call("GET", "/api/v2/questions/99"), 404), "unknown question is 404")
	ok(err_ok(call("GET", "/api/v2/agents/no-such-agent/output"), 404), "unknown agent output is 404")
	ok(err_ok(call("GET", "/api/v2/sqlite/databases/no.sqlite"), 404), "unknown database is 404")
	st, ku, _h = call("GET", "/api/v2/kit/update")
	ok(st == 200 and "installed" in ku["data"], "GET /kit/update")
	ok(err_ok(call("GET", "/api/v2/nothing"), 404, "not_found"), "unknown v2 resource is 404")
	st, body, h = call("DELETE", "/api/v2/tasks")
	ok(err_ok((st, body, h), 405, "method_not_allowed") and "GET" in h.get("allow", ""), "wrong method is 405 with Allow")
	ok(err_ok(call("PUT", "/api/nothing", {}), 404), "PUT outside v2 is 404")

	# --- write guards
	ok(err_ok(call("POST", "/api/v2/tasks", {"title": "x"}, ORIGIN, json_type=False), 415, "unsupported_media_type"),"write without JSON Content-Type is 415")
	ok(err_ok(call("POST", "/api/v2/tasks", {"title": "x"}, {"Origin": "http://evil.example"}), 403, "forbidden"), "foreign Origin is 403")
	ok(err_ok(call("POST", "/api/v2/tasks", raw=b"{bad", headers=ORIGIN), 400), "invalid JSON is 400")
	ok(err_ok(call("POST", "/api/v2/tasks", raw=b"[1]", headers=ORIGIN), 400), "JSON array is 400")
	ok(err_ok(call("POST", "/api/v2/tasks", raw=json.dumps({"pad": "y" * 20000}).encode(), headers=ORIGIN), 413, "too_large"),"oversize body is 413")

	# --- project view preferences
	view_path = "/api/v2/view-settings"
	layout = {"order": ["tasks", "context"], "hidden": ["models"], "refresh": 0,
	          "opts": {"tasks": {"height": "large", "wide": True, "limit": 10}, "usage-recent": {"range": "7d", "mode": "all"}}}
	view = {"theme": "dark", "layout": layout}
	ok(call("GET", view_path)[1].get("data") == {}, "view settings start empty")
	ok(call("PATCH", view_path, {"layout": layout}, ORIGIN)[0] == 200 and call("PATCH", view_path, {"theme": "dark"}, ORIGIN)[0] == 200,
	   "layout and theme can be updated independently")
	ok(call("GET", view_path)[1].get("data") == view, "view settings round trip")
	view_file = os.path.join(ENV["SESSION_MASTER_DIR"], "dashboard-view-settings.json")
	ok(os.path.isfile(view_file) and json.loads(Path(view_file).read_text(encoding="utf-8")) == view, "project state contains the saved view")
	ok(err_ok(call("PATCH", view_path, {"unknown": True}, ORIGIN), 400), "unknown view key is rejected")
	ok(err_ok(call("PATCH", view_path, {"layout": {"opts": {"tasks": {"note": "text"}}}}, ORIGIN), 400), "unknown panel option is rejected")
	ok(err_ok(call("PATCH", view_path, {"layout": {"opts": {"tasks": {"project": "text"}}}}, ORIGIN), 400), "raw project label is rejected")
	ok(err_ok(call("PATCH", view_path, {"layout": {"opts": {"activities": {"model": "text"}}}}, ORIGIN), 400), "raw model name is rejected")
	ok(err_ok(call("PATCH", view_path, {"theme": "x" * 20000}, ORIGIN), 413), "oversize view settings are rejected")
	ok(err_ok(call("PATCH", view_path, {"theme": "light"}, {"Origin": "http://evil.example"}), 403), "foreign Origin cannot change the view")
	page = call("GET", "/v2/dashboard")[1]
	bootstrap = re.search(r'<script type="application/json" id="view-settings">([^<]*)</script>', page)
	ok(bootstrap is not None and json.loads(bootstrap.group(1)) == view, "initial HTML carries the saved settings in the page head")
	ok(call("PATCH", view_path, {"layout": {}}, ORIGIN)[0] == 200 and call("GET", view_path)[1].get("data") == {"theme": "dark", "layout": {}},
	   "reset restores default layout and preserves theme")

	# --- tasks
	st, created, _h = call("POST", "/api/v2/tasks", {"title": "Created over v2", "description": "d", "importance": "low"}, ORIGIN)
	ok(st == 201 and created["ok"] and created["data"].get("task_id"), "POST /tasks is 201 with task_id")
	new_id = created["data"]["task_id"]
	ok("(master decides)" in cli("t-show", str(new_id))[1] and "master.py t-project %s NAME" % new_id in cli("inbox")[1],
	   "a task added without a project is stored as (master decides) and the inbox post asks the master to set it")
	ok(err_ok(call("POST", "/api/v2/tasks", {"title": ""}, ORIGIN), 422, "unprocessable"), "empty title is 422")
	st, tnew, _h = call("GET", "/api/v2/tasks/%s" % new_id)
	ver = tnew["data"].get("edit_version")
	ok(err_ok(call("PATCH", "/api/v2/tasks/%s" % new_id, {"title": "x", "version": "stale"}, ORIGIN), 409, "conflict"), "PATCH with a stale version is 409")
	st, _b, _h = call("PATCH", "/api/v2/tasks/%s" % new_id, {"title": "Renamed over v2", "description": "d2", "version": ver}, ORIGIN)
	ok(st == 200 and "Renamed over v2" in cli("t-list")[1], "PATCH /tasks/{id} edits the task")
	cli("t-prerelease", str(new_id), "ready")
	st, pres, _h = call("GET", "/api/v2/panels?ids=tasks")
	pre = [t for t in pres["data"]["panels"]["tasks"]["data"]["open"] if t["id"] == new_id]
	ok(bool(pre) and pre[0]["state"] == "prerelease", "pre-release task is listed open with state prerelease")
	ok(bool(pre) and pre[0]["view"]["progress"]["text"] == "100%" and pre[0]["view"]["progress"]["color"] == "success", "pre-release task without a progress report shows a full green bar")
	ok(pre and pre[0]["actions"] == ["resume", "close"], "pre-release task allows resume and close only")
	ok(err_ok(call("POST", "/api/v2/tasks/%s/start" % new_id, {}, ORIGIN), 409, "conflict") and "PRE-RELEASE" in cli("t-show", str(new_id))[1],
	   "start of a pre-release task is 409 and changes nothing")
	ok(call("POST", "/api/v2/tasks/%s/resume" % new_id, {}, ORIGIN)[0] == 200, "resume of a pre-release task")
	cli("t-postrelease", str(new_id))
	ok(call("GET", "/api/v2/tasks/%s" % new_id)[1]["data"]["actions"] == ["resume", "prioritize", "close", "block-on-question"], "post-release task has no start")
	ok(call("POST", "/api/v2/tasks/%s/resume" % new_id, {}, ORIGIN)[0] == 200 and "T%s resumed from dashboard" % new_id in cli("inbox")[1], "resume is posted to the inbox")
	st, pres, _h = call("GET", "/api/v2/panels?ids=tasks")
	ok([t["state"] for t in pres["data"]["panels"]["tasks"]["data"]["open"] if t["id"] == new_id] != ["prerelease"], "resumed task is no longer pre-release")
	ok(call("POST", "/api/v2/tasks/2/pause", {}, ORIGIN)[0] == 200 and call("POST", "/api/v2/tasks/2/resume", {}, ORIGIN)[0] == 200, "pause and resume")
	st, pr, _h = call("POST", "/api/v2/tasks/2/prioritize", None, ORIGIN)
	ok(st == 200 and pr["data"].get("importance") in ("high", "critical", "medium"), "prioritize with an empty body")
	ok(err_ok(call("POST", "/api/v2/tasks/2/close", {"outcome": "nope"}, ORIGIN), 400), "bad close outcome is 400")
	ok(call("POST", "/api/v2/tasks/2/close", {"outcome": "done", "result": "closed by test"}, ORIGIN)[0] == 200, "close task")
	ok(call("GET", "/api/v2/tasks/2")[1]["data"]["open"] is False, "closed task is no longer open")
	ok(err_ok(call("POST", "/api/v2/tasks/2/start", {}, ORIGIN), 409), "starting a closed task is 409")
	ok(call("POST", "/api/v2/tasks/2/reopen", {}, ORIGIN)[0] == 200 and call("GET", "/api/v2/tasks/2")[1]["data"]["open"], "reopen task")
	ok(err_ok(call("POST", "/api/v2/tasks/999/start", {}, ORIGIN), 404), "action on an unknown task is 404")
	ok(err_ok(call("POST", "/api/v2/tasks/1/explode", {}, ORIGIN), 404), "unknown task action is 404")

	# --- questions
	ok(call("POST", "/api/v2/questions/1/answer", {"answer": "a"}, ORIGIN)[0] == 200, "answer question")
	st, answered, _h = call("GET", "/api/v2/questions/1")
	ok(st == 200 and answered["data"]["open"] is False and answered["data"]["options"] == [] and not answered["data"]["cli"], "answered question detail stays readable")
	ok(err_ok(call("POST", "/api/v2/questions/2/answer", {"answer": ""}, ORIGIN), 422), "empty answer is 422")
	ok(call("POST", "/api/v2/questions/2/close", {"reason": "not needed"}, ORIGIN)[0] == 200, "close question")

	# --- settings and quota
	ok(err_ok(call("PATCH", "/api/v2/settings", {}, ORIGIN), 400) and err_ok(call("PATCH", "/api/v2/settings", {"bogus": 1}, ORIGIN), 400), "settings: empty or unknown keys are 400")
	st, s, _h = call("PATCH", "/api/v2/settings", {"quota_thresholds": {"warn_below_pct": 30, "block_below_pct": 5, "skip_exhausted": True}}, ORIGIN)
	ok(st == 200 and s["data"].get("quota_thresholds", {}).get("warn_below_pct") == 30, "PATCH /settings returns the new settings")
	st, s, _h = call("PATCH", "/api/v2/settings", {"model_tiers": {"claude": {"mid": "sonnet, high"}}}, ORIGIN)
	ok(st == 200 and s["data"]["model_tiers"]["claude"]["mid"] == "sonnet" and s["data"]["model_tier_efforts"]["claude"]["mid"] == "high",
	   "tier settings store effort separately from the model in API responses")
	bad_effort = call("PATCH", "/api/v2/settings", {"model_tiers": {"claude": {"mid": "sonnet, changed"}}}, ORIGIN)
	ok(err_ok(bad_effort, 422) and "Unknown effort" in bad_effort[1]["error"]["message"], "unknown tier effort returns a specific 422")
	st, s, _h = call("PATCH", "/api/v2/settings", {"model_tiers": {"claude": {"mid": "sonnet, auto"}}}, ORIGIN)
	ok(st == 200 and s["data"]["model_tier_efforts"]["claude"]["mid"] == "", "Auto clears the saved effort")
	pc = next(row for row in s["data"]["providers_catalog"] if row["id"] == "windsurf")
	ok(pc["effort_levels"] == [] and pc["offered_models"] == [], "unsupported CLI supplies Auto only and no availability list")
	st, s, _h = call("PATCH", "/api/v2/settings", {"model_tiers": {"claude": {"mid": "sonnet, medium"}}}, ORIGIN)
	with open(os.path.join(ENV["SESSION_MASTER_DIR"], "general-settings.json"), encoding="utf-8") as f:
		doc = json.load(f)
	ok(st == 200 and s["data"]["default_model_tier_efforts"]["claude"]["mid"] == "medium" and "claude" not in doc["model_tiers"],
	   "reset to project defaults restores configured effort and removes the tier override")
	pc = next(row for row in s["data"]["providers_catalog"] if row["id"] == "gpt")
	ok(pc["offered_models"] == ["gpt-example"] and pc["effort_levels_by_model"] == {"gpt-example": ["low"]},
	   "provider catalog exposes offline availability and model-specific effort levels")
	bad_model_effort = call("PATCH", "/api/v2/settings", {"model_tiers": {"gpt": {"mid": "gpt-example, high"}}}, ORIGIN)
	ok(err_ok(bad_model_effort, 422) and "Choose Auto, low" in bad_model_effort[1]["error"]["message"],
	   "tier validation uses the selected Codex model's levels")
	st, _b, _h = call("PUT", "/api/v2/providers/%s/quota" % pids[0], {"remaining_pct": 50, "window": "weekly"}, ORIGIN)
	ok(st == 200, "PUT /providers/{id}/quota")
	ok(call("DELETE", "/api/v2/providers/%s/quota" % pids[0], None, ORIGIN)[0] == 200, "DELETE /providers/{id}/quota")
	ok(err_ok(call("PUT", "/api/v2/providers/no-such-provider/quota", {"remaining_pct": 1}, ORIGIN), 404), "quota of an unknown provider is 404")

	# --- server-control guards
	ok(err_ok(call("POST", "/api/v2/notes/MI-1/comments", {"text": "x", "server_id": SID}), 403), "comment without Origin is 403")
	ok(err_ok(call("POST", "/api/v2/notes/MI-1/comments", {"text": "x", "server_id": "old"}, ORIGIN), 409), "comment with a stale server id is 409")
	ok(err_ok(call("POST", "/api/v2/server/restart", {"server_id": "old"}, ORIGIN), 409), "restart with a stale server id is 409")
	ok(err_ok(call("POST", "/api/v2/kit/upgrade", {"server_id": SID}), 403), "kit upgrade without Origin is 403")
	st, _b, _h = call("POST", "/api/v2/server/shutdown", {"server_id": SID}, ORIGIN)
	ok(st == 202, "POST /server/shutdown is 202")
	try:
		proc.wait(timeout=20)
		ok(True, "server stopped after shutdown")
	except subprocess.TimeoutExpired:
		ok(False, "server stopped after shutdown")
finally:
	if proc.poll() is None:
		proc.terminate()
		try:
			proc.wait(timeout=10)
		except subprocess.TimeoutExpired:
			proc.kill()
	shutil.rmtree(T, ignore_errors=True)

print("dashboard v2: %s" % ("OK" if not fails else "%d FAIL" % fails))
sys.exit(1 if fails else 0)
