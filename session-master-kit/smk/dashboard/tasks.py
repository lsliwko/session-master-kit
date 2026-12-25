"""Task rows of the snapshot (open, finished) and their links to questions."""
import hashlib
import json
import re
import time

from smk.base import task_waits
from smk.dashboard import actions_core
from smk.dashboard import questions
from smk.dashboard import shared
from smk.dashboard import task_tokens


_INCOMPLETE = set()	# parts of the task list that the latest build could not complete
_LOGGED = set()	# (part, fault) already written to the log


def list_incomplete():
	"""Tell whether a part of the task list could not be built."""
	return bool(_INCOMPLETE)


def _note(part, error):
	# Record whether PART of the task list was built whole (ERROR None); each fault is logged once.
	"""Record whether this part of the task list was built whole; log each fault once."""
	if error is None:
		_INCOMPLETE.discard(part)
		return
	_INCOMPLETE.add(part)
	if (part, repr(error)) not in _LOGGED:
		_LOGGED.add((part, repr(error)))
		from smk.dashboard import api_core	# not at the top: api_core reaches this module
		api_core.internal_error("task list (%s)" % part, error)


def _collect_tasks_detail(task_usage=None, dependencies=None, workers=(), progress=None, prio_overrides=None, model_overrides=None,
                          *, current=None, block=None, active_waits=None):
	"""Merge open tasks from ledger/open-tasks.md with live progress, status, ETA, and history from the project ledger."""
	progress_by_id, history_by_id = progress or task_tokens._load_task_progress_db()
	if prio_overrides is None:
		prio_overrides = actions_core._load_task_priority_overrides()
	if model_overrides is None:
		model_overrides = actions_core._load_task_model_overrides()
	imp_rank_map = {"low": 1, "medium": 2, "high": 3, "critical": 4}
	usage_by_id = task_usage if isinstance(task_usage, dict) else {}
	worker_starts = {}
	worker_models = {}
	worker_devices = {}
	running_tasks = set()
	now = time.time()
	for worker in workers:
		start = shared.ledger.epoch(worker.get("added"))
		model = worker.get("observed_model") or worker.get("requested_model") or worker.get("brief_model")
		for task in shared.ledger.task_ids(worker.get("tasks")):
			worker_devices.setdefault(task, set()).update(worker.get("devices", []))
			running_tasks.add(task)
			if start:
				worker_starts.setdefault(task, []).append(start)
			if model and model != "?" and model not in worker_models.setdefault(task, []):
				worker_models[task].append(model)

	open_tasks = []
	tasks_detail = []
	block_reasons = {}
	failed = None
	try:
		active_waits = {} if active_waits is None else active_waits
		dependencies = {} if dependencies is None else dependencies
		ledger = shared.ledger
		if current is None:
			_, opn_t, _ = ledger.t_load(active_waits, dependencies)
			editable = ledger.editable_task_ids()
		else:
			opn_t, editable = [block], current.editable
		bookmarks = ledger.task_bookmarks(ledger.ledger_events(False) if current is None else current.events)
		for block in sorted(opn_t, key=ledger.t_num):
			first = block.splitlines()[0] if block else ""
			open_tasks.append(first.replace("### ", "", 1))
			tid = ledger.t_num(block)
			title = ledger.q_title(block)
			ledger_status = ledger.q_field(block, "Status")
			fields, field_order = questions._parse_md_fields(block)
			view = progress_by_id.get(tid)
			if view is None:
				ls_low = (ledger_status or "").lower()
				inferred = "idle" if tid in active_waits else "in_progress" if ls_low.startswith(("doing", "in_progress", "in progress")) else (
					"blocked" if ls_low.startswith(("blocked", "waiting", "paused", "hold")) else "idle"
				)
				ov_imp = prio_overrides.get(str(tid), "medium")
				if ov_imp not in imp_rank_map:
					ov_imp = "medium"
				view = {
					"task_id": tid,
					"state": inferred,
					"importance": ov_imp,
					"importance_rank": imp_rank_map[ov_imp],
					"progress_pct": 0,
					"progress_source": "none",
					"est_seconds": None,
					"initial_est_seconds": None,
					"elapsed_seconds": 0,
					"remaining_seconds": None,
					"eta_epoch": None,
					"eta_iso": None,
					"eta_display": "no estimate",
					"overdue": False,
					"updated_at": None,
					"updated_by": "",
					"note": "",
				}
			item = dict(view)
			starts = worker_starts.get(tid, [])
			usage = usage_by_id.get(tid) or {}
			resumed = usage.get("resumed_at")
			# Older progress rows can still carry the block created by a paused status.
			if (resumed and not item.get("origin") and item["state"] in ("blocked", "idle") and (ledger_status or "").lower().startswith("open")
					and (item.get("note") or "").lower().startswith("paused") and (item.get("updated_at") or 0) <= resumed):
				starts = [s for s in starts if s >= resumed]
				item.update(state="in_progress" if starts else "idle", note="", eta_display="—" if starts else "not started")
				if starts:
					item["elapsed_seconds"] += max(0, int(now - min(starts)))
			if not ledger.is_held(block) and (ledger_status or "").lower().startswith(("blocked", "waiting", "hold", "on hold", "on_hold")):
				item.update(state="blocked", note=ledger_status)
			elif item["state"] == "idle" and (starts or item.get("origin") != "loop" and (ledger_status or "").lower().startswith(("doing", "working", "started", "active", "in_progress", "in progress"))):
				item["state"] = "in_progress"
			if ledger.is_held(block):
				item["state"] = "prerelease" if ledger.is_prerelease(block) else "postrelease" if ledger.is_postrelease(block) else "blocked" if ledger.wait_reason(block) else "paused"
				item["paused"] = True
				paused_at = usage.get("paused_at")
				if (item["state"] == "paused" and view.get("state") in ("in_progress", "review")
						and (usage.get("worked_after_pause") or (paused_at is not None and max(starts, default=0) > paused_at))):
					item["state"] = view["state"]
				if item["state"] == "prerelease":	# finished work, also without a progress report
					item.update(progress_pct=100, progress_source="ledger")
			item["id"] = tid
			item["bookmarked"], item["can_bookmark"] = tid in bookmarks, True
			item["editable"] = tid in editable and view.get("state") == "idle" and not starts
			item["title"] = title
			item["ledger_status"] = ledger_status
			item["waits_for"] = ledger.wait_reason(block)	# "waits for Q416, T271: NOTE" while t-block holds the task
			item["task"] = fields.get("Task", "")
			item["extra_instructions"] = fields.get("Extra instructions", "")
			item["project"] = fields.get("Project") or (None if ledger.project_names() else ledger.PROJECT_UNDECIDED)
			item["added"] = fields.get("Added", "")
			item["source"] = fields.get("Source", "")
			item["ledger"] = fields.get("Ledger", "")
			item["only_provider"] = fields.get("Only provider", "").strip().lower()
			item["only_provider_blocked"] = ""
			if item["only_provider"]:	# BLOCKED is derived: the provider cannot be used now; a state the user set stays
				reason_key = (item["only_provider"], ledger.ledger_category(item["ledger"]))	# a reserve may pass work of some kinds
				if reason_key not in block_reasons:
					block_reasons[reason_key] = ledger.task_block_reason(item["only_provider"], tid, reason_key[1])
				item["only_provider_blocked"] = block_reasons[reason_key]
				if item["only_provider_blocked"] and item["state"] in ("idle", "in_progress"):
					item["state"] = "blocked"
					item["blocked_by_provider"] = True	# waits for the provider only, not for the user
			item.update(ledger.task_block_info(active_waits.get(tid), item.get("blocked_by_provider")))
			# Derive blockers on every read. A manual hold can outlast a tracked dependency.
			item["blockers"] = []
			if item["blocked_by"]:
				item["blockers"].append(task_waits.dependency(tid, item["blocked_by"], item["waits_for"]))
				if view.get("state") == "blocked" and view.get("origin") != "ledger":
					item["blockers"].append(task_waits.manual(view.get("note")))
			if item["state"] == "blocked" and not item["block_kind"]:
				hold = task_waits.manual(item.get("note"))
				item["block_reason"] = hold["reason"]
				item["blockers"].append(hold)
			if item["state"] == "blocked" and item["only_provider_blocked"]:
				item["blockers"].append(task_waits.provider(item["only_provider"], item["only_provider_blocked"]))
			wait = dependencies.get(tid, {})
			item["after"] = ", ".join(wait.get("on", []))
			item["dependencies"] = [{"ref": ref, "state": "open" if ref in wait["remaining"] else "closed"}
			                        for ref in wait.get("on", ())]
			item["ready"] = bool(item["dependencies"] and not wait["remaining"] and item["state"] == "idle" and tid not in running_tasks)
			item["untracked_block"] = bool(item["state"] == "blocked" and not item["block_kind"] and not item["dependencies"]
			                               and tid not in running_tasks)
			item["waiting_questions"] = wait.get("questions", [])
			item["answered_questions"] = wait.get("answered", [])
			category = re.search(r"(?:^|; )category ([^;]+)", item["ledger"])
			item["category"] = category.group(1) if category else ""
			item["topic"] = fields.get("Topic", "")
			item["fields"] = [{"key": k, "value": fields[k]} for k in field_order]
			item["history"] = history_by_id.get(tid, [])
			item["excerpt"] = task_tokens._task_excerpt(item)
			task_tokens._apply_task_usage(item, usage_by_id.get(tid))
			if item["state"] == "review" and item.get("agent_elapsed_s"):
				item["elapsed_seconds"] = max(item["elapsed_seconds"], item["agent_elapsed_s"])
			item["running_models"] = worker_models.get(tid, [])
			item["devices"] = sorted(worker_devices.get(tid, ()))
			task_tokens._apply_started_progress(item, min(starts) if starts else None, current.durations if current else None)
			ov_pm = model_overrides.get(str(tid)) or {}
			item["override_provider"] = str(ov_pm.get("provider") or "")
			item["override_model"] = str(ov_pm.get("model") or "")
			# Detect a concurrent edit while a modal has paused auto-refresh.
			item["edit_version"] = hashlib.sha256(json.dumps([block, item["importance"], None if item.get("est_source") == "similar" else item["est_seconds"],
			                                               item["override_provider"], item["override_model"]]).encode()).hexdigest()
			tasks_detail.append(item)
		# Order open tasks by importance descending (critical > high > medium > low), then task id ascending
		# Paused tasks come after the active ones.
		tasks_detail.sort(key=lambda t: (bool(t.get("paused")), -int(t.get("importance_rank") or 2), int(t.get("id") or 0)))
	except OSError:	# an unreadable ledger is a failed panel, not an empty one
		raise
	except Exception as ex:
		if current is not None:
			raise
		failed = ex
	if current is None:
		_note("open tasks", failed)
	return open_tasks, tasks_detail


