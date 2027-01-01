"""Token usage and progress per task for the task rows."""
import json
import operator
import os
import pickle
from collections import deque
import time

from smk.base import timefmt
from smk.dashboard import metrics_runs
from smk.dashboard import shared
from smk.dashboard import snapshot_cache


FINISHED_PROCS_MAX = 50	# finished process and agent rows kept beside the running ones


def _load_task_progress_db(agents=None):
	"""Read progress and at most 20 recent updates per task through the same revision."""
	progress = shared.ledger.progress
	if shared.TP is None:
		return {}, {}
	now = time.time()
	state = progress.load()
	rows = progress.rows(state)
	if callable(getattr(shared.TP, "current_progress", None)):
		rows = shared.TP.current_progress(rows, shared.M, agents)
	views = {r["task_id"]: shared.TP.compute_view(r, now=now) for r in rows}
	return views, _recent_history(state)


_HISTORY = (None, None)	# ledger state, its progress reports per task: valid while the ledger returns the same state


def _recent_history(state):
	"""The progress reports up to STATE; the sealed history is read again only for another state."""
	global _HISTORY
	seen, history = _HISTORY
	if seen is not state:
		history = _progress_history(state.n)
		_HISTORY = state, history
	return {n: [dict(entry) for entry in entries] for n, entries in history.items()}


def _history_entry(r):
	"""One progress report as the task dialog shows it."""
	return {
		"time": timefmt.format_local(r["updated_at"], "%Y-%m-%d %H:%M"),
		"actor": r.get("updated_by") or "", "state": r.get("state") or "",
		"progress_pct": r.get("progress_pct"), "est_seconds": r.get("est_seconds"),
		"remaining_seconds": r.get("remaining_seconds"), "note": r.get("note") or "",
	}


def _progress_history(through, tid=None):
	"""Return the latest twenty progress reports per requested task."""
	if tid is None:
		return shared.ledger.progress.latest(through, _history_entry)
	history = deque(maxlen=20)
	for r in shared.ledger.progress.history(tid=tid, through=through):
		history.appendleft(_history_entry(r))
	return {tid: list(history)} if history else {}


def _infer_provider_from_model(model_name):
	"""Provider id of a model name (shared inference in providers/__init__.py); '' when unknown."""
	return shared.P.infer_provider_from_model(model_name)


_TIER_RANK = {"light": 1, "mid": 2, "top": 3, "deep": 4}


def _model_tier(model, provider=None):
	"""light/mid/top/deep for a model name via the provider tier maps; '' when unknown."""
	name = str(model or "").strip().lower()
	if not name or name == "?":
		return ""
	provs = [provider] if provider in shared.P.PROVIDERS else []
	inferred = _infer_provider_from_model(name)
	provs += [x for x in (inferred,) if x in shared.P.PROVIDERS and x not in provs]
	provs += [x for x in shared.P.PROVIDERS if x not in provs]
	try:
		tiers = shared.P.model_tiers(shared.M.CONFIG, None)
		for tier in ("top", "deep"):
			if name == tier:
				return tier
		for pid in provs:
			t = tiers.get(pid) or {}
			if name in (str(t.get("mid") or "").lower(),):
				return "mid"
			if name == str(t.get("light") or "").lower():
				return "light"
			if name == str(t.get("deep") or "").lower() and name != str(t.get("top") or "").lower():
				return "deep"
			if name == str(t.get("top") or "").lower():
				return "top"
		prem = shared.P.premium_tier(name, provs[0] if provs else shared.P.DEFAULT_PROVIDER, tiers)
		if prem:
			return prem
	except Exception:
		pass
	return shared.P.family_tier(name) or ("mid" if "mid" in name else "")


def _charge_origin(ev):
	"""Return "measured" for a charge built from a linked run's transcript stats, "replaced" for a ledger charge a linked run
	superseded (its amount is zeroed), otherwise "ledger" (a numeric or absent amount that the ledger itself recorded)."""
	if ev.get("_run_source") == "measured" or "_run_usd" in ev:
		return "measured"
	return "replaced" if ev.get("_run_replaced") else "ledger"


_USAGE = (None, b"")	# (what the task usage was computed from, the pickled result)


