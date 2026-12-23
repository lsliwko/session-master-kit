#!/usr/bin/env python3
"""Dashboard page assets, pinned dependencies and static route contract. The real server runs in live-dashboard-v2.
Usage: python3 test-kit-dashboard-v2.py KIT_PROJECT_ROOT"""
import atexit
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import importlib
import time
import types
import urllib.parse
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
KIT = os.path.join(SRC, "session-master-kit")
T = tempfile.mkdtemp(prefix="kitdashv2-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")


ok = tkit.ok


def read(*parts):
	"""Text of a kit file."""
	with open(os.path.join(KIT, *parts), encoding="utf-8") as f:
		return f.read()


API_MODULES = ("api_core", "api_panels", "api_views", "api_reads", "api_actions", "api_routes")	# the code of the old dashboard_api_v2.py
PAGE, APP = read("assets", "v2", "index.html"), read("assets", "v2", "app.js")
API_MOD = "\n".join(read("smk", "dashboard", name + ".py") for name in API_MODULES)

ok("Number(s).toFixed(2)" in APP and "fmtSeconds(r.duration_s)" in PAGE and "fmtSeconds(r.median_seconds, false)" in PAGE,
   "seconds have two decimals for test timings and model medians")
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
_loader = tkit.kit_loader(tkit.kit_path("kit_loader", folder=KIT))
_loader.install()
spec = {}
for _name in API_MODULES:
	spec.update(vars(importlib.import_module("smk.dashboard." + _name)))
routes = [(verb, pattern) for verb, pattern, _fn in spec["ROUTES"]]


def path_template(text, start):
	"""The path argument starting at START as a template: string literals kept, every expression replaced by {}."""
	parts, depth, i = [], 0, start
	while i < len(text):
		ch = text[i]
		# A trailing projectParam(panel, true) adds a query string or nothing.
		if depth == 0 and ch == "t" and re.match(r"this\.projectParam\('[^']+',\s*true\)\s*[,)]", text[i:]):
			break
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


SAMPLES = ("1", "start", "close", "answer", "pause", "MI-1", "a.sqlite", "name", "0123456789abcdef0123")
calls = [(m.group(1), path_template(m.group(0) + (APP + PAGE)[m.end():], len(m.group(0))))
         for m in re.finditer(r"\b(?:api|act|submitModal)\(\s*'(GET|POST|PUT|PATCH|DELETE)',\s*", APP + PAGE)]
ok(len(calls) >= 20, "page API calls found (%d)" % len(calls))
for verb, tpl in calls:
	holes = tpl.count("{}")
	candidates = [tpl.format(*combo) for combo in
	              ([()] if not holes else ([(a,) for a in SAMPLES] if holes == 1 else [(a, b) for a in SAMPLES for b in SAMPLES]))]
	hit = any(v == verb and re.fullmatch(p, c) for v, p in routes for c in candidates)
	ok(hit, "page call %s %s has a v2 route" % (verb, tpl))

approve_buttons = re.findall(r'<button\b[^>]*>Approve &amp; Close</button>', PAGE)
ok(len(approve_buttons) == 2 and all("approve-close" in b and 'title="Approve and mark task done"' in b and ':disabled="busy"' in b for b in approve_buttons)
   and "can(t,'approve-close')" in PAGE and "can(modal.task,'approve-close')" in PAGE, "review approval buttons in task row and detail have tooltips and use the allowed action")
ok(PAGE.count('title="Tasks in review"') == 1 and PAGE.count("'In review: '") == 1 and "Ready-to-merge" not in PAGE + APP
   and "@click=\"goToTasks('review')\" title=\"Tasks in review: the work is done and waits for a check\"" in PAGE and "' in review'" in PAGE
   and "group === 'review' ? t.state === 'review'" in APP
   and "if (group === 'review') this.tasksReview = true;" in APP and "if (this.tasksReview) return 'review';" in APP
   and "if (id === 'tasks' && key === 'group') this.tasksReview = false;" in APP and '@click="tasksReview = false"' in PAGE
   and "inReview: tasks ? (tasks.in_review ?? tasks.ready_to_merge) : null" in APP, "overview button and tasks header show the live review count as In review with tooltips; the button opens the tasks in review as a passing filter that the view settings never store")

