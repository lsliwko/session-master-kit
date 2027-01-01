"""Snapshot cache, live part and the full collection of one snapshot."""
import copy
import hashlib
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace

from smk.base.binding import for_master
from smk.base import reuse
from smk.agents import native as native_jobs
from smk.base import facts_cache
from smk.base import once
from smk.base import timefmt
from smk.base import task_waits
from smk.dashboard import actions_core
from smk.dashboard import metrics_output
from smk.dashboard import metrics_usage_rows
from smk.dashboard import provider_limits
from smk.dashboard import questions
from smk.dashboard import shared
from smk.dashboard import snapshot_cache
from smk.dashboard import snapshot_parts
from smk.dashboard import task_tokens
from smk.dashboard import tasks


def live_snapshot():
	"""The quick part of the snapshot: master lock, processes, tasks, questions, file locks and context gauges. The token figures
	use the recorded statistics and compactions use an incremental transcript cache. Keys starting with "_" are for collect_snapshot(live)."""
	def build():
		"""Collect the live part and the context gauges from the recorded statistics."""
		ticket = snapshot_cache.source_ticket()
		live = _collect_live()
		known = list((metrics_usage_rows._HOURLY_CACHE.get(30) or {}).get("agents") or [])	# agent rows the last full snapshot found in transcripts
		context, _, agents, compactions = snapshot_parts._context_part(live, live["_stats_rows"], known, quick=True)
		snapshot_cache.publish_sources(ticket, agents, compactions)
		return dict(live, context=context)
	return _with_proc_table(build)


def question_snapshot():
	"""The question rows of the live part alone: no tasks, agents or gauges are collected for them."""
	with once.reads(files=True), facts_cache.on(), reuse.on():
		at = timefmt.format_local()
		_, opened, other = questions._collect_questions_detail()
		_own_projects((("q", opened + other),), shared.ledger.ledger_events(False))
		shared.name_rows(opened + other)
		return {"generated_at": at, "questions_detail": opened, "other_questions": other}


def _own_projects(rows, events):
	"""Give the ROWS, ((kind, items), ...), the project that EVENTS name for them."""
	if shared.M.PROJECTS:
		owners = shared.ledger.project_ids(events)
		for kind, items in rows:
			for item in items:
				item.setdefault("project_id", owners.get((kind, str(item["id"])), "home"))


def _with_proc_table(build):
	"""BUILD() with one process-table read for all its PID lookups and one task replay per ledger state."""
	with once.reads(files=True), facts_cache.on(), reuse.on():
		if hasattr(shared.M, "proc_table_snapshot"):
			with shared.M.proc_table_snapshot():
				return build()
		return build()


def ledger_file(path):
	"""Identify the configured file across refreshes without accepting a path from the browser."""
	key = hashlib.sha256(os.fsencode(os.path.abspath(path))).hexdigest()[:20]
	try:
		name = str(Path(path).absolute().relative_to(shared.M.PROJECT))
	except ValueError:
		name = os.path.basename(path)
	return dict(id=key, name=name)


def _native_jobs():
	"""Collect observations for the dashboard's project context."""
	return native_jobs.jobs(shared.M.PROJECT, shared.M.PROJECTS, shared.P, time.time())


def _match_native_jobs(registry, lock, jobs):
	"""Bind provider observations to the dashboard's registry."""
	return native_jobs.match(registry, lock, jobs, shared.P)


