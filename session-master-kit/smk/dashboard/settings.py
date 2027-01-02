"""General settings of the dashboard: read, normalise and save, provider quota updates."""
import json
import math
import os
import re

from smk.agents import reviewers
from smk.base import bounds
from smk.base import timefmt
from smk.upkeep import facts
from smk.dashboard import embedding_queue, provider_limits, question_search
from smk.dashboard import shared
from smk.providers.models import AGENT_LAUNCH_MODES, AGENT_LENGTHS, agent_launch_modes as launch_modes_of, merge_launch_modes
from smk.search import embedding_model

_UNSET = object()
WARNING_SETTINGS = ("tool_hints", "hook_warnings")


def warning_ignores():
	"""The names that can be shown again in Context window options."""
	out = {}
	for field in WARNING_SETTINGS:
		block = shared.M.CONFIG.get(field)
		names = block.get("ignore") if isinstance(block, dict) else None
		out[field] = {"ignore": list(dict.fromkeys(n for n in names if isinstance(n, str)))} if isinstance(names, list) else {"ignore": []}
	return out


def _save_warning_ignore(field, names, ignore):
	"""Add or remove warning names in the existing project configuration, under the dashboard settings lock."""
	from smk.dashboard import api_core, projects_panel
	from smk.project.names import set_field

	state_files = shared.PC.state_files()
	try:
		with projects_panel._settings_lock():
			files = projects_panel._files()
			path = next((p for p in reversed(files) if field in files[p][1]), next(reversed(files), None))
			if path is None or os.path.islink(path):
				raise api_core.ApiError(422, "unprocessable", "Not saved: there is no settings file of its own to change.")
			raw, data = files[path]
			block = data.get(field)
			if block is False:
				raise api_core.ApiError(409, "conflict", "These warnings are turned off in settings.")
			block = block if isinstance(block, dict) else {}
			old = block.get("ignore")
			old = old if isinstance(old, list) else []
			new = old + [n for n in names if n not in old] if ignore else [n for n in old if n not in names]
			if new != old:
				source = raw.decode("utf-8")
				span = projects_panel._span(source, field) if isinstance(data.get(field), dict) else None
				block = dict(block, ignore=new)
				if span:
					start, end = span
					changed = source[:start] + set_field(source[start:end], "ignore", new) + source[end:]
				else:
					changed = set_field(source, field, block)
				projects_panel._save_config(path, raw, changed, dict(data, **{field: block}))
			shared.M.CONFIG[field] = block
	except state_files.LockTimeout:
		raise api_core.ApiError(503, "busy", "Not saved. The settings are busy. Try again shortly.") from None
	except (OSError, ValueError) as ex:
		raise api_core.ApiError(422, "unprocessable", "Could not save ignored warnings: %s" % ex) from ex