# --- static: client behaviour that the API alone cannot show
ok(':checked="q().semantic_docs === true"' in PAGE and "search.semantic_docs === true && 'docs'" in APP
   and ':checked="q().semantic_questions !== false"' in PAGE and "search.semantic_questions !== false && 'Questions'" in APP,
   "without a saved switch semantic search shows as off for docs and on for Questions")
questions = PAGE.split('data-panel="questions"', 1)[1].split('data-panel="notes"', 1)[0]
ok(""":href="'#' + group.topic" x-show="topicTask(group.topic)" @click.prevent.stop="openTask(topicTask(group.topic))" """ in questions
   and '<span x-show="!topicTask(group.topic)" x-text="group.topic"></span>' in questions
   and "topic?.startsWith('T') ? this.dependencyId(topic) : 0" in APP,
   "Question topic headings link task references and keep other labels as text")
ok(re.search(r"""<template x-for="\(n, i\) in \(q.tasks \|\| \[\]\)"[^\n]*<a :href="'#T' \+ n" @click.prevent.stop="openTask\(n\)" """, questions),
   "Question info links each task without propagating the click to the row")
ok('pt-2 pb-0 border-bottom-0' in questions and "group.topic && i === 0 ? 'pt-0' : 'pt-2'" in questions,
   "Topic headings have no bottom padding or divider and the first question has no top padding")
ok("other.filter(q => q.turn === 'answered' || (!onlyBookmarks && q.turn === 'closed' && q.answer_handled === false))" in APP
   and "concat(d.open, other.filter(q => q.turn === 'master'))" in APP,
   "Questions waiting for master appear once, including conversations with an unhandled answer")
ok("questionHasReply(q) ? 'btn-success' : q.turn === 'author' && !q.read ? 'btn-primary'" in questions
   and "q.turn === 'answered' || (q.turn === 'author' && q.master_replied && !q.approval)" in APP
   and ":title=\"questionHasReply(q) ? 'Read the master reply'" in questions,
   "A master reply stays green after reading and keeps its tooltip")
ok("const answered = this.questionPinned(q)" in APP and "questionPinned(q) { return this.questionHasReply(q) && !(q.continuous && q.read !== false); }" in APP
   and "topic: answered ? '' : q.topic" in APP
   and "answered.concat(n ? others.slice(0, n) : others)" in APP
   and "this.limited(rows, id, key, dflt).length" in APP,
   "All green replies, except read replies of continuous questions, appear before topic groups and the row limit applies only to remaining questions")
ok("modal.question.open || modal.question.turn === 'answered'" in PAGE and "o === 'OK' ? 'OK (default)'" in PAGE
   and "modal.question.answer_handled === false" in PAGE,
   "The dialog offers quick responses on master replies and marks pending user messages")