def _collect_live():
	"""Master lock, processes, tasks and questions as snapshot keys, plus the raw "_lock", "_agents" (name -> registry
	entry), "_inbox" (posts, cursor), "_stats_rows" and "_stats_sig" (its file signature) the other parts are built from."""
	lock = shared.M.read_lock() or {}
	from smk.agents.devices import devices_for_agent
	from smk.agents import overview, state
	waited = overview.waited_agents(shared.ledger)
	device_cache = {}
	master_state = shared.M.owner_state(lock)
	procs = []
	active_agents = {}
	registry = shared.M.read_procs()
	agent_entries = [e for e in registry if e.get("kind") == "agent"]
	agents = _observe_agents(agent_entries)
	observed = {id(e): row.facts for e, row in zip(agent_entries, agents) if hasattr(row, "facts")}
	matches, native_rows = _match_native_jobs(registry, lock, _native_jobs())
	merge_finished = any("_finished_at" in row for row in native_rows) or any("_finished_at" in row for row in matches.values())
	for index, e in enumerate(registry):
		if e.get("archived"):
			continue
		agent = e.get("kind") == "agent"
		facts = (observed.get(id(e)) or state.resolve(e, shared.M.REPO, shared.M.STATE, probe=shared.M.owner_state, locate=shared.M.status_abspath)) if agent else {}
		native = matches.get(index, {})
		if native and native["state"] != "UNKNOWN" and native_jobs.eligible(e, facts):
			facts = dict(state=native["state"], active=native["state"] in state.LIVE, source="native")
		st = facts["state"] if agent else ("RUNNING" if shared.M.proc_alive(e) else "DONE")
		active = facts.get("active")
		if agent and overview.long_gone(e, st, waited, time.time()):
			continue
		devices = devices_for_agent(e, device_cache) if active and facts.get("source") != "native" else []
		if active:
			active_agents[e["agent"]] = dict(e, devices=devices, execution=st, wait=facts.get("wait"), native=bool(native))
		effort = e.get("launch_effort", e.get("brief_effort"))
		procs.append({
			**({"project_id": shared.M.entry_key(e) if agent else e.get("project_id", "home")} if shared.M.PROJECTS else {}),
			"kind": e.get("kind", "proc"),
			"name": e.get("agent") or str(e.get("pid") or ""),
			"owner": e.get("owner") or "",
			**native,
			"state": st,
			"devices": devices,
			**({k: facts[k] for k in ("reason", "source", "heartbeat_age", "wait", "drift") if facts.get(k) or facts.get(k) == 0} if agent else {}),
			**({k: e[k] for k in ("run_id", "tasks") if e.get(k)} if agent else {}),
			**({"worker_pid": e["worker_pid"]} if active and e.get("worker_pid") else {}),
			**({"unassigned": True} if active and not e.get("tasks") else {}),
			"what": e.get("what") or "",
			**({"effort": effort} if effort else {}),
			"status": e.get("status") or "",
		})

		if merge_finished and st.startswith("DONE"):
			exit_time = e.get("worker_exit")
			procs[-1]["_finished_at"] = (timefmt.parse_local(e.get("ended"))
			                            or (exit_time if type(exit_time) in (int, float) else timefmt.parse_local(exit_time))
			                            or native.get("_finished_at") or timefmt.parse_local(e.get("added")) or 0)

	procs.extend(reversed(native_rows))
	finished = [i for i, p in enumerate(procs) if p["state"].startswith("DONE")]
	if merge_finished:
		# The panel reverses finished rows. Order just those slots before applying the shared limit.
		times = [p.pop("_finished_at", 0) for p in procs]
		ordered = [procs[i] for i in sorted(finished, key=times.__getitem__)]
		for i, row in zip(finished, ordered):
			procs[i] = row
	if len(finished) > task_tokens.FINISHED_PROCS_MAX:	# keep running rows and the newest finished ones
		drop = set(finished[:-task_tokens.FINISHED_PROCS_MAX])
		procs = [p for i, p in enumerate(procs) if i not in drop]

	stats_path = os.path.join(shared.M.STATE, "session-stats.jsonl")
	stats_sig = snapshot_cache._file_sig(stats_path)
	stats_rows = shared.reporting.jsonl(stats_path, copy=False)
	progress = task_tokens._load_task_progress_db(agents)
	task_usage = task_tokens.cached_task_usage(stats_rows, stats_sig)
	dependencies = {}
	preferences = shared.ledger.progress.tasks()
	priorities = actions_core._load_task_priority_overrides(preferences)
	models = actions_core._load_task_model_overrides(preferences)
	open_tasks, tasks_detail = tasks._collect_tasks_detail(task_usage=task_usage, dependencies=dependencies, workers=active_agents.values(),
	                                                     progress=progress, prio_overrides=priorities, model_overrides=models)
	recent_done_tasks = tasks._collect_recent_done_tasks(task_usage=task_usage, progress=progress, model_overrides=models)
	open_questions, questions_detail, other_questions = questions._collect_questions_detail(dependencies)
	ledger = shared.ledger
	ledger_metrics = ledger_file(ledger.ledger_path())
	events = ledger.ledger_events(False, metrics=ledger_metrics)
	warnings = ledger.copies_lines()
	if warnings:
		ledger_metrics["warnings"] = warnings
	questions._add_task_question_links(tasks_detail + recent_done_tasks, questions_detail, other_questions, events)
	_own_projects((("t", tasks_detail + recent_done_tasks), ("q", questions_detail + other_questions)), events)
	shared.name_rows(tasks_detail + recent_done_tasks + questions_detail + other_questions)
	by_task = {}
	for name, entry in active_agents.items():
		for task in shared.ledger.task_ids(entry.get("tasks")):
			key = shared.M.entry_key(entry), task
			by_task.setdefault(key, []).append(dict(agent=name, run_id=entry.get("run_id"), state=entry["execution"],
			                                        wait=entry.get("wait")))
	try:
		inbox_posts, inbox_cur = shared.M.read_inbox(wait=0) if hasattr(shared.M, "read_inbox") else ([], 0)
	except shared.PC.state_files().LockTimeout:
		inbox_posts, inbox_cur = [], None	# A busy inbox must not hold up the other live panels.
	start_waits = {}
	loop = _task_loop_status(lock, master_state, (inbox_posts, inbox_cur), start_waits=start_waits, agents=agents)
	from smk.agents import workflows	# the session modules load only once the kit loader is set up
	found = workflows.safe_scan()
	runs = workflows.proc_rows(found)
	projects = {t["id"]: t.get("project_id", "home") for t in tasks_detail + recent_done_tasks}
	for row in runs:
		if shared.M.PROJECTS:
			row["project_id"] = projects.get(next(iter(row.get("tasks", ())), None), "home")
	procs.extend([r for r in runs if r["state"] == "RUNNING"] + [r for r in runs if r["state"] != "RUNNING"][:task_tokens.FINISHED_PROCS_MAX])
	for task in tasks_detail:
		task["live_workers"] = workflows.live_workers(task["id"], by_task.get((task.get("project_id", "home"), task["id"]), []), found)
		# A deferred start is advisory. Keep the task's state, actions and progress clock.
		if task["state"] == "idle" and not task["live_workers"] and task["id"] in start_waits:
			task["blockers"].append(start_waits[task["id"]])
			task["ready"] = False
		for worker in task["live_workers"]:
			if worker["wait"]:
				task["blockers"].append(task_waits.worker(worker["agent"], worker["wait"]))
	verification = shared.PC.state_files().read_json(os.path.join(shared.M.STATE, "plugins", "task_progress", "reconcile.json"),
	                                                default={}, kind=dict)
	if not lock.get("fence_token") or verification.get("fence") != lock.get("fence_token"):
		verification = {}
	verified = verification.get("verified_at")
	if (type(verified) not in (float, int) or not 0 < verified <= time.time()
	        or not isinstance(verification.get("drift"), list) or not all(isinstance(row, dict) for row in verification["drift"])):
		verified, verification = None, {}
	verification = dict(last_verified=verified, stale=not verified or time.time() - verified > 120,
	                    drift=verification.get("drift") or [])
	return {
		"generated_at": timefmt.format_local(),
		"project": shared.P.home_project_name(shared.M.PROJECT, shared.M.CONFIG),
		"kit_version": shared.M.kit_version(),
		"refresh_seconds": provider_limits.REFRESH_SECONDS,
		"master": {
			"project_id": lock.get("project_id", "home"), "name": lock.get("name") or "(none)",
			"pid": lock.get("pid"),
			"fence_token": lock.get("fence_token"),
			"provider": lock.get("provider") or "",
			"alive": master_state == "alive",
			"state": master_state,
			"since": lock.get("since") or "",
			"inbox_unread": None if inbox_cur is None else sum(not p.get("handled") for p in inbox_posts[inbox_cur:]),
		},
		"procs": procs,
		"verification": verification,
		"open_tasks": open_tasks,
		"tasks_detail": tasks_detail,
		"recent_done_tasks": recent_done_tasks,
		"open_questions": open_questions,
		"questions_detail": questions_detail,
		"other_questions": other_questions,
		"ledger_metrics": [ledger_metrics],
		"task_loop": loop,
		"_lock": lock, "_agents": active_agents, "_inbox": (inbox_posts, inbox_cur), "_stats_rows": stats_rows, "_stats_sig": stats_sig,
	}