def _read_general_settings(master_provider=None, usage_stats=None, native_providers=(), search_only=False):
	"""Load project general settings (allowed session providers, per-provider task rules & instructions)."""
	lock = shared.M.read_lock() or {}
	mp = (master_provider or lock.get("provider") or shared.P.env_provider_hint() or shared.P.DEFAULT_PROVIDER).strip().lower()
	if mp not in shared.P.PROVIDERS:
		mp = shared.P.DEFAULT_PROVIDER

	raw = shared.P.saved_settings(shared.M.STATE, shared.M.CONFIG, path=provider_limits._general_settings_path())
	cfg_gs = shared.M.CONFIG.get("general_settings")
	rules = raw.get("provider_rules")
	if not isinstance(rules, dict) and isinstance(cfg_gs, dict):
		rules = cfg_gs.get("provider_rules")
	merged_rules = provider_limits._normalize_provider_rules(rules)

	follow_master_only = bool(raw.get("follow_master_only", True))
	saved_provs = [p for p in (raw.get("enabled_providers") or []) if p in shared.P.PROVIDERS]
	saved_provs = list(dict.fromkeys(saved_provs))
	if follow_master_only or not saved_provs:
		effective = [mp]
		follow_master_only = True
	else:
		effective = saved_provs

	delegation_instructions = str(raw.get("delegation_instructions") or "").strip()[:provider_limits._MAX_INSTRUCTIONS_LEN]
	embed_model = embedding_model(raw)
	switches = question_search.switches(raw)
	consolidate = raw.get("suggest_doc_consolidations", True) is True

	def local_models(prov):
		"""Keep transient discovery failures distinct when checking embedding setup."""
		if prov.NAME == "ollama" and prov.NAME in effective and embed_model and any(switches.values()):
			status, models = shared.P.probe_ollama_models(report_timeout=True)
			if status == "timeout":
				return "unavailable", models, {"model_probe_timeout": True}
		else:
			status, models = prov.local_models()
		return status, models, {}

	if search_only:
		catalog = []
		if embed_model and any(switches.values()):
			for prov in shared.P.iter_providers():
				if prov.NAME in effective and prov.LOCAL and prov.EMBED_MODEL_SETTING:
					discovery, models, detail = local_models(prov)
					catalog.append(dict(id=prov.NAME, model_discovery=discovery, installed_models=list(models), **detail))
		return dict(enabled_providers=effective, ollama_embed_model=embed_model, providers_catalog=catalog,
		            suggest_doc_consolidations=consolidate, **switches)

	cross_provider_allowed = (len(effective) > 1) or (effective != [mp])
	cfg_tiers = shared.P.model_tiers(shared.M.CONFIG, raw)
	cfg_efforts = shared.P.model_tier_efforts(shared.M.CONFIG, raw)
	quotas = shared.PQ.probe_all_providers(state_dir=shared.M.STATE, config=shared.M.CONFIG, general_settings=raw, usage_stats=usage_stats,
	                               measured_usage=usage_stats is not None) if shared.PQ is not None else {}
	thresholds = shared.PQ.resolve_thresholds(config=shared.M.CONFIG, general_settings=raw) if shared.PQ is not None else {}
	quota_warnings = []
	catalog = []
	try:	# 10.8.1: one quality summary per snapshot (was re-read once per provider inside the loop)
		quality_by_provider = (shared.MQ.summarize_by_provider_and_model(shared.M.PROJECT, shared.M.CONFIG).get("by_provider") or {}) if shared.MQ else {}
	except Exception:
		quality_by_provider = {}
	for prov in shared.P.iter_providers():
		pid = prov.NAME
		tiers = cfg_tiers.get(pid) if isinstance(cfg_tiers.get(pid), dict) else shared.P.DEFAULT_MODEL_TIERS.get(pid, {})
		is_local = bool(prov.LOCAL)
		installed_models = []
		detail = {}
		live = None if is_local else prov.live_models(shared.PQ)
		if is_local:
			model_discovery, installed, detail = local_models(prov)
			installed_models = list(installed)
			models = installed_models
		elif live is not None:
			model_discovery, models = live[0], list(live[1])
		elif shared.P.known_models(pid, shared.M.CONFIG):
			# No live listing exists for this provider's CLI: show the known models, flagged as unverified by model_discovery.
			models = shared.P.known_models(pid, shared.M.CONFIG)
			model_discovery = "known"
		else:
			# Configured tiers are suggestions, not proof that this account can use a model.
			models = []
			model_discovery = "unsupported"
		models_detail = [{"name": m, "available": True} for m in models]
		avail_models = list(models)
		q = quotas.get(pid) or {
			"provider": pid, "remaining_pct": None, "status": "unknown", "window": "",
			"resets_at": "", "source": "none", "detail": "", "used_24h_tokens": None, "used_7d_tokens": None,
			"used_24h_usd": None, "used_7d_usd": None, "has_override": False,
		}
		if pid in native_providers:
			q["store_usage"] = True
		if pid in effective and q.get("status") in ("exhausted", "low", "login_required") and not prov.agent_quota_advisory(q.get("source")):
			lbl = provider_limits._PROVIDER_LABELS.get(pid, pid)
			skip = q["status"] == "login_required" or (q["status"] == "exhausted" and thresholds.get("skip_exhausted", True))
			pct_s = f"{q['remaining_pct']:.0f}%" if q.get("remaining_pct") is not None else ""
			win_s = f" {q['window']}" if q.get("window") else ""
			if q.get("remaining_pct") is None:
				quota_warnings.append(f"{'Auto-skip ' if skip else ''}{lbl} ({q['detail']})")
			elif skip:
				quota_warnings.append(f"Auto-skip {lbl} ({pct_s}{win_s} left <= {thresholds['block_below_pct']:.0f}%)")
			else:
				quota_warnings.append(f"Low quota: {lbl} ({pct_s}{win_s} left)")
		if pid in effective and is_local and not avail_models:
			lbl = provider_limits._PROVIDER_LABELS.get(pid, pid)
			quota_warnings.append(f"No local models installed for {lbl}" if model_discovery == "empty" else f"Model probe unavailable for {lbl}")
		prule = merged_rules.get(pid) or {}
		review_pool = reviewers.agent_providers(shared.P)
		_limit_rows = provider_limits._role_limit_rows(pid, raw)
		if pid == "copilot" and pid not in review_pool:
			_limit_rows = [r for r in _limit_rows if r["role"] != "review"]
		_ticks = {"provider_rules": merged_rules}
		_reviewing = [p for p in review_pool if p in effective and reviewers.ticked(p, _ticks, shared.M.CONFIG)]
		catalog.append({
			"id": pid,
			"label": provider_limits._PROVIDER_LABELS.get(pid, pid),
			"models": models,
			"models_detail": models_detail,
			"available_models": avail_models,
			"model_discovery": model_discovery,
			**detail,
			"configured_models": [] if is_local else list(dict.fromkeys(str(v).strip() for v in tiers.values() if str(v or "").strip())),
			"installed_models": installed_models,
			"is_local": is_local,
			"embed_model_setting": prov.EMBED_MODEL_SETTING,
			"detected": provider_limits._detect_provider_available(pid),
			"selected_model": prov.selected_model(),
			"model_list_note": prov.MODEL_LIST_NOTES.get(model_discovery, ""),
			"quota_hint": prov.QUOTA_HINT,
			"is_master": pid == mp,
			"use_for_reviews": reviewers.ticked(pid, _ticks, shared.M.CONFIG),
			"reviews_last": _reviewing == [pid],
			"enabled": pid in effective,
			"quota": q,
			"model_tiers": tiers,
			"model_tier_efforts": cfg_efforts.get(pid, {}),
			"native_agent_modes": list(prov.NATIVE_AGENT_LAUNCHES),
			"effort_levels": prov.EFFORT_LEVELS,
			"effort_levels_by_model": prov.model_effort_levels(),
			"offered_models": prov.offered_models(),
			"offered_model_case_sensitive": prov.MODEL_ID_CASE_SENSITIVE,
			"instructions": str(prule.get("instructions") or ""),
			"complexity": shared.P.rule_complexity(pid, prule),
			"low_instructions": str(prule.get("low_instructions") or ""),
			**(shared.PQ.low_view(pid, q, shared.M.CONFIG, {"provider_rules": merged_rules}) if shared.PQ is not None and hasattr(shared.PQ, "low_view") else {"low_below_pct": None, "low_now": ""}),
			"low_below_saved": prule.get("low_below_pct"),	# also a saved value that has no effect, so that it can be cleared
			**shared.P.context_limits(pid, shared.M.CONFIG, raw),
			**{r["role"] + "_context": r["limit"] for r in _limit_rows},	# for the provider's top / deep model: its window caps the limit
			"limits": _limit_rows,
			"moves_compact_window": prov.MOVES_COMPACT_WINDOW,	# a saved master limit also moves the host's compaction window
			"new_limits": [{"role": r["role"], "label": r["label"], "recommended": r["recommended"]} for r in _limit_rows if r["new"]],
			"new_lifetimes": [{"role": r["role"], "label": r["label"], "recommended": r["cache"]["recommended"]}
			                  for r in _limit_rows if (r.get("cache") or {}).get("new")],
			"quality_summary": quality_by_provider.get(pid) if shared.MQ else None,
		})
	# Order: enabled first, then detected, then remaining — within each group prefer remaining quota and deprioritize low/exhausted
	order_idx = {pid: idx for idx, pid in enumerate(shared.P.PROVIDERS)}
	def _catalog_sort_key(c):
		"""Sort key of a provider card: enabled first, then detected, not exhausted, quota rank, master, configured order."""
		q = c.get("quota") or {}
		q_rk = shared.PQ.provider_quota_rank_key(c["id"], q) if (shared.PQ is not None and hasattr(shared.PQ, "provider_quota_rank_key")) else (1, 0.0, 0)
		is_exh = 1 if q.get("status") in ("exhausted", "login_required") else 0
		return (
			0 if c["enabled"] else (1 if c["detected"] else 2),
			is_exh,
			q_rk,
			0 if c["is_master"] else 1,
			order_idx.get(c["id"], 999),
		)
	catalog.sort(key=_catalog_sort_key)
	return {
		"master_provider": mp,
		"follow_master_only": follow_master_only,
		"enabled_providers": effective,
		"ollama_embed_model": embed_model,
		"suggest_doc_consolidations": consolidate,
		"self_compaction": shared.P.self_compaction_on(raw),
		**dict(zip(("safety_net_compaction", "safety_net_compaction_minutes", "safety_net_compaction_tokens"),
		           shared.P.safety_net(raw, shared.P.role_limit("claude", "master", shared.M.CONFIG, raw)["tokens"]))),
		**switches,
		"cross_provider_allowed": cross_provider_allowed,
		"provider_rules": merged_rules,
		"agent_launch_modes": {pid: launch_modes_of(pid, raw) for pid in shared.P.PROVIDERS},
		"default_model_tiers": shared.P.model_tiers(shared.M.CONFIG),
		"default_model_tier_efforts": shared.P.model_tier_efforts(shared.M.CONFIG),
		"model_tiers": cfg_tiers,
		"model_tier_efforts": cfg_efforts,
		"default_provider_rules": provider_limits._DEFAULT_PROVIDER_RULES,
		"complexity_levels": [{"id": key, "label": label} for key, label in provider_limits._COMPLEXITY_LEVELS],
		"delegation_instructions": delegation_instructions,
		"quota_thresholds": thresholds,
		"value_limits": bounds.VALUE_LIMITS,
		"tuning": shared.CT.status(shared.M.STATE, shared.M.CONFIG) if shared.CT is not None else None,
		"quota_warnings": quota_warnings,
		"updated_at": str(raw.get("updated_at") or ""),
		"providers_catalog": catalog,
	}


