#!/usr/bin/env python3
"""Per-model master context limits from the session statistics, compaction commands per provider, and compaction safety.

Limit tuning (opt-in `context_tuning.enabled`; `master.py context-tune` any time, and `main-context-hook.py` once the cached result is
older than `context_tuning.max_age_hours` and the statistics changed):
  Every request re-reads the whole context from the prompt cache, so the cost of a request grows with the context. Starting over
  resets the context but costs once: the old session writes the handover at the full context, and the new session pays its warm-up
  (start files written to the cache, handover and working files read again) before it does useful work. For a session whose useful
  work starts at W tokens, grows by D tokens per request and is restarted at L tokens, the cost per useful request is
      f(L) = r_cr (W + L) / 2  +  c  +  D (R + h r_cr L) / (L - W)
  with r_cr the cache-read price per token, c the per-request cost that does not depend on L (new tokens written to the cache,
  output), R the restart cost in USD apart from the re-reads at L, and h the requests at the full context spent on the handover.
  f(L) is smallest at
      L* = W + sqrt(2 D (R / r_cr + h W)).
  New session (default): W = median context after the first `warmup_requests` requests of fresh sessions, R = median USD of those
  requests (measured from `start_requests` in session-stats.jsonl; estimated from the start context for older rows) plus the
  handover output (`handover_tokens`), h = `handover_requests`. Compaction (`main_context.auto_compact`): W = B + O + S (start
  context, files read again, summary), R = r_cc W + r_out S, h = 1 (the summary request reads the full context once).
  Inputs are medians over the main-session rows of one model that ended within the last `window_days` days. The recommendation is
  rounded down to 10k and kept between the floor (`min_hard_limit` for the model's tier, and at least twice the start context) and
  the ceiling (`max_hard_limit`, default the configured main_context hard limit; never above the model's context window). The tuning
  only RECOMMENDS (`recommended`, `recommended_soft`, with the cost per request of both): a recompute never moves the active limit
  (`hard`, `soft`) of a model. A limit becomes active by `apply_limits` (dashboard button, `master.py context-tune --apply MODEL`, or
  typed values): it is stored with `applied: true`, wins over the provider-wide limit, works with the tuning off, and survives every
  recompute. `change_threshold` only sets the share by which a recommendation counts as noticeably different (`differs`). Every
  saved recompute and every apply appends one line per model to <state>/context-tune-history.jsonl.

Compaction safety: the PreCompact hook (`master.py event-hook`) writes a snapshot of the master role (name, pid, fence token, session
id), the running sub-agents and the handover path to <state>/compact-snapshot.json; SessionStart with source `compact`
(`master.py session-hook`) re-checks the lock and the agent registry and adds them to the compacted context. Providers without a
compact SessionStart (Gemini CLI) get the same text from `main-context-hook.py` on the next prompt.
Python 3.8+ standard library only; every function fails soft (no exception reaches a hook).
"""
import json
import math
import os
import statistics
import sys
import time

from smk.base import timefmt
from smk.base import platform_compat as PC
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TUNED_FILE = "context-limits.json"
SEEN_FILE = "context-limits-seen.json"
HISTORY_FILE = "context-tune-history.jsonl"
SNAPSHOT_FILE = "compact-snapshot.json"
COMPACTIONS_FILE = "compactions.jsonl"
LEDGER_FILE = "session-stats.jsonl"
START_REQUESTS = 20	# session-stats.py records the tokens of this many first requests per transcript ("start_requests")

DEFAULT_TUNE = {
	"enabled": False,	# opt-in: the hooks use tuned limits and recompute them only when true (context-tune always works)
	"min_hard_limit": {"top": 200000, "deep": 200000, "mid": 150000, "light": 100000, "default": 200000},	# floor per model tier (Provider.CONTEXT_DEFAULTS can lower it)
	"max_hard_limit": None,	# ceiling (int or per-tier dict); None = the configured main_context hard limit of the provider
	"model_windows": {},	# {model id substring: context window} over default_model_windows(); the ceiling never exceeds it
	"window_days": 7,	# rolling window: only sessions that ended in the last N days (0 = all)
	"change_threshold": 0.10,	# a recommendation counts as `differs` from the active limit beyond this share (nothing moves by itself)
	"min_sessions": 3,	# main sessions of one model in the window needed before a limit is recommended for it
	"min_requests": 20,	# shorter sessions say little about growth and are skipped
	"warmup_requests": 10,	# first requests of a fresh session counted as restart cost, not useful work (1..START_REQUESTS)
	"handover_requests": 3,	# requests at the full context spent on writing the handover before a restart
	"handover_tokens": 3000,	# output tokens of the handover
	"overhead_tokens": 20000,	# O: tokens read again after a compaction (estimate of the warm-up for rows without start data)
	"summary_tokens": 8000,	# S: output tokens of the compaction summary
	"max_age_hours": 24,	# the hook recomputes when the cached result is older than this and the ledger changed
	"history_max_lines": 2000,	# the history file is cut to its newest lines beyond this
	"compact_buffer": 45000,	# `--apply-claude` writes autoCompactWindow = hard limit + this (Provider.CONTEXT_DEFAULTS can set another default; Claude: 34000)
}
TIERS = ("top", "deep", "mid", "light", "default")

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


