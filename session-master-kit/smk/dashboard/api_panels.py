"""Dashboard REST API v2: the panels (data of one block of the page)."""
import html
import importlib
import os
import re
import time
from urllib.parse import parse_qs, unquote

from smk.base import timefmt
from smk.dashboard import api_core
from smk.dashboard import hook_notice
from smk.dashboard import questions
from smk.dashboard import question_search
from smk.dashboard import render
from smk.dashboard import shared
from smk.dashboard import tasks as task_list


def _session_optimization(fence, master=None):
	"""Read advice only for a live, addressable claim matching the request or panel snapshot."""
	if master is not None and not master.get("alive"):
		return None, None
	lock = shared.M.read_lock() or {}
	if (type(lock.get("fence_token")) is not int or lock["fence_token"] <= 0 or lock["fence_token"] != fence
	        or not lock.get("name") or not lock.get("pid") or lock.get("lstart") in (None, "", "0")):
		return None, None
	if master is not None and any(lock.get(k) != master.get(k) for k in ("provider", "pid")):
		return None, None
	provider = shared.P.get_provider(lock.get("provider"))
	if not provider or shared.M.owner_state(lock) != "alive":
		return None, None
	return lock, provider.applySessionOptimizations(shared.M.PROJECT, lock)


def _panel_context(snap, _args):
	"""Context window gauge, master lock and live sub-agents; an agent's `tasks` are {id, title} (title empty when the task is not open)."""
	ctx = dict(snap.get("context") or {})
	titles = {str(t.get("id")): t.get("title") or "" for t in snap.get("tasks_detail") or []}
	ctx["subagents"] = [dict(a, tasks=[{"id": n, "title": titles.get(str(n), "")} for n in a.get("tasks") or []]) for a in ctx.get("subagents") or []]
	master = snap.get("master") or {}
	lock, advice = _session_optimization(master.get("fence_token"), master)
	ctx["session_optimization"] = {"warning": advice["warning"], "fence_token": lock["fence_token"]} if advice else None
	ctx["hook_warnings"] = hook_notice.warnings(master)
	return {"master": master, "context": ctx}


def _panel_efficiency(snap, _args):
	"""Totals, cache efficiency and usage windows."""
	return {"totals": snap.get("totals") or {}, "usage_windows": snap.get("usage_windows") or {}}


def _models_view(pc):
	"""(model names, note) of a provider, from the provider availability text (built-in tier maps included)."""
	text = render._render_provider_model_availability(pc)
	tag = r"<span class='gs-model-tag'>(.*?)</span>"
	models = [html.unescape(m) for m in re.findall(tag, text)]
	words = [w for w in re.sub(r"<[^>]+>", " ", re.sub(tag, " ", text)).split() if w != "·"]
	return models, html.unescape(" ".join(words))


