#!/usr/bin/env python3
"""Zero-dependency local usage & orchestration dashboard for session-master-kit (10.5.0).

Usage:
  python3 -I session-master-kit/dashboard.py [--port 8765]          # run live HTTP dashboard (auto-refresh 5s)
  python3 -I session-master-kit/dashboard.py --once [--html FILE]   # generate standalone HTML snapshot
  python3 -I session-master-kit/dashboard.py --json                 # print live JSON snapshot to stdout
  python3 -I session-master-kit/dashboard.py --self-test            # provider self-test: one line per provider in use, exit 1 on a gap
"""
import hashlib
import html
import importlib.util
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KIT_DIR = os.path.dirname(os.path.abspath(__file__))


def _load(name):
	"""Load the kit module NAME from this folder under a private name, without writing bytecode."""
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = importlib.util.spec_from_file_location("smk_" + name, os.path.join(KIT_DIR, name + ".py"))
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
		spec = importlib.util.spec_from_file_location("smk_plugin_task_progress", path)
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

_PROVIDER_LABELS = {
	pid: (P.PROVIDER_METADATA.get(pid, {}).get("label") or pid)
	for pid in P.PROVIDERS
}


def _detect_provider_available(prov):
	"""Best-effort local availability check for a provider CLI/runtime."""
	if hasattr(P, "detect_provider_available"):
		return bool(P.detect_provider_available(prov))
	return False


def _general_settings_path():
	"""Path of general-settings.json in the state folder."""
	return os.path.join(M.STATE, "general-settings.json")


_DEFAULT_PROVIDER_RULES = {
	"claude": {
		"complexity": "very_high",
		"instructions": "Deep refactoring, architecture changes, complex debugging, and careful code edits.",
	},
	"gemini": {
		"complexity": "very_high",
		"instructions": "Large-context codebase/doc research, visual/image work, web lookups, and synthesis.",
	},
	"gpt": {
		"complexity": "high",
		"instructions": "Focused backend coding, algorithm & unit test implementation, build fixes, and code review.",
	},
	"ollama": {
		"complexity": "very_low",
		"instructions": "Zero-cost local model ($0) for boilerplate, quick code/doc lookups, summaries, and offline checks.",
	},
	"cursor": {
		"complexity": "medium",
		"instructions": "Interactive multi-file code edits and scoped refactoring.",
	},
	"windsurf": {
		"complexity": "medium",
		"instructions": "Scoped code edits and codebase navigation.",
	},
	"cline": {
		"complexity": "medium",
		"instructions": "Autonomous edit-and-test coding loops.",
	},
	"opencode": {
		"complexity": "medium",
		"instructions": "Terminal-first code editing and test execution.",
	},
	"aider": {
		"complexity": "medium",
		"instructions": "Git-scoped code edits and test fixes.",
	},
	"copilot": {
		"complexity": "medium",
		"instructions": "Quick code completions, repo search, and doc lookups.",
	},
	"kiro": {
		"complexity": "medium",
		"instructions": "Spec-driven implementation and verification.",
	},
}
_COMPLEXITY_LEVELS = (("very_low", "Very Low"), ("low", "Low"), ("medium", "Medium"), ("high", "High"), ("very_high", "Very High"))
_COMPLEXITY_LABELS = dict(_COMPLEXITY_LEVELS)
_MAX_INSTRUCTIONS_LEN = 2000


def _context_rule(rule):
	"""Retain only explicitly set per-provider limits, leaving project defaults dynamic."""
	out = {}
	for key in ("master_context", "agent_context"):
		if key in rule:
			if type(rule[key]) is not int or rule[key] <= 0:
				raise ValueError("Context limits must be positive whole token counts")
			out[key] = rule[key]
	if "task_loop_enabled" in rule:
		if not isinstance(rule["task_loop_enabled"], bool):
			raise ValueError("Task loop must be enabled or disabled")
		out["task_loop_enabled"] = rule["task_loop_enabled"]
	return out


def _normalize_provider_rules(raw_rules):
	"""Ignore legacy task filters while preserving instructions and complexity."""
	if not isinstance(raw_rules, dict):
		return {}
	out = {}
	for k, v in raw_rules.items():
		pid = str(k or "").strip().lower()
		if pid not in P.PROVIDERS or not isinstance(v, dict):
			continue
		instr = str(v.get("instructions") or "").strip()[:_MAX_INSTRUCTIONS_LEN]
		complexity_raw = str(v.get("complexity") or "").strip().lower().replace("-", "_").replace(" ", "_")
		complexity = complexity_raw if complexity_raw in _COMPLEXITY_LABELS else ""
		try:
			ctx = _context_rule(v)
		except ValueError:
			ctx = {}
		if instr or complexity or ctx:
			out[pid] = {"instructions": instr, "complexity": complexity, **ctx}
	return out


def _read_general_settings(master_provider=None):
	"""Load project general settings (allowed session providers, per-provider task rules & instructions)."""
	lock = M.read_lock() or {}
	mp = (master_provider or lock.get("provider") or P.env_provider_hint() or "claude").strip().lower()
	if mp not in P.PROVIDERS:
		mp = "claude"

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
	quotas = PQ.probe_all_providers(state_dir=M.STATE, config=M.CONFIG, general_settings=raw) if PQ is not None else {}
	thresholds = (
		PQ.resolve_thresholds(config=M.CONFIG, general_settings=raw)
		if PQ is not None else {"warn_below_pct": 20.0, "block_below_pct": 5.0, "skip_exhausted": True}
	)
	quota_warnings = []
	catalog = []
	local_provs = set(getattr(P, "LOCAL_PROVIDERS", ("ollama",)))
	ollama_status, ollama_installed = P.probe_ollama_models() if hasattr(P, "probe_ollama_models") else ("unavailable", [])
	try:	# 10.8.1: one quality summary per snapshot (was re-read once per provider inside the loop)
		quality_by_provider = (MQ.summarize_by_provider_and_model(M.PROJECT, M.CONFIG).get("by_provider") or {}) if MQ else {}
	except Exception:
		quality_by_provider = {}
	for pid in P.PROVIDERS:
		tiers = cfg_tiers.get(pid) if isinstance(cfg_tiers.get(pid), dict) else P.DEFAULT_MODEL_TIERS.get(pid, {})
		is_local = pid in local_provs
		installed_models = []
		if is_local:
			installed_models = list(ollama_installed)
			models = installed_models
			model_discovery = ollama_status
		elif pid == "gpt":
			visible = PQ.probe_codex_models() if hasattr(PQ, "probe_codex_models") else None
			models = visible if isinstance(visible, list) else []
			model_discovery = "available" if models else ("empty" if visible == [] else "unavailable")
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
		if pid in effective and q.get("status") in ("exhausted", "low"):
			pct_s = f"{q['remaining_pct']:.0f}%" if q.get("remaining_pct") is not None else "?"
			win_s = f" {q['window']}" if q.get("window") else ""
			lbl = _PROVIDER_LABELS.get(pid, pid)
			if q.get("status") == "exhausted" and thresholds.get("skip_exhausted", True):
				quota_warnings.append(f"Auto-skip {lbl} ({pct_s}{win_s} left <= {thresholds['block_below_pct']:.0f}%)")
			else:
				quota_warnings.append(f"Low quota: {lbl} ({pct_s}{win_s} left)")
		if pid in effective and is_local and not avail_models:
			lbl = _PROVIDER_LABELS.get(pid, pid)
			quota_warnings.append(f"No local models installed for {lbl}" if model_discovery == "empty" else f"Model probe unavailable for {lbl}")
		prule = merged_rules.get(pid) or {}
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
			"selected_model": P.opencode_selected_model() if pid == "opencode" else "",
			"is_master": pid == mp,
			"enabled": pid in effective,
			"quota": q,
			"model_tiers": tiers,
			"instructions": str(prule.get("instructions") or ""),
			"complexity": str(prule.get("complexity") or ""),
			**P.context_limits(pid, M.CONFIG, raw),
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
		"model_tiers": cfg_tiers,
		"default_provider_rules": _DEFAULT_PROVIDER_RULES,
		"complexity_levels": [{"id": key, "label": label} for key, label in _COMPLEXITY_LEVELS],
		"delegation_instructions": delegation_instructions,
		"quota_thresholds": thresholds,
		"quota_warnings": quota_warnings,
		"updated_at": str(raw.get("updated_at") or ""),
		"providers_catalog": catalog,
	}