def _tier_limit_spec(v):
	"""Return V when it is a valid limit spec (positive int, or dict of tier -> positive int), else None."""
	if _is_num(v) and v > 0:
		return int(v)
	if isinstance(v, dict):
		out = {k: int(x) for k, x in v.items() if k in TIERS and _is_num(x) and x > 0}
		return out or None
	return None


def tune_config(config):
	"""Return the `context_tuning` settings of the kit CONFIG merged over DEFAULT_TUNE.

	`"context_tuning": true` / `false` is short for `{"enabled": true}` / `{"enabled": false}`. Values of the wrong type are ignored;
	`warmup_requests` is kept between 1 and START_REQUESTS.
	"""
	out = dict(DEFAULT_TUNE)
	out["min_hard_limit"] = dict(DEFAULT_TUNE["min_hard_limit"])
	out["model_windows"] = {}
	raw = config.get("context_tuning") if isinstance(config, dict) else None
	if isinstance(raw, bool):
		out["enabled"] = raw
	elif isinstance(raw, dict):
		for k, v in raw.items():
			if k == "enabled" and isinstance(v, bool):
				out[k] = v
			elif k == "min_hard_limit":
				spec = _tier_limit_spec(v)
				if isinstance(spec, dict):
					out[k].update(spec)
				elif spec:
					out[k] = spec
			elif k == "max_hard_limit":
				out[k] = _tier_limit_spec(v)
			elif k == "model_windows" and isinstance(v, dict):
				out[k] = {str(m).lower(): int(x) for m, x in v.items() if _is_num(x) and x > 0}
			elif k in out and k not in ("enabled", "min_hard_limit", "max_hard_limit", "model_windows") and _is_num(v) and v >= 0:
				out[k] = v
	out["warmup_requests"] = int(min(max(int(out["warmup_requests"]), 1), START_REQUESTS))
	return out


COMPACT_READY_DEFAULTS = {
	"require_idle": True,	# the hard-limit compaction request waits until the master is idle and ready (`master.py compact-ready`)
	"check_handover": True,	# a stale handover defers the compaction
	"idle_seconds": 30,	# no model request for this long (checked by the hook; `compact-ready --transcript`)
	"native_margin": 15000,	# Claude Code's own window sits this far above the kit's hard limit + Provider.COMPACT_MARGIN
	"ready_timeout": 6,	# seconds the hook waits for the readiness check; on a timeout or error it behaves as READY
}


def compact_config(main_cfg):
	"""Return the `auto_compact` settings of the `main_context` config: mode ("compact" | "new_session"), provider settings paths and the
	readiness settings (require_idle, check_handover, idle_seconds, native_margin, ready_timeout; COMPACT_READY_DEFAULTS).

	Opt-in: without `auto_compact` the hard limit keeps the hand-over banner. `"auto_compact": true` or `{"enabled": true}` (or
	`{"mode": "compact"}`) switches it to compaction.
	"""
	raw = main_cfg.get("auto_compact") if isinstance(main_cfg, dict) else None
	out = dict(COMPACT_READY_DEFAULTS, mode="new_session", claude_settings=None, gemini_settings=None)
	if raw is True:
		out["mode"] = "compact"
	elif isinstance(raw, dict):
		if raw.get("mode") == "compact" or (raw.get("enabled") is True and raw.get("mode") != "new_session"):
			out["mode"] = "compact"
		for key in ("claude_settings", "gemini_settings"):
			if isinstance(raw.get(key), str) and raw[key].strip():
				out[key] = os.path.expanduser(raw[key].strip())
		for key in ("require_idle", "check_handover"):
			if isinstance(raw.get(key), bool):
				out[key] = raw[key]
		for key in ("idle_seconds", "native_margin", "ready_timeout"):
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


def project_tune(config, key):
	"""Return the value the project sets for `context_tuning.KEY` in CONFIG, or None when it sets none (kit defaults apply)."""
	raw = config.get("context_tuning") if isinstance(config, dict) else None
	return raw.get(key) if isinstance(raw, dict) else None


def provider_default(provider, key, model=None, tiers=None):
	"""Return the kit default KEY of PROVIDER (Provider.CONTEXT_DEFAULTS) for the tier of MODEL, or None.

	The value only applies to the tiers in Provider.CONTEXT_DEFAULT_TIERS (empty = every tier); without MODEL the tier is "default".
	TIERS is the provider tier table (providers.model_tiers). Values a project sets itself are checked by the callers and win.
	"""
	P = _providers()
	prov = P.get_provider(provider) if P is not None and provider else None
	value = (getattr(prov, "CONTEXT_DEFAULTS", None) or {}).get(key) if prov is not None else None
	if not _is_num(value) or value < 0:
		return None
	allowed = getattr(prov, "CONTEXT_DEFAULT_TIERS", ()) or ()
	tier = model_tier(model, provider, tiers) if model else "default"
	return int(value) if not allowed or tier in allowed else None


