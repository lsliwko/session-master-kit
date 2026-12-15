"""Dashboard REST API v2 and the /v2/dashboard page.

Resource-oriented JSON over the data and actions of dashboard.py: one envelope for every answer, ETag/If-None-Match on every
read, per-panel reads (and one aggregate read that returns only the panels that changed), HTTP verbs for actions. The page
at /v2/dashboard (assets/v2/) is a thin client of this API. Reference: DASHBOARD-API.md in the kit repository.

dashboard.py binds this module once (`bind(dashboard_module)`) and routes every path for which `owns(path)` is true here.
"""
import hashlib
import html
import json
import os
import re
import subprocess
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
TASK_LIST_OMIT = ("history", "fields", "task")	# long fields: served by GET /tasks/{id} only
SETTINGS_KEYS = ("enabled_providers", "follow_master_only", "quota_thresholds", "model_tiers", "provider_rules",
                 "delegation_instructions", "apply_default_rules")

D = None	# the dashboard module (bound by dashboard.py)
_MEMO = {"lock": threading.Lock(), "at": 0.0, "snap": None, "writes": 0, "live_lock": threading.Lock(), "live_at": 0.0, "live": None}


class ApiError(Exception):
	"""An API failure: HTTP status, machine-readable code and a message for people."""

	def __init__(self, status, code, message, headers=None):
		"""Keep the HTTP status, error code, message and optional extra response headers."""
		Exception.__init__(self, message)
		self.status, self.code, self.message, self.headers = status, code, message, headers or {}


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

def _memo(name, at):
	"""The reused snapshot NAME ("snap" or "live") while it is younger than SNAPSHOT_MAX_AGE_S, else None. The caller holds the lock."""
	return _MEMO[name] if _MEMO[name] is not None and time.time() - _MEMO[at] < SNAPSHOT_MAX_AGE_S else None


def _snapshot():
	"""The dashboard snapshot, reused for SNAPSHOT_MAX_AGE_S so one refresh round computes it once. The live part read just before
	is not collected again."""
	with _MEMO["lock"]:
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
	if rem is None:
		details = ["24h: %s ($%s)" % (fmt_k(u24), format(usd24, ",.2f")), "7d: %s ($%s)" % (fmt_k(u7), format(usd7, ",.2f"))]
		if q.get("source") in (None, "", "none", "local-stats"):
			details.append("No local quota source (plan limit unknown; usage from session ledgers)")
		if q.get("recovered_note"):
			details.append(str(q["recovered_note"]))
		return {"known": False, "used_pct": None, "left_pct": None, "color": "secondary",
		        "label": "7d: " + fmt_k(u7) if u7 > 0 else "no limit set", "details": details}
	used = round(max(0.0, min(100.0, 100.0 - float(rem))), 1)
	label = "%.0f%% used · %.0f%% left" % (used, float(rem))
	if status in ("exhausted", "low"):
		label = status.upper() + " · " + label
	details = []
	windows = q.get("windows") or []
	if len(windows) > 1:
		details.append(" / ".join("%s: %.0f%% used" % (w.get("window") or "", float(w.get("used_pct") or 0)) for w in windows))
	elif q.get("window"):
		details.append("Window: " + str(q["window"]))
	for key, name in (("plan", "Plan"), ("resets_at", "Resets")):
		if q.get(key):
			details.append("%s: %s" % (name, q[key]))
	if u7 > 0:
		details.append("7d: %s ($%s)" % (fmt_k(u7), format(usd7, ",.2f")))
	if q.get("source"):
		details.append(str(q["source"]))
	color = "danger" if status == "exhausted" else ("warning" if status == "low" else "success")
	return {"known": True, "used_pct": used, "left_pct": round(float(rem), 1), "color": color, "label": label, "details": details}


def _panel_providers(snap, _args):
	"""Provider rows in registration order (settings, quota and model views), shared settings and usage per provider."""
	settings = dict(snap.get("general_settings") or {})
	catalog = {pc.get("id"): pc for pc in settings.pop("providers_catalog", None) or []}
	rows = []
	for item in _provider_list():
		pc = dict(catalog.get(item["id"]) or {}, **item)
		pc["models"], pc["models_note"] = _models_view(pc)
		pc["quota_view"] = _quota_view(pc.get("quota"))
		pc.setdefault("enabled", False)
		rows.append(pc)
	return {"settings": settings, "providers": rows,
	        "by_provider": snap.get("by_provider") or {}, "usage_windows": snap.get("usage_windows") or {}}


