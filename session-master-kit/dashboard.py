#!/usr/bin/env python3
"""Zero-dependency local usage & orchestration dashboard for session-master-kit.

Usage:
  python3 -I session-master-kit/dashboard.py [--port N]             # run live HTTP dashboard (auto-refresh 5s)
  python3 -I session-master-kit/dashboard.py --json                 # print live JSON snapshot to stdout
  python3 -I session-master-kit/dashboard.py --self-test            # provider self-test: one line per provider in use, exit 1 on a gap
"""
import copy
import hashlib
import html
import importlib.util
import json
import math
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

KIT_DIR = os.path.dirname(os.path.abspath(__file__))


def _load(name):
	"""Load the kit module NAME from this folder under a private name, without writing bytecode."""
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = _KL.spec("smk_" + name, os.path.join(KIT_DIR, name + ".py"))
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


M = _load("master")
P = M.P
PQ = _load("provider_quota") if os.path.isfile(os.path.join(KIT_DIR, "provider_quota.py")) else None
MQ = _load("model_quality") if os.path.isfile(os.path.join(KIT_DIR, "model_quality.py")) else None
PST = _load("provider_self_test") if os.path.isfile(os.path.join(KIT_DIR, "provider_self_test.py")) else None


def _load_task_progress_plugin():
	"""Load the task_progress plugin module when it is installed, else None."""
	path = os.path.join(KIT_DIR, "plugins", "task_progress.py")
	if not os.path.exists(path):
		return None
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = _KL.spec("smk_plugin_task_progress", path)
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	except Exception:
		return None
	finally:
		sys.dont_write_bytecode = prev


TP = _load_task_progress_plugin()
CT = _load("context_tuning") if os.path.isfile(os.path.join(KIT_DIR, "context_tuning.py")) else None


def _context_tuning_summary():
	"""Return the active tuned master limits per model and the last recompute time (context_tuning.active_summary), or None."""
	if CT is None:
		return None
	try:
		return CT.active_summary(M.STATE, M.CONFIG)
	except Exception:
		return None

REFRESH_SECONDS = 5	# default refresh interval of the page
_PROVIDER_LABELS = {p.NAME: (p.LABEL or p.NAME) for p in P.iter_providers()}
_REVIEW_MODELS = frozenset(m for p in P.iter_providers() for m in p.REVIEW_MODELS)


def _detect_provider_available(prov):
	"""Best-effort local availability check for a provider CLI/runtime."""
	if hasattr(P, "detect_provider_available"):
		return bool(P.detect_provider_available(prov))
	return False


def _general_settings_path():
	"""Path of general-settings.json in the state folder."""
	return os.path.join(M.STATE, "general-settings.json")


_DEFAULT_PROVIDER_RULES = {p.NAME: dict(p.DEFAULT_RULE) for p in P.iter_providers() if p.DEFAULT_RULE}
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
		if pid not in P.PROVIDERS or not isinstance(v, dict):
			continue
		instr = str(v.get("instructions") or "").strip()[:_MAX_INSTRUCTIONS_LEN]
		complexity_raw = P.rule_complexity(pid, v).strip().lower().replace("-", "_").replace(" ", "_")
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
	if CT is None:
		return []
	try:
		doc = CT.load_tuned(M.STATE)
		tune = CT.tune_config(M.CONFIG)
		seen = CT.load_seen(M.STATE)
	except Exception:
		return []
	rules = settings.get("provider_rules") if isinstance(settings, dict) else None
	rule = rules.get(pid) if isinstance(rules, dict) and isinstance(rules.get(pid), dict) else {}
	rows = []
	for model, e in sorted((doc.get("models") or {}).items()):
		if not isinstance(e, dict) or e.get("provider") != pid:
			continue
		eff = P.context_limits(pid, M.CONFIG, settings, model=model, state=M.STATE)
		hard, soft = eff["master_context"], eff["master_soft"]
		source = "applied" if eff.get("applied") else ("provider" if type(rule.get("master_context")) is int else ("tuned" if eff.get("tuned") else "configured"))
		row = {"model": model, "hard": hard, "soft": soft, "source": source, "window": CT.model_window(model, tune["model_windows"])}
		rec, rec_soft = e.get("recommended"), e.get("recommended_soft")
		if type(rec) is int and type(rec_soft) is int:
			now_cost, rec_cost = CT.cost_at(e, hard), CT.cost_at(e, rec)
			pct = round(100.0 * (rec_cost - now_cost) / now_cost) if now_cost and rec_cost is not None else None
			row.update({"recommended": rec, "recommended_soft": rec_soft, "matches": hard == rec and soft == rec_soft, "cost_change_pct": pct,
			            "new": CT.is_new_recommendation(rec, hard, seen.get(model), tune["change_threshold"])})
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
	if CT is None:
		return False, {"error": "context_tuning module not available"}
	if provider not in P.PROVIDERS:
		return False, {"error": f"unknown provider: {provider}"}
	doc = CT.load_tuned(M.STATE)
	recs = {m: (e["recommended"], e["recommended_soft"]) for m, e in (doc.get("models") or {}).items()
	        if isinstance(e, dict) and e.get("provider") == provider and type(e.get("recommended")) is int and type(e.get("recommended_soft")) is int}
	if not recs:
		return True, {"models": []}
	try:
		return True, {"models": CT.mark_seen(M.STATE, provider, recs, P.write_atomic)}
	except OSError as ex:
		return False, {"error": f"could not record the shown recommendations: {ex}"}


def _save_model_limits(provider, models):
	"""Make per-model context limits of PROVIDER active: MODELS = {model: {"hard": N, "soft": N} | {"recommended": true}}.

	All entries are validated first (context_tuning.check_limits, a recommendation must exist), then written (apply_limits); a Claude
	model whose settings file already holds a native compaction window gets the new window. Returns (ok, payload) with the message,
	the new `models` rows and the `windows` that were moved.
	"""
	if CT is None:
		return False, {"error": "context_tuning module not available"}
	if provider not in P.PROVIDERS:
		return False, {"error": f"unknown provider: {provider}"}
	if not isinstance(models, dict) or not models:
		return False, {"error": "models must be an object {model: {hard, soft} | {recommended: true}}"}
	doc = CT.load_tuned(M.STATE)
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
			CT.check_limits(M.CONFIG, name, hard, soft)
		except ValueError as ex:
			return False, {"error": f"{name}: {ex}"}
		plan.append((name, hard, soft))
	windows = []
	for name, hard, soft in plan:
		CT.apply_limits(M.STATE, M.CONFIG, name, hard, soft, P.write_atomic, provider=provider)
		win = CT.native_window_update(M.PROJECT, M.CONFIG, provider, name, hard, P)
		if win:
			windows.append(win)
	msg = "; ".join(f"{n}: {_ktok(h)} hard / {_ktok(s)} soft" for n, h, s in plan)
	if windows:
		msg += f" · {_PROVIDER_LABELS.get(provider, provider)} native window set to " + ", ".join(f"{_ktok(w['new'])} ({w['model']})" for w in windows) + "; open sessions may need a restart"
	return True, dict(message="Limits applied: " + msg, models=_model_limit_rows(provider, P.saved_settings(M.STATE, M.CONFIG)), windows=windows)


def _read_general_settings(master_provider=None, usage_stats=None, native_providers=()):
	"""Load project general settings (allowed session providers, per-provider task rules & instructions)."""
	lock = M.read_lock() or {}
	mp = (master_provider or lock.get("provider") or P.env_provider_hint() or P.DEFAULT_PROVIDER).strip().lower()
	if mp not in P.PROVIDERS:
		mp = P.DEFAULT_PROVIDER

	raw = {}
	merged_rules = {}
	cfg_gs = M.CONFIG.get("general_settings")
	if isinstance(cfg_gs, dict):
		raw.update(cfg_gs)
		merged_rules.update(_normalize_provider_rules(cfg_gs.get("provider_rules")))
	try:
		with open(_general_settings_path(), encoding="utf-8") as f:
			doc = json.load(f)
		if isinstance(doc, dict):
			raw.update(doc)
			if "provider_rules" in doc and isinstance(doc.get("provider_rules"), dict):
				merged_rules = _normalize_provider_rules(doc.get("provider_rules"))
	except Exception:
		pass

	follow_master_only = bool(raw.get("follow_master_only", True))
	saved_provs = [p for p in (raw.get("enabled_providers") or []) if p in P.PROVIDERS]
	saved_provs = list(dict.fromkeys(saved_provs))
	if follow_master_only or not saved_provs:
		effective = [mp]
		follow_master_only = True
	else:
		effective = saved_provs

	delegation_instructions = str(raw.get("delegation_instructions") or "").strip()[:_MAX_INSTRUCTIONS_LEN]

	cross_provider_allowed = (len(effective) > 1) or (effective != [mp])
	cfg_tiers = P.model_tiers(M.CONFIG, raw)
	cfg_efforts = P.model_tier_efforts(M.CONFIG, raw)
	quotas = PQ.probe_all_providers(state_dir=M.STATE, config=M.CONFIG, general_settings=raw, usage_stats=usage_stats,
	                               measured_usage=usage_stats is not None) if PQ is not None else {}
	thresholds = (
		PQ.resolve_thresholds(config=M.CONFIG, general_settings=raw)
		if PQ is not None else {"warn_below_pct": 20.0, "block_below_pct": 5.0, "skip_exhausted": True}
	)
	quota_warnings = []
	catalog = []
	try:	# 10.8.1: one quality summary per snapshot (was re-read once per provider inside the loop)
		quality_by_provider = (MQ.summarize_by_provider_and_model(M.PROJECT, M.CONFIG).get("by_provider") or {}) if MQ else {}
	except Exception:
		quality_by_provider = {}
	for prov in P.iter_providers():
		pid = prov.NAME
		tiers = cfg_tiers.get(pid) if isinstance(cfg_tiers.get(pid), dict) else P.DEFAULT_MODEL_TIERS.get(pid, {})
		is_local = bool(prov.LOCAL)
		installed_models = []
		live = None if is_local else prov.live_models(PQ)
		if is_local:
			model_discovery, installed = prov.local_models()
			installed_models = list(installed)
			models = installed_models
		elif live is not None:
			model_discovery, models = live[0], list(live[1])
		elif P.known_models(pid, M.CONFIG):
			# No live listing exists for this provider's CLI: show the known models, flagged as unverified by model_discovery.
			models = P.known_models(pid, M.CONFIG)
			model_discovery = "known"
		else:
			# Configured tiers are suggestions, not proof that this account can use a model.
			models = []
			model_discovery = "unsupported"
		models_detail = [{"name": m, "available": True} for m in models]
		avail_models = list(models)
		q = quotas.get(pid) or {
			"provider": pid, "remaining_pct": None, "status": "unknown", "window": "",
			"resets_at": "", "source": "none", "detail": "", "used_24h_tokens": 0, "used_7d_tokens": 0,
			"used_24h_usd": 0.0, "used_7d_usd": 0.0, "has_override": False,
		}
		if pid in native_providers:
			q["store_usage"] = True
		if pid in effective and q.get("status") in ("exhausted", "low"):
			lbl = _PROVIDER_LABELS.get(pid, pid)
			skip = q["status"] == "exhausted" and thresholds.get("skip_exhausted", True)
			pct_s = f"{q['remaining_pct']:.0f}%" if q.get("remaining_pct") is not None else ""
			win_s = f" {q['window']}" if q.get("window") else ""
			if q.get("remaining_pct") is None:
				quota_warnings.append(f"{'Auto-skip ' if skip else ''}{lbl} ({q['detail']})")
			elif skip:
				quota_warnings.append(f"Auto-skip {lbl} ({pct_s}{win_s} left <= {thresholds['block_below_pct']:.0f}%)")
			else:
				quota_warnings.append(f"Low quota: {lbl} ({pct_s}{win_s} left)")
		if pid in effective and is_local and not avail_models:
			lbl = _PROVIDER_LABELS.get(pid, pid)
			quota_warnings.append(f"No local models installed for {lbl}" if model_discovery == "empty" else f"Model probe unavailable for {lbl}")
		prule = merged_rules.get(pid) or {}
		_limit_rows = _model_limit_rows(pid, raw)
		catalog.append({
			"id": pid,
			"label": _PROVIDER_LABELS.get(pid, pid),
			"hooks_file": (P.PROVIDER_METADATA.get(pid, {}) or {}).get("hooks_file", ""),
			"models": models,
			"models_detail": models_detail,
			"available_models": avail_models,
			"model_discovery": model_discovery,
			"configured_models": [] if is_local else list(dict.fromkeys(str(v).strip() for v in tiers.values() if str(v or "").strip())),
			"installed_models": installed_models,
			"is_local": is_local,
			"detected": _detect_provider_available(pid),
			"selected_model": prov.selected_model(),
			"model_list_note": prov.MODEL_LIST_NOTES.get(model_discovery, ""),
			"quota_hint": prov.QUOTA_HINT,
			"is_master": pid == mp,
			"enabled": pid in effective,
			"quota": q,
			"model_tiers": tiers,
			"model_tier_efforts": cfg_efforts.get(pid, {}),
			"effort_levels": prov.EFFORT_LEVELS,
			"effort_levels_by_model": prov.model_effort_levels(),
			"offered_models": prov.offered_models(),
			"offered_model_case_sensitive": prov.MODEL_ID_CASE_SENSITIVE,
			"instructions": str(prule.get("instructions") or ""),
			"complexity": P.rule_complexity(pid, prule),
			"low_instructions": str(prule.get("low_instructions") or ""),
			**(PQ.low_view(pid, q, M.CONFIG, {"provider_rules": merged_rules}) if PQ is not None and hasattr(PQ, "low_view") else {"low_below_pct": None, "low_now": ""}),
			**P.context_limits(pid, M.CONFIG, raw),
			"model_limits": _limit_rows,
			"new_limits": [{"model": r["model"], "hard": r["recommended"], "soft": r["recommended_soft"]} for r in _limit_rows if r.get("new")],
			"quality_summary": quality_by_provider.get(pid) if MQ else None,
		})
	# Order: enabled first, then detected, then remaining — within each group prefer remaining quota and deprioritize low/exhausted
	order_idx = {pid: idx for idx, pid in enumerate(P.PROVIDERS)}
	def _catalog_sort_key(c):
		"""Sort key of a provider card: enabled first, then detected, not exhausted, quota rank, master, configured order."""
		q = c.get("quota") or {}
		q_rk = PQ.provider_quota_rank_key(c["id"], q) if (PQ is not None and hasattr(PQ, "provider_quota_rank_key")) else (1, 0.0, 0)
		is_exh = 1 if q.get("status") == "exhausted" else 0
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
		"cross_provider_allowed": cross_provider_allowed,
		"provider_rules": merged_rules,
		"default_model_tiers": P.model_tiers(M.CONFIG),
		"default_model_tier_efforts": P.model_tier_efforts(M.CONFIG),
		"model_tiers": cfg_tiers,
		"model_tier_efforts": cfg_efforts,
		"default_provider_rules": _DEFAULT_PROVIDER_RULES,
		"complexity_levels": [{"id": key, "label": label} for key, label in _COMPLEXITY_LEVELS],
		"delegation_instructions": delegation_instructions,
		"quota_thresholds": thresholds,
		"quota_warnings": quota_warnings,
		"updated_at": str(raw.get("updated_at") or ""),
		"providers_catalog": catalog,
	}


