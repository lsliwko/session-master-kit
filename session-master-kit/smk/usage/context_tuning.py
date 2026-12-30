#!/usr/bin/env python3
"""Recommended context limits per provider and role from the session statistics, compaction commands, and compaction safety.

Limit tuning (`master.py context-tune` any time; with the opt-in `context_tuning.enabled` also `main-context-hook.py` once the cached
result is older than `context_tuning.max_age_hours` and the statistics changed). It learns two independent limits per provider, one from
the MASTER sessions and one from the SUB-AGENT sessions (role: session_roles.py), each for all models of the provider together:
  Every request re-reads the whole context from the prompt cache, so the cost of a request grows with the context. Starting over
  resets the context but costs once. For sessions of one model whose useful work starts at W tokens, grows by D tokens per request and
  is restarted at L tokens, the cost per useful request is
      f(L) = r_cr (W + L) / 2  +  c  +  D (R + h r_cr L) / (L - W)
  with r_cr the cache-read price per token, c the per-request cost that does not depend on L (new tokens written to the cache,
  output), R the restart cost in USD apart from the re-reads at L, and h the requests at the full context spent on the restart.
  The limit of a role is one number for every model, so the models are weighted by what they really use:
      F(L) = sum over the models of  N * f(min(L, cap))
  with N the useful requests of the model in the window and cap its window - HOST_MARGIN (the largest context seen when the window is
  unknown). F is in USD, so a model counts by its requests, its context growth and its own rates. The recommendation is the multiple of
  10k with the smallest F between the floor (the smallest limit the host accepts, and twice the start context) and the largest cap.
Restart cost, measured per role:
  Sub-agent: a successor reads the brief and the files again. W = median context after the first `warmup_requests` requests, R = median
  USD of those requests (`start_requests` in session-stats.jsonl; estimated from the start context for rows without it) plus the
  handover output (`handover_tokens`), h = `handover_requests`.
  Master: a compaction. W and R = the same medians over the requests after each recorded compaction (`restarts`) plus the summary output
  (`summary_tokens`), h = 1. With fewer than `min_sessions` recorded compactions: the estimate B + O + S (start context, files read
  again, summary) when `main_context.auto_compact` is on, else a new session, as for a sub-agent.
Inputs are medians over the sessions that ended within the last `window_days` days. Deep-research jobs are left out and only counted. A role
with fewer than `min_sessions` sessions gets no recommendation, only the count.
The tuning only RECOMMENDS: a recompute never changes a limit. A limit changes through apply_role_limits() (the Apply button of the
dashboard, typed values, `master.py context-tune --apply PROVIDER:ROLE`), which writes provider_rules.<provider>.master_context /
agent_context, the values role_limit() reads. `change_threshold` is the share by which a recommendation counts as noticeably different
(`differs`). Every saved recompute appends one line per provider and role to <state>/context-tune-history.jsonl.

Compaction safety: the PreCompact hook (`master.py event-hook`) writes a snapshot of the master role (name, pid, fence token, session
id), the running sub-agents and the handover path to <state>/compact-snapshot.json; SessionStart with source `compact`
(`master.py session-hook`) re-checks the lock and the agent registry and adds them to the compacted context. Providers without a
compact SessionStart (Antigravity) get the same text from `main-context-hook.py` on the next prompt.
Python 3.8+ standard library only; every function fails soft (no exception reaches a hook).
"""
import json
import math
import os
import statistics
import time

from smk.base import reuse
from smk.base import timefmt
from smk.base import platform_compat as PC
from smk.usage import cache_ttl
from smk.usage import session_roles
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TUNED_FILE = "context-limits.json"
TUNED_VERSION = 2	# 2 = one entry per provider and role; files of older kits (one entry per model) are ignored
SEEN_FILE = "context-limits-seen.json"
HISTORY_FILE = "context-tune-history.jsonl"
SNAPSHOT_FILE = "compact-snapshot.json"
COMPACTIONS_FILE = "compactions.jsonl"
LEDGER_FILE = "session-stats.jsonl"
START_REQUESTS = 20	# session-stats.py records the tokens of this many first requests per transcript ("start_requests")
TUNED_ROLES = ("master", "agent")	# the roles with a recommendation; deep research ("research") is a setting only
ROLE_LABELS = {"master": "master", "agent": "sub-agent", "research": "deep research", "review": "review"}

DEFAULT_TUNE = {
	"enabled": False,	# opt-in: the hook recomputes the recommendation when it is stale (context-tune always works)
	"model_windows": {},	# {model id substring: context window} over default_model_windows(); no limit exceeds it
	"window_days": 7,	# rolling window: only sessions that ended in the last N days (0 = all)
	"change_threshold": 0.10,	# a recommendation counts as `differs` from the limit in use beyond this share (nothing moves by itself)
	"min_sessions": 3,	# sessions of one role (all models of the provider) in the window needed for a recommendation
	"min_requests": 20,	# shorter sessions say little about growth and are skipped
	"warmup_requests": 10,	# first requests of a fresh session or after a compaction counted as restart cost, not useful work (1..START_REQUESTS)
	"handover_requests": 3,	# requests at the full context spent on writing the handover before a new session
	"handover_tokens": 3000,	# output tokens of the handover
	"overhead_tokens": 20000,	# O: tokens read again after a restart (only for sessions without recorded warm-up)
	"summary_tokens": 8000,	# S: output tokens of the compaction summary
	"max_age_hours": 24,	# the hook recomputes when the cached result is older than this and the ledger changed
	"history_max_lines": 2000,	# the history file is cut to its newest lines beyond this
}

_REGISTRY = None	# the providers registry: set by the loader (providers/__init__.py) or loaded once by _providers()


def _providers():
	"""Return the providers registry (providers/__init__.py of this folder, loaded once per kit folder), or None when it cannot be loaded."""
	global _REGISTRY
	if _REGISTRY is None:
		try:
			_REGISTRY = _KL.providers(KIT_DIR)
		except Exception:
			return None
	return _REGISTRY