def _usage_inputs(stats_sig):
	"""Everything _collect_task_usage_by_id reads: the signature of the statistics file STATS_SIG, the run logs, the registry, the master
	lock, the saved settings, the price and model tables, and the records of the ledger it uses: the facts of the tasks, and the runs with
	their measurements, also those not charged to a task. A changed record is another object; a write to a question changes none of them."""
	from smk.ledger import revisions, store
	state = shared.M.STATE
	files = snapshot_cache._file_sig(os.path.join(state, "codex-runs.jsonl"), os.path.join(state, "agent-runs.jsonl"), shared.M.PROCS,
	                                 shared.M.LOCK, os.path.join(state, "general-settings.json"))
	config = json.dumps([shared.M.CONFIG.get("pricing"), shared.M.CONFIG.get("model_tiers")], sort_keys=True, default=str)
	tasks = [fact for fact in store.shared_facts()[1] if fact["kind"] == "t" and fact["event"] != "watermark"]
	return stats_sig, files, config, tasks, [value for key, value in revisions.load(shared.M.LEDGER).values.items() if key.startswith("R:")]


def cached_task_usage(stats_rows, stats_sig):
	"""_collect_task_usage_by_id of the statistics file, computed again only when one of its inputs changed; each caller gets its
	own copy. STATS_SIG is the signature taken before STATS_ROWS was read."""
	global _USAGE
	try:
		inputs = _usage_inputs(stats_sig)
	except Exception:
		return _collect_task_usage_by_id(stats_rows=stats_rows)
	seen, blob = _USAGE
	if seen is not None and seen[:3] == inputs[:3] and all(len(a) == len(b) and all(map(operator.is_, a, b)) for a, b in zip(seen[3:], inputs[3:])):
		return pickle.loads(blob)
	usage = _collect_task_usage_by_id(stats_rows=stats_rows)
	_USAGE = inputs, pickle.dumps(usage, pickle.HIGHEST_PROTOCOL)
	return usage


