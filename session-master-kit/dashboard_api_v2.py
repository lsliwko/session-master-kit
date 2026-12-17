"""Dashboard REST API v2 and the /v2/dashboard page.

Resource-oriented JSON over the data and actions of dashboard.py: JSON envelopes with ETag/If-None-Match on the data reads,
per-panel reads (and one aggregate read that returns only the panels that changed), HTTP verbs for actions. The page
at /v2/dashboard (assets/v2/) is a thin client of this API. Reference: DASHBOARD-API.md in the kit repository.

dashboard.py binds this module once (`bind(dashboard_module)`) and routes every path for which `owns(path)` is true here.
"""
import contextlib
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
ASSET_DIR = os.path.join(KIT_DIR, "assets", "v2")
PREFIX = "/api/v2"
PAGE_PATH = "/v2/dashboard"
REDIRECT_PATHS = ("/", "/index.html", "/v2", "/v2/", PAGE_PATH + "/")	# answered with a redirect to PAGE_PATH
ASSET_PREFIX = "/v2/assets/"
ASSET_TYPES = {"app.js": "application/javascript; charset=utf-8", "app.css": "text/css; charset=utf-8"}
_PAGE_FILES = {name: os.path.join(ASSET_DIR, name) for name in ("index.html", *ASSET_TYPES)}
_PAGE_CACHE_LOCK = threading.Lock()
_PAGE_CACHE = (None, "", {})
MAX_BODY = 16384
SNAPSHOT_MAX_AGE_S = 2.0	# requests of one refresh round (aggregate read + chart reads) share one snapshot computation

USAGE_RANGES = (("24h", "24 hours", 1), ("7d", "7 days", 7), ("14d", "14 days", 14), ("30d", "30 days", 30))
TASK_PRIORITIES = ("low", "medium", "high", "critical")
TASK_OUTCOMES = ("done", "cancelled", "superseded", "duplicate", "failed")
QUOTA_WINDOWS = ("weekly", "daily", "5h", "rolling", "monthly")
# What an open task allows in each state: the page shows these buttons, POST /tasks/{id}/{action} answers 409 for the others.
TASK_STATE_ACTIONS = {
	"in_progress": ("pause", "prioritize", "close"),
	"review": ("pause", "prioritize", "close"),
	"done": ("close",),	# progress says done, the ledger entry is still open
	"paused": ("start", "resume", "prioritize", "close"),
	"postrelease": ("resume", "prioritize", "close"),
	"prerelease": ("resume", "close"),
	"waiting": ("resume", "prioritize", "close"),	# state blocked by t-block (`waits_for`): resume ends the wait
}
TASK_DEFAULT_ACTIONS = ("start", "pause", "prioritize", "close")	# idle, blocked, failed
TASK_LIST_OMIT = ("history", "fields", "task", "extra_instructions")	# long fields: served by GET /tasks/{id} only
SETTINGS_KEYS = ("enabled_providers", "follow_master_only", "quota_thresholds", "model_tiers", "provider_rules",
                 "delegation_instructions", "apply_default_rules")

D = None	# the dashboard module (bound by dashboard.py)
_MEMO = {"lock": threading.Lock(), "at": 0.0, "snap": None, "writes": 0, "live_lock": threading.Lock(), "live_at": 0.0, "live": None}


class ApiError(Exception):
	"""An API failure: HTTP status, machine-readable code and a message for people."""

	def __init__(self, status, code, message, headers=None, *, dropped=()):
		"""Keep the error response metadata and any discarded settings paths."""
		Exception.__init__(self, message)
		self.status, self.code, self.message, self.headers = status, code, message, headers or {}
		self.dropped = dropped


class _Namespace(object):
	"""Attribute view of a module's globals, looked up at call time (names defined after bind() stay visible)."""

	def __init__(self, names):
		"""Keep the globals dict NAMES."""
		self._names = names

	def __getattr__(self, name):
		"""The global NAME; AttributeError when it does not exist."""
		try:
			return self._names[name]
		except KeyError:
			raise AttributeError(name)


def bind(dashboard_globals):
	"""Use the dashboard module (given as its globals() dict) for data collection and actions."""
	global D
	D = _Namespace(dashboard_globals)


def owns(path):
	"""True when PATH belongs to the v2 page, its assets or the v2 API."""
	route = path.split("?", 1)[0]
	return route == PAGE_PATH or route in REDIRECT_PATHS or route.startswith(ASSET_PREFIX) or route == PREFIX or route.startswith(PREFIX + "/")


# ---- provider registry adapter ----

def registered_providers():
	"""Provider ids in registration order, from the provider registry's iterator (the one place this module lists providers)."""
	return [str(p.NAME) for p in D.P.iter_providers()]


def _provider_list():
	"""[{id, label}] for every registered provider."""
	return [{"id": pid, "label": D._PROVIDER_LABELS.get(pid) or pid} for pid in registered_providers()]


# ---- snapshot and versions ----

def _check_ledger():
	"""Discard both snapshots after a CLI write. Called with the memo lock held, before starting a read."""
	stamp = D._file_sig(D.M.ledger_path(), D.M.q_path(), D.M.t_path(), D.M._submod("question_topics").state_path())
	if stamp != _MEMO.get("ledger"):
		_MEMO["ledger"] = stamp
		_MEMO["snap"] = _MEMO["live"] = None
		_MEMO["writes"] += 1


def _memo(name, at):
	"""The reused snapshot NAME ("snap" or "live") while it is younger than SNAPSHOT_MAX_AGE_S, else None. The caller holds the lock."""
	return _MEMO[name] if _MEMO[name] is not None and time.time() - _MEMO[at] < SNAPSHOT_MAX_AGE_S else None


def _snapshot():
	"""The dashboard snapshot, reused for SNAPSHOT_MAX_AGE_S so one refresh round computes it once. The live part read just before
	is not collected again."""
	with _MEMO["lock"]:
		_check_ledger()
		snap, live, writes = _memo("snap", "at"), _memo("live", "live_at"), _MEMO["writes"]
	if snap is not None:
		return snap
	if live is None:
		snap = D.shared_snapshot()
	else:	# the computation joined here can be older than the live part: the live values win
		snap = dict(D.shared_snapshot(live), **{k: v for k, v in live.items() if k not in ("context", "generated_at") and not k.startswith("_")})
	with _MEMO["lock"]:
		if _MEMO["writes"] == writes:	# a write that ran meanwhile makes this snapshot stale: do not keep it
			_MEMO["snap"], _MEMO["at"] = snap, time.time()
	return snap


def _live_snapshot():
	"""The quick part of the snapshot (LIVE_PANELS and single tasks or questions need no more), reused like _snapshot(); never waits
	for a statistics computation."""
	with _MEMO["live_lock"]:	# requests that arrive together share one collection
		with _MEMO["lock"]:
			_check_ledger()
			snap, writes = _memo("snap", "at") or _memo("live", "live_at"), _MEMO["writes"]
		if snap is None:
			snap = D.live_snapshot()
			with _MEMO["lock"]:
				if _MEMO["writes"] == writes:
					_MEMO["live"], _MEMO["live_at"] = snap, time.time()
	return snap


def _invalidate():
	"""Drop the reused snapshots after a write so the next read shows the change."""
	with _MEMO["lock"]:
		_MEMO["snap"] = _MEMO["live"] = None
		_MEMO["writes"] += 1


def version_of(data):
	"""Stable version tag (quoted, ETag form) of a JSON-serialisable value."""
	raw = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
	return '"' + hashlib.sha256(raw).hexdigest()[:20] + '"'


# ---- panel data ----

def _panel_context(snap, _args):
	"""Context window gauge, master lock and live sub-agents; an agent's `tasks` are {id, title} (title empty when the task is not open)."""
	ctx = dict(snap.get("context") or {})
	titles = {str(t.get("id")): t.get("title") or "" for t in snap.get("tasks_detail") or []}
	ctx["subagents"] = [dict(a, tasks=[{"id": n, "title": titles.get(str(n), "")} for n in a.get("tasks") or []]) for a in ctx.get("subagents") or []]
	return {"master": snap.get("master") or {}, "context": ctx}


def _panel_efficiency(snap, _args):
	"""Totals, cache efficiency and usage windows."""
	return {"totals": snap.get("totals") or {}, "usage_windows": snap.get("usage_windows") or {}}


def _models_view(pc):
	"""(model names, note) of a provider, from the provider availability text (built-in tier maps included)."""
	text = D._view._render_provider_model_availability(pc)
	tag = r"<span class='gs-model-tag'>(.*?)</span>"
	models = [html.unescape(m) for m in re.findall(tag, text)]
	words = [w for w in re.sub(r"<[^>]+>", " ", re.sub(tag, " ", text)).split() if w != "·"]
	return models, html.unescape(" ".join(words))


