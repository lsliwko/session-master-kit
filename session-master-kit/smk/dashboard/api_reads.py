"""Dashboard REST API v2: GET handlers."""
import os
import re
import time
import urllib.parse

from smk.base.binding import for_master
from smk.base import timefmt
from smk.base.errors import KitError
from smk.dashboard import actions_questions, api_core, api_panels, api_views
from smk.dashboard import kit_update, machine, metrics_sqlite, panel_clock, provider_limits
from smk.dashboard import questions, render, settings, shared, snapshot, snapshot_live, task_tokens, tasks
from smk.ledger import items, records, revisions
from smk.session import server_client
from smk.upkeep import perf


def _project_lists():
	"""The project names that the selectors and labels of the page use. The page reads /meta again when they change."""
	name = api_panels._configured_name()
	listed = shared.ledger.project_names()
	return {
		**({"project_names": [{"name": listed.label(r), "key": listed.key(r["key"]), "folder": bool(r["folder"]), "aliases": r["aliases"]}
		                     for r in listed.rows]} if listed else {}),
		"projects": {k: r["name"] for k, r in shared.M.PROJECTS.rows.items()} if getattr(shared.M, "PROJECTS", None) else {},
		"project": shared.P.home_project_name(shared.M.PROJECT, shared.M.CONFIG),
		**({"project_name": name, "project_folder": os.path.basename(shared.M.PROJECT),
		    "default_project": shared.ledger.dashboard_task_project()} if name else {}),
	}


def get_meta(ctx, _query):
	"""Page bootstrap data: project, versions, server id, providers, panels and the option lists of every form. Reads no snapshot, so
	the page frame appears at once while the first data collection after a start is still running."""
	lists = _project_lists()
	home, rows = machine.catalog()
	installed = machine.names(home, rows)
	return {
		**lists, "projects_version": api_core.version_of(lists),
		"projects": {**lists["projects"], **installed} if rows else lists["projects"], "machine_projects": installed, "machine_home": home,
		"project_key": api_views._project_key(), "kit_version": ctx["kit_version"],
		"server_id": ctx["server_id"], "page_version": api_core._page_assets()[0], "restart_error": ctx.get("restart_error", ""),
		"perf_log": perf.settings(shared.M.CONFIG)[0],
		"repository_url": render.REPOSITORY_URL,
		"refresh_seconds": provider_limits.REFRESH_SECONDS, "providers": api_core._provider_list(),
		"panels": [{"id": pid, "title": title} for pid, title, _fn in api_views.PANELS],
		"usage_ranges": [{"id": key, "label": label} for key, label, _d in api_core.USAGE_RANGES],
		"task_categories": api_views._task_categories(), "task_priorities": list(api_core.TASK_PRIORITIES), "task_outcomes": list(api_core.TASK_OUTCOMES),
		"quota_windows": list(api_core.QUOTA_WINDOWS),
		"complexity_levels": [{"id": key, "label": label} for key, label in provider_limits._COMPLEXITY_LEVELS],
		"has_task_progress": shared.TP is not None,
		"last_failed_start": server_client.last_failed_start(shared.M.STATE),
	}


def _scope(snap, query, panels=None):
	"""Select registered rows without modifying shared cached snapshots."""
	key = query.get("project", [""])[0]
	if not key or key == "all":
		return snap
	row = shared.listed_row(key)
	if row:
		return snapshot.project_snapshot(snap, _folder_of(row, panels), panels, shared.listed_label(row))
	if not shared.M.PROJECTS or key not in shared.M.PROJECTS.rows:
		raise api_core.ApiError(400, "bad_request", "unknown project" + shared.known_projects())
	return snapshot.project_snapshot(snap, key, panels)


LABEL_PANELS = {"tasks", "questions"}	# their rows carry a project name; every other view only knows folders


