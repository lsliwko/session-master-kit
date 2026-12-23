"""Provider rules and the context limits per role of the general settings."""
import os

from smk.dashboard import shared
from smk.upkeep import facts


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
	for key in ("master_context", "agent_context", "research_context"):
		if key in rule:
			if (type(rule[key]) is not int or rule[key] <= 0) and not (key == "research_context" and rule[key] == "max"):
				raise ValueError("Context limits must be positive whole token counts")
			out[key] = rule[key]
	for key in ("master_cache_ttl", "agent_cache_ttl"):
		if rule.get(key) in ("5m", "1h"):
			out[key] = rule[key]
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


def _limit_text(view):
	"""Return the sentence that explains the role VIEW (context_tuning.role_view) in the rules dialog."""
	if view["role"] == "research":
		text = "The model maximum: %s tokens (%s)" % (format(view["limit"], ","), view["model"] or "model unknown") if view["source"].startswith("max") else ""
	elif view["recommended"]:
		pct = view["cost_change_pct"]
		text = "Matches the recommendation" if view["matches"] else "Recommended: %s%s" % (
			format(view["recommended"], ","), "" if pct is None else " \u00b7 cost per request %+d %%" % pct)
		text += " \u00b7 " + view["reason"]
	else:
		text = "No recommendation: " + view["reason"]
	if view.get("research"):
		text += "; %d deep-research session(s) left out" % view["research"]
	return ". ".join(t for t in (view["note"][:1].upper() + view["note"][1:], text) if t)


def _role_limit_rows(pid, settings):
	"""Return the context limits of provider PID for the rules dialog: one row per role (master, agent, research).

	A row is the role view of context_tuning (the limit in use, its source, the recommendation or the reason there is none) with `label`,
	`value` (what the input shows: the set value, "max" for the model maximum), `new` (a recommendation not shown before) and the sentence
	`recommendation`. Nothing changes by itself: see _save_role_limits.
	"""
	if shared.CT is None:
		return []
	try:
		doc = shared.CT.load_tuned(shared.M.STATE)
		seen = shared.CT.load_seen(shared.M.STATE)
		threshold = shared.CT.tune_config(shared.M.CONFIG)["change_threshold"]
		rows = []
		for role in shared.P.ROLES:
			view = shared.CT.role_view(shared.P, shared.M.STATE, shared.M.CONFIG, settings, pid, role, doc)
			view.update(label=shared.CT.ROLE_LABELS[role], value="max" if view["source"].startswith("max") else view["set"],
			            new=shared.CT.is_new_recommendation(view, seen.get("%s/%s" % (pid, role)), threshold), recommendation=_limit_text(view))
			if role in shared.CT.cache_ttl.ROLES:
				view["cache"] = shared.CT.cache_ttl.view(shared.P, shared.M.STATE, shared.M.CONFIG, shared.M.PROJECT, pid, role, doc,
				                                         shared.CT.compact_config)
			rows.append(view)
		return rows
	except Exception:
		return []


def _mark_limits_seen(provider):
	"""Record the recommendations of PROVIDER as shown (the rules dialog was opened). Returns (ok, {roles: [...]}).

	Limits are not touched. Nothing is written when the provider has no recommendation."""
	if shared.CT is None:
		return False, {"error": "context_tuning module not available"}
	if provider not in shared.P.PROVIDERS:
		return False, {"error": f"unknown provider: {provider}"}
	entry = (shared.CT.load_tuned(shared.M.STATE).get("providers") or {}).get(provider) or {}
	recs = {role: entry[role]["recommended"] for role in shared.CT.TUNED_ROLES if type((entry.get(role) or {}).get("recommended")) is int}
	if not recs:
		return True, {"roles": []}
	try:
		return True, {"roles": shared.CT.mark_seen(shared.M.STATE, provider, recs, shared.P.write_atomic)}
	except OSError as ex:
		return False, {"error": f"could not record the shown recommendations: {ex}"}


def _save_role_limits(provider, limits):
	"""Set context limits of PROVIDER: LIMITS = {master | agent | research: tokens | "recommended" | "max" (research) | None (the default)},
	and cache lifetimes: {master_cache | agent_cache: "5m" | "1h" | None (no choice)}.

	All values are validated first, then written together (context_tuning.apply_role_limits); a master limit also moves the host's
	compaction window when its settings file already holds one. Returns (ok, payload) with the message, the new `limits` rows and the
	moved `window` or None.
	"""
	if shared.CT is None:
		return False, {"error": "context_tuning module not available"}
	if provider not in shared.P.PROVIDERS:
		return False, {"error": f"unknown provider: {provider}"}
	if not isinstance(limits, dict) or not limits:
		return False, {"error": "limits must be an object {master | agent | research: tokens | \"recommended\" | \"max\" | null}"}
	entry = (shared.CT.load_tuned(shared.M.STATE).get("providers") or {}).get(provider) or {}
	plan = {}
	ttl = {k[:-len("_cache")]: v for k, v in limits.items() if k.endswith("_cache")}
	limits = {k: v for k, v in limits.items() if not k.endswith("_cache")}
	for role, value in limits.items():
		if value == "recommended":
			own = entry.get(role) if role in shared.CT.TUNED_ROLES else None
			value = (own or {}).get("recommended")
			if type(value) is not int:
				return False, {"error": f"{shared.CT.ROLE_LABELS.get(role, role)}: no recommendation ({(own or {}).get('skipped') or 'no statistics yet'})"}
		plan[role] = value
	try:
		shared.CT.cache_ttl.check(shared.P, shared.M.CONFIG, shared.M.PROJECT, provider, ttl, shared.CT.compact_config)	# before anything is written
		window = shared.CT.apply_role_limits(shared.M.STATE, shared.M.PROJECT, shared.M.CONFIG, provider, plan, shared.P)
		if ttl:
			shared.CT.cache_ttl.apply(shared.P, shared.M.STATE, shared.M.CONFIG, shared.M.PROJECT, provider, ttl, shared.CT.compact_config)
		facts.note_setting(shared.M.STATE, "general-settings.json", "dashboard")
	except ValueError as ex:
		return False, {"error": str(ex)}
	except OSError as ex:
		return False, {"error": f"limits not saved: {ex}"}
	msg = "Limits saved: " + ", ".join(["%s %s" % (shared.CT.ROLE_LABELS[r], "default" if v is None else v if v == "max" else format(v, ",")) for r, v in plan.items()]
	                                  + ["%s cache lifetime %s; open sessions need a restart" % (shared.CT.ROLE_LABELS[r], v or "no choice") for r, v in ttl.items()])
	if window and "error" in window:
		msg += " \u00b7 compaction window NOT written (%s): change the line there to \"autoCompactWindow\": %s" % (window["error"], window["new"])
		window = None
	elif window:
		msg += " \u00b7 %s compaction window set to %s; open sessions need a restart" % (_PROVIDER_LABELS.get(provider, provider), format(window["new"], ","))
	return True, dict(message=msg, limits=_role_limit_rows(provider, shared.P.saved_settings(shared.M.STATE, shared.M.CONFIG)), window=window)