def _quota_view(q):
	"""Display form of a provider quota: used and left percent, bar colour, short label and detail parts."""
	q = q or {}
	fmt_k, status, rem = D._view._fmt_k, q.get("status") or "unknown", q.get("remaining_pct")
	u24, u7 = int(q.get("used_24h_tokens") or 0), int(q.get("used_7d_tokens") or 0)
	usd24, usd7 = float(q.get("used_24h_usd") or 0.0), float(q.get("used_7d_usd") or 0.0)
	windows = q.get("windows") or []
	units = [w["detail"] for w in windows if w.get("detail")]
	metadata = ["%s: %s" % (label, q[key]) for key, label in (("plan", "Plan"), ("resets_at", "Resets")) if q.get(key)]
	if q.get("extra_detail"):
		metadata.append(q["extra_detail"])
	show_details = bool(units or q.get("store_usage") or q.get("extra_detail"))
	if rem is None:
		details = ["24h: %s ($%s)" % (fmt_k(u24), format(usd24, ",.2f")), "7d: %s ($%s)" % (fmt_k(u7), format(usd7, ",.2f"))]
		if not q.get("unknown_label") and q.get("source") in (None, "", "none", "local-stats"):
			details.append("No local quota source (plan limit unknown)")
		if q.get("recovered_note"):
			details.append(str(q["recovered_note"]))
		limited = status == "exhausted"
		if limited and q.get("detail"):
			details.append(q["detail"])
		return {"known": False, "used_pct": None, "left_pct": None, "color": "danger" if limited else "secondary",
		        "label": q.get("unknown_label") or ("7d: " + fmt_k(u7) if u7 > 0 else "no limit set"),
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
		details.append("7d: %s ($%s)" % (fmt_k(u7), format(usd7, ",.2f")))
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
	lock = D.M.read_lock() or {}
	if any(lock.get(key) != master.get(key) for key in ("provider", "pid", "fence_token")):
		return None, None
	warning = D.M._submod("maintenance").current_master_model_warning(lock, D.M.load_config())
	return lock.get("provider"), warning


def _panel_providers(snap, _args):
	"""Provider rows in registration order (settings, quota and model views), shared settings and usage per provider."""
	settings = dict(snap.get("general_settings") or {})
	catalog = {pc.get("id"): pc for pc in settings.pop("providers_catalog", None) or []}
	provider, warning = _provider_master_model_warning(snap)
	rows = []
	for item in _provider_list():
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
	return {"groups": D.M._submod("run_history").refusal_groups(D.PC.state_files(), D.M.STATE, _snap.get("_project_id"))}


def _panel_test_timings(_snap, _args):
	"""Show test pack results and CI job durations from the local history."""
	return {"rows": D.M._submod("run_history").timings(D.PC.state_files(), D.M.STATE, _snap.get("_project_id"))}


def _panel_activities(snap, _args):
	"""Activity weights per model ("all" = every model) and range (24h, 7d, 30d, all) as [{name, weight}]."""
	ranges = snap.get("activity_ranges") or {"": {"all": snap.get("by_activity") or []}}
	data = {}
	for model, by_range in ranges.items():
		data[model or "all"] = {rng: [{"name": n, "weight": w} for n, w in rows or []] for rng, rows in (by_range or {}).items()}
	return {"models": ["all"] + sorted(m for m in data if m != "all"), "ranges": ["24h", "7d", "30d", "all"], "data": data}


def _task_models(t):
	"""Model chips of a task: contributing models, or the completing model with its tier ([top], [light], ...)."""
	if not t.get("completed_by") and t.get("models"):
		return [{"label": (str(m.get("provider")) + ":" if m.get("provider") else "") + str(m.get("model") or ""), "strong": False, "title": ""}
		        for m in t["models"]]
	model = str(t.get("completed_model") or "").strip()
	if not model:
		return []
	named = [m for m in (t.get("tokens_models") or {}) if m and m != "?"]
	tier, by_agent = str(t.get("completed_tier") or ""), t.get("completed_by") == "agent"
	label = (f"{model} +{len(named) - 1}" if len(named) > 1 else model) + (f" [{tier}]" if tier else "") + ("" if by_agent else " (master)")
	title = [f"Model: {model}", "completed by sub-agent" if by_agent else "master (no linked sub-agent)"]
	if tier:
		title.append("tier: " + tier)
	if t.get("completed_provider"):
		title.append("provider: " + str(t["completed_provider"]))
	return [{"label": label, "strong": tier in ("top", "deep"), "title": " · ".join(title)}]


def _configured_name():
	"""Read the optional display name when the dashboard has a project configuration."""
	config = getattr(getattr(D, "M", None), "CONFIG", {})
	return D.P.configured_project_name(config) if "project_name" in config else None


def _repo_name():
	"""Home display name or "Unassigned" when the home is unknown."""
	try:
		return _configured_name() or os.path.basename(os.path.realpath(D.M.PROJECT)) or "Unassigned"
	except (AttributeError, TypeError):
		return "Unassigned"


def _row_project(row):
	"""Format the home ID for display while preserving the stored label on the row."""
	key = row.get("project_id")
	label = row.get("project")
	name = _configured_name()
	if name and (key == "home" or (not key and label == os.path.basename(D.M.PROJECT))):
		return name
	return key or label or _repo_name()


def _task_view(t):
	"""Display parts of a task card: progress (percent, text, source, colour), detail parts, model chips and token chip."""
	fmt_dur, fmt_k = D._view._fmt_dur, D._view._fmt_k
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
	if t.get("paused") and state in ("in_progress", "review"):
		parts.append("Paused in ledger")
	if est and not similar and state not in ("done", "failed", "review"):
		try:
			hint = D.M._submod("reporting").estimate_hint(t.get("category"), est)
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
		label = ("~" if src in ("session", "session-share") else "") + fmt_k(total) + " tok" + (" (~$%.2f)" % usd if usd >= 0.005 else "")
		if src == "session-share":
			label += " (1/%d sess)" % int(t.get("tokens_session_tasks") or 0)
		elif src == "session":
			label += " (sess)"
		tokens = {"label": label, "title": "Total: %s tokens · source: %s" % (format(total, ","), src)}
	chips = ([f"Q: {t['quality']}/5"] if t.get("quality") is not None else []) + \
		([str(t["complexity"]).replace("_", " ")] if t.get("complexity") else [])
	return {"progress": {"pct": pct, "text": "—" if not pct and not t.get("started") else f"{pct}%", "color": color,
	                     "source": {"explicit": "reported", "time": "estimate-derived", "similar": "similar"}.get(source, ""),
	                     "over": bool(t.get("over_estimate"))},
	        "parts": parts, "models": _task_models(t), "tokens": tokens, "chips": chips}


def _done_epochs():
	"""{task id: epoch of its last "done" ledger event}; imported events without a timestamp are left out."""
	try:
		led = D.M._submod("ledger")
		return {int(ev["id"]): t for ev in led.ledger_events(False) if ev.get("kind") == "t" and ev.get("event") == "done"
		        and not ev.get("imported") and (t := led._epoch(ev.get("ts"))) is not None}
	except Exception:
		return {}


def _task_times(t, done_at):
	"""Project, started, completed and total-time texts of a task. Only recorded times are shown: the first in-progress entry of the
	progress history (when the history is complete), the ledger "done" time (else its date), the recorded elapsed time (else
	completed minus started); a task without a recorded start shows its added date, labelled, or a dash."""
	fmt_dur, fmt = D._view._fmt_dur, lambda e: time.strftime("%Y-%m-%d %H:%M", time.localtime(e))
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
		try:
			total = fmt_dur(max(0, end - time.mktime(time.strptime(started, "%Y-%m-%d %H:%M"))))
		except ValueError:
			pass
	return {"project": _row_project(t), "started": started or (("Added " + added + " (no recorded start)") if added else "—"),
	        "started_recorded": bool(started), "completed": completed, "total": total}


def _task_actions(t):
	"""Actions the open task T allows now; a task whose only allowed provider cannot be used has no start."""
	state = t.get("state")
	if t.get("paused") and state in ("in_progress", "review"):
		state = "paused"
	acts = TASK_STATE_ACTIONS.get("waiting" if t.get("waits_for") else state, TASK_DEFAULT_ACTIONS)
	if t.get("state") != "prerelease":
		acts += ("block-on-question",)
	return [a for a in acts if not (a == "start" and t.get("only_provider_blocked"))]


def _task_list_item(item, done_at=None):
	"""A task without its long fields (history, field table, full text), with its display parts under "view" and times under "times"."""
	return dict({k: v for k, v in item.items() if k not in TASK_LIST_OMIT}, view=_task_view(item), times=_task_times(item, done_at or {}))


def _panel_tasks(snap, _args):
	"""Open tasks and recently completed tasks (list form) plus the projects they belong to."""
	done_at = _done_epochs()
	open_ = [dict(_task_list_item(t, done_at), actions=_task_actions(t)) for t in snap.get("tasks_detail") or []]
	done = [_task_list_item(t, done_at) for t in snap.get("recent_done_tasks") or []]
	projects = sorted({t.get("project") for t in open_ + done if t.get("project")})
	panel = {"open": open_, "recent_done": done, "projects": projects}
	if snap.get("task_loop") is not None:
		panel["task_loop"] = snap["task_loop"]
	return panel


def _panel_questions(snap, _args):
	"""Open questions."""
	return {"open": [{k: v for k, v in q.items() if k != "fields"} for q in snap.get("questions_detail") or []],
	        "other": snap.get("other_questions") or []}


def _panel_notes(snap, _args):
	"""Self-improvement notes, the provider self-test result and the master fence (needed to comment)."""
	return {"notes": snap.get("improvement_notes_detail") or [], "self_test": snap.get("provider_self_test") or {},
	        "fence": (snap.get("master") or {}).get("fence_token")}


def _panel_processes(snap, _args):
	"""Registered processes and agents."""
	return {"rows": snap.get("procs") or []}


def _panel_locks(snap, _args):
	"""File locks as [{path, owner, pid}]."""
	locks = snap.get("file_locks") or {}
	return {"rows": [dict(path=p, owner=(v or {}).get("owner"), pid=(v or {}).get("pid"), project_id=(v or {}).get("project_id", "home")) for p, v in sorted(locks.items())]}


def _panel_savings(snap, _args):
	"""Guard savings and a plain-text note when nothing is recorded yet."""
	savings = snap.get("guard_savings") or {}
	note = re.sub(r"<[^>]+>", "", D._view._savings_note(savings) if savings else "").strip()
	return {"savings": savings, "note": note}


def _panel_sqlite(snap, _args):
	"""SQLite summary; per-database tables, indexes and recent queries are served by GET /sqlite/databases/{name}."""
	sq = dict(snap.get("sqlite") or {})
	sq["dbs"] = [{k: v for k, v in db.items() if k not in ("tables", "indexes", "recent_queries")} for db in sq.get("dbs") or []]
	return sq


def _usage(snap, args):
	"""Token usage series of one range and provider: chart buckets, totals and an hour-of-day heatmap."""
	rng = args[0] if args else "24h"
	days = {key: d for key, _label, d in USAGE_RANGES}.get(rng)
	if days is None:
		raise ApiError(400, "bad_request", "range must be one of " + ", ".join(k for k, _l, _d in USAGE_RANGES))
	hourly_all = snap.get("token_usage_30d_by_provider") or {}
	order = ["all"] + registered_providers()
	available = [p for p in order if p in hourly_all] + sorted(p for p in hourly_all if p not in order)
	provider = args[1] if len(args) > 1 else "all"
	if provider not in hourly_all:
		raise ApiError(404, "not_found", "no token usage for provider " + provider)
	hourly = hourly_all[provider] or []
	quarter = (snap.get("token_usage_24h_15min_by_provider") or {}).get(provider)
	weekly = (snap.get("token_usage_7d_by_provider") or {}).get(provider) if days == 7 else None
	buckets = quarter if days == 1 and quarter else D._rollup_token_buckets(weekly or hourly, days, exact=bool(weekly))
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
			by_day.setdefault(time.strftime("%Y-%m-%d", time.localtime(b["epoch"])), []).append(b)
		groups = [(time.strftime("%b %d", time.localtime(by_day[k][0]["epoch"])), by_day[k]) for k in sorted(by_day)[-int(days):][::-1]]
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


PANELS = (
	("context", "Context window", _panel_context),
	("efficiency", "Efficiency", _panel_efficiency),
	("providers", "Providers", _panel_providers),
	("usage", "Token usage", _usage),
	("task-groups", "Tokens by task group", _panel_task_groups),
	("agents", "Tokens by agent", _panel_agents),
	("activities", "Activities", _panel_activities),
	("tasks", "Tasks", _panel_tasks),
	("questions", "Open questions", _panel_questions),
	("notes", "Self-improvement notes", _panel_notes),
	("models", "Agent results by model", lambda snap, args: {"rows": snap.get("model_feedback") or []}),
	("processes", "Processes", _panel_processes),
	("locks", "File locks", _panel_locks),
	("savings", "Guard savings", _panel_savings),
	("sqlite", "SQLite", _panel_sqlite),
	("refusals", "Safety refusals by agent", _panel_refusals),
	("test-timings", "Test and CI durations", _panel_test_timings),
)
_PANEL_BY_ID = {pid: fn for pid, _title, fn in PANELS}
LIVE_PANELS = ("context", "tasks", "questions", "processes", "locks", "refusals", "test-timings")
_VIEW_PANELS = (set(_PANEL_BY_ID) - {"usage", "savings"}) | {"usage-recent", "usage-history"}
_PROJECT_PANELS = _VIEW_PANELS - {"providers", "notes"}
_VIEW_OPTIONS = {
	"height": ("small", "medium", "large", "extra_large"), "wide": bool, "limit": int,
	"sortBy": ("weekly", "daily", "group", "agent", "provider", "est_usd", "fresh", "total_in", "sessions",
	           "bytes", "avg_ms", "queries", "rows", "name"),
}
_USAGE_VIEW_OPTIONS = {"range": tuple(row[0] for row in USAGE_RANGES), "provider": "providers", "mode": ("fresh", "all")}
_PANEL_VIEW_OPTIONS = {
	"context": {"subagentsLimit": int, "inboxLimit": int, "showSubagents": bool},
	"efficiency": {"showDetails": bool, "showColdCache": bool, "showSavings": bool},
	"providers": {"showAll": bool, "settingsOpen": bool, "showUsage": bool},
	"usage-recent": _USAGE_VIEW_OPTIONS, "usage-history": _USAGE_VIEW_OPTIONS,
	"activities": {"range": ("24h", "7d", "30d", "all"), "model": "digest"},
	"tasks": {"group": ("active", "blocked", "question", "waiting", "paused", "prerelease", "all"),
	          "onlyProvider": "providers", "showRecent": bool, "recentOpen": bool, "recentLimit": int, "hidePaused": bool},
	"questions": {"onlyBookmarks": bool},
	"processes": {"runningOnly": bool, "doneOpen": bool},
}


def _valid_view_option(rule, value):
	"""Match a view control's type or fixed choices. Text labels are represented by SHA-256 digests."""
	if rule is bool:
		return type(value) is bool
	if rule is int:
		return type(value) is int and 0 <= value <= 86400
	if rule == "providers":
		return isinstance(value, str) and (value in ("", "all", "*") or value in registered_providers())
	if rule == "digest":
		if isinstance(value, dict) and value.keys() == {"sha256"}:
			digest = value["sha256"]
			return isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
		return value in ("", "all")
	return isinstance(rule, tuple) and value in rule


def _view_pointer(path, key):
	"""Append a key or index to a JSON Pointer."""
	return path + "/" + str(key).replace("~", "~0").replace("/", "~1")


def _clean_view(settings):
	"""Return the valid settings and the JSON Pointers of rejected entries."""
	dropped = []

	def fields(obj, path, validate):
		"""Keep valid keys, including explicitly empty objects used to reset settings."""
		if not isinstance(obj, dict):
			dropped.append(path)
			return None
		result = {}
		for key, value in obj.items():
			child = validate(key, value, _view_pointer(path, key))
			if child is not None:
				result[key] = child
		return result if result or not obj else None

	def option(rule, value, path):
		"""Keep a typed option or record its path."""
		if _valid_view_option(rule, value):
			return value
		dropped.append(path)

	def panel_options(panel, values, path):
		"""Validate the options of a known panel."""
		if panel not in _VIEW_PANELS:
			dropped.append(path)
			return None
		rules = {**_VIEW_OPTIONS, **_PANEL_VIEW_OPTIONS.get(panel, {})}
		if panel in _PROJECT_PANELS:
			rules["project"] = "digest"
		return fields(values, path, lambda key, value, child: option(rules.get(key), value, child))

	def panel_ids(value, path):
		"""Keep the first occurrence of each valid panel id."""
		if not isinstance(value, list):
			dropped.append(path)
			return None
		ids, seen = [], set()
		for index, panel in enumerate(value):
			if isinstance(panel, str) and panel in _VIEW_PANELS and panel not in seen:
				ids.append(panel)
				seen.add(panel)
			else:
				dropped.append(_view_pointer(path, index))
		return ids if ids or not value else None

	def layout_field(key, value, path):
		"""Validate one collection or setting inside a layout."""
		if key in ("order", "hidden"):
			return panel_ids(value, path)
		if key == "opts":
			return fields(value, path, panel_options)
		return option(int if key == "refresh" else None, value, path)

	def view_field(key, value, path):
		"""Validate the theme or layout and discard unknown fields."""
		if key == "layout":
			return fields(value, path, layout_field)
		return option(("light", "dark") if key == "theme" else None, value, path)

	return fields(settings, "", view_field) or {}, dropped


def _view_path():
	"""The view preferences file in the project state folder."""
	return os.path.join(D.M.STATE, "dashboard-view-settings.json")


def get_view_settings(_ctx, _query):
	"""Read the bounded preferences file for the API and the initial page."""
	try:
		with open(_view_path(), "rb") as f:
			raw = f.read(MAX_BODY + 1)
		if len(raw) <= MAX_BODY:
			return _clean_view(json.loads(raw))[0]
	except (OSError, ValueError, RecursionError):
		pass
	return {}


def patch_view_settings(_ctx, body):
	"""Atomically replace the accepted view fields and report discarded paths."""
	clean, dropped = _clean_view(body)
	if not clean:
		raise ApiError(400, "bad_request", "invalid dashboard view settings", dropped=dropped)
	settings = D.PC.state_files().update_json(_view_path(), lambda old: {**_clean_view(old)[0], **clean},
	                                            tag="damaged", separators=(",", ":"))
	return 200, {**settings, "dropped": dropped}


def panel_data(snap, spec):
	"""Data of the panel SPEC ("id" or "id:arg:arg", e.g. "usage:7d:all")."""
	parts = spec.split(":")
	fn = _PANEL_BY_ID.get(parts[0])
	if fn is None:
		raise ApiError(404, "not_found", "unknown panel " + parts[0])
	return fn(snap, parts[1:])


# ---- reads ----

def _project_key():
	"""Short stable key of the project folder (browser storage namespace)."""
	return D.PC.folder_key(D.M.PROJECT)


def _task_categories():
	"""Task categories of the ledger (configured fallback when the ledger module has none)."""
	try:
		return list(D.M._submod("ledger").T_CATEGORIES)
	except Exception:
		return list(D.M.CONFIG.get("task_categories") or ("code", "ui", "test", "docs", "ops", "kit"))


def _page_assets():
	"""Return the page version and source bytes. Unchanged file sizes and mtimes reuse the cached hash and sources."""
	global _PAGE_CACHE
	with _PAGE_CACHE_LOCK:
		stamp = D._file_sig(*_PAGE_FILES.values(), *D.M.VERSION_PATHS)
		if stamp != _PAGE_CACHE[0] and (_PAGE_CACHE[0] is None or not D.M.install_pending()):
			digest = hashlib.sha256(D.M.kit_version().encode("utf-8"))
			files = {}
			for name, path in _PAGE_FILES.items():
				try:
					with open(path, "rb") as f:
						files[name] = f.read()
				except OSError:
					continue
				digest.update(name.encode("ascii") + hashlib.sha256(files[name]).digest())
			_PAGE_CACHE = stamp, digest.hexdigest(), files
		return _PAGE_CACHE[1:]


def get_meta(ctx, _query):
	"""Page bootstrap data: project, versions, server id, providers, panels and the option lists of every form. Reads no snapshot, so
	the page frame appears at once while the first data collection after a start is still running."""
	name = _configured_name()
	return {
		"projects": {k: r["name"] for k, r in D.M.PROJECTS.rows.items()} if getattr(D.M, "PROJECTS", None) else {},
		"project": D.P.home_project_name(D.M.PROJECT, D.M.CONFIG), "project_key": _project_key(), "kit_version": ctx["kit_version"],
		**({"project_name": name, "project_folder": os.path.basename(D.M.PROJECT),
		    "default_project": D.M._submod("ledger").dashboard_task_project()} if name else {}),
		"server_id": ctx["server_id"], "page_version": _page_assets()[0], "restart_error": ctx.get("restart_error", ""),
		"repository_url": D._view.REPOSITORY_URL,
		"refresh_seconds": D.REFRESH_SECONDS, "providers": _provider_list(),
		"panels": [{"id": pid, "title": title} for pid, title, _fn in PANELS],
		"usage_ranges": [{"id": key, "label": label} for key, label, _d in USAGE_RANGES],
		"task_categories": _task_categories(), "task_priorities": list(TASK_PRIORITIES), "task_outcomes": list(TASK_OUTCOMES),
		"quota_windows": list(QUOTA_WINDOWS),
		"complexity_levels": [{"id": key, "label": label} for key, label in D._COMPLEXITY_LEVELS],
		"has_task_progress": D.TP is not None,
	}


def _scope(snap, query, panels=None):
	"""Select registered rows without modifying shared cached snapshots."""
	key = query.get("project", [""])[0]
	if not key or key == "all":
		return snap
	if not D.M.PROJECTS or key not in D.M.PROJECTS.rows:
		raise ApiError(400, "bad_request", "unknown project")
	return D.project_snapshot(snap, key, panels)


def get_panels(ctx, query):
	"""Aggregate panel read with the current page version and server id."""
	ids = [s for s in (query.get("ids", [""])[0] or "").split(",") if s] or [pid for pid, _t, _f in PANELS if pid != "usage"]
	if len(ids) > 40:
		raise ApiError(400, "bad_request", "at most 40 panels per request")
	known = {}
	for item in (query.get("known", [""])[0] or "").split(","):
		spec, sep, ver = item.rpartition("=")
		if sep and spec:
			known[spec] = ver
	snap = _live_snapshot() if all(spec in LIVE_PANELS for spec in ids) else _snapshot()
	snap = _scope(snap, query, {spec.partition(":")[0] for spec in ids})
	panels = {}
	for spec in ids:
		try:
			data = panel_data(snap, spec)
		except ApiError:
			raise
		except Exception as ex:	# one broken panel gets its own error entry; the others still answer
			panels[spec] = {"version": "error", "error": "%s: %s" % (type(ex).__name__, ex)}
			continue
		ver = version_of(data)
		panels[spec] = {"version": ver, "unchanged": True} if known.get(spec) == ver else {"version": ver, "data": data}
	return {"generated_at": snap.get("generated_at"), "server_id": ctx.get("server_id"), "page_version": _page_assets()[0],
	        "restart_error": ctx.get("restart_error", ""), "panels": panels}


def get_panel(_ctx, _query, spec):
	"""One panel's data."""
	spec = urllib.parse.unquote(spec)
	return panel_data(_scope(_live_snapshot() if spec in ("refusals", "test-timings") else _snapshot(), _query, {spec.partition(":")[0]}), spec)


def get_usage(_ctx, query):
	"""Token usage of ?range=24h|7d|14d|30d&provider=all|<provider id>."""
	return _usage(_scope(_snapshot(), query, {"usage"}), [query.get("range", ["24h"])[0], query.get("provider", ["all"])[0]])


def _find_task(snap, tid):
	"""(task, is_open) for task id TID among open and recently completed tasks; 404 when absent."""
	n = _parse_id(tid, "T")
	for is_open, key in ((True, "tasks_detail"), (False, "recent_done_tasks")):
		for t in snap.get(key) or []:
			if int(t.get("id") or 0) == n:
				return t, is_open
	raise ApiError(404, "not_found", "task T%d not found" % n)


def get_task(_ctx, _query, tid):
	"""One task with history, field table, open flag and the CLI command that reports progress for it."""
	snap = _live_snapshot()
	task, is_open = _find_task(snap, tid)
	# Archived answers have no row in the live Questions panel. Resolve them only on opening the task.
	missing = set(task.get("answered_questions") or [])
	missing.update(q["id"] for q in task.get("linked_questions", []) if q["state"] == "answered")
	if missing:
		missing.difference_update(q["id"] for q in snap.get("other_questions") or [])
		if missing:
			archived = D.M._submod("ledger").archived_questions(missing)
			task = dict(task, archived_question_projects={str(n): D.M.q_field(b, "Project ID") or D.M.q_field(b, "Project") or _repo_name() for n, b in archived.items()})
	try:
		trace = D.M._submod("task_trace").trace(int(task.get("id")))
	except Exception:
		trace = None
	return dict(task, open=is_open, trace=trace, view=_task_view(task), actions=_task_actions(task) if is_open else ["reopen"], times=_task_times(task, _done_epochs()),
	            cli=f'python3 -I session-master-kit/master.py t-est {task.get("id")} --state in_progress --pct 50 --remaining 30m --by agent-name --note "milestone"')


def get_tasks(_ctx, _query):
	"""Open and recently completed tasks (list form)."""
	return _panel_tasks(_scope(_live_snapshot(), _query, {"tasks"}), [])


def _find_question(qid, detail=None, *, include_exports=False):
	"""Reload an open, answered or archived question by number."""
	n = _parse_id(qid, "Q")
	ledger = D.M._submod("ledger")
	opened, answered, author, threads = ledger.question_snapshot(archive_ids=(n,), include_exports=include_exports)
	if detail is not None:
		detail.update(threads.get(n, {}))
	if n in author:
		return author[n], False
	for blocks, is_open in ((opened, True), (answered, False)):
		for block in blocks:
			if D.M.q_num(block) == n:
				return block, is_open
	raise ApiError(404, "not_found", "question Q%d not found" % n)


def _question_paths(thread):
	"""Use the recorded project folder for relative paths, including on a shared dashboard."""
	registry = D.M.PROJECTS
	project_id = thread.get("project_id", "home")
	if registry and project_id not in registry.rows:
		return None
	project = registry.folder(project_id) if registry else D.M.PROJECT
	return D.M._submod("question_paths").QuestionPaths(project)


def get_question(_ctx, query, qid):
	"""One question, its linked message text, picture metadata and available answer controls."""
	thread = {}
	block, is_open = _find_question(qid, thread, include_exports=query is not None)
	ledger = D.M._submod("ledger")
	impact = ledger.question_task_waits().get(D.M.q_num(block), ()) if is_open else ()
	q = D._question_detail(block, impact)
	if D.M.PROJECTS:
		q["project_id"] = thread.get("project_id", "home")
	q.update({key: thread[key] for key in ("starter", "turn", "messages", "revision", "bookmarked", "exchange_count", "answer_handled", "read")})
	if "decision_export" in thread:
		q["decision_export"] = thread["decision_export"]
	if query is not None:
		paths, cache = _question_paths(thread), {}
		if paths is not None:
			q["messages"] = [dict(msg, parts=paths.parts(msg["text"], cache)) for msg in q["messages"]]
	q["fields"] = [f for f in q["fields"] if f["key"] != "Conversation"]
	found = list(ledger.q_picture_entries(block, dimensions=True))
	pictures, earlier = [row for row, _ in found], []
	if q["approval"]:
		pictures.sort(key=lambda row: row.get("option", "Z"))
	elif found:
		pictures, earlier, q["picture_round"] = ledger.q_picture_split(block, found)
	options = []
	if is_open and not q["approval"]:
		for opt in re.findall(r"\([a-z]\)\s*[^()\n;]+", q["question"], re.I)[:6]:
			options.append(re.sub(r"[?.!,;\s]+$", "", opt.strip()))
	cli = ""
	if is_open:
		command = f'q-review {q["id"]} approve A' if q["approval"] else f'q-answer {q["id"]} "answer text"'
		cli = "python3 -I session-master-kit/master.py " + command
	can_bookmark = ledger.ledger_mode()
	return dict(q, open=is_open, can_bookmark=can_bookmark, can_set_project=can_bookmark and not thread.get("archived"),
	            has_pictures=bool(found), pictures=pictures, earlier_pictures=earlier, earlier_picture_count=len(earlier),
	            options=options, cli=cli)


def get_question_picture(_ctx, query, qid, index):
	"""Read one raster picture addressed only by its question number and index."""
	block, _ = _find_question(qid)
	if not query and re.fullmatch(r"[0-9]{1,15}", index):
		for row, path in D.M._submod("ledger").q_picture_entries(block):
			if row["index"] == int(index) and row["available"]:
				try:
					return D.M._submod("question_pictures").read(path)
				except (OSError, ValueError):
					break
	raise ApiError(404, "not_found", "This picture no longer exists or is unavailable.")


def get_question_file(_ctx, query, qid):
	"""Return a read-only preview of a path referenced in the question."""
	values = query.get("reference", [])
	if set(query) != {"reference"} or len(values) != 1 or not 1 <= len(values[0]) <= 4000:
		raise ApiError(400, "bad_request", "expected a single path reference")
	reference = values[0]
	thread = {}
	_find_question(qid, thread)
	paths = D.M._submod("question_paths")
	if not any(reference == candidate for msg in thread["messages"]
	           for _, _, _, candidate in paths.references(msg["text"])):
		return 404, b"This path is not in the question.\n", paths.PREVIEW_TEXT
	try:
		scope = _question_paths(thread)
		if scope is None:
			raise ValueError("The question's project folder is unavailable.")
		body, mime = scope.preview(reference)
		return 200, body, mime
	except ValueError as ex:
		return 404, (str(ex) + "\n").encode("utf-8"), paths.PREVIEW_TEXT
	except OSError:
		return 404, b"This path is unavailable for browser preview.\n", paths.PREVIEW_TEXT


def post_question_open_path(ctx, body, qid, handler=None):
	"""Open a saved message's scoped local path on the dashboard host."""
	_require_server(ctx, handler, body)
	reference = body.get("reference")
	if set(body) != {"server_id", "reference"} or not isinstance(reference, str) or not 1 <= len(reference) <= 4000:
		raise ApiError(400, "bad_request", "expected server_id and a path reference")
	thread = {}
	_find_question(qid, thread)
	paths = D.M._submod("question_paths")
	if not any(reference == candidate for msg in thread["messages"]
	           for _, _, _, candidate in paths.references(msg["text"])):
		raise ApiError(404, "not_found", "This path is not in the question.")
	try:
		scope = _question_paths(thread)
		if scope is None:
			raise ValueError("The question's project folder is unavailable.")
		return 200, {"action": scope.open(reference)}
	except ValueError as ex:
		raise ApiError(404, "not_found", str(ex))
	except OSError:
		raise ApiError(503, "unavailable", "Could not open this path on the dashboard host.")


def get_questions(_ctx, _query):
	"""Open questions."""
	return _panel_questions(_scope(_live_snapshot(), _query, {"questions"}), [])


INBOX_FILTERS = ("all", "unread", "read")
INBOX_DEFAULT_LIMIT, INBOX_MAX_LIMIT = 50, 500


def get_inbox(_ctx, query):
	"""Inbox posts, newest first: ?filter=all|unread|read&limit=N (default 50, cap 500). Read-only: the ack cursor never moves.
	Unread = every post after the cursor, the number of the master line's inbox_unread."""
	flt = query.get("filter", ["all"])[0]
	if flt not in INBOX_FILTERS:
		raise ApiError(400, "bad_request", "filter must be one of " + ", ".join(INBOX_FILTERS))
	raw = query.get("limit", [str(INBOX_DEFAULT_LIMIT)])[0]
	if not re.fullmatch(r"[0-9]{1,9}", raw) or not 1 <= int(raw) <= INBOX_MAX_LIMIT:
		raise ApiError(400, "bad_request", "limit must be a number from 1 to %d" % INBOX_MAX_LIMIT)
	posts, cur = D.M.read_inbox()
	cur = min(max(int(cur or 0), 0), len(posts))
	items = [{"id": i, "ts": p.get("ts") or "", "from": p.get("from") or "", "to": p.get("to") or "", "text": str(p.get("text") or ""),
	          "project_id": p.get("project_id", "home"), "unread": i > cur, "corrupt": bool(p.get("corrupt"))} for i, p in enumerate(posts, 1)]
	key = query.get("project", [""])[0]
	if key and key != "all":
		if not D.M.PROJECTS or key not in D.M.PROJECTS.rows:
			raise ApiError(400, "bad_request", "unknown project")
		items = [item for item in items if item["project_id"] == key]
		cur = sum(not item["unread"] for item in items)
	counts = {"all": len(items), "unread": len(items) - cur, "read": cur}
	picked = [x for x in items if flt == "all" or (flt == "unread") == x["unread"]]
	total = len(picked)
	return {"items": picked[::-1][:int(raw)], "counts": counts, "total": total, "filter": flt, "limit": int(raw)}


def get_agent_messages(_ctx, query, name):
	"""Return the forwarding policy and history for one run, including after completion."""
	data = D.M._submod("agent_messages").detail(urllib.parse.unquote(name), query.get("run_id", [None])[0])
	if not data:
		raise ApiError(404, "not_found", "Unknown agent run.")
	return data


def post_agent_message(_ctx, body, name):
	"""Only queue here. The master confirms the actual host action through the CLI."""
	if set(body) != {"run_id", "mode", "text"} or not all(isinstance(v, str) for v in body.values()):
		raise ApiError(400, "bad_request", "Provide run_id, mode and text as strings.")
	job = urllib.parse.unquote(name)
	data = get_agent_messages(None, {}, name)
	if not data["running"] or any(body[k] != data[k] for k in ("run_id", "mode")):
		raise ApiError(409, "conflict", "Agent changed or stopped. Reopen its details before sending.")
	status, result = _result(*D._agent_message_write(job, body), status=201)
	return status, dict(result, **D.M._submod("agent_messages").detail(job, body["run_id"]))


def get_agent_output(_ctx, _query, name):
	"""Recent output lines of a live sub-agent."""
	payload = D.agent_output(urllib.parse.unquote(name))
	if not payload:
		raise ApiError(404, "not_found", "unknown agent")
	return payload


def get_compactions(_ctx, query):
	"""Compaction history of the master (session=master, default) or of a running sub-agent (session=agent:NAME), newest first, with limit; loaded on demand only."""
	session = (query.get("session") or ["master"])[0]
	if session != "master" and not (session.startswith("agent:") and 6 < len(session) <= 200):
		raise ApiError(400, "bad_request", "session must be master or agent:<name>")
	limit = (query.get("limit") or ["100"])[0]
	if not re.fullmatch(r"[0-9]{1,4}", limit) or not 1 <= int(limit) <= 1000:
		raise ApiError(400, "bad_request", "limit must be a number from 1 to 1000")
	payload = D.compaction_history(session, int(limit))
	if payload is None:
		raise ApiError(404, "not_found", "no compaction history for this session")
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


def get_database(_ctx, _query, name):
	"""One SQLite database with tables, indexes, recent queries and a one-line description of its content."""
	name = urllib.parse.unquote(name)
	for db in (_scope(_snapshot(), _query, {"sqlite"}).get("sqlite") or {}).get("dbs") or []:
		if db.get("name") == name:
			return dict(db, description=_db_description(db))
	raise ApiError(404, "not_found", "unknown database " + name)


def get_kit_update(_ctx, _query):
	"""Installed and latest kit version, and whether an upgrade task is queued."""
	return D._kit_update()


# ---- writes ----

def _parse_id(raw, prefix):
	"""Positive integer id from "12" or "<prefix>12"; 400 otherwise."""
	text = str(raw or "").strip()
	if text[:1].upper() == prefix:
		text = text[1:]
	if not re.fullmatch(r"[1-9][0-9]{0,8}", text):
		raise ApiError(400, "bad_request", "invalid id " + str(raw))
	return int(text)


def _result(ok, payload, status=200):
	"""Turn a dashboard action result (ok, message-or-payload) into API data or an ApiError."""
	if isinstance(payload, dict):
		message = payload.get("message") or payload.get("error") or ""
		data = {k: v for k, v in payload.items() if k not in ("ok", "error")}
	else:
		message, data = str(payload or ""), {"message": str(payload or "")}
	if not ok:
		code = 409 if "changed" in message.lower() or "restarting" in message.lower() else 422
		raise ApiError(code, "conflict" if code == 409 else "unprocessable", message or "request rejected")
	return status, data


def _open_task_or_404(tid):
	"""Id of an open task; 404 when the task is not open."""
	task, is_open = _find_task(_live_snapshot(), tid)
	if not is_open:
		raise ApiError(409, "conflict", "task T%s is not open" % task.get("id"))
	return task["id"]


def post_task(_ctx, body):
	"""Create a task (201)."""
	return _result(*D._add_task(body.get("title"), description=body.get("description") or "", importance=body.get("importance") or "medium",
	                            est=body.get("est") or "", category=body.get("category") or "", project=body.get("project"),
	                            provider=body.get("provider") or "", model=body.get("model") or "",
	                            only_provider=body.get("only_provider") or "", after=body.get("after", "")), status=201)


def patch_task(_ctx, body, tid):
	"""Edit a never-started open task; body.version must be the task's edit_version."""
	n = _open_task_or_404(tid)
	return _result(*D._edit_task(n, body.get("title"), body.get("description", ""), body))


def post_task_action(_ctx, body, tid, action):
	"""Start, pause, resume, prioritize, reopen, close or block an open task on a question."""
	if action == "reopen":
		task, is_open = _find_task(_live_snapshot(), tid)
		if is_open:
			raise ApiError(409, "conflict", "task T%s is open" % task.get("id"))
		return _result(*D._reset_task(task["id"]))
	n = _open_task_or_404(tid)
	task = _find_task(_live_snapshot(), tid)[0]
	if action not in _task_actions(task):
		why = "BLOCKED (%s)" % task["waits_for"] if task.get("waits_for") else "BLOCKED (%s)" % task["only_provider_blocked"] if action == "start" and task.get("only_provider_blocked") else str(task.get("state")).replace("_", " ")
		raise ApiError(409, "conflict", "T%s is %s: %s is not possible" % (n, why, action))
	if action == "start":
		return _result(*D._start_task(n))
	if action == "prioritize":
		return _result(*D._prioritize_task(n))
	if action in ("pause", "resume"):
		return _result(*D._pause_task(n, resume=action == "resume"))
	if action == "block-on-question":
		if set(body) == {"question_id"}:
			qid = _parse_id(body["question_id"], "Q")
			if not _find_question(qid)[1]:
				raise ApiError(409, "conflict", f"Q{qid} is no longer open")
			return _result(*D._block_task_on_question(n, qid=qid))
		if set(body) != {"title", "text"} or any(not isinstance(body[k], str) or not body[k].strip() for k in body):
			raise ApiError(400, "bad_request", "provide question_id or a question title and text")
		title, text = " ".join(body["title"].split()), body["text"].strip()
		if len(title) > 200 or len(text) > 4000:
			raise ApiError(400, "bad_request", "question title and text must be at most 200 and 4000 characters")
		return _result(*D._block_task_on_question(n, title=title, text=text))
	outcome = body.get("outcome") or "done"
	if outcome not in TASK_OUTCOMES:
		raise ApiError(400, "bad_request", "outcome must be one of " + ", ".join(TASK_OUTCOMES))
	return _result(*D._close_task(n, outcome=outcome, result=body.get("result") or ""))


def post_question(_ctx, body):
	"""Create an author question on the shared sequence."""
	if set(body) - {"text", "project", "topic"} or any(not isinstance(body[key], str) for key in {"project", "topic"} & body.keys()):
		raise ApiError(400, "bad_request", "Provide text and an optional project and topic")
	return _result(*D._question_write("ask", text=body.get("text"), project=body.get("project"), topic=body.get("topic")), status=201)


def patch_question_bookmark(_ctx, body, qid):
	"""Set one bookmark independently of the displayed conversation revision."""
	if set(body) != {"bookmarked"} or type(body["bookmarked"]) is not bool:
		raise ApiError(400, "bad_request", "Provide bookmarked as true or false")
	block, _ = _find_question(qid)
	return _result(*D._question_write("bookmark", D.M.q_num(block), bookmarked=body["bookmarked"]))


def patch_question_read(_ctx, body, qid):
	"""Set a read receipt for the displayed conversation revision."""
	if set(body) != {"read", "revision"} or type(body["read"]) is not bool or type(body["revision"]) is not int:
		raise ApiError(400, "bad_request", "Provide read as true or false and the current revision")
	thread = {}
	block, _ = _find_question(qid, thread)
	if body["revision"] != thread["revision"]:
		raise ApiError(409, "conflict", "Question changed. Read the latest messages before marking it.")
	if thread["read"] is None:
		raise ApiError(409, "conflict", "A read receipt is unavailable for this question.")
	return _result(*D._question_write("read", D.M.q_num(block), revision=body["revision"], read=body["read"]))


def post_question_action(_ctx, body, qid, action):
	"""Check the visible turn here and again under the ledger lock in the writer."""
	q = get_question(None, None, qid)
	rev = body.get("revision", q["revision"])
	if type(rev) is not int or rev != q["revision"]:
		raise ApiError(409, "conflict", "Question changed. Read the latest messages before sending.")
	if action == "project" and q["can_set_project"]:
		if set(body) != {"project", "revision"} or not isinstance(body["project"], str):
			raise ApiError(400, "bad_request", "Provide a project and the current revision")
		return _result(*D._question_write("set", q["id"], project=body["project"], revision=rev))
	if action == "topic" and q["can_set_project"]:
		if set(body) != {"topic", "revision"} or not isinstance(body["topic"], str):
			raise ApiError(400, "bad_request", "Provide a topic and the current revision")
		return _result(*D._question_write("set", q["id"], revision=rev, topic=body["topic"]))
	if action == "export" and q["topic"]:
		if "revision" not in body or set(body) - {"revision", "auto"} or ("auto" in body and body["auto"] not in ("on", "off")):
			raise ApiError(400, "bad_request", "Provide the current revision and optionally auto as on or off")
		return _result(*D._question_write("export", q["id"], revision=rev, auto=body.get("auto")))
	if q["starter"] == "author":
		if action == "followup" and q["turn"] in ("author", "answered", "closed") and not set(body) - {"text", "revision"}:
			return _result(*D._question_write(action, q["id"], body.get("text"), revision=rev))
		if action == "close" and q["turn"] == "answered" and not set(body) - {"revision"}:
			return _result(*D._question_write(action, q["id"], revision=rev))
	if q["open"]:
		if action == "review" and q["approval"]:
			if not {"action", "revision"} <= body.keys() or set(body) - {"action", "revision", "option", "note"}:
				raise ApiError(400, "bad_request", "Provide a review action and the current revision")
			return _result(*D._question_write("review", q["id"], revision=rev,
			                                  decision={key: val for key, val in body.items() if key != "revision"}))
		if action == "answer" and not q["approval"]:
			return _result(*D._answer_question(qid, body.get("answer"), rev))
		if action == "close":
			return _result(*D._close_question(qid, reason=body.get("reason") or "", revision=rev))
	raise ApiError(409, "conflict", "This action is unavailable for the current question.")


def patch_settings(_ctx, body):
	"""Change provider settings; only the keys present in the body change."""
	unknown = sorted(set(body) - set(SETTINGS_KEYS))
	if unknown or not body:
		raise ApiError(400, "bad_request", "body needs one or more of " + ", ".join(SETTINGS_KEYS) + (" (unknown: " + ", ".join(unknown) + ")" if unknown else ""))
	ok, payload = D._save_general_settings(**{k: body[k] for k in SETTINGS_KEYS if k in body})
	if not ok:
		raise ApiError(422, "unprocessable", payload["error"])
	status, data = _result(ok, payload)
	return status, data.get("general_settings", data)


def put_quota(_ctx, body, provider):
	"""Record an observed remaining-quota figure for a provider."""
	_known_provider(provider)
	window = body.get("window") or "weekly"
	return _result(*D._update_provider_quota(provider, remaining_pct=body.get("remaining_pct"), window=window,
	                                         resets_at=body.get("resets_at") or "", note=body.get("note") or ""))


def delete_quota(_ctx, _body, provider):
	"""Remove the recorded quota override of a provider."""
	_known_provider(provider)
	return _result(*D._update_provider_quota(provider, clear=True))


def post_context_limits(_ctx, body, provider):
	"""Make per-model master context limits active; body {"models": {model: {"hard": N, "soft": N} | {"recommended": true}}}."""
	_known_provider(provider)
	return _result(*D._save_model_limits(provider, body.get("models")))


def post_context_limits_seen(_ctx, _body, provider):
	"""Mark the limit recommendations of PROVIDER as shown (its rules dialog was opened); no limit changes."""
	_known_provider(provider)
	return _result(*D._mark_limits_seen(provider))


def _known_provider(provider):
	"""404 unless PROVIDER is registered."""
	if provider not in registered_providers():
		raise ApiError(404, "not_found", "unknown provider " + provider)


def _require_server(ctx, handler, body):
	"""Require this dashboard's Origin and a matching body.server_id for sensitive actions."""
	host = handler.headers.get("Host") or ""
	if (handler.headers.get("Origin") or "") != "http://" + host:
		raise ApiError(403, "forbidden", "this action requires the dashboard origin")
	if body.get("server_id") != ctx["server_id"]:
		raise ApiError(409, "conflict", "dashboard restarted; reload the page")


def post_note_comment(ctx, body, note_id, handler=None):
	"""Comment on a self-improvement note (needs server_id and the current master fence)."""
	_require_server(ctx, handler, body)
	text = body.get("text")
	if not re.fullmatch(r"MI-\d+", note_id) or not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
		raise ApiError(400, "bad_request", "a note id MI-<n> and a comment of 1-4000 characters are required")
	env, lock = D._master_env()
	if not lock or not lock.get("fence_token") or body.get("fence") != lock["fence_token"]:
		raise ApiError(409, "conflict", "master changed; reload before commenting")
	try:
		result = subprocess.run(ctx["command"][:2] + [os.path.join(KIT_DIR, "master.py"), "improvements", "comment", note_id, "--text=" + text],
		                        cwd=D.M.PROJECT, env=env, capture_output=True, timeout=20)
	except (OSError, subprocess.SubprocessError):
		raise ApiError(503, "unavailable", "could not run the comment command; check the improvement ledger")
	if result.returncode:
		raise ApiError(409, "conflict", "cannot save; check the master lock, note id and master_notes plugin")
	return 201, {"note_id": note_id}


def post_server_action(ctx, body, action, handler=None):
	"""restart | shutdown the dashboard server (202)."""
	_require_server(ctx, handler, body)
	if action == "shutdown":
		ctx["after"] = "shutdown"
		return 202, {"action": "shutdown"}
	if D.M.install_pending():
		raise ApiError(409, "conflict", "a kit install is running or was interrupted; the current server keeps running")
	try:
		subprocess.run(ctx["command"] + ["--json"], stdout=subprocess.DEVNULL, timeout=60, check=True)
	except (OSError, subprocess.SubprocessError):
		raise ApiError(503, "unavailable", "the new dashboard failed its startup check; the current server keeps running")
	ctx["after"] = "restart"
	return 202, {"action": "restart"}


def post_kit_upgrade(ctx, body, handler=None):
	"""Queue a kit upgrade task."""
	_require_server(ctx, handler, body)
	ok, payload = D._queue_kit_upgrade()
	if not ok:
		raise ApiError(409, "conflict", payload.get("error") or payload.get("message") or "upgrade not queued")
	return 200, {k: v for k, v in payload.items() if k != "ok"}


# ---- shared search indexes ----

_INDEX_LOCK = threading.Lock()


@contextlib.contextmanager
def _index_write():
	"""Serialize index updates without queuing callers or holding the dashboard write lock."""
	if not _INDEX_LOCK.acquire(blocking=False):
		raise ApiError(409, "busy", "index update in progress")
	try:
		yield
	finally:
		_INDEX_LOCK.release()


def _index_call(kind, op, **options):
	"""Run one isolated search command against the dashboard project and state folder."""
	env = D.P.child_env(D.M.PROJECT, D.M.STATE)
	env["SESSION_MASTER_SEARCH_VIA"] = "http"
	try:
		result = subprocess.run([sys.executable, "-I", "-X", "utf8", os.path.join(KIT_DIR, "dashboard_index.py"), kind, op],
		                        input=json.dumps(options).encode(), capture_output=True, cwd=D.M.PROJECT, env=env,
		                        timeout=240 if op == "update" else 35, check=True)
		data = json.loads(result.stdout)
	except subprocess.TimeoutExpired:
		raise ApiError(503, "unavailable", kind + " index command timed out")
	except (OSError, subprocess.SubprocessError, ValueError):
		raise ApiError(503, "unavailable", kind + " index command failed; check the search tools and index")
	if "error" in data:
		raise ApiError(*data["error"])
	return data


def get_index(_ctx, query, kind):
	"""Check HTTP query parameters and pass search options to the index worker."""
	if any(len(values) != 1 for values in query.values()):
		raise ApiError(400, "bad_request", "duplicate index parameter")
	params = {key: values[0] for key, values in query.items()}
	if params.pop("format", "json") not in ("json", "text"):
		raise ApiError(400, "bad_request", "invalid index operation or format")
	return _index_call(kind, "query", project=params.pop("project", None), params=params)


def get_index_status(_ctx, query, kind):
	"""Report the last complete scan and indexed file count."""
	if set(query) - {"project"} or len(query.get("project", [None])) != 1:
		raise ApiError(400, "bad_request", "expected an optional project")
	return _index_call(kind, "status", project=query.get("project", [None])[0])


def post_index_update(ctx, body, kind, handler=None):
	"""Run the incremental indexer for all files or a set of project-relative files."""
	_require_server(ctx, handler, body)
	paths = body.get("paths", [])
	if set(body) - {"server_id", "paths", "project"} or ("paths" in body and (
			not isinstance(paths, list) or not 1 <= len(paths) <= 100 or
			any(not isinstance(p, str) or not p.strip() or len(p) > 512 for p in paths))):
		raise ApiError(400, "bad_request", "expected server_id and optional paths (1-100 files, up to 512 characters each)")
	return 200, _index_call(kind, "update", paths=paths, project=body.get("project"))


# ---- routing ----

_SEG = r"([^/]+)"
ROUTES = (
	("GET", r"/meta", get_meta),
	("GET", r"/view-settings", get_view_settings),
	("PATCH", r"/view-settings", patch_view_settings),
	("GET", r"/panels", get_panels),
	("GET", r"/panels/" + _SEG, get_panel),
	("GET", r"/usage/tokens", get_usage),
	("GET", r"/tasks", get_tasks),
	("POST", r"/tasks", post_task),
	("GET", r"/tasks/" + _SEG, get_task),
	("PATCH", r"/tasks/" + _SEG, patch_task),
	("POST", r"/tasks/" + _SEG + r"/(start|pause|resume|prioritize|reopen|close|block-on-question)", post_task_action),
	("GET", r"/questions", get_questions),
	("POST", r"/questions", post_question),
	("GET", r"/questions/" + _SEG, get_question),
	("GET", r"/questions/" + _SEG + r"/pictures/" + _SEG, get_question_picture),
	("GET", r"/questions/" + _SEG + r"/file", get_question_file),
	("POST", r"/questions/" + _SEG + r"/open-path", post_question_open_path),
	("PATCH", r"/questions/" + _SEG + r"/bookmark", patch_question_bookmark),
	("PATCH", r"/questions/" + _SEG + r"/read", patch_question_read),
	("POST", r"/questions/" + _SEG + r"/(answer|close|followup|project|topic|review|export)", post_question_action),
	("PATCH", r"/settings", patch_settings),
	("PUT", r"/providers/" + _SEG + r"/quota", put_quota),
	("DELETE", r"/providers/" + _SEG + r"/quota", delete_quota),
	("POST", r"/providers/" + _SEG + r"/context-limits", post_context_limits),
	("POST", r"/providers/" + _SEG + r"/context-limits-seen", post_context_limits_seen),
	("POST", r"/notes/" + _SEG + r"/comments", post_note_comment),
	("GET", r"/inbox", get_inbox),
	("GET", r"/compactions", get_compactions),
	("GET", r"/agents/" + _SEG + r"/output", get_agent_output),
	("GET", r"/agents/" + _SEG + r"/messages", get_agent_messages),
	("POST", r"/agents/" + _SEG + r"/messages", post_agent_message),
	("GET", r"/sqlite/databases/(.+)", get_database),
	("GET", r"/index/(code|docs)", get_index),
	("GET", r"/index/(code|docs)/status", get_index_status),
	("POST", r"/index/(code|docs)/update", post_index_update),
	("GET", r"/kit/update", get_kit_update),
	("POST", r"/kit/upgrade", post_kit_upgrade),
	("POST", r"/server/(restart|shutdown)", post_server_action),
)
_NEEDS_HANDLER = (post_note_comment, post_server_action, post_kit_upgrade, post_index_update, post_question_open_path)


def _match(method, route):
	"""(function, path args) for METHOD and ROUTE (path after the prefix); 404 or 405 ApiError when nothing matches."""
	allowed = []
	for verb, pattern, fn in ROUTES:
		m = re.fullmatch(pattern, route)
		if m:
			if verb == method:
				return fn, m.groups()
			allowed.append(verb)
	if allowed:
		raise ApiError(405, "method_not_allowed", method + " is not allowed here", {"Allow": ", ".join(sorted(set(allowed)))})
	raise ApiError(404, "not_found", "no such API resource")


def _send(handler, status, body, content_type, headers=None):
	"""Write one complete response."""
	handler.send_response(status)
	handler.send_header("Content-Type", content_type)
	handler.send_header("Content-Length", str(len(body)))
	handler.send_header("Cache-Control", "no-store")
	handler.send_header("X-Content-Type-Options", "nosniff")
	for key, value in (headers or {}).items():
		handler.send_header(key, value)
	handler.end_headers()
	if body:
		handler.wfile.write(body)


def _send_json(handler, status, payload, headers=None):
	"""Write PAYLOAD as compact JSON."""
	_send(handler, status, json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8"), "application/json; charset=utf-8", headers)


def _send_error(handler, err):
	"""Write the error envelope of ERR."""
	error = {"code": err.code, "message": err.message}
	if err.dropped:
		error["dropped"] = err.dropped
	_send_json(handler, err.status, {"ok": False, "error": error}, err.headers)


def _serve_page(handler, route):
	"""GET /v2/dashboard (the page), the redirects to it and /v2/assets/<file>."""
	if route in REDIRECT_PATHS:
		_send(handler, 302, b"", "text/plain; charset=utf-8", {"Location": PAGE_PATH})
		return
	if route == PAGE_PATH:
		name, ctype = "index.html", "text/html; charset=utf-8"
	else:
		name = route[len(ASSET_PREFIX):]
		ctype = ASSET_TYPES.get(name)
		if ctype is None:
			raise ApiError(404, "not_found", "no such asset")
	version, files = _page_assets()
	if name not in files:
		raise ApiError(404, "not_found", "asset missing: " + name)
	body = files[name]
	if name == "index.html":	# the static title gets the project name, so that tabs of several projects differ without the script
		import html
		project = D.P.home_project_name(D.M.PROJECT, D.M.CONFIG)
		if project and project.encode("utf-8") not in body.split(b"</title>")[0]:
			body = body.replace(b"<title>", ("<title>%s · " % html.escape(project)).encode("utf-8"), 1)
		settings = json.dumps(get_view_settings(None, None), separators=(",", ":")).replace("<", "\\u003c")
		body = body.replace(b'id="view-settings">{}', b'id="view-settings">' + settings.encode("ascii"), 1)
		stamp = version.encode("ascii")
		body = body.replace(b'name="smk-page-version" content=""', b'name="smk-page-version" content="' + stamp + b'"', 1)
		for asset in ASSET_TYPES:
			url = (ASSET_PREFIX + asset).encode("ascii")
			body = body.replace(url + b'"', url + b'?v=' + stamp + b'"', 1)
	_send(handler, 200, body, ctype, {"Referrer-Policy": "no-referrer"})


def _read_body(handler):
	"""Parsed JSON object body of a write ({} when empty); 400/413/415 ApiError on a bad body."""
	try:
		length = int(handler.headers.get("Content-Length") or "0")
	except ValueError:
		raise ApiError(400, "bad_request", "invalid Content-Length")
	if length < 0 or length > MAX_BODY:
		raise ApiError(413, "too_large", "body must be at most %d bytes" % MAX_BODY)
	if length == 0:
		return {}
	if (handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower() != "application/json":
		raise ApiError(415, "unsupported_media_type","Content-Type must be application/json")
	try:
		data = json.loads(handler.rfile.read(length).decode("utf-8"))
	except (ValueError, UnicodeDecodeError):
		raise ApiError(400, "bad_request", "invalid JSON body")
	if not isinstance(data, dict):
		raise ApiError(400, "bad_request", "JSON object required")
	return data


def handle(handler, method, ctx):
	"""Answer one request for the v2 page or API. CTX: server_id, command, write_lock, restarting, shutting_down.

	The caller has already checked the Host header. After a successful restart or shutdown the server is stopped here."""
	split = urllib.parse.urlsplit(handler.path)
	route = split.path
	try:
		if not owns(route):
			raise ApiError(404, "not_found", "not found")
		if not route.startswith(PREFIX):
			if method != "GET":
				raise ApiError(405, "method_not_allowed", "the page is read-only", {"Allow": "GET"})
			_serve_page(handler, route)
			return
		fn, args = _match(method, route[len(PREFIX):] or "/")
		index = fn in (get_index, get_index_status, post_index_update)
		if index and (len(split.query) > MAX_BODY or (method != "GET" and split.query)):
			raise ApiError(400, "bad_request", "invalid index query string")
		if method == "GET":
			query = urllib.parse.parse_qs(split.query, keep_blank_values=index or fn in (get_question_picture, get_question_file))
			data = fn(ctx, query, *args)
			if fn in (get_question_picture, get_question_file):
				status, body, mime = (200, *data) if fn is get_question_picture else data
				_send(handler, status, body, mime, {"Cross-Origin-Resource-Policy": "same-origin"})
				return
			plain = fn is get_index and query.get("format") == ["text"]
			if plain:
				data = data["text"]
			ver = version_of(data)
			if handler.headers.get("If-None-Match") == ver:
				_send(handler, 304, b"", "text/plain; charset=utf-8" if plain else "application/json; charset=utf-8", {"ETag": ver})
				return
			if plain:
				_send(handler, 200, data.encode("utf-8"), "text/plain; charset=utf-8", {"ETag": ver})
				return
			_send_json(handler, 200, {"ok": True, "data": data, "version": ver}, {"ETag": ver})
			return
		origin = handler.headers.get("Origin") or ""
		port = handler.server.server_port
		if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
			raise ApiError(403, "forbidden", "cross-origin request blocked")
		body = _read_body(handler)
		call_ctx = dict(ctx)
		with _index_write() if fn is post_index_update else ctx["write_lock"]:
			if ctx["restarting"].is_set():
				raise ApiError(409, "conflict", "dashboard is restarting")
			extra = {"handler": handler} if fn in _NEEDS_HANDLER else {}
			status, data = fn(call_ctx, body, *args, **extra)
			if fn is not patch_view_settings:
				_invalidate()
			_send_json(handler, status, {"ok": True, "data": data})
			after = call_ctx.get("after")
			if after:
				handler.wfile.flush()
				ctx["restarting"].set()	# rejects further writes; shutting_down also suppresses the re-exec
				if after == "shutdown":
					ctx["shutting_down"].set()
					threading.Thread(target=handler.server.shutdown, daemon=True).start()
				else:
					handler.server.shutdown()
	except ApiError as err:
		_send_error(handler, err)
	except Exception as ex:	# a bad state value must answer with a JSON error, not a closed connection
		try:
			_send_error(handler, ApiError(500, "internal_error", "%s: %s" % (type(ex).__name__, ex)))
		except Exception:
			pass