def _save_general_settings(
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
	mp = (lock.get("provider") or P.env_provider_hint() or "claude").strip().lower()
	if mp not in P.PROVIDERS:
		mp = "claude"

	existing = {}
	try:
		with open(_general_settings_path(), encoding="utf-8") as f:
			d = json.load(f)
		if isinstance(d, dict):
			existing = d
	except Exception:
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
		for pid, changes in model_tiers.items():
			if pid not in P.PROVIDERS or not isinstance(changes, dict):
				return False, {"error": "Invalid provider or tier mapping"}
			values = dict(saved_tiers[pid]) if isinstance(saved_tiers.get(pid), dict) else {}
			for tier, model in changes.items():
				if tier not in (P.DEFAULT_MODEL_TIERS.get(pid) or {}) or not isinstance(model, str) or not re.fullmatch(r"[\w./:@+_-]{1,120}", model.strip()):
					return False, {"error": f"Invalid model ID for {pid} {tier}"}
				# Inherit defaults after reset, including later project configuration changes.
				if model.strip() == defaults[pid][tier]:
					values.pop(tier, None)
				else:
					values[tier] = model.strip()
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
					complexity = ""
				elif isinstance(raw_complexity, str):
					complexity_key = raw_complexity.strip().lower().replace("-", "_").replace(" ", "_")
					if complexity_key and complexity_key not in _COMPLEXITY_LABELS:
						return False, {"error": f"unknown complexity: {raw_complexity.strip()}"}
					complexity = complexity_key
				else:
					return False, {"error": f"provider_rules.{pid}.complexity must be a string"}
			else:
				complexity = str(prev_rule.get("complexity") or "")
			cur_rules[pid] = dict(prev_rule, instructions=instr, complexity=complexity, **ctx)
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
			fields[cur_key] = fields[cur_key] + "\n" + (line[2:] if cur_key == "Task" and line.startswith("  ") else line.strip())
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
				"FROM task_progress_history ORDER BY id DESC LIMIT 200"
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
	"""Provider id of a model name (shared inference in providers.py); '' when unknown."""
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
		prem = P.premium_tier(name, provs[0] if provs else "claude", tiers)
		if prem:
			return prem
	except Exception:
		pass
	if any(k in name for k in ("haiku", "nano", "lite", "mini", "small", "flash", "7b")):
		return "light"
	if any(k in name for k in ("sonnet", "mid")):
		return "mid"
	return ""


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
		if len(sid) >= 8 and not sid.startswith("rollout-"):	# Codex ids share the prefix "rollout-": no 8-char alias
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
		if len(s) >= 8 and not s.startswith("rollout-") and s[:8] in sess_by_key:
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
		})
		etype = ev.get("event")
		if etype == "done":
			st["done_ev"] = ev
		elif etype == "reopen":
			st["done_ev"] = None
		elif etype == "tokens":
			tok = int(ev.get("tokens") or 0)
			sec = int(ev.get("seconds") or 0)
			st["tokens"] += tok
			st["seconds"] += sec
			mk = str(ev.get("model_id") or ev.get("model") or "").strip()
			if mk and tok > 0:
				st["models"][mk] = st["models"].get(mk, 0) + tok
			elif mk and mk not in st["models"]:
				st["models"][mk] = 0
			ag = str(ev.get("agent") or "").strip()
			if ag and ag not in st["agents"]:
				st["agents"].append(ag)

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

		if st["tokens"] > 0:
			tokens_total = st["tokens"]
			tokens_source = "ledger"
			if tokens_models:
				tokens_est_usd = round(
					sum(
						float(P.estimate_usd({"model": m, "input": tok, "cache_read": 0, "cache_creation": 0, "output": 0}, pricing) or 0.0)
						for m, tok in tokens_models.items() if tok > 0
					),
					4,
				)
			elif completed_model:
				tokens_est_usd = round(
					float(P.estimate_usd({"model": completed_model, "input": tokens_total, "cache_read": 0, "cache_creation": 0, "output": 0}, pricing) or 0.0),
					4,
				)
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