def _save_general_settings(*args, **kwargs):
	"""Persist the general settings under a file lock (parallel saves do not lose each other's change); see _save_general_settings_locked."""
	try:
		with PC.state_files().locked(_general_settings_path()):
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
):
	"""Persist allowed session providers, per-provider task rules, free-text instructions & quota thresholds."""
	lock = M.read_lock() or {}
	mp = (lock.get("provider") or P.env_provider_hint() or P.DEFAULT_PROVIDER).strip().lower()
	if mp not in P.PROVIDERS:
		mp = P.DEFAULT_PROVIDER

	existing = {}
	damaged = None
	try:
		with open(_general_settings_path(), encoding="utf-8") as f:
			d = json.load(f)
		if isinstance(d, dict):
			existing = d
	except ValueError:
		damaged = P.keep_damaged(_general_settings_path())	# never overwrite an unreadable file with defaults
	except FileNotFoundError:
		pass

	doc = dict(existing)
	cfg_gs = M.CONFIG.get("general_settings")
	if isinstance(cfg_gs, dict):
		for key in ("follow_master_only", "enabled_providers", "provider_rules", "model_tiers"):
			if key in cfg_gs:
				doc.setdefault(key, cfg_gs[key])
	if follow_master_only is True:
		doc["follow_master_only"] = True
		doc["enabled_providers"] = []
	elif enabled_providers is not None:
		if not isinstance(enabled_providers, list):
			return False, {"error": "enabled_providers must be a list"}
		clean = []
		for p in enabled_providers:
			ps = str(p or "").strip().lower()
			if ps not in P.PROVIDERS:
				return False, {"error": f"unknown provider: {ps}"}
			if ps not in clean:
				clean.append(ps)
		if not clean:
			return False, {"error": "select at least one provider"}
		is_default = (clean == [mp])
		doc["follow_master_only"] = is_default
		doc["enabled_providers"] = [] if is_default else clean
	elif "follow_master_only" not in doc:
		doc["follow_master_only"] = True
		doc["enabled_providers"] = []

	# Merge only the submitted tiers so other providers and partial overrides survive.
	if model_tiers is not None:
		if not isinstance(model_tiers, dict):
			return False, {"error": "model_tiers must be an object"}
		saved_tiers = dict(doc["model_tiers"]) if isinstance(doc.get("model_tiers"), dict) else {}
		defaults = P.model_tiers(M.CONFIG)
		default_efforts = P.model_tier_efforts(M.CONFIG)
		for pid, changes in model_tiers.items():
			if pid not in P.PROVIDERS or not isinstance(changes, dict):
				return False, {"error": "Invalid provider or tier mapping"}
			values = dict(saved_tiers[pid]) if isinstance(saved_tiers.get(pid), dict) else {}
			for tier, value in changes.items():
				model, effort = P.parse_model_tier(value) if isinstance(value, str) else ("", "")
				if tier not in defaults.get(pid, {}) or not re.fullmatch(r"[\w./:@+_-]{1,120}", model):
					return False, {"error": f"Invalid model ID for {pid} {tier}"}
				try:
					effort = P.validate_effort(pid, model, effort)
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
			if pid not in P.PROVIDERS:
				return False, {"error": f"unknown provider: {pid}"}
			if v is None:
				cur_rules.pop(pid, None)
				continue
			if not isinstance(v, dict):
				return False, {"error": f"provider_rules.{pid} must be an object"}
			prev_rule = cur_rules[pid] if isinstance(cur_rules.get(pid), dict) else {}
			try:
				ctx = _context_rule(dict(prev_rule, **v))
			except ValueError as ex:
				return False, {"error": str(ex)}
			if "instructions" in v:
				raw_instr = v.get("instructions")
				if raw_instr is None:
					instr = ""
				elif isinstance(raw_instr, str):
					instr = raw_instr.strip()
					if len(instr) > _MAX_INSTRUCTIONS_LEN:
						return False, {"error": f"instructions too long (max {_MAX_INSTRUCTIONS_LEN} chars)"}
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
					if complexity_key and complexity_key not in _COMPLEXITY_LABELS:
						return False, {"error": f"unknown complexity: {raw_complexity.strip()}"}
					complexity = complexity_key
				else:
					return False, {"error": f"provider_rules.{pid}.complexity must be a string"}
			else:
				complexity = prev_rule.get("complexity")
			try:
				low = _low_rule(dict(prev_rule, **v))
			except ValueError as ex:
				return False, {"error": str(ex)}
			cur_rules[pid] = dict(prev_rule, instructions=instr, complexity=complexity, **ctx)
			for field in ("low_below_pct", "low_instructions"):
				cur_rules[pid].pop(field, None)
			cur_rules[pid].update(low)
			if complexity is None:
				cur_rules[pid].pop("complexity")
			if "master_soft" in v and v["master_soft"] is None:
				cur_rules[pid].pop("master_soft", None)
		doc["provider_rules"] = cur_rules

	if apply_default_rules:
		if isinstance(apply_default_rules, list):
			targets = [str(p or "").strip().lower() for p in apply_default_rules if str(p or "").strip().lower() in P.PROVIDERS]
			overwrite = False
		else:
			eff = [mp] if (doc.get("follow_master_only") or not doc.get("enabled_providers")) else list(doc.get("enabled_providers") or [])
			targets = [p for p in eff if p != mp] or list(eff)
			overwrite = True
		for pid in targets:
			prev = cur_rules[pid] if isinstance(cur_rules.get(pid), dict) else {}
			if pid in _DEFAULT_PROVIDER_RULES and (overwrite or not (prev.get("instructions") or prev.get("complexity"))):
				cur_rules[pid] = dict(prev, **_DEFAULT_PROVIDER_RULES[pid])
		doc["provider_rules"] = cur_rules

	if delegation_instructions is not None:
		if not isinstance(delegation_instructions, str):
			return False, {"error": "delegation_instructions must be a string"}
		clean_di = delegation_instructions.strip()
		if len(clean_di) > _MAX_INSTRUCTIONS_LEN:
			return False, {"error": f"delegation_instructions too long (max {_MAX_INSTRUCTIONS_LEN} chars)"}
		doc["delegation_instructions"] = clean_di

	if quota_thresholds is not None:
		if not isinstance(quota_thresholds, dict):
			return False, {"error": "quota_thresholds must be an object"}
		cur_th = dict(doc.get("quota_thresholds") or {})
		try:
			if "warn_below_pct" in quota_thresholds:
				w = float(quota_thresholds["warn_below_pct"])
				if not math.isfinite(w) or w < 0 or w > 100:
					return False, {"error": "warn_below_pct must be 0..100"}
				cur_th["warn_below_pct"] = round(w, 1)
			if "block_below_pct" in quota_thresholds:
				b = float(quota_thresholds["block_below_pct"])
				if not math.isfinite(b) or b < 0 or b > 100:
					return False, {"error": "block_below_pct must be 0..100"}
				cur_th["block_below_pct"] = round(b, 1)
			if "skip_exhausted" in quota_thresholds:
				cur_th["skip_exhausted"] = bool(quota_thresholds["skip_exhausted"])
		except (TypeError, ValueError):
			return False, {"error": "quota threshold values must be numbers"}
		doc["quota_thresholds"] = cur_th

	doc["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

	path = _general_settings_path()
	try:
		os.makedirs(os.path.dirname(path), exist_ok=True)
		P.write_atomic(path, json.dumps(doc, indent=2))
	except OSError as ex:
		return False, {"error": f"failed to write general settings: {ex}"}

	gs = _read_general_settings(master_provider=mp)
	if damaged:
		return True, {"ok": True, "general_settings": gs, "warning": "the old settings file was unreadable and is kept as " + os.path.basename(damaged)}
	return True, {"ok": True, "general_settings": gs}


def _update_provider_quota(provider, remaining_pct=None, window="weekly", resets_at="", note="", clear=False):
	"""Record or clear a provider's remaining quota % from the dashboard."""
	if PQ is None:
		return False, {"error": "provider_quota module not available"}
	if clear:
		ok, msg = PQ.clear_quota_override(M.STATE, provider)
		if not ok:
			return False, {"error": msg}
		gs = _read_general_settings()
		return True, {"ok": True, "message": msg, "general_settings": gs}
	ok, payload = PQ.save_quota_override(
		M.STATE, provider, remaining_pct=remaining_pct, window=window, resets_at=resets_at, note=note, source="dashboard",
	)
	if not ok:
		return False, {"error": payload}
	gs = _read_general_settings()
	return True, {
		"ok": True,
		"message": f"{provider}: recorded {payload['remaining_pct']:.0f}% {payload['window']} remaining.",
		"general_settings": gs,
	}


def _parse_md_fields(block):
	"""Parse '- Key: Value' bullet lines (including indented continuations) from a ledger markdown block."""
	fields = {}
	order = []
	cur_key = None
	for line in (block or "").splitlines()[1:]:
		if line.startswith("- ") and ":" in line[2:]:
			k, v = line[2:].split(":", 1)
			k = k.strip()
			v = v.strip()
			cur_key = k
			if k in fields:
				fields[k] = fields[k] + "\n" + v
			else:
				fields[k] = v
				order.append(k)
		elif cur_key is not None and (line.startswith("  ") or line.startswith("\t")):
			# Remove the Markdown indent only. Task descriptions can contain nested lists and code.
			fields[cur_key] = fields[cur_key] + "\n" + (line[2:] if cur_key in ("Task", "Extra instructions") and line.startswith("  ") else line.strip())
	return fields, order


# Preserve existing helper names for the API, CLI and offline fixtures.
_metrics = _load("dashboard_metrics")
_metrics.bind(M)
_guard_savings = _metrics._guard_savings
_collect_sqlite_stats = _metrics._collect_sqlite_stats
_collect_window_breakdowns = _metrics._collect_window_breakdowns
_iso_to_utc_epoch = _metrics._iso_to_utc_epoch
_activity_ranges = _metrics._activity_ranges
_collect_hourly_tokens_24h = _metrics._collect_hourly_tokens_24h


FINISHED_PROCS_MAX = 50	# finished process/agent rows shown in the Processes panel
_RECONCILE = {"at": 0.0}
_RECONCILE_EVERY_S = 30.0	# owner reconciliation writes to the DB: not on every read-only page load


def _load_task_progress_db():
	"""Read task_progress + task_progress_history from SQLite read-only when task_progress plugin is active.

	Owners of finished agents are reconciled through a separate writable connection at most every 30 s."""
	now = time.time()
	progress_by_id = {}
	history_by_id = {}
	db_path = os.path.join(M.STATE, "plugins", "task_progress", "task_progress.db")
	if TP is not None and os.path.exists(db_path):
		conn = None
		try:
			if now - _RECONCILE["at"] >= _RECONCILE_EVERY_S:
				_RECONCILE["at"] = now
				try:	# revert tasks still in_progress for a finished agent (best effort, own writable connection)
					w = sqlite3.connect(db_path, timeout=2.0, isolation_level=None)
					try:
						TP._remove_review_time(w)
						TP.reconcile_owners(w, os.path.join(M.STATE, "procs.json"), M.REPO)
					finally:
						w.close()
				except Exception:
					pass
			conn = sqlite3.connect(P.sqlite_ro_uri(db_path), uri=True, timeout=2.0)	# 10.8.1: percent-encoded file URI
			cur = conn.execute("SELECT * FROM task_progress")
			cols = [d[0] for d in cur.description]
			for row in cur.fetchall():
				d = dict(zip(cols, row))
				progress_by_id[int(d["task_id"])] = TP.compute_view(d, now=now)
			hcur = conn.execute(
				"SELECT task_id, ts, actor, state, progress_pct, est_seconds, remaining_seconds, note "
				"FROM task_progress_history h WHERE id IN "	# the newest 20 rows of EACH task, not 200 rows over all tasks
					"(SELECT id FROM task_progress_history WHERE task_id = h.task_id ORDER BY id DESC LIMIT 20) ORDER BY id DESC"
			)
			for tid_h, ts, actor, st, pct, est_s, rem_s, note in hcur.fetchall():
				lst = history_by_id.setdefault(int(tid_h), [])
				if len(lst) < 20:
					lst.append({
						"time": time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)),
						"actor": actor or "",
						"state": st or "",
						"progress_pct": pct,
						"est_seconds": est_s,
						"remaining_seconds": rem_s,
						"note": note or "",
					})
		except Exception:
			pass
		finally:
			if conn is not None:
				try:
					conn.close()
				except Exception:
					pass
	return progress_by_id, history_by_id


def _infer_provider_from_model(model_name):
	"""Provider id of a model name (shared inference in providers/__init__.py); '' when unknown."""
	return P.infer_provider_from_model(model_name)


_TIER_RANK = {"light": 1, "mid": 2, "top": 3, "deep": 4}


def _model_tier(model, provider=None):
	"""light/mid/top/deep for a model name via the provider tier maps; '' when unknown."""
	name = str(model or "").strip().lower()
	if not name or name == "?":
		return ""
	provs = [provider] if provider in P.PROVIDERS else []
	inferred = _infer_provider_from_model(name)
	provs += [x for x in (inferred,) if x in P.PROVIDERS and x not in provs]
	provs += [x for x in P.PROVIDERS if x not in provs]
	try:
		tiers = P.model_tiers(M.CONFIG, None)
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
		prem = P.premium_tier(name, provs[0] if provs else P.DEFAULT_PROVIDER, tiers)
		if prem:
			return prem
	except Exception:
		pass
	return P.family_tier(name) or ("mid" if "mid" in name else "")