def _quota_view(q):
	"""Display form of a provider quota: used and left percent, bar colour, short label and detail parts."""
	q = q or {}
	fmt_k, status, rem = render._fmt_k, q.get("status") or "unknown", q.get("remaining_pct")
	if status == "login_required":
		return {"known": False, "used_pct": None, "left_pct": None, "color": "danger", "label": "Login required",
		        "details": [q["detail"]], "show_details": True}
	u24, u7 = int(q.get("used_24h_tokens") or 0), int(q.get("used_7d_tokens") or 0)
	usd24, usd7 = float(q.get("used_24h_usd") or 0.0), float(q.get("used_7d_usd") or 0.0)
	windows = q.get("windows") or []
	units = [w["detail"] for w in windows if w.get("detail")]
	metadata = ["%s: %s" % (label, q[key]) for key, label in (("plan", "Plan"), ("resets_at", "Resets")) if q.get(key)]
	if q.get("extra_detail"):
		metadata.append(q["extra_detail"])
	show_details = bool(units or q.get("store_usage") or q.get("extra_detail"))
	if rem is None:
		details = ["24h: %s (%s)" % (fmt_k(u24), shared.P.usd_text(usd24, q.get("used_24h_unpriced"))),
		           "7d: %s (%s)" % (fmt_k(u7), shared.P.usd_text(usd7, q.get("used_7d_unpriced")))]
		if "used_7d_tokens" in q and q["used_7d_tokens"] is None:	# usage unreadable: unknown, not zero
			details = ["Local usage unknown"]
		if not q.get("unknown_label") and q.get("source") in (None, "", "none", "local-stats"):
			details.append("No local quota source (plan limit unknown)")
		if q.get("recovered_note"):
			details.append(str(q["recovered_note"]))
		limited = status == "exhausted"
		if limited and q.get("detail"):
			details.append(q["detail"])
		return {"known": False, "used_pct": None, "left_pct": None, "color": "danger" if limited else "secondary",
		        "label": q.get("unknown_label") or ("7d: " + fmt_k(u7) if u7 > 0 else "Budget set · usage unknown" if q.get("budget_unmeasured") else "no limit set"),
		        "details": details + metadata + units, "show_details": show_details}
	used = round(max(0.0, min(100.0, 100.0 - float(rem))), 1)
	label = "%.0f%% used · %.0f%% left" % (used, float(rem))
	if status in ("exhausted", "low"):
		label = status.upper() + " · " + label
	details = []
	if units:
		details.extend(units)
	elif len(windows) > 1:
		details.append(" / ".join("%s: %.0f%% used" % (w.get("window") or "", float(w.get("used_pct") or 0)) for w in windows))
	elif q.get("window"):
		details.append("Window: " + str(q["window"]))
	details.extend(metadata)
	if u7 > 0:
		details.append("7d: %s (%s)" % (fmt_k(u7), shared.P.usd_text(usd7, q.get("used_7d_unpriced"))))
	if q.get("source"):
		details.append(str(q["source"]))
	color = "danger" if status == "exhausted" else ("warning" if status == "low" else "success")
	return {"known": True, "used_pct": used, "left_pct": round(float(rem), 1), "color": color, "label": label,
	        "details": details, "show_details": show_details}


def _provider_master_model_warning(snap):
	"""Return (provider, warning) for the verified master of the current Providers panel refresh."""
	master = snap.get("master") or {}
	if not master.get("alive"):
		return None, None
	lock = shared.M.read_lock() or {}
	if any(lock.get(key) != master.get(key) for key in ("provider", "pid", "fence_token")):
		return None, None
	warning = shared.submod("maintenance").current_master_model_warning(lock, shared.M.load_config())
	return lock.get("provider"), warning


def _panel_providers(snap, _args):
	"""Provider rows in registration order (settings, quota and model views), shared settings and usage per provider."""
	settings = dict(snap.get("general_settings") or {})
	catalog = {pc.get("id"): pc for pc in settings.pop("providers_catalog", None) or []}
	provider, warning = _provider_master_model_warning(snap)
	rows = []
	for item in api_core._provider_list():
		pc = dict(catalog.get(item["id"]) or {}, **item)
		pc["models"], pc["models_note"] = _models_view(pc)
		pc["quota_view"] = _quota_view(pc.get("quota"))
		pc.setdefault("enabled", False)
		if warning and item["id"] == provider:
			pc["master_model_warning"] = warning
		rows.append(pc)
	return {"settings": settings, "providers": rows,
	        "by_provider": snap.get("by_provider") or {}, "usage_windows": snap.get("usage_windows") or {}}


def _panel_task_groups(snap, _args):
	"""Token use per task group."""
	return {"rows": snap.get("tokens_by_task_group") or [], "totals": snap.get("token_totals") or {}}


def _panel_agents(snap, _args):
	"""Token use per agent plus the totals over each window."""
	return {"rows": snap.get("tokens_by_agent") or [], "over_window": snap.get("tokens_by_agent_over_window") or {}}


def _panel_refusals(_snap, _args):
	"""Show locally recorded command and tool refusals by agent."""
	return {"groups": shared.submod("run_history").refusal_groups(shared.PC.state_files(), shared.M.STATE, _snap.get("_project_id"))}


def _panel_test_timings(_snap, _args):
	"""Show test pack results and CI job durations from the local history."""
	return {"rows": shared.submod("run_history").timings(shared.PC.state_files(), shared.M.STATE, _snap.get("_project_id"))}


def _panel_activities(snap, _args):
	"""Activity weights per model ("all" = every model) and range (24h, 7d, 30d, all) as [{name, weight}]."""
	ranges = snap.get("activity_ranges") or {"": {"all": snap.get("by_activity") or []}}
	data = {}
	for model, by_range in ranges.items():
		data[model or "all"] = {rng: [{"name": n, "weight": w} for n, w in rows or []] for rng, rows in (by_range or {}).items()}
	return {"models": ["all"] + sorted(m for m in data if m != "all"), "ranges": ["24h", "7d", "30d", "all"], "data": data}


