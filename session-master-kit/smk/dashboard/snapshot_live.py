"""Snapshot cache, live part and the full collection of one snapshot."""
import copy
import hashlib
import os
from pathlib import Path
import re
import threading
import time
from types import SimpleNamespace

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


def _with_proc_table(build):
	"""BUILD() with one process-table read for all its PID lookups."""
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
	"""One observation per provider and child. Conflicting copies cannot prove liveness."""
	projects = shared.M.PROJECTS
	now = time.time()
	jobs = {}
	for key in projects.rows if projects else ("home",):
		root = projects.folder(key) if projects else shared.M.PROJECT
		for provider in shared.P.iter_providers():
			try:
				rows = provider.native_agent_jobs(root, now=now)
			except Exception:
				continue  # Optional provider data cannot prevent a live refresh.
			for row in rows or ():
				if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k] for k in ("agent_id", "parent", "state")):
					continue
				identity = key, provider.NAME, row["agent_id"]
				job = dict(project_id=key, provider=provider.NAME, native_id=row["agent_id"],
				           native_path=row.get("agent_path", ""), parent=row["parent"], state=row["state"])
				known = jobs.setdefault(identity, job)
				if any(known[k] != job[k] for k in ("native_path", "parent", "state")):
					known["state"] = "UNKNOWN"
				elif known["state"] == "DONE":
					known["finished_at"] = max(known.get("finished_at") or 0, row.get("finished_at") or 0)
	return jobs.values()


def _match_native_jobs(registry, lock, jobs):
	"""Prefer provider IDs. Paths and exact brief slugs are local to one owner and parent thread."""
	ids, paths, briefs = {}, {}, {}
	for index, entry in enumerate(registry):
		if entry.get("kind") != "agent":
			continue
		project = entry.get("project_id", "home")
		provider = shared.P.canonical_provider(entry.get("provider") or lock.get("provider"))
		if entry.get("agent_id"):
			registered = ids.setdefault((project, provider, entry["agent_id"]), [])
			if not entry.get("archived"):
				registered.append(index)
			continue
		if (entry.get("archived") or entry.get("worker_pid") or entry.get("launcher_pid") or entry.get("agent_run")
		        or not lock.get("name") or entry.get("owner") != lock["name"] or project != lock.get("project_id", "home")):
			continue
		marker = re.search(r"(?:^|\s)agent_path=(/root/[\w./-]+)(?:\s|$)", entry.get("what") or "")
		if marker:
			paths.setdefault((provider, marker[1]), []).append(index)
		elif "registered by master.py brief" in (entry.get("what") or ""):
			slug = re.sub(r"^t\d+-|-\d{8}$", "", entry["agent"], flags=re.I)
			briefs.setdefault((provider, "/root/" + slug), []).append(index)
	matches, extra = {}, []
	parent = lock.get("thread_id") or lock.get("session_id")
	counts = {}
	for job in jobs:
		key = job["project_id"], job["provider"], job["parent"], job["native_path"]
		counts[key] = counts.get(key, 0) + 1
	for job in jobs:
		project, provider, path = job["project_id"], job["provider"], job["native_path"]
		candidates = ids.get((project, provider, job["native_id"]))
		if candidates == []:  # Only archived registrations own this ID.
			continue
		if candidates is None and path and job["parent"] == parent and project == lock.get("project_id", "home"):
			if counts[project, provider, parent, path] == 1:
				candidates = paths.get((provider, path)) or briefs.get((provider, path))
				if candidates and len(candidates) != 1:
					candidates = None
		fields = dict(project_id=project, provider=provider, native_id=job["native_id"], native_path=path)
		if job["state"] == "DONE":
			fields["_finished_at"] = job.get("finished_at") or 0
		if candidates:
			if len(candidates) == 1:
				matches[candidates[0]] = dict(fields, state=job["state"])
			continue
		extra.append(dict(fields, kind="agent", name=path or job["native_id"],
		                  state=job["state"], source="native", devices=[], what="", status="", owner=""))
	return matches, extra