def _panel_task_groups(snap, _args):
	"""Token use per task group."""
	return {"rows": snap.get("tokens_by_task_group") or []}


def _panel_agents(snap, _args):
	"""Token use per agent plus the totals over each window."""
	return {"rows": snap.get("tokens_by_agent") or [], "over_window": snap.get("tokens_by_agent_over_window") or {}}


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


def _repo_name():
	"""Folder name of this repository (the project shown for a task without a project); "Unassigned" when it is not known."""
	try:
		return os.path.basename(os.path.realpath(D.M.PROJECT)) or "Unassigned"
	except (AttributeError, TypeError):
		return "Unassigned"


def _task_view(t):
	"""Display parts of a task card: progress (percent, text, source, colour), detail parts, model chips and token chip."""
	fmt_dur, fmt_k = D._view._fmt_dur, D._view._fmt_k
	state, source = t.get("state") or "idle", t.get("progress_source") or "none"
	try:
		pct = max(0, min(100, int(t.get("progress_pct") or 0)))
	except (TypeError, ValueError):
		pct = 0
	overdue, rem, est, init_est = bool(t.get("overdue")), t.get("remaining_seconds"), t.get("est_seconds"), t.get("initial_est_seconds")
	color = ("danger" if overdue or state == "failed" else "warning" if state in ("blocked", "paused", "postrelease")
	         else "success" if state in ("done", "review", "prerelease") else "blue" if state == "in_progress" else "secondary")
	est_txt = fmt_dur(est) if est is not None else "no est"
	if init_est is not None and est is not None and init_est != est:
		est_txt += f" (was {fmt_dur(init_est)})"
	parts = [t.get("project") or _repo_name(), "Est " + est_txt]
	if est and state not in ("done", "failed"):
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
		if overdue and rem is not None:
			parts.append("Overdue +" + fmt_dur(abs(rem)))
		elif rem is not None:
			parts.append("Rem " + fmt_dur(rem))
		if t.get("eta_display") and t["eta_display"] != "—":
			parts.append("ETA " + str(t["eta_display"]))
	if t.get("agent_elapsed_s"):
		active = t.get("agent_active_s")
		parts.append("Agent elapsed " + fmt_dur(t["agent_elapsed_s"]) + " · active " + (fmt_dur(active) if active is not None else "n/a"))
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
	return {"progress": {"pct": pct, "text": "—" if source == "none" and not pct else f"{pct}%", "color": color,
	                     "source": {"explicit": "reported", "time": "estimate-derived"}.get(source, "")},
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
	return {"project": t.get("project") or _repo_name(), "started": started or (("Added " + added + " (no recorded start)") if added else "—"),
	        "started_recorded": bool(started), "completed": completed, "total": total}


def _task_actions(t):
	"""Actions the open task T allows now; a task whose only allowed provider cannot be used has no start."""
	acts = TASK_STATE_ACTIONS.get("waiting" if t.get("waits_for") else t.get("state"), TASK_DEFAULT_ACTIONS)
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
	return {"open": open_, "recent_done": done, "projects": projects}


def _panel_questions(snap, _args):
	"""Open questions."""
	return {"open": [{k: v for k, v in q.items() if k != "fields"} for q in snap.get("questions_detail") or []]}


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
	return {"rows": [dict(path=p, owner=(v or {}).get("owner"), pid=(v or {}).get("pid")) for p, v in sorted(locks.items())]}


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
	buckets = quarter if days == 1 and quarter else D._rollup_token_buckets(hourly, days)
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
	("processes", "Processes", _panel_processes),
	("locks", "File locks", _panel_locks),
	("savings", "Guard savings", _panel_savings),
	("sqlite", "SQLite", _panel_sqlite),
)
_PANEL_BY_ID = {pid: fn for pid, _title, fn in PANELS}
LIVE_PANELS = ("context", "tasks", "questions", "processes", "locks")	# built from the live part alone: a request for only these waits for no statistics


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


def get_meta(ctx, _query):
	"""Page bootstrap data: project, versions, server id, providers, panels and the option lists of every form. Reads no snapshot, so
	the page frame appears at once while the first data collection after a start is still running."""
	return {
		"project": os.path.basename(D.M.PROJECT), "project_key": _project_key(), "kit_version": D.M.kit_version(),
		"server_id": ctx["server_id"], "repository_url": D._view.REPOSITORY_URL,
		"refresh_seconds": D.REFRESH_SECONDS, "providers": _provider_list(),
		"panels": [{"id": pid, "title": title} for pid, title, _fn in PANELS],
		"usage_ranges": [{"id": key, "label": label} for key, label, _d in USAGE_RANGES],
		"task_categories": _task_categories(), "task_priorities": list(TASK_PRIORITIES), "task_outcomes": list(TASK_OUTCOMES),
		"quota_windows": list(QUOTA_WINDOWS),
		"complexity_levels": [{"id": key, "label": label} for key, label in D._COMPLEXITY_LEVELS],
		"has_task_progress": D.TP is not None,
	}


