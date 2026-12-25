"""Per-project view of the snapshot and its full collection."""
import json
import os
import threading
import time

from smk.base import timefmt
from smk.dashboard import metrics_hourly
from smk.dashboard import metrics_output
from smk.dashboard import metrics_sqlite
from smk.dashboard import metrics_usage_rows
from smk.dashboard import metrics_windows
from smk.dashboard import provider_limits
from smk.dashboard import settings
from smk.dashboard import shared
from smk.dashboard import snapshot_cache
from smk.dashboard import snapshot_live
from smk.dashboard import snapshot_parts


def project_snapshot(snapshot, key, panels=None, name=None):
	"""Filter a copy, leaving the shared master and machine gauges intact."""
	if not key or key == "all":
		return snapshot
	registry = shared.M.PROJECTS
	if not name and (not registry or key not in registry.rows):
		raise ValueError("unknown project")

	def wants(*ids):
		"""Keep live requests independent of statistics and database discovery."""
		return panels is None or not panels.isdisjoint(ids)

	def matches(row):
		"""Legacy coordination records belong to the original home."""
		return row.get("project_id", "home") == key

	view = dict(snapshot, _project_id=key)
	def labelled(row, undecided):
		"""Tasks and questions go by their project name; a question nobody has placed yet shows under every project."""
		return matches(row) if not name else row.get("project") == name or undecided and row.get("project") == "(master decides)"

	for field in ("tasks_detail", "recent_done_tasks", "questions_detail", "other_questions"):
		view[field] = [r for r in snapshot.get(field, ()) if labelled(r, "questions" in field)]
	view["procs"] = [r for r in snapshot.get("procs", ()) if matches(r)]
	view["file_locks"] = {p: v for p, v in snapshot.get("file_locks", {}).items() if matches(v)}
	view["tokens_by_agent"] = [r for r in snapshot.get("tokens_by_agent", ()) if r.get("project_id") == key]
	if "sqlite" in snapshot and wants("sqlite"):
		view["sqlite"] = metrics_sqlite._collect_sqlite_stats(project_id=key)
	ctx = snapshot.get("context") or {}
	view["context"] = dict(ctx, subagents=[r for r in ctx.get("subagents", ()) if matches(r)])
	if wants("context") and ("_inbox" in snapshot or "_unread" in snapshot) and (snapshot.get("master") or {}).get("inbox_unread", 0) is not None:
		posts, cursor = snapshot.get("_inbox", ([], 0))
		unread = snapshot.get("_unread", {}).get(key, 0) if "_unread" in snapshot else sum(matches(p) for p in posts[int(cursor or 0):])
		view["master"] = dict(snapshot.get("master") or {}, inbox_unread=unread)
	if wants("savings"):
		view["guard_savings"] = metrics_sqlite._guard_savings(key)
	if wants("usage", "activities", "models", "efficiency", "task-groups", "agents"):
		parts, events, owners = metrics_hourly._project_usage(snapshot.get("_stats_rows", ()), snapshot.get("_usage_events", ()))
		stats, native, ledger = parts[key]["stats"], tuple(parts[key]["native"]), parts[key]["ledger"]
		pricing = shared.M.CONFIG.get("pricing")
		if wants("models"):
			view["model_feedback"] = shared.submod("model_feedback").table(stats_rows=stats, runs=ledger)
		request_windows, rolling = {}, {}
		if wants("usage", "task-groups", "agents", "efficiency"):
			_, hourly = metrics_hourly._collect_hourly_tokens_24h(stats, window_days=30, usage_events=native, project_id=key, owners=owners,
			                                      request_windows=request_windows, rolling_series=rolling)
			report = metrics_hourly._project_windows(parts, events, pricing, key, request_windows, now=rolling.get("now"))
		if wants("usage"):
			for field, series in (
				("token_usage_30d_by_provider", hourly),
				("token_usage_24h_15min_by_provider", metrics_hourly._chart_with_ledger(rolling, "24h", report["ledger_fallback"])),
				("token_usage_7d_by_provider", metrics_hourly._chart_with_ledger(rolling, "7d", report["ledger_fallback"])),
			):
				view[field] = dict(series)
				# A provider picked in All can have no requests in this project.
				for provider in (snapshot.get(field, {}).keys() - view[field].keys()) if "all" in series else ():
					view[field][provider] = [{k: v if k in ("epoch", "hour", "iso") else 0 for k, v in b.items()} for b in series["all"]]
		if wants("task-groups", "agents", "efficiency"):
			view["usage_windows"] = report["windows"]
			view["tokens_by_task_group"] = [dict(row, project_id=key) for row in report["by_task_group"]]
			view["tokens_by_agent"] = report["by_agent"]
			view["tokens_by_agent_over_window"] = report["by_agent_over_window"]
			view["token_totals"] = report["token_totals"]
		if wants("efficiency"):
			view["totals"] = snapshot_parts._usage_totals(stats, metrics_usage_rows._store_usage_totals(native, pricing)["all"], pricing)
		if wants("activities"):
			view["activity_ranges"] = metrics_usage_rows._activity_ranges(stats)
	return view