def _provider_attr(provider, attr):
	"""Return the attribute ATTR of the registered provider PROVIDER, or "" for an unknown provider or without the registry."""
	P = _providers()
	prov = P.get_provider(provider) if P is not None else None
	return getattr(prov, attr, "") if prov is not None else ""


def default_model_windows():
	"""Return the context window per model id substring of every registered provider (Provider.MODEL_WINDOWS, merged).

	The longest matching key wins; config `context_tuning.model_windows` overrides it. Unknown models: no cap.
	"""
	P = _providers()
	out = {}
	for prov in (P.iter_providers() if P is not None else ()):
		out.update(prov.MODEL_WINDOWS)
	return out


def compact_setting(provider):
	"""Return where PROVIDER sets its native auto-compaction threshold (Provider.COMPACT_SETTING), or "" when none is known."""
	return _provider_attr(provider, "COMPACT_SETTING")


def _is_num(v):
	"""Return True for an int or float that is not a bool."""
	return type(v) in (int, float) and math.isfinite(v)


def tune_config(config):
	"""Return the `context_tuning` settings of the kit CONFIG merged over DEFAULT_TUNE.

	`"context_tuning": true` / `false` is short for `{"enabled": true}` / `{"enabled": false}`. Unknown keys and values of the wrong
	type are ignored; `warmup_requests` is kept between 1 and START_REQUESTS.
	"""
	out = dict(DEFAULT_TUNE, model_windows={})
	raw = config.get("context_tuning") if isinstance(config, dict) else None
	if isinstance(raw, bool):
		out["enabled"] = raw
	elif isinstance(raw, dict):
		for k, v in raw.items():
			if k == "enabled" and isinstance(v, bool):
				out[k] = v
			elif k == "model_windows" and isinstance(v, dict):
				out[k] = {str(m).lower(): int(x) for m, x in v.items() if _is_num(x) and x > 0}
			elif k in out and k not in ("enabled", "model_windows") and _is_num(v) and v >= 0:
				out[k] = v
	out["warmup_requests"] = int(min(max(int(out["warmup_requests"]), 1), START_REQUESTS))
	return out


COMPACT_READY_DEFAULTS = {
	"require_idle": True,	# the hard-limit compaction request waits until the master is idle and ready (`master.py compact-ready`)
	"check_handover": True,	# a stale handover defers the compaction
	"idle_seconds": 30,	# no model request for this long (checked by the hook; `compact-ready --transcript`)
	"ready_timeout": 6,	# seconds the hook waits for the readiness check; on a timeout or error it behaves as READY
}


def compact_config(main_cfg):
	"""Return the `auto_compact` settings of the `main_context` config: mode ("compact" | "new_session"), provider settings paths and the
	readiness settings (require_idle, check_handover, idle_seconds, ready_timeout; COMPACT_READY_DEFAULTS).

	Opt-in: without `auto_compact` the hard limit keeps the hand-over banner. `"auto_compact": true` or `{"enabled": true}` (or
	`{"mode": "compact"}`) switches it to compaction.
	"""
	raw = main_cfg.get("auto_compact") if isinstance(main_cfg, dict) else None
	out = dict(COMPACT_READY_DEFAULTS, mode="new_session", claude_settings=None)
	if raw is True:
		out["mode"] = "compact"
	elif isinstance(raw, dict):
		if raw.get("mode") == "compact" or (raw.get("enabled") is True and raw.get("mode") != "new_session"):
			out["mode"] = "compact"
		for key in ("claude_settings",):
			if isinstance(raw.get(key), str) and raw[key].strip():
				out[key] = os.path.expanduser(raw[key].strip())
		for key in ("require_idle", "check_handover"):
			if isinstance(raw.get(key), bool):
				out[key] = raw[key]
		for key in ("idle_seconds", "ready_timeout"):
			if _is_num(raw.get(key)) and raw[key] >= 0:
				out[key] = raw[key]
	return out


def compact_readiness(facts, cfg):
	"""Return {"ready": bool, "reasons": [str, ...]} for the master's compaction, from the gathered FACTS and the compact_config CFG.

	FACTS keys (all optional): `agents` (names of running sub-agents), `procs` (descriptions of live registered processes), `inbox`
	(unread inbox posts), `handover` ({"stale": bool, "minutes": int, "tracked": int} or None without a handover file), `git_op`
	(name of a merge/rebase/cherry-pick/lock in progress, or None), `idle_seconds` (seconds since the last model request, None when
	unknown). With `require_idle` off the master is always READY. The reasons are one short phrase each.
	"""
	if not cfg.get("require_idle"):
		return {"ready": True, "reasons": []}
	facts = facts if isinstance(facts, dict) else {}
	reasons = []
	agents = list(facts.get("agents") or [])
	if agents:
		reasons.append("%d sub-agent(s) running (%s)" % (len(agents), ", ".join(str(a) for a in agents[:3]) + (", ..." if len(agents) > 3 else "")))
	procs = list(facts.get("procs") or [])
	if procs:
		reasons.append("%d registered process(es) running (%s)" % (len(procs), str(procs[0])[:40]))
	if int(facts.get("inbox") or 0) > 0:
		reasons.append("%d unread inbox post(s)" % int(facts["inbox"]))
	ho = facts.get("handover")
	if cfg.get("check_handover") and isinstance(ho, dict) and ho.get("stale"):
		reasons.append("handover stale (%s min old, %s tracked file(s) changed after it)" % (ho.get("minutes"), ho.get("tracked")))
	if facts.get("git_op"):
		reasons.append("%s in progress" % facts["git_op"])
	idle = facts.get("idle_seconds")
	if _is_num(idle) and idle < float(cfg.get("idle_seconds") or 0):
		reasons.append("last activity %s ago (idle needs %s)" % (PC.format_seconds(idle), PC.format_seconds(cfg["idle_seconds"])))
	return {"ready": not reasons, "reasons": reasons}