def _collect_live():
	"""Master lock, processes, tasks, questions and file locks as snapshot keys, plus the raw "_lock", "_agents" (name -> registry
	entry), "_inbox" (posts, cursor), "_stats_rows" and "_stats_sig" (its file signature) the other parts are built from."""
	lock = shared.M.read_lock() or {}
	from smk.agents.devices import devices_for_agent
	from smk.agents import state
	from smk.workers import records as workers
	by_run, capacity = workers.dashboard(shared.M)
	device_cache = {}
	master_state = shared.M.owner_state(lock)
	procs = []
	active_agents = {}
	registry = shared.M.read_procs()
	matches, native_rows = _match_native_jobs(registry, lock, _native_jobs())
	merge_finished = any("_finished_at" in row for row in native_rows) or any("_finished_at" in row for row in matches.values())
	for index, e in enumerate(registry):
		if e.get("archived"):
			continue
		agent = e.get("kind") == "agent"
		facts = state.resolve(e, shared.M.REPO, shared.M.STATE, probe=shared.M.owner_state) if agent else {}
		native = matches.get(index, {})
		if (native and facts["state"] in ("REGISTERED", "UNKNOWN") and native["state"] != "UNKNOWN"
		        and not (e.get("worker_pid") or e.get("launcher_pid") or e.get("agent_run"))):
			facts = dict(state=native["state"], active=native["state"] in state.LIVE, source="native")
		st = facts["state"] if agent else ("RUNNING" if shared.M.proc_alive(e) else "DONE")
		active = facts.get("active")
		devices = devices_for_agent(e, device_cache) if active and facts.get("source") != "native" else []
		children = by_run.get((e.get("agent"), e.get("run_id")), [])
		if active:
			devices = sorted(set(devices).union(w["device"] for w in children if w["state"] not in workers.TERMINAL))
			active_agents[e["agent"]] = dict(e, devices=devices, execution=st, wait=facts.get("wait"), native=bool(native))
		effort = e.get("launch_effort", e.get("brief_effort"))
		procs.append({
			**({"project_id": e.get("project_id", "home")} if shared.M.PROJECTS else {}),
			"kind": e.get("kind", "proc"),
			"name": e.get("agent") or str(e.get("pid") or ""),
			"owner": e.get("owner") or "",
			**native,
			"state": st,
			"devices": devices,
			**({k: facts[k] for k in ("reason", "source", "heartbeat_age", "wait", "drift") if facts.get(k) or facts.get(k) == 0} if agent else {}),
			**({k: e[k] for k in ("run_id", "tasks") if e.get(k)} if agent else {}),
			**({"worker_pid": e["worker_pid"]} if active and e.get("worker_pid") else {}),
			**({"workers": children} if children else {}),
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
	stats_rows = shared.reporting.jsonl(stats_path)
	progress = task_tokens._load_task_progress_db([e for e in registry if e.get("kind") == "agent"])
	task_usage = task_tokens._collect_task_usage_by_id(stats_rows=stats_rows)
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
	questions._add_task_question_links(tasks_detail + recent_done_tasks, questions_detail, other_questions, events)
	if shared.M.PROJECTS:
		owners = ledger.project_ids(events)
		for kind, items in (("t", tasks_detail + recent_done_tasks), ("q", questions_detail + other_questions)):
			for item in items:
				item.setdefault("project_id", owners.get((kind, str(item["id"])), "home"))
	by_task = {}
	for name, entry in active_agents.items():
		for task in shared.ledger.task_ids(entry.get("tasks")):
			key = entry.get("project_id", "home"), task
			by_task.setdefault(key, []).append(dict(agent=name, run_id=entry.get("run_id"), state=entry["execution"],
			                                        wait=entry.get("wait")))
	try:
		inbox_posts, inbox_cur = shared.M.read_inbox(wait=0) if hasattr(shared.M, "read_inbox") else ([], 0)
	except shared.PC.state_files().LockTimeout:
		inbox_posts, inbox_cur = [], None	# A busy inbox must not hold up the other live panels.
	start_waits = {}
	loop = _task_loop_status(lock, master_state, (inbox_posts, inbox_cur), start_waits=start_waits)
	for task in tasks_detail:
		task["live_workers"] = by_task.get((task.get("project_id", "home"), task["id"]), [])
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
		"worker_capacity": capacity,
		"verification": verification,
		"open_tasks": open_tasks,
		"tasks_detail": tasks_detail,
		"recent_done_tasks": recent_done_tasks,
		"open_questions": open_questions,
		"questions_detail": questions_detail,
		"other_questions": other_questions,
		"file_locks": _live_file_locks(),
		"ledger_metrics": [ledger_metrics],
		"task_loop": loop,
		"_lock": lock, "_agents": active_agents, "_inbox": (inbox_posts, inbox_cur), "_stats_rows": stats_rows, "_stats_sig": stats_sig,
	}


def _live_file_locks():
	"""Filter expired claims in memory without pruning the shared registry on GET."""
	if not hasattr(shared.M, "read_file_locks"):
		return {}
	locks = shared.M.read_file_locks(prune=False)
	dead = {pid for pid in {v.get("pid") for v in locks.values()} if pid and shared.M.owner_state({"pid": pid}) == "dead"}
	return {k: v for k, v in locks.items() if v.get("pid") not in dead}


def _task_loop_status(lock, master_state, inbox=None, start_waits=None):
	"""Show the configured project cap and current start or wait hints without running the watchdog."""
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
			status["recurring"] = [dict(r, next_text=("now" if r["next"] is not None and r["next"] <= time.time() else
			                       timefmt.format_local(r["next"], "%Y-%m-%d %H:%M") if r["next"] else ""),
			                       last_attempt_text=timefmt.format_local(r["last_attempt"], "%Y-%m-%d %H:%M") if r["last_attempt"] is not None else "",
			                       next_retry_text=("now" if r["next_retry"] <= time.time() else timefmt.format_local(r["next_retry"], "%Y-%m-%d %H:%M")) if r["next_retry"] is not None else "")
			                       for r in shared.submod("recurring_nudges").describe(inbox=inbox)]
		except Exception:
			status["recurring_error"] = "Recurring status unavailable"	# fixed text: the exception detail is not exposed
	if master_state == "alive" and lock.get("provider"):
		api = SimpleNamespace(project_dir=shared.M.REPO, state_dir=shared.M.STATE,
		                      state_path=lambda name: os.path.join(shared.M.STATE, "plugins", "task_progress", name))
		try:
			# Older project plugins expose only the grouped hints.
			if start_waits is not None and callable(getattr(shared.TP, "loop_status_snapshot", None)):
				reason, lines, blockers = shared.TP.loop_status_snapshot(api, shared.M, lock)
				start_waits.update(blockers)
			else:
				reason, lines = shared.TP._loop_snapshot(api, shared.M, lock, watchdog=False)
			status["warnings"] = [line for line in lines if line.startswith(getattr(shared.TP, "WARNING_PREFIX", "task loop warning: "))]
			status.update(reason=reason, hints=[line for line in lines if line.startswith(shared.TP.WAITING_PREFIX)
			                                    or line.startswith("task loop: ") and " now IN PARALLEL " in line])
		except Exception as ex:
			status["reason"] = "start check failed (%s)" % shared.TP._short_error(ex)
	return status
