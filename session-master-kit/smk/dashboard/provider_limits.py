"""Provider rules and per-model limits of the general settings."""
import os
import re

from smk.dashboard import shared


REFRESH_SECONDS = 5	# default refresh interval of the page
_PROVIDER_LABELS = {p.NAME: (getattr(p, "LABEL", None) or p.NAME) for p in shared.P.iter_providers()}
_REVIEW_MODELS = frozenset(m for p in shared.P.iter_providers() for m in getattr(p, "REVIEW_MODELS", ()))


def _detect_provider_available(prov):
	"""Best-effort local availability check for a provider CLI/runtime."""
	if hasattr(shared.P, "detect_provider_available"):
		return bool(shared.P.detect_provider_available(prov))
	return False


def _general_settings_path():
	"""Path of general-settings.json in the state folder."""
	return os.path.join(shared.M.STATE, "general-settings.json")


_DEFAULT_PROVIDER_RULES = {p.NAME: dict(getattr(p, "DEFAULT_RULE", None) or {}) for p in shared.P.iter_providers() if getattr(p, "DEFAULT_RULE", None)}
_COMPLEXITY_LEVELS = (("very_low", "Very Low"), ("low", "Low"), ("medium", "Medium"), ("high", "High"), ("very_high", "Very High"))
_COMPLEXITY_LABELS = dict(_COMPLEXITY_LEVELS)
_MAX_INSTRUCTIONS_LEN = 2000


def _context_rule(rule):
	"""Retain only explicitly set per-provider limits, leaving project defaults dynamic."""
	out = {}
	for key in ("master_context", "master_soft", "agent_context"):
		if key in rule:
			if key == "master_soft" and rule[key] is None:
				continue	# no provider-wide soft limit
			if type(rule[key]) is not int or rule[key] <= 0:
				raise ValueError("Context limits must be positive whole token counts")
			out[key] = rule[key]
	if "master_soft" in out and out["master_soft"] > out.get("master_context", out["master_soft"]):
		raise ValueError("The soft limit must not be above the hard limit")
	if "task_loop_enabled" in rule:
		if not isinstance(rule["task_loop_enabled"], bool):
			raise ValueError("Task loop must be enabled or disabled")
		out["task_loop_enabled"] = rule["task_loop_enabled"]
	return out


def _low_rule(rule):
	"""Return the stored low-reserve fields of a provider rule: `low_below_pct` (0..100) and `low_instructions` (text). Raises
	ValueError for a value that is not a percentage or a text. Empty values are dropped."""
	out = {}
	value = rule.get("low_below_pct")
	if value is not None and value != "":
		if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
			raise ValueError("Low below must be a percentage between 0 and 100")
		out["low_below_pct"] = value
	text = rule.get("low_instructions")
	if text is not None:
		if not isinstance(text, str):
			raise ValueError("Low-reserve instructions must be a string")
		if len(text.strip()) > _MAX_INSTRUCTIONS_LEN:
			raise ValueError(f"Low-reserve instructions too long (max {_MAX_INSTRUCTIONS_LEN} chars)")
		if text.strip():
			out["low_instructions"] = text.strip()
	return out


def _normalize_provider_rules(raw_rules):
	"""Ignore legacy task filters while preserving instructions and complexity (the provider's default unless the rule names one)."""
	if not isinstance(raw_rules, dict):
		return {}
	out = {}
	for k, v in raw_rules.items():
		pid = str(k or "").strip().lower()
		if pid not in shared.P.PROVIDERS or not isinstance(v, dict):
			continue
		instr = str(v.get("instructions") or "").strip()[:_MAX_INSTRUCTIONS_LEN]
		complexity_raw = shared.P.rule_complexity(pid, v).strip().lower().replace("-", "_").replace(" ", "_")
		complexity = complexity_raw if complexity_raw in _COMPLEXITY_LABELS else ""
		try:
			ctx = _context_rule(v)
		except ValueError:
			ctx = {}
		try:
			_low_rule(v)
		except ValueError:
			v = {k: x for k, x in v.items() if not k.startswith("low_")}
		low = _low_rule(v)
		if instr or "complexity" in v or ctx or low:
			out[pid] = {"instructions": instr, "complexity": complexity, **ctx, **low}
	return out


def _ktok(n):
	"""Return the token count N as "152k"."""
	return "%dk" % round(int(n) / 1000.0)