def tune_floor(config, tune, provider, model, tier, tiers=None):
	"""Return the tuning floor of MODEL: the project's `min_hard_limit`, else the provider default for its tier, else DEFAULT_TUNE."""
	own = tier_limit(_tier_limit_spec(project_tune(config, "min_hard_limit")), tier)
	if own:
		return own
	return provider_default(provider, "min_hard_limit", model, tiers) or tier_limit(tune["min_hard_limit"], tier)


def tune_buffer(config, tune, provider, model=None, tiers=None):
	"""Return the compact buffer of MODEL: the project's `compact_buffer`, else the provider default for its tier, else DEFAULT_TUNE."""
	own = project_tune(config, "compact_buffer")
	if _is_num(own) and own >= 0:
		return int(own)
	value = provider_default(provider, "compact_buffer", model, tiers)
	return int(tune["compact_buffer"]) if value is None else value


def tier_limit(spec, tier):
	"""Return the limit of TIER from SPEC (int for every tier, or {tier: int} with a "default" key), or None."""
	if isinstance(spec, dict):
		v = spec.get(tier, spec.get("default"))
		return int(v) if _is_num(v) and v > 0 else None
	return int(spec) if _is_num(spec) and spec > 0 else None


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


def _round_down(n, step=10000):
	"""Return N rounded down to a multiple of STEP."""
	return int(n // step * step)


def row_end(row):
	"""Return the end of a ledger row in epoch seconds (`start` in UTC + `duration_s`), or None without a start time."""
	s = row.get("start") if isinstance(row, dict) else None
	if not isinstance(s, str) or len(s) < 16:
		return None
	t = timefmt.parse_utc(s[:16], "%Y-%m-%dT%H:%M")
	if t is None:
		return None
	return t + float(row.get("duration_s") or 0)


def session_samples(rows, min_requests=20):
	"""Group main-session ledger rows by (provider, model): {(provider, model): [sample, ...]}.

	Only rows of kind "session" with at least MIN_REQUESTS requests and a real model id are used. A sample holds base, peak,
	requests, output per request, end time and the per-request tokens of the first requests (`start_requests`, or None).
	A row without a provider counts for the registry's DEFAULT_PROVIDER.
	"""
	P = _providers()
	default_provider = P.DEFAULT_PROVIDER if P is not None else ""
	out = {}
	for r in rows:
		if not isinstance(r, dict) or r.get("kind") != "session":
			continue
		model = str(r.get("model") or "")
		try:
			n = int(r.get("requests") or 0)
			base, peak = int(r.get("base_context") or 0), int(r.get("peak_context") or 0)
			out_tokens = float(r.get("output") or 0)
		except (TypeError, ValueError, OverflowError):
			continue
		if not model or model.startswith("<") or n < max(2, min_requests) or base <= 0 or peak <= base:
			continue
		start = r.get("start_requests")
		if not (isinstance(start, list) and all(isinstance(x, list) and len(x) == 4 for x in start)):
			start = None
		out.setdefault((r.get("provider") or default_provider, model), []).append({
			"base": base, "peak": peak, "requests": n, "out": out_tokens / n, "end": row_end(r), "start": start})
	return out


def sample_inputs(s, rates, tune, mode="new_session"):
	"""Return (warm, growth, warmup_usd, measured) of one session sample S at RATES (USD per 1M: input, cache read/write, output).

	New session: the context after the first `warmup_requests` requests and their measured cost when the row has `start_requests`;
	otherwise the start context plus `overhead_tokens`, written once and read on each warm-up request (estimate). Compaction: the
	start context plus the files read again and the summary; the cost is added by recommend().
	"""
	r_in, r_cr, r_cc, r_out = (float(x) / 1e6 for x in rates)
	n_w = int(tune["warmup_requests"])
	base, peak, n = s["base"], s["peak"], s["requests"]
	if mode == "compact":
		return base + tune["overhead_tokens"] + tune["summary_tokens"], (peak - base) / float(n - 1), 0.0, False
	st = s.get("start")
	if st and len(st) >= n_w and n > n_w + 1:
		first = st[:n_w]
		warm = int(sum(first[-1][:3]))
		usd = sum(r_in * a + r_cr * b + r_cc * c + r_out * d for a, b, c, d in first)
		return warm, max(peak - warm, 0) / float(n - n_w), usd, True
	warm = base + int(tune["overhead_tokens"])
	usd = r_cc * warm + n_w * r_cr * (base + warm) / 2.0 + n_w * r_out * s["out"]
	return warm, (peak - base) / float(n - 1), usd, False


def _prev_entry(prev, model, prov=None):
	"""Return the entry of MODEL in the previous tuning document PREV, or {}."""
	models = ((prev or {}).get("models") or {}) if isinstance(prev, dict) else {}
	e = models.get("%s/%s" % (prov, model)) or models.get(model)	# "provider/model" = the same model under a second provider
	return e if isinstance(e, dict) else {}


def recommend(rows, config, model_rates, hard_for=None, now=None, prev=None, tiers=None):
	"""Return the tuning document for the ledger ROWS.

	CONFIG is the kit config (context_tuning, main_context); MODEL_RATES(model) returns (input, cache_read, cache_creation, output)
	USD per 1M tokens or None; HARD_FOR(provider, model) returns the configured (soft, hard); PREV is the previous document: its active
	limits (`hard`, `soft`, `applied`) are always carried over unchanged, also for models without enough data now. A model without a
	previous limit has none (the configured limits apply). TIERS is the provider tier table for the floor per tier. Models without
	prices or with too few sessions in the window are listed with a `skipped` reason.
	"""
	cfg = config if isinstance(config, dict) else {}
	main_cfg = cfg.get("main_context") if isinstance(cfg.get("main_context"), dict) else {}
	tune = tune_config(cfg)
	mode = compact_config(main_cfg)["mode"]
	now = time.time() if now is None else now
	days = float(tune["window_days"])
	cutoff = now - days * 86400 if days > 0 else None
	doc = {"computed": timefmt.format_local(now, "%Y-%m-%dT%H:%M:%S"), "computed_ts": int(now), "mode": mode,
	       "params": {k: tune[k] for k in sorted(tune) if k not in ("enabled", "model_windows")}, "models": {}}
	for (prov, model), samples in sorted(session_samples(rows, tune["min_requests"]).items()):
		soft_cfg, hard_cfg = hard_for(prov, model) if hard_for else (200000, 300000)
		tier = model_tier(model, prov, tiers)
		window = model_window(model, tune["model_windows"])
		ceiling = tier_limit(tune["max_hard_limit"], tier) or int(hard_cfg)
		if window:
			ceiling = min(ceiling, window)
		recent = [s for s in samples if cutoff is None or (s["end"] is not None and s["end"] >= cutoff)]
		old = _prev_entry(prev, model, prov)
		mkey = model if (model not in doc["models"] or doc["models"][model].get("provider") == prov) else "%s/%s" % (prov, model)
		old_hard = old.get("hard") if type(old.get("hard")) is int and old.get("hard") > 0 else None
		entry = {"provider": prov, "tier": tier, "sessions": len(recent), "sessions_total": len(samples), "ceiling": ceiling,
		         "window": window, "previous": old_hard}
		if old_hard and type(old.get("soft")) is int and old["soft"] > 0:
			entry.update({"hard": old_hard, "soft": old["soft"]})	# the active limit never moves here
			if old.get("applied") is True:
				entry["applied"] = True
		rates = model_rates(model)
		if len(recent) < tune["min_sessions"]:
			entry["skipped"] = "%d session(s) in the window (%s), %d needed" % (
				len(recent), ("last %g days" % days) if cutoff else "all", tune["min_sessions"])
		elif not rates or not rates[1]:
			entry["skipped"] = "no cache-read price for this model (config \"pricing\")"
		if "skipped" in entry:
			if "hard" in entry:
				entry["kept"] = True
			doc["models"][mkey] = entry
			continue
		r_cr, r_cc, r_out = rates[1] / 1e6, rates[2] / 1e6, rates[3] / 1e6
		per = [sample_inputs(s, rates, tune, mode) for s in recent]
		base = int(statistics.median(s["base"] for s in recent))
		warm = int(statistics.median(p[0] for p in per))
		growth = float(statistics.median(p[1] for p in per))
		out_req = float(statistics.median(s["out"] for s in recent))
		if mode == "compact":
			restart_usd, handover_n = r_cc * warm + r_out * tune["summary_tokens"], 1
		else:
			restart_usd = float(statistics.median(p[2] for p in per)) + r_out * tune["handover_tokens"]
			handover_n = tune["handover_requests"]
		fixed = r_cc * growth + r_out * out_req
		opt = optimal_limit(warm, growth, restart_usd / r_cr, handover_n)
		floor = min(max(tune_floor(cfg, tune, prov, model, tier, tiers) or 0, 2 * base), ceiling)
		rec = max(min(_round_down(opt), ceiling), floor)
		ratio = float(soft_cfg) / float(hard_cfg) if hard_cfg else 2.0 / 3.0
		rec_soft = _round_down(base + (rec - base) * min(max(ratio, 0.1), 1.0), 1000) if rec > base else rec

		def cost(limit):
			"""Return the cost per useful request when restarting at LIMIT."""
			return cost_per_request(limit, warm, growth, r_cr, restart_usd, handover_n, fixed)

		at_ceiling, at_rec = cost(ceiling), cost(rec)
		at_active = cost(old_hard) if old_hard and old_hard > warm else None
		entry.update({"measured": sum(1 for p in per if p[3]), "base": base, "warm": warm, "growth": round(growth, 1),
		              "output_per_request": int(out_req), "restart_usd": round(restart_usd, 4), "handover_requests": handover_n,
		              "optimum": int(opt), "floor": floor, "recommended": rec, "recommended_soft": rec_soft,
		              "differs": bool(old_hard and abs(rec - old_hard) > float(tune["change_threshold"]) * old_hard),
		              "cache_read_usd_per_token": r_cr, "fixed_usd": round(fixed, 6),
		              "usd_per_request_at_ceiling": round(at_ceiling, 4), "usd_per_request_recommended": round(at_rec, 4),
		              "saving_pct": round(100.0 * (at_ceiling - at_rec) / at_ceiling, 1) if at_ceiling > 0 else 0.0})
		if at_active is not None:
			entry["usd_per_request"] = round(at_active, 4)	# at the active limit
		doc["models"][mkey] = entry
	for model, e in ((prev or {}).get("models") or {}).items():	# an applied limit survives a model that has no statistics now
		if model not in doc["models"] and isinstance(e, dict) and e.get("applied") is True and type(e.get("hard")) is int and type(e.get("soft")) is int:
			doc["models"][model] = {k: e[k] for k in ("provider", "hard", "soft", "applied") if k in e}
			doc["models"][model]["kept"] = True
	return doc


def run_tune(state, config, P, ledger=None, save=True, now=None):
	"""Recompute the tuned limits from <STATE>/session-stats.jsonl (or LEDGER) with the providers module P.

	Unless SAVE is false, writes <STATE>/context-limits.json and appends the history lines. Returns the document (also when no model
	has enough data: it then records the time of the check, so the hook does not parse the ledger again before `max_age_hours`).
	"""
	cfg = config if isinstance(config, dict) else {}
	rows = read_ledger(ledger or os.path.join(state, LEDGER_FILE))
	main_cfg = cfg.get("main_context") if isinstance(cfg.get("main_context"), dict) else {}

	def hard_for(prov, model=None):
		"""Return the configured (soft, hard) master limits of provider PROV for MODEL (the default ceiling)."""
		lim = P.resolve_provider_limits(main_cfg, provider=prov, defaults=P.main_defaults(main_cfg, prov, model, tiers))
		return int(lim["soft"]), int(lim["hard"])

	pricing = cfg.get("pricing") if isinstance(cfg.get("pricing"), dict) else None
	try:
		tiers = P.model_tiers(cfg)
	except Exception:
		tiers = None
	with _state_lock(state, save, PC.state_files().HOOK_WAIT):	# load + save under the lock of apply_limits: a parallel apply is never lost
		prev = load_tuned(state)
		doc = recommend(rows, cfg, lambda m: P.model_rates(m, pricing), hard_for, now, prev=prev, tiers=tiers)
		doc["ledger_rows"] = len(rows)
		if save:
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


def history_rows(doc):
	"""Return the history lines of the tuning document DOC: one per model (time, old/new limit, inputs, sample size)."""
	keys = ("provider", "tier", "previous", "hard", "soft", "applied", "recommended", "recommended_soft", "optimum", "differs", "kept", "skipped",
	        "sessions", "measured", "base", "warm", "growth", "restart_usd", "floor", "ceiling")
	out = []
	for model, e in sorted((doc.get("models") or {}).items()):
		row = {"ts": doc.get("computed"), "mode": doc.get("mode"), "model": model}
		row.update({k: e[k] for k in keys if k in e and e[k] is not None})
		out.append(row)
	return out


def append_history(state, doc, max_lines=2000):
	"""Append the history lines of DOC to <STATE>/context-tune-history.jsonl; keep the newest MAX_LINES lines. Errors are ignored."""
	path = history_path(state)
	try:
		sf = PC.state_files()
		sf.append_jsonl(path, history_rows(doc), sort_keys=True)
		if max_lines and os.path.getsize(path) > int(max_lines) * 400:
			lines = [raw for _, _, raw in sf.read_jsonl(path)]
			if len(lines) > max_lines:
				sf.rewrite_jsonl(path, lines[-int(max_lines):])
	except (OSError, TypeError, ValueError):
		pass


def read_history(state, n=20, model=None):
	"""Return the newest N history rows of STATE (all models, or only MODEL), oldest first."""
	rows = [r for r in PC.state_files().read_rows(history_path(state)) if model is None or r.get("model") == model]
	return rows[-int(n):] if n else rows


def active_summary(state, config):
	"""Return {enabled, computed, models: {model: {hard, soft, previous, applied, kept}}} of the active limits in the cached tuning result (for the dashboard)."""
	tune = tune_config(config)
	doc = load_tuned(state)
	models = {}
	for model, e in sorted((doc.get("models") or {}).items()):
		if isinstance(e, dict) and type(e.get("hard")) is int:
			models[model] = {k: e.get(k) for k in ("provider", "hard", "soft", "previous", "applied", "kept")}
	return {"enabled": tune["enabled"], "computed": doc.get("computed") or "", "models": models}


def compact_windows(provider, doc, config, settings, P, state=None):
	"""Return {model: native auto-compaction window} for the PROVIDER models of the tuning document DOC (Provider.compact_window).

	The window is the hard limit of that model + `context_tuning.compact_buffer` (default 45000, Claude 34000). The hard limit: an
	applied model limit (also with tuning off), then provider_rules.<provider>.master_context, the tuned limit (tuning enabled), then
	the model's recommendation; a model with none of these is left out (its window is left alone). Sub-agent caps never raise the
	window: it is shared by every session of the model. With idle-ready compaction on (auto_compact, require_idle), the window keeps
	`native_margin` above the hard limit plus the host's own margin, so the kit's request comes first. STATE is accepted for
	compatibility and not read.
	"""
	cfg = config if isinstance(config, dict) else {}
	rules = (settings or {}).get("provider_rules") if isinstance(settings, dict) else None
	rule = (rules or {}).get(provider) if isinstance(rules, dict) else None
	fixed = rule.get("master_context") if isinstance(rule, dict) and type(rule.get("master_context")) is int else None
	tune = tune_config(cfg)
	tuned_on = tune["enabled"]
	ccfg = compact_config(cfg.get("main_context"))
	native_margin = ccfg["native_margin"] if ccfg["mode"] == "compact" and ccfg["require_idle"] else None
	try:
		tiers = P.model_tiers(cfg)
	except Exception:
		tiers = None
	out = {}
	for model, e in sorted((doc.get("models") or {}).items()):
		if isinstance(e, dict) and e.get("provider") == provider:
			active_hard = e.get("hard")
			if type(active_hard) is not int or active_hard <= 0:
				active_hard = None
			hard = active_hard if active_hard and e.get("applied") is True else fixed
			if not hard and tuned_on:
				hard = active_hard
			if not hard and type(e.get("recommended")) is int and e["recommended"] > 0:
				hard = e["recommended"]
			if not hard:
				continue	# no limit of its own: never borrow another model's or tier's limit
			out[model] = P.get_provider(provider).compact_window(int(hard) + tune_buffer(cfg, tune, provider, model, tiers), 0, native_margin)
	return out


def claude_windows(doc, config, settings, P, state=None):
	"""Return compact_windows() of the provider "claude" (`context-tune --apply-claude`, config `claude_settings`)."""
	return compact_windows("claude", doc, config, settings, P, state)


def gemini_windows(doc, config, settings):
	"""Return {model: compression threshold} for Gemini models with a known context window."""
	tune = tune_config(config)
	rules = (settings or {}).get("provider_rules")
	rule = rules.get("gemini") if isinstance(rules, dict) else None
	fixed = rule.get("master_context") if isinstance(rule, dict) else None
	if type(fixed) is not int or fixed <= 0:
		fixed = None
	out = {}
	for model, entry in (doc.get("models") or {}).items():
		if not isinstance(entry, dict) or entry.get("provider") != "gemini":
			continue
		window = model_window(model, tune["model_windows"])
		if not window:
			continue
		active = entry.get("hard")
		hard = active if entry.get("applied") is True else fixed
		if not hard:
			hard = active if tune["enabled"] and active else entry.get("ceiling") or 300000
		out[model] = min(1.0, (int(hard) + int(tune["compact_buffer"])) / window)
	return out


def tuned_path(state):
	"""Return the path of the cached tuning result in the state dir STATE."""
	return os.path.join(state, TUNED_FILE)


def load_tuned(state):
	"""Return the cached tuning document of STATE, or {} when there is none or it is unreadable."""
	try:
		with open(tuned_path(state), encoding="utf-8") as f:
			doc = json.load(f)
		return doc if isinstance(doc, dict) else {}
	except (OSError, ValueError):
		return {}


def save_tuned(state, doc, write_atomic):
	"""Write the tuning document DOC to STATE with WRITE_ATOMIC(path, text); a damaged old file is backed up first, an unreadable one is
	not overwritten (OSError)."""
	os.makedirs(state, exist_ok=True)
	PC.state_files().protect(tuned_path(state), dict)
	write_atomic(tuned_path(state), json.dumps(doc, indent=1, sort_keys=True))


def tuned_limits(state, model, config=None):
	"""Return (soft, hard) of the active limit of MODEL in STATE, or None (no active limit, or an unapplied one while the tuning is off in CONFIG)."""
	if not model:
		return None
	e = (load_tuned(state).get("models") or {}).get(model)
	if isinstance(e, dict) and type(e.get("hard")) is int and type(e.get("soft")) is int and e["hard"] > 0:
		if e.get("applied") is True or tune_config(config)["enabled"]:
			return e["soft"], e["hard"]
	return None


def applied_limits(state, model):
	"""Return (soft, hard) applied for MODEL (`apply_limits`: dashboard, `context-tune --apply`), or None; independent of `context_tuning.enabled`."""
	e = (load_tuned(state).get("models") or {}).get(model) if model else None
	if isinstance(e, dict) and e.get("applied") is True and type(e.get("hard")) is int and type(e.get("soft")) is int and e["hard"] > 0:
		return e["soft"], e["hard"]
	return None


def cost_at(entry, limit):
	"""Return the cost per useful request (USD) of restarting at LIMIT, from the inputs stored in the tuning ENTRY of a model, or None."""
	try:
		warm, growth, r_cr = float(entry["warm"]), float(entry["growth"]), float(entry["cache_read_usd_per_token"])
		restart, n, fixed = float(entry["restart_usd"]), float(entry["handover_requests"]), float(entry["fixed_usd"])
	except (KeyError, TypeError, ValueError):
		return None
	if not _is_num(limit) or limit <= warm:
		return None
	return cost_per_request(limit, warm, growth, r_cr, restart, n, fixed)


def check_limits(config, model, hard, soft):
	"""Return (hard, soft) as ints when they are valid limits for MODEL, else raise ValueError: positive whole numbers, soft <= hard, hard within the model window."""
	for name, v in (("hard", hard), ("soft", soft)):
		if type(v) is not int or v <= 0:
			raise ValueError("The %s limit must be a positive whole number of tokens" % name)
	if soft > hard:
		raise ValueError("The soft limit must not be above the hard limit")
	window = model_window(model, tune_config(config)["model_windows"])
	if window and hard > window:
		raise ValueError("The hard limit must not be above the context window of %s (%d tokens)" % (model, window))
	return hard, soft


def apply_limits(state, config, model, hard, soft, write_atomic, provider="", now=None):
	"""Make (HARD, SOFT) the active limit of MODEL: `hard`, `soft` and `applied: true` in its entry of <STATE>/context-limits.json.

	Creates the entry (with PROVIDER) when missing, keeps every other field and entry, appends one history line, and returns the
	entry. Raises ValueError for an empty model or invalid limits (check_limits) and writes nothing then. The read-modify-write runs
	under the lock of the state file, so a parallel recompute (run_tune) neither loses it nor is lost.
	"""
	model = str(model or "").strip()
	if not model:
		raise ValueError("A model is required")
	hard, soft = check_limits(config, model, hard, soft)
	now = time.time() if now is None else now
	with _state_lock(state):
		doc = load_tuned(state)
		models = doc.setdefault("models", {})
		if not isinstance(models, dict):
			models = doc["models"] = {}
		entry = models.get(model) if isinstance(models.get(model), dict) else {}
		old = entry.get("hard") if type(entry.get("hard")) is int else None
		entry.update({"hard": hard, "soft": soft, "applied": True, "previous": old})
		if provider:
			entry["provider"] = provider
		entry.pop("kept", None)
		models[model] = entry
		save_tuned(state, doc, write_atomic)
		append_history(state, {"computed": timefmt.format_local(now, "%Y-%m-%dT%H:%M:%S"), "mode": doc.get("mode"),
		                       "models": {model: entry}}, tune_config(config)["history_max_lines"])
	return entry


def seen_path(state):
	"""Return the path of the file that records the recommendations the user has been shown."""
	return os.path.join(state, SEEN_FILE)


def load_seen(state):
	"""Return {model: {provider, hard, soft, time}} of the recommendations shown so far; {} when missing or unreadable."""
	try:
		with open(seen_path(state), encoding="utf-8") as f:
			doc = json.load(f)
		models = doc.get("models") if isinstance(doc, dict) else None
		return {m: e for m, e in models.items() if isinstance(e, dict)} if isinstance(models, dict) else {}
	except (OSError, ValueError):
		return {}


def is_new_recommendation(rec, active_hard, seen, threshold):
	"""Return True when the recommended hard limit REC differs from ACTIVE_HARD by more than THRESHOLD (share) and was not shown
	before: SEEN = the entry of load_seen for the model (or None) holds a hard limit that REC differs from by more than THRESHOLD."""
	if type(rec) is not int or not active_hard or abs(rec - active_hard) <= threshold * active_hard:
		return False
	old = seen.get("hard") if isinstance(seen, dict) else None
	return type(old) is not int or old <= 0 or abs(rec - old) > threshold * old


def mark_seen(state, provider, recommendations, write_atomic, now=None):
	"""Record RECOMMENDATIONS = {model: (hard, soft)} of PROVIDER as shown; returns the models written.

	The read-modify-write runs under the state file lock. A damaged old file is backed up and replaced (state_files.protect);
	an unreadable one raises OSError and nothing is written."""
	now = time.time() if now is None else now
	stamp = timefmt.format_local(now, "%Y-%m-%dT%H:%M:%S")
	with _state_lock(state):
		models = load_seen(state)
		for model, (hard, soft) in recommendations.items():
			models[model] = {"provider": provider, "hard": hard, "soft": soft, "time": stamp}
		os.makedirs(state, exist_ok=True)
		PC.state_files().protect(seen_path(state), dict)
		write_atomic(seen_path(state), json.dumps({"models": models}, indent=1, sort_keys=True))
	return sorted(recommendations)


def is_stale(state, config, ledger=None, now=None):
	"""Return True when the cached result is older than `max_age_hours` and the ledger changed after it (or there is no result)."""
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
	return now - tm >= float(tune["max_age_hours"]) * 3600 and lm > tm


def write_snapshot(state, snap, write_atomic):
	"""Write the pre-compaction snapshot SNAP (dict) to STATE; `pending` stays true until the state was re-injected."""
	snap = dict(snap)
	snap.setdefault("ts", time.time())
	snap["pending"] = True
	os.makedirs(state, exist_ok=True)
	write_atomic(os.path.join(state, SNAPSHOT_FILE), json.dumps(snap, indent=1))


def read_snapshot(state):
	"""Return the pre-compaction snapshot of STATE, or {}."""
	try:
		with open(os.path.join(state, SNAPSHOT_FILE), encoding="utf-8") as f:
			doc = json.load(f)
		return doc if isinstance(doc, dict) else {}
	except (OSError, ValueError):
		return {}


def mark_reinjected(state, write_atomic, now=None):
	"""Set `pending` to false in the snapshot of STATE (the compacted session has its state back)."""
	snap = read_snapshot(state)
	if snap:
		snap["pending"] = False
		snap["reinjected"] = time.time() if now is None else now
		write_atomic(os.path.join(state, SNAPSHOT_FILE), json.dumps(snap, indent=1))


def log_compaction(state, row):
	"""Append ROW (pre/post compaction event) to <state>/compactions.jsonl; errors are ignored."""
	try:
		os.makedirs(state, exist_ok=True)
		with open(os.path.join(state, COMPACTIONS_FILE), "a", encoding="utf-8") as f:
			f.write(json.dumps(dict(row, ts=row.get("ts") or time.time())) + "\n")
	except (OSError, TypeError, ValueError):
		pass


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


def claude_window(hard, agent_cap, native_margin=None):
	"""Return Provider.compact_window() of the provider "claude"."""
	return _providers().get_provider("claude").compact_window(hard, agent_cap, native_margin)


def apply_claude_windows(settings_path, windows, write_atomic, dry_run=False):
	"""Return the changes of Provider.apply_compact_windows() of the provider "claude"."""
	return _providers().get_provider("claude").apply_compact_windows(settings_path, windows, write_atomic, dry_run)


def apply_gemini_windows(settings_path, windows, write_atomic, dry_run=False):
	"""Return the changes to the shared Gemini CLI compression threshold."""
	return _providers().get_provider("gemini").apply_compact_windows(settings_path, windows, write_atomic, dry_run)


def native_window_update(project, config, provider, model, hard, P):
	"""Move the native auto-compaction window of MODEL after its hard limit became HARD; return {path, model, old, new} or None.

	Only for a PROVIDER with a settings-file window (Provider.COMPACT_SETTINGS_FILE), and only when the settings file
	(main_context.auto_compact.claude_settings, else the provider's default under PROJECT) already holds a window for MODEL
	(Provider.held_compact_window): nothing is created. The window is computed by compact_windows (hard limit + compact_buffer, above
	the sub-agent cap) and written by Provider.apply_compact_windows. Open sessions read the file at start, so they need a restart.
	Errors leave the file as it was (None).
	"""
	prov = P.get_provider(provider)
	if prov is None or not prov.COMPACT_SETTINGS_FILE:
		return None
	target = compact_config((config or {}).get("main_context"))["claude_settings"] or prov.COMPACT_SETTINGS_FILE
	path = target if os.path.isabs(target) else os.path.join(project, target)
	try:
		held = prov.held_compact_window(path, model)
		if type(held) is not int:
			return None
		cfg = dict(config or {}, context_tuning=dict(tune_config(config), enabled=True))
		doc = {"models": {model: {"provider": provider, "hard": int(hard), "ceiling": int(hard)}}}
		windows = compact_windows(provider, doc, cfg, {}, P, P.state_dir(project, cfg))
		changes = prov.apply_compact_windows(path, windows, P.write_atomic)
	except (OSError, ValueError, AttributeError, TypeError):
		return None
	return {"path": path, "model": model, "old": held, "new": windows.get(model)} if changes else None