for what, text, needles in (
	("Labels of the task states idle and prerelease", APP, ["if (s === 'idle') return 'Not started'", "if (s === 'prerelease') return 'Done (pre-release)'"]),
	("task state filter: groups, default Active, stored Hide paused = off shows all", APP, ["states: ['blocked']", "states: ['paused', 'postrelease']",
	 "states: ['prerelease']", "this.opt('tasks', 'hidePaused') === false ? 'all' : 'active'"]),
	("task filter bar: buttons with counts, search box, number of hidden tasks", PAGE, ["setOpt('tasks','group',g.id)", 'x-model="taskQuery"', "tasksHiddenText()", "showAllTasks()"]),
	("quick filter: one page-side matcher for the Tasks and Questions lists, Escape clears, Enter does nothing", APP + PAGE,
	 ["function quickFilter(text)", "quickFilter(this.taskQuery)", "quickFilter(this.questionQuery)", 'x-model="questionQuery"', 'x-show="questionMatch(q)"',
	  "x-show=\"group.rows.some(q => questionMatch(q))\"", "@keydown.escape.prevent.stop=\"taskQuery = ''\"", "@keydown.escape.prevent.stop=\"questionQuery = ''\"", "@keydown.enter.prevent"]),
	("non-closed tasks switch mirrors the saved completed section, visible by default", PAGE,
	 ["Show non-closed only", ":checked=\"!opt('tasks','showRecent',true)\"", "setOpt('tasks','showRecent',!$event.target.checked)", "(opt('tasks','showRecent',true) || onlyTaskBookmarks()) && recentShown().length"]),
	("overview strip and tab title share unread counts while the open counter includes read questions", APP + PAGE,
	 ["this.overview().needs", "o: () => overview()", "document.title = tabTitle()", "o.unreadQuestions + o.blocked",
	  "o().unreadQuestions && 'bg-orange'", "countText(o().questions, 'open question'"]),
	("the task filter and overview use the server's dependency list", APP, ["t.blocked_by?.length", "taskGroup(t) === 'blocked'"]),
	("dependency waits are grouped together and link to task or question dialogs", APP + PAGE,
	 ["label: DEPENDENCY_BLOCK_LABEL", "goToTasks('blocked')", "t.blocked_by", "modal.task.blocked_by", "openDependency(ref)",
	  "this.openQuestion(id) : this.openTask(id)", "openDependency(location.hash.slice(1))", "x-model=\"modal.form.after\""]),
	("task badges show open dependencies and the detail dialog keeps every dependency", PAGE,
	 ["(t.dependencies || []).filter(dep => dep.state === 'open')", 'x-for="dep in (modal.task.dependencies || [])"', "dep.state === 'open' ? 'bg-purple-lt' : 'bg-green-lt'"]),
	("question rows and dialogs link to blocked tasks, with a preview of what answering will release", PAGE,
	 ["q.blocking_tasks", "modal.question.blocking_tasks", "openTask(n)", "modal.question.answer_impact", "' still waits for '", "'Frees T'"]),
	("task row: progress bar for started tasks, other actions in a menu that is not clipped", PAGE, ['class="task-progress" x-show="t.started || taskPct(t) > 0"', """data-bs-popper-config='{"strategy":"fixed"}'"""]),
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
	("T273 item 5: Answer button, answer box before the folded details", PAGE,
	 ["openQuestion(q.id)\" x-text=\"questionHasReply(q) ? 'Answered' : q.turn === 'author' ? 'Answer' : questionState(q)\"", "Details and command line"]),
	("task rows and the task dialog carry the bookmark star and the Bookmarks only switch", PAGE,
	 ['@click="toggleTaskBookmark(t)"', '@click="toggleTaskBookmark(modal.task)"', ":aria-label=\"'Bookmark T' + t.id\"", "setOpt('tasks','onlyBookmarks'"]),
	("task bookmarks save through PATCH and show closed tasks", APP,
	 ["'/tasks/' + t.id + '/bookmark'", "marked ? t.bookmarked : !t.beyond_recent", "!marked || t.bookmarked"]),
	("the question dialog bookmarks with the panel's star, not a text button", PAGE,
	 ['class="btn question-bookmark flex-shrink-0" x-show="modal.question.can_bookmark"',
	  ":aria-label=\"'Bookmark Q' + modal.question.id\"", ":title=\"modal.question.bookmarked ? 'Remove bookmark' : 'Add bookmark'\"",
	  "x-text=\"modal.question.bookmarked ? '★' : '☆'\""]),
	("Question rows and dialogs can toggle bookmarks, and the saved filter includes closed questions", APP + PAGE,
	 ["toggleQuestionBookmark(q)", "toggleQuestionBookmark(modal.question)", "'/bookmark'", "Bookmarks only",
	  "setOpt('questions','onlyBookmarks'", "rows.concat(closed).filter(q => q.bookmarked", "Conversations ("]),
	("T273 item 10: task dialog folds ledger fields, progress reports and command line", APP + PAGE, ["Ledger fields, progress reports and command line", "'Progress source'"]),
	("T273 item 16: estimate prefilled, close dialog names the item, quota date picker with offset", APP + PAGE, ["est: this.estText(t.est_source === 'similar' ? null : t.est_seconds)", "modal.title ? ' ' + modal.title", 'type="datetime-local"', "isoWithOffset(modal.quota.resets_at)"]),
	("sub-agent row: tasks, tokens, context, work folder", PAGE, ["a.tasks", "tokensText(a)", "contextText(a)", "a.work_dir_size"]),
	("tier dialog: labeled effort and model controls, disabled Auto and offline warnings", PAGE,
	 ["'tier-effort-' + tier", '<option value="" :selected="!modal.efforts[tier]">Auto</option>', 'This CLI has no effort setting',
	  'Model absent from the local model list', ':disabled="!tierEffortLevels(tier).length"', 'resetTiers()']),
	("a hidden tab does not refresh; it refreshes when it becomes visible", APP, ["document.hidden) this.pending = true; else this.poll()", "visibilitychange", "this.pending = false; this.poll()"]),
	("unsaved-change check, unload warning, dialog restore", APP, ["Discard unsaved changes?", "beforeunload", "restoreDialog", "saveDialog"]),
	("panel options: reset, sub-agent/completed limits, efficiency toggles", PAGE, ["resetPanel(modal.pid)", "subagentsLimit", "recentLimit", "showRecent", "showDetails", "showColdCache"]),
):
	ok(all(n in text for n in needles), "parity: " + what)