def _collect_recent_done_tasks(limit=50, task_usage=None, progress=None, only=None, model_overrides=None, *, current=None, block=None):
	"""Collect recently completed tasks with progress/timing metadata so the dashboard stays informative when open_tasks == 0.
	With ONLY (a task number) collect just that completed task, however old, and let read errors propagate so a failure is not taken for absence."""
	progress_by_id, history_by_id = progress or task_tokens._load_task_progress_db()
	if model_overrides is None:
		model_overrides = actions_core._load_task_model_overrides()
	usage_by_id = task_usage if isinstance(task_usage, dict) else {}
	done_events = {}
	ledger = shared.ledger
	bookmarks, archived = set(), {}
	failed = None
	try:
		events = ledger.ledger_events(False) if current is None else current.events
		bookmarks = ledger.task_bookmarks(events)
		# Bookmarked tasks stay reachable after the archive; a removed bookmark can be set again from the open dialog.
		wanted = bookmarks if only is None else {only} if ledger.bookmarked_before(only) else set()
		if wanted:
			archived = ledger.archived_tasks(wanted)
			events = events + ledger.archived_task_events(set(archived))
		for ev in events:
			if ev.get("kind") == "t" and ev.get("event") == "done": done_events[str(ev.get("id"))] = ev
	except OSError:
		raise
	except Exception as ex:
		if only is not None:
			raise
		failed = ex
	done_detail = []
	try:
		done_t = shared.ledger.t_load()[2] if current is None else [block]
		if only is not None:
			picked = [b for b in done_t if shared.ledger.t_num(b) == only][-1:] or list(archived.values())
		else:
			picked = list(reversed(done_t[-limit:]))
			recent = len(picked)
			older = [b for b in done_t[:-limit] if shared.ledger.t_num(b) in bookmarks]
			picked += sorted(older + [b for n, b in archived.items() if n in bookmarks], key=shared.ledger.t_num, reverse=True)
		for i, block in enumerate(picked):
			tid = shared.ledger.t_num(block)
			title = shared.ledger.q_title(block)
			ledger_status = shared.ledger.q_field(block, "Status")
			fields, field_order = questions._parse_md_fields(block)
			view = progress_by_id.get(tid) or {
				"task_id": tid, "state": "done", "importance": "medium", "importance_rank": 2,
				"progress_pct": 100, "progress_source": "ledger", "est_seconds": None,
				"initial_est_seconds": None, "elapsed_seconds": 0, "remaining_seconds": 0,
				"eta_epoch": None, "eta_iso": None, "eta_display": "done", "overdue": False,
				"updated_at": None, "updated_by": "ledger", "note": fields.get("Result", ""),
			}
			item = dict(view)
			item.update(state="done", progress_pct=100, progress_source="ledger", overdue=False, remaining_seconds=0, eta_display="done")
			item.update(block_kind="", blocking_questions=[], blocked_by=[], after="", waiting_questions=[], answered_questions=[])
			item["excerpt"] = task_tokens._task_excerpt(item, done_events.get(str(tid), {}).get("text") or fields.get("Result", ""))
			if fields.get("Result") and len(fields["Result"]) > len(item.get("note") or ""):
				item["note"] = fields["Result"]
			item["id"] = tid
			item["bookmarked"], item["can_bookmark"] = tid in bookmarks, True
			if only is None and i >= recent:
				item["beyond_recent"] = True	# listed only with "Bookmarks only"
			if tid in archived:
				item["archived"] = True
			done_ev = done_events.get(str(tid), {})
			for key in ("models", "complexity", "quality", "confidence", "confidence_note"):
				if key in done_ev: item[key] = done_ev[key]
			item["title"] = title
			item["ledger_status"] = ledger_status
			item["task"] = fields.get("Task", "")
			item["extra_instructions"] = fields.get("Extra instructions", "")
			item["project"] = fields.get("Project") or (None if shared.ledger.project_names() else shared.ledger.PROJECT_UNDECIDED)
			item["added"] = fields.get("Added", "")
			item["source"] = fields.get("Source", "")
			item["ledger"] = fields.get("Ledger", "")
			item["only_provider"] = fields.get("Only provider", "").strip().lower()
			item["fields"] = [{"key": k, "value": fields[k]} for k in field_order]
			item["history"] = history_by_id.get(tid, [])
			task_tokens._apply_task_usage(item, usage_by_id.get(tid))
			ov_pm = model_overrides.get(str(tid)) or {}
			item["override_provider"] = str(ov_pm.get("provider") or "")
			item["override_model"] = str(ov_pm.get("model") or "")
			done_detail.append(item)
	except OSError:
		raise
	except Exception as ex:
		if only is not None:
			raise
		failed = ex
	if only is None:
		_note("completed tasks", failed)
	return done_detail