def compact_command(provider, protocol=None):
	"""Return the manual compaction command of PROVIDER, with a protocol-specific command when known."""
	commands = _provider_attr(provider, "COMPACT_COMMANDS") or {}
	return commands.get(protocol) or _provider_attr(provider, "COMPACT_COMMAND") or None


def model_tier(model, provider, tiers=None):
	"""Return the tier ("top", "deep", "mid", "light" or "default") of the model id MODEL.

	TIERS is the provider -> {tier: model alias} table (providers.model_tiers). The longest alias contained in the id wins, with
	ties resolved in mid, light, top, deep order as in providers.premium_tier. Without a match, providers.family_tier decides.
	"""
	name = str(model or "").lower().replace("_", "-")
	best = None
	for tier in ("mid", "light", "top", "deep"):
		alias = str(((tiers or {}).get(provider) or {}).get(tier) or "").lower().replace("_", "-")
		if alias and alias in name and (best is None or len(alias) > best[0]):
			best = (len(alias), tier)
	if best:
		return best[1]
	P = _providers()
	return (P.family_tier(name) if P is not None else "") or "default"


def _key_in_name(key, name):
	"""True when KEY occurs in the model id NAME; a short key (`o3`) must not sit inside a longer word."""
	if len(key) > 3:
		return key in name
	i = name.find(key)
	while i >= 0:
		before = name[i - 1] if i else ""
		after = name[i + len(key):i + len(key) + 1]
		if not before.isalnum() and not after.isalnum():
			return True
		i = name.find(key, i + 1)
	return False


def model_window(model, windows=None):
	"""Return the context window of MODEL (longest matching key of WINDOWS, then of default_model_windows()), or None when unknown."""
	name = str(model or "").lower()
	for table in (windows or {}, default_model_windows()):
		for k in sorted(table, key=len, reverse=True):
			if k and _key_in_name(k.lower(), name):
				return int(table[k])
	return None


def optimal_limit(warm, growth, restart_tokens, handover_requests):
	"""Return L* = W + sqrt(2 D (R / r_cr + h W)): the restart point with the lowest cost per useful request.

	WARM = W, GROWTH = D, RESTART_TOKENS = R / r_cr (the restart cost in cache-read tokens), HANDOVER_REQUESTS = h.
	"""
	inner = float(restart_tokens) + float(handover_requests) * warm
	return warm + math.sqrt(max(0.0, 2.0 * max(growth, 1.0) * inner))


def cost_per_request(limit, warm, growth, r_cr, restart_usd, handover_requests, fixed_usd=0.0):
	"""Return f(L), the USD cost per useful request of sessions restarted at LIMIT (R_CR = cache-read USD per token)."""
	span = max(float(limit - warm), 1.0)
	return (r_cr * (warm + limit) / 2.0 + fixed_usd
	        + max(growth, 1.0) * (restart_usd + handover_requests * r_cr * limit) / span)


def row_end(row):
	"""Return the end of a ledger row in epoch seconds (`start` in UTC + `duration_s`), or None without a start time."""
	s = row.get("start") if isinstance(row, dict) else None
	if not isinstance(s, str) or len(s) < 16:
		return None
	t = timefmt.parse_utc(s[:16], "%Y-%m-%dT%H:%M")
	if t is None:
		return None
	return t + float(row.get("duration_s") or 0)


def _request_rows(value):
	"""Return VALUE when it is a list of [input, cache read, cache creation, output] requests, else None."""
	ok = isinstance(value, list) and all(isinstance(x, list) and len(x) == 4 and all(_is_num(n) for n in x) for x in value)
	return value if ok else None


def role_samples(rows, index, tune, deep=None, cutoff=None):
	"""Group the ledger ROWS by provider: {provider: {"master": [sample], "agent": [sample], "research": n, "unknown": n}}.

	INDEX is session_roles.role_index(). Only sessions with at least `min_requests` requests and a real model id count, and with CUTOFF
	only those that ended after it. DEEP(provider, model) tells a deep-tier model; deep-research jobs and sessions of an unknown role are
	only counted. A row without a provider counts for the registry's DEFAULT_PROVIDER.
	"""
	P = _providers()
	default_provider = P.DEFAULT_PROVIDER if P is not None else ""
	out = {}
	for r in rows:
		role = session_roles.session_role(r, index) if isinstance(r, dict) else ""
		if not role:
			continue
		model = str(r.get("model") or "")
		try:
			n = int(r.get("requests") or 0)
			base, peak = int(r.get("base_context") or 0), int(r.get("peak_context") or 0)
			out_tokens = float(r.get("output") or 0)
		except (TypeError, ValueError, OverflowError):
			continue
		if not model or model.startswith("<") or n < max(2, tune["min_requests"]) or base <= 0 or peak <= base:
			continue
		end = row_end(r)
		if cutoff is not None and (end is None or end < cutoff):
			continue
		prov = r.get("provider") or default_provider
		group = out.setdefault(prov, {"master": [], "agent": [], "research": 0, "unknown": 0})
		if role == "unknown":
			group["unknown"] += 1
		elif role == "agent" and session_roles.is_research(r, index, "deep" if deep and deep(prov, model) else ""):
			group["research"] += 1
		else:
			found = reuse.field(r, "restarts")
			restarts = [x for x in map(_request_rows, found if isinstance(found, list) else ()) if x]
			group[role].append({"model": model, "base": base, "peak": peak, "requests": n, "out": out_tokens / n,
			                    "start": _request_rows(reuse.field(r, "start_requests")), "restarts": restarts,
			                    "writes": r.get("cache_creation") or 0, "writes_1h": r.get("cache_creation_1h") or 0,
			                    "grown": r["grown"] if type(r.get("grown")) is int and r["grown"] > 0 else None})
	return out


def _warm_up(requests, rates, n):
	"""Return (context after the first N REQUESTS, their USD cost) at RATES (USD per token), or None with fewer requests."""
	if not requests or len(requests) < n:
		return None
	return int(sum(requests[n - 1][:3])), sum(r * t for req in requests[:n] for r, t in zip(rates, req))