def _folder_of(row, panels):
	"""The folder ID behind the list ROW; a name without a folder is refused for a view that cannot tell its rows apart."""
	if row["folder"]:
		return row["key"]
	if panels is None or not set(panels) <= LABEL_PANELS:
		raise api_core.ApiError(400, "bad_request", "%s has no folder of its own; this view is per folder" % row["name"])
	return "home"


def _panel_snapshot(query, ids, ctx):
	"""Read database metrics without waiting for unrelated usage statistics."""
	panels = {spec.partition(":")[0] for spec in ids}
	parts = {snapshot.panel_part(spec) for spec in ids}
	row = shared.listed_row(query.get("project", [""])[0])
	if row:
		_folder_of(row, panels)
	if panels == {"questions"}:
		return _scope(api_core._question_snapshot(), query, panels)
	if "sqlite" in panels:
		if len(panels) == 1:
			base = {"generated_at": timefmt.format_local()}
		elif panels.difference(api_views.LIVE_PANELS) == {"sqlite"}:
			base = api_core._live_snapshot()
		else:
			base = api_core._snapshot(parts)
		snap = _scope(base, query, panels - {"sqlite"})
		project = snap.get("_project_id")
		# A new read probe changes panel versions. Reuse it for the lifetime of the aggregate snapshot.
		source = base.get("sqlite", base if "_parts" in base else None)	# the live part alone keeps no probe
		previous, probes = ctx.get("sqlite_probes", (None, {}))
		if source is None or source is not previous:
			probes = {}
			ctx["sqlite_probes"] = (source, probes)	# also without a source: the project views read this
		sqlite = api_views.sqlite_probe(probes, project)
		if "general_settings" not in snap:
			snap = dict(snap, general_settings=settings._read_general_settings(search_only=True))
		return dict(snap, sqlite=sqlite)
	return _scope(api_core._live_snapshot() if all(spec in api_views.LIVE_PANELS for spec in ids) else api_core._stats_snapshot(parts), query, panels)


def _projects_version():
	"""The version entry of the project lists for a panel read; none when the lists cannot be built (the panels still answer)."""
	try:
		return {"projects_version": api_core.version_of(_project_lists())}
	except Exception as ex:	# the next GET /meta reports the fault
		api_core.internal_error("project lists", ex)
		return {}


def get_panels(ctx, query):
	"""Aggregate panel read with the current page version and server id."""
	ids = [s for s in (query.get("ids", [""])[0] or "").split(",") if s] or [pid for pid, _t, _f in api_views.PANELS if pid != "usage"]
	ids = [s for s in ids if s != "savings" and s not in api_views._RETIRED_PANELS]	# removed panels: an older page or address may still name them
	if len(ids) > 40:
		raise api_core.ApiError(400, "bad_request", "at most 40 panels per request")
	known = {}
	for item in (query.get("known", [""])[0] or "").split(","):
		spec, sep, ver = item.rpartition("=")
		if sep and spec:
			known[spec] = ver
	try:
		snap = _panel_snapshot(query, ids, ctx) if ids else {}	# only removed panels asked: nothing to collect
	except api_core.ApiError:
		raise
	except Exception as ex:	# a failed collector: each requested panel gets the error entry and the page keeps its last data
		snap, failure = None, ex
	every = query.get("projects", [""])[0] == "all" and "project" not in query
	panels, ready, found = {}, {}, None
	for spec in ids:
		name = spec.partition(":")[0] if spec.partition(":")[0] in api_views._PANEL_BY_ID else None
		start = time.monotonic()
		try:
			if snap is None:
				raise failure
			data = api_views.panel_data(snap, spec)
			if every:
				if found is None:
					own = time.monotonic() - start
					with perf.collecting("data-projects"):
						found = api_views.project_data(snap, ids, ctx) if shared.M.PROJECTS else {}
					start = time.monotonic() - own
				data = api_views.by_project(found, spec, data)
		except api_core.ApiError as ex:
			if spec != "projects":
				raise
			panels[spec] = {"version": "error", "error": ex.message}	# a broken settings file must not take the whole page
			perf.panel(name, time.monotonic() - start, 0, True)
			continue
		except Exception as ex:	# one broken panel gets its own error entry; the others still answer
			panels[spec] = {"version": "error", "error": api_core.internal_error("panel", ex)}
			if name:
				perf.panel(name, time.monotonic() - start, 0, True)
			continue
		ver, body, extra = panel_clock.encode(name, data, known.get(spec))
		perf.panel(name, time.monotonic() - start, 0 if known.get(spec) == ver else len(body))
		if known.get(spec) == ver:
			panels[spec] = {"version": ver, "unchanged": True, **extra}
		else:
			panels[spec], ready[spec] = {"version": ver, "data": data}, body
	return api_core.Panels({"generated_at": (snap or {}).get("generated_at"), "server_id": ctx.get("server_id"), "page_version": api_core._page_assets()[0], **({"machine_projects": machine.names(*machine.catalog())} if "tasks" in ids else {}),
	        **_projects_version(), "restart_error": ctx.get("restart_error", ""), "panels": panels}, ready)