_RULE_KEYS = ("instructions", "complexity", "master_context", "agent_context", "research_context", "review_context", "task_loop_enabled",
              "low_below_pct", "low_instructions", "master_soft",
              "use_for_reviews")


def _save_general_settings(*args, **kwargs):
	"""Persist the general settings under a file lock (parallel saves do not lose each other's change); see _save_general_settings_locked."""
	try:
		with shared.PC.state_files().locked(provider_limits._general_settings_path()):
			return _save_general_settings_locked(*args, **kwargs)
	except OSError as ex:
		return False, {"error": f"settings not saved: {ex}"}


def _save_general_settings_locked(
	enabled_providers=None,
	follow_master_only=None,
	quota_thresholds=None,
	provider_rules=None,
	delegation_instructions=None,
	apply_default_rules=None,
	model_tiers=None,
	ollama_embed_model=None,
	semantic_docs=_UNSET,
	semantic_questions=_UNSET,
	suggest_doc_consolidations=_UNSET,
	nudge_rows=_UNSET,
	agent_launch_modes=_UNSET,
	self_compaction=_UNSET,
	nudge_changes=None,
	safety_net_compaction=_UNSET,
	safety_net_compaction_minutes=_UNSET,
	safety_net_compaction_tokens=_UNSET,
):
	"""Persist allowed session providers, per-provider task rules, free-text instructions & quota thresholds."""
	lock = shared.M.read_lock() or {}
	mp = (lock.get("provider") or shared.P.env_provider_hint() or shared.P.DEFAULT_PROVIDER).strip().lower()
	if mp not in shared.P.PROVIDERS:
		mp = shared.P.DEFAULT_PROVIDER

	existing, damaged = shared.P.read_or_keep(provider_limits._general_settings_path())

	doc = dict(existing)
	if agent_launch_modes is not _UNSET:
		if not isinstance(agent_launch_modes, dict):
			return False, {"error": "agent_launch_modes must be an object"}
		for pid, mode in agent_launch_modes.items():
			if pid not in shared.P.PROVIDERS:
				return False, {"error": f"unknown provider: {pid}"}
			named = mode if isinstance(mode, dict) else dict.fromkeys(AGENT_LENGTHS, mode)
			if not named or any(length not in AGENT_LENGTHS or value not in AGENT_LAUNCH_MODES for length, value in named.items()):
				return False, {"error": f"agent_launch_modes.{pid} must be one of {', '.join(AGENT_LAUNCH_MODES)}, "
				               "or an object with short and/or long set to one of them"}
		modes = doc.get("agent_launch_modes")
		if not isinstance(modes, dict):
			modes = {}
		# a partial object keeps the other length of what is in effect: the saved value, else the project's
		base = merge_launch_modes((shared.M.CONFIG.get("general_settings") or {}).get("agent_launch_modes") or {}, modes)
		for pid, mode in agent_launch_modes.items():
			if isinstance(mode, dict):
				mode = {**launch_modes_of(pid, {"agent_launch_modes": base}), **mode}
			modes = {**modes, pid: mode}
		doc["agent_launch_modes"] = modes
	cfg_gs = shared.M.CONFIG.get("general_settings")
	merge_defaults = agent_launch_modes is _UNSET or provider_rules is not None or apply_default_rules or model_tiers is not None
	if nudge_rows is _UNSET and merge_defaults and isinstance(cfg_gs, dict):
		for key in ("follow_master_only", "enabled_providers", "provider_rules", "model_tiers"):
			if key in cfg_gs:
				doc.setdefault(key, cfg_gs[key])
	if nudge_rows is not _UNSET:
		from smk.pluginhost import loader
		from smk.upkeep import nudges
		intervals = loader.loop_intervals()
		combined = dict(cfg_gs) if isinstance(cfg_gs, dict) else {}
		combined.update(existing)
		try:
			if nudge_changes is not None:	# applied here, under the settings lock
				nudge_rows = nudges.patched(shared.M.CONFIG, combined, nudge_changes.get("changes", []), nudge_changes.get("deleted", []), intervals)
			doc.update(nudges.update(shared.M.CONFIG, combined, nudge_rows, intervals))
		except ValueError as ex:
			return False, {"error": str(ex)}
	if follow_master_only is not None and not isinstance(follow_master_only, bool):
		return False, {"error": "follow_master_only must be true or false"}
	if apply_default_rules is not None and not isinstance(apply_default_rules, bool) and not (isinstance(apply_default_rules, list)
	        and all(isinstance(p, str) and p.strip().lower() in shared.P.PROVIDERS for p in apply_default_rules)):
		return False, {"error": "apply_default_rules must be true, false or a list of provider ids (%s)" % ", ".join(shared.P.PROVIDERS)}
	before = dict(doc)	# as in use until this save
	if follow_master_only is True:
		doc["follow_master_only"] = True
		doc["enabled_providers"] = []
	elif enabled_providers is not None:
		if not isinstance(enabled_providers, list):
			return False, {"error": "enabled_providers must be a list"}
		clean = []
		for p in enabled_providers:
			ps = str(p or "").strip().lower()
			if ps not in shared.P.PROVIDERS:
				return False, {"error": f"unknown provider: {ps}"}
			if ps not in clean:
				clean.append(ps)
		if not clean:
			return False, {"error": "select at least one provider"}
		is_default = (clean == [mp] and not shared.P.get_provider(mp).AGENT_OPT_IN)
		doc["follow_master_only"] = is_default
		doc["enabled_providers"] = [] if is_default else clean
	elif nudge_rows is _UNSET and merge_defaults and "follow_master_only" not in doc:
		doc["follow_master_only"] = True
		doc["enabled_providers"] = []

	for name, value in (("semantic_docs", semantic_docs), ("semantic_questions", semantic_questions),
	                    ("suggest_doc_consolidations", suggest_doc_consolidations), ("self_compaction", self_compaction),
	                    ("safety_net_compaction", safety_net_compaction)):
		if value is not _UNSET:
			if not isinstance(value, bool):
				return False, {"error": f"{name} must be a boolean"}
			doc[name] = value
	if safety_net_compaction_minutes is not _UNSET:
		if type(safety_net_compaction_minutes) is not int or not 5 <= safety_net_compaction_minutes <= 55:
			return False, {"error": "safety_net_compaction_minutes must be a whole number from 5 to 55"}
		doc["safety_net_compaction_minutes"] = safety_net_compaction_minutes
	if ollama_embed_model is not None:
		if not isinstance(ollama_embed_model, str) or not re.fullmatch(r"[\w./:@+_-]{0,120}", ollama_embed_model.strip()):
			return False, {"error": "Ollama model ID: at most 120 letters, digits or . / : @ + _ - (or leave it blank)"}
		doc["ollama_embed_model"] = ollama_embed_model.strip()

	# Merge only the submitted tiers so other providers and partial overrides survive.
	if model_tiers is not None:
		if not isinstance(model_tiers, dict):
			return False, {"error": "model_tiers must be an object"}
		saved_tiers = dict(doc["model_tiers"]) if isinstance(doc.get("model_tiers"), dict) else {}
		defaults = shared.P.model_tiers(shared.M.CONFIG)
		default_efforts = shared.P.model_tier_efforts(shared.M.CONFIG)
		for pid, changes in model_tiers.items():
			if pid not in shared.P.PROVIDERS or not isinstance(changes, dict):
				return False, {"error": "Invalid provider or tier mapping"}
			values = dict(saved_tiers[pid]) if isinstance(saved_tiers.get(pid), dict) else {}
			for tier, value in changes.items():
				model, effort = shared.P.parse_model_tier(value) if isinstance(value, str) else ("", "")
				if tier not in defaults.get(pid, {}) or not re.fullmatch(r"[\w./:@+_-]{1,120}", model):
					return False, {"error": f"Invalid model ID for {pid} {tier}: use 1 to 120 letters, digits or . / : @ + _ - (tiers: {', '.join(defaults.get(pid, {}))})"}
				try:
					effort = shared.P.validate_effort(pid, model, effort)
				except ValueError as exc:
					return False, {"error": str(exc)}
				# Inherit defaults after reset, including later project configuration changes.
				if model == defaults[pid][tier] and effort == default_efforts[pid][tier]:
					values.pop(tier, None)
				else:
					values[tier] = f"{model}, {effort}" if effort else model
			if values:
				saved_tiers[pid] = values
			else:
				saved_tiers.pop(pid, None)
		doc["model_tiers"] = saved_tiers

	# Retain legacy metadata on disk. Activity labels are for reporting only.
	cur_rules = dict(doc["provider_rules"]) if isinstance(doc.get("provider_rules"), dict) else {}
	if provider_rules is not None:
		if not isinstance(provider_rules, dict):
			return False, {"error": "provider_rules must be an object"}
		for k, v in provider_rules.items():
			pid = str(k or "").strip().lower()
			if pid not in shared.P.PROVIDERS:
				return False, {"error": f"unknown provider: {pid}"}
			if v is None:
				cur_rules.pop(pid, None)
				continue
			if not isinstance(v, dict):
				return False, {"error": f"provider_rules.{pid} must be an object"}
			v = dict(v)
			v.pop("activities", None)	# a retired field that older callers send
			prev_rule = dict(cur_rules[pid]) if isinstance(cur_rules.get(pid), dict) else {}
			if "use_for_reviews" in v and not isinstance(v["use_for_reviews"], bool):
				return False, {"error": f"provider_rules.{pid}.use_for_reviews must be a boolean"}
			unknown = sorted(set(v) - set(_RULE_KEYS))
			if unknown:
				return False, {"error": f"provider_rules.{pid} has unknown fields: {', '.join(unknown)} (allowed: {', '.join(_RULE_KEYS)})"}
			for role in shared.P.ROLES:
				if role + "_context" in v and v[role + "_context"] is None:	# null = back to the default
					del v[role + "_context"]
					prev_rule.pop(role + "_context", None)
			try:
				if shared.CT is not None:
					for role in shared.P.ROLES:
						if role + "_context" in v:
							shared.CT.check_role_limit(shared.P, shared.M.STATE, shared.M.CONFIG, pid, role, v[role + "_context"])
				ctx = provider_limits._context_rule(dict(prev_rule, **v))
			except ValueError as ex:
				return False, {"error": str(ex)}
			if "instructions" in v:
				raw_instr = v.get("instructions")
				if raw_instr is None:
					instr = ""
				elif isinstance(raw_instr, str):
					instr = raw_instr.strip()
					if len(instr) > provider_limits._MAX_INSTRUCTIONS_LEN:
						return False, {"error": f"instructions too long (max {provider_limits._MAX_INSTRUCTIONS_LEN} chars)"}
				else:
					return False, {"error": f"provider_rules.{pid}.instructions must be a string"}
			else:
				instr = str(prev_rule.get("instructions") or "")
			if "complexity" in v:
				raw_complexity = v.get("complexity")
				if raw_complexity is None:
					complexity = None	# back to the provider's default
				elif isinstance(raw_complexity, str):
					complexity_key = raw_complexity.strip().lower().replace("-", "_").replace(" ", "_")
					if complexity_key and complexity_key not in provider_limits._COMPLEXITY_LABELS:
						return False, {"error": f"unknown complexity: {raw_complexity.strip()}"}
					complexity = complexity_key
				else:
					return False, {"error": f"provider_rules.{pid}.complexity must be a string"}
			else:
				complexity = prev_rule.get("complexity")
			try:
				provider_limits._low_rule({"low_below_pct": prev_rule.get("low_below_pct")})
			except ValueError:	# a saved value outside the range counts as not saved
				prev_rule = {k: x for k, x in prev_rule.items() if k != "low_below_pct"}
			try:
				low = provider_limits._low_rule(dict(prev_rule, **v))
			except ValueError as ex:
				return False, {"error": str(ex)}
			if ({"low_below_pct", "low_instructions"} & set(v) and "low_below_pct" in low and shared.PQ is not None
			        and pid not in shared.PQ.reserve_rules(shared.M.CONFIG, {"provider_rules": {pid: low}})):
				return False, {"error": "Low below has no effect without low-reserve instructions: write the instructions, or clear Low below"}
			cur_rules[pid] = dict(prev_rule, instructions=instr, complexity=complexity, **ctx)
			for field in ("low_below_pct", "low_instructions"):
				cur_rules[pid].pop(field, None)
			cur_rules[pid].update(low)
			if complexity is None:
				cur_rules[pid].pop("complexity")
			cur_rules[pid].pop("master_soft", None)	# a leftover of older kits
			if "use_for_reviews" in v:
				cur_rules[pid]["use_for_reviews"] = v["use_for_reviews"]
		doc["provider_rules"] = cur_rules
	# Keep one enabled provider eligible for automatic reviews.
	unticked = any(v is None or v.get("use_for_reviews") is False for v in (provider_rules or {}).values())
	switched = (enabled_providers is not None or follow_master_only is not None) and reviewers.reviewers(before, shared.M.CONFIG, mp, shared.P) != []
	if (unticked or switched) and reviewers.reviewers(doc, shared.M.CONFIG, mp, shared.P) == []:
		return False, {"error": "at least one enabled provider stays ticked for reviews"}

	if apply_default_rules:
		if isinstance(apply_default_rules, list):
			targets = [str(p or "").strip().lower() for p in apply_default_rules if str(p or "").strip().lower() in shared.P.PROVIDERS]
			overwrite = False
		else:
			eff = [mp] if (doc.get("follow_master_only") or not doc.get("enabled_providers")) else list(doc.get("enabled_providers") or [])
			targets = [p for p in eff if p != mp]	# never the master's own limits
			overwrite = True
		for pid in targets:
			prev = cur_rules[pid] if isinstance(cur_rules.get(pid), dict) else {}
			if pid in provider_limits._DEFAULT_PROVIDER_RULES and (overwrite or not (prev.get("instructions") and prev.get("complexity"))):
				kept = {} if overwrite else {k: v for k, v in prev.items() if v not in (None, "")}	# enabling a provider keeps what is saved
				cur_rules[pid] = dict(prev, **dict(provider_limits._DEFAULT_PROVIDER_RULES[pid], **kept))
		doc["provider_rules"] = cur_rules

	if safety_net_compaction_tokens is not _UNSET:	# after the rules: the hard limit of this same save counts
		hard = shared.P.role_limit("claude", "master", shared.M.CONFIG, doc)["tokens"]
		least = shared.P.safety_net_least(hard)
		if type(safety_net_compaction_tokens) is not int or not least <= safety_net_compaction_tokens <= hard:
			return False, {"error": "safety_net_compaction_tokens must be a whole number from %d to %d (the hard limit)" % (least, hard)}
		doc["safety_net_compaction_tokens"] = safety_net_compaction_tokens

	if delegation_instructions is not None:
		if not isinstance(delegation_instructions, str):
			return False, {"error": "delegation_instructions must be a string"}
		clean_di = delegation_instructions.strip()
		if len(clean_di) > provider_limits._MAX_INSTRUCTIONS_LEN:
			return False, {"error": f"delegation_instructions too long (max {provider_limits._MAX_INSTRUCTIONS_LEN} chars)"}
		doc["delegation_instructions"] = clean_di

	if quota_thresholds is not None:
		if not isinstance(quota_thresholds, dict):
			return False, {"error": "quota_thresholds must be an object"}
		cur_th = dict(doc.get("quota_thresholds") or {})
		unknown = sorted(set(quota_thresholds) - set(shared.PQ.DEFAULT_THRESHOLDS))
		if unknown:
			return False, {"error": f"quota_thresholds has unknown fields: {', '.join(unknown)} (allowed: {', '.join(shared.PQ.DEFAULT_THRESHOLDS)})"}
		try:
			for key, value in quota_thresholds.items():
				cur_th[key] = shared.PQ.threshold_value(key, value)
		except ValueError as ex:
			return False, {"error": str(ex)}
		now = shared.PQ.resolve_thresholds(shared.M.CONFIG, {"quota_thresholds": cur_th}, clamp=False)	# the values in use
		if {"warn_below_pct", "block_below_pct"} & set(quota_thresholds):
			block, warn = now["block_below_pct"], now["warn_below_pct"]
			if block > warn:
				return False, {"error": f"Skip below ({block:g} %) must not be above Warn below ({warn:g} %)"}
		doc["quota_thresholds"] = cur_th

	doc["updated_at"] = timefmt.format_local()

	check_target = (ollama_embed_model is not None or enabled_providers is not None or follow_master_only is not None
	                or semantic_docs is not _UNSET or semantic_questions is not _UNSET)
	if check_target:
		previous = question_search.embedding_plan()
	path = provider_limits._general_settings_path()
	try:
		os.makedirs(os.path.dirname(path), exist_ok=True)
		shared.P.write_atomic(path, json.dumps(dict(doc, schema=1), indent=2))
	except OSError as ex:
		return False, {"error": f"failed to write general settings: {ex}"}

	if nudge_rows is not _UNSET:
		facts.note_setting(shared.M.STATE, "general-settings.json", "dashboard")
		combined.update(doc)
		return True, {"rows": nudges.editor_rows(shared.M.CONFIG, combined, intervals)}
	if check_target and previous != question_search.embedding_plan():
		embedding_queue.settings_changed()
	gs = _read_general_settings(master_provider=mp)
	facts.note_setting(shared.M.STATE, "general-settings.json", "dashboard")
	if damaged:
		return True, {"ok": True, "general_settings": gs, "warning": "the old settings file was unreadable and is kept as " + os.path.basename(damaged)}
	return True, {"ok": True, "general_settings": gs}


def _update_provider_quota(provider, remaining_pct=None, window="weekly", resets_at="", note="", clear=False):
	"""Record or clear a provider's remaining quota % from the dashboard."""
	if shared.PQ is None:
		return False, {"error": "provider_quota module not available"}
	if clear:
		ok, msg = shared.PQ.clear_quota_override(shared.M.STATE, provider)
		if not ok:
			return False, {"error": msg}
		gs = _read_general_settings()
		return True, {"ok": True, "message": msg, "general_settings": gs}
	ok, payload = shared.PQ.save_quota_override(
		shared.M.STATE, provider, remaining_pct=remaining_pct, window=window, resets_at=resets_at, note=note, source="dashboard",
	)
	if not ok:
		return False, {"error": payload}
	gs = _read_general_settings()
	return True, {
		"ok": True,
		"message": f"{provider}: recorded {payload['remaining_pct']:.0f}% {payload['window']} remaining.",
		"general_settings": gs,
	}