def _observe_agents(entries):
	"""Resolve each agent entry once for the process, Tasks and task-loop passes of this snapshot. The plugin's projections keep the
	raw facts apart from the entries; without them (no or an older plugin) the entries come back unchanged and each pass resolves its own."""
	observe = getattr(shared.TP, "_observe", None)
	return observe(entries, shared.M.REPO, shared.M) if callable(observe) else entries


def _task_loop_status(lock, master_state, inbox=None, start_waits=None, agents=None):
	"""Show the configured project cap and current start or wait hints without running the watchdog. AGENTS: this snapshot's
	resolved registry, reused by the plugin instead of a second registry read."""
	if start_waits is not None:
		start_waits.clear()
	if ("task-loop" not in getattr(shared.TP, "_smk_progress_commands", ("task-loop",))
	        or not all(hasattr(shared.TP, attr) for attr in ("WAITING_PREFIX", "_loop_settings", "_loop_snapshot", "_short_error"))):
		if any(r.get("name") == "task_progress" and r.get("state") == "disabled" for r in getattr(shared.M, "load_plugins", list)()):
			return dict(max_parallel=0, label="no limit", reason="task loop disabled", hints=[])
		return None
	limit = shared.TP._loop_settings(shared.M.CONFIG)["max_parallel"]
	status = {"max_parallel": limit, "label": str(limit) if limit else "no limit", "reason": None, "hints": []}
	if hasattr(shared.TP, "_reload_config"):
		shared.TP._reload_config(shared.M)
	if callable(getattr(shared.TP, "loop_observed", None)):	# older plugins: no observation, nothing claimed
		try:
			observed = shared.TP.loop_observed(shared.M.STATE, shared.M)
			age = observed["beat_age"]
			observed["beat_text"] = None if age is None else shared.PC.format_seconds(age)
			status["observed"] = observed
		except Exception:
			status["observed"] = {"state": "unknown", "beat_age": None, "late": False}	# fixed: the exception detail is not exposed
	if isinstance(shared.M.CONFIG.get("task_loop"), dict) and "recurring" in shared.M.CONFIG["task_loop"]:	# only when configured
		try:
			from smk.upkeep import recurring_nudges
			status["recurring"] = [dict(r, next_text=("now" if r["next"] is not None and r["next"] <= time.time() else
			                       timefmt.format_local(r["next"], "%Y-%m-%d %H:%M") if r["next"] else ""),
			                       last_attempt_text=timefmt.format_local(r["last_attempt"], "%Y-%m-%d %H:%M") if r["last_attempt"] is not None else "",
			                       next_retry_text=("now" if r["next_retry"] <= time.time() else timefmt.format_local(r["next_retry"], "%Y-%m-%d %H:%M")) if r["next_retry"] is not None else "")
			                       for r in for_master(recurring_nudges, shared.submod).describe(inbox=inbox)]
		except Exception:
			status["recurring_error"] = "Recurring status unavailable"	# fixed text: the exception detail is not exposed
	if master_state == "alive" and lock.get("provider"):
		api = SimpleNamespace(project_dir=shared.M.REPO, state_dir=shared.M.STATE,
		                      state_path=lambda name: os.path.join(shared.M.STATE, "plugins", "task_progress", name), observed_agents=agents)
		try:
			# Older project plugins expose only the grouped hints.
			if start_waits is not None and callable(getattr(shared.TP, "loop_status_snapshot", None)):
				reason, lines, blockers = shared.TP.loop_status_snapshot(api, shared.M, lock)
				start_waits.update(blockers)
			else:
				reason, lines = shared.TP._loop_snapshot(api, shared.M, lock, watchdog=False)
			status["warnings"] = [line for line in lines if line.startswith(getattr(shared.TP, "WARNING_PREFIX", "task loop warning: "))]
			status.update(reason=reason, hints=[line for line in lines if line.startswith(shared.TP.WAITING_PREFIX)
			                                    or line.startswith(getattr(shared.TP, "START_PREFIX", "Start ") + "T")])
		except Exception as ex:
			status["reason"] = "start check failed (%s)" % shared.TP._short_error(ex)
	return status