def get_panel(_ctx, _query, spec):
	"""One panel's data."""
	spec = urllib.parse.unquote(spec)
	if spec.partition(":")[0] not in api_views._PANEL_BY_ID:
		raise api_core.ApiError(404, "not_found", "unknown panel " + spec.partition(":")[0])
	snap = _panel_snapshot(_query, [spec], _ctx)
	start = time.monotonic()
	data = api_views.panel_data(snap, spec)
	perf.panel(spec.partition(":")[0], time.monotonic() - start, 0)
	return data


def get_usage(_ctx, query):
	"""Token usage of ?range=24h|7d|14d|30d&provider=all|<provider id>[&master=1: the master sessions only]."""
	return api_panels._usage(_scope(api_core._snapshot({"usage"}), query, {"usage"}), [query.get("range", ["24h"])[0], query.get("provider", ["all"])[0]]
	                         + (["master"] if query.get("master", [""])[0] == "1" else []))


def _find_task(snap, tid):
	"""(task, is_open) for task id TID among open and recently completed tasks, then among older completed tasks of the ledger
	(built for that one task only, the snapshot lists stay as they are); 404 when absent, 503 when the ledger cannot be read."""
	n = api_core._parse_id(tid, "T")
	for is_open, key in ((True, "tasks_detail"), (False, "recent_done_tasks")):
		for t in snap.get(key) or []:
			if int(t.get("id") or 0) == n:
				return t, is_open
	try:
		found = tasks._collect_recent_done_tasks(only=n)
		if found:
			item = found[0]
			task_tokens._apply_task_usage(item, task_tokens._collect_task_usage_by_id(stats_rows=snap.get("_stats_rows")).get(n))
			questions._add_task_question_links([item], snap.get("questions_detail") or [], snap.get("other_questions") or [], shared.ledger.ledger_events(False))
			if shared.M.PROJECTS:
				item.setdefault("project_id", shared.ledger.project_ids(shared.ledger.ledger_events(False)).get(("t", str(n)), "home"))
			return item, False
	except Exception:
		raise api_core.ApiError(503, "unavailable", "completed tasks could not be read; try again")
	raise api_core.ApiError(404, "not_found", "task T%d not found" % n)


