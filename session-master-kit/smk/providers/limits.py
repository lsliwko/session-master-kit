"""Context limits, tuning of the limits and guard events per provider and model."""
import hashlib
import json
import os
import re
import sys
import time

from smk.base import platform_compat as PC
from smk.providers.detection import env_provider_hint
from smk.providers.files import safe_float, safe_int
from smk.providers.registry import DEFAULT_PRICING, DEFAULT_PROVIDER
from smk.providers.transcripts import provider_of_transcript
from smk.providers.view import KIT_DIR, View, loader


def resolve_provider_limits(cfg, path=None, defaults=None, provider=None):
	"""Merge base CFG with CFG['by_provider'][provider] when present (10.5.0)."""
	out = dict(defaults or {})
	if isinstance(cfg, dict):
		for k, v in cfg.items():
			if k != "by_provider":
				out[k] = v
		bp = cfg.get("by_provider")
		if isinstance(bp, dict):
			prov = provider or (provider_of_transcript(path) if path else (env_provider_hint() or DEFAULT_PROVIDER))
			sub = bp.get(prov)
			if isinstance(sub, dict):
				out.update(sub)
	return out


AGENT_CAP = 200000	# context limit of a sub-agent without a configured one
AGENT_CAP_ROOM = 50000	# room a general limit leaves below a known model window, else the host compacts before the limit is reached
BRIEF_CONTEXT_LINE = re.compile(r"(?m)^[ \t]*CONTEXT: ([\d,]+) tokens \(([^\r\n]*)\)\.[ \t]*\r?$")


def _provider_default(provider, key, model=None, tiers=None):
	"""Return context_tuning.provider_default(PROVIDER, KEY, MODEL, TIERS), or None without the module."""
	tuning = _context_tuning_module()
	try:
		return tuning.provider_default(provider, key, model, tiers) if tuning is not None else None
	except Exception:
		return None


def main_defaults(main_cfg, provider, model=None, tiers=None):
	"""Return the default {"soft", "hard"} master limits of PROVIDER for MODEL under the config section `main_context` MAIN_CFG.

	The provider's own defaults (Provider.CONTEXT_DEFAULTS for its tiers) apply only when the project sets neither a soft nor a hard
	limit for it (main_context or main_context.by_provider); otherwise, and for other providers, 200000 / 300000.
	"""
	own = resolve_provider_limits(main_cfg, provider=provider)
	soft, hard = _provider_default(provider, "soft", model, tiers), _provider_default(provider, "hard", model, tiers)
	if "soft" in own or "hard" in own or not soft or not hard:
		return {"soft": 200000, "hard": 300000}
	return {"soft": min(soft, hard), "hard": hard}


def agent_context_ceiling(config, model=None):
	"""Upper bound for estimated and manual per-agent caps, including the model's context window."""
	cfg = config.get("context_cap")
	maximum = safe_int(cfg.get("max_agent_tokens"), 400000) if isinstance(cfg, dict) else 400000
	ceiling = maximum if maximum > 0 else 400000
	if model:
		tuning = _context_tuning_module()
		window = tuning.model_window(model, tuning.tune_config(config)["model_windows"])
		if window:
			ceiling = min(ceiling, window - AGENT_CAP_ROOM if window > 2 * AGENT_CAP_ROOM else window)
	return ceiling


def brief_context_limit(text):
	"""Recover an assigned limit from the generated CONTEXT line, leaving default limits unset."""
	match = BRIEF_CONTEXT_LINE.search(text)
	if match and match[2].startswith(("manual override", "estimate: ")):
		tokens = safe_int(match[1].replace(",", ""), 0)
		if tokens > 0:
			return {"tokens": tokens, "reason": match[2]}
	return {}


def agent_context_rows(state):
	"""Read the active agent registrations that carry a per-agent cap."""
	rows = PC.state_files().read_json(os.path.join(state, "procs.json"), [], kind=list)
	return [r for r in rows if isinstance(r, dict) and r.get("kind") == "agent" and not (r.get("done") or r.get("archived"))
	        and isinstance(r.get("context_limit"), dict) and type(r["context_limit"].get("tokens")) is int and r["context_limit"]["tokens"] > 0]