def _collect_task_usage_by_id(stats_rows=None, *, events=None, runs=None):
	"""Return {task_id: {completed_model, completed_provider, completed_session, tokens_total, ...}}
	combining explicit ledger `tokens`/`done` events with session-stats.jsonl correlation."""
	if stats_rows is None:
		stats_rows = shared.reporting.jsonl(os.path.join(shared.M.STATE, "session-stats.jsonl"))
	pricing = shared.M.CONFIG.get("pricing")

	# Group stats rows by session UUID (and 8-char prefix used by master session names like agy-bc0f9e5b / master-672f0f1b)
	sess_by_key = {}
	for r in (stats_rows or []):
		if not isinstance(r, dict):
			continue
		sid = str(r.get("session") or "").strip()
		if not sid:
			continue
		keys = [sid]
		if len(sid) > 8 and not shared.P.has_session_prefix(sid):	# a prefix all sessions of a host share: no 8-char alias; an exact 8-char id is its own key
			keys.append(sid[:8])
		kind = str(r.get("kind") or "")
		rmodel = str(r.get("model") or "").strip()
		rprov = str(r.get("provider") or "").strip().lower()
		tin = int(r.get("total_in") or 0)
		tfresh = int(r.get("fresh") or 0)
		tout = int(r.get("output") or 0)
		tusd = float(shared.P.estimate_usd(r, pricing) or 0.0)
		for k in keys:
			agg = sess_by_key.setdefault(k, {
				"total_in": 0, "fresh": 0, "output": 0, "est_usd": 0.0,
				"session_model": "", "session_provider": "", "fallback_model": "", "fallback_provider": "",
			})
			agg["total_in"] += tin
			agg["fresh"] += tfresh
			agg["output"] += tout
			agg["est_usd"] += tusd
			shared.P.mark_unpriced(agg, shared.P.unpriced(r, pricing))
			if kind == "session":
				if rmodel:
					agg["session_model"] = rmodel
				if rprov:
					agg["session_provider"] = rprov
			else:
				if rmodel and not agg["fallback_model"]:
					agg["fallback_model"] = rmodel
				if rprov and not agg["fallback_provider"]:
					agg["fallback_provider"] = rprov

	def _match_session(sess_name):
		"""Find the aggregated session-stats of a session name: exact id, trailing id part, or 8-character prefix; None when unknown."""
		s = str(sess_name or "").strip()
		if not s:
			return None
		if s in sess_by_key:
			return sess_by_key[s]
		tail = s.rsplit("-", 1)[-1] if "-" in s else s
		if len(tail) >= 6 and tail in sess_by_key:
			return sess_by_key[tail]
		if len(s) >= 8 and not shared.P.has_session_prefix(s) and s[:8] in sess_by_key:
			return sess_by_key[s[:8]]
		return None

	# Read ledger events (kind == "t")
	try:
		evs = shared.ledger.ledger_events(False) if events is None else events
	except Exception:
		evs = []
	if not evs and events is None:
		try:
			evs = shared.reporting.jsonl(shared.ledger.ledger_path())
		except Exception:
			evs = []

	if stats_rows or evs:
		ledger_rows = shared.reporting.jsonl(shared.M.LEDGER) if runs is None else runs
		links = metrics_runs._run_links(stats_rows, ledger_rows)
		labels, matched = metrics_runs._match_token_runs(stats_rows, ledger_rows, links)
		evs = metrics_runs._task_events_with_run_tokens(evs, ledger_rows, matched, stats_rows, labels, links)
		evs = metrics_runs._task_events_with_run_seconds(evs)

	per_task = {}
	for ev in evs:
		if not isinstance(ev, dict) or ev.get("kind") != "t":
			continue
		try:
			tid = int(ev.get("id"))
		except Exception:
			continue
		st = per_task.setdefault(tid, {
			"done_ev": None,
			"tokens": 0,
			"seconds": 0,
			"models": {},
			"agents": [],
			"charges": [],
			"ledger_tokens": 0,
			"measured_tokens": 0,
			"ledger_charges": 0,
			"measured_runs": 0,
			"ledger_known": False,
			"paused_at": None,
			"resumed_at": None,
			"latest_agent_start": None,
		})
		etype = ev.get("event")
		if etype == "done":
			st["done_ev"] = ev
		elif etype == "reopen":
			st["done_ev"] = None
		elif etype == "pause" or (etype == "status" and str(ev.get("text") or "").lower().startswith("paused")):
			st["paused_at"] = shared.ledger.epoch(ev.get("ts"))
		elif etype == "resume":
			st["paused_at"] = None
			st["resumed_at"] = shared.ledger.epoch(ev.get("ts"))
		elif etype == "tokens":
			tok = int(ev.get("tokens") or 0)
			sec = int(ev.get("seconds") or 0)
			st["tokens"] += tok
			st["seconds"] += sec
			origin = _charge_origin(ev)
			if origin == "measured":
				st["measured_tokens"] += tok
				st["measured_runs"] += 1
			elif origin == "ledger":
				st["ledger_tokens"] += tok
				st["ledger_known"] = st["ledger_known"] or ev.get("tokens") is not None
				st["ledger_charges"] += 1 if tok else 0
			if tok or "_run_usd" in ev:
				st["charges"].append(ev)
			mk = str(ev.get("model_id") or ev.get("model") or "").strip()
			if mk and tok > 0:
				st["models"][mk] = st["models"].get(mk, 0) + tok
			elif mk and mk not in st["models"]:
				st["models"][mk] = 0
			ag = str(ev.get("agent") or "").strip()
			if ag and ag not in st["agents"]:
				st["agents"].append(ag)
			if ag and sec > 0 and (ended := shared.ledger.epoch(ev.get("ts"))) is not None:
				start = ended - int(ev.get("total_seconds") or sec)
				st["latest_agent_start"] = max(st["latest_agent_start"] or start, start)

	done_per_session = {}
	for tid, st in per_task.items():
		dev = st["done_ev"]
		if dev and dev.get("session"):
			sn = str(dev["session"]).strip()
			done_per_session[sn] = done_per_session.get(sn, 0) + 1

	try:
		agent_time = shared.ledger.task_token_summary(evs)	# T75: union of agent intervals (elapsed) and active time (idle gaps removed)
	except Exception:
		agent_time = {}
	tiers = {}	# (model, provider) -> tier: the tier maps are parsed once per collection, not once per task row

	def tier_of(model, provider=None):
		"""_model_tier, computed once per name in this collection."""
		if (model, provider) not in tiers:
			tiers[model, provider] = _model_tier(model, provider)
		return tiers[model, provider]

	out = {}
	for tid, st in per_task.items():
		dev = st["done_ev"] or {}
		done_sess = str(dev.get("session") or "").strip()
		sess_info = _match_session(done_sess) if done_sess else None

		# Pick primary model: top token-bearing model in ledger -> explicit done.model -> any ledger model -> matched session model
		explicit_done_model = str(dev.get("model_id") or dev.get("model") or "").strip()
		named_models = [(m, t) for m, t in st["models"].items() if m and m != "?"]
		named_models.sort(key=lambda kv: (-kv[1], kv[0]))
		top_tok_model = named_models[0][0] if (named_models and named_models[0][1] > 0) else ""
		any_tok_model = named_models[0][0] if named_models else ""
		sess_model = (sess_info.get("session_model") or sess_info.get("fallback_model") or "") if sess_info else ""
		completed_model = top_tok_model or explicit_done_model or any_tok_model or sess_model
		# T84: the label shows the linked sub-agent(s) that did the work, not the master that ran t-done.
		completed_by = "master"
		agent_tiers = {}
		if named_models:
			completed_by = "agent"
			ranked = sorted(named_models, key=lambda kv: (-_TIER_RANK.get(tier_of(kv[0]), 0), -kv[1], kv[0]))
			completed_model = ranked[0][0]
			agent_tiers = {m: tier_of(m) for m, _t in ranked}

		explicit_done_prov = str(dev.get("provider") or "").strip().lower()
		sess_prov = (sess_info.get("session_provider") or sess_info.get("fallback_provider") or "") if sess_info else ""
		inferred_prov = _infer_provider_from_model(completed_model)
		completed_provider = inferred_prov or explicit_done_prov or sess_prov

		tokens_total = 0
		tokens_fresh = None
		tokens_output = None
		tokens_est_usd = 0.0
		usage_unpriced = {}
		tokens_source = "none"
		tokens_session_tasks = 0
		tokens_models = dict(st["models"])

		if st["tokens"] > 0 or any("_run_usd" in ev for ev in st["charges"]):
			tokens_total = st["tokens"]
			if st["measured_runs"]:
				tokens_source = "mixed" if st["ledger_charges"] else "run"
			else:
				tokens_source = "ledger"
			if all("_run_usd" in ev for ev in st["charges"]):
				tokens_fresh = tokens_total
				tokens_output = sum(ev.get("_run_output", 0) for ev in st["charges"])
			tokens_est_usd = round(max(0.0, sum(
				ev["_run_usd"] if "_run_usd" in ev else shared.P.estimate_usd(
					{"model": ev.get("model_id") or ev.get("model") or completed_model, "input": ev.get("tokens"), "ts": ev.get("ts")}, pricing)
				for ev in st["charges"])), 4)
			for ev in st["charges"]:
				shared.P.mark_unpriced(usage_unpriced, ev.get("_run_unpriced") if "_run_usd" in ev else shared.P.unpriced(
					{"model": ev.get("model_id") or ev.get("model") or completed_model, "input": ev.get("tokens")}, pricing), "tokens_unpriced")
		elif not st["ledger_known"] and sess_info and (sess_info["total_in"] > 0 or sess_info["output"] > 0):	# an explicit ledger zero is not replaced by an estimate
			k = max(1, done_per_session.get(done_sess, 1))
			tokens_total = (sess_info["total_in"] + sess_info["output"]) // k
			tokens_fresh = sess_info["fresh"] // k
			tokens_output = sess_info["output"] // k
			tokens_est_usd = round(sess_info["est_usd"] / k, 4)
			shared.P.mark_unpriced(usage_unpriced, sess_info.get("unpriced"), "tokens_unpriced")
			tokens_source = "session" if k == 1 else "session-share"
			tokens_session_tasks = k
			if not tokens_models and completed_model:
				tokens_models = {completed_model: tokens_total}

		out[tid] = {
			"completed_by": completed_by,
			"completed_tier": tier_of(completed_model, completed_provider),
			"completed_agent_tiers": agent_tiers,
			"completed_model": completed_model,
			"completed_provider": completed_provider,
			"completed_session": done_sess,
			"tokens_total": int(tokens_total),
			"tokens_fresh": tokens_fresh,
			"tokens_output": tokens_output,
			"tokens_est_usd": tokens_est_usd,
			**usage_unpriced,
			"tokens_source": tokens_source,
			"tokens_session_tasks": tokens_session_tasks,
			"tokens_known": tokens_source != "none" or st["ledger_known"],
			"tokens_ledger": int(st["ledger_tokens"]),
			"tokens_measured": int(st["measured_tokens"]),
			"tokens_runs": int(st["measured_runs"]),
			"tokens_models": tokens_models,
			"tokens_agents": list(st["agents"]),
			"tokens_seconds": int(st["seconds"]),
			"agent_elapsed_s": (agent_time.get(tid) or {}).get("elapsed"),
			"agent_active_s": (agent_time.get(tid) or {}).get("active"),
			"paused_at": st["paused_at"],
			"resumed_at": st["resumed_at"],
			"worked_after_pause": (st["paused_at"] is not None and st["latest_agent_start"] is not None
			                       and st["latest_agent_start"] > st["paused_at"]),
		}
	return out