def get_task(_ctx, _query, tid):
	"""Return a full task by default or a current or expanded task dialog."""
	if _query and _query.get("view") in (["current"], ["history"]):
		from smk.dashboard import task_dialog
		task, is_open, done = task_dialog.read(api_core._parse_id(tid, "T"), _query["view"] == ["history"])
		return _task_response(task, is_open, done, view=api_panels._task_view(task, estimate_hint=False))
	snap = api_core._live_snapshot()
	task, is_open = _find_task(snap, tid)
	# Archived answers have no row in the live Questions panel. Resolve them only on opening the task.
	missing = set(task.get("answered_questions") or [])
	missing.update(q["id"] for q in task.get("linked_questions", []) if q["state"] == "answered")
	if missing:
		missing.difference_update(q["id"] for q in snap.get("other_questions") or [])
		if missing:
			archived = shared.ledger.archived_questions(missing)
			task = dict(task, archived_question_projects={str(n): shared.ledger.q_field(b, "Project ID") or shared.ledger.q_field(b, "Project") or api_panels._repo_name() for n, b in archived.items()})
	try:
		from smk.ledger import task_trace
		trace = for_master(task_trace, shared.submod).trace(int(task.get("id")))
	except Exception:
		trace = None
	task = {k: v for k, v in task.items() if k != "beyond_recent"}	# a mark of the list
	return _task_response(dict(task, trace=trace), is_open, api_panels._done_times([task]), view=api_panels._task_view(task))


def _task_response(task, is_open, done, *, view):
	"""Include the same action, timing and display fields in both dialog and API reads."""
	times = api_panels._task_times(task, done)
	if "history" not in task:
		times["started"] = "See History"
	return dict(task, open=is_open, view=view, actions=api_panels._task_actions(task) if is_open else [] if task.get("archived") else ["reopen"],
	            outstanding=api_panels._outstanding_work(task) if is_open and task.get("state") == "review" else [], times=times,
	            cli=f'python3 -I session-master-kit/master.py t-est {task.get("id")} --state in_progress --pct 50 --remaining 30m --by agent-name --note "milestone"')


def get_tasks(_ctx, _query):
	"""Open and recently completed tasks (list form)."""
	return api_panels._panel_tasks(_scope(api_core._live_snapshot(), _query, {"tasks"}), [])


def _find_question(qid, detail=None, *, include_exports=False):
	"""Reload an open, answered or archived question by number."""
	n = api_core._parse_id(qid, "Q")
	ledger = shared.ledger
	opened, answered, author, threads = ledger.question_snapshot(archive_ids=(n,), include_exports=include_exports, only=n)
	if detail is not None:
		detail.update(threads.get(n, {}))
	if n in author:
		return author[n], False
	for blocks, is_open in ((opened, True), (answered, False)):
		for block in blocks:
			if shared.ledger.q_num(block) == n:
				return block, is_open
	raise api_core.ApiError(404, "not_found", "question Q%d not found" % n)


def _question_paths(thread):
	"""Use the recorded project folder for relative paths, including on a shared dashboard."""
	registry = shared.M.PROJECTS
	project_id = thread.get("project_id", "home")
	if registry and project_id not in registry.rows:
		return None
	project = registry.folder(project_id) if registry else shared.M.PROJECT
	from smk.ledger import question_paths
	return for_master(question_paths, shared.submod).QuestionPaths(project)


def get_question_scripts(_ctx, _query, qid):
	"""The script buttons of one question: what the open dialog asks for while a run is on."""
	block, _ = _find_question(qid)
	scripts, active = questions.scripts_of(shared.ledger.q_num(block))
	return {"scripts": scripts, "scripts_active": active}