def _collect_task_usage_by_id(stats_rows=None):
	"""Return {task_id: {completed_model, completed_provider, completed_session, tokens_total, ...}}
	combining explicit ledger `tokens`/`done` events with session-stats.jsonl correlation."""
	if stats_rows is None:
		stats_rows = M._jsonl(os.path.join(M.STATE, "session-stats.jsonl"))
	pricing = M.CONFIG.get("pricing")

	# Group stats rows by session UUID (and 8-char prefix used by master session names like agy-bc0f9e5b / master-672f0f1b)
	sess_by_key = {}
	for r in (stats_rows or []):
		if not isinstance(r, dict):
			continue
		sid = str(r.get("session") or "").strip()
		if not sid:
			continue
		keys = [sid]
		if len(sid) >= 8 and not P.has_session_prefix(sid):	# a prefix all sessions of a host share: no 8-char alias
			keys.append(sid[:8])
		kind = str(r.get("kind") or "")
		rmodel = str(r.get("model") or "").strip()
		rprov = str(r.get("provider") or "").strip().lower()
		tin = int(r.get("total_in") or 0)
		tfresh = int(r.get("fresh") or 0)
		tout = int(r.get("output") or 0)
		tusd = float(P.estimate_usd(r, pricing) or 0.0)
		for k in keys:
			agg = sess_by_key.setdefault(k, {
				"total_in": 0, "fresh": 0, "output": 0, "est_usd": 0.0,
				"session_model": "", "session_provider": "", "fallback_model": "", "fallback_provider": "",
			})
			agg["total_in"] += tin
			agg["fresh"] += tfresh
			agg["output"] += tout
			agg["est_usd"] += tusd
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
		if len(s) >= 8 and not P.has_session_prefix(s) and s[:8] in sess_by_key:
			return sess_by_key[s[:8]]
		return None

	# Read ledger events (kind == "t")
	evs = []
	try:
		ledger_mod = M._submod("ledger")
		if hasattr(ledger_mod, "ledger_events"):
			evs = ledger_mod.ledger_events(False)
	except Exception:
		evs = []
	if not evs:
		try:
			lrel = (M.CONFIG.get("tooling") or {}).get("ledger_file") or "docs/ledger.jsonl"
			lpath = lrel if os.path.isabs(lrel) else os.path.join(M.PROJECT, lrel)
			evs = M._jsonl(lpath)
		except Exception:
			evs = []

	if stats_rows or evs:
		ledger_rows = M._jsonl(M.LEDGER)
		links = _metrics._run_links(stats_rows, ledger_rows)
		labels, matched = _metrics._match_token_runs(stats_rows, ledger_rows, links)
		evs = _metrics._task_events_with_run_tokens(evs, ledger_rows, matched, stats_rows, labels, links)
		evs = _metrics._task_events_with_run_seconds(evs)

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
			"paused_at": None,
			"latest_agent_start": None,
		})
		etype = ev.get("event")
		if etype == "done":
			st["done_ev"] = ev
		elif etype == "reopen":
			st["done_ev"] = None
		elif etype == "pause" or (etype == "status" and str(ev.get("text") or "").lower().startswith("paused")):
			st["paused_at"] = M._epoch(ev.get("ts"))
		elif etype == "resume":
			st["paused_at"] = None
		elif etype == "tokens":
			tok = int(ev.get("tokens") or 0)
			sec = int(ev.get("seconds") or 0)
			st["tokens"] += tok
			st["seconds"] += sec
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
			if ag and sec > 0 and (ended := M._epoch(ev.get("ts"))) is not None:
				start = ended - int(ev.get("total_seconds") or sec)
				st["latest_agent_start"] = max(st["latest_agent_start"] or start, start)

	done_per_session = {}
	for tid, st in per_task.items():
		dev = st["done_ev"]
		if dev and dev.get("session"):
			sn = str(dev["session"]).strip()
			done_per_session[sn] = done_per_session.get(sn, 0) + 1

	try:
		agent_time = M.task_token_summary(evs)	# T75: union of agent intervals (elapsed) and active time (idle gaps removed)
	except Exception:
		agent_time = {}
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
			ranked = sorted(named_models, key=lambda kv: (-_TIER_RANK.get(_model_tier(kv[0]), 0), -kv[1], kv[0]))
			completed_model = ranked[0][0]
			agent_tiers = {m: _model_tier(m) for m, _t in ranked}

		explicit_done_prov = str(dev.get("provider") or "").strip().lower()
		sess_prov = (sess_info.get("session_provider") or sess_info.get("fallback_provider") or "") if sess_info else ""
		inferred_prov = _infer_provider_from_model(completed_model)
		completed_provider = inferred_prov or explicit_done_prov or sess_prov

		tokens_total = 0
		tokens_fresh = None
		tokens_output = None
		tokens_est_usd = 0.0
		tokens_source = "none"
		tokens_session_tasks = 0
		tokens_models = dict(st["models"])

		if st["tokens"] > 0 or any("_run_usd" in ev for ev in st["charges"]):
			tokens_total = st["tokens"]
			tokens_source = "ledger"
			if all("_run_usd" in ev for ev in st["charges"]):
				tokens_fresh = tokens_total
				tokens_output = sum(ev.get("_run_output", 0) for ev in st["charges"])
			tokens_est_usd = round(max(0.0, sum(
				ev["_run_usd"] if "_run_usd" in ev else P.estimate_usd(
					{"model": ev.get("model_id") or ev.get("model") or completed_model, "input": ev.get("tokens")}, pricing)
				for ev in st["charges"])), 4)
		elif sess_info and (sess_info["total_in"] > 0 or sess_info["output"] > 0):
			k = max(1, done_per_session.get(done_sess, 1))
			tokens_total = (sess_info["total_in"] + sess_info["output"]) // k
			tokens_fresh = sess_info["fresh"] // k
			tokens_output = sess_info["output"] // k
			tokens_est_usd = round(sess_info["est_usd"] / k, 4)
			tokens_source = "session" if k == 1 else "session-share"
			tokens_session_tasks = k
			if not tokens_models and completed_model:
				tokens_models = {completed_model: tokens_total}

		out[tid] = {
			"completed_by": completed_by,
			"completed_tier": _model_tier(completed_model, completed_provider),
			"completed_agent_tiers": agent_tiers,
			"completed_model": completed_model,
			"completed_provider": completed_provider,
			"completed_session": done_sess,
			"tokens_total": int(tokens_total),
			"tokens_fresh": tokens_fresh,
			"tokens_output": tokens_output,
			"tokens_est_usd": tokens_est_usd,
			"tokens_source": tokens_source,
			"tokens_session_tasks": tokens_session_tasks,
			"tokens_models": tokens_models,
			"tokens_agents": list(st["agents"]),
			"tokens_seconds": int(st["seconds"]),
			"agent_elapsed_s": (agent_time.get(tid) or {}).get("elapsed"),
			"agent_active_s": (agent_time.get(tid) or {}).get("active"),
			"paused_at": st["paused_at"],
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
	item["tokens_source"] = str(u.get("tokens_source") or "none")
	item["tokens_session_tasks"] = int(u.get("tokens_session_tasks") or 0)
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


def _apply_started_progress(item):
	"""Mark a task whose work began (`started`) and, when nobody gave an estimate or a percentage, show a bar from the median time of
	similar finished tasks (progress_source "similar"). A typed estimate or percentage is never replaced; nothing is stored."""
	state, elapsed = item.get("state"), int(item.get("elapsed_seconds") or 0)
	item["started"] = state in ("in_progress", "review") or (state in ("paused", "blocked", "prerelease", "postrelease") and (elapsed > 0 or item.get("progress_source") != "none"
	                                                                                           or any(h.get("state") in ("in_progress", "review") for h in item.get("history") or ())))
	item["est_source"] = "typed" if item.get("est_seconds") else ""
	if item["started"] and not item.get("est_seconds") and item.get("progress_source") == "none":
		try:
			est, scope = M._submod("reporting").similar_estimate(item.get("project"), item.get("category"))
		except Exception:
			return
		item.update(est_seconds=est, est_source="similar", est_scope=scope, progress_source="similar", remaining_seconds=None if state != "in_progress" else max(0, est - elapsed))
		item["progress_pct"] = max(0, min(99, int(round(elapsed * 100.0 / est))))
	item["over_estimate"] = bool(item["started"] and item.get("est_seconds") and elapsed >= int(item["est_seconds"]) and state != "done")


def _collect_tasks_detail(task_usage=None, dependencies=None, workers=()):
	"""Merge open tasks from ledger/open-tasks.md with live progress, status, ETA, and history from task_progress.db."""
	progress_by_id, history_by_id = _load_task_progress_db()
	prio_overrides = _load_task_priority_overrides() if TP is None else {}
	model_overrides = _load_task_model_overrides()
	imp_rank_map = {"low": 1, "medium": 2, "high": 3, "critical": 4}
	usage_by_id = task_usage if isinstance(task_usage, dict) else {}
	worker_starts = {}
	for worker in workers:
		if worker.get("agent_id") or worker.get("launcher_pid"):
			start = M._epoch(worker.get("added")) or 0
			for task in worker.get("tasks") or ():
				worker_starts[task] = max(worker_starts.get(task, 0), start)

	open_tasks = []
	tasks_detail = []
	block_reasons = {}
	try:
		active_waits = {}
		dependencies = {} if dependencies is None else dependencies
		_, opn_t, _ = M.t_load(active_waits, dependencies)
		ledger = M._submod("ledger")
		editable = ledger.editable_task_ids()
		for block in sorted(opn_t, key=M.t_num):
			first = block.splitlines()[0] if block else ""
			open_tasks.append(first.replace("### ", "", 1))
			tid = M.t_num(block)
			title = M.q_title(block)
			ledger_status = M.q_field(block, "Status")
			fields, field_order = _parse_md_fields(block)
			view = progress_by_id.get(tid)
			if view is None:
				ls_low = (ledger_status or "").lower()
				inferred = "idle" if tid in active_waits else "in_progress" if ls_low.startswith(("doing", "in_progress", "in progress")) else (
					"blocked" if ls_low.startswith(("blocked", "waiting", "paused", "hold")) else "idle"
				)
				ov_imp = prio_overrides.get(str(tid), "medium")
				if ov_imp not in imp_rank_map:
					ov_imp = "medium"
				view = {
					"task_id": tid,
					"state": inferred,
					"importance": ov_imp,
					"importance_rank": imp_rank_map[ov_imp],
					"progress_pct": 0,
					"progress_source": "none",
					"est_seconds": None,
					"initial_est_seconds": None,
					"elapsed_seconds": 0,
					"remaining_seconds": None,
					"eta_epoch": None,
					"eta_iso": None,
					"eta_display": "no estimate",
					"overdue": False,
					"updated_at": None,
					"updated_by": "",
					"note": "",
				}
			item = dict(view)
			if ledger.is_held(block):
				item["state"] = "prerelease" if M._submod("ledger").is_prerelease(block) else "postrelease" if M._submod("ledger").is_postrelease(block) else "blocked" if M._submod("ledger").wait_reason(block) else "paused"
				item["paused"] = True
				usage = usage_by_id.get(tid) or {}
				paused_at = usage.get("paused_at")
				if (item["state"] == "paused" and view.get("state") in ("in_progress", "review")
						and (usage.get("worked_after_pause") or (paused_at is not None and worker_starts.get(tid, 0) > paused_at))):
					item["state"] = view["state"]
				if item["state"] == "prerelease":	# finished work, also without a progress report
					item.update(progress_pct=100, progress_source="ledger")
			item["id"] = tid
			item["editable"] = tid in editable and view.get("state") == "idle"
			item["title"] = title
			item["ledger_status"] = ledger_status
			item["waits_for"] = M._submod("ledger").wait_reason(block)	# "waits for Q416, T271: NOTE" while t-block holds the task
			item["task"] = fields.get("Task", "")
			item["extra_instructions"] = fields.get("Extra instructions", "")
			item["project"] = fields.get("Project", "")
			item["added"] = fields.get("Added", "")
			item["source"] = fields.get("Source", "")
			item["ledger"] = fields.get("Ledger", "")
			item["only_provider"] = fields.get("Only provider", "").strip().lower()
			item["only_provider_blocked"] = ""
			if item["only_provider"]:	# BLOCKED is derived: the provider cannot be used now; a state the user set stays
				reason_key = (item["only_provider"], M._submod("ledger").ledger_category(item["ledger"]))	# a reserve may pass work of some kinds
				if reason_key not in block_reasons:
					block_reasons[reason_key] = M._submod("ledger").task_block_reason(item["only_provider"], tid, reason_key[1])
				item["only_provider_blocked"] = block_reasons[reason_key]
				if item["only_provider_blocked"] and item["state"] in ("idle", "in_progress"):
					item["state"] = "blocked"
					item["blocked_by_provider"] = True	# waits for the provider only, not for the user
			item.update(ledger.task_block_info(active_waits.get(tid), item.get("blocked_by_provider")))
			wait = dependencies.get(tid, {})
			item["after"] = ", ".join(wait.get("on", []))
			item["waiting_questions"] = wait.get("questions", [])
			item["answered_questions"] = wait.get("answered", [])
			category = re.search(r"(?:^|; )category ([^;]+)", item["ledger"])
			item["category"] = category.group(1) if category else ""
			item["fields"] = [{"key": k, "value": fields[k]} for k in field_order]
			item["history"] = history_by_id.get(tid, [])
			item["excerpt"] = _task_excerpt(item)
			_apply_task_usage(item, usage_by_id.get(tid))
			if item["state"] == "review" and item.get("agent_elapsed_s"):
				item["elapsed_seconds"] = max(item["elapsed_seconds"], item["agent_elapsed_s"])
			_apply_started_progress(item)
			ov_pm = model_overrides.get(str(tid)) or {}
			item["override_provider"] = str(ov_pm.get("provider") or "")
			item["override_model"] = str(ov_pm.get("model") or "")
			# Detect a concurrent edit while a modal has paused auto-refresh.
			item["edit_version"] = hashlib.sha256(json.dumps([block, item["importance"], None if item.get("est_source") == "similar" else item["est_seconds"],
			                                               item["override_provider"], item["override_model"]]).encode()).hexdigest()
			tasks_detail.append(item)
		# Order open tasks by importance descending (critical > high > medium > low), then task id ascending
		# Paused tasks come after the active ones.
		tasks_detail.sort(key=lambda t: (bool(t.get("paused")), -int(t.get("importance_rank") or 2), int(t.get("id") or 0)))
	except Exception:
		pass
	return open_tasks, tasks_detail


def _collect_recent_done_tasks(limit=50, task_usage=None):
	"""Collect recently completed tasks with progress/timing metadata so the dashboard stays informative when open_tasks == 0."""
	progress_by_id, history_by_id = _load_task_progress_db()
	model_overrides = _load_task_model_overrides()
	usage_by_id = task_usage if isinstance(task_usage, dict) else {}
	done_events = {}
	try:
		for ev in M._submod("ledger").ledger_events(False):
			if ev.get("kind") == "t" and ev.get("event") == "done": done_events[str(ev.get("id"))] = ev
	except Exception:
		pass
	done_detail = []
	try:
		_, _, done_t = M.t_load()
		for block in reversed(done_t[-limit:]):
			tid = M.t_num(block)
			title = M.q_title(block)
			ledger_status = M.q_field(block, "Status")
			fields, field_order = _parse_md_fields(block)
			view = progress_by_id.get(tid) or {
				"task_id": tid, "state": "done", "importance": "medium", "importance_rank": 2,
				"progress_pct": 100, "progress_source": "ledger", "est_seconds": None,
				"initial_est_seconds": None, "elapsed_seconds": 0, "remaining_seconds": 0,
				"eta_epoch": None, "eta_iso": None, "eta_display": "done", "overdue": False,
				"updated_at": None, "updated_by": "ledger", "note": fields.get("Result", ""),
			}
			item = dict(view)
			item["state"] = "done"
			item.update(block_kind="", blocking_questions=[], blocked_by=[], after="", waiting_questions=[], answered_questions=[])
			item["excerpt"] = _task_excerpt(item, done_events.get(str(tid), {}).get("text") or fields.get("Result", ""))
			if fields.get("Result") and len(fields["Result"]) > len(item.get("note") or ""):
				item["note"] = fields["Result"]
			item["id"] = tid
			done_ev = done_events.get(str(tid), {})
			for key in ("models", "complexity", "quality", "confidence", "confidence_note"):
				if key in done_ev: item[key] = done_ev[key]
			item["title"] = title
			item["ledger_status"] = ledger_status
			item["task"] = fields.get("Task", "")
			item["extra_instructions"] = fields.get("Extra instructions", "")
			item["project"] = fields.get("Project", "")
			item["added"] = fields.get("Added", "")
			item["source"] = fields.get("Source", "")
			item["ledger"] = fields.get("Ledger", "")
			item["only_provider"] = fields.get("Only provider", "").strip().lower()
			item["fields"] = [{"key": k, "value": fields[k]} for k in field_order]
			item["history"] = history_by_id.get(tid, [])
			_apply_task_usage(item, usage_by_id.get(tid))
			ov_pm = model_overrides.get(str(tid)) or {}
			item["override_provider"] = str(ov_pm.get("provider") or "")
			item["override_model"] = str(ov_pm.get("model") or "")
			done_detail.append(item)
	except Exception:
		pass
	return done_detail


def _question_detail(block, impact=()):
	"""Structured fields of one question, shared by the panel and detail endpoint."""
	fields, field_order = _parse_md_fields(block)
	return {
		"id": M.q_num(block),
		"project": fields.get("Project") or P.home_project_name(M.PROJECT, M.CONFIG),
		"topic": fields.get("Topic", ""),
		"approval": bool(fields.get("Approval options")),
		"attachment_count": len(M._submod("ledger").q_attached_pictures(block)),
		"title": M.q_title(block),
		"question": fields.get("Question", ""),
		"asked": fields.get("Asked", ""),
		"board": fields.get("Board", ""),
		"where": fields.get("Where", ""),
		"default": fields.get("Default (OK =)", ""),
		"status": fields.get("Status", "open"),
		# 10.10.0: task numbers the question comes from (the `- Tasks: T1, T2` line)
		"tasks": [int(x) for x in re.findall(r"T(\d+)", fields.get("Tasks", ""))],
		"blocking_tasks": [row["task_id"] for row in impact],
		"answer_impact": list(impact),
		"fields": [{"key": k, "value": fields[k]} for k in field_order if k != "Pictures"],
	}


def _collect_questions_detail(dependencies=None):
	"""Collect question rows with their exchanges and bookmark state, including bookmarked archives."""
	open_questions = []
	questions_detail = []
	other = []
	try:
		ledger = M._submod("ledger")
		opn_q, answered, author, threads = ledger.question_snapshot(include_bookmarked_archives=True, include_exports=True)
		can_bookmark = ledger.ledger_mode()
		impacts = ledger.question_task_waits(dependencies)
		for block in sorted(opn_q, key=M.q_num):
			first = block.splitlines()[0] if block else ""
			open_questions.append(first.replace("### ", "", 1))
			thread = threads[M.q_num(block)]
			questions_detail.append(dict(_question_detail(block, impacts.get(M.q_num(block), ())),
			                             starter=thread["starter"], turn="author", revision=thread["revision"], can_bookmark=can_bookmark,
			                             answer_handled=thread["answer_handled"], read=thread["read"],
			                             bookmarked=thread["bookmarked"], exchange_count=thread["exchange_count"],
			                             **({"decision_export": thread["decision_export"]} if "decision_export" in thread else {}),
			                             has_pictures=next(ledger.q_picture_entries(block), None) is not None))
		for block in reversed(answered + list(author.values())):
			n = M.q_num(block)
			thread = threads[n]
			other.append({"id": n, "project": M.q_field(block, "Project") or P.home_project_name(M.PROJECT, M.CONFIG),
			              **({"project_id": thread.get("project_id", "home")} if M.PROJECTS else {}),
			              "tasks": [int(x) for x in re.findall(r"T(\d+)", M.q_field(block, "Tasks"))],
			              "topic": M.q_field(block, "Topic"),
			              **({"decision_export": thread["decision_export"]} if "decision_export" in thread else {}),
			              "title": M.q_title(block), "starter": thread["starter"], "turn": thread["turn"],
			              "answer_handled": thread["answer_handled"], "read": thread["read"],
			              "can_bookmark": can_bookmark, "bookmarked": thread["bookmarked"], "exchange_count": thread["exchange_count"],
			              "revision": thread["revision"], "asked": thread["messages"][-1]["time"][:10]})
	except Exception:
		pass
	return open_questions, questions_detail, other


def _add_task_question_links(tasks, opened, other, events):
	"""Attach the current state of each distinct linked or dependency question to its task."""
	if not tasks:
		return
	ledger = M._submod("ledger")

	def archived_links():
		"""Index archived question IDs and task provenance once per archive revision."""
		adds = [ev for ev in ledger.archived_question_events() if ev["event"] == "add"]
		return {int(ev["id"]): "answered" for ev in adds}, {
			n: facts["q"] for n, facts in ledger.task_facts(adds).items()
		}

	paths = ledger.archived_question_paths() if ledger.ledger_mode() else []
	states, archive_links = _cached_part("task_question_archives", _file_sig(*paths), archived_links) if paths else ({}, {})
	links = {}
	for q in opened + other:
		states[q["id"]] = "open" if q["turn"] in ("author", "master") else "answered"
		for n in q.get("tasks", []):
			links.setdefault(n, set()).add(q["id"])
	facts = ledger.task_facts(events)
	for task in tasks:
		n = task["id"]
		ids = links.get(n, set()).union(archive_links.get(n, ()), task["waiting_questions"], task["answered_questions"])
		ids.update(int(q) for q in facts.get(n, {}).get("q", []) if str(q).isdigit())
		task["linked_questions"] = [{"id": q, "state": states[q]} for q in sorted(ids) if q in states]


def _provider_self_test(general_settings, stats_rows, force=False):
	"""Run the provider self-test (at most every 10 minutes unless FORCE); never raises. See provider_self_test.py."""
	if PST is None or os.environ.get("MASTER_NO_SELF_TEST") == "1":
		return {"providers": [], "changed": False}
	try:
		notes_path = os.path.join(M.PROJECT, "docs", "master-improvement-ledger.jsonl")
		return PST.run_throttled(general_settings.get("providers_catalog") or [], stats_rows, notes_path, M.STATE, force=force)
	except Exception as ex:
		return {"providers": [], "changed": False, "error": str(ex)}


def _collect_improvement_notes_detail(path=None):
	"""Collect active self-improvement notes from the append-only project ledger."""
	try:
		notes_path = path or os.path.join(M.PROJECT, "docs", "master-improvement-ledger.jsonl")
		items = {}
		for row in PC.state_files().read_rows(notes_path):	# a torn line is skipped, the other notes stay visible
			ident = row.get("note_id")
			if not ident:
				continue
			if row.get("event") == "add":
				items[ident] = dict(row)
			elif ident in items and row.get("event") == "comment":
				items[ident].setdefault("comments", []).append({"ts": row["ts"], "text": row["text"]})
			elif ident in items:
				items[ident].update(row)
		active = [row for row in items.values() if row.get("status", "open") in ("open", "doing", "blocked")]
		status_order = {"doing": 0, "open": 1, "blocked": 2}
		return sorted(active, key=lambda row: (status_order.get(row.get("status", "open"), 1), row.get("created_at", ""), row.get("note_id", "")))
	except Exception:
		return []



_LAST_STATS_REFRESH = [0.0]
_STATS_REFRESH_INTERVAL = 15.0


def _maybe_refresh_stats():
	"""Record the session statistics at most every refresh interval (off with MASTER_NO_STATS=1); errors are ignored."""
	if os.environ.get("MASTER_NO_STATS") == "1":
		return
	now = time.time()
	if now - _LAST_STATS_REFRESH[0] < _STATS_REFRESH_INTERVAL:
		return
	_LAST_STATS_REFRESH[0] = now
	try:
		M.run_stats(["record"], quiet=True)
	except Exception:
		pass




def _unread_by_agent(active_agents, inbox_posts, inbox_cur):
	"""Same shared cursor and exact recipient as master.py inbox --for NAME."""
	counts = {}
	for post in inbox_posts[inbox_cur:]:
		to = post.get("to")
		if to in active_agents:
			counts[to] = counts.get(to, 0) + 1
	return counts


def _active_agent_stats(agents, rows, lock=None):
	"""Attach at most one recording to each live registration. Historical rows still feed the charts."""
	lock = lock or {}
	if not agents:
		return {}
	by_id = {e["agent_id"]: name for name, e in agents.items() if e.get("agent_id")}
	latest = {}
	bound = {}
	loose = []	# recordings of kind plain "agent" that no registration claims by id or label
	for row in rows:
		kind = row.get("kind") or ""
		if kind in ("agent_path", "codex_path") and lock and row.get("parent") and row["parent"] == (lock.get("thread_id") or lock.get("session_id")):
			bound[row["agent_path"]] = row
			continue
		if (kind != "agent" and not kind.startswith("agent:")) or row.get("archived") or row.get("idle"):
			continue
		path = row.get("file") or ""
		stem = os.path.splitext(os.path.basename(path))[0]
		aid = row.get("agent_id") or P.transcript_agent_id(path)
		name = by_id.get(aid) or kind.partition(":")[2].partition(":")[0] or stem
		if name not in agents:	# "agent:T149 dashboard fix wave A:sonnet" -> the registered job "t149-dash-fix-a-..."
			words = set(re.findall(r"[a-z0-9]+", name.lower()))
			first = name.lower().split(" ")[0]
			cands = [n for n in agents if n.lower().startswith(first) and not n.lower()[len(first):len(first) + 1].isdigit()]
			if cands and first[:1] == "t" and first[1:].isdigit():
				name = max(cands, key=lambda n: len(words & set(re.findall(r"[a-z0-9]+", n.lower()))))
		if name not in agents and kind == "agent" and aid not in by_id:
			loose.append((_iso_to_utc_epoch(row.get("start")) or 0, row))
		if name not in agents or (aid and agents[name].get("agent_id") not in (None, aid)):
			continue
		# Registry timestamps are local. Transcript start is UTC with minute precision.
		added = agents[name].get("added")
		start = _iso_to_utc_epoch(row.get("start")) or 0
		if added and start:
			try:
				if start + 60 < time.mktime(time.strptime(added, "%Y-%m-%d %H:%M:%S")):
					continue
			except (ValueError, TypeError, OverflowError):
				pass
		if name not in latest or start >= latest[name][0]:
			latest[name] = (start, row)
	result = {name: pair[1] for name, pair in latest.items()}
	unbound = [n for n, e in agents.items() if n not in result and not e.get("agent_id")]
	if len(unbound) == 1 and loose:	# the one registration without a recording takes the newest unlabelled one started after it
		added = agents[unbound[0]].get("added")
		try:
			t0 = time.mktime(time.strptime(added, "%Y-%m-%d %H:%M:%S")) if added else 0
		except (ValueError, TypeError, OverflowError):
			t0 = 0
		fresh = [p for p in loose if p[0] + 60 >= t0]
		if fresh:
			result[unbound[0]] = max(fresh, key=lambda p: p[0])[1]
	for name, reg in agents.items():
		# A resumed agent can take more than one brief. Its launch can predate the current job.
		marker = re.search(r"(?:^|\s)agent_path=(/root/[\w./-]+)(?:\s|$)", reg.get("what") or "")
		if marker and marker[1] in bound and reg.get("owner") == lock.get("name"):
			row = bound[marker[1]]
			if not reg.get("agent_id") or reg["agent_id"] == row["agent_id"]:
				result[name] = row
	return result


def _live_codex_stats(reg):
	"""Read the live foreground rollout, including launches from registered working copies."""
	provider = P.get_provider("gpt")
	sid = reg.get("agent_id")
	if not sid and reg.get("work_dir"):
		log = os.path.join(reg["work_dir"], "codex.log")
		try:
			if os.path.getmtime(log) + 1 >= (M._epoch(reg.get("added")) or 0):
				with open(log, encoding="utf-8", errors="replace") as stream:
					sid = provider._agent_startup(stream.read(8192).splitlines()).get("agent_id")
		except OSError:
			pass
	if not sid:
		return {}
	root = M.PROJECTS.folder(reg.get("project_id", "home")) if M.PROJECTS else M.PROJECT
	run = reg.get("agent_run") or {}
	copy = M._submod("copies").copy_path(reg["agent"]) if os.path.isfile(os.path.join(M.STATE, "copies.json")) else None
	path = provider._session_transcript(sid, tuple(p for p in (root, run.get("root"), copy) if p))
	if not path:
		return {}
	events = _metrics._parsed_events(path, "codex", lambda p: P.parse_transcript("codex", p, include_agents=True))
	contexts = {}
	_metrics._agent_context(events, contexts, {}, {}, sid, "gpt")
	return dict(contexts[sid], file=path) if sid in contexts else {}


_SNAP_FLIGHT = {"lock": threading.Lock(), "event": None}

_WORK_DIR_SIZES = {}	# work folder -> (checked at, size text)

# Live sub-agent name -> {"transcript", "status"} file paths, refreshed by every snapshot. The paths stay on the server: the
# /api/agent-output endpoint resolves a listed agent name to them, so a request can never name an arbitrary file.
_AGENT_SOURCES = {}
_COMPACTION_SOURCES = {}	# "master" or "agent:<name>" -> (provider, session id, transcript, hook log) of the sessions shown in the context panel
_SNAP_CACHE = {}	# part name -> (key, value): results of the expensive snapshot parts, valid while their key is unchanged
_SNAP_CACHE_LOCK = threading.Lock()


def _file_sig(*paths):
	"""Tuple of (path, mtime_ns, size) per path (None for a missing file): the cache key part of the files a result is read from."""
	out = []
	for p in paths:
		try:
			st = os.stat(p)
			out.append((p, st.st_mtime_ns, st.st_size))
		except OSError:
			out.append((p, None, None))
	return tuple(out)


def _cached_part(name, key, compute):
	"""Return compute() while KEY is unchanged since the last call for NAME, else recompute and remember it.
	The caller always gets its own deep copy (later changes to it never reach the cache); a cache error recomputes."""
	try:
		with _SNAP_CACHE_LOCK:
			hit = _SNAP_CACHE.get(name)
		if hit is not None and hit[0] == key:
			return copy.deepcopy(hit[1])
	except Exception:
		return compute()
	value = compute()
	try:
		with _SNAP_CACHE_LOCK:
			_SNAP_CACHE[name] = (key, copy.deepcopy(value))
	except Exception:
		pass
	return value


def agent_output(name):
	"""Return the bounded recent-output payload for the live sub-agent `name`, or None when no such agent is listed."""
	if not name:
		return None
	if name not in _AGENT_SOURCES:
		shared_snapshot()
	src = _AGENT_SOURCES.get(name)
	if not src:
		return None
	return dict(_metrics.agent_output_tail(src["transcript"], src["status"]), name=name, generated_at=time.strftime("%Y-%m-%d %H:%M:%S"))


def compaction_history(key, limit=100):
	"""Compactions of the session KEY ("master" or "agent:<name>") of the context panel, newest first, with a summary; None when
	the session is unknown or its provider keeps no history. LIMIT caps the entries listed (the summary covers all of them)."""
	if key not in _COMPACTION_SOURCES:
		shared_snapshot()
	src = _COMPACTION_SOURCES.get(key)
	prov = P.get_provider(P.canonical_provider(src[0])) if src else None
	events = prov.compaction_events(M.PROJECT, src[1], src[2], src[3]) if prov else None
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
	           "approximate": any(e["approximate"] for e in pairs)}
	entries.reverse()
	return {"session": key, "provider": src[0], "summary": summary, "entries": entries[:limit], "truncated": len(entries) > limit}