tiers = PAGE.split("modal.kind === 'tiers'", 1)[1].split("</form>", 1)[0]
ok(PAGE.count("setAgentLaunchMode(") == 1 and "setAgentLaunchMode(modal.pc.id, $event.target)" in tiers and
   "agent_launch_modes[modal.pc.id]" in tiers and "agent_launch_modes: { [id]: select.value }" in APP,
   "only the provider's tier dialog reads and saves its launch preference")
ok(all(part in tiers for part in ('for="agent-launch"', 'id="agent-launch"', 'aria-describedby="agent-launch-help"',
                                   'id="agent-launch-help"', 'value="auto"', 'value="native_fresh"',
                                   'value="native_inherited"', 'value="process"')) and 'select:not(#agent-launch)' in APP,
   "the labeled launch selector saves independently of unsaved model changes")
ok(all(f'value="{mode}" :disabled="!(modal.pc.native_agent_modes || []).includes({mode!r})"' in tiers
       for mode in ("native_fresh", "native_inherited")),
   "each native launch option checks its provider capability")

# --- static: the panel table defines the default order and widths
panels = re.search(r"const PANELS = \[([\s\S]*?)\n\];", APP).group(1)
panel_ids = re.findall(r"\bid: '([a-z-]+)'", panels)
expected = ("questions tasks context providers usage-recent usage-history models efficiency task-groups "
            "sqlite activities refusals agents notes test-timings processes locks ledger").split()
ok(all(key in PAGE for key in ("stats.active_bytes", "stats.lines?", "stats.snapshot_mtime", "stats.since_snapshot",
                               "stats.lines_per_second", "stats.interval_s", "stats.samples", "No local lock samples.",
                               "stats.wait_avg_ms", "stats.wait_p95_ms", "stats.hold_avg_ms", "stats.hold_p95_ms")),
   "Ledger shows file and snapshot counts, a rate interval and separate sampled wait and hold times")
ok(all(key in PAGE for key in ("stats in (d('ledger')?.files || [])", ':key="stats.id"', 'x-text="stats.name"',
                               "stats.active_bytes != null", "'/api/v2/ledgers/' + stats.id + '/file'")),
   "Each ledger section links its own active file by ID")
ok('@click="createSnapshot(stats)"' in PAGE and ':disabled="!canSnapshot(stats)"' in PAGE and "Create Snapshot</button>" in PAGE
   and "api('POST', '/ledgers/' + stats.id + '/snapshot', { server_id: this.meta.server_id }" in APP,
   "Create Snapshot submits the selected ledger ID and the current server ID")
ok(panel_ids[:len(expected)] == expected and len(panel_ids) == len(set(panel_ids))
   and "const ORDER" not in APP and "const defaults = PANELS.map(p => p.id)" in APP,
   "the panel table supplies the default order and names each panel once")
strip = re.findall(r"'([a-z-]+)'", re.search(r"const OVERVIEW = \[(.*?)\]", APP).group(1))
bindings = re.findall(r'''<div data-panel="([^"]+)" :class="panelClass\('([^']+)'\)"''', PAGE)
chart_ids = re.findall(r"id: '([^']+)'[^\n]+chart: true", panels)
ok(all(id == binding for id, binding in bindings) and sorted(id for id, _ in bindings) == sorted(set(panel_ids) - set(chart_ids))
   and 'panelClass(p.id)' in PAGE and set(strip) <= set(panel_ids),
   "cards and the overview resolve the correct panels by ID")
ok(re.findall(r"id: '([^']+)'[^\n]*hidden: true", panels) == ["models", "refusals", "notes", "test-timings", "processes", "locks"]
   and "PANELS.filter(p => p.hidden).map(p => p.id)" in APP and "!Array.isArray(this.layout.hidden)" in APP
   and "const hidden = Array.isArray(this.layout.hidden) ? this.layout.hidden : [];" in APP,
   "six panels start hidden from the panel table; a saved hidden list, also an empty one, wins")
heights = dict(re.findall(r"id: '([^']+)'[^\n]*?height: '([a-z_]+)'", panels))
ok(heights == {"questions": "large", "tasks": "large", "context": "large", "providers": "large", "notes": "small",
               "test-timings": "small", "processes": "small", "locks": "small"},
   "default heights: questions, tasks, context and providers large; usage history medium; processes and test timings small")