def _task_models(t):
	"""Model chips of a task: contributing models, or the completing model with its tier ([top], [light], ...)."""
	running = [{"label": model, "strong": False, "title": "Running agent"} for model in t.get("running_models", [])]
	if not t.get("completed_by") and t.get("models"):
		return running + [{"label": (str(m.get("provider")) + ":" if m.get("provider") else "") + str(m.get("model") or ""), "strong": False, "title": ""}
		        for m in t["models"]]
	model = str(t.get("completed_model") or "").strip()
	if not model:
		return running
	named = [m for m in (t.get("tokens_models") or {}) if m and m != "?"]
	tier, by_agent = str(t.get("completed_tier") or ""), t.get("completed_by") == "agent"
	label = (f"{model} +{len(named) - 1}" if len(named) > 1 else model) + (f" [{tier}]" if tier else "") + ("" if by_agent else " (master)")
	title = [f"Model: {model}", "completed by sub-agent" if by_agent else "master (no linked sub-agent)"]
	if tier:
		title.append("tier: " + tier)
	if t.get("completed_provider"):
		title.append("provider: " + str(t["completed_provider"]))
	return [m for m in running if m["label"] != model] + [{"label": label, "strong": tier in ("top", "deep"), "title": " · ".join(title)}]


def _configured_name():
	"""Read the optional display name when the dashboard has a project configuration."""
	config = shared.M.CONFIG
	return shared.P.configured_project_name(config) if "project_name" in config else None


def _repo_name():
	"""Home display name or "Unassigned" when the home is unknown."""
	try:
		return _configured_name() or os.path.basename(os.path.realpath(shared.M.PROJECT)) or "Unassigned"
	except (AttributeError, TypeError):
		return "Unassigned"


def _row_project(row):
	"""Format the home ID for display while preserving the stored label on the row."""
	key = row.get("project_id")
	label = row.get("project")
	name = _configured_name()
	try:
		listed = shared.ledger.project_names()
	except AttributeError:
		listed = None
	if label and label != "(master decides)" and listed:
		return label
	if name and (key == "home" or (not key and label == os.path.basename(shared.M.PROJECT))):
		return name
	return key or label or _repo_name()