def shared_snapshot(live=None):
	"""10.8.1: single-flight snapshot for the HTTP server: a request that arrives while another request computes a snapshot waits
	for that one and reuses it (N parallel page loads = one computation, not N). Nothing is cached after the computation ends.
	LIVE = live_snapshot() result to build on when this request computes."""
	with _SNAP_FLIGHT["lock"]:
		ev = _SNAP_FLIGHT["event"]
		leader = ev is None
		if leader:
			ev = _SNAP_FLIGHT["event"] = threading.Event()
			ev.result, ev.error = None, None
	if not leader:
		if ev.wait(120):
			if ev.error is not None:
				raise ev.error	# the leader's failure is this round's result: followers do not repeat the failing computation
			if ev.result is not None:
				return ev.result
		return collect_snapshot(live)
	try:
		ev.result = collect_snapshot(live)
		return ev.result
	except BaseException as ex:
		ev.error = ex
		raise
	finally:
		with _SNAP_FLIGHT["lock"]:
			_SNAP_FLIGHT["event"] = None
		ev.set()


def collect_snapshot(live=None):
	"""Assemble live project snapshot from master.json, procs.json, ledger.jsonl, file-locks.json, and session-stats.jsonl.
	LIVE = a result of live_snapshot() to build on (its parts are not collected again).
	10.8.1: one process-table read for the whole snapshot (was one `ps -p PID` per registry entry on macOS)."""
	if live is not None:	# every PID lookup belongs to the live part
		return _collect_snapshot(live)
	return _with_proc_table(_collect_snapshot)


def live_snapshot():
	"""The quick part of the snapshot: master lock, processes, tasks, questions, file locks and context gauges. The token figures
	use the recorded statistics and compactions use an incremental transcript cache. Keys starting with "_" are for collect_snapshot(live)."""
	def build():
		"""Collect the live part and the context gauges from the recorded statistics."""
		live = _collect_live()
		known = list((_metrics._HOURLY_CACHE.get(30) or {}).get("agents") or [])	# agent rows the last full snapshot found in transcripts
		return dict(live, context=_context_part(live, live["_stats_rows"], known, quick=True)[0])
	return _with_proc_table(build)


def _with_proc_table(build):
	"""BUILD() with one process-table read for all its PID lookups."""
	if hasattr(M, "proc_table_snapshot"):
		with M.proc_table_snapshot():
			return build()
	return build()


def _collect_live():
	"""Master lock, processes, tasks, questions and file locks as snapshot keys, plus the raw "_lock", "_agents" (name -> registry
	entry), "_inbox" (posts, cursor), "_stats_rows" and "_stats_sig" (its file signature) the other parts are built from."""
	lock = M.read_lock() or {}
	master_state = M.owner_state(lock)
	procs = []
	active_agents = {}
	for e in M.read_procs():
		if e.get("archived"):
			continue
		st = M.agent_state(e) if e.get("kind") == "agent" else ("RUNNING" if M.proc_alive(e) else "DONE")
		if (st == "RUNNING" and e.get("kind") == "agent" and P.canonical_provider(e.get("provider")) == "gpt"
				and not (e.get("agent_id") or e.get("launcher_pid"))
				and "agent_path=" not in (e.get("what") or "")
				and "registered by master.py brief" in (e.get("what") or "")):
			st = "REGISTERED"
		if e.get("agent") and M.active_agent(e, st):
			active_agents[e["agent"]] = e
		if st == "DONE" and e.get("kind") == "agent" and e.get("status") and not M.status_final(e.get("status")):
			st = "DONE (no STATUS line)"	# marked done without a final STATUS line in its status file
		effort = e.get("launch_effort", e.get("brief_effort"))
		procs.append({
			**({"project_id": e.get("project_id", "home")} if M.PROJECTS else {}),
			"kind": e.get("kind", "proc"),
			"name": e.get("agent") or str(e.get("pid") or ""),
			"owner": e.get("owner") or "",
			"state": st,
			"what": e.get("what") or "",
			**({"effort": effort} if effort else {}),
			"status": e.get("status") or "",
		})

	finished = [i for i, p in enumerate(procs) if p["state"].startswith("DONE")]
	if len(finished) > FINISHED_PROCS_MAX:	# keep running rows and the newest finished ones; the registry is oldest first
		drop = set(finished[:-FINISHED_PROCS_MAX])
		procs = [p for i, p in enumerate(procs) if i not in drop]

	stats_path = os.path.join(M.STATE, "session-stats.jsonl")
	stats_sig = _file_sig(stats_path)
	stats_rows = M._jsonl(stats_path)
	task_usage =_collect_task_usage_by_id(stats_rows=stats_rows)
	dependencies = {}
	open_tasks, tasks_detail = _collect_tasks_detail(task_usage=task_usage, dependencies=dependencies, workers=active_agents.values())
	recent_done_tasks = _collect_recent_done_tasks(task_usage=task_usage)
	open_questions, questions_detail, other_questions = _collect_questions_detail(dependencies)
	ledger = M._submod("ledger")
	events = ledger.ledger_events(False)
	_add_task_question_links(tasks_detail + recent_done_tasks, questions_detail, other_questions, events)
	if M.PROJECTS:
		owners = ledger.project_ids(events)
		for kind, items in (("t", tasks_detail + recent_done_tasks), ("q", questions_detail + other_questions)):
			for item in items:
				item.setdefault("project_id", owners.get((kind, str(item["id"])), "home"))
	inbox_posts, inbox_cur = M.read_inbox() if hasattr(M, "read_inbox") else ([], 0)
	return {
		"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
		"project": P.home_project_name(M.PROJECT, M.CONFIG),
		"kit_version": M.kit_version(),
		"refresh_seconds": REFRESH_SECONDS,
		"master": {
			"project_id": lock.get("project_id", "home"), "name": lock.get("name") or "(none)",
			"pid": lock.get("pid"),
			"fence_token": lock.get("fence_token"),
			"provider": lock.get("provider") or "",
			"alive": master_state == "alive",
			"state": master_state,
			"since": lock.get("since") or "",
			"inbox_unread": max(0, len(inbox_posts) - int(inbox_cur or 0)),
		},
		"procs": procs,
		"open_tasks": open_tasks,
		"tasks_detail": tasks_detail,
		"recent_done_tasks": recent_done_tasks,
		"open_questions": open_questions,
		"questions_detail": questions_detail,
		"other_questions": other_questions,
		"file_locks": M.read_file_locks(prune=True) if hasattr(M, "read_file_locks") else {},
		"task_loop": _task_loop_status(lock, master_state),
		"_lock": lock, "_agents": active_agents, "_inbox": (inbox_posts, inbox_cur), "_stats_rows": stats_rows, "_stats_sig": stats_sig,
	}