ok(re.findall(r"id: '([^']+)'[^\n]+wide: true", panels) == ["sqlite"]
   and re.search(r"id: 'usage-recent'[^\n]+range: '24h'", panels)
   and re.search(r"id: 'usage-history'[^\n]+range: '14d'", panels),
   "SQLite is full width and usage defaults to 24 hours and 14 days")
ok("this.opt('tasks', 'recentOpen', true)" in APP and ':open="onlyTaskBookmarks() || recentOpen()"' in PAGE
   and "this.opt('processes', 'runningOnly', true)" in APP and ':checked="runningOnly()"' in PAGE
   and "id === 'tasks' ? 0 : 25" in APP and "rowLimit(modal.pid)" in PAGE,
   "new panel defaults drive the controls and row rendering")
ok("refresh: this.meta.refresh_seconds, ...saved" in APP and "this.queueView('layout', '{}')" in APP,
   "fresh and reset layouts use the server refresh interval and the same built-in defaults")

# --- display views: model availability renderer, quota and task view rules
_shared = importlib.import_module("smk.dashboard.shared")
_shared.TP = None	# unbound renderer: its own duration format (the server sets the progress module)
_shared.M = types.SimpleNamespace(CONFIG={})	# a dashboard without a project: names it cannot find fall back to "Unassigned"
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
ok(tv["progress"] == {"pct": 40, "text": "40%", "color": "blue", "source": "reported", "over": False}, "task view: progress %s" % tv["progress"])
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
state_label = APP[APP.index("taskStateLabel(t) {"):APP.index("taskStateColor(t)")]	# the method source, checked per return
ok("function cap(" in APP and "if (t.blocked_by?.length) return DEPENDENCY_BLOCK_LABEL + ':';" in state_label
   and "return cap(t.state)" in state_label
   and all(n in PAGE for n in ("taskStateLabel(t)", "cap(t.importance)", "cap(a.state)", "cap(r.state)", "taskStateLabel(modal.task)")),
   "status, priority and state tags use shared labels, including the dependency block label")
ok("cap(" not in "".join(re.findall(r'x-text="[^"]*(?:t\.model|m\.label|\.completed_model)[^"]*"', PAGE)), "model names never go through cap()")
ok("dimension: 4" in APP and "Math.sqrt(" in APP and "inRange" in APP, "T215: heatmap colours by the sqrt of the tokens dimension (not requests), per-theme one-hue ramp")
usage_charts = APP.split("drawCharts() {", 1)[1].split("chart(id, option", 1)[0]
heat_sizing = re.search(r"heat\.style\.height\s*=[^;]*data\.heatmap\.rows\.length", usage_charts)
bar_draw = usage_charts.find("this.chart('chart-' + p.id,")
ok(heat_sizing is not None and bar_draw > heat_sizing.end(),
   "Token Usage sizes the heatmap before measuring the bar chart in the same flex column")
ok('class="small text-secondary" :class="!d(p.id) && \'d-none\'" x-text="d(p.id) && (\'Input ' in PAGE,
   "Token Usage applies the totals row layout immediately when the selection loads")
ok(all(re.search(r'class="' + cls + r'" :class="!d\(p\.id\) && \'invisible\'"', PAGE) for cls in ("chart", "chart-heat")),
   "Token Usage hides both previous charts while an uncached selection loads")
CSS = read("assets", "v2", "app.css")
ok(".btn.question-bookmark:focus-visible { outline: 2px solid var(--tblr-primary);" in CSS and ".modal-header .btn.question-bookmark { align-self: center; }" in CSS,
   "the bookmark star shows the keyboard focus and stands in the middle of the dialog header")
ok(".smk-toasts > .alert { pointer-events: auto; }" in CSS and 'aria-label="Dismiss" @click="dismissToast(t.id)"' in PAGE,
   "Toast alerts accept clicks on Dismiss despite the transparent container")
ok('x-text="questionProject(q)"' in questions.split('x-for="(q, i) in group.rows"', 1)[1].split('</div></template>', 1)[0]
   and 'x-text="[questionProject(q), q.topic, questionState(q)]' in questions
   and 'questionProject(modal.question)' in PAGE and "const project = this.projectOf(q)" in APP
   and "this.meta.project + ' (Master decides)'" in APP and re.search(r"\.question-project\s*\{[^}]*overflow-wrap: anywhere", CSS),
   "Question rows and conversations show the full effective project, including pending assignments")