def get_panels(ctx, query):
	"""Aggregate read: ?ids=a,b:arg&known=a:<version>,... -> {server_id, panels: {spec: {version, data} | {version, unchanged}}}. The page
	reloads itself when `server_id` is not the one it was loaded from (restarted or upgraded server)."""
	ids = [s for s in (query.get("ids", [""])[0] or "").split(",") if s] or [pid for pid, _t, _f in PANELS if pid != "usage"]
	if len(ids) > 40:
		raise ApiError(400, "bad_request", "at most 40 panels per request")
	known = {}
	for item in (query.get("known", [""])[0] or "").split(","):
		spec, sep, ver = item.rpartition("=")
		if sep and spec:
			known[spec] = ver
	snap = _live_snapshot() if all(spec in LIVE_PANELS for spec in ids) else _snapshot()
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
	return {"generated_at": snap.get("generated_at"), "server_id": ctx.get("server_id"), "panels": panels}


def get_panel(_ctx, _query, spec):
	"""One panel's data."""
	return panel_data(_snapshot(), urllib.parse.unquote(spec))


def get_usage(_ctx, query):
	"""Token usage of ?range=24h|7d|14d|30d&provider=all|<provider id>."""
	return _usage(_snapshot(), [query.get("range", ["24h"])[0], query.get("provider", ["all"])[0]])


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
	task, is_open = _find_task(_live_snapshot(), tid)
	try:
		trace = D.M._submod("task_trace").trace(int(task.get("id")))
	except Exception:
		trace = None
	return dict(task, open=is_open, trace=trace, view=_task_view(task), actions=_task_actions(task) if is_open else ["reopen"], times=_task_times(task, _done_epochs()),
	            cli=f'python3 -I session-master-kit/master.py t-est {task.get("id")} --state in_progress --pct 50 --remaining 30m --by agent-name --note "milestone"')


def get_tasks(_ctx, _query):
	"""Open and recently completed tasks (list form)."""
	return _panel_tasks(_live_snapshot(), [])


def get_question(_ctx, _query, qid):
	"""One open question with its quick answer options and the CLI command that answers it."""
	n = _parse_id(qid, "Q")
	for q in _live_snapshot().get("questions_detail") or []:
		if int(str(q.get("id")).lstrip("Qq") or 0) == n:
			options = []
			for opt in re.findall(r"\([a-z]\)\s*[^()\n;]+", str(q.get("question") or ""), re.I)[:6]:
				options.append(re.sub(r"[?.!,;\s]+$", "", opt.strip()))
			return dict(q, options=options, cli=f'python3 -I session-master-kit/master.py q-answer {n} "answer text"')
	raise ApiError(404, "not_found", "question Q%d not found" % n)


def get_questions(_ctx, _query):
	"""Open questions."""
	return _panel_questions(_live_snapshot(), [])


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
	          "unread": i > cur, "corrupt": bool(p.get("corrupt"))} for i, p in enumerate(posts, 1)]
	counts = {"all": len(items), "unread": len(items) - cur, "read": cur}
	picked = [x for x in items if flt == "all" or (flt == "unread") == x["unread"]]
	total = len(picked)
	return {"items": picked[::-1][:int(raw)], "counts": counts, "total": total, "filter": flt, "limit": int(raw)}


def get_agent_output(_ctx, _query, name):
	"""Recent output lines of a live sub-agent."""
	payload = D.agent_output(urllib.parse.unquote(name))
	if not payload:
		raise ApiError(404, "not_found", "unknown agent")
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
	for db in (_snapshot().get("sqlite") or {}).get("dbs") or []:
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
	                            only_provider=body.get("only_provider") or ""), status=201)


def patch_task(_ctx, body, tid):
	"""Edit a never-started open task; body.version must be the task's edit_version."""
	n = _open_task_or_404(tid)
	return _result(*D._edit_task(n, body.get("title"), body.get("description", ""), body))