def _task_loop_status(lock, master_state):
	"""Show the configured project cap and current start or wait hints without running the watchdog."""
	if not hasattr(TP, "WAITING_PREFIX"):
		return None
	limit = TP._loop_settings(M.CONFIG)["max_parallel"]
	status = {"max_parallel": limit, "label": str(limit) if limit else "no limit", "reason": None, "hints": []}
	if isinstance(M.CONFIG.get("task_loop"), dict) and "recurring" in M.CONFIG["task_loop"]:	# only when configured
		try:
			status["recurring"] = [dict(r, next_text=("now" if r["next"] is not None and r["next"] <= time.time() else
			                       time.strftime("%Y-%m-%d %H:%M", time.localtime(r["next"])) if r["next"] else ""))
			                       for r in M._submod("recurring_nudges").describe()]
		except Exception:
			pass
	if master_state == "alive" and lock.get("provider"):
		api = SimpleNamespace(project_dir=M.REPO, state_dir=M.STATE,
		                      state_path=lambda name: os.path.join(M.STATE, "plugins", "task_progress", name))
		try:
			if not any(p["name"] == "task_progress" and p["state"] == "loaded" for p in M.load_plugins()):
				return dict(status, reason="task loop disabled")
			reason, lines = TP._loop_snapshot(api, M, lock, watchdog=False)
			status.update(reason=reason, hints=[line for line in lines if line.startswith(TP.WAITING_PREFIX)
			                                    or line.startswith("task loop: ") and " now IN PARALLEL " in line])
		except Exception as ex:
			status["reason"] = "start check failed (%s)" % TP._short_error(ex)
	return status


def _context_part(live, stats_rows, context_rows, quick=False):
	"""(context gauges of the master and its running sub-agents, context limits of the master, {agent name: source files}) for the
	LIVE part of a snapshot; CONTEXT_ROWS = further agent recordings found in transcripts; QUICK = measure no work folder."""
	lock, active_agents = live["_lock"], live["_agents"]
	latest_ctx = 0
	latest_model = ""
	latest_prov = ""
	latest_row = {}
	latest_timing = _recorded_session_timing({})
	owner_id = lock.get("thread_id") or lock.get("session_id")
	owner_found = False
	for r in stats_rows:
		if r.get("kind") == "session":
			# Concurrent sessions can update the stats file after the master.
			sid = str(r.get("session") or "")
			if P.is_session_key(sid, owner_id):
				owner_found = True
			elif owner_found:
				continue
			latest_row = r
			latest_ctx = int(r.get("last_context") or r.get("peak_context") or 0)
			latest_model = r.get("model") or ""
			latest_prov = r.get("provider") or P.DEFAULT_PROVIDER
			latest_timing = _recorded_session_timing(r)

	limits_settings = P.saved_settings(M.STATE, M.CONFIG)
	limits = P.context_limits(lock.get("provider") or latest_prov or P.DEFAULT_PROVIDER, M.CONFIG, limits_settings,
	                          model=latest_model or None, state=M.STATE)	# the tuned limit of the master's model, as the hook uses it
	log_path = os.path.join(M.STATE, CT.COMPACTIONS_FILE) if CT else None

	sources = {}

	def _compactions(prov_name, session_id, path, key):
		"""Compaction fields for the session shown in a context gauge; the session is remembered under KEY for compaction_history()."""
		prov = P.get_provider(P.canonical_provider(prov_name))
		session_id = session_id if isinstance(session_id, str) else None
		path = path if isinstance(path, str) else None
		summary = prov.compaction_summary(M.PROJECT, session_id, path, log_path) if prov else None
		count, last = summary if summary is not None else (None, None)
		if summary is not None:
			sources[key] = (prov_name, session_id, path, log_path)
		return {"compaction_count": count, "last_compaction": last, "compaction_key": key if summary is not None else None}

	agent_stats = _active_agent_stats(active_agents, stats_rows + context_rows, lock)
	unread_by_agent = _unread_by_agent(active_agents, *live["_inbox"])
	subagent_contexts = []
	agent_sources = {}

	def _work_dir_info(path):
		"""(path, size text) of an agent work folder; the size is cached for a minute (no folder walk per request)."""
		if not path:
			return "", ""
		hit = _WORK_DIR_SIZES.get(path)
		if quick:
			return path, hit[1] if hit else ""
		if not hit or time.time() - hit[0] > 60:
			try:
				hit = (time.time(), M._dir_size_text(path, limit=20000) if os.path.isdir(path) else "missing")
			except OSError:
				hit = (time.time(), "")
			_WORK_DIR_SIZES[path] = hit
		return path, hit[1]
	for name in active_agents:
		r = agent_stats.get(name, {})
		reg = active_agents[name]
		if P.canonical_provider(reg.get("provider")) == "gpt" and "agent_path=" not in (reg.get("what") or ""):
			r = {**r, **_live_codex_stats(reg)}
		prov = r.get("provider") or reg.get("provider") or latest_prov or lock.get("provider") or P.DEFAULT_PROVIDER
		requested = re.search(r"registered by master\.py brief, model ([^()]+)\)", reg.get("what") or "")
		model = r.get("model") or reg.get("observed_model") or ""
		cap_model = model or reg.get("requested_model") or reg.get("brief_model")
		cap = P.agent_limits(M.CONFIG, prov, cap_model, limits_settings, (reg.get("context_limit") or {}).get("tokens"))[0]
		last_c = int(r.get("last_context") or r.get("peak_context") or 0)
		peak_c = int(r.get("peak_context") or last_c)
		agent_sources[name] = {"transcript": r.get("file") or "", "status": M.status_abspath(reg.get("status")) or ""}
		subagent_contexts.append({
			"project_id": reg.get("project_id", "home"),
			"name": name, "run_id": M._submod("agent_messages").run_id(reg),
			"provider": prov,
			"model": "" if model in ("?", "unknown", prov) or model in P.PROVIDERS else model,
			"effort": r.get("effort") or r.get("reasoning_effort") or reg.get("observed_effort") or reg.get("launch_effort", reg.get("brief_effort")) or "",
			"requested_model": reg.get("requested_model") or (requested.group(1) if requested else ""),
			"inbox_unread": unread_by_agent.get(name, 0),
			"tasks": list(reg.get("tasks") or []),
			"work_dir": _work_dir_info(reg.get("work_dir"))[0],
			"work_dir_size": _work_dir_info(reg.get("work_dir"))[1],
			"last_tokens": last_c,
			**_compactions(prov, r.get("agent_id") or reg.get("agent_id"), r.get("file"), "agent:" + name),
			"peak_tokens": peak_c,
			"soft": int(cap * 0.75),
			"cap": cap,
			"pct": min(100, int(last_c * 100 / max(cap, 1))),
			"requests": int(r.get("requests") or 0),
			"tokens_total": int(r.get("total_in") or 0) + int(r.get("output") or 0) or None,
			"tokens_fresh": int(r.get("fresh") or 0) or None,
			**_recorded_session_timing(r),
			"state": "RUNNING",
		})
	master_row = latest_row if owner_found or not owner_id else {}
	context = {
		"last_tokens": latest_ctx,
		**_compactions(lock.get("provider") or master_row.get("provider") or P.DEFAULT_PROVIDER,
		               owner_id or master_row.get("session"), master_row.get("file"), "master"),
		**latest_timing,
		"soft": int(limits["master_soft"]),
		"hard": int(limits["master_context"]),
		"model": latest_model,
		"provider": latest_prov,
		"tuned": bool(limits.get("tuned")),
		"tuning": _context_tuning_summary(),
		"subagents": subagent_contexts[:50],
	}
	_COMPACTION_SOURCES.clear()
	_COMPACTION_SOURCES.update(sources)
	return context, limits, agent_sources


def _usage_totals(stats_rows, by_provider, pricing):
	"""Calculate the efficiency panel for the whole instance or a filtered snapshot."""
	total_in = sum(int(r.get("total_in") or 0) for r in stats_rows)
	cache_read = sum(int(r.get("cache_read") or 0) for r in stats_rows)
	total_fresh = sum(int(r.get("fresh") or 0) for r in stats_rows)
	est_usd = sum(P.estimate_usd(r, pricing) for r in stats_rows)
	rereads = sum(max(int(c) - 1, 0) for r in stats_rows for c in (r.get("reread") or {}).values())
	cold_spikes = sum(int(r.get("cold_cache_spikes") or 0) for r in stats_rows)
	cold_tokens = sum(int(r.get("cold_cache_tokens") or 0) for r in stats_rows)

	native_sessions = sum(r["sessions"] for r in by_provider.values())
	total_in += sum(r["total_in"] for r in by_provider.values())
	cache_read += sum(r["cache_read"] for r in by_provider.values())
	total_fresh += sum(r["fresh"] for r in by_provider.values())
	est_usd += sum(r["est_usd"] for r in by_provider.values())
	return {
		"transcripts": native_sessions + sum(1 for r in stats_rows if r.get("kind") != "archive_rollup"),
		"total_in": total_in,
		"cache_read": cache_read,
		"cache_hit_pct": round(cache_read * 100.0 / total_in, 1) if total_in else 0.0,
		"fresh": total_fresh,
		"est_usd": round(est_usd, 2),
		"rereads": rereads,
		"cold_cache_spikes": cold_spikes,
		"cold_cache_tokens": cold_tokens,
	}