def _task_view(t, *, estimate_hint=True):
	"""Display parts of a task card: progress (percent, text, source, colour), detail parts, model chips and token chip."""
	fmt_dur, fmt_k = render._fmt_dur, render._fmt_k
	state, source = t.get("state") or "idle", t.get("progress_source") or "none"
	try:
		pct = max(0, min(100, int(t.get("progress_pct") or 0)))
	except (TypeError, ValueError):
		pct = 0
	overdue, rem, est, init_est = bool(t.get("overdue")), t.get("remaining_seconds"), t.get("est_seconds"), t.get("initial_est_seconds")
	similar = source == "similar"
	color = ("danger" if overdue or state == "failed" else "warning" if state in ("blocked", "paused", "postrelease") else "purple" if state == "review"
	         else "success" if state in ("done", "prerelease") else "blue" if state == "in_progress" else "secondary")
	est_txt = ("~" + fmt_dur(est) + " from similar tasks") if similar else fmt_dur(est) if est is not None else "no est"
	if init_est is not None and est is not None and init_est != est:
		est_txt += f" (was {fmt_dur(init_est)})"
	parts = [_row_project(t), "Est " + est_txt]
	if t.get("snooze_until"):
		parts.append("Stalls snoozed until " + timefmt.format_local(t["snooze_until"], "%Y-%m-%d %H:%M:%S"))
	if t.get("paused") and state in ("in_progress", "review"):
		parts.append("Paused in ledger")
	if estimate_hint and est and not similar and state not in ("done", "failed", "review"):
		try:
			hint = shared.reporting.estimate_hint(t.get("category"), est)
		except Exception:
			hint = None
		if hint:
			parts.append(hint[1].replace("expected ", "Expected ~", 1))
	if state in ("paused", "prerelease", "postrelease", "idle"):
		parts.append({"paused": "Paused", "prerelease": "Done (pre-release)", "postrelease": "Paused (post-release)", "idle": "Not started"}[state])
	elif state == "done":
		parts.append("Actual " + fmt_dur(t.get("elapsed_seconds") or 0))
	else:
		parts.append("Elapsed " + fmt_dur(t.get("elapsed_seconds") or 0))
		if t.get("over_estimate") and state != "review":
			parts.append("Over the estimate")
		if similar:
			pass
		elif state != "review" and overdue and rem is not None:
			parts.append("Overdue +" + fmt_dur(abs(rem)))
		elif state != "review" and rem is not None:
			parts.append("Rem " + fmt_dur(rem))
		if state != "review" and not similar and t.get("eta_display") and t["eta_display"] != "—":
			parts.append("ETA " + str(t["eta_display"]))
	if t.get("agent_elapsed_s"):
		active = t.get("agent_active_s")
		parts.append("Agent elapsed " + fmt_dur(t["agent_elapsed_s"]) + " · active " + (fmt_dur(active) if active is not None else "n/a"))
	if t.get("extra_instructions"):
		parts.append("Extra instructions added")
	if t.get("updated_by"):
		parts.append("by " + str(t["updated_by"]))
	tokens = None
	total = int(t.get("tokens_total") or 0)
	if total > 0:
		src, usd = str(t.get("tokens_source") or "none"), float(t.get("tokens_est_usd") or 0.0)
		label = ("~" if src in ("session", "session-share") else "") + fmt_k(total) + (" fresh tok" if src == "run" else " tok") + (" (~%s)" % shared.P.usd_text(usd, t.get("tokens_unpriced")) if usd >= 0.005 or t.get("tokens_unpriced") else "")
		if src == "session-share":
			label += " (1/%d sess)" % int(t.get("tokens_session_tasks") or 0)
		elif src == "session":
			label += " (sess)"
		elif src == "mixed":
			label += " (mixed)"
		runs = t.get("tokens_runs")
		runs = len(runs) if isinstance(runs, (list, tuple)) else runs if isinstance(runs, int) and not isinstance(runs, bool) else None
		if src == "run":	# measured fresh usage of linked runs: not a total with cache, not a ledger record
			title = "Fresh tokens measured from %s linked run(s), cache not included · source: run" % (runs if runs is not None else "the")
		elif src == "mixed":
			title = "Ledger %s + measured fresh %s tokens · source: mixed" % (format(int(t.get("tokens_ledger") or 0), ","), format(int(t.get("tokens_measured") or 0), ","))
		elif src == "ledger":
			title = "Recorded in the ledger: %s tokens · source: ledger" % format(total, ",")
		else:
			title = "Total: %s tokens · source: %s" % (format(total, ","), src)
		tokens = {"label": label, "title": title}
	elif t.get("tokens_known") is False:	# new servers say "no usage evidence" explicitly; older ones omit the field
		tokens = {"label": "tokens n/a", "title": "No usage record is linked to this task"}
	chips = ([f"Q: {t['quality']}/5"] if t.get("quality") is not None else []) + \
		([str(t["complexity"]).replace("_", " ")] if t.get("complexity") else [])
	return {"progress": {"pct": pct, "text": "—" if not pct and not t.get("started") else f"{pct}%", "color": color,
	                     "source": {"explicit": "reported", "time": "estimate-derived", "similar": "similar"}.get(source, ""),
	                     "over": bool(t.get("over_estimate"))},
	        "parts": parts, "models": _task_models(t), "tokens": tokens, "chips": chips}


def _done_epochs(events=None):
	"""{task id: epoch of its last "done" ledger event}; imported events without a timestamp are left out."""
	try:
		led = shared.ledger
		return {int(ev["id"]): t for ev in (led.ledger_events(False) if events is None else events) if ev.get("kind") == "t" and ev.get("event") == "done"
		        and not ev.get("imported") and (t := led.epoch(ev.get("ts"))) is not None}
	except Exception:
		return {}