def agent_limits(config, provider, model=None, settings=None, agent_cap=None):
	"""Return (context limit in tokens, strong factor) of a sub-agent of PROVIDER that runs MODEL.

	Limit, highest priority first: CONTEXT_CAP_TOKENS, the assigned AGENT_CAP, `context_cap.by_model` (longest matching model key), the
	dashboard's provider_rules.<provider>.agent_context, context_cap.by_provider, context_cap.tokens, the provider default
	(Provider.CONTEXT_DEFAULTS "agent" for the model's tier), AGENT_CAP. A limit that is not
	set for the model stays AGENT_CAP_ROOM below the model's context window when that window is known. Bad values are skipped.
	"""
	cap = config.get("context_cap")
	lim = resolve_provider_limits(cap, provider=provider)
	tuning = _context_tuning_module() if model else None
	by_model = lim.get("by_model") if isinstance(lim.get("by_model"), dict) else {}
	own = {}
	for key in sorted(by_model, key=len, reverse=True) if tuning else ():
		if key and isinstance(by_model[key], dict) and tuning._key_in_name(key.lower(), str(model).lower()):
			own = by_model[key]
			break
	factor = safe_float(own.get("strong_factor"), safe_float(lim.get("strong_factor"), 1.5))
	env = safe_int(os.environ.get("CONTEXT_CAP_TOKENS"), 0)
	if env > 0:
		return env, factor
	if type(agent_cap) is int and agent_cap > 0:
		return min(agent_cap, agent_context_ceiling(config, model)), factor
	tokens = safe_int(own.get("tokens"), 0)
	if tokens > 0:
		return tokens, factor
	rules = (settings or {}).get("provider_rules")
	rule = rules.get(provider) if isinstance(rules, dict) else None
	base = cap if isinstance(cap, dict) else {}
	for value in (rule.get("agent_context") if isinstance(rule, dict) else None, lim.get("tokens"), base.get("tokens"),
	              _provider_default(provider, "agent", model), AGENT_CAP):
		tokens = safe_int(value, 0)
		if tokens > 0:
			break
	window = tuning.model_window(model) if tuning else None
	if window and window > 2 * AGENT_CAP_ROOM:
		tokens = min(tokens, window - AGENT_CAP_ROOM)
	return tokens, factor


def context_limits(provider, config, settings, model=None, state=None):
	"""Return the role-specific token limits shared by the dashboard and the hooks (`agent_context`: the provider's, see agent_limits()).

	Master limits, highest priority first: the limit applied to MODEL (dashboard button or `master.py context-tune --apply`, stored in
	<STATE>/context-limits.json with its soft limit; only when MODEL and STATE are given; works with the tuning off), the dashboard's
	provider_rules.<provider>.master_context / master_soft (provider-wide), the active limit of an older tuning run for MODEL (not
	applied; only with `context_tuning.enabled`), then main_context(.by_provider) of the config, then main_defaults() (the provider's
	defaults for the model's tier, else 200000 / 300000). The tuning
	itself only recommends. A soft limit is never above its hard limit.
	"""
	main = resolve_provider_limits(config.get("main_context"), provider=provider, defaults=main_defaults(config.get("main_context"), provider, model))
	rules = settings.get("provider_rules")
	rule = rules.get(provider) if isinstance(rules, dict) else None
	rule = rule if isinstance(rule, dict) else {}
	def limit(key, default):
		"""Return the positive integer the provider rule sets for KEY, else DEFAULT."""
		value = rule.get(key)
		return value if type(value) is int and value > 0 else int(default)
	soft_base, hard_base, tuned, applied = int(main["soft"]), int(main["hard"]), None, None
	if model and state:
		applied = _applied_limits(state, model)
		tuned = None if applied else _tuned_limits(state, model, config)
		if tuned:
			soft_base, hard_base = tuned
	if applied:
		hard, soft = applied[1], applied[0]
	else:
		hard, soft = limit("master_context", hard_base), limit("master_soft", soft_base)
	out = {"master_context": hard, "master_soft": min(soft, hard),
	       "agent_context": agent_limits(config, provider, settings=settings)[0], "task_loop_enabled": rule.get("task_loop_enabled") is not False}
	if applied:
		out["applied"] = True
	elif tuned and type(rule.get("master_context")) is not int:
		out["tuned"] = True
	return out


_CONTEXT_TUNING_MODULE = []	# one-element cache: the loaded context_tuning module (or None when it cannot be loaded)