def _sample_inputs(s, rates, tune):
	"""Return (warm, growth, warm-up USD) of the session sample S as a fresh start, at RATES (USD per token: input, cache read,
	cache creation, output). Without recorded first requests: the start context plus `overhead_tokens`, written once and read on each
	warm-up request (estimate)."""
	n_w, n, base = int(tune["warmup_requests"]), s["requests"], s["base"]
	first = _warm_up(s["start"], rates, n_w) if n > n_w + 1 else None
	if first:
		warm, usd = first
	else:
		warm = base + int(tune["overhead_tokens"])
		usd = rates[2] * warm + n_w * rates[1] * (base + warm) / 2.0 + n_w * rates[3] * s["out"]
	if s["grown"] is None:	# a row of an older kit: the drop at a compaction hides growth
		return warm, (max(s["peak"] - warm, 0) / float(n - n_w) if first else (s["peak"] - base) / float(n - 1)), usd
	grown, useful = s["grown"], n
	for part in [s["start"]] + s["restarts"]:	# growth of the useful requests only: without each warm-up
		if part and len(part) >= n_w:
			grown -= max(sum(part[n_w - 1][:3]) - sum(part[0][:3]), 0)
			useful -= n_w
	return warm, max(grown, 0) / float(max(useful, 1)), usd


def model_inputs(model, samples, rates, tune, role, compact, window, margin, extra_1h=0.0):
	"""Return the cost inputs of the SAMPLES of one MODEL in ROLE (medians, see the module text) as a dict for pooled_cost().

	RATES: USD per 1M tokens. EXTRA_1H: what a 1-hour cache write costs above RATES[2]; the write price used is the mix of the
	samples' 5-minute and 1-hour writes. COMPACT: "measured", "estimated" (the role restarts through compaction) or "" (a new session).
	"""
	writes = sum(s["writes"] for s in samples)
	share = sum(s["writes_1h"] for s in samples) / float(writes) if writes else 0.0
	rates = [float(x) / 1e6 for x in (rates[0], rates[1], rates[2] + extra_1h * share, rates[3])]
	n_w = int(tune["warmup_requests"])
	median = lambda values: float(statistics.median(values))
	per = [_sample_inputs(s, rates, tune) for s in samples]
	base, growth = median(s["base"] for s in samples), median(p[1] for p in per)
	after = [w for s in samples for w in (_warm_up(x, rates, n_w) for x in s["restarts"]) if w] if compact == "measured" else []
	if after:
		warm, restart, h = median(w[0] for w in after), median(w[1] for w in after) + rates[3] * tune["summary_tokens"], 1
	elif compact:
		warm = base + tune["overhead_tokens"] + tune["summary_tokens"]
		restart, h = rates[2] * warm + rates[3] * tune["summary_tokens"], 1
	else:
		warm, restart, h = median(p[0] for p in per), median(p[2] for p in per) + rates[3] * tune["handover_tokens"], tune["handover_requests"]
	seen = max(s["peak"] for s in samples)
	return {"model": model, "sessions": len(samples), "requests": sum(max(s["requests"] - n_w, 1) for s in samples), "window": window,
	        "cap": window - margin if window and window > 2 * margin else window or seen, "base": int(base), "warm": int(warm),
	        "growth": round(growth, 1), "cache_read_usd_per_token": rates[1], "restart_usd": round(restart, 4), "handover_requests": h,
	        "fixed_usd": round(rates[2] * growth + rates[3] * median(s["out"] for s in samples), 6)}


def pooled_cost(models, limit):
	"""Return F(LIMIT): the USD cost of the useful requests of all MODELS (model_inputs rows) when every session restarts at LIMIT, each model at
	most at its own cap. None when the stored rows are unusable."""
	try:
		return sum(m["requests"] * cost_per_request(min(limit, m["cap"]), m["warm"], m["growth"], m["cache_read_usd_per_token"],
		                                            m["restart_usd"], m["handover_requests"], m["fixed_usd"]) for m in models)
	except (KeyError, TypeError, ValueError):
		return None


STEP = 10000	# recommendations are multiples of this