def _apply_task_usage(item, usage):
	"""Copy the completing model, provider, session and token figures of a task's usage into the task item."""
	u = usage or {}
	item["completed_model"] = str(u.get("completed_model") or "")
	item["completed_by"] = str(u.get("completed_by") or "")
	item["completed_tier"] = str(u.get("completed_tier") or "")
	item["completed_agent_tiers"] = dict(u.get("completed_agent_tiers") or {})
	item["completed_provider"] = str(u.get("completed_provider") or "")
	item["completed_session"] = str(u.get("completed_session") or "")
	item["tokens_total"] = int(u.get("tokens_total") or 0)
	item["tokens_fresh"] = u.get("tokens_fresh")
	item["tokens_output"] = u.get("tokens_output")
	item["tokens_est_usd"] = float(u.get("tokens_est_usd") or 0.0)
	shared.P.mark_unpriced(item, u.get("tokens_unpriced"), "tokens_unpriced")
	item["tokens_source"] = str(u.get("tokens_source") or "none")
	item["tokens_session_tasks"] = int(u.get("tokens_session_tasks") or 0)
	item["tokens_known"] = bool(u.get("tokens_known"))
	item["tokens_ledger"] = int(u.get("tokens_ledger") or 0)
	item["tokens_measured"] = int(u.get("tokens_measured") or 0)
	item["tokens_runs"] = int(u.get("tokens_runs") or 0)
	item["tokens_models"] = dict(u.get("tokens_models") or {})
	item["tokens_agents"] = list(u.get("tokens_agents") or [])
	item["tokens_seconds"] = int(u.get("tokens_seconds") or 0)
	item["agent_elapsed_s"] = u.get("agent_elapsed_s")
	item["agent_active_s"] = u.get("agent_active_s")