def post_task_action(_ctx, body, tid, action):
	"""start | pause | resume | prioritize | reopen | close a task."""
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
	outcome = body.get("outcome") or "done"
	if outcome not in TASK_OUTCOMES:
		raise ApiError(400, "bad_request", "outcome must be one of " + ", ".join(TASK_OUTCOMES))
	return _result(*D._close_task(n, outcome=outcome, result=body.get("result") or ""))


def post_question_action(_ctx, body, qid, action):
	"""answer | close an open question."""
	get_question(None, None, qid)	# 404 for an unknown question
	if action == "answer":
		return _result(*D._answer_question(qid, body.get("answer")))
	return _result(*D._close_question(qid, reason=body.get("reason") or ""))


def patch_settings(_ctx, body):
	"""Change provider settings; only the keys present in the body change."""
	unknown = sorted(set(body) - set(SETTINGS_KEYS))
	if unknown or not body:
		raise ApiError(400, "bad_request", "body needs one or more of " + ", ".join(SETTINGS_KEYS) + (" (unknown: " + ", ".join(unknown) + ")" if unknown else ""))
	ok, payload = D._save_general_settings(**{k: body[k] for k in SETTINGS_KEYS if k in body})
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
	"""Server-control and comment actions: Origin must be this dashboard and body.server_id must match."""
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


# ---- routing ----

_SEG = r"([^/]+)"
ROUTES = (
	("GET", r"/meta", get_meta),
	("GET", r"/panels", get_panels),
	("GET", r"/panels/" + _SEG, get_panel),
	("GET", r"/usage/tokens", get_usage),
	("GET", r"/tasks", get_tasks),
	("POST", r"/tasks", post_task),
	("GET", r"/tasks/" + _SEG, get_task),
	("PATCH", r"/tasks/" + _SEG, patch_task),
	("POST", r"/tasks/" + _SEG + r"/(start|pause|resume|prioritize|reopen|close)", post_task_action),
	("GET", r"/questions", get_questions),
	("GET", r"/questions/" + _SEG, get_question),
	("POST", r"/questions/" + _SEG + r"/(answer|close)", post_question_action),
	("PATCH", r"/settings", patch_settings),
	("PUT", r"/providers/" + _SEG + r"/quota", put_quota),
	("DELETE", r"/providers/" + _SEG + r"/quota", delete_quota),
	("POST", r"/providers/" + _SEG + r"/context-limits", post_context_limits),
	("POST", r"/providers/" + _SEG + r"/context-limits-seen", post_context_limits_seen),
	("POST", r"/notes/" + _SEG + r"/comments", post_note_comment),
	("GET", r"/inbox", get_inbox),
	("GET", r"/agents/" + _SEG + r"/output", get_agent_output),
	("GET", r"/sqlite/databases/(.+)", get_database),
	("GET", r"/kit/update", get_kit_update),
	("POST", r"/kit/upgrade", post_kit_upgrade),
	("POST", r"/server/(restart|shutdown)", post_server_action),
)
_NEEDS_HANDLER = (post_note_comment, post_server_action, post_kit_upgrade)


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
	_send_json(handler, err.status, {"ok": False, "error": {"code": err.code, "message": err.message}}, err.headers)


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
	try:
		with open(os.path.join(ASSET_DIR, name), "rb") as f:
			body = f.read()
	except OSError:
		raise ApiError(404, "not_found", "asset missing: " + name)
	if name == "index.html":	# the static title gets the project name, so that tabs of several projects differ without the script
		import html
		project = os.path.basename(D.M.PROJECT)
		if project and project.encode("utf-8") not in body.split(b"</title>")[0]:
			body = body.replace(b"<title>", ("<title>%s · " % html.escape(project)).encode("utf-8"), 1)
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
		if method == "GET":
			data = fn(ctx, urllib.parse.parse_qs(split.query), *args)
			ver = version_of(data)
			if handler.headers.get("If-None-Match") == ver:
				_send(handler, 304, b"", "application/json; charset=utf-8", {"ETag": ver})
				return
			_send_json(handler, 200, {"ok": True, "data": data, "version": ver}, {"ETag": ver})
			return
		origin = handler.headers.get("Origin") or ""
		port = handler.server.server_port
		if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
			raise ApiError(403, "forbidden", "cross-origin request blocked")
		body = _read_body(handler)
		call_ctx = dict(ctx)
		with ctx["write_lock"]:
			if ctx["restarting"].is_set():
				raise ApiError(409, "conflict", "dashboard is restarting")
			extra = {"handler": handler} if fn in _NEEDS_HANDLER else {}
			status, data = fn(call_ctx, body, *args, **extra)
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