def recommend_role(role, samples, tune, model_rates, compact_mode="new_session", margin=34000, minimum=0, extra_1h=lambda model: 0.0):
	"""Return the tuning entry of ROLE for its SAMPLES: the recommended limit with its inputs, or `skipped` with the reason.

	MODEL_RATES(model) returns (input, cache_read, cache_creation, output) USD per 1M tokens or None, COMPACT_MODE is the configured restart
	of the master (compact_config), MARGIN the room kept below a model window, MINIMUM the smallest limit the host accepts.
	"""
	by_model = {}
	for s in samples:
		by_model.setdefault(s["model"], []).append(s)
	priced = {m: (model_rates(m), found) for m, found in by_model.items()}
	unpriced = sorted(m for m, (rates, _) in priced.items() if not rates or not rates[1])
	priced = {m: v for m, v in priced.items() if m not in unpriced}
	used = sum(len(found) for _, found in priced.values())
	entry = {"sessions": len(samples)}
	if unpriced:
		entry["unpriced"] = unpriced
	if used < max(tune["min_sessions"], 1):
		entry["skipped"] = "%d %s session(s) %s, %d needed" % (used, ROLE_LABELS[role],
			"in the last %g days" % tune["window_days"] if tune["window_days"] else "in the statistics", tune["min_sessions"])
		if unpriced:
			entry["skipped"] += "; no cache-read price for %s (config \"pricing\")" % ", ".join(unpriced)
		return entry
	compact, n_w = "", int(tune["warmup_requests"])
	if role == "master":
		measured = sum(1 for _, found in priced.values() for s in found for x in s["restarts"] if len(x) >= n_w)
		compact = "measured" if measured >= tune["min_sessions"] and measured else "estimated" if compact_mode == "compact" else ""
		entry["restart"] = "%d compaction(s) measured" % measured if compact == "measured" else "compaction, estimated" if compact else "new session"
	else:
		entry["restart"] = "successor"
	models = [model_inputs(m, found, rates, tune, role, compact, model_window(m, tune["model_windows"]), margin, extra_1h(m)) for m, (rates, found) in priced.items()]
	models.sort(key=lambda m: (-m["requests"], m["model"]))
	total = sum(m["requests"] for m in models)
	ceiling = max(int(max(m["cap"] for m in models) // STEP * STEP), STEP)
	base = sum(m["requests"] * m["base"] for m in models) / float(total)
	floor = min(int(math.ceil(max(minimum, 2 * base) / STEP) * STEP), ceiling)
	grid = range(STEP, ceiling + STEP, STEP)
	optimum = min(grid, key=lambda x: pooled_cost(models, x))
	rec = min((x for x in grid if x >= floor), key=lambda x: pooled_cost(models, x))
	shares = ", ".join("%s %d %%" % (m["model"], round(100.0 * m["requests"] / total)) for m in models[:3]) + (", ..." if len(models) > 3 else "")
	reason = "cheapest restart point of %d session(s): %s of the requests" % (used, shares)
	if rec != optimum:
		reason += "; raised from %dk to the floor" % (optimum // 1000)
	elif rec == ceiling:
		reason += "; at the largest limit the models allow"
	entry.update(recommended=rec, optimum=optimum, floor=floor, ceiling=ceiling, reason=reason, models=models)
	return entry


def recommend(rows, config, model_rates, index, deep=None, now=None, margin=34000, minimum=None, extra_1h=lambda model: 0.0):
	"""Return the tuning document for the ledger ROWS: {"version", "computed", "providers": {provider: {"unknown": n, "master": entry, "agent": entry}}}.

	INDEX is session_roles.role_index(), DEEP(provider, model) tells a deep-tier model, MINIMUM(provider) the smallest limit the host accepts;
	see role_samples() and recommend_role().
	"""
	tune = tune_config(config)
	mode = compact_config(config.get("main_context") if isinstance(config, dict) else None)["mode"]
	now = time.time() if now is None else now
	cutoff = now - float(tune["window_days"]) * 86400 if tune["window_days"] else None
	doc = {"version": TUNED_VERSION, "computed": timefmt.format_local(now, "%Y-%m-%dT%H:%M:%S"), "computed_ts": int(now), "providers": {}}
	for prov, group in sorted(role_samples(rows, index, tune, deep, cutoff).items()):
		entry = doc["providers"][prov] = {"unknown": group["unknown"]}
		for role in TUNED_ROLES:
			entry[role] = recommend_role(role, group[role], tune, model_rates, mode, margin, minimum(prov) if minimum else 0, extra_1h)
		entry["agent"]["research"] = group["research"]
	return doc


def run_tune(state, config, P, ledger=None, save=True, now=None):
	"""Recompute the recommendations from <STATE>/session-stats.jsonl (or LEDGER) with the providers module P.

	Unless SAVE is false, writes <STATE>/context-limits.json and appends the history lines. Returns the document (also when no role has
	enough data: it then records the time of the check, so the hook does not parse the ledger again before `max_age_hours`).
	"""
	cfg = config if isinstance(config, dict) else {}
	rows = read_ledger(ledger or os.path.join(state, LEDGER_FILE))
	pricing = cfg.get("pricing") if isinstance(cfg.get("pricing"), dict) else None
	try:
		tiers = P.model_tiers(cfg, P.saved_settings(state, cfg))
	except Exception:
		tiers = None
	doc = recommend(rows, cfg, lambda m: P.model_rates(m, pricing), session_roles.role_index(state, rows),
	                lambda prov, model: model_tier(model, prov, tiers) == "deep", now, P.HOST_MARGIN, P.min_context_limit,
	                lambda m: P.write_1h_extra(m, pricing))
	tune = tune_config(cfg)
	cutoff = (time.time() if now is None else now) - float(tune["window_days"]) * 86400 if tune["window_days"] else None
	doc["cache"] = cache_ttl.measure(rows, session_roles.role_index(state, rows),
	                                 lambda m: P.model_rates(m, pricing) if P.write_1h_known(m, pricing) else None,
	                                 lambda m: P.write_1h_extra(m, pricing), tune["min_sessions"], cutoff, row_end)
	doc["ledger_rows"] = len(rows)
	if save:
		with _state_lock(state, True, PC.state_files().HOOK_WAIT):
			save_tuned(state, doc, P.write_atomic)
			append_history(state, doc, tune_config(cfg)["history_max_lines"])
	return doc


class _NoLock:
	"""Context manager that locks nothing (dry runs)."""

	def __enter__(self):
		"""Enter without locking."""
		return self

	def __exit__(self, *exc):
		"""Leave without releasing anything."""
		return False


def _state_lock(state, wanted=True, wait=None):
	"""Return the context manager that holds the lock file of <STATE>/context-limits.json (state_files.locked with WAIT seconds; none when WANTED is false)."""
	if not wanted:
		return _NoLock()
	sf = PC.state_files()
	return sf.locked(tuned_path(state), sf.COMMAND_WAIT if wait is None else wait)


def read_ledger(path):
	"""Return the rows of a session-stats.jsonl ledger (bad lines skipped; [] when the file is missing)."""
	return PC.state_files().read_rows(path)


def history_path(state):
	"""Return the path of the tuning history file in the state dir STATE."""
	return os.path.join(state, HISTORY_FILE)


def append_history(state, doc, max_lines=2000):
	"""Append one line per provider and role of DOC to <STATE>/context-tune-history.jsonl; keep the newest MAX_LINES lines. Errors are ignored."""
	path = history_path(state)
	keys = ("recommended", "optimum", "floor", "ceiling", "sessions", "research", "restart", "skipped")
	rows = [dict({k: e[role][k] for k in keys if k in e[role]}, ts=doc.get("computed"), provider=prov, role=role)
	        for prov, e in sorted(doc["providers"].items()) for role in TUNED_ROLES]
	try:
		sf = PC.state_files()
		sf.append_jsonl(path, rows, sort_keys=True)
		if max_lines and os.path.getsize(path) > int(max_lines) * 200:
			lines = [raw for _, _, raw in sf.read_jsonl(path)]
			if len(lines) > max_lines:
				sf.rewrite_jsonl(path, lines[-int(max_lines):])
	except (OSError, TypeError, ValueError):
		pass


def read_history(state, n=20, provider=None):
	"""Return the newest N history rows of STATE (all providers, or only PROVIDER), oldest first; lines of older kits (per model) are left out."""
	rows = [r for r in PC.state_files().read_rows(history_path(state)) if r.get("role") and (provider is None or r.get("provider") == provider)]
	return rows[-int(n):] if n else rows


def tuned_path(state):
	"""Return the path of the cached tuning result in the state dir STATE."""
	return os.path.join(state, TUNED_FILE)


def _read_tuned(state):
	"""Return the JSON object in <STATE>/context-limits.json, or {} when it is missing or unreadable."""
	try:
		with open(tuned_path(state), encoding="utf-8") as f:
			doc = json.load(f)
		return doc if isinstance(doc, dict) else {}
	except (OSError, ValueError):
		return {}


def load_tuned(state):
	"""Return the cached tuning document of STATE, or {} when there is none, it is unreadable or an older kit wrote it."""
	doc = _read_tuned(state)
	return doc if doc.get("version") == TUNED_VERSION and isinstance(doc.get("providers"), dict) else {}


def old_tuned(state):
	"""Return one line when <STATE>/context-limits.json holds per-model limits of an older kit, else ""."""
	doc = _read_tuned(state)
	return "%s of an older kit (limits per model) is ignored: limits are set per provider and role" % TUNED_FILE if doc.get("models") and doc.get("version") != TUNED_VERSION else ""


def save_tuned(state, doc, write_atomic):
	"""Write the tuning document DOC to STATE with WRITE_ATOMIC(path, text); a damaged old file is backed up first, an unreadable one is
	not overwritten (OSError)."""
	os.makedirs(state, exist_ok=True)
	PC.state_files().protect(tuned_path(state), dict)
	write_atomic(tuned_path(state), json.dumps(doc, indent=1, sort_keys=True))


def role_view(P, state, config, settings, provider, role, doc=None):
	"""Return the limit in use and the recommendation of PROVIDER for ROLE (master | agent | research | review), for the CLI and the dashboard.

	{"role", "limit" (tokens in use), "source", "set" (the value before the model window caps it), "model" and "window" (the provider's top
	or deep model the limit is shown for), "note"}; for master and agent also "sessions", "recommended" or None, "reason", "cost_change_pct"
	(cost of the recorded sessions at the recommendation against the limit in use), "matches", "differs", and "research" / "unknown", the
	sessions the tuning left out.
	"""
	model = P.resolve_model_tier({"research": "deep", "review": "mid"}.get(role, "top"), provider, config, settings)
	got = P.role_limit(provider, role, config, settings, model)
	limit = got["tokens"]
	raw = limit if role in ("research", "review") and got["source"].startswith("max") else P.role_limit(provider, role, config, settings, None)["tokens"]
	out = {"role": role, "limit": limit, "source": got["source"], "set": raw, "model": model or "", "window": got["window"],
	       "note": "set to %s, the window of %s allows %s" % (format(raw, ","), model, format(limit, ",")) if raw > limit else ""}
	if role not in TUNED_ROLES:
		return out
	doc = load_tuned(state) if doc is None else doc
	entry = (doc.get("providers") or {}).get(provider) or {}
	e = entry.get(role) or {}
	rec = e.get("recommended") if type(e.get("recommended")) is int else None
	tune = tune_config(config)
	out.update(sessions=e.get("sessions", 0), research=e.get("research", 0), unknown=entry.get("unknown", 0), recommended=rec,
	           reason=e.get("reason") or e.get("skipped") or ("no sessions in the last %g days" % tune["window_days"] if doc else "not computed yet (master.py context-tune)"),
	           cost_change_pct=None, matches=False, differs=False)
	if rec:
		now_cost, rec_cost = pooled_cost(e.get("models") or [], raw), pooled_cost(e.get("models") or [], rec)
		out["cost_change_pct"] = round(100.0 * (rec_cost - now_cost) / now_cost) if now_cost and rec_cost is not None else None
		out["matches"] = limit // STEP * STEP == rec if limit < raw else raw == rec	# a capped limit is no multiple of STEP
		out["differs"] = abs(rec - limit) > float(tune["change_threshold"]) * limit
	return out


def move_host_window(project, config, provider, hard, P):
	"""Move the host's compaction window to HARD + HOST_MARGIN; return {path, old, new} or None.

	Only when the settings file (main_context.auto_compact.claude_settings, else the provider's default under PROJECT) already holds a window
	(Provider.held_compact_window): nothing is created. Open sessions read the file at start. A file that cannot be written stays as it
	was and the answer also holds `error`; a file that cannot be read gives None.
	"""
	prov = P.get_provider(provider)
	if prov is None or not prov.COMPACT_SETTINGS_FILE:
		return None
	target = (compact_config((config or {}).get("main_context"))["claude_settings"] if provider == "claude" else None) or prov.COMPACT_SETTINGS_FILE
	path = os.path.join(project, target)
	moved = None
	try:
		old = prov.held_compact_window(path, None)
		changes = prov.apply_master_window(path, hard, config, None, dry_run=True) if old else []
		if changes:
			moved = {"path": path, "old": old, "new": changes[0][2]}
			prov.apply_master_window(path, hard, config, P.write_atomic)
		return moved
	except (OSError, ValueError, AttributeError, TypeError) as ex:
		return dict(moved, error=str(ex)) if moved else None


def apply_role_limits(state, project, config, provider, limits, P):
	"""Set the context LIMITS = {role: tokens | "max" (research only) | None (back to the default)} of PROVIDER; return the moved host window
	(move_host_window) or None.

	Writes provider_rules.<provider>.<role>_context in <STATE>/general-settings.json under its lock; every other setting stays. Raises
	ValueError for an unknown role or an invalid value (check_role_limit) and writes nothing then.
	"""
	for role, value in limits.items():
		check_role_limit(P, state, config, provider, role, value)

	def change(doc):
		"""Set the keys of the provider's rule in the saved settings DOC."""
		if not isinstance(doc.get("provider_rules"), dict):	# the first saved rule replaces the configured ones: start from those
			doc["provider_rules"] = dict(P.saved_settings(state, config).get("provider_rules") or {})
		rules = doc["provider_rules"]
		rule = rules[provider] = dict(rules[provider]) if isinstance(rules.get(provider), dict) else {}
		for role, value in limits.items():
			if value is None:
				rule.pop(role + "_context", None)
			else:
				rule[role + "_context"] = value
		return doc

	os.makedirs(state, exist_ok=True)
	P.update_saved_settings(state, change)
	if "master" not in limits:
		return None
	return move_host_window(project, config, provider, P.role_limit(provider, "master", config, P.saved_settings(state, config))["tokens"], P)


def check_role_limit(P, state, config, provider, role, value):
	"""Raise ValueError when VALUE is no valid context limit of PROVIDER for ROLE (positive token count; for research also "max", and a number
	between the smallest limit the host accepts and the window of the provider's deep model). None = back to the default is valid."""
	if role not in ROLE_LABELS:
		raise ValueError("unknown role %s (master, agent, research, review)" % role)
	if value is None or (role in ("research", "review") and value == "max"):
		return
	low, high = P.context_bounds(provider, config)
	if role == "research":
		low = P.min_context_limit(provider)
		high = model_window(P.resolve_model_tier("deep", provider, config, P.saved_settings(state, config)), tune_config(config)["model_windows"])
	if role == "review":
		low = P.min_context_limit(provider)
		saved = P.saved_settings(state, config)
		high = max([high] + [P.review_window(provider, P.resolve_model_tier(t, provider, config, saved), config) for t in ("mid", "top", "deep")])
	high = high or P.context_bounds(provider, config)[1]
	if type(value) is not int or value < low or value > high:
		raise ValueError("The %s limit must be %sa whole number of tokens from %s to %s" % (ROLE_LABELS[role],
			"max or " if role in ("research", "review") else "", format(low, ","), format(high, ",")))


def seen_path(state):
	"""Return the path of the file that records the recommendations the user has been shown."""
	return os.path.join(state, SEEN_FILE)


def load_seen(state):
	"""Return {"provider/role": {recommended, time}} of the recommendations shown so far; {} when missing, unreadable or of an older kit."""
	try:
		with open(seen_path(state), encoding="utf-8") as f:
			doc = json.load(f)
		roles = doc.get("roles") if isinstance(doc, dict) else None
		return {k: e for k, e in roles.items() if isinstance(e, dict)} if isinstance(roles, dict) else {}
	except (OSError, ValueError):
		return {}


def is_new_recommendation(view, seen, threshold):
	"""Return True when the recommendation of the role VIEW (role_view) differs from the limit in use and was not shown before: SEEN = the
	entry of load_seen (or None) holds a limit that it differs from by more than THRESHOLD (share)."""
	if not view.get("differs"):
		return False
	old = seen.get("recommended") if isinstance(seen, dict) else None
	return type(old) is not int or old <= 0 or abs(view["recommended"] - old) > threshold * old


def is_new_lifetime(cache, seen):
	"""Return True when the recommended cache lifetime of CACHE (cache_ttl.view) can be set, differs from the one in use and was not
	shown before: SEEN = the entry of load_seen (or None)."""
	new = cache.get("recommended")
	if not cache.get("offered") or not new or new == cache.get("in_use"):
		return False
	return not isinstance(seen, dict) or seen.get("lifetime") != new


def mark_seen(state, provider, recommendations, write_atomic, now=None, lifetimes=None):
	"""Record RECOMMENDATIONS = {role: tokens} and LIFETIMES = {role: "5m" | "1h"} of PROVIDER as shown; returns the roles written.

	The read-modify-write runs under the state file lock. A damaged old file is backed up and replaced (state_files.protect);
	an unreadable one raises OSError and nothing is written."""
	stamp = timefmt.format_local(time.time() if now is None else now, "%Y-%m-%dT%H:%M:%S")
	with _state_lock(state):
		roles = load_seen(state)
		written = set()
		for field, values in (("recommended", recommendations), ("lifetime", lifetimes or {})):
			for role, value in values.items():
				key = "%s/%s" % (provider, role)
				roles[key] = dict(roles.get(key) or {}, **{field: value, "time": stamp})
				written.add(role)
		os.makedirs(state, exist_ok=True)
		PC.state_files().protect(seen_path(state), dict)
		write_atomic(seen_path(state), json.dumps({"roles": roles}, indent=1, sort_keys=True))
	return sorted(written)


def is_stale(state, config, ledger=None, now=None):
	"""Return True when there is no result (or only one of an older kit), or it is older than `max_age_hours` and the ledger changed after it."""
	tune = tune_config(config)
	ledger = ledger or os.path.join(state, LEDGER_FILE)
	try:
		lm = os.path.getmtime(ledger)
	except OSError:
		return False
	try:
		tm = os.path.getmtime(tuned_path(state))
	except OSError:
		return True
	now = time.time() if now is None else now
	return not load_tuned(state) or (now - tm >= float(tune["max_age_hours"]) * 3600 and lm > tm)


def retune_if_stale(state, config, P, now=None):
	"""Run run_tune() when `enabled` and the cached result is_stale(); return the new document, else None.

	The prompt hook and the task loop both call it: a lock makes one of them compute, the other goes on without waiting. Raises what
	run_tune raises."""
	if not tune_config(config)["enabled"] or not is_stale(state, config, now=now):
		return None
	sf = PC.state_files()
	try:
		with sf.locked(tuned_path(state), 0, suffix=".retune"):
			return run_tune(state, config, P, now=now) if is_stale(state, config, now=now) else None
	except sf.LockTimeout:
		return None


def status(state, config):
	"""Return when and how the recommendations are computed: {"enabled", "computed" (epoch or None), "window_days", "max_age_hours"}."""
	tune, ts = tune_config(config), load_tuned(state).get("computed_ts")
	return {"enabled": bool(tune["enabled"]), "computed": ts if _is_num(ts) else None,
	        "window_days": tune["window_days"], "max_age_hours": tune["max_age_hours"]}


def write_snapshot(state, snap, write_atomic):
	"""Write the pre-compaction snapshot SNAP (dict) to STATE; `pending` stays true until the state was re-injected."""
	snap = dict(snap)
	snap.setdefault("ts", time.time())
	snap["pending"] = True
	snap["generation"] = os.urandom(8).hex()
	os.makedirs(state, exist_ok=True)
	with _snapshot_lock(state):
		write_atomic(os.path.join(state, SNAPSHOT_FILE), json.dumps(snap, indent=1))


def _snapshot_lock(state):
	"""One writer of the snapshot at a time."""
	from smk.base import platform_compat
	sf = platform_compat.state_files()
	return sf.locked(os.path.join(state, SNAPSHOT_FILE), sf.HOOK_WAIT, suffix=".flock")


def mark_post(state, sid, write_atomic):
	"""Note the finished compaction of session SID in its pending snapshot of STATE."""
	with _snapshot_lock(state):
		snap = read_snapshot(state)
		if snap.get("pending") and str(snap.get("session_id") or "") == sid:
			snap["post_ts"] = time.time()
			write_atomic(os.path.join(state, SNAPSHOT_FILE), json.dumps(snap, indent=1))


def read_snapshot(state):
	"""Return the pre-compaction snapshot of STATE, or {}."""
	try:
		with open(os.path.join(state, SNAPSHOT_FILE), encoding="utf-8") as f:
			doc = json.load(f)
		return doc if isinstance(doc, dict) else {}
	except (OSError, ValueError):
		return {}


def mark_reinjected(state, write_atomic, now=None, snapshot=None):
	"""Set `pending` to false in the snapshot of STATE (the compacted session has its state back). With SNAPSHOT, the one the caller
	read: a snapshot that another compaction has published since stays pending."""
	with _snapshot_lock(state):
		snap = read_snapshot(state)
		if snap and (snapshot is None or (snap.get("ts"), snap.get("generation")) == (snapshot.get("ts"), snapshot.get("generation"))):
			snap["pending"] = False
			snap["reinjected"] = time.time() if now is None else now
			write_atomic(os.path.join(state, SNAPSHOT_FILE), json.dumps(snap, indent=1))


def log_compaction(state, row):
	"""Record the event without interrupting the caller."""
	from smk.base.errors import KitError
	try:
		os.makedirs(state, exist_ok=True)
		fresh = dict(row, ts=row.get("ts") or time.time())
		if fresh.get("trigger") is None:
			fresh.pop("trigger", None)
		PC.state_files().append_jsonl(os.path.join(state, COMPACTIONS_FILE), [fresh])
	except (OSError, TypeError, ValueError, KitError) as ex:
		import sys
		print("Compaction record not saved (%s)" % type(ex).__name__, file=sys.stderr)


def summary_instructions(snap):
	"""Return the PreCompact instructions for the compaction summary: keep the master role, running agents and handover path."""
	agents = snap.get("agents") or []
	lines = ["Session-master state that the summary must keep verbatim:",
	         "- This session is the MASTER `%s` (lock pid %s, fence #%s)." % (snap.get("master") or "?", snap.get("pid"), snap.get("fence"))]
	if agents:
		lines.append("- Running sub-agents (do not start duplicates): " + "; ".join(
			"%s -> %s" % (a.get("agent"), a.get("status") or "-") for a in agents[:20]))
	else:
		lines.append("- No sub-agents were running.")
	if snap.get("handover"):
		lines.append("- The handover file `%s` holds the current state and next steps; read it again after compaction." % snap["handover"])
	lines.extend("- " + line for line in snap.get("master_questions", []))
	lines.append("- Keep the open next step and any question waiting for the user.")
	return "\n".join(lines)


def reinject_text(snap, lock_line=None, agents=None, kit_rel="session-master-kit"):
	"""Return the text added to the compacted context: master role (LOCK_LINE = live check result), running agents, handover.

	AGENTS is the live list of running agents ([{agent, status}]); None uses the snapshot's list. Agents in the snapshot that are
	no longer running are named as finished, so the master reads their status files.
	"""
	live = agents if agents is not None else (snap.get("agents") or [])
	lines = ["SESSION STATE AFTER COMPACTION (session-master kit):"]
	lines.append(lock_line or ("Master role: this session was MASTER `%s` before compaction; confirm with `python3 -I %s/master.py am-i`."
	                           % (snap.get("master") or "?", kit_rel)))
	if live:
		lines.append("Running sub-agents (%d): %s. Do not start duplicates; they notify on their own." % (
			len(live), "; ".join("%s (status %s)" % (a.get("agent"), a.get("status") or "-") for a in live[:20])))
	else:
		lines.append("Running sub-agents: none.")
	names = {a.get("agent") for a in live}
	gone = [a.get("agent") for a in (snap.get("agents") or []) if a.get("agent") not in names]
	if gone and agents is not None:
		lines.append("Finished during compaction (read their status files): " + ", ".join(gone[:20]) + ".")
	if snap.get("handover"):
		lines.append("Read `%s` again before the next step (it is the state that survives compaction)." % snap["handover"])
	return "\n".join(lines)