def _model_limit_rows(pid, settings):
	"""Return the per-model context limits of provider PID for the rules dialog, one row per model with a tuning entry.

	A row holds the effective `hard` / `soft` (what the hooks use), its `source` (applied | provider | tuned | configured), the
	model's `window`, the recommendation (`recommended`, `recommended_soft`, `matches`, `cost_change_pct` against the effective hard
	limit) or the `reason` there is none, and the sentence `recommendation`. Nothing changes by itself: see _save_model_limits.
	"""
	if shared.CT is None:
		return []
	try:
		doc = shared.CT.load_tuned(shared.M.STATE)
		tune = shared.CT.tune_config(shared.M.CONFIG)
		seen = shared.CT.load_seen(shared.M.STATE)
	except Exception:
		return []
	rules = settings.get("provider_rules") if isinstance(settings, dict) else None
	rule = rules.get(pid) if isinstance(rules, dict) and isinstance(rules.get(pid), dict) else {}
	rows = []
	for model, e in sorted((doc.get("models") or {}).items()):
		if not isinstance(e, dict) or e.get("provider") != pid:
			continue
		eff = shared.P.context_limits(pid, shared.M.CONFIG, settings, model=model, state=shared.M.STATE)
		hard, soft = eff["master_context"], eff["master_soft"]
		source = "applied" if eff.get("applied") else ("provider" if type(rule.get("master_context")) is int else ("tuned" if eff.get("tuned") else "configured"))
		row = {"model": model, "hard": hard, "soft": soft, "source": source, "window": shared.CT.model_window(model, tune["model_windows"])}
		rec, rec_soft = e.get("recommended"), e.get("recommended_soft")
		if type(rec) is int and type(rec_soft) is int:
			now_cost, rec_cost = shared.CT.cost_at(e, hard), shared.CT.cost_at(e, rec)
			pct = round(100.0 * (rec_cost - now_cost) / now_cost) if now_cost and rec_cost is not None else None
			row.update({"recommended": rec, "recommended_soft": rec_soft, "matches": hard == rec and soft == rec_soft, "cost_change_pct": pct,
			            "new": shared.CT.is_new_recommendation(rec, hard, seen.get(model), tune["change_threshold"])})
			row["recommendation"] = "Matches the recommendation" if row["matches"] else "Recommended: %s hard / %s soft%s" % (
				_ktok(rec), _ktok(rec_soft), "" if pct is None else " \u00b7 cost per request %+d %%" % pct)
		else:
			row["reason"] = str(e.get("skipped") or "no recommendation yet")
			row["recommendation"] = row["reason"][:1].upper() + row["reason"][1:]
		rows.append(row)
	return rows


def _mark_limits_seen(provider):
	"""Record the recommendations of every model of PROVIDER as shown (the rules dialog was opened). Returns (ok, {models: [...]}).

	Limits are not touched. Nothing is written when the provider has no recommendation."""
	if shared.CT is None:
		return False, {"error": "context_tuning module not available"}
	if provider not in shared.P.PROVIDERS:
		return False, {"error": f"unknown provider: {provider}"}
	doc = shared.CT.load_tuned(shared.M.STATE)
	recs = {m: (e["recommended"], e["recommended_soft"]) for m, e in (doc.get("models") or {}).items()
	        if isinstance(e, dict) and e.get("provider") == provider and type(e.get("recommended")) is int and type(e.get("recommended_soft")) is int}
	if not recs:
		return True, {"models": []}
	try:
		return True, {"models": shared.CT.mark_seen(shared.M.STATE, provider, recs, shared.P.write_atomic)}
	except OSError as ex:
		return False, {"error": f"could not record the shown recommendations: {ex}"}


def _save_model_limits(provider, models):
	"""Make per-model context limits of PROVIDER active: MODELS = {model: {"hard": N, "soft": N} | {"recommended": true}}.

	All entries are validated first (context_tuning.check_limits, a recommendation must exist), then written (apply_limits); a Claude
	model whose settings file already holds a native compaction window gets the new window. Returns (ok, payload) with the message,
	the new `models` rows and the `windows` that were moved.
	"""
	if shared.CT is None:
		return False, {"error": "context_tuning module not available"}
	if provider not in shared.P.PROVIDERS:
		return False, {"error": f"unknown provider: {provider}"}
	if not isinstance(models, dict) or not models:
		return False, {"error": "models must be an object {model: {hard, soft} | {recommended: true}}"}
	doc = shared.CT.load_tuned(shared.M.STATE)
	plan = []
	for model, spec in models.items():
		name = str(model or "").strip()
		if not re.fullmatch(r"[\w./:@+_-]{1,120}", name) or not isinstance(spec, dict):
			return False, {"error": f"Invalid model limits for {name or 'model'}"}
		if spec.get("recommended") is True:
			e = (doc.get("models") or {}).get(name) or {}
			if type(e.get("recommended")) is not int or type(e.get("recommended_soft")) is not int:
				return False, {"error": f"{name}: no recommendation ({e.get('skipped') or 'no statistics yet'})"}
			hard, soft = e["recommended"], e["recommended_soft"]
		else:
			hard, soft = spec.get("hard"), spec.get("soft")
		try:
			shared.CT.check_limits(shared.M.CONFIG, name, hard, soft)
		except ValueError as ex:
			return False, {"error": f"{name}: {ex}"}
		plan.append((name, hard, soft))
	windows = []
	for name, hard, soft in plan:
		shared.CT.apply_limits(shared.M.STATE, shared.M.CONFIG, name, hard, soft, shared.P.write_atomic, provider=provider)
		win = shared.CT.native_window_update(shared.M.PROJECT, shared.M.CONFIG, provider, name, hard, shared.P)
		if win:
			windows.append(win)
	msg = "; ".join(f"{n}: {_ktok(h)} hard / {_ktok(s)} soft" for n, h, s in plan)
	if windows:
		msg += f" · {_PROVIDER_LABELS.get(provider, provider)} native window set to " + ", ".join(f"{_ktok(w['new'])} ({w['model']})" for w in windows) + "; open sessions may need a restart"
	return True, dict(message="Limits applied: " + msg, models=_model_limit_rows(provider, shared.P.saved_settings(shared.M.STATE, shared.M.CONFIG)), windows=windows)