ok('questionProject(q)' in PAGE.split('id="block-question"', 1)[1].split('</fieldset>', 1)[0]
   and 'questionRef(p.question)' in PAGE and 'questionRef(n)' in PAGE and 'archived_question_projects' in APP,
   "Task question choices, waits and answered links show the question project")
ok(PAGE.count('x-text="taskQuestionRef(q)"') == 1 and PAGE.count('@click.prevent="openQuestion(q.id)" x-text="taskQuestionRef(q)"') == 1
   and PAGE.count(':title="taskQuestionRef(q)" @click.prevent="openQuestion(q.id)" x-text="taskQuestionShort(q)"') == 2
   and "filter(q => !shown.has('Q' + q.id))" in APP,
   "Open and completed task rows (short number, full text as tooltip) and the task dialog link to question state without repeating blockers")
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
ok('class="progress progress-sm flex-fill"><div class="progress-bar" :class="\'bg-\' + (modal.task.view' in PAGE and "view=api_panels._task_view(task)" in API_MOD, "T271: task dialog bar has the list colour and the percentage beside it")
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
context = PAGE.split('data-panel="context"', 1)[1].split('data-panel="', 1)[0]
ok(any(''':href="a.native_id ? null : '#'"''' in link and '@click.prevent.stop="!a.native_id && openAgent(a)"' in link
       for link in re.findall(r"<a\b[^>]*>", context)), "T274: only agents with output have a keyboard link to it")
ok('<a href="#" @click.prevent.stop="openTask(t.id)"' in context, "T274: linked tasks open by keyboard on sub-agent rows")
ok('<a href="#" @click.prevent.stop="openDb(db.name)"' in PAGE, "T274: database rows open by keyboard")
ok("if (title) title.focus({ preventScroll: true }); else focusField(dlg);" in APP and "nameDialog(el)" in APP and "opener.focus(" in APP,
   "T274: the cursor starts in the first field of a dialog, fields and dialogs have names, the focus goes back on closing")
ok("const title = this.modal.titleEdit && document.getElementById('question-title');" in APP,
   "a question title field opened while the dialog fades in keeps the focus when the dialog is shown")
ok("grid-row: auto" in CSS and "content: attr(data-label)" in CSS and "dataset.label" in APP and 'class="btn btn-sm menu-toggle"' in PAGE and "delayOnTouchOnly: true" in APP,
   "T274: phone layout: header menu, panels as tall as their content, stacked table rows, a swipe over a header scrolls")
ok("' · fence '" not in PAGE and "Cold-cache spikes '" not in PAGE and "fmtK(r.weight) + ' tokens'" in PAGE and ">All time</div>" in PAGE and "sourceText(t.view.progress.source)" in PAGE
   and "'resets in '" in APP and "resetTitle(pc)" in PAGE, "T274: plain words, units and the time left until a quota reset")
ok('x-for="p in modal.projects"' in PAGE and '<option value="+">New project…</option>' in PAGE and "if (f.project === '+') f.project = f.new_project.trim();" in APP,
   "Add Task and Edit dialogs: the project is a list of the current projects plus a new name")
ok("UNDECIDED: '(master decides)'" in APP and "(task ? this.meta.project : this.defaultProjectChoice())" in APP
   and "this.meta.default_project ? '' : this.UNDECIDED" in APP and "this.projectOf(x) === this.UNDECIDED" in APP,
   "Add Task uses the configured default and falls back to (master decides)")
ok("catLabel(c) { return c === 'kit' ? 'Session Master Kit'" in APP and "showCategory(t)" in PAGE, "T212: category kit is shown as Session Master Kit, not repeated next to that project")
ok("tokensText(a)" in PAGE and "contextText(a)" in PAGE and "a.tokens_total" in PAGE, "T213: sub-agent row and details show tokens used and context size (tokens left out when unknown)")
ok("tokens_total" in read("smk", "dashboard", "snapshot_parts.py"), "T213: snapshot sub-agent rows carry tokens_total and tokens_fresh")
ok("times" in PAGE and "timesText(t.times)" in PAGE and "'Total time'" in APP, "completed list and task dialog show project, started, completed, total time")

print("dashboard v2: %s" % ("OK" if not tkit.failures() else "%d FAIL" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)