def project_snapshot(snapshot, key, panels=None):
	"""Filter a copy, leaving the shared master and machine gauges intact."""
	if not key or key == "all":
		return snapshot
	registry = M.PROJECTS
	if not registry or key not in registry.rows:
		raise ValueError("unknown project")

	def wants(*ids):
		"""Keep live requests independent of statistics and database discovery."""
		return panels is None or not panels.isdisjoint(ids)

	def matches(row):
		"""Legacy coordination records belong to the original home."""
		return row.get("project_id", "home") == key

	view = dict(snapshot, _project_id=key)
	for field in ("tasks_detail", "recent_done_tasks", "questions_detail", "other_questions", "procs"):
		view[field] = [r for r in snapshot.get(field, ()) if matches(r)]
	view["file_locks"] = {p: v for p, v in snapshot.get("file_locks", {}).items() if matches(v)}
	view["tokens_by_agent"] = [r for r in snapshot.get("tokens_by_agent", ()) if r.get("project_id") == key]
	if "sqlite" in snapshot and wants("sqlite"):
		view["sqlite"] = _collect_sqlite_stats(project_id=key)
	ctx = snapshot.get("context") or {}
	view["context"] = dict(ctx, subagents=[r for r in ctx.get("subagents", ()) if matches(r)])
	if wants("context") and ("_inbox" in snapshot or "_unread" in snapshot):
		posts, cursor = snapshot.get("_inbox", ([], 0))
		unread = snapshot.get("_unread", {}).get(key, 0) if "_unread" in snapshot else sum(matches(p) for p in posts[int(cursor or 0):])
		view["master"] = dict(snapshot.get("master") or {}, inbox_unread=unread)
	if wants("savings"):
		view["guard_savings"] = _metrics._guard_savings(key)
	if wants("usage", "activities", "models", "efficiency", "task-groups", "agents"):
		parts, events, owners = _metrics._project_usage(snapshot.get("_stats_rows", ()), snapshot.get("_usage_events", ()))
		stats, native, ledger = parts[key]["stats"], tuple(parts[key]["native"]), parts[key]["ledger"]
		pricing = M.CONFIG.get("pricing")
		if wants("models"):
			view["model_feedback"] = M._submod("model_feedback").table(stats_rows=stats, runs=ledger)
		request_windows, rolling = {}, {}
		if wants("usage", "task-groups", "agents", "efficiency"):
			_, hourly = _collect_hourly_tokens_24h(stats, window_days=30, usage_events=native, project_id=key, owners=owners,
			                                      request_windows=request_windows, rolling_series=rolling)
			report = _metrics._project_windows(parts, events, pricing, key, request_windows, now=rolling.get("now"))
		if wants("usage"):
			for field, series in (
				("token_usage_30d_by_provider", hourly),
				("token_usage_24h_15min_by_provider", _metrics._chart_with_ledger(rolling, "24h", report["ledger_fallback"])),
				("token_usage_7d_by_provider", _metrics._chart_with_ledger(rolling, "7d", report["ledger_fallback"])),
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
			view["totals"] = _usage_totals(stats, _metrics._store_usage_totals(native, pricing)["all"], pricing)
		if wants("activities"):
			view["activity_ranges"] = _activity_ranges(stats)
	return view


def _collect_snapshot(live=None):
	"""Build the dictionary the dashboard renders: the live part (LIVE, or collected now) plus token statistics and context gauges.

	Reads the lock, the process registry, the inbox, the file locks and session-stats.jsonl; refreshes the statistics first.
	"""
	_maybe_refresh_stats()
	if live is None:
		live = _collect_live()
	elif _file_sig(os.path.join(M.STATE, "session-stats.jsonl")) != live["_stats_sig"]:
		live = _with_proc_table(_collect_live)	# refresh task tokens along with the stats
	stats_rows = live["_stats_rows"]
	lock = live["_lock"]
	# Keep improvement notes in the snapshot so the dashboard panel shares the same consistent render data.
	improvement_notes_detail = _collect_improvement_notes_detail()
	pricing = M.CONFIG.get("pricing")
	usage_events = _metrics._unique_usage_events(stats_rows, _metrics._store_usage_events(0))
	store = _metrics._store_usage_totals(usage_events, pricing)
	by_provider = store["all"]
	totals = _usage_totals(stats_rows, by_provider, pricing)
	for row in by_provider.values():
		row.pop("cache_read")
	by_activity = {}
	for r in stats_rows:
		prov = r.get("provider") or P.DEFAULT_PROVIDER
		bp = by_provider.setdefault(prov, {"sessions": 0, "fresh": 0, "total_in": 0, "est_usd": 0.0})
		if r.get("kind") == "review" or r.get("model") in _REVIEW_MODELS:
			bp["reviews"] = bp.get("reviews", 0) + 1	# auto-reviews are not sessions
		elif r.get("kind") == "archive_rollup":
			pass	# a rollup of archived rows: its tokens count, it is no session
		else:
			bp["sessions"] += 1
		bp["fresh"] += int(r.get("fresh") or 0)
		bp["total_in"] += int(r.get("total_in") or 0)
		bp["est_usd"] += P.estimate_usd(r, pricing)
		for act, av in (r.get("activities") or {}).items():
			by_activity[act] = by_activity.get(act, 0) + int(av.get("cost_weight") or 0)

	context_rows, request_windows, rolling = [], {}, {}
	token_usage_30d_all, token_usage_30d_by_prov = _collect_hourly_tokens_24h(
		stats_rows, window_days=30, agent_rows=context_rows, usage_events=usage_events, request_windows=request_windows, rolling_series=rolling)
	as_of = rolling.get("now")
	context, limits, agent_sources = _context_part(live, stats_rows, context_rows)
	for stale in [k for k in list(_AGENT_SOURCES) if k not in agent_sources]:	# never an empty moment for /api/agent-output
		_AGENT_SOURCES.pop(stale, None)
	_AGENT_SOURCES.update(agent_sources)

	def window_breakdowns():
		"""Use the same project links when deduplicating in the combined and filtered views."""
		if M.PROJECTS:
			parts, events, _ = _metrics._project_usage(stats_rows, usage_events)
			return _metrics._project_windows(parts, events, pricing, request_windows=request_windows, now=as_of)
		return _collect_window_breakdowns(_metrics._with_request_windows(stats_rows, request_windows, as_of)
		                                  + _metrics._native_runs(usage_events, pricing, now=as_of), now=as_of)

	# The 24 h / 7 d windows move with the clock: a minute bucket is part of the key. Sources: stats, token ledger, task ledger, pricing/category config.
	usage_reports = _cached_part("window_breakdowns", (
		_file_sig(os.path.join(M.STATE_DIR, "session-stats.jsonl"), M.LEDGER, M.ledger_path(), M.PROCS, M.LOCK,
		          os.path.join(M.STATE, "agent-runs.jsonl"), os.path.join(M.STATE, "codex-runs.jsonl")), hash(usage_events), int(time.time() // 60),
		repr(request_windows), as_of,
		json.dumps([M.CONFIG.get("pricing"), M.CONFIG.get("task_category_hints")], sort_keys=True, default=str)),
		window_breakdowns)
	usage_windows = {key: dict(value) for key, value in usage_reports["windows"].items()}
	task_groups = [dict(row) for row in usage_reports["by_task_group"]]
	token_usage_15min_by_prov = _metrics._chart_with_ledger(rolling, "24h", usage_reports["ledger_fallback"])
	token_usage_7d_by_prov = _metrics._chart_with_ledger(rolling, "7d", usage_reports["ledger_fallback"])

	hourly_all = token_usage_30d_all[-24:]
	hourly_by_prov = {prov: buckets[-24:] for prov, buckets in token_usage_30d_by_prov.items()}
	master_prov = lock.get("provider") or context["provider"] or ""
	general_settings = _read_general_settings(master_provider=master_prov, usage_stats=usage_reports["by_provider"], native_providers=by_provider.keys() & store["7d"].keys())
	for card in general_settings.get("providers_catalog") or []:	# the master's card shows the same (tuned) limits as the Context panel
		if card.get("id") == (master_prov or P.DEFAULT_PROVIDER):
			card["master_context"], card["master_soft"] = limits["master_context"], limits["master_soft"]
	sqlite_stats = _collect_sqlite_stats()
	unread = {}
	if M.PROJECTS:
		posts, cursor = live["_inbox"]
		for post in posts[int(cursor or 0):]:
			owner = post.get("project_id", "home")
			unread[owner] = unread.get(owner, 0) + 1
	self_test = _provider_self_test(general_settings, stats_rows)
	if self_test.get("changed"):
		improvement_notes_detail = _collect_improvement_notes_detail()	# the self-test opened or closed notes
	return {
		**({"_stats_rows": stats_rows, "_usage_events": usage_events, "_unread": unread} if M.PROJECTS else {}),
		**{k: v for k, v in live.items() if not k.startswith("_")},
		"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
		"general_settings": general_settings,
		"context": context,
		"totals": totals,
		"by_provider": by_provider,
		"by_activity": sorted(by_activity.items(), key=lambda kv: -kv[1])[:30],
		"activity_ranges": _activity_ranges(stats_rows),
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
		"model_feedback": M._submod("model_feedback").table(stats_rows=stats_rows),
		"provider_self_test": self_test,
		"sqlite": sqlite_stats,
		"guard_savings": _guard_savings(),
	}


# The render helpers format values for the v2 API (dashboard_api_v2.py).
_view = _load("dashboard_render")
_view.bind(M, TP)
_fmt_k = _view._fmt_k
_recorded_session_timing = _view._recorded_session_timing
_active_time = _view._active_time
_load_favicon = _view._load_favicon
_render_provider_model_availability = _view._render_provider_model_availability
_rollup_token_buckets = _view._rollup_token_buckets


def _master_env(allow_offline=False):
	"""Environment for running master.py from the dashboard: project and state folders, the claimed session, no keep-awake, no stats; returns (env, lock)."""
	env = P.child_env(M.PROJECT, M.STATE)
	env["MASTER_NO_CAFFEINE"] = "1"
	env["MASTER_NO_STATS"] = "1"
	env["SESSION_MASTER_DASHBOARD_WRITE"] = "1"
	lock = M.read_lock()
	if allow_offline and M.owner_state(lock) == "dead":
		return env, None	# do not borrow a dead session's PID, identity or fence
	if isinstance(lock, dict):
		if lock.get("pid"):
			env.update(P.child_env(pid=lock["pid"], base=env))
		if lock.get("fence_token") is not None:
			env["SESSION_MASTER_FENCE_TOKEN"] = str(lock["fence_token"])
		if lock.get("session_id"):
			env["SESSION_MASTER_SESSION_ID"] = str(lock["session_id"])
	return env, lock


def _agent_message_write(job, body):
	"""Run the protected writer with the displayed run and message passed as JSON on stdin."""
	env, _ = _master_env(allow_offline=True)
	script = (
		"import json, sys\n"
		"sys.path.insert(0, sys.argv[1])\n"
		"import master\n"
		"job, body = json.load(sys.stdin)\n"
		"print(json.dumps(master._submod('agent_messages').send(job, **body)))\n"
	)
	try:
		proc = subprocess.run([sys.executable, "-I", "-c", script, KIT_DIR], cwd=M.PROJECT, env=env, capture_output=True,
		                      input=json.dumps([job, body]), timeout=20, **PC.text_kwargs())
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Check message history before retrying: {ex}"
	if proc.returncode:
		return False, (proc.stderr or proc.stdout).strip()
	return True, json.loads(proc.stdout.splitlines()[-1])


def _question_write(action, n=None, text="", project=None, revision=None, topic=None, decision=None, bookmarked=None, read=None, auto=None):
	"""Send data on stdin to the guarded ledger writer in the same environment as other dashboard actions."""
	env, _ = _master_env()
	payload = [action, n, text, project, revision]
	if topic is not None or decision is not None or bookmarked is not None or read is not None or auto is not None:
		payload.append({"topic": topic, "decision": decision, "bookmarked": bookmarked, "read": read, "auto": auto})
	script = (
		"import json, sys\n"
		"sys.path.insert(0, sys.argv[1])\n"
		"import master\n"
		"action, n, text, project, revision, *extra = json.load(sys.stdin)\n"
		"options = extra[0] if extra else {}\n"
		"ledger = master._submod('ledger')\n"
		"if action == 'answer': ledger.q_answer(n, text, revision=revision, dashboard=True)\n"
		"elif action == 'close-prompt': ledger.q_answer(n, text, revision=revision, track=False)\n"
		"elif action == 'review':\n"
		"    ledger.q_review(n, revision=revision, dashboard=True, **options['decision'])\n"
		"elif action == 'bookmark':\n"
		"    ledger.set_question_bookmark(n, options['bookmarked'])\n"
		"    print(json.dumps({'question_id': n, 'bookmarked': options['bookmarked']}))\n"
		"elif action == 'read':\n"
		"    ledger.set_question_read(n, options['read'], revision)\n"
		"    print(json.dumps({'question_id': n, 'read': options['read']}))\n"
		"elif action == 'export':\n"
		"    topics, auto = master._submod('question_topics'), options.get('auto')\n"
		"    try: print(json.dumps(topics.export(n, revision) if auto is None else topics.set_auto(n, auto == 'on', revision)))\n"
		"    except OSError as ex: sys.exit('Could not export decisions: ' + str(ex))\n"
		"else: print(json.dumps({'question_id': ledger.chat_write(action, n, text, project, revision, options.get('topic'))}))\n"
	)
	try:
		proc = subprocess.run([sys.executable, "-I", "-c", script, KIT_DIR], cwd=M.PROJECT, env=env, capture_output=True,
		                      input=json.dumps(payload), timeout=20, **PC.text_kwargs())
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not save question: {ex}"
	if proc.returncode:
		return False, (proc.stderr or proc.stdout).strip()
	if action in ("answer", "review", "close-prompt"):
		return True, {"question_id": n, "message": proc.stdout.strip()}
	data = json.loads(proc.stdout.splitlines()[-1])
	if action in ("export", "bookmark", "read"):
		return True, data
	n = data["question_id"]
	return True, {"question_id": n, "message": f"Q{n} saved"}


def _answer_question(qid, answer, revision=None, *, close=False):
	"""Validate an author answer and use the same locked write as q-answer."""
	try:
		n = int(str(qid).lstrip("Qq"))
	except (TypeError, ValueError):
		return False, "invalid question id"
	if n <= 0:
		return False, "question id must be positive"
	text = answer.strip() if isinstance(answer, str) else ""
	if not text:
		return False, "answer cannot be empty"
	if len(text) > 4000:
		return False, "answer exceeds 4000 chars"
	return _question_write("close-prompt" if close else "answer", n, text, revision=revision)


def _validated_task_override(provider, model):
	"""Apply the same provider and local model checks to new tasks and changed overrides."""
	clean_prov = str(provider or "").strip().lower()
	if clean_prov and clean_prov not in P.PROVIDERS:
		raise ValueError(f"unknown provider: {clean_prov}")
	clean_model = re.sub(r"\s+", " ", str(model or "")).strip()
	if len(clean_model) > 80:
		raise ValueError("model override exceeds 80 chars")
	if clean_model and not clean_prov:
		clean_prov = _infer_provider_from_model(clean_model)
	if clean_prov in P.LOCAL_PROVIDERS:
		discovery, installed_local = P.local_models(clean_prov)
		if discovery == "unavailable":
			raise ValueError(f"model probe unavailable for {clean_prov}")
		if clean_model:
			if not P.model_installed(clean_prov, clean_model, installed_local):
				raise ValueError(f"local model '{clean_model}' is not installed in {clean_prov}")
		elif not installed_local:
			raise ValueError(f"no local models are installed in {clean_prov}")
	return clean_prov, clean_model


def _validated_only_provider(value, override_provider=""):
	"""Return the provider id of a task bound to one provider ("" = not bound); raise ValueError for an unknown provider or when it
	contradicts the preferred provider override."""
	only = str(value or "").strip().lower()
	if only and only not in P.PROVIDERS:
		raise ValueError(f"unknown provider: {only}")
	conflict = M._submod("ledger").only_provider_conflict(only, str(override_provider or "").strip().lower())
	if conflict:
		raise ValueError(conflict)
	return only


def _add_task(title, description="", importance="medium", est="", category="", provider="", model="", project=None, only_provider="", after=""):
	"""Add a new task via master.py (t-reg / t-add) and post it to the master inbox for triage & decision."""
	clean_title = re.sub(r"\s+", " ", str(title or "")).strip()
	if not clean_title:
		return False, {"error": "task title cannot be empty"}
	if len(clean_title) > 200:
		return False, {"error": "task title exceeds 200 chars"}
	if not isinstance(after, str) or len(after) > 4000:
		return False, {"error": "Dependencies must be a list such as T271, version 11.5.0"}
	L = M._submod("ledger")
	use_home_default = project is None and P.configured_project_name(M.CONFIG)
	try:
		project = L.dashboard_task_project() if project is None else L.task_project(project)
	except ValueError as ex:
		return False, {"error": str(ex)}
	clean_desc = str(description or "").strip()
	if len(clean_desc) > 4000:
		return False, {"error": "task description exceeds 4000 chars"}
	if not clean_desc:
		clean_desc = clean_title
	clean_imp = str(importance or "medium").strip().lower()
	if clean_imp not in ("critical", "high", "medium", "low"):
		return False, {"error": "importance must be critical, high, medium, or low"}
	clean_cat = re.sub(r"\s+", "-", str(category or "").strip())
	if len(clean_cat) > 40 or clean_cat.startswith("-"):
		return False, {"error": "invalid category"}
	clean_est = re.sub(r"\s+", "", str(est or "").strip())
	if len(clean_est) > 30 or clean_est.startswith("-"):
		return False, {"error": "invalid estimate"}
	try:
		clean_prov, clean_model = _validated_task_override(provider, model)
		clean_only = _validated_only_provider(only_provider, clean_prov)
	except ValueError as ex:
		return False, {"error": str(ex)}

	env, lock = _master_env()
	master_py = os.path.join(KIT_DIR, "master.py")
	if not use_home_default:
		env["MASTER_TASK_PROJECT"] = project
	ov_parts = [x for x in (clean_prov, clean_model) if x]
	triage_note = (
		f"Submitted via dashboard (override: {' / '.join(ov_parts)}) — awaiting master triage"
		if ov_parts else "Submitted via dashboard — awaiting master triage"
	)

	if TP is not None and clean_est:
		cmd = [
			sys.executable, "-I", master_py, "t-reg",
			"--title", clean_title,
			"--est", clean_est,
			"--importance", clean_imp,
			"--state", "idle",
			"--source", "dashboard",
			"--by", "dashboard",
			"--note", triage_note,
		]
		if clean_cat:
			cmd += ["--category", clean_cat]
		if clean_only:
			cmd += ["--only-provider", clean_only]
	else:
		cmd = [
			sys.executable, "-I", master_py, "t-add",
			"--title", clean_title,
			"--source", "dashboard",
		]
		if clean_cat:
			cmd += ["--category", clean_cat]
		if clean_only:
			cmd += ["--only-provider", clean_only]
	if after.strip():
		cmd += ["--after", after]
	cmd += ["--", clean_desc]	# F6: a description starting with "-" is not a flag

	try:
		proc = subprocess.run(cmd, cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20)
	except Exception as ex:
		return False, {"error": f"failed to run task add: {ex}"}
	if proc.returncode != 0:
		err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
		return False, {"error": err}

	out = (proc.stdout or "").strip()
	m_tid = re.search(r"\bT(\d+)\b", out)
	tid = int(m_tid.group(1)) if m_tid else None

	warnings = []	# steps that failed without stopping the add
	if tid is not None and (clean_prov or clean_model):
		try:
			_save_task_model_override(tid, clean_prov, clean_model)
		except Exception as ex:
			warnings.append(f"model override not saved: {ex}")

	# When task_progress plugin is installed and user did not pass --est, still record importance & triage note
	if TP is not None and not clean_est and tid is not None:
		try:
			p_est = subprocess.run(
				[
					sys.executable, "-I", master_py, "t-est", str(tid),
					"--state", "idle",
					"--importance", clean_imp,
					"--by", "dashboard",
					"--note", triage_note,
				],
				cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=15,
			)
			if p_est.returncode != 0:
				warnings.append("importance and triage note not saved: " + (p_est.stderr or p_est.stdout or f"exit {p_est.returncode}").strip())
		except Exception as ex:
			warnings.append(f"importance and triage note not saved: {ex}")

	# Route to master session inbox so master processes & decides
	meta_bits = [f"priority={clean_imp}", f"project={project}"]
	if clean_cat:
		meta_bits.append(f"category={clean_cat}")
	if clean_est:
		meta_bits.append(f"est={clean_est}")
	if clean_prov:
		meta_bits.append(f"provider_override={clean_prov}")
	if clean_model:
		meta_bits.append(f"model_override={clean_model}")
	if clean_only:
		meta_bits.append(f"only_provider={clean_only}")
	if project == L.PROJECT_UNDECIDED:
		meta_bits.append(f"NO PROJECT SET: set it now with `master.py t-project {tid if tid is not None else 'N'} NAME`")
	desc_snip = re.sub(r"\s+", " ", clean_desc).strip()
	if len(desc_snip) > 220:
		desc_snip = desc_snip[:217] + "..."
	tid_label = f"T{tid}" if tid is not None else "new task"
	inbox_text = (
		f"New task {tid_label} submitted from dashboard (needs master triage & decision): "
		f"{clean_title} [{', '.join(meta_bits)}] — {desc_snip}"
	)
	post_num = None
	try:
		p_post = subprocess.run(
			[sys.executable, "-I", master_py, "post", "--from", "dashboard", inbox_text, *_post_project("t", tid)],
			cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=15,
		)
		if p_post.returncode == 0:
			m_post = re.search(r"posted #(\d+)", p_post.stdout or "")
			if m_post:
				post_num = int(m_post.group(1))
	except Exception:
		pass

	master_name = (lock or {}).get("name") or "(none)"
	msg = f"Added {tid_label}"
	if post_num is not None:
		msg += f" & sent to master inbox (#{post_num} -> {master_name})."
	else:
		msg += f" for master {master_name}."
	if warnings:
		msg += " Warning: " + "; ".join(warnings)
	return True, {
		"ok": True,
		"task_id": tid,
		"warnings": warnings,
		"inbox_post": post_num,
		"master": master_name,
		"provider_override": clean_prov,
		"model_override": clean_model,
		"only_provider": clean_only,
		"message": msg,
	}


def _task_model_overrides_path():
	"""Path of task-overrides.json (provider and model chosen per task)."""
	return os.path.join(M.STATE, "task-overrides.json")


def _load_task_model_overrides():
	"""Load the per-task provider/model overrides; an empty dict when missing or unreadable."""
	try:
		with open(_task_model_overrides_path(), encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else {}
	except Exception:
		return {}


def _save_task_model_override(tid, provider="", model=""):
	"""Store the provider and model chosen for task `tid` in the model-override file; both empty removes the override."""
	path = _task_model_overrides_path()
	os.makedirs(os.path.dirname(path), exist_ok=True)

	def update(data):
		"""Set or drop the override of the task in the locked state."""
		if provider or model:
			data[str(tid)] = {
				"provider": str(provider or "").strip().lower(),
				"model": str(model or "").strip(),
				"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
			}
		else:
			data.pop(str(tid), None)
	P.locked_json_update(path, update, hook=False)


def _task_priority_overrides_path():
	"""Path of task-priorities.json (importance chosen per task)."""
	return os.path.join(M.STATE, "task-priorities.json")


def _load_task_priority_overrides():
	"""Load the per-task priority overrides; an empty dict when missing or unreadable."""
	try:
		with open(_task_priority_overrides_path(), encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else {}
	except Exception:
		return {}


def _save_task_priority_override(tid, imp):
	"""Store the importance `imp` chosen for task `tid` in task-priorities.json (written through a temp file and replaced)."""
	path = _task_priority_overrides_path()
	os.makedirs(os.path.dirname(path), exist_ok=True)
	P.locked_json_update(path, lambda data: data.__setitem__(str(tid), imp), hook=False)


def _lookup_open_task(tid):
	"""Return open task dict for numeric tid (or None if not open/not found)."""
	try:
		n = int(str(tid).lstrip("Tt"))
	except (TypeError, ValueError):
		return None, "invalid task id"
	if n <= 0:
		return None, "task id must be positive"
	_open_lines, details = _collect_tasks_detail()
	for t in details:
		if int(t.get("id") or 0) == n:
			return t, None
	return None, f"open task T{n} not found"


def _reset_task(tid):
	"""Use the guarded reopen command, which checks closed state and retains the original result."""
	if not re.fullmatch(r"[Tt]?[1-9][0-9]*", str(tid)):
		return False, "Invalid task id"
	n = str(tid).lstrip("Tt")
	env, _ = _master_env()
	cmd = [sys.executable, "-I", os.path.join(KIT_DIR, "master.py")]
	try:
		result = subprocess.run(cmd + ["t-reopen", n, "--note", "Reset from dashboard"],
		                       cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20)
		if result.returncode:
			return False, (result.stderr or result.stdout or "Reset failed").strip()
		# Older project-owned progress plugins lack the reopen handler.
		if TP is not None and _load_task_progress_db()[0].get(int(n), {}).get("state") == "done":
			result = subprocess.run(cmd + ["t-est", n, "--state", "idle", "--pct", "0", "--by", "dashboard", "--note", "Reopened"],
			                       cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20)
			if result.returncode:
				return False, f"T{n} reopened but progress could not be refreshed"
	except (OSError, ValueError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not reset task: {ex}"
	return True, f"T{n} reopened."


def _block_task_on_question(tid, qid=None, title=None, text=None):
	"""Run the ledger's t-block with the claimed master session, including q-add for a new question."""
	env, _ = _master_env()
	script = (
		"import json, sys\n"
		"sys.path.insert(0, sys.argv[1])\n"
		"import master\n"
		"n, qid, title, text = json.load(sys.stdin)\n"
		"master._submod('ledger').t_block(n, 'Q%d' % qid if qid else None, "
		"question=(title, text) if qid is None else None, require_question=qid)\n"
	)
	try:
		proc = subprocess.run([sys.executable, "-I", "-c", script, KIT_DIR], input=json.dumps([tid, qid, title, text]),
		                      cwd=M.PROJECT, env=env, capture_output=True, timeout=20, **PC.text_kwargs())
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not block task: {ex}"
	return proc.returncode == 0, (proc.stderr if proc.returncode and proc.stderr else proc.stdout).strip()


def _post_project(kind, n):
	"""Pass the current ledger owner to dashboard-generated inbox notices."""
	if not M.PROJECTS:
		return []
	key = M._submod("ledger").project_ids(M.ledger_events(False)).get((kind, str(n)), "home")
	return ["--project", key]


def _pause_task(tid, resume=False):
	"""Pause (or resume) open task T<tid> through the guarded master CLI and return (ok, message)."""
	if not re.fullmatch(r"[Tt]?[1-9][0-9]*", str(tid)):
		return False, "Invalid task id"
	n = str(tid).lstrip("Tt")
	env, _ = _master_env()
	cmd = [sys.executable, "-I", os.path.join(KIT_DIR, "master.py"), "t-resume" if resume else "t-pause", n]
	if not resume:
		cmd.append("Paused from dashboard")
	try:
		result = subprocess.run(cmd, cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20)
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not {'resume' if resume else 'pause'} task: {ex}"
	if result.returncode:
		return False, (result.stderr or result.stdout or "Failed").strip()
	done = "resumed" if resume else "paused"
	try:
		subprocess.run(cmd[:3] + ["post", "--from", "dashboard", *_post_project("t", n), f"Task T{n} {done} from dashboard" + ("." if resume else ": stop work on it.")],
		               cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=15)
	except (OSError, subprocess.TimeoutExpired):
		pass
	return True, f"T{n} {done}."


def _edit_task(tid, title, description, changes=None):
	"""Recheck eligibility server-side and submit through the normal guarded master CLI."""
	task, err = _lookup_open_task(tid)
	if err or not task.get("editable"):
		return False, err or "Only tasks that have never started can be edited"
	changes = changes or {}
	if changes.get("version", task["edit_version"]) != task["edit_version"]:
		return False, "Task changed while editing. Refresh and try again."
	if not isinstance(title, str) or not isinstance(description, str) or not title.strip() or len(title) > 200 or len(description) > 4000:
		return False, "Enter a title of up to 200 characters and a description of up to 4000 characters"
	n = task["id"]
	fields = ["--title", title, "--text", description.strip() or title]
	if "after" in changes and changes["after"] != task.get("after", ""):
		after = changes["after"]
		if not isinstance(after, str) or len(after) > 4000:
			return False, "Dependencies must be a list such as T271, version 11.5.0"
		fields += ["--after", after.strip() or "none"]
	if changes.get("category"):
		if changes["category"] not in M._submod("ledger").T_CATEGORIES:
			return False, "Invalid task category"
		fields += ["--category", changes["category"]]
	if "project" in changes:
		try:
			fields += ["--project", M._submod("ledger").task_project(changes["project"])]
		except ValueError as ex:
			return False, str(ex)
	progress = []
	if "importance" in changes:
		if changes["importance"] not in ("low", "medium", "high", "critical"):
			return False, "Invalid priority"
		progress += ["--importance", changes["importance"]]
	if "est" in changes:
		est = str(changes["est"]).strip()
		try:
			if TP is None or len(est) > 30 or not est or TP.parse_duration(est) > 2**63 - 1:
				return False, "Enter an estimate such as 30m or 2h"
		except (ValueError, OverflowError):
			return False, "Invalid estimate"
		progress += ["--est", est]
	override = None
	provider = changes.get("provider", task["override_provider"])
	model = changes.get("model", task["override_model"])
	if (provider, model) != (task["override_provider"], task["override_model"]):
		try:
			override = _validated_task_override(provider, model)
		except ValueError as ex:
			return False, str(ex)
	if "only_provider" in changes and str(changes["only_provider"] or "").strip().lower() != task.get("only_provider", ""):
		try:
			fields += ["--only-provider", _validated_only_provider(changes["only_provider"], override[0] if override is not None else provider) or "none"]
		except ValueError as ex:
			return False, str(ex)
	elif task.get("only_provider") and override is not None:
		try:
			_validated_only_provider(task["only_provider"], override[0])
		except ValueError as ex:
			return False, str(ex)
	env, _ = _master_env()
	cmd = [sys.executable, "-I", os.path.join(KIT_DIR, "master.py")]
	try:
		result = subprocess.run(cmd + ["t-set", str(n)] + fields,
		                       cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20)
	except (OSError, ValueError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not edit task: {ex}"
	if result.returncode:
		return False, (result.stderr or result.stdout or "Edit failed").strip()
	try:
		if progress and TP is not None:
			# Never set state or progress when editing a pending task.
			result = subprocess.run(cmd + ["t-est", str(n), "--by", "dashboard"] + progress,
			                        cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20)
			if result.returncode:
				return False, "Task text saved, but priority or estimate update failed. Refresh to retry."
		elif progress:
			_save_task_priority_override(n, changes["importance"])
		if override is not None:
			_save_task_model_override(n, *override)
	except (OSError, ValueError, subprocess.TimeoutExpired) as ex:
		return False, f"Task text saved, but settings update failed: {ex}"
	return True, f"T{n} updated."


def _prioritize_task(tid):
	"""Bump open task T<tid> importance +1 (low -> medium -> high -> critical) and notify master inbox."""
	task, err = _lookup_open_task(tid)
	if err:
		return False, {"error": err}
	n = int(task["id"])
	title = task.get("title") or f"T{n}"
	cur = str(task.get("importance") or "medium").strip().lower()
	ladder = ["low", "medium", "high", "critical"]
	if cur not in ladder:
		cur = "medium"
	idx = ladder.index(cur)
	if idx >= len(ladder) - 1:
		return True, {
			"ok": True,
			"task_id": n,
			"prev_importance": "critical",
			"importance": "critical",
			"already_max": True,
			"message": f"T{n} is already CRITICAL (max priority).",
		}
	nxt = ladder[idx + 1]
	env, lock = _master_env()
	master_py = os.path.join(KIT_DIR, "master.py")
	if TP is not None:
		try:
			proc = subprocess.run(
				[
					sys.executable, "-I", master_py, "t-est", str(n),
					"--importance", nxt,
					"--by", "dashboard",
					"--note", f"Prioritized from dashboard ({cur} -> {nxt})",
				],
				cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20,
			)
		except Exception as ex:
			return False, {"error": f"failed to prioritize task: {ex}"}
		if proc.returncode != 0:
			return False, {"error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()}
	else:
		try:
			_save_task_priority_override(n, nxt)
		except Exception as ex:
			return False, {"error": f"failed to save priority: {ex}"}

	post_num = None
	try:
		p_post = subprocess.run(
			[
				sys.executable, "-I", master_py, "post", "--from", "dashboard", *_post_project("t", n),
				f"Task T{n} prioritized from dashboard: {cur.upper()} -> {nxt.upper()} ({title}).",
			],
			cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=15,
		)
		if p_post.returncode == 0:
			m_post = re.search(r"posted #(\d+)", p_post.stdout or "")
			if m_post:
				post_num = int(m_post.group(1))
	except Exception:
		pass
	return True, {
		"ok": True,
		"task_id": n,
		"prev_importance": cur,
		"importance": nxt,
		"already_max": False,
		"inbox_post": post_num,
		"master": (lock or {}).get("name") or "(none)",
		"message": f"T{n} priority bumped: {cur.upper()} -> {nxt.upper()}.",
	}


def _start_task(tid):
	"""Start open task T<tid> immediately: mark in_progress, update ledger status, and trigger master."""
	task, err = _lookup_open_task(tid)
	if err:
		return False, {"error": err}
	n = int(task["id"])
	if task.get("waits_for"):
		return False, {"error": f"T{n} is BLOCKED: {task['waits_for']}"}
	if task.get("only_provider_blocked"):
		return False, {"error": f"T{n} is BLOCKED: only provider {task['only_provider']} may run it and {task['only_provider_blocked']}"}
	title = task.get("title") or f"T{n}"
	imp = str(task.get("importance") or "medium").strip().lower()
	env, lock = _master_env()
	master_py = os.path.join(KIT_DIR, "master.py")
	warnings = []	# steps that failed without stopping the start

	if TP is not None:
		try:
			proc = subprocess.run(
				[
					sys.executable, "-I", master_py, "t-est", str(n),
					"--state", "in_progress",
					"--by", "dashboard",
					"--note", "Started from dashboard",
				],
				cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20,
			)
		except Exception as ex:
			return False, {"error": f"failed to start task: {ex}"}
		if proc.returncode != 0:
			return False, {"error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()}

	try:
		p_st = subprocess.run(
			[sys.executable, "-I", master_py, "t-status", str(n), "doing: started from dashboard"],
			cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20,
		)
		if p_st.returncode != 0 and TP is None:
			return False, {"error": (p_st.stderr or p_st.stdout or f"exit {p_st.returncode}").strip()}
		if p_st.returncode != 0:
			warnings.append("ledger status not updated: " + (p_st.stderr or p_st.stdout or f"exit {p_st.returncode}").strip())
	except Exception as ex:
		if TP is None:
			return False, {"error": f"failed to update task status: {ex}"}
		warnings.append(f"ledger status not updated: {ex}")

	ov_bits = []
	if task.get("override_provider"):
		ov_bits.append(f"provider_override={task['override_provider']}")
	if task.get("override_model"):
		ov_bits.append(f"model_override={task['override_model']}")
	if task.get("only_provider"):
		ov_bits.append(f"only_provider={task['only_provider']}" + (
			"" if (lock or {}).get("provider") == task["only_provider"] else
			f" (the master runs {(lock or {}).get('provider') or 'another provider'}: delegate with `master.py brief JOB --provider {task['only_provider']} --task {n}`)"))
	meta_str = ", ".join([f"priority={imp}"] + ov_bits)
	inbox_text = (
		f"START TASK T{n} NOW (triggered from dashboard): {title} "
		f"[{meta_str}] — marked in_progress; master please begin execution immediately."
	)
	post_num = None
	try:
		p_post = subprocess.run(
			[sys.executable, "-I", master_py, "post", "--from", "dashboard", inbox_text, *_post_project("t", tid)],
			cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=15,
		)
		if p_post.returncode == 0:
			m_post = re.search(r"posted #(\d+)", p_post.stdout or "")
			if m_post:
				post_num = int(m_post.group(1))
	except Exception:
		pass

	# Also queue it as an immediate nudge for the master's session (a no-op for hosts without queued nudges)
	try:
		sid = (lock or {}).get("session_id")
		for prov in P.iter_providers() if sid else ():
			prov.queue_nudge(M.STATE, sid, f"DASHBOARD TRIGGER: {inbox_text}")
	except Exception:
		pass

	master_name = (lock or {}).get("name") or "(none)"
	msg = f"Started T{n} (in_progress)"
	if post_num is not None:
		msg += f" & triggered master {master_name} (#{post_num})."
	else:
		msg += f" for master {master_name}."
	if warnings:
		msg += " Warning: " + "; ".join(warnings)
	return True, {
		"ok": True,
		"task_id": n,
		"state": "in_progress",
		"inbox_post": post_num,
		"master": master_name,
		"message": msg,
		"warnings": warnings,
	}


def _close_task(tid, outcome="done", result=""):
	"""Close open task T<tid> via master.py t-done and notify master inbox."""
	try:
		n = int(str(tid).lstrip("Tt"))
	except (TypeError, ValueError):
		return False, "invalid task id"
	if n <= 0:
		return False, "task id must be positive"
	clean_out = str(outcome or "done").strip().lower()
	if clean_out not in ("done", "failed", "superseded", "cancelled", "duplicate"):
		return False, "invalid outcome"
	clean_res = re.sub(r"\s+", " ", str(result or "")).strip()
	if len(clean_res) > 4000:
		return False, "result exceeds 4000 chars"
	if not clean_res:
		clean_res = f"Closed from dashboard ({clean_out})"
	env, _lock = _master_env()
	master_py = os.path.join(KIT_DIR, "master.py")
	try:
		proc = subprocess.run(
			[sys.executable, "-I", master_py, "t-done", str(n), "--outcome", clean_out, "--", clean_res],	# 10.8.1: "--": result may start with "-"
			cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=20,
		)
	except Exception as ex:
		return False, f"failed to close task: {ex}"
	if proc.returncode != 0:
		return False, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
	try:
		subprocess.run(
			[sys.executable, "-I", master_py, "post", "--from", "dashboard", *_post_project("t", n), f"Task T{n} closed from dashboard ({clean_out}): {clean_res[:200]}"],
			cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=15,
		)
	except Exception:
		pass
	return True, f"T{n} closed ({clean_out})."


def _close_question(qid, reason="", revision=None):
	"""Close open question Q<qid> via master.py q-answer and notify master inbox."""
	clean_reason = re.sub(r"\s+", " ", str(reason or "")).strip() or "Closed from dashboard"
	ok, msg = _answer_question(qid, clean_reason, revision, close=True)
	if not ok:
		return False, msg
	try:
		n = int(str(qid).lstrip("Qq"))
		env, _lock = _master_env()
		subprocess.run(
			[sys.executable, "-I", os.path.join(KIT_DIR, "master.py"), "post", "--from", "dashboard", *_post_project("q", n), f"Question Q{n} closed from dashboard: {clean_reason[:200]}"],
			cwd=M.PROJECT, env=env, capture_output=True, **PC.text_kwargs(), timeout=15,
		)
	except Exception:
		pass
	return True, f"Q{str(qid).lstrip('Qq')} closed."


_KIT_VERSION_CACHE = {}
_KIT_VERSION_LOCK = threading.Lock()
_UPGRADE_TITLE = "Upgrade local Session Master Kit"


_KIT_FETCH_ERROR = [None]


def _fetch_kit_version():
	"""Fetch only the fixed public version file. No redirects, account or project data."""
	import http.client
	from urllib.parse import urlsplit
	_KIT_FETCH_ERROR[0] = None
	conn = None
	try:
		conn = http.client.HTTPSConnection("raw.githubusercontent.com", timeout=4, context=PC.ssl_context())
		conn.request("GET", urlsplit(_view.REPOSITORY_URL).path + "/main/VERSION")
		response = conn.getresponse()
		if response.status == 200:
			raw = response.read(65)
			if len(raw) <= 64:
				return raw.decode("ascii").strip()
		_KIT_FETCH_ERROR[0] = f"HTTP {response.status}"
	except (OSError, UnicodeError, http.client.HTTPException) as ex:
		_KIT_FETCH_ERROR[0] = f"{type(ex).__name__}: {ex}"[:200]
	finally:
		if conn is not None:
			conn.close()
	return None


def _kit_update():
	"""Only the live dashboard requests metadata. Cache failures briefly and compare numeric versions."""
	def version(value):
		"""Parse `MAJOR.MINOR.PATCH` into a tuple of ints; None for any other text."""
		if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}", value):
			return tuple(map(int, value.split(".")))
	with _KIT_VERSION_LOCK:
		if time.monotonic() >= _KIT_VERSION_CACHE.get("expires", 0):
			latest = _fetch_kit_version()
			ttl = 3600 if version(latest) else 60
			_KIT_VERSION_CACHE.update(latest=latest, expires=time.monotonic() + ttl)
		latest = _KIT_VERSION_CACHE["latest"]
	installed = M.kit_version()
	current, target = version(installed), version(latest)
	available = bool(current and target and target > current)
	tid = None
	if available:
		_, pending, _ = M.t_load()
		tid = next((M.t_num(b) for b in pending if M.q_title(b) == _UPGRADE_TITLE), None)
	return {"installed": installed, "latest": latest if target else None, "available": available, "task_id": tid,
	        "error": None if target else _KIT_FETCH_ERROR[0] or "unparseable version"}


def _queue_kit_upgrade():
	"""Called under the dashboard write lock. Recheck version and pending work on every click."""
	info = _kit_update()
	if not info["available"]:
		return False, {"error": "No newer kit version is verified. Refresh the dashboard."}
	if info["task_id"]:
		return True, {"task_id": info["task_id"]}
	return _add_task(_UPGRADE_TITLE, f"Upgrade this project's local Session Master Kit from {info['installed']} to {info['latest']}. "
	                 "Preserve project settings, plugins and local changes. Verify the upgrade.", project=M._submod("ledger").task_project())


_AUTO_RESTART_SECONDS = 5
_VERSION_CHECK_SECONDS = 30


def _kit_signature():
	"""The path, size and modification time of the Python files under the kit folder."""
	sig = []
	for base, dirs, files in os.walk(KIT_DIR):
		dirs[:] = [d for d in dirs if d not in ("__pycache__", ".state")]
		for name in files:
			if name.endswith(".py"):
				path = os.path.join(base, name)
				try:
					st = os.stat(path)
				except OSError:
					continue
				sig.append((path, st.st_size, st.st_mtime_ns))
	return sorted(sig)


def _restart_error(ctx, target, reason):
	"""Show a failed automatic restart in the log and on the dashboard."""
	ctx["restart_error"] = "Dashboard restart for %s failed: %s" % (target, reason)
	print(ctx["restart_error"], file=sys.stderr, flush=True)


def _check_restart(command, sources=()):
	"""Compile the supplied sources without writing bytecode, then exercise startup on disk."""
	for path, _size, _mtime in sources:
		with open(path, "rb") as f:
			compile(f.read(), path, "exec")
	subprocess.run(command + ["--json"], stdout=subprocess.DEVNULL, timeout=60, check=True)


def _watch_kit_files(srv, ctx, attempted):
	"""Watch VERSION at most twice a minute and retain the existing watch for local source edits."""
	known, pending = _kit_signature(), None
	version_stamp = ctx["version_stamp"]
	latest = ctx.get("observed_version", ctx["kit_version"])
	pending_version = None
	restarting, shutting_down = ctx["restarting"], ctx["shutting_down"]
	now = time.monotonic()
	next_files, next_version = now + _AUTO_RESTART_SECONDS, now + _VERSION_CHECK_SECONDS
	while not restarting.is_set() and not shutting_down.wait(max(0, min(next_files, next_version) - time.monotonic())):
		if restarting.is_set():
			return
		now = time.monotonic()
		version = None
		installing = M.install_pending()
		if now >= next_version:
			next_version = now + _VERSION_CHECK_SECONDS
			version_stamp = _file_sig(*M.VERSION_PATHS)
			ctx["version_stamp"] = version_stamp
			latest = M.kit_version()
			ctx["observed_version"] = latest
			candidate = latest if not installing and latest not in (ctx["kit_version"], M.VERSION_FALLBACK) else None
			if candidate and candidate == pending_version and candidate not in attempted:
				version = candidate
			pending_version = candidate
		if installing:
			pending = pending_version = None
		if now >= next_files:
			next_files = now + _AUTO_RESTART_SECONDS
			cur = _kit_signature()
		else:
			cur = None
		if version is None:
			if cur is None:
				continue
			if installing or latest != ctx["kit_version"] or _file_sig(*M.VERSION_PATHS) != version_stamp or cur == known:
				pending = None
				continue
			if cur != pending:
				pending = cur
				continue
		else:
			cur = cur if cur is not None else _kit_signature()
		error = None
		try:
			_check_restart(ctx["command"], cur if version else ())
		except (OSError, SyntaxError, ValueError, subprocess.SubprocessError) as ex:
			error = str(ex)
		if M.install_pending() or _file_sig(*M.VERSION_PATHS) != version_stamp or _kit_signature() != cur:
			pending = pending_version = None
			continue
		if version:
			attempted.add(version)
		if error is not None:
			_restart_error(ctx, version or "changed kit files", error)
			known, pending = cur, None
			continue
		if not restarting.is_set() and not shutting_down.is_set():
			ctx["restart_version"] = version
			restarting.set()
			srv.shutdown()
		return


def _handle_server_error(srv, request, client_address):
	"""A closed browser tab is one short line, not a traceback; any other error keeps the full default report."""
	exc = sys.exc_info()[1]
	if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
		print(f"dashboard: client {client_address[0]} disconnected ({type(exc).__name__})", file=sys.stderr)
		return
	ThreadingHTTPServer.handle_error(srv, request, client_address)


DEFAULT_PORT = 8765
PORT_SEARCH_COUNT = 100


class _DashboardServer(ThreadingHTTPServer):
	"""ThreadingHTTPServer whose port bind is exclusive on every platform (Windows would otherwise let two servers share a port)."""
	allow_reuse_address = not PC.is_windows()

	def __init__(self, address, handler):
		"""Track requests independently of the daemon threads so restart can drain them with a deadline."""
		self._active = set()
		self._request_done = threading.Condition()
		self.ready = None
		super().__init__(address, handler)

	def server_bind(self):
		"""Bind exclusively (see platform_compat.exclusive_bind)."""
		PC.exclusive_bind(self.socket)
		super().server_bind()

	def process_request(self, request, address):
		"""Register an accepted request before starting its worker."""
		with self._request_done:
			self._active.add(request)
		try:
			super().process_request(request, address)
		except BaseException:
			self._finished(request)
			raise

	def process_request_thread(self, request, address):
		"""Release the request from the restart drain after the response or disconnect."""
		try:
			super().process_request_thread(request, address)
		finally:
			self._finished(request)

	def _finished(self, request):
		"""Wake a draining listener when a worker finishes."""
		with self._request_done:
			self._active.discard(request)
			self._request_done.notify_all()

	def drain(self, timeout=5):
		"""Give requests time to finish once the listener is closed, then release any remaining connections."""
		with self._request_done:
			self._request_done.wait_for(lambda: not self._active, timeout=timeout)
			for request in self._active:
				try:
					request.shutdown(socket.SHUT_RDWR)
				except OSError:
					pass
				request.close()

	def service_actions(self):
		"""Signal readiness once the replacement has entered the request loop."""
		if self.ready:
			path, version = self.ready
			PC.state_files().write_file(path, version, fsync=False)
			self.ready = None


def _start_port():
	"""First port of the search: $SESSION_MASTER_DASHBOARD_START_PORT (tests), else 8765."""
	try:
		return int(os.environ.get("SESSION_MASTER_DASHBOARD_START_PORT") or DEFAULT_PORT)
	except ValueError:
		return DEFAULT_PORT


def _last_port(path):
	"""Read the last bound port, ignoring missing, damaged and out-of-range values."""
	try:
		with open(path, "rb") as f:
			raw = f.read(17)
		if len(raw) <= 16 and raw.strip().isdigit():
			port = int(raw)
			if 1 <= port <= 65535:
				return port
	except OSError:
		pass
	return None


def _port_holder(port):
	"""Text " (held by the dashboard of project NAME)" when the answer on 127.0.0.1:PORT tells the project of a dashboard, else "". Waits at most 1 second."""
	import urllib.request
	try:
		with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v2/meta", timeout=1) as r:
			name = json.loads(r.read().decode("utf-8"))["data"]["project"]
		return f" (held by the dashboard of project {name})" if isinstance(name, str) and name else ""
	except (OSError, ValueError, KeyError, TypeError):
		return ""


def _bind_server(handler, port, remembered=None, restoring=False):
	"""Return a bound server. PORT None: try REMEMBERED, then search from the start port (at most 100 search candidates). A given PORT is
	retried for $SESSION_MASTER_DASHBOARD_BIND_WAIT seconds (default 3, the old process of a restart may still hold it), then the
	function prints one line on stderr and exits with code 1. RESTORING keeps retrying the previously bound port."""
	if port is None:
		first = _start_port()
		candidates = [remembered] if remembered is not None else []
		candidates.extend(p for p in range(first, first + PORT_SEARCH_COUNT) if p != remembered)
		for candidate in candidates:
			try:
				return _DashboardServer(("127.0.0.1", candidate), handler)
			except OSError:
				continue
		print(f"dashboard: no free port from {first} to {first + PORT_SEARCH_COUNT - 1}", file=sys.stderr)
		sys.exit(1)
	try:
		wait = float(os.environ.get("SESSION_MASTER_DASHBOARD_BIND_WAIT") or 3)
	except ValueError:
		wait = 3.0
	deadline = time.time() + wait
	while True:
		try:
			return _DashboardServer(("127.0.0.1", port), handler)
		except OSError as ex:
			if not restoring and time.time() >= deadline:
				print(f"dashboard: port {port} is already in use or cannot be bound ({ex}){_port_holder(port)}; give another --port or none to take the next free one", file=sys.stderr)
				sys.exit(1)
			time.sleep(0.2)


def running_dashboard():
	"""Return (port, pid) of a dashboard of this project that still runs (pid file, live pid that is dashboard.py, serves this project), else None."""
	import glob
	import urllib.request
	for path in sorted(glob.glob(os.path.join(glob.escape(KIT_DIR), ".state", "dashboard-*.pid"))):
		m = re.match(r"dashboard-(\d+)\.pid$", os.path.basename(path))
		try:
			with open(path, encoding="utf-8") as f:
				pid = int(f.read().strip())
			if not m or PC.pid_alive(pid) is False or "dashboard.py" not in (PC.command_line_of(pid) or ""):
				continue
			port = int(m.group(1))
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v2/meta", timeout=3) as r:
				if json.loads(r.read().decode("utf-8"))["data"]["project_key"] == PC.folder_key(M.PROJECT):
					return port, pid
		except (OSError, ValueError, KeyError, TypeError):
			continue
	return None


def serve(port=None, args=()):
	"""Run the dashboard HTTP server until shut down or restarted; PORT None tries the last port before searching from 8765.

	Serves the page at `/v2/dashboard` (`/` and `/v2` redirect there) and the REST API `/api/v2`, plus `/api/server-id` and the favicon; requests with a foreign Host header are refused.
	"""
	server_id = os.urandom(16).hex()
	restarting = threading.Event()
	shutting_down = threading.Event()
	write_lock = threading.Lock()
	command = [sys.executable, "-I", os.path.abspath(__file__)]
	ready_file = PC.replacement_ready_file()
	if ready_file and M.install_pending():
		sys.exit("dashboard: installation resumed before the replacement could start")
	version_stamp, kit_version = _file_sig(*M.VERSION_PATHS), M.kit_version()
	api_v2 = _load("dashboard_api_v2")	# the page + /api/v2 REST API (DASHBOARD-API.md)
	api_v2.bind(globals())
	v2_ctx = {"server_id": server_id, "kit_version": kit_version, "version_stamp": version_stamp, "command": command, "write_lock": write_lock,
	          "restarting": restarting, "shutting_down": shutting_down}

	class Handler(BaseHTTPRequestHandler):
		"""Request handler of the dashboard: the page, the REST API and the favicon."""

		def log_message(self, fmt, *args):
			"""Silence the per-request access log."""
			pass

		def _send_json(self, code, payload):
			"""Send PAYLOAD as compact JSON with the status CODE."""
			body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
			self.send_response(code)
			self.send_header("Content-Type", "application/json; charset=utf-8")
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def _host_ok(self):
			# F2: refuse DNS-rebinding Host headers
			"""Return True when the Host header names this server; otherwise answer 403 (DNS-rebinding guard)."""
			port_ = self.server.server_port
			if self.headers.get("Host") in (f"127.0.0.1:{port_}", f"localhost:{port_}"):
				return True
			self._send_json(403, {"ok": False, "error": "unexpected Host header"})
			return False

		def do_GET(self):
			"""Answer GET requests: the v2 page and API, the server id and the favicon."""
			if not self._host_ok():
				return
			if api_v2.owns(self.path):
				api_v2.handle(self, "GET", v2_ctx)
				return
			if self.path == "/api/server-id":
				self._send_json(200, {"server_id": server_id})
				return
			if self.path in ("/favicon.ico", "/favicon.png", "/favicon.svg"):
				body, mime, _uri = _load_favicon()
				self.send_response(200)
				self.send_header("Content-Type", mime)
				self.send_header("Cache-Control", "public, max-age=86400")
				self.send_header("Content-Length", str(len(body)))
				self.end_headers()
				self.wfile.write(body)
				return
			self._send_json(404, {"ok": False, "error": "not found"})

		def _v2_write(self, method):
			"""PUT, PATCH and DELETE exist only in API v2 (dashboard_api_v2 answers 404 for any other path)."""
			if self._host_ok():
				api_v2.handle(self, method, v2_ctx)

		def do_PUT(self):
			"""API v2 PUT."""
			self._v2_write("PUT")

		def do_PATCH(self):
			"""API v2 PATCH."""
			self._v2_write("PATCH")

		def do_DELETE(self):
			"""API v2 DELETE."""
			self._v2_write("DELETE")

		def do_POST(self):
			"""API v2 POST."""
			if not self._host_ok():
				return
			if api_v2.owns(self.path):
				api_v2.handle(self, "POST", v2_ctx)
				return
			self._send_json(404, {"ok": False, "error": "not found"})

	port_path = os.path.join(M.STATE, "dashboard-port")
	attempted = set()
	restoring = False
	while True:
		srv = _bind_server(Handler, port, _last_port(port_path) if port is None else None, restoring=restoring)
		port = srv.server_port
		try:
			PC.state_files().write_file(port_path, str(port) + "\n")
		except OSError:
			pass
		srv.handle_error = lambda request, client_address: _handle_server_error(srv, request, client_address)
		print(f"session-master dashboard listening on http://127.0.0.1:{port}{api_v2.PAGE_PATH}  (REST API: /api/v2; Ctrl-C to stop)", flush=True)
		pidfile = os.path.join(KIT_DIR, ".state", f"dashboard-{port}.pid")
		try:
			os.makedirs(os.path.dirname(pidfile), exist_ok=True)
			with open(pidfile, "w", encoding="utf-8") as pf:
				pf.write(str(os.getpid()))
		except OSError:
			pass
		if ready_file:
			srv.ready = (ready_file, v2_ctx["kit_version"])
			ready_file = None
		if M.CONFIG.get("dashboard_auto_restart", True) and os.environ.get("SESSION_MASTER_DASHBOARD_AUTO_RESTART") != "0":
			threading.Thread(target=_watch_kit_files, args=(srv, v2_ctx, attempted), daemon=True).start()
		try:
			srv.serve_forever()
		except KeyboardInterrupt:
			shutting_down.set()
		finally:
			srv.server_close()
			srv.drain()
			try:
				with open(pidfile, encoding="utf-8") as pf:
					owner = pf.read().strip()
				if owner == str(os.getpid()):
					os.remove(pidfile)
			except OSError:
				pass
		if not restarting.is_set() or shutting_down.is_set():
			return
		argv = command + list(args)
		if "--port" in args:
			argv[len(command) + args.index("--port") + 1] = str(port)
		else:
			argv += ["--port", str(port)]
		automatic = "restart_version" in v2_ctx
		version = v2_ctx.pop("restart_version", None)
		if M.install_pending() or (automatic and _file_sig(*M.VERSION_PATHS) != v2_ctx["version_stamp"]):
			attempted.discard(version)
			restarting.clear()
			restoring = True
			continue
		print("dashboard: restarting on port %s%s" % (port, " for kit " + version if version else ""), file=sys.stderr, flush=True)
		if not version:
			PC.exec_replace(argv)
			return
		try:
			PC.start_replacement(argv, M.STATE, version)
			return
		except OSError as ex:
			_restart_error(v2_ctx, version, str(ex))
			restarting.clear()
			restoring = True


def main(argv=None):
	"""Command line entry point: `--json`, `--self-test` or serve on `--port` (default: last port, then search from 8765)."""
	a = list(sys.argv[1:] if argv is None else argv)
	if "--help" in a or "-h" in a:
		print("Session Master Kit " + M.kit_version())
		print(__doc__.strip())
		return 0
	if "--self-test" in a:
		result = _provider_self_test(_read_general_settings(), M._jsonl(os.path.join(M.STATE, "session-stats.jsonl")), force=True)
		if result.get("error"):
			print("self-test failed: " + result["error"])
			return 2
		for line in PST.lines(result):
			print(line)
		return 1 if any(p["status"] == "GAP" for p in result["providers"]) else 0
	if "--json" in a or "--once" in a:	# --once: the startup check a server of kit 10.10.0 or older runs on this file before it restarts
		print(json.dumps(collect_snapshot(), indent=2))
		return 0
	port = None
	if "--port" in a:
		i = a.index("--port")
		port = int(a[i + 1])
	else:
		running = running_dashboard()
		if running:
			print(f"dashboard already running (pid {running[1]}): http://127.0.0.1:{running[0]}/v2/dashboard")
			return 0
	serve(port, a)
	return 0


if __name__ == "__main__":
	sys.exit(main())