def _context_tuning_module():
	"""Load context_tuning.py from the kit folder once per process; None when it is missing or fails to load."""
	if _CONTEXT_TUNING_MODULE:
		return _CONTEXT_TUNING_MODULE[0]
	mod = None
	try:
		import importlib.util
		path = os.path.join(KIT_DIR, "context_tuning.py")
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = loader().spec("session_master_context_tuning", path)
			mod = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(mod)
			mod._REGISTRY = View()	# context_tuning reads the provider tables from this registry instead of loading another copy
		finally:
			sys.dont_write_bytecode = prev
	except Exception:
		mod = None
	_CONTEXT_TUNING_MODULE.append(mod)
	return mod


def _applied_limits(state, model):
	"""Return (soft, hard) applied for MODEL from context_tuning.py, or None (module missing, nothing applied)."""
	mod = _context_tuning_module()
	if mod is None:
		return None
	try:
		return mod.applied_limits(state, model)
	except Exception:
		return None


def _tuned_limits(state, model, config):
	"""Return (soft, hard) of the active limit of MODEL from context_tuning.py, or None (module missing, no limit, unapplied and tuning off)."""
	mod = _context_tuning_module()
	if mod is None:
		return None
	try:
		return mod.tuned_limits(state, model, config)
	except Exception:
		return None


def model_rates(model, pricing_cfg=None):
	"""Return (input, cache_read, cache_creation, output) USD per 1M tokens for MODEL, or None when no price matches.

	Config "pricing" wins over DEFAULT_PRICING; the longest key contained in the model id matches.
	"""
	model = str(model or "").lower()
	if isinstance(pricing_cfg, dict):
		for k in sorted(pricing_cfg.keys(), key=len, reverse=True):
			if k.lower() in model:
				v = pricing_cfg[k]
				if isinstance(v, dict):
					return (float(v.get("input", 0)), float(v.get("cache_read", 0)),
					        float(v.get("cache_creation", v.get("input", 0))), float(v.get("output", 0)))
				if isinstance(v, (list, tuple)) and len(v) >= 4:
					return tuple(float(x) for x in v[:4])
				break
	for k in sorted(DEFAULT_PRICING.keys(), key=len, reverse=True):
		if k in model:
			return DEFAULT_PRICING[k]
	return None


def estimate_usd(row, pricing_cfg=None):
	"""Estimate USD spend for a session-stats ledger row using config 'pricing' or DEFAULT_PRICING; 0.0 when the model has no price (10.5.0)."""
	if not isinstance(row, dict):
		return 0.0
	rates = model_rates(row.get("model"), pricing_cfg)
	if rates is None:
		return 0.0
	r_in, r_cr, r_cc, r_out = rates
	return ((float(row.get("input") or 0) * r_in
	         + float(row.get("cache_read") or 0) * r_cr
	         + float(row.get("cache_creation") or 0) * r_cc
	         + float(row.get("output") or 0) * r_out) / 1_000_000.0)


def record_guard_event(state, guard, data, pricing=None, over_cap=None):
	"""Advisory post-tool hooks cannot verify prevented reads. Keep only counts and a replay key."""
	try:
		row = {"ts": time.time(), "guard": guard, "tokens_saved": 0, "usd_saved": 0.0}
		call_id = data.get("tool_use_id") or data.get("tool_call_id") or (data.get("toolCall") or {}).get("id")
		if call_id:
			key = json.dumps([data.get("session_id"), call_id, guard])
			row["event_id"] = hashlib.sha256(key.encode()).hexdigest()
		if guard == "reread":
			result = data.get("tool_response")
			if isinstance(result, dict):
				result = (result.get("file") or result)
				if isinstance(result, dict):
					result = result.get("content") or result.get("text")
			if isinstance(result, str) and result:
				tokens = (len(result) + 3) // 4
				row["potential_tokens"] = tokens
				row["potential_usd"] = estimate_usd({"model": data.get("model"), "input": tokens}, pricing) or None
		if over_cap is not None:
			row["over_cap"] = over_cap
		with open(os.path.join(state, "guard-savings.jsonl"), "a", encoding="utf-8") as f:
			f.write(json.dumps(row) + "\n")
	except (OSError, TypeError, ValueError, AttributeError):
		pass  # Telemetry must never change the hook response.
