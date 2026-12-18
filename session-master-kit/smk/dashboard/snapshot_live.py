"""Snapshot cache, live part and the full collection of one snapshot."""
import copy
import os
import threading
import time
from types import SimpleNamespace

from smk.base import timefmt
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


def _collect_live():
	"""Master lock, processes, tasks, questions and file locks as snapshot keys, plus the raw "_lock", "_agents" (name -> registry
	entry), "_inbox" (posts, cursor), "_stats_rows" and "_stats_sig" (its file signature) the other parts are built from."""
	lock = shared.M.read_lock() or {}
	master_state = shared.M.owner_state(lock)
	procs = []
	active_agents = {}
	registry = shared.M.read_procs()
	for e in registry:
		if e.get("archived"):
			continue
		st = shared.M.agent_state(e) if e.get("kind") == "agent" else ("RUNNING" if shared.M.proc_alive(e) else "DONE")
		if (st == "RUNNING" and e.get("kind") == "agent" and shared.P.canonical_provider(e.get("provider")) == "gpt"
				and not (e.get("agent_id") or e.get("launcher_pid"))
				and "agent_path=" not in (e.get("what") or "")
				and "registered by master.py brief" in (e.get("what") or "")):
			st = "REGISTERED"
		if st == "RUNNING" and e.get("kind") == "agent":
			marker = shared.PC.latest_agent_status(shared.M.status_abspath(e.get("status")), decorated=True) or ""
			report = marker.split()[1:2]
			if e.get("worker_pid") and e.get("worker_lstart") and not e.get("worker_exit"):
				identity = shared.M.owner_state(dict(pid=e["worker_pid"], lstart=e["worker_lstart"]))
				if identity != "alive":
					st = "STOPPED" if identity == "dead" else "UNKNOWN"
			elif e.get("launcher_pid") and "worker_pid" in e and not e["worker_pid"] and not e.get("worker_exit"):
				st = "REGISTERED"
			if report and report[0] in ("BLOCKED", "STOPPED", "CANCELLED", "PAUSED", "WAITING", "IDLE"):
				st = report[0]
			elif e.get("worker_exit") or e.get("ended"):
				st = "STOPPED"
			elif e.get("idle"):
				st = "IDLE"
		active = e.get("agent") and shared.M.active_agent(e, st)
		if active:
			active_agents[e["agent"]] = e
		if st == "DONE" and e.get("kind") == "agent" and e.get("status") and not shared.M.status_final(e.get("status")):
			line = shared.PC.latest_agent_status(shared.M.status_abspath(e["status"]), decorated=True) or ""
			report = line.split()[1:2]
			if report and report[0] in ("BLOCKED", "STOPPED", "CANCELLED", "FAILED", "PARTIAL", "HANDOFF", "DONE"):
				st = report[0]
			else:
				st = "STOPPED" if e.get("worker_exit") else "DONE (no STATUS line)"
		effort = e.get("launch_effort", e.get("brief_effort"))
		procs.append({
			**({"project_id": e.get("project_id", "home")} if shared.M.PROJECTS else {}),
			"kind": e.get("kind", "proc"),
			"name": e.get("agent") or str(e.get("pid") or ""),
			"owner": e.get("owner") or "",
			"state": st,
			**({"unassigned": True} if active and not e.get("tasks") else {}),
			"what": e.get("what") or "",
			**({"effort": effort} if effort else {}),
			"status": e.get("status") or "",
		})

	finished = [i for i, p in enumerate(procs) if p["state"].startswith("DONE")]
	if len(finished) > task_tokens.FINISHED_PROCS_MAX:	# keep running rows and the newest finished ones; the registry is oldest first
		drop = set(finished[:-task_tokens.FINISHED_PROCS_MAX])
		procs = [p for i, p in enumerate(procs) if i not in drop]

	stats_path = os.path.join(shared.M.STATE, "session-stats.jsonl")
	stats_sig = snapshot_cache._file_sig(stats_path)
	stats_rows = shared.reporting.jsonl(stats_path)
	progress = task_tokens._load_task_progress_db([e for e in registry if e.get("kind") == "agent"])
	task_usage = task_tokens._collect_task_usage_by_id(stats_rows=stats_rows)
	dependencies = {}
	open_tasks, tasks_detail = tasks._collect_tasks_detail(task_usage=task_usage, dependencies=dependencies, workers=active_agents.values(), progress=progress)
	recent_done_tasks = tasks._collect_recent_done_tasks(task_usage=task_usage, progress=progress)
	open_questions, questions_detail, other_questions = questions._collect_questions_detail(dependencies)
	ledger = shared.ledger
	events = ledger.ledger_events(False)
	questions._add_task_question_links(tasks_detail + recent_done_tasks, questions_detail, other_questions, events)
	if shared.M.PROJECTS:
		owners = ledger.project_ids(events)
		for kind, items in (("t", tasks_detail + recent_done_tasks), ("q", questions_detail + other_questions)):
			for item in items:
				item.setdefault("project_id", owners.get((kind, str(item["id"])), "home"))
	inbox_posts, inbox_cur = shared.M.read_inbox() if hasattr(shared.M, "read_inbox") else ([], 0)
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
			"inbox_unread": max(0, len(inbox_posts) - int(inbox_cur or 0)),
		},
		"procs": procs,
		"open_tasks": open_tasks,
		"tasks_detail": tasks_detail,
		"recent_done_tasks": recent_done_tasks,
		"open_questions": open_questions,
		"questions_detail": questions_detail,
		"other_questions": other_questions,
		"file_locks": _live_file_locks(),
		"task_loop": _task_loop_status(lock, master_state),
		"_lock": lock, "_agents": active_agents, "_inbox": (inbox_posts, inbox_cur), "_stats_rows": stats_rows, "_stats_sig": stats_sig,
	}