def _task_excerpt(item, result=None):
	"""Short user-facing notes only. No log or transcript reads."""
	if result is not None:
		return str(result or item.get("note") or "").strip()[:600]
	if item.get("state") not in ("in_progress", "review", "blocked", "paused"):
		return ""
	notes = []
	for row in [item] + item.get("history", []):
		if row.get("state") == "done":
			break
		note = str(row.get("note") or "").strip()
		if note and note not in notes:
			notes.append(note)
		if len(notes) == 3:
			break
	if not notes and item.get("ledger_status"):
		notes.append(item["ledger_status"])
	return "\n".join(reversed(notes))[-600:]


def _apply_started_progress(item, worker_start=None, durations=None):
	"""Mark a task whose work began (`started`) and, when nobody gave an estimate or a percentage, show a bar from the median time of
	similar finished tasks (progress_source "similar"). A typed estimate or percentage is never replaced; nothing is stored."""
	state, elapsed = item.get("state"), int(item.get("elapsed_seconds") or 0)
	item["started"] = state in ("in_progress", "review") or (state in ("paused", "blocked", "prerelease", "postrelease") and (elapsed > 0 or item.get("progress_source") != "none"
	                                                                                           or any(h.get("state") in ("in_progress", "review") for h in item.get("history") or ())))
	item["est_source"] = "typed" if item.get("est_seconds") else ""
	if item["started"] and not item.get("est_seconds") and item.get("progress_source") == "none":
		try:
			est, scope = shared.reporting.similar_estimate(item.get("project"), item.get("category"), rows=durations)
		except Exception:
			return
		if worker_start and state == "in_progress":
			# Earlier attempts count towards total time, but not towards the current run's fallback bar.
			elapsed = min(elapsed, max(0, int(time.time() - worker_start)))
			item["progress_elapsed_seconds"] = elapsed
			if est < shared.reporting.SIMILAR_DEFAULT_SECONDS:
				est, scope = shared.reporting.SIMILAR_DEFAULT_SECONDS, "default"
		item.update(est_seconds=est, est_source="similar", est_scope=scope, progress_source="similar", remaining_seconds=None if state != "in_progress" else max(0, est - elapsed))
		item["progress_pct"] = max(0, min(99, int(round(elapsed * 100.0 / est))))
	item["over_estimate"] = bool(item["started"] and item.get("est_seconds") and elapsed >= int(item["est_seconds"]) and state != "done")