def _collect_tasks_detail(task_usage=None):
	"""Merge open tasks from ledger/open-tasks.md with live progress, status, ETA, and history from task_progress.db."""
	progress_by_id, history_by_id = _load_task_progress_db()
	prio_overrides = _load_task_priority_overrides() if TP is None else {}
	model_overrides = _load_task_model_overrides()
	imp_rank_map = {"low": 1, "medium": 2, "high": 3, "critical": 4}
	usage_by_id = task_usage if isinstance(task_usage, dict) else {}

	open_tasks = []
	tasks_detail = []
	try:
		_, opn_t, _ = M.t_load()
		editable = M._submod("ledger").editable_task_ids()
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
				inferred = "in_progress" if ls_low.startswith(("doing", "in_progress", "in progress")) else (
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
			if M._submod("ledger").is_held(block):	# a PAUSED or DONE, PRE-RELEASE ledger status wins over any progress state
				item["state"] = "prerelease" if M._submod("ledger").is_prerelease(block) else "paused"
				item["paused"] = True
			item["id"] = tid
			item["editable"] = tid in editable and view.get("state") == "idle"
			item["title"] = title
			item["ledger_status"] = ledger_status
			item["task"] = fields.get("Task", "")
			item["project"] = fields.get("Project", "")
			item["added"] = fields.get("Added", "")
			item["source"] = fields.get("Source", "")
			item["ledger"] = fields.get("Ledger", "")
			category = re.search(r"(?:^|; )category ([^;]+)", item["ledger"])
			item["category"] = category.group(1) if category else ""
			item["fields"] = [{"key": k, "value": fields[k]} for k in field_order]
			item["history"] = history_by_id.get(tid, [])
			item["excerpt"] = _task_excerpt(item)
			_apply_task_usage(item, usage_by_id.get(tid))
			ov_pm = model_overrides.get(str(tid)) or {}
			item["override_provider"] = str(ov_pm.get("provider") or "")
			item["override_model"] = str(ov_pm.get("model") or "")
			# Detect a concurrent edit while a modal has paused auto-refresh.
			item["edit_version"] = hashlib.sha256(json.dumps([block, item["importance"], item["est_seconds"],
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
			item["project"] = fields.get("Project", "")
			item["added"] = fields.get("Added", "")
			item["source"] = fields.get("Source", "")
			item["ledger"] = fields.get("Ledger", "")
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


def _collect_questions_detail():
	"""Collect open questions with full structured fields (including `project`) for clickable dashboard details."""
	open_questions = []
	questions_detail = []
	default_project = os.path.basename(M.PROJECT)
	try:
		_, opn_q, _ = M.q_load()
		for block in sorted(opn_q, key=M.q_num):
			first = block.splitlines()[0] if block else ""
			open_questions.append(first.replace("### ", "", 1))
			qid = M.q_num(block)
			title = M.q_title(block)
			fields, field_order = _parse_md_fields(block)
			questions_detail.append({
				"id": qid,
				# 10.9.0: entries without a Project field belong to the default project (project folder name)
				"project": fields.get("Project") or default_project,
				"title": title,
				"question": fields.get("Question", ""),
				"asked": fields.get("Asked", ""),
				"board": fields.get("Board", ""),
				"where": fields.get("Where", ""),
				"default": fields.get("Default (OK =)", ""),
				"status": fields.get("Status", "open"),
				# 10.10.0: task numbers the question comes from (the `- Tasks: T1, T2` line)
				"tasks": [int(x) for x in re.findall(r"T(\d+)", fields.get("Tasks", ""))],
				"fields": [{"key": k, "value": fields[k]} for k in field_order],
			})
	except Exception:
		pass
	return open_questions, questions_detail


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
		with open(notes_path, encoding="utf-8") as f:
			for line in f:
				if not line.strip():
					continue
				row = json.loads(line)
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
		if kind == "codex_path" and lock and row.get("parent") and row["parent"] == (lock.get("thread_id") or lock.get("session_id")):
			bound[row["agent_path"]] = row
			continue
		if (kind != "agent" and not kind.startswith("agent:")) or row.get("archived") or row.get("idle"):
			continue
		path = row.get("file") or ""
		stem = os.path.splitext(os.path.basename(path))[0]
		# Claude uses agent-ID.jsonl, Antigravity uses ID/transcript.jsonl.
		aid = row.get("agent_id")
		if not aid and stem.startswith("agent-"):
			aid = stem[6:]
		if not aid and stem == "transcript":
			aid = os.path.basename(os.path.dirname(path))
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


_SNAP_FLIGHT = {"lock": threading.Lock(), "event": None}

# Live sub-agent name -> {"transcript", "status"} file paths, refreshed by every snapshot. The paths stay on the server: the
# /api/agent-output endpoint resolves a listed agent name to them, so a request can never name an arbitrary file.
_AGENT_SOURCES = {}


def agent_output(name):
	"""Return the bounded recent-output payload for the live sub-agent `name`, or None when no such agent is listed."""
	if not name or len(name) > 48:
		return None
	if name not in _AGENT_SOURCES:
		shared_snapshot()
	src = _AGENT_SOURCES.get(name)
	if not src:
		return None
	return dict(_metrics.agent_output_tail(src["transcript"], src["status"]), name=name, generated_at=time.strftime("%Y-%m-%d %H:%M:%S"))


def shared_snapshot():
	"""10.8.1: single-flight snapshot for the HTTP server: a request that arrives while another request computes a snapshot waits
	for that one and reuses it (N parallel page loads = one computation, not N). Nothing is cached after the computation ends."""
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
		return collect_snapshot()
	try:
		ev.result = collect_snapshot()
		return ev.result
	except BaseException as ex:
		ev.error = ex
		raise
	finally:
		with _SNAP_FLIGHT["lock"]:
			_SNAP_FLIGHT["event"] = None
		ev.set()


def collect_snapshot():
	"""Assemble live project snapshot from master.json, procs.json, ledger.jsonl, file-locks.json, and session-stats.jsonl.
	10.8.1: one process-table read for the whole snapshot (was one `ps -p PID` per registry entry on macOS)."""
	if hasattr(M, "proc_table_snapshot"):
		with M.proc_table_snapshot():
			return _collect_snapshot()
	return _collect_snapshot()


def _collect_snapshot():
	"""Build the dictionary the dashboard renders: master lock, processes, tasks, questions, token statistics and context gauges.

	Reads the lock, the process registry, the inbox, the file locks and session-stats.jsonl; refreshes the statistics first.
	"""
	_maybe_refresh_stats()
	lock = M.read_lock() or {}
	master_state = M.owner_state(lock)
	procs = []
	active_agents = {}
	for e in M.read_procs():
		if e.get("archived"):
			continue
		st = M.agent_state(e) if e.get("kind") == "agent" else ("RUNNING" if M.proc_alive(e) else "DONE")
		if e.get("kind") == "agent" and e.get("agent") and st == "RUNNING":
			# A live owner PID can outlast a paused or idle worker.
			state = str(e.get("state") or "running").upper()
			if not e.get("idle") and state in ("RUNNING", "ACTIVE", "WORKING", "IN_PROGRESS") and not re.match(
				r"^STATUS:\s*(IDLE|PAUSED|BLOCKED|WAITING|STOPPED|CANCELLED|ARCHIVED|DONE|FAILED|PARTIAL)\b", M.status_last(e.get("status")), re.I
			):
				active_agents[e["agent"]] = e
		if st == "DONE" and e.get("kind") == "agent" and e.get("status") and not M.status_final(e.get("status")):
			st = "DONE (no STATUS line)"	# marked done without a final STATUS line in its status file
		procs.append({
			"kind": e.get("kind", "proc"),
			"name": e.get("agent") or str(e.get("pid") or ""),
			"owner": e.get("owner") or "",
			"state": st,
			"what": e.get("what") or "",
			"status": e.get("status") or "",
		})

	finished = [i for i, p in enumerate(procs) if p["state"].startswith("DONE")]
	if len(finished) > FINISHED_PROCS_MAX:	# keep running rows and the newest finished ones; the registry is oldest first
		drop = set(finished[:-FINISHED_PROCS_MAX])
		procs = [p for i, p in enumerate(procs) if i not in drop]

	stats_rows = M._jsonl(os.path.join(M.STATE, "session-stats.jsonl"))
	task_usage = _collect_task_usage_by_id(stats_rows=stats_rows)
	open_tasks, tasks_detail = _collect_tasks_detail(task_usage=task_usage)
	recent_done_tasks = _collect_recent_done_tasks(task_usage=task_usage)
	open_questions, questions_detail = _collect_questions_detail()
	# Keep improvement notes in the snapshot so the dashboard panel shares the same consistent render data.
	improvement_notes_detail = _collect_improvement_notes_detail()
	pricing = M.CONFIG.get("pricing")
	total_in = sum(int(r.get("total_in") or 0) for r in stats_rows)
	cache_read = sum(int(r.get("cache_read") or 0) for r in stats_rows)
	total_fresh = sum(int(r.get("fresh") or 0) for r in stats_rows)
	est_usd = sum(P.estimate_usd(r, pricing) for r in stats_rows)
	rereads = sum(max(int(c) - 1, 0) for r in stats_rows for c in (r.get("reread") or {}).values())
	cold_spikes = sum(int(r.get("cold_cache_spikes") or 0) for r in stats_rows)
	cold_tokens = sum(int(r.get("cold_cache_tokens") or 0) for r in stats_rows)

	by_provider = {}
	by_activity = {}
	latest_ctx = 0
	latest_model = ""
	latest_prov = ""
	latest_timing = _recorded_session_timing({})
	owner_id = lock.get("thread_id") or lock.get("session_id")
	owner_found = False
	for r in stats_rows:
		prov = r.get("provider") or "claude"
		bp = by_provider.setdefault(prov, {"sessions": 0, "fresh": 0, "total_in": 0, "est_usd": 0.0})
		if r.get("kind") == "review" or r.get("model") == "codex-auto-review":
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
		if r.get("kind") == "session":
			# Concurrent sessions can update the stats file after the master.
			sid = str(r.get("session") or "")
			if owner_id and (sid == owner_id or (sid.startswith("rollout-") and sid.endswith("-" + owner_id))):
				owner_found = True
			elif owner_found:
				continue
			latest_ctx = int(r.get("last_context") or r.get("peak_context") or 0)
			latest_model = r.get("model") or ""
			latest_prov = prov
			latest_timing = _recorded_session_timing(r)

	limits_settings = P.saved_settings(M.STATE, M.CONFIG)
	limits = P.context_limits(lock.get("provider") or latest_prov or "claude", M.CONFIG, limits_settings,
	                          model=latest_model or None, state=M.STATE)	# the tuned limit of the master's model, as the hook uses it
	lim = {"soft": limits["master_soft"], "hard": limits["master_context"]}
	tuning = _context_tuning_summary()

	def _subagent_cap(prov_name):
		"""Context limit of one sub-agent of the provider PROV_NAME."""
		return P.context_limits(prov_name, M.CONFIG, limits_settings)["agent_context"]

	codex_rows = []
	token_usage_30d_all, token_usage_30d_by_prov = _collect_hourly_tokens_24h(stats_rows, window_days=30, agent_rows=codex_rows)
	agent_stats = _active_agent_stats(active_agents, stats_rows + codex_rows, lock)
	inbox_posts, inbox_cur = M.read_inbox() if hasattr(M, "read_inbox") else ([], 0)
	unread_by_agent = _unread_by_agent(active_agents, inbox_posts, inbox_cur)
	subagent_contexts = []
	agent_sources = {}
	for name in active_agents:
		r = agent_stats.get(name, {})
		reg = active_agents[name]
		prov = r.get("provider") or reg.get("provider") or latest_prov or lock.get("provider") or "claude"
		requested = re.search(r"registered by master\.py brief, model ([^()]+)\)", reg.get("what") or "")
		model = r.get("model") or reg.get("observed_model") or ""
		cap = _subagent_cap(prov)
		last_c = int(r.get("last_context") or r.get("peak_context") or 0)
		peak_c = int(r.get("peak_context") or last_c)
		agent_sources[name[:48]] = {"transcript": r.get("file") or "", "status": M.status_abspath(reg.get("status")) or ""}
		subagent_contexts.append({
			"name": name[:48],
			"provider": prov,
			"model": "" if model in ("?", "gpt", "unknown", prov) else model,
			"effort": r.get("effort") or r.get("reasoning_effort") or reg.get("observed_effort") or "",
			"requested_model": reg.get("requested_model") or (requested.group(1) if requested else ""),
			"inbox_unread": unread_by_agent.get(name, 0),
			"last_tokens": last_c,
			"peak_tokens": peak_c,
			"soft": int(cap * 0.75),
			"cap": cap,
			"pct": min(100, int(last_c * 100 / max(cap, 1))),
			"requests": int(r.get("requests") or 0),
			**_recorded_session_timing(r),
			"state": "RUNNING",
		})
	subagent_contexts = subagent_contexts[:50]
	for stale in [k for k in list(_AGENT_SOURCES) if k not in agent_sources]:	# never an empty moment for /api/agent-output
		_AGENT_SOURCES.pop(stale, None)
	_AGENT_SOURCES.update(agent_sources)

	file_locks = M.read_file_locks(prune=True) if hasattr(M, "read_file_locks") else {}
	inbox_unread = max(0, len(inbox_posts) - int(inbox_cur or 0))
	usage_reports = _collect_window_breakdowns(stats_rows)

	hourly_all = token_usage_30d_all[-24:]
	hourly_by_prov = {prov: buckets[-24:] for prov, buckets in token_usage_30d_by_prov.items()}
	master_prov = lock.get("provider") or latest_prov or ""
	general_settings = _read_general_settings(master_provider=master_prov)
	for card in general_settings.get("providers_catalog") or []:	# the master's card shows the same (tuned) limits as the Context panel
		if card.get("id") == (lock.get("provider") or latest_prov or "claude"):
			card["master_context"], card["master_soft"] = limits["master_context"], limits["master_soft"]
	sqlite_stats = _collect_sqlite_stats()
	self_test = _provider_self_test(general_settings, stats_rows)
	if self_test.get("changed"):
		improvement_notes_detail = _collect_improvement_notes_detail()	# the self-test opened or closed notes
	return {
		"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
		"project": os.path.basename(M.PROJECT),
		"kit_version": M.kit_version(),
		"refresh_seconds": 5,
		"master": {
			"name": lock.get("name") or "(none)",
			"pid": lock.get("pid"),
			"fence_token": lock.get("fence_token"),
			"provider": lock.get("provider") or "",
			"alive": master_state == "alive",
			"state": master_state,
			"since": lock.get("since") or "",
			"inbox_unread": inbox_unread,
		},
		"general_settings": general_settings,
		"context": {
			"last_tokens": latest_ctx,
			**latest_timing,
			"soft": int(lim.get("soft", 200000)),
			"hard": int(lim.get("hard", 300000)),
			"model": latest_model,
			"provider": latest_prov,
			"tuned": bool(limits.get("tuned")),
			"tuning": tuning,
			"subagents": subagent_contexts,
		},
		"totals": {
			"transcripts": sum(1 for r in stats_rows if r.get("kind") != "archive_rollup"),
			"total_in": total_in,
			"cache_read": cache_read,
			"cache_hit_pct": round(cache_read * 100.0 / total_in, 1) if total_in else 0.0,
			"fresh": total_fresh,
			"est_usd": round(est_usd, 2),
			"rereads": rereads,
			"cold_cache_spikes": cold_spikes,
			"cold_cache_tokens": cold_tokens,
		},
		"by_provider": by_provider,
		"by_activity": sorted(by_activity.items(), key=lambda kv: -kv[1])[:30],
		"activity_ranges": _activity_ranges(stats_rows),
		"usage_windows": usage_reports["windows"],
		"hourly_tokens_24h": hourly_all,
		"hourly_tokens_24h_by_provider": hourly_by_prov,
		"token_usage_30d_by_provider": token_usage_30d_by_prov,
		"tokens_by_task_group": usage_reports["by_task_group"],
		"tokens_by_agent": usage_reports["by_agent"],
		"procs": procs,
		"open_tasks": open_tasks,
		"tasks_detail": tasks_detail,
		"recent_done_tasks": recent_done_tasks,
		"open_questions": open_questions,
		"questions_detail": questions_detail,
		"improvement_notes_detail": improvement_notes_detail,
		"provider_self_test": self_test,
		"file_locks": file_locks,
		"sqlite": sqlite_stats,
		"guard_savings": _guard_savings(),
	}


# The renderer embeds the packaged assets for both HTTP and standalone HTML.
_view = _load("dashboard_render")
_view.bind(M, TP, _COMPLEXITY_LABELS, _MAX_INSTRUCTIONS_LEN, _read_general_settings)
_fmt_k = _view._fmt_k
_recorded_session_timing = _view._recorded_session_timing
_active_time = _view._active_time
_load_favicon = _view._load_favicon
_safe_json_for_script = _view._safe_json_for_script
_render_provider_model_availability = _view._render_provider_model_availability
_render_task_cards = _view._render_task_cards
_render_question_cards = _view._render_question_cards
_render_improvement_notes = _view._render_improvement_notes
_render_token_chart_24h = _view._render_token_chart_24h
_render_token_chart_ranges = _view._render_token_chart_ranges
_rollup_token_buckets = _view._rollup_token_buckets
render_html = _view.render_html


def _master_env():
	"""Environment for running master.py from the dashboard: project and state folders, the claimed session, no keep-awake, no stats; returns (env, lock)."""
	env = dict(os.environ)
	env["SESSION_MASTER_PROJECT_DIR"] = M.PROJECT
	env["CLAUDE_PROJECT_DIR"] = M.PROJECT
	env["SESSION_MASTER_DIR"] = M.STATE
	env["CLAUDE_MASTER_DIR"] = M.STATE
	env["MASTER_NO_CAFFEINE"] = "1"
	env["MASTER_NO_STATS"] = "1"
	lock = M.read_lock()
	if isinstance(lock, dict):
		if lock.get("pid"):
			env["SESSION_MASTER_PID"] = str(lock["pid"])
			env["CLAUDE_SESSION_PID"] = str(lock["pid"])
		if lock.get("fence_token") is not None:
			env["SESSION_MASTER_FENCE_TOKEN"] = str(lock["fence_token"])
		if lock.get("session_id"):
			env["SESSION_MASTER_SESSION_ID"] = str(lock["session_id"])
	return env, lock


def _answer_question(qid, answer):
	"""Answer open question Q<qid> via master.py q-answer (preserving ledger, views, and plugin events)."""
	try:
		n = int(str(qid).lstrip("Qq"))
	except (TypeError, ValueError):
		return False, "invalid question id"
	if n <= 0:
		return False, "question id must be positive"
	text = str(answer or "").strip()
	if not text:
		return False, "answer cannot be empty"
	if len(text) > 4000:
		return False, "answer exceeds 4000 chars"
	env, _lock = _master_env()
	try:
		proc = subprocess.run(
			[sys.executable, "-I", os.path.join(KIT_DIR, "master.py"), "q-answer", str(n), "--", text],
			cwd=M.PROJECT,
			env=env,
			capture_output=True,
			text=True,
			timeout=20,
		)
	except Exception as ex:
		return False, f"failed to run q-answer: {ex}"
	if proc.returncode != 0:
		err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
		return False, err
	return True, (proc.stdout or f"Q{n} answered").strip()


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
	if clean_prov in getattr(P, "LOCAL_PROVIDERS", ("ollama",)):
		discovery, installed_local = P.probe_ollama_models()
		if discovery == "unavailable":
			raise ValueError(f"model probe unavailable for {clean_prov}")
		if clean_model:
			if not P.ollama_model_installed(clean_model, installed_local):
				raise ValueError(f"local model '{clean_model}' is not installed in {clean_prov}")
		elif not installed_local:
			raise ValueError(f"no local models are installed in {clean_prov}")
	return clean_prov, clean_model


def _add_task(title, description="", importance="medium", est="", category="", provider="", model="", project=None):
	"""Add a new task via master.py (t-reg / t-add) and post it to the master inbox for triage & decision."""
	clean_title = re.sub(r"\s+", " ", str(title or "")).strip()
	if not clean_title:
		return False, {"error": "task title cannot be empty"}
	if len(clean_title) > 200:
		return False, {"error": "task title exceeds 200 chars"}
	try:
		project = M._submod("ledger").task_project(project)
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
	except ValueError as ex:
		return False, {"error": str(ex)}

	env, lock = _master_env()
	master_py = os.path.join(KIT_DIR, "master.py")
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
		cmd += ["--", clean_desc]	# F6: a description starting with "-" is not a flag
	else:
		cmd = [
			sys.executable, "-I", master_py, "t-add",
			"--title", clean_title,
			"--source", "dashboard",
		]
		if clean_cat:
			cmd += ["--category", clean_cat]
		cmd += ["--", clean_desc]	# F6: a description starting with "-" is not a flag

	try:
		proc = subprocess.run(cmd, cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20)
	except Exception as ex:
		return False, {"error": f"failed to run task add: {ex}"}
	if proc.returncode != 0:
		err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
		return False, {"error": err}

	out = (proc.stdout or "").strip()
	m_tid = re.search(r"\bT(\d+)\b", out)
	tid = int(m_tid.group(1)) if m_tid else None

	if tid is not None and (clean_prov or clean_model):
		try:
			_save_task_model_override(tid, clean_prov, clean_model)
		except Exception:
			pass

	# When task_progress plugin is installed and user did not pass --est, still record importance & triage note
	if TP is not None and not clean_est and tid is not None:
		try:
			subprocess.run(
				[
					sys.executable, "-I", master_py, "t-est", str(tid),
					"--state", "idle",
					"--importance", clean_imp,
					"--by", "dashboard",
					"--note", triage_note,
				],
				cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=15,
			)
		except Exception:
			pass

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
			[sys.executable, "-I", master_py, "post", "--from", "dashboard", inbox_text],
			cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=15,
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
	return True, {
		"ok": True,
		"task_id": tid,
		"inbox_post": post_num,
		"master": master_name,
		"provider_override": clean_prov,
		"model_override": clean_model,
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
	data = _load_task_model_overrides()
	if provider or model:
		data[str(tid)] = {
			"provider": str(provider or "").strip().lower(),
			"model": str(model or "").strip(),
			"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
		}
	else:
		data.pop(str(tid), None)
	P.write_atomic(path, json.dumps(data, indent=2))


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
	data = _load_task_priority_overrides()
	data[str(tid)] = imp
	P.write_atomic(path, json.dumps(data, indent=2))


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
		                       cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20)
		if result.returncode:
			return False, (result.stderr or result.stdout or "Reset failed").strip()
		# Older project-owned progress plugins lack the reopen handler.
		if TP is not None and _load_task_progress_db()[0].get(int(n), {}).get("state") == "done":
			result = subprocess.run(cmd + ["t-est", n, "--state", "idle", "--pct", "0", "--by", "dashboard", "--note", "Reopened"],
			                       cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20)
			if result.returncode:
				return False, f"T{n} reopened but progress could not be refreshed"
	except (OSError, ValueError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not reset task: {ex}"
	return True, f"T{n} reopened."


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
		result = subprocess.run(cmd, cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20)
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not {'resume' if resume else 'pause'} task: {ex}"
	if result.returncode:
		return False, (result.stderr or result.stdout or "Failed").strip()
	return True, f"T{n} {'resumed' if resume else 'paused'}."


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
	env, _ = _master_env()
	cmd = [sys.executable, "-I", os.path.join(KIT_DIR, "master.py")]
	try:
		result = subprocess.run(cmd + ["t-set", str(n)] + fields,
		                       cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20)
	except (OSError, ValueError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not edit task: {ex}"
	if result.returncode:
		return False, (result.stderr or result.stdout or "Edit failed").strip()
	try:
		if progress and TP is not None:
			# Never set state or progress when editing a pending task.
			result = subprocess.run(cmd + ["t-est", str(n), "--by", "dashboard"] + progress,
			                        cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20)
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
				cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20,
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
				sys.executable, "-I", master_py, "post", "--from", "dashboard",
				f"Task T{n} prioritized from dashboard: {cur.upper()} -> {nxt.upper()} ({title}).",
			],
			cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=15,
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
	title = task.get("title") or f"T{n}"
	imp = str(task.get("importance") or "medium").strip().lower()
	env, lock = _master_env()
	master_py = os.path.join(KIT_DIR, "master.py")

	if TP is not None:
		try:
			proc = subprocess.run(
				[
					sys.executable, "-I", master_py, "t-est", str(n),
					"--state", "in_progress",
					"--by", "dashboard",
					"--note", "Started from dashboard",
				],
				cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20,
			)
		except Exception as ex:
			return False, {"error": f"failed to start task: {ex}"}
		if proc.returncode != 0:
			return False, {"error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()}

	try:
		p_st = subprocess.run(
			[sys.executable, "-I", master_py, "t-status", str(n), "doing: started from dashboard"],
			cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20,
		)
		if p_st.returncode != 0 and TP is None:
			return False, {"error": (p_st.stderr or p_st.stdout or f"exit {p_st.returncode}").strip()}
	except Exception as ex:
		if TP is None:
			return False, {"error": f"failed to update task status: {ex}"}

	ov_bits = []
	if task.get("override_provider"):
		ov_bits.append(f"provider_override={task['override_provider']}")
	if task.get("override_model"):
		ov_bits.append(f"model_override={task['override_model']}")
	meta_str = ", ".join([f"priority={imp}"] + ov_bits)
	inbox_text = (
		f"START TASK T{n} NOW (triggered from dashboard): {title} "
		f"[{meta_str}] — marked in_progress; master please begin execution immediately."
	)
	post_num = None
	try:
		p_post = subprocess.run(
			[sys.executable, "-I", master_py, "post", "--from", "dashboard", inbox_text],
			cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=15,
		)
		if p_post.returncode == 0:
			m_post = re.search(r"posted #(\d+)", p_post.stdout or "")
			if m_post:
				post_num = int(m_post.group(1))
	except Exception:
		pass

	# Also queue an immediate Antigravity PreInvocation nudge if the master has a session_id
	try:
		sid = (lock or {}).get("session_id")
		if sid and hasattr(P, "queue_antigravity_nudge"):
			P.queue_antigravity_nudge(M.STATE, sid, f"DASHBOARD TRIGGER: {inbox_text}")
	except Exception:
		pass

	master_name = (lock or {}).get("name") or "(none)"
	msg = f"Started T{n} (in_progress)"
	if post_num is not None:
		msg += f" & triggered master {master_name} (#{post_num})."
	else:
		msg += f" for master {master_name}."
	return True, {
		"ok": True,
		"task_id": n,
		"state": "in_progress",
		"inbox_post": post_num,
		"master": master_name,
		"message": msg,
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
			cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=20,
		)
	except Exception as ex:
		return False, f"failed to close task: {ex}"
	if proc.returncode != 0:
		return False, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
	try:
		subprocess.run(
			[sys.executable, "-I", master_py, "post", "--from", "dashboard", f"Task T{n} closed from dashboard ({clean_out}): {clean_res[:200]}"],
			cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=15,
		)
	except Exception:
		pass
	return True, f"T{n} closed ({clean_out})."


def _close_question(qid, reason=""):
	"""Close open question Q<qid> via master.py q-answer and notify master inbox."""
	clean_reason = re.sub(r"\s+", " ", str(reason or "")).strip() or "Closed from dashboard"
	ok, msg = _answer_question(qid, clean_reason)
	if not ok:
		return False, msg
	try:
		n = int(str(qid).lstrip("Qq"))
		env, _lock = _master_env()
		subprocess.run(
			[sys.executable, "-I", os.path.join(KIT_DIR, "master.py"), "post", "--from", "dashboard", f"Question Q{n} closed from dashboard: {clean_reason[:200]}"],
			cwd=M.PROJECT, env=env, capture_output=True, text=True, timeout=15,
		)
	except Exception:
		pass
	return True, f"Q{str(qid).lstrip('Qq')} closed."


_KIT_VERSION_CACHE = {}
_KIT_VERSION_LOCK = threading.Lock()
_UPGRADE_TITLE = "Upgrade local Session Master Kit"


_CA_BUNDLES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
               "/opt/homebrew/etc/ca-certificates/cert.pem", "/usr/local/etc/openssl@3/cert.pem")
_KIT_FETCH_ERROR = [None]


def _kit_ssl_context():
	"""Verified TLS context. python.org macOS builds ship without CA certs when SSL_CERT_FILE is unset
	(CERTIFICATE_VERIFY_FAILED, which silently hid the Upgrade button); fall back to a system CA bundle."""
	import ssl
	ctx = ssl.create_default_context()
	if ctx.cert_store_stats().get("x509_ca"):
		return ctx
	for path in _CA_BUNDLES:
		if os.path.isfile(path):
			try:
				return ssl.create_default_context(cafile=path)
			except (OSError, ssl.SSLError):
				continue
	try:
		import certifi
		return ssl.create_default_context(cafile=certifi.where())
	except Exception:
		return ctx


def _fetch_kit_version():
	"""Fetch only the fixed public version file. No redirects, account or project data."""
	import http.client
	from urllib.parse import urlsplit
	_KIT_FETCH_ERROR[0] = None
	conn = None
	try:
		conn = http.client.HTTPSConnection("raw.githubusercontent.com", timeout=4, context=_kit_ssl_context())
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
	                 "Preserve project settings, plugins and local changes. Verify the upgrade.")


def _handle_server_error(srv, request, client_address):
	"""A closed browser tab is one short line, not a traceback; any other error keeps the full default report."""
	exc = sys.exc_info()[1]
	if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
		print(f"dashboard: client {client_address[0]} disconnected ({type(exc).__name__})", file=sys.stderr)
		return
	ThreadingHTTPServer.handle_error(srv, request, client_address)


def serve(port=8765):
	"""Run the dashboard HTTP server on 127.0.0.1:`port` until it is shut down or restarted.

	Serves the HTML page, the JSON snapshot API and the task and shutdown actions; requests with a foreign Host header are refused.
	"""
	server_id = os.urandom(16).hex()
	restarting = threading.Event()
	shutting_down = threading.Event()
	write_lock = threading.Lock()
	command = [sys.executable, "-I", os.path.abspath(__file__)]

	class Handler(BaseHTTPRequestHandler):
		"""Request handler of the dashboard: JSON and HTML responses plus the POST actions."""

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
			"""Answer GET requests: kit-update info, server id, favicon, the JSON snapshot or the rendered HTML page."""
			if not self._host_ok():
				return
			if self.path == "/api/kit-update":
				self._send_json(200, _kit_update())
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
			if self.path.startswith("/api/agent-output"):
				name = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("name", [""])[0]
				payload = agent_output(name)
				self._send_json(200 if payload else 404, payload or {"ok": False, "error": "unknown agent"})
				return
			route = self.path.split("?", 1)[0]
			if route not in ("/", "/index.html", "/api/snapshot"):
				self._send_json(404, {"ok": False, "error": "not found"})
				return
			snap = shared_snapshot()	# single-flight
			if route == "/api/snapshot":
				self._send_json(200, snap)
				return
			body = render_html(snap, auto_refresh=True, server_id=server_id).encode("utf-8")
			self.send_response(200)
			self.send_header("Content-Type", "text/html; charset=utf-8")
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def do_POST(self):
			"""Validate a POST (route, Origin, body size, JSON object) and dispatch it to _post under the write lock."""
			if not self._host_ok():
				return
			route = self.path.split("?", 1)[0]
			if route not in ("/api/kit-upgrade", "/api/improvement-comment", "/api/restart", "/api/q-answer", "/api/t-add", "/api/t-edit", "/api/t-reset", "/api/t-close", "/api/t-start", "/api/t-prioritize", "/api/t-pause", "/api/t-resume", "/api/q-close", "/api/general-settings", "/api/provider-quota", "/api/shutdown"):
				self._send_json(404, {"ok": False, "error": "not found"})
				return
			origin = self.headers.get("Origin") or ""
			port_ = self.server.server_port
			if origin and origin not in (f"http://127.0.0.1:{port_}", f"http://localhost:{port_}"):	# F1: exact scheme+host+port
				self._send_json(403, {"ok": False, "error": "cross-origin POST blocked"})
				return
			try:
				clen = int(self.headers.get("Content-Length") or "0")
			except ValueError:
				self._send_json(400, {"ok": False, "error": "invalid Content-Length"})
				return
			if clen <= 0 or clen > 16384:
				self._send_json(400, {"ok": False, "error": "body must be 1..16384 bytes"})
				return
			try:
				data = json.loads(self.rfile.read(clen).decode("utf-8"))
			except Exception:
				self._send_json(400, {"ok": False, "error": "invalid JSON body"})
				return
			if not isinstance(data, dict):
				self._send_json(400, {"ok": False, "error": "JSON object required"})
				return
			# Drain any active update before restarting. Reject duplicate requests during shutdown.
			with write_lock:
				if restarting.is_set():
					self._send_json(409, {"error": "Dashboard is restarting"})
					return
				self._post(route, origin, data)

		def _post(self, route, origin, data):
			"""Handle one validated POST route; the caller holds the write lock."""
			if route in ("/api/improvement-comment", "/api/restart", "/api/kit-upgrade", "/api/shutdown"):
				host = self.headers.get("Host")
				port = self.server.server_port
				if host not in (f"127.0.0.1:{port}", f"localhost:{port}") or origin != "http://" + host:
					self._send_json(403, {"error": "This action requires the local dashboard origin"})
					return
				if route == "/api/improvement-comment":
					ident, text = data.get("id"), data.get("text")
					if not isinstance(ident, str) or not re.fullmatch(r"MI-\d+", ident) or not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
						self._send_json(400, {"error": "Enter a note ID and a comment of 1–4000 characters."})
						return
					env, lock = _master_env()
					if data.get("server_id") != server_id or not lock or not lock.get("fence_token") or data.get("fence") != lock["fence_token"]:
						self._send_json(409, {"error": "Master or dashboard changed. Reload before commenting."})
						return
					try:
						result = subprocess.run(command[:2] + [os.path.join(KIT_DIR, "master.py"), "improvements", "comment", ident, "--text=" + text],
						                        cwd=M.PROJECT, env=env, capture_output=True, timeout=20)
					except (OSError, subprocess.SubprocessError):
						self._send_json(503, {"error": "Check the improvement ledger before retrying."})
						return
					if result.returncode:
						self._send_json(409, {"error": "Cannot save. Check the master lock, note ID and master_notes plugin."})
					else:
						self._send_json(200, {"ok": True})
					return
				if data != {"server_id": server_id}:
					self._send_json(409, {"error": "Dashboard changed. Reload the page first."})
					return
				if route == "/api/shutdown":
					self._send_json(202, {"ok": True})
					self.wfile.flush()
					restarting.set()	# rejects further POSTs; no re-exec because shutting_down is set
					shutting_down.set()
					threading.Thread(target=self.server.shutdown, daemon=True).start()
					return
				if route == "/api/kit-upgrade":
					ok, payload = _queue_kit_upgrade()
					self._send_json(200 if ok else 409, dict(payload, ok=ok))
					return
				# Verify imports and rendering with the new files before giving up the working listener.
				try:
					subprocess.run(command + ["--once"], stdout=subprocess.DEVNULL, timeout=30, check=True)
				except (OSError, subprocess.SubprocessError):
					self._send_json(503, {"error": "New dashboard failed its startup check. Current server kept running. Check the server log."})
					return
				self._send_json(202, {"ok": True})
				restarting.set()
				self.server.shutdown()
				return
			if route == "/api/general-settings":
				ok, payload = _save_general_settings(
					enabled_providers=data.get("enabled_providers"),
					follow_master_only=data.get("follow_master_only") if "follow_master_only" in data else None,
					quota_thresholds=data.get("quota_thresholds"),
					model_tiers=data.get("model_tiers"),
					provider_rules=data.get("provider_rules") if "provider_rules" in data else None,
					delegation_instructions=data.get("delegation_instructions") if "delegation_instructions" in data else None,
					apply_default_rules=data.get("apply_default_rules") if "apply_default_rules" in data else None,
				)
				if ok:
					self._send_json(200, payload)
				else:
					self._send_json(400, {"ok": False, "error": payload.get("error") or "failed to save settings"})
				return
			if route == "/api/provider-quota":
				ok, payload = _update_provider_quota(
					data.get("provider"),
					remaining_pct=data.get("remaining_pct"),
					window=data.get("window") or "weekly",
					resets_at=data.get("resets_at") or "",
					note=data.get("note") or "",
					clear=bool(data.get("clear")),
				)
				if ok:
					self._send_json(200, payload)
				else:
					self._send_json(400, {"ok": False, "error": payload.get("error") or "failed to update quota"})
				return
			if route == "/api/q-answer":
				ok, msg = _answer_question(data.get("id"), data.get("answer"))
				if ok:
					self._send_json(200, {"ok": True, "message": msg})
				else:
					self._send_json(400, {"ok": False, "error": msg})
				return
			if route == "/api/t-reset":
				ok, msg = _reset_task(data.get("id"))
				self._send_json(200 if ok else 400, {"ok": ok, ("message" if ok else "error"): msg})
				return
			if route in ("/api/t-pause", "/api/t-resume"):
				ok, msg = _pause_task(data.get("id"), resume=route == "/api/t-resume")
				self._send_json(200 if ok else 400, {"ok": ok, ("message" if ok else "error"): msg})
				return
			if route == "/api/t-edit":
				ok, msg = _edit_task(data.get("id"), data.get("title"), data.get("description", ""), data)
				self._send_json(200 if ok else 400, {"ok": ok, ("message" if ok else "error"): msg})
				return
			if route == "/api/t-start":
				ok, payload = _start_task(data.get("id"))
				if ok:
					self._send_json(200, payload)
				else:
					self._send_json(400, {"ok": False, "error": payload.get("error") or "failed to start task"})
				return
			if route == "/api/t-prioritize":
				ok, payload = _prioritize_task(data.get("id"))
				if ok:
					self._send_json(200, payload)
				else:
					self._send_json(400, {"ok": False, "error": payload.get("error") or "failed to prioritize task"})
				return
			if route == "/api/t-close":
				ok, msg = _close_task(data.get("id"), outcome=data.get("outcome") or "done", result=data.get("result") or "")
				if ok:
					self._send_json(200, {"ok": True, "message": msg})
				else:
					self._send_json(400, {"ok": False, "error": msg})
				return
			if route == "/api/q-close":
				ok, msg = _close_question(data.get("id"), reason=data.get("reason") or "")
				if ok:
					self._send_json(200, {"ok": True, "message": msg})
				else:
					self._send_json(400, {"ok": False, "error": msg})
				return
			ok, payload = _add_task(
				data.get("title"),
				description=data.get("description") or "",
				importance=data.get("importance") or "medium",
				est=data.get("est") or "",
				category=data.get("category") or "",
				project=data.get("project"),
				provider=data.get("provider") or "",
				model=data.get("model") or "",
			)
			if ok:
				self._send_json(200, payload)
			else:
				self._send_json(400, {"ok": False, "error": payload.get("error") or "failed to add task"})

	srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
	srv.handle_error = lambda request, client_address: _handle_server_error(srv, request, client_address)
	print(f"session-master dashboard listening on http://127.0.0.1:{port}/  (JSON: /api/snapshot; Ctrl-C to stop)")
	# The server records its own pid, so `dashboard --stop` finds it after a restart that changed the process (Windows child start).
	pidfile = os.path.join(KIT_DIR, ".state", f"dashboard-{srv.server_port}.pid")
	try:
		if os.environ.get("SESSION_MASTER_PROJECT_DIR"):	# started by `dashboard` (kit_cli) for a project
			os.makedirs(os.path.dirname(pidfile), exist_ok=True)
			with open(pidfile, "w", encoding="utf-8") as pf:
				pf.write(str(os.getpid()))
	except OSError:
		pass
	try:
		srv.serve_forever()
	except KeyboardInterrupt:
		pass
	finally:
		srv.server_close()
		try:
			with open(pidfile, encoding="utf-8") as pf:
				if pf.read().strip() == str(os.getpid()):
					os.remove(pidfile)
		except OSError:
			pass
	if restarting.is_set() and not shutting_down.is_set():
		# Preserve the interpreter, project environment and actual bound port. No command comes from the request.
		argv = command + ["--port", str(srv.server_port)]
		if sys.platform.startswith("win"):
			# 10.8.1: Windows os.execv does not quote argv (paths with spaces break) and detaches from the console:
			# start the new server as a child with a properly quoted command line, then leave.
			subprocess.Popen(argv)	# argv[0] is sys.executable (command above)
			os._exit(0)
		os.execv(sys.executable, argv)


def main(argv=None):
	"""Command line entry point: `--json`, `--once`, `--html FILE` or serve on `--port` (default 8765)."""
	a = list(sys.argv[1:] if argv is None else argv)
	if "--self-test" in a:
		result = _provider_self_test(_read_general_settings(), M._jsonl(os.path.join(M.STATE, "session-stats.jsonl")), force=True)
		if result.get("error"):
			print("self-test failed: " + result["error"])
			return 2
		for line in PST.lines(result):
			print(line)
		return 1 if any(p["status"] == "GAP" for p in result["providers"]) else 0
	if "--json" in a:
		print(json.dumps(collect_snapshot(), indent=2))
		return 0
	html_out = None
	if "--html" in a:
		i = a.index("--html")
		if i + 1 >= len(a):
			sys.exit("usage: dashboard.py [--port N] [--once] [--html FILE] [--json]")
		html_out = a[i + 1]
	if "--once" in a or html_out:
		page = render_html(collect_snapshot(), auto_refresh=False)
		if html_out:
			os.makedirs(os.path.dirname(os.path.abspath(html_out)), exist_ok=True)
			with open(html_out, "w", encoding="utf-8") as f:
				f.write(page)
			print(f"dashboard written: {html_out}")
		else:
			print(page)
		return 0
	port = 8765
	if "--port" in a:
		i = a.index("--port")
		port = int(a[i + 1])
	serve(port)
	return 0


if __name__ == "__main__":
	sys.exit(main())