def _task_times(t, done_at):
	"""Project, started, completed and total-time texts of a task. Only recorded times are shown: the first in-progress entry of the
	progress history (when the history is complete), the ledger "done" time (else its date), the recorded elapsed time (else
	completed minus started); a task without a recorded start shows its added date, labelled, or a dash."""
	fmt_dur, fmt = render._fmt_dur, lambda e: timefmt.format_local(e, "%Y-%m-%d %H:%M")
	hist = t.get("history") or []
	begun = [h["time"] for h in hist if h.get("state") in ("in_progress", "review") and h.get("time")] if len(hist) < 20 else []
	started = begun[-1] if begun else None
	added = str(t.get("added") or "")
	end = done_at.get(int(t.get("id") or 0)) if t.get("state") == "done" else None
	day = re.match(r"done (\d{4}-\d\d-\d\d)", str(t.get("ledger_status") or "")) if t.get("state") == "done" else None
	completed = fmt(end) if end is not None else (day.group(1) + " (date only)" if day else "—")
	total = "—"
	if (t.get("elapsed_seconds") or 0) > 0:
		total = fmt_dur(t["elapsed_seconds"])
	elif started and end is not None:
		begin = timefmt.parse_local(started, "%Y-%m-%d %H:%M")
		if begin is not None:
			total = fmt_dur(max(0, end - begin))
	return {"project": _row_project(t), "started": started or (("Added " + added + " (no recorded start)") if added else "—"),
	        "started_recorded": bool(started), "completed": completed, "total": total}


def _task_actions(t):
	"""Actions the open task T allows now; a task whose only allowed provider cannot be used has no start."""
	state = t.get("state")
	if t.get("paused") and state in ("in_progress", "review"):
		state = "paused"
	acts = api_core.TASK_STATE_ACTIONS.get("waiting" if t.get("waits_for") else state, api_core.TASK_DEFAULT_ACTIONS)
	if t.get("state") != "prerelease":
		acts += ("block-on-question",)
	return [a for a in acts if not (a == "start" and t.get("only_provider_blocked"))]


def _outstanding_work(t):
	"""Short texts for work still open on task T: open or awaited questions, live workers, a ledger pause or wait. Missing verification is not listed."""
	linked = {q["id"]: q.get("state") for q in t.get("linked_questions") or [] if isinstance(q, dict) and isinstance(q.get("id"), int)}
	open_q = {i for i, state in linked.items() if state == "open"}
	open_q.update(q for q in t.get("waiting_questions") or [] if isinstance(q, int) and linked.get(q, "open") == "open")	# a known non-open state wins over a stale waiting entry
	found = ["open question Q%s" % q for q in sorted(open_q)]
	workers = [str(w.get("agent") or "worker") for w in t.get("live_workers") or [] if isinstance(w, dict)]
	if workers:
		found.append("worker still registered (%s)" % ", ".join(workers))
	if t.get("paused"):
		found.append("paused in ledger")
	if t.get("waits_for"):
		found.append("waits for %s" % t["waits_for"])
	return found


def _task_list_item(item, done_at=None):
	"""A task without its long fields (history, field table, full text), with its display parts under "view" and times under "times"."""
	return dict({k: v for k, v in item.items() if k not in api_core.TASK_LIST_OMIT}, view=_task_view(item), times=_task_times(item, done_at or {}))


def _done_times(rows):
	"""Completion times by task number, those of the archived tasks among ROWS included."""
	archived = {t["id"] for t in rows if t.get("archived")}
	return {**_done_epochs(), **(_done_epochs(shared.ledger.archived_task_events(archived)) if archived else {})}


def _joint_review():
	"""{task: {"batch", "state", "start"}} from the batch list of the joint reviews; {} without the batch module or its file."""
	try:
		return importlib.import_module("smk.upkeep.batch").task_states()
	except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError):
		return {}


def _panel_tasks(snap, _args):
	"""Open tasks and recently completed tasks (list form) plus the projects they belong to."""
	done_at = _done_times(snap.get("recent_done_tasks") or [])
	open_ = [dict(_task_list_item(t, done_at), actions=_task_actions(t), outstanding=_outstanding_work(t) if t.get("state") == "review" else [])
	         for t in snap.get("tasks_detail") or []]
	done = [_task_list_item(t, done_at) for t in snap.get("recent_done_tasks") or []]
	projects = sorted({t.get("project") for t in open_ + done if t.get("project")})
	panel = {"open": open_, "recent_done": done, "projects": projects,
	         "in_review": sum(t.get("state") == "review" for t in open_)}
	panel["ready_to_merge"] = sum(t.get("state") == "review" and not t["outstanding"] for t in open_)	# review rows with no open question, worker, pause or wait
	joint = _joint_review()
	if joint:
		panel["joint_review"] = joint
	if task_list.list_incomplete():
		panel["incomplete"] = True
	if "verification" in snap:
		panel["verification"] = snap["verification"]
	if snap.get("task_loop") is not None:
		panel["task_loop"] = snap["task_loop"]
	return panel