def _live_file_locks():
	"""Filter expired claims in memory without pruning the shared registry on GET."""
	if not hasattr(shared.M, "read_file_locks"):
		return {}
	locks = shared.M.read_file_locks(prune=False)
	dead = {pid for pid in {v.get("pid") for v in locks.values()} if pid and shared.M.owner_state({"pid": pid}) == "dead"}
	return {k: v for k, v in locks.items() if v.get("pid") not in dead}


def _task_loop_status(lock, master_state):
	"""Show the configured project cap and current start or wait hints without running the watchdog."""
	if ("task-loop" not in getattr(shared.TP, "_smk_progress_commands", ("task-loop",))
	        or not all(hasattr(shared.TP, attr) for attr in ("WAITING_PREFIX", "_loop_settings", "_loop_snapshot", "_short_error"))):
		if any(r.get("name") == "task_progress" and r.get("state") == "disabled" for r in getattr(shared.M, "load_plugins", list)()):
			return dict(max_parallel=0, label="no limit", reason="task loop disabled", hints=[])
		return None
	limit = shared.TP._loop_settings(shared.M.CONFIG)["max_parallel"]
	status = {"max_parallel": limit, "label": str(limit) if limit else "no limit", "reason": None, "hints": []}
	if isinstance(shared.M.CONFIG.get("task_loop"), dict) and "recurring" in shared.M.CONFIG["task_loop"]:	# only when configured
		try:
			status["recurring"] = [dict(r, next_text=("now" if r["next"] is not None and r["next"] <= time.time() else
			                       timefmt.format_local(r["next"], "%Y-%m-%d %H:%M") if r["next"] else ""))
			                       for r in shared.submod("recurring_nudges").describe()]
		except Exception:
			pass
	if master_state == "alive" and lock.get("provider"):
		api = SimpleNamespace(project_dir=shared.M.REPO, state_dir=shared.M.STATE,
		                      state_path=lambda name: os.path.join(shared.M.STATE, "plugins", "task_progress", name))
		try:
			reason, lines = shared.TP._loop_snapshot(api, shared.M, lock, watchdog=False)
			status["warnings"] = [line for line in lines if line.startswith(getattr(shared.TP, "WARNING_PREFIX", "task loop warning: "))]
			status.update(reason=reason, hints=[line for line in lines if line.startswith(shared.TP.WAITING_PREFIX)
			                                    or line.startswith("task loop: ") and " now IN PARALLEL " in line])
		except Exception as ex:
			status["reason"] = "start check failed (%s)" % shared.TP._short_error(ex)
	return status