def get_question(_ctx, query, qid):
	"""One question, its linked message text, picture metadata and available answer controls."""
	if query is not None: actions_questions.start_ahead()	# a page shows it: its answer comes next
	thread = {}
	block, is_open = _find_question(qid, thread, include_exports=query is not None)
	ledger = shared.ledger
	n = shared.ledger.q_num(block)
	impact = ledger.question_task_waits(only=n).get(n, ()) if is_open else ()
	q = questions._question_detail(block, impact, questions.question_links(n))
	if shared.M.PROJECTS:
		q["project_id"] = thread.get("project_id", "home")
	shared.name_rows([q])
	q["master_replied"] = thread.get("master_replied", False)
	q.update({key: thread[key] for key in ("starter", "chat", "turn", "messages", "revision", "bookmarked", "exchange_count", "answer_handled", "read", "author_wrote")})
	q.update(questions._info(thread))
	q.update(questions.offered(thread))
	q["messages"] = [{k: v for k, v in msg.items() if k != "proposed_answers"} for msg in thread["messages"]]
	if "decision_export" in thread:
		q["decision_export"] = thread["decision_export"]
	for key in ("closure", "closure_days"):	# explicit marker of a q-done or automatic close; absent otherwise
		if key in thread:
			q[key] = thread[key]
	if query is not None:
		paths, cache = _question_paths(thread), {}
		for msg in q["messages"]:
			parts = paths.parts(msg["text"], cache) if paths is not None else [{"text": msg["text"]}]
			choices = questions.has_choices(msg["text"])
			for i, part in enumerate(parts):
				if "reference" not in part and "url" not in part:
					part["text"] = questions.question_display(part["text"], choices, after_link=i > 0)
			msg["parts"] = parts
	q["fields"] = [f for f in q["fields"] if f["key"] not in ("Conversation", "Split from", "Split into", "Merged questions")]
	questions.add_links(q, thread)
	q["scripts"], q["scripts_active"] = questions.scripts_of(q["id"])
	found = list(ledger.q_picture_entries(block, dimensions=True))
	pictures, earlier = [row for row, _ in found], []
	if q["approval"]:
		pictures.sort(key=lambda row: row.get("option", "Z"))
		if ledger.q_field(block, "All pictures") == "yes":
			q["all_pictures"] = True
	elif found:
		pictures, earlier, q["picture_round"] = ledger.q_picture_split(block, found, items.events(["Q%d" % n]))
	options = []
	if not q["approval"] and not q.get("info") and (is_open or (q["turn"] == "answered" and q["chat"])):
		prompt = q["question"] if is_open else [m for m in q["messages"] if not m.get("notice")][-1]["text"]
		options = questions.options_for(q, prompt)
		if not options and not q["default"]:
			options = ["OK"]
	cli = ""
	if is_open and not q["approval"]:	# picture approvals are answered in the dashboard
		cli = f'python3 -I session-master-kit/master.py q-answer {q["id"]} "answer text"'
	can_bookmark = ledger.ledger_mode() and "merged_into" not in thread
	can_edit = can_bookmark and not thread.get("archived")
	if thread.get("script_lines"):	# after the answer choices: those come from the last message of a person
		merged = list(q["messages"])
		for line in thread["script_lines"]:
			at = next((i for i, m in enumerate(merged) if str(m["time"]) > line["time"]), len(merged))
			merged.insert(at, dict(line, parts=[{"text": line["text"]}]))
		q["messages"] = merged
	if "merged_into" in thread:
		is_open, options, q["choices"] = False, [], questions.merged_choices(q)
		if thread.get("merge"):
			q.update(merge=thread["merge"], turn=thread["local_turn"])
	return dict(q, open=is_open, archived=bool(thread.get("archived")), can_bookmark=can_bookmark, can_set_project=can_edit,
	            can_edit_title=can_edit,
	            has_pictures=bool(found), pictures=pictures, earlier_pictures=earlier, earlier_picture_count=len(earlier),
	            options=options, cli=cli)


def get_question_picture(_ctx, query, qid, index):
	"""Read one raster picture addressed only by its question number and index."""
	block, _ = _find_question(qid)
	if not query and re.fullmatch(r"[0-9]{1,15}", index):
		for row, path in shared.ledger.q_picture_entries(block):
			if row["index"] == int(index) and row["available"]:
				try:
					from smk.ledger import question_pictures
					return for_master(question_pictures, shared.submod).read(path)
				except (OSError, ValueError):
					break
	raise api_core.ApiError(404, "not_found", "This picture no longer exists or is unavailable.")