def _panel_questions(snap, _args):
	"""Question list with a panel-only preview and the current answer choices."""
	config = shared.M.CONFIG.get("dashboard")
	lines = config.get("question_preview_lines", 4) if isinstance(config, dict) else 4
	if type(lines) is not int or lines < 1:
		lines = 4
	rows = []
	for q in snap.get("questions_detail") or []:
		row = {k: v for k, v in q.items() if k != "fields"}
		text = q.get("display_question", q.get("question"))
		if text is not None:
			row["preview_question"] = questions.question_preview(text, lines)
			row["options"] = questions.question_options(q.get("question") or text) if not q.get("approval") else []
		rows.append(row)
	return {"open": rows, "other": snap.get("other_questions") or [], "preview_lines": lines}


def _panel_notes(snap, _args):
	"""Self-improvement notes, the provider self-test result and the master fence (needed to comment)."""
	return {"notes": snap.get("improvement_notes_detail") or [], "self_test": snap.get("provider_self_test") or {},
	        "fence": (snap.get("master") or {}).get("fence_token")}


def _chat_rows():
	"""The open chats and their sub-agents as rows of the Processes panel, looked up only when that panel is asked for."""
	from smk.session import chats
	rows = []
	for chat in chats.live_chats():
		common = {"source": "chat", "owner": "", "devices": [], "status": "",
		          **({"project_id": chat["project_id"]} if shared.M.PROJECTS else {})}
		if not chat["master"]:
			rows.append(dict(common, kind="chat", name=chat["name"], state="RUNNING" if chat["working"] else "WAITING",
			                 what=("working" if chat["working"] else "idle") + ", " + chats.chat_facts(chat)))
		rows += [dict(common, kind="agent", name="\u21b3 " + agent["name"], native_key=agent["sid"],
		              state="RUNNING" if agent["working"] else "DONE",
		              what="sub-agent of " + ("the master chat " if chat["master"] else "") + chat["name"] + ", "
		                   + chats.agent_facts(chat, agent)) for agent in chat["agents"]]
	return rows


def _with_chats(rows):
	"""ROWS and the chat rows. A provider's own observation of a listed sub-agent gives way; a registration stays instead."""
	chats = _chat_rows()
	listed = {row["native_key"] for row in chats if "native_key" in row}
	registered = {row.get("native_id") for row in rows if row.get("source") != "native" and row.get("native_id")}
	return ([row for row in rows if row.get("source") != "native" or row.get("native_id") not in listed]
	        + [row for row in chats if row.get("native_key") not in registered])


def _panel_processes(snap, _args):
	"""Registered processes and agents, grouped by busy device after project filtering."""
	rows = _with_chats(list(snap.get("procs") or []))
	busy = {}
	for row in rows:
		for device in row.get("devices", []):
			busy.setdefault(device, []).append(row["name"])
	return {"rows": rows, "busy_devices": [{"device": d, "agents": sorted(names)} for d, names in sorted(busy.items())],
	        "verification": snap.get("verification")}


def _panel_locks(snap, _args):
	"""File locks as [{path, owner, pid}]."""
	locks = snap.get("file_locks") or {}
	return {"rows": [dict(path=p, owner=(v or {}).get("owner"), pid=(v or {}).get("pid"), project_id=(v or {}).get("project_id", "home")) for p, v in sorted(locks.items())]}


def _panel_savings(snap, _args):
	"""Guard savings and a plain-text note when nothing is recorded yet."""
	savings = snap.get("guard_savings") or {}
	note = re.sub(r"<[^>]+>", "", render._savings_note(savings) if savings else "").strip()
	return {"savings": savings, "note": note}


def _sqlite_in_memory(db):
	"""Use the reported storage flag or SQLite connection target. Journal mode can describe a disk file."""
	if "in_memory" in db:
		return db["in_memory"] is True
	path = db.get("path")
	if not isinstance(path, str) or not path.startswith("file:"):
		return path == ":memory:"
	target, _, query = path[5:].partition("#")[0].partition("?")
	return unquote(target) == ":memory:" or parse_qs(query).get("mode") == ["memory"]