def _collect_snapshot(live=None):
	"""Build the dictionary the dashboard renders: the live part (LIVE, or collected now) plus token statistics and context gauges.

	Reads the lock, the process registry, the inbox, the file locks and session-stats.jsonl; refreshes the statistics first.
	"""
	ticket = snapshot_cache.source_ticket()
	snapshot_parts._maybe_refresh_stats()
	if live is None:
		live = snapshot_live._collect_live()
	elif snapshot_cache._file_sig(os.path.join(shared.M.STATE, "session-stats.jsonl")) != live["_stats_sig"]:
		live = snapshot_live._with_proc_table(snapshot_live._collect_live)	# refresh task tokens along with the stats
	stats_rows = live["_stats_rows"]
	# What the figures of this snapshot are read from, taken before the reads: the key of its per-project variants.
	sources = (live["_stats_sig"], snapshot_cache._file_sig(shared.M.LEDGER, shared.ledger.ledger_path(), shared.M.PROCS, shared.M.LOCK,
	           *(os.path.join(shared.M.STATE, name) for name in ("agent-runs.jsonl", "codex-runs.jsonl", "copies.json", "guard-savings.jsonl"))))
	lock = live["_lock"]
	# Keep improvement notes in the snapshot so the dashboard panel shares the same consistent render data.
	improvement_notes_detail = snapshot_parts._collect_improvement_notes_detail()
	pricing = shared.M.CONFIG.get("pricing")
	usage_events = metrics_usage_rows._unique_usage_events(stats_rows, metrics_usage_rows._store_usage_events(0))
	store = metrics_usage_rows._store_usage_totals(usage_events, pricing)
	by_provider = store["all"]
	totals = snapshot_parts._usage_totals(stats_rows, by_provider, pricing)
	for row in by_provider.values():
		row.pop("cache_read")
	by_activity = {}
	for r in stats_rows:
		prov = r.get("provider") or shared.P.DEFAULT_PROVIDER
		bp = by_provider.setdefault(prov, {"sessions": 0, "fresh": 0, "total_in": 0, "est_usd": 0.0})
		if r.get("kind") == "review" or r.get("model") in provider_limits._REVIEW_MODELS:
			bp["reviews"] = bp.get("reviews", 0) + 1	# auto-reviews are not sessions
		elif r.get("kind") == "archive_rollup":
			pass	# a rollup of archived rows: its tokens count, it is no session
		else:
			bp["sessions"] += 1
		bp["fresh"] += int(r.get("fresh") or 0)
		bp["total_in"] += int(r.get("total_in") or 0)
		bp["est_usd"] += shared.P.estimate_usd(r, pricing)
		shared.P.mark_unpriced(bp, shared.P.unpriced(r, pricing))
		for act, av in (r.get("activities") or {}).items():
			by_activity[act] = by_activity.get(act, 0) + int(av.get("cost_weight") or 0)

	context_rows, request_windows, rolling = [], {}, {}
	token_usage_30d_all, token_usage_30d_by_prov = metrics_hourly._collect_hourly_tokens_24h(
		stats_rows, window_days=30, agent_rows=context_rows, usage_events=usage_events, request_windows=request_windows, rolling_series=rolling)
	as_of = rolling.get("now")
	context, limits, agent_sources, compactions = snapshot_parts._context_part(live, stats_rows, context_rows)

	def window_breakdowns():
		"""Use the same project links when deduplicating in the combined and filtered views."""
		if shared.M.PROJECTS:
			parts, events, _ = metrics_hourly._project_usage(stats_rows, usage_events)
			return metrics_hourly._project_windows(parts, events, pricing, request_windows=request_windows, now=as_of)
		return metrics_windows._collect_window_breakdowns(metrics_windows._with_request_windows(stats_rows, request_windows, as_of)
		                                  + metrics_hourly._native_runs(usage_events, pricing, now=as_of), now=as_of)

	# The 24 h / 7 d windows move with the clock: a minute bucket is part of the key. Sources: stats, token ledger, task ledger, pricing/category config.
	usage_reports = snapshot_cache._cached_part("window_breakdowns", (
		snapshot_cache._file_sig(os.path.join(shared.M.STATE_DIR, "session-stats.jsonl"), shared.M.LEDGER, shared.ledger.ledger_path(), shared.M.PROCS, shared.M.LOCK,
		          os.path.join(shared.M.STATE, "agent-runs.jsonl"), os.path.join(shared.M.STATE, "codex-runs.jsonl")), hash(usage_events), int(time.time() // 60),
		repr(request_windows), as_of,
		json.dumps([shared.M.CONFIG.get("pricing"), shared.M.CONFIG.get("task_category_hints")], sort_keys=True, default=str)),
		window_breakdowns)
	usage_windows = {key: dict(value) for key, value in usage_reports["windows"].items()}
	task_groups = [dict(row) for row in usage_reports["by_task_group"]]
	token_usage_15min_by_prov = metrics_hourly._chart_with_ledger(rolling, "24h", usage_reports["ledger_fallback"])
	token_usage_7d_by_prov = metrics_hourly._chart_with_ledger(rolling, "7d", usage_reports["ledger_fallback"])

	hourly_all = token_usage_30d_all[-24:]
	hourly_by_prov = {prov: buckets[-24:] for prov, buckets in token_usage_30d_by_prov.items()}
	master_prov = lock.get("provider") or context["provider"] or ""
	general_settings = settings._read_general_settings(master_provider=master_prov, usage_stats=usage_reports["by_provider"], native_providers=by_provider.keys() & store["7d"].keys())
	for card in general_settings.get("providers_catalog") or []:	# the master's card shows the same limit as the Context panel
		if card.get("id") == (master_prov or shared.P.DEFAULT_PROVIDER):
			card["master_context"] = limits["master_context"]
	sqlite_stats = metrics_sqlite._collect_sqlite_stats()
	unread = {}
	if shared.M.PROJECTS:
		posts, cursor = live["_inbox"]
		for post in posts[int(cursor or 0):]:
			owner = post.get("project_id", "home")
			unread[owner] = unread.get(owner, 0) + 1
	self_test = snapshot_parts._provider_self_test(general_settings, stats_rows)
	if self_test.get("changed"):
		improvement_notes_detail = snapshot_parts._collect_improvement_notes_detail()	# the self-test opened or closed notes
	result = {
		**({"_stats_rows": stats_rows, "_usage_events": usage_events, "_unread": unread, "_sources": sources} if shared.M.PROJECTS else {}),
		**{k: v for k, v in live.items() if not k.startswith("_")},
		"generated_at": timefmt.format_local(),
		"general_settings": general_settings,
		"context": context,
		"totals": totals,
		"by_provider": by_provider,
		"by_activity": sorted(by_activity.items(), key=lambda kv: -kv[1])[:30],
		"activity_ranges": metrics_usage_rows._activity_ranges(stats_rows),
		"usage_windows": usage_windows,
		"hourly_tokens_24h": hourly_all,
		"hourly_tokens_24h_by_provider": hourly_by_prov,
		"token_usage_30d_by_provider": token_usage_30d_by_prov,
		"token_usage_24h_15min_by_provider": token_usage_15min_by_prov,
		"token_usage_7d_by_provider": token_usage_7d_by_prov,
		"tokens_by_task_group": task_groups,
		"tokens_by_agent": usage_reports["by_agent"],
		"tokens_by_agent_over_window": usage_reports["by_agent_over_window"],
		"token_totals": usage_reports["token_totals"],
		"improvement_notes_detail": improvement_notes_detail,
		"model_feedback": shared.submod("model_feedback").table(stats_rows=stats_rows),
		"provider_self_test": self_test,
		"sqlite": sqlite_stats,
		"guard_savings": metrics_sqlite._guard_savings(),
	}
	snapshot_cache.publish_sources(ticket, agent_sources, compactions)
	return result


def shared_snapshot(live=None):
	"""10.8.1: single-flight snapshot for the HTTP server: a request that arrives while another request computes a snapshot waits
	for that one and reuses it (N parallel page loads = one computation, not N). Nothing is cached after the computation ends.
	LIVE = live_snapshot() result to build on when this request computes."""
	flight = snapshot_cache._SNAP_FLIGHT
	with flight["lock"]:
		number = snapshot_cache.current_generation()
		ev = flight["events"].get(number)
		leader = ev is None
		if leader:
			ev = flight["events"][number] = threading.Event()
			ev.result, ev.error = None, None
	if not leader:
		if ev.wait(120):
			if ev.error is not None:
				raise ev.error	# the leader's failure is this round's result: followers do not repeat the failing computation
			if ev.result is not None:
				return ev.result
		with snapshot_cache.generation(number):
			return collect_snapshot(live)
	try:
		with snapshot_cache.generation(number):
			ev.result = collect_snapshot(live)
		return ev.result
	except BaseException as ex:
		ev.error = ex
		raise
	finally:
		with flight["lock"]:
			del flight["events"][number]
		ev.set()


def collect_snapshot(live=None):
	"""Assemble live project snapshot from master.json, procs.json, ledger.jsonl, the file claims, and session-stats.jsonl.
	LIVE = a result of live_snapshot() to build on (its parts are not collected again).
	10.8.1: one process-table read for the whole snapshot (was one `ps -p PID` per registry entry on macOS)."""
	if live is not None:	# every PID lookup belongs to the live part
		return _collect_snapshot(live)
	return snapshot_live._with_proc_table(_collect_snapshot)


def agent_output(name):
	"""Return the bounded recent-output payload for the live sub-agent `name`, or None when no such agent is listed."""
	if not name:
		return None
	src = snapshot_cache.source("agent", name)
	if not src:
		shared_snapshot()
		src = snapshot_cache.source("agent", name)
	if not src:
		return None
	return dict(metrics_output.agent_output_tail(src["transcript"], src["status"]), name=name, generated_at=timefmt.format_local())


def compaction_history(key, limit=None):
	"""Compactions of the session KEY ("master" or "agent:<name>") of the context panel, newest first, with a summary; None when
	the session is unknown or its provider keeps no history. LIMIT, when given, caps the entries listed (the summary covers all of them)."""
	src = snapshot_cache.source("compaction", key)
	if not src:
		shared_snapshot()
		src = snapshot_cache.source("compaction", key)
	prov = shared.P.get_provider(shared.P.canonical_provider(src[0])) if src else None
	events = prov.compaction_events(shared.M.PROJECT, src[1], src[2], src[3]) if prov else None
	if not events:
		return None
	entries = []
	for e in events:
		pre, post = e.get("pre_tokens"), e.get("post_tokens")
		known = pre is not None and post is not None
		entries.append(dict(e, reduction_tokens=pre - post if known else None,
		                    reduction_pct=round(100.0 * (pre - post) / pre, 1) if known and pre else None))
	pairs = [e for e in entries if e["reduction_tokens"] is not None]
	summary = {"count": len(entries), "measured": len(pairs),
	           "avg_pre_tokens": round(sum(e["pre_tokens"] for e in pairs) / len(pairs)) if pairs else None,
	           "avg_post_tokens": round(sum(e["post_tokens"] for e in pairs) / len(pairs)) if pairs else None,
	           "total_reduction_tokens": sum(e["reduction_tokens"] for e in pairs) if pairs else None,
	           "approximate": any(e["approximate"] for e in pairs),
	           "kinds": {kind: sum(e["kind"] == kind for e in entries) for kind in ("auto", "self", "manual", "unknown")}}
	entries.reverse()
	return {"session": key, "provider": src[0], "summary": summary, "entries": entries[:limit], "truncated": limit is not None and len(entries) > limit}