def _outside_projects(scope, reference):
	"""A Markdown file is shown only from the folder of a registered project, also behind a link that leads elsewhere."""
	found = scope.resolve(reference)
	if found is None or not any(p.suffix.lower() == ".md" for p in found):
		return False
	registry = shared.M.PROJECTS
	folders = [registry.folder(key) for key in registry.rows] if registry else [shared.M.PROJECT]
	return not any(found[0].is_relative_to(os.path.realpath(folder)) for folder in folders)


def get_question_file(_ctx, query, qid):
	"""Return a read-only preview of a path referenced in the question."""
	values = query.get("reference", [])
	if set(query) != {"reference"} or len(values) != 1 or not 1 <= len(values[0]) <= 4000:
		raise api_core.ApiError(400, "bad_request", "expected a single path reference")
	reference = values[0]
	thread = {}
	_find_question(qid, thread)
	from smk.ledger import question_paths
	paths = for_master(question_paths, shared.submod)
	if not any(reference == candidate for msg in thread["messages"]
	           for _, _, _, candidate in paths.references(msg["text"])):
		return 404, b"This path is not in the question.\n", paths.PREVIEW_TEXT
	try:
		scope = _question_paths(thread)
		if scope is None:
			raise ValueError("The question's project folder is unavailable.")
		if _outside_projects(scope, reference):
			raise ValueError("This Markdown file is outside the registered projects.")
		body, mime = scope.preview(reference)
		return 200, body, mime
	except ValueError as ex:
		return 404, (str(ex) + "\n").encode("utf-8"), paths.PREVIEW_TEXT
	except OSError:
		return 404, b"This path is unavailable for browser preview.\n", paths.PREVIEW_TEXT


def post_question_open_path(ctx, body, qid, handler=None):
	"""Open a saved message's scoped local path on the dashboard host."""
	api_core._require_server(ctx, handler, body)
	reference = body.get("reference")
	if set(body) != {"server_id", "reference"} or not isinstance(reference, str) or not 1 <= len(reference) <= 4000:
		raise api_core.ApiError(400, "bad_request", "expected server_id and a path reference")
	thread = {}
	_find_question(qid, thread)
	from smk.ledger import question_paths
	paths = for_master(question_paths, shared.submod)
	if not any(reference == candidate for msg in thread["messages"]
	           for _, _, _, candidate in paths.references(msg["text"])):
		raise api_core.ApiError(404, "not_found", "This path is not in the question.")
	try:
		scope = _question_paths(thread)
		if scope is None:
			raise ValueError("The question's project folder is unavailable.")
		return 200, {"action": scope.open(reference)}
	except ValueError as ex:
		raise api_core.ApiError(404, "not_found", str(ex))
	except OSError:
		raise api_core.ApiError(503, "unavailable", "Could not open this path on the dashboard host.")


def get_questions(_ctx, _query):
	"""Open questions."""
	return api_panels._panel_questions(_scope(api_core._question_snapshot(), _query, {"questions"}), [])


def get_question_search(_ctx, query):
	"""Search the saved question conversations in the serving ledger on demand."""
	if set(query) - {"q", "project", "keywords", "for"} or any(len(values) != 1 for values in query.values()) or query.get("keywords", ["0"])[0] not in ("0", "1"):
		raise api_core.ApiError(400, "bad_request", "expected one search query and optional project")
	text = query.get("q", [""])[0]
	if not text.strip() or len(text) > 4000:
		raise api_core.ApiError(400, "bad_request", "enter 1 to 4000 characters to search")
	project = query.get("project", [""])[0]
	row = shared.listed_row(project)
	if row:
		project = shared.listed_label(row)
	elif project and project != "all" and (not shared.M.PROJECTS or project not in shared.M.PROJECTS.rows):
		raise api_core.ApiError(400, "bad_request", "unknown project" + shared.known_projects())
	found = questions.search_questions(text, "all" if "for" in query else project, preview=query.get("keywords") == ["1"])
	if "for" in query:
		found["items"], found["refused"] = questions.mergeable(api_core._parse_id(query["for"][0], "Q"), found["items"])
	return found