def _panel_sqlite(snap, _args):
	"""SQLite summary; per-database tables, indexes and recent queries are served by GET /sqlite/databases/{name}."""
	from smk.dashboard import embedding_queue
	sq = dict(snap.get("sqlite") or {})
	settings = snap.get("general_settings") or {}
	sq.update(question_search.switches(settings))
	sq["suggest_doc_consolidations"] = settings.get("suggest_doc_consolidations", True) is True
	sq["question_search"] = question_search.status(settings)
	sq["embedding_rebuild"] = embedding_queue.rebuild_status()
	rebuilding = sq["embedding_rebuild"]["running"]
	sq["question_scan"] = embedding_queue.question_progress() if rebuilding else None
	sq["docs_scan"] = embedding_queue.docs_progress() if not sq["question_scan"] and (sq["semantic_docs"] or rebuilding) else None
	sq["dbs"] = [{k: v for k, v in db.items() if k not in ("tables", "indexes", "recent_queries")} for db in sq.get("dbs") or []]
	for db in sq["dbs"]:
		db["in_memory"] = _sqlite_in_memory(db)
	return sq


def _usage(snap, args):
	"""Token usage series of one range and provider: chart buckets, totals and an hour-of-day heatmap."""
	rng = args[0] if args else "24h"
	days = {key: d for key, _label, d in api_core.USAGE_RANGES}.get(rng)
	if days is None:
		raise api_core.ApiError(400, "bad_request", "range must be one of " + ", ".join(k for k, _l, _d in api_core.USAGE_RANGES))
	hourly_all = snap.get("token_usage_30d_by_provider") or {}
	order = ["all"] + api_core.registered_providers()
	available = [p for p in order if p in hourly_all] + sorted(p for p in hourly_all if p not in order)
	provider = args[1] if len(args) > 1 else "all"
	if provider == "*":	# every provider at once: the page switches between them without a request
		found = {p: _usage(snap, [rng, p]) for p in available}
		for usage in found.values():	# by column: the names of the values are not repeated in every bucket
			usage["series"] = {k: [row[k] for row in usage["series"]] for k in (usage["series"] or [{}])[0]}
		return {"range": rng, "providers": available, "by_provider": found}
	if provider not in hourly_all:
		raise api_core.ApiError(404, "not_found", "no token usage for provider " + provider)
	hourly = hourly_all[provider] or []
	quarter = (snap.get("token_usage_24h_15min_by_provider") or {}).get(provider)
	weekly = (snap.get("token_usage_7d_by_provider") or {}).get(provider) if days == 7 else None
	buckets = quarter if days == 1 and quarter else render._rollup_token_buckets(weekly or hourly, days, exact=bool(weekly))
	keys = ("input", "cache_creation", "output", "cache_read", "fresh", "requests")
	series = [dict({k: int(b.get(k) or 0) for k in keys}, label=b.get("hour") or "", epoch=b.get("epoch")) for b in buckets]
	totals = {k: sum(row[k] for row in series) for k in keys}
	return {"range": rng, "provider": provider, "providers": available,
	        "bucket": "15m" if days == 1 and quarter else ("1h" if days == 1 else "1d"),
	        "series": series, "totals": totals, "heatmap": _heatmap(hourly, days)}


def _heatmap(hourly, days):
	"""Hour-of-day table: rows = days (newest first; "last 24 h" for one day), cells [hour, row, fresh, all, requests]."""
	rows = [b for b in hourly if b.get("epoch") is not None]
	if days == 1:
		groups = [("last 24 h", rows[-24:])]
	else:
		by_day = {}
		for b in rows:
			by_day.setdefault(timefmt.format_local(b["epoch"], "%Y-%m-%d"), []).append(b)
		groups = [(time.strftime("%Y-%m-%d", time.localtime(by_day[k][0]["epoch"])), by_day[k]) for k in sorted(by_day)[-int(days):][::-1]]
	labels, cells = [], []
	for row_index, (label, group) in enumerate(groups):
		labels.append(label)
		per_hour = {}
		for b in group:
			cell = per_hour.setdefault(time.localtime(b["epoch"]).tm_hour, [0, 0, 0])
			fresh = int(b.get("input") or 0) + int(b.get("cache_creation") or 0) + int(b.get("output") or 0)
			cell[0] += fresh
			cell[1] += fresh + int(b.get("cache_read") or 0)
			cell[2] += int(b.get("requests") or 0)
		cells.extend([hour, row_index] + per_hour[hour] for hour in sorted(per_hour) if per_hour[hour][1] > 0)
	return {"rows": labels, "cells": cells}