INBOX_FILTERS = ("all", "unread", "read")
INBOX_DEFAULT_LIMIT, INBOX_MAX_LIMIT = 50, 500


def get_inbox(_ctx, query):
	"""Inbox posts, newest first: ?filter=all|unread|read&limit=N (default 50, cap 500). Read-only: the ack cursor never moves.
	Unread = posts after the cursor that have not been individually handled."""
	flt = query.get("filter", ["all"])[0]
	if flt not in INBOX_FILTERS:
		raise api_core.ApiError(400, "bad_request", "filter must be one of " + ", ".join(INBOX_FILTERS))
	raw = query.get("limit", [str(INBOX_DEFAULT_LIMIT)])[0]
	if not re.fullmatch(r"[0-9]{1,9}", raw) or not 1 <= int(raw) <= INBOX_MAX_LIMIT:
		raise api_core.ApiError(400, "bad_request", "limit must be a number from 1 to %d" % INBOX_MAX_LIMIT)
	posts, cur = shared.M.read_inbox()
	cur = min(max(int(cur or 0), 0), len(posts))
	items = [{"id": p.get("inbox_id", i), "ts": p.get("ts") or "", "from": p.get("from") or "", "to": p.get("to") or "", "text": str(p.get("text") or ""),
	          "project_id": p.get("project_id", "home"), "unread": i > cur and not p.get("handled"), "corrupt": bool(p.get("corrupt"))} for i, p in enumerate(posts, 1)]
	key = query.get("project", [""])[0]
	named = shared.listed_row(key)
	if named:
		key = _folder_of(named, {"inbox"})
	if key and key != "all":
		if not named and (not shared.M.PROJECTS or key not in shared.M.PROJECTS.rows):
			raise api_core.ApiError(400, "bad_request", "unknown project" + shared.known_projects())
		items = [item for item in items if item["project_id"] == key]
	cur = sum(not item["unread"] for item in items)
	counts = {"all": len(items), "unread": len(items) - cur, "read": cur}
	picked = [x for x in items if flt == "all" or (flt == "unread") == x["unread"]]
	total = len(picked)
	return {"items": picked[::-1][:int(raw)], "counts": counts, "total": total, "filter": flt, "limit": int(raw)}


def get_agent_messages(_ctx, query, name):
	"""Return the forwarding policy and history for one run, including after completion."""
	from smk.agents import agent_messages
	data = for_master(agent_messages, shared.submod).detail(urllib.parse.unquote(name), query.get("run_id", [None])[0])
	if not data:
		raise api_core.ApiError(404, "not_found", "Unknown agent run.")
	return data


def post_agent_message(_ctx, body, name):
	"""Only queue here. The master confirms the actual host action through the CLI."""
	if set(body) != {"run_id", "mode", "text"} or not all(isinstance(v, str) for v in body.values()):
		raise api_core.ApiError(400, "bad_request", "Provide run_id, mode and text as strings.")
	job = urllib.parse.unquote(name)
	data = get_agent_messages(None, {}, name)
	if not data["running"] or any(body[k] != data[k] for k in ("run_id", "mode")):
		raise api_core.ApiError(409, "conflict", "Agent changed or stopped. Reopen its details before sending.")
	status, result = api_core._result(*actions_questions._agent_message_write(job, body), status=201)
	from smk.agents import agent_messages
	return status, dict(result, **for_master(agent_messages, shared.submod).detail(job, body["run_id"]))


def get_agent_output(_ctx, _query, name):
	"""Recent output lines of a live sub-agent."""
	payload = snapshot.agent_output(urllib.parse.unquote(name))
	if not payload:
		raise api_core.ApiError(404, "not_found", "unknown agent")
	return payload


def get_compactions(_ctx, query):
	"""Compaction history of the master (session=master, default) or of a running sub-agent (session=agent:NAME), newest first, with limit; loaded on demand only."""
	session = (query.get("session") or ["master"])[0]
	if session != "master" and not (session.startswith("agent:") and 6 < len(session) <= 200):
		raise api_core.ApiError(400, "bad_request", "session must be master or agent:<name>")
	limit = (query.get("limit") or [None])[0]
	if limit is not None and (not re.fullmatch(r"[0-9]{1,4}", limit) or not 1 <= int(limit) <= 1000):
		raise api_core.ApiError(400, "bad_request", "limit must be a number from 1 to 1000")
	payload = snapshot.compaction_history(session, limit and int(limit))
	if payload is None:
		raise api_core.ApiError(404, "not_found", "no compaction history for this session")
	return payload


DB_KINDS = (	# (tables that must all exist, one-line description of what the database keeps)
	(("sym", "ref"), "Code index: symbols, classes and references of the project source, searched by code-search."),
	(("chunks", "files"), "Documentation index: text chunks of the project documents, searched by doc-search."),
	(("task_progress",), "Task progress: estimate, state and history of every task."),
	(("emb",), "Embedding cache of the helper model, keyed by model and text."),
)


def _db_description(db):
	"""One plain line saying what a database keeps, from the tables it really has; "" for an unknown database."""
	have = {t.get("name") for t in db.get("tables") or []}
	return next((text for needed, text in DB_KINDS if all(n in have for n in needed)), "")


def get_nudges(_ctx, _query):
	"""Return the configured reminder rows and the loop settings only the configuration file sets."""
	from smk.pluginhost import loader
	from smk.base import bounds
	from smk.upkeep import nudges
	config = shared.M.CONFIG
	data = {"rows": nudges.editor_rows(config, shared.P.saved_settings(shared.M.STATE, config), loader.loop_intervals()),
	        "max_seconds": bounds.SECONDS_MAX}
	if hasattr(shared.TP, "_loop_settings"):
		loop = shared.TP._loop_settings(config)
		raw = config.get("task_loop")
		data["config"] = {key: loop[key] for key in ("interval_seconds", "stop_gap_seconds", "inbox_gap_seconds", "stall_seconds", "keep_awake")}
		data["config"]["require_quota"] = raw.get("require_quota") if isinstance(raw, dict) else None
	return data


def get_consolidations(_ctx, query):
	"""Read explicit consolidation receipts from one ledger revision, including archived tasks."""
	project = _scope({}, query, {"sqlite"}).get("_project_id")
	try:
		events = records.facts(revisions.load(shared.ledger.ledger_path()))
	except (KitError, OSError):
		raise api_core.ApiError(503, "unavailable", "Document consolidation history could not be read.")
	entries = []
	for event in reversed(events):
		if event["kind"] != "t" or event["event"] != "done" or event.get("outcome", "done") != "done":
			continue
		info = event.get("doc_consolidation")
		if not isinstance(info, dict) or (project and project != event["project_id"]):
			continue
		sources = info.get("sources")
		if not isinstance(sources, list) or not sources:
			continue
		if not all(isinstance(s, str) and s.strip() for s in (info.get("kept"), info.get("master"), event.get("ts"), *sources)):
			continue
		entries.append(dict(task=event["id"], ts=event["ts"], master=info["master"], kept=info["kept"],
		                    sources=sources, result=event.get("text", ""), project_id=event["project_id"]))
	return {"entries": entries}


def get_database(_ctx, _query, name):
	"""One SQLite database with tables, indexes, recent queries and a one-line description of its content."""
	name = urllib.parse.unquote(name)
	project = _scope({}, _query, {"sqlite"}).get("_project_id")
	for db in metrics_sqlite._collect_sqlite_stats(project_id=project)["dbs"]:
		if db.get("name") == name:
			return dict(db, description=_db_description(db))
	raise api_core.ApiError(404, "not_found", "unknown database " + name)


def get_kit_update(_ctx, _query):
	"""Installed and latest kit version, and whether an upgrade task is queued."""
	return kit_update._kit_update()
