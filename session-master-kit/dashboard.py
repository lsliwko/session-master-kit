#!/usr/bin/env python3
"""Zero-dependency local usage & orchestration dashboard for session-master-kit (10.5.0).

Usage:
  python3 -I session-master-kit/dashboard.py [--port 8765]          # run live HTTP dashboard (auto-refresh 5s)
  python3 -I session-master-kit/dashboard.py --once [--html FILE]   # generate standalone HTML snapshot
  python3 -I session-master-kit/dashboard.py --json                 # print live JSON snapshot to stdout
"""
import base64
import hashlib
import html
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KIT_DIR = os.path.dirname(os.path.abspath(__file__))


def _load(name):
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


def _load_task_progress_plugin():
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
	return os.path.join(M.STATE, "general-settings.json")


_DEFAULT_ACTIVITY_NAMES = (
	"editing",
	"reading code",
	"compile/test runs",
	"searching",
	"reading docs",
	"image work",
	"web",
	"agent spawning",
	"waiting/monitoring",
	"reading other",
	"shell other",
)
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
_MAX_RULE_ACTIVITIES = 50
_MAX_ACTIVITY_NAME_LEN = 80
_MAX_INSTRUCTIONS_LEN = 2000


def _available_activities(extra=None):
	"""Return ordered, deduplicated list of selectable activity names (config report rules + defaults + observed)."""
	rep = M.CONFIG.get("report") if isinstance(M.CONFIG.get("report"), dict) else {}
	out = []
	seen = set()

	def _add(name):
		s = str(name or "").strip()
		if s and len(s) <= _MAX_ACTIVITY_NAME_LEN and s not in seen:
			seen.add(s)
			out.append(s)

	for r in (rep.get("activities_add") or []):
		if isinstance(r, dict):
			_add(r.get("name"))
	cfg_acts = rep.get("activities")
	if isinstance(cfg_acts, list) and cfg_acts:
		for r in cfg_acts:
			if isinstance(r, dict):
				_add(r.get("name"))
			elif isinstance(r, str):
				_add(r)
	else:
		for name in _DEFAULT_ACTIVITY_NAMES:
			_add(name)
	for name in (extra or []):
		_add(name)
	return out


def _observed_activities():
	"""Settings updates need the same activity names as full dashboard refreshes."""
	rows = M._jsonl(os.path.join(M.STATE, "session-stats.jsonl"))
	return list(dict.fromkeys(name for row in rows for name in (row.get("activities") or {})))


def _provider_activities(rules, observed=None):
	if observed is None:
		observed = _observed_activities()
	custom = [name for rule in rules.values() for name in rule.get("activities", [])]
	return _available_activities(extra=list(observed) + custom)


def _default_provider_rules(activities):
	return {pid: dict(rule, activities=list(activities)) for pid, rule in _DEFAULT_PROVIDER_RULES.items()}


def _normalize_provider_rules(raw_rules):
	"""Normalize {provider_id: {activities: [...], instructions: str}} dropping empty/unknown entries."""
	if not isinstance(raw_rules, dict):
		return {}
	out = {}
	for k, v in raw_rules.items():
		pid = str(k or "").strip().lower()
		if pid not in P.PROVIDERS or not isinstance(v, dict):
			continue
		acts = []
		seen = set()
		raw_acts = v.get("activities")
		if isinstance(raw_acts, list):
			for a in raw_acts:
				s = str(a or "").strip()
				if s and len(s) <= _MAX_ACTIVITY_NAME_LEN and s not in seen:
					seen.add(s)
					acts.append(s)
		instr = str(v.get("instructions") or "").strip()[:_MAX_INSTRUCTIONS_LEN]
		complexity_raw = str(v.get("complexity") or "").strip().lower().replace("-", "_").replace(" ", "_")
		complexity = complexity_raw if complexity_raw in _COMPLEXITY_LABELS else ""
		if acts or instr or complexity:
			out[pid] = {"activities": acts, "instructions": instr, "complexity": complexity}
	return out


def _read_general_settings(master_provider=None, extra_activities=None):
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
	activities_catalog = _provider_activities(merged_rules, extra_activities)

	cross_provider_allowed = (len(effective) > 1) or (effective != [mp])
	cfg_tiers = M.CONFIG.get("model_tiers") if isinstance(M.CONFIG.get("model_tiers"), dict) else {}
	quotas = PQ.probe_all_providers(state_dir=M.STATE, config=M.CONFIG, general_settings=raw) if PQ is not None else {}
	thresholds = (
		PQ.resolve_thresholds(config=M.CONFIG, general_settings=raw)
		if PQ is not None else {"warn_below_pct": 20.0, "block_below_pct": 5.0, "skip_exhausted": True}
	)
	quota_warnings = []
	catalog = []
	local_provs = set(getattr(P, "LOCAL_PROVIDERS", ("ollama",)))
	ollama_status, ollama_installed = P.probe_ollama_models() if hasattr(P, "probe_ollama_models") else ("unavailable", [])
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
			"is_master": pid == mp,
			"enabled": pid in effective,
			"quota": q,
			"activities": list(prule.get("activities") or []),
			"instructions": str(prule.get("instructions") or ""),
			"complexity": str(prule.get("complexity") or ""),
			"quality_summary": ((MQ.summarize_by_provider_and_model(M.PROJECT, M.CONFIG).get("by_provider") or {}).get(pid) if MQ else None),
		})
	# Order: enabled first, then detected, then remaining — within each group prefer remaining quota and deprioritize low/exhausted
	order_idx = {pid: idx for idx, pid in enumerate(P.PROVIDERS)}
	def _catalog_sort_key(c):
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
		"default_provider_rules": _default_provider_rules(activities_catalog),
		"complexity_levels": [{"id": key, "label": label} for key, label in _COMPLEXITY_LEVELS],
		"delegation_instructions": delegation_instructions,
		"activities_catalog": activities_catalog,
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
		for key in ("follow_master_only", "enabled_providers", "provider_rules"):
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

	if provider_rules is not None:
		if not isinstance(provider_rules, dict):
			return False, {"error": "provider_rules must be an object"}
		cur_rules = _normalize_provider_rules(doc.get("provider_rules"))
		for k, v in provider_rules.items():
			pid = str(k or "").strip().lower()
			if pid not in P.PROVIDERS:
				return False, {"error": f"unknown provider: {pid}"}
			if v is None:
				cur_rules.pop(pid, None)
				continue
			if not isinstance(v, dict):
				return False, {"error": f"provider_rules.{pid} must be an object"}
			prev_rule = cur_rules.get(pid) or {"activities": [], "instructions": ""}
			if "activities" in v:
				raw_acts = v.get("activities")
				if raw_acts is None:
					acts = []
				elif isinstance(raw_acts, list):
					acts = []
					seen = set()
					for a in raw_acts:
						if not isinstance(a, str):
							return False, {"error": f"provider_rules.{pid}.activities must contain strings"}
						s = a.strip()
						if len(s) > _MAX_ACTIVITY_NAME_LEN:
							return False, {"error": f"activity name too long (max {_MAX_ACTIVITY_NAME_LEN} chars)"}
						if s and s not in seen:
							seen.add(s)
							acts.append(s)
					if len(acts) > _MAX_RULE_ACTIVITIES and not set(acts).issubset(_provider_activities(cur_rules)):
						return False, {"error": f"too many activities (max {_MAX_RULE_ACTIVITIES})"}
				else:
					return False, {"error": f"provider_rules.{pid}.activities must be a list"}
			else:
				acts = list(prev_rule.get("activities") or [])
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
			if acts or instr or complexity:
				cur_rules[pid] = {"activities": acts, "instructions": instr, "complexity": complexity}
			else:
				cur_rules.pop(pid, None)
		doc["provider_rules"] = cur_rules

	observed = _observed_activities() if apply_default_rules else None
	if apply_default_rules:
		cur_rules = _normalize_provider_rules(doc.get("provider_rules"))
		if isinstance(apply_default_rules, list):
			targets = [str(p or "").strip().lower() for p in apply_default_rules if str(p or "").strip().lower() in P.PROVIDERS]
			overwrite = False
		else:
			eff = [mp] if (doc.get("follow_master_only") or not doc.get("enabled_providers")) else list(doc.get("enabled_providers") or [])
			targets = [p for p in eff if p != mp] or list(eff)
			overwrite = True
		defaults = _default_provider_rules(_provider_activities(cur_rules, observed))
		for pid in targets:
			if pid in defaults and (overwrite or pid not in cur_rules):
				cur_rules[pid] = defaults[pid]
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
				if w < 0 or w > 100:
					return False, {"error": "warn_below_pct must be 0..100"}
				cur_th["warn_below_pct"] = round(w, 1)
			if "block_below_pct" in quota_thresholds:
				b = float(quota_thresholds["block_below_pct"])
				if b < 0 or b > 100:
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
		tmp = f"{path}.tmp.{os.getpid()}"
		with open(tmp, "w", encoding="utf-8") as f:
			json.dump(doc, f, indent=2)
		os.replace(tmp, path)
	except OSError as ex:
		return False, {"error": f"failed to write general settings: {ex}"}

	gs = _read_general_settings(master_provider=mp, extra_activities=observed)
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


_SQLITE_INSPECT_CACHE = {}
_SQLITE_PROBE_HISTORY = {}


def _sqlite_metrics_path():
	return os.path.join(M.STATE, "sqlite-metrics.jsonl")


def _percentile(vals, pct):
	if not vals:
		return None
	s = sorted(vals)
	idx = int(round((pct / 100.0) * (len(s) - 1)))
	idx = max(0, min(len(s) - 1, idx))
	return float(s[idx])


def _read_sqlite_metrics():
	"""Read recorded SQLite query metrics from .state/sqlite-metrics.jsonl grouped by DB key."""
	by_db = {}
	rag_reads = {}
	all_ms = []
	total_errors = 0
	metric_rows = 0
	for row in M._jsonl(_sqlite_metrics_path()):
		if not isinstance(row, dict):
			continue
		db_key = str(row.get("db") or "").replace("\\", "/").lstrip("./")
		if not db_key:
			continue
		try:
			ms = float(row.get("ms"))
		except (TypeError, ValueError):
			continue
		ok = bool(row.get("ok", True))
		ts = row.get("ts")
		try:
			ts_f = float(ts) if ts is not None else 0.0
		except (TypeError, ValueError):
			ts_f = 0.0
		rec = {
			"ts": ts_f,
			"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_f)) if ts_f > 0 else "",
			"tool": str(row.get("tool") or ""),
			"op": str(row.get("op") or "query"),
			"ms": round(ms, 3),
			"ok": ok,
		}
		# Result counts measure search yield, not SQLite's internal pager-cache hit rate.
		try:
			result_count = max(0, int(row["result_count"]))
		except (KeyError, TypeError, ValueError):
			result_count = None
		tool = rec["tool"]
		index = row.get("index")
		if ok and tool in ("doc-search", "code-search") and (result_count is not None or isinstance(index, dict)):
			stats = rag_reads.setdefault(tool, {
				"read_count": 0, "matched_reads": 0, "empty_reads": 0, "result_rows": 0, "ms": [],
				"checks": 0, "reused": 0, "changed": 0, "removed": 0, "last_check": "", "last_refresh": "",
			})
			if result_count is not None:
				rec["result_count"] = result_count
				stats["read_count"] += 1
				stats["matched_reads" if result_count else "empty_reads"] += 1
				stats["result_rows"] += result_count
				stats["ms"].append(ms)
			fields = ("reused", "changed", "removed")
			if isinstance(index, dict) and all(type(index.get(k)) is int and index[k] >= 0 for k in fields):
				stats["checks"] += 1
				for k in fields:
					stats[k] += index[k]
				stats["last_check"] = max(stats["last_check"], rec["time"])
				if index["changed"] or index["removed"]:
					stats["last_refresh"] = max(stats["last_refresh"], rec["time"])
		bucket = by_db.setdefault(db_key, {"ms": [], "errors": 0, "recent": []})
		bucket["ms"].append(ms)
		metric_rows += 1
		if not ok:
			bucket["errors"] += 1
			total_errors += 1
		bucket["recent"].append(rec)
		all_ms.append(ms)
	return by_db, all_ms, total_errors, rag_reads, metric_rows


def _discover_sqlite_dbs():
	"""Discover SQLite database files under M.STATE (and CLAUDE_RAG_DIR if external)."""
	found = []
	seen = set()
	roots = [M.STATE]
	rag_env = os.environ.get("CLAUDE_RAG_DIR")
	if rag_env and os.path.isdir(rag_env):
		roots.append(os.path.abspath(rag_env))
	for root in roots:
		if not root or not os.path.isdir(root):
			continue
		for dirpath, dirnames, filenames in os.walk(root):
			dirnames[:] = sorted(d for d in dirnames if not d.startswith(".git"))
			for fn in sorted(filenames):
				low = fn.lower()
				if low.endswith(("-wal", "-shm", "-journal")):
					continue
				if not low.endswith((".sqlite", ".sqlite3", ".db")):
					continue
				full = os.path.abspath(os.path.join(dirpath, fn))
				if full in seen:
					continue
				seen.add(full)
				try:
					rel = os.path.relpath(full, M.STATE).replace("\\", "/")
					if rel.startswith(".."):
						rel = os.path.basename(full)
				except Exception:
					rel = fn
				found.append((rel, full))
	return found


def _inspect_sqlite_db(rel, full):
	"""Inspect one SQLite DB read-only (cached by file+WAL mtime/size) plus a lightweight live read probe."""
	try:
		st = os.stat(full)
	except OSError as exc:
		return {"name": rel, "path": full, "status": "error", "error": str(exc)}
	wal_path = full + "-wal"
	shm_path = full + "-shm"
	try:
		wal_st = os.stat(wal_path)
		wal_bytes, wal_mtime_ns = wal_st.st_size, wal_st.st_mtime_ns
	except OSError:
		wal_bytes, wal_mtime_ns = 0, 0
	try:
		shm_bytes = os.stat(shm_path).st_size
	except OSError:
		shm_bytes = 0

	cache_key = (full, st.st_mtime_ns, st.st_size, wal_mtime_ns, wal_bytes)
	cached = _SQLITE_INSPECT_CACHE.get(full)
	probe_ms = None
	conn = None
	try:
		conn = sqlite3.connect(f"file:{full}?mode=ro", uri=True, timeout=1.0)
		conn.execute("PRAGMA query_only = ON")
		tp0 = time.perf_counter()
		conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
		probe_ms = round((time.perf_counter() - tp0) * 1000.0, 3)

		if cached and cached.get("cache_key") == cache_key:
			info = dict(cached["info"])
		else:
			objs = conn.execute(
				"SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','index')"
			).fetchall()
			jm_row = conn.execute("PRAGMA journal_mode").fetchone()
			ps_row = conn.execute("PRAGMA page_size").fetchone()
			pc_row = conn.execute("PRAGMA page_count").fetchone()
			fc_row = conn.execute("PRAGMA freelist_count").fetchone()
			uv_row = conn.execute("PRAGMA user_version").fetchone()
			av_row = conn.execute("PRAGMA auto_vacuum").fetchone()

			journal_mode = str(jm_row[0]).lower() if jm_row and jm_row[0] else "unknown"
			page_size = int(ps_row[0]) if ps_row and ps_row[0] is not None else 0
			page_count = int(pc_row[0]) if pc_row and pc_row[0] is not None else 0
			freelist_count = int(fc_row[0]) if fc_row and fc_row[0] is not None else 0
			user_version = int(uv_row[0]) if uv_row and uv_row[0] is not None else 0
			auto_vacuum = int(av_row[0]) if av_row and av_row[0] is not None else 0

			fts_bases = [n for n, t, s in objs if t == "table" and s and "VIRTUAL TABLE" in s.upper()]
			shadow = set()
			for b in fts_bases:
				for suf in ("_data", "_idx", "_content", "_docsize", "_config"):
					shadow.add(b + suf)

			tables = []
			total_rows = 0
			for n, t, _s in objs:
				if t != "table" or n.startswith("sqlite_") or n in shadow or n in fts_bases:
					continue
				esc_n = n.replace('"', '""')
				try:
					cnt = int(conn.execute(f'SELECT count(*) FROM "{esc_n}"').fetchone()[0])
				except Exception:
					cnt = 0
				tables.append({"name": n, "rows": cnt})
				total_rows += cnt
			tables.sort(key=lambda r: (-r["rows"], r["name"]))
			indexes = sorted(
				n for n, t, _s in objs
				if t == "index" and not n.startswith("sqlite_autoindex_")
			)
			info = {
				"journal_mode": journal_mode,
				"page_size": page_size,
				"page_count": page_count,
				"freelist_count": freelist_count,
				"user_version": user_version,
				"auto_vacuum": auto_vacuum,
				"fts_tables": sorted(fts_bases),
				"tables": tables,
				"table_count": len(tables),
				"index_count": len(indexes),
				"indexes": indexes[:40],
				"total_rows": total_rows,
				"error": "",
			}
			_SQLITE_INSPECT_CACHE[full] = {"cache_key": cache_key, "info": info}
	except Exception as exc:
		info = {
			"journal_mode": "unknown",
			"page_size": 0,
			"page_count": 0,
			"freelist_count": 0,
			"user_version": 0,
			"auto_vacuum": 0,
			"fts_tables": [],
			"tables": [],
			"table_count": 0,
			"index_count": 0,
			"indexes": [],
			"total_rows": 0,
			"error": str(exc),
		}
	finally:
		if conn is not None:
			try:
				conn.close()
			except Exception:
				pass

	if probe_ms is not None:
		hist = _SQLITE_PROBE_HISTORY.setdefault(rel, [])
		hist.append(probe_ms)
		if len(hist) > 60:
			del hist[:-60]
		probe_avg = round(sum(hist) / len(hist), 3)
		probe_p95 = round(_percentile(hist, 95) or probe_ms, 3)
	else:
		probe_avg = None
		probe_p95 = None

	wasted_bytes = int(info["freelist_count"]) * int(info["page_size"])
	wasted_pct = round(info["freelist_count"] * 100.0 / info["page_count"], 1) if info["page_count"] else 0.0
	size_bytes = int(st.st_size)
	total_bytes = size_bytes + int(wal_bytes) + int(shm_bytes)
	mtime_epoch = max(st.st_mtime, (wal_mtime_ns / 1e9) if wal_mtime_ns else 0.0)
	return {
		"name": rel,
		"path": full,
		"size_bytes": size_bytes,
		"wal_bytes": int(wal_bytes),
		"shm_bytes": int(shm_bytes),
		"total_bytes": total_bytes,
		"mtime_epoch": round(mtime_epoch, 3),
		"mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime_epoch)) if mtime_epoch > 0 else "",
		"wasted_bytes": wasted_bytes,
		"wasted_pct": wasted_pct,
		"probe_ms": probe_ms,
		"probe_avg_ms": probe_avg,
		"probe_p95_ms": probe_p95,
		"probe_samples": len(_SQLITE_PROBE_HISTORY.get(rel) or []),
		**info,
	}


def _collect_sqlite_stats():
	"""Collect size, storage/PRAGMA, row counts, and query timing metrics for all SQLite DBs."""
	metrics_by_db, all_ms, total_errors, rag_read_metrics, metric_rows = _read_sqlite_metrics()
	rag_reads = {}
	for tool, row in rag_read_metrics.items():
		count = row["read_count"]
		files = row["reused"] + row["changed"]
		rag_reads[tool] = {
			**{k: v for k, v in row.items() if k != "ms"},
			"reuse_pct": round(row["reused"] * 100.0 / files, 1) if files else None,
			"yield_pct": round(row["matched_reads"] * 100.0 / count, 1) if count else 0.0,
			"avg_command_ms": round(sum(row["ms"]) / count, 2) if count else None,
			"p95_command_ms": _percentile(row["ms"], 95),
		}
	dbs = []
	for rel, full in _discover_sqlite_dbs():
		d = _inspect_sqlite_db(rel, full)
		m = metrics_by_db.get(rel) or metrics_by_db.get(os.path.basename(full))
		if m and m["ms"]:
			ms_list = m["ms"]
			last_rec = m["recent"][-1]
			d["query_count"] = len(ms_list)
			d["error_count"] = int(m["errors"])
			d["avg_query_ms"] = round(sum(ms_list) / len(ms_list), 2)
			d["p95_query_ms"] = round(_percentile(ms_list, 95) or 0.0, 2)
			d["max_query_ms"] = round(max(ms_list), 2)
			d["min_query_ms"] = round(min(ms_list), 2)
			d["last_query_ms"] = round(float(last_rec["ms"]), 2)
			d["last_op"] = last_rec["op"]
			d["last_query_at"] = last_rec["time"]
			d["query_source"] = "recorded"
			d["recent_queries"] = list(reversed(m["recent"][-15:]))
		else:
			d["query_count"] = 0
			d["error_count"] = 0
			d["avg_query_ms"] = None
			d["p95_query_ms"] = None
			d["max_query_ms"] = None
			d["min_query_ms"] = None
			d["last_query_ms"] = None
			d["last_op"] = ""
			d["last_query_at"] = ""
			d["query_source"] = "probe"
			d["recent_queries"] = []
		if d.get("error"):
			d["status"] = "error"
		elif d["wasted_pct"] >= 25.0 or d["error_count"] > 0 or d["wal_bytes"] > max(d["size_bytes"], 4 * 1024 * 1024):
			d["status"] = "warn"
		else:
			d["status"] = "ok"
		dbs.append(d)

	dbs.sort(key=lambda x: (-x["total_bytes"], x["name"]))
	total_bytes = sum(d["total_bytes"] for d in dbs)
	total_size_bytes = sum(d["size_bytes"] for d in dbs)
	total_wal_bytes = sum(d["wal_bytes"] for d in dbs)
	total_rows = sum(d["total_rows"] for d in dbs)
	total_tables = sum(d["table_count"] for d in dbs)
	total_indexes = sum(d["index_count"] for d in dbs)
	total_wasted = sum(d["wasted_bytes"] for d in dbs)
	total_pages_bytes = sum(d["page_count"] * d["page_size"] for d in dbs)
	wasted_pct = round(total_wasted * 100.0 / total_pages_bytes, 1) if total_pages_bytes else 0.0
	probe_vals = [d["probe_avg_ms"] for d in dbs if d.get("probe_avg_ms") is not None]
	return {
		"sqlite_version": sqlite3.sqlite_version,
		"db_count": len(dbs),
		"total_bytes": total_bytes,
		"total_size_bytes": total_size_bytes,
		"total_wal_bytes": total_wal_bytes,
		"total_rows": total_rows,
		"total_tables": total_tables,
		"total_indexes": total_indexes,
		"total_wasted_bytes": total_wasted,
		"wasted_pct": wasted_pct,
		"total_queries": len(all_ms),
		"total_errors": total_errors,
		"avg_query_ms": round(sum(all_ms) / len(all_ms), 2) if all_ms else None,
		"p95_query_ms": round(_percentile(all_ms, 95) or 0.0, 2) if all_ms else None,
		"max_query_ms": round(max(all_ms), 2) if all_ms else None,
		"avg_probe_ms": round(sum(probe_vals) / len(probe_vals), 2) if probe_vals else None,
		"rag_reads": rag_reads,
		"recorded_metric_rows": metric_rows,
		"dbs": dbs,
	}


def _load_task_progress_db():
	"""Read task_progress + task_progress_history from SQLite read-only when task_progress plugin is active."""
	now = time.time()
	progress_by_id = {}
	history_by_id = {}
	db_path = os.path.join(M.STATE, "plugins", "task_progress", "task_progress.db")
	if TP is not None and os.path.exists(db_path):
		conn = None
		try:
			conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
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
	m = str(model_name or "").strip().lower()
	if not m:
		return ""
	if any(k in m for k in ("claude", "opus", "sonnet", "haiku", "fable")):
		return "claude"
	if any(k in m for k in ("gemini", "flash", "neon", "pro-high")):
		return "gemini"
	if any(k in m for k in ("gpt", "codex", "o1", "o3", "o4")):
		return "gpt"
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
		if len(sid) >= 8:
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
		s = str(sess_name or "").strip()
		if not s:
			return None
		if s in sess_by_key:
			return sess_by_key[s]
		tail = s.rsplit("-", 1)[-1] if "-" in s else s
		if len(tail) >= 6 and tail in sess_by_key:
			return sess_by_key[tail]
		if len(s) >= 8 and s[:8] in sess_by_key:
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
		}
	return out


def _apply_task_usage(item, usage):
	u = usage or {}
	item["completed_model"] = str(u.get("completed_model") or "")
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


def _task_excerpt(item, result=None):
	"""Short user-facing notes only. No log or transcript reads."""
	if result is not None:
		return str(result or item.get("note") or "").strip()[:600]
	if item.get("state") not in ("in_progress", "review", "blocked"):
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
		tasks_detail.sort(key=lambda t: (-int(t.get("importance_rank") or 2), int(t.get("id") or 0)))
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
	"""Collect open questions with full structured fields for clickable dashboard details."""
	open_questions = []
	questions_detail = []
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
				"title": title,
				"question": fields.get("Question", ""),
				"asked": fields.get("Asked", ""),
				"board": fields.get("Board", ""),
				"where": fields.get("Where", ""),
				"default": fields.get("Default (OK =)", ""),
				"status": fields.get("Status", "open"),
				"fields": [{"key": k, "value": fields[k]} for k in field_order],
			})
	except Exception:
		pass
	return open_questions, questions_detail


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


def _render_improvement_notes(notes, e, interactive=False):
	"""Render active ledger notes so improvement context is visible beside dashboard work."""
	if not notes:
		return "<p class='muted'>No open self-improvement notes.</p>"
	rows = []
	for note in notes:
		status = str(note.get("status") or "open")
		priority = str(note.get("priority") or "medium")
		meta = " · ".join(str(x) for x in (note.get("note_id"), note.get("provider_label") or note.get("provider"), str(note.get("created_at") or "")) if x)
		comments = "".join(
			f"<div class='task-meta muted'>{e(c['ts'])}</div><div style='white-space:pre-wrap'>{e(c['text'])}</div>"
			for c in note.get("comments", []))
		button = (f"<button class='reset-btn' type='button' data-comment-note='{e(note['note_id'])}'>Comment</button>"
		          if interactive else "")
		next_html = f"<div class='task-meta' style='margin-top:5px'><b>Next:</b> {e(note.get('recommendation'))}</div>" if note.get("recommendation") else ""
		rows.append(
			f"<div class='task-item'>"
			f"<div class='task-head'><span class='task-title'><b>{e(note.get('note_id') or '')}</b> · {e(note.get('title') or '')}</span>"
			f"<span class='pill-group'><span class='pill imp-{e(priority)}'>{e(priority)}</span><span class='pill pill-{e(status)}'>{e(status)}</span></span></div>"
			f"<div class='task-meta muted'>{e(meta)}</div>"
			f"<div style='margin-top:5px;white-space:pre-wrap'>{e(note.get('details') or '')}</div>"
			+ next_html + comments + button + "</div>"
		)
	return "<div class='improvement-notes-list'>" + "".join(rows) + "</div>"

_LAST_STATS_REFRESH = [0.0]
_STATS_REFRESH_INTERVAL = 15.0


def _maybe_refresh_stats():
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


def _collect_window_breakdowns(stats_rows):
	"""Build daily (24h) and weekly (7d) token usage splits by task group (category) and agent."""
	now = time.time()
	day_lo, week_lo, hi = now - 86400, now - 7 * 86400, now + 60

	sec_day, _, ov_day = M.report_data(day_lo, hi)
	sec_week, _, ov_week = M.report_data(week_lo, hi)

	# Task counts per group (category) from ledger.jsonl so active/done groups always appear
	group_counts = {}
	try:
		evs = M.ledger_events(False) if os.path.exists(M.ledger_path()) else []
		facts = M.task_facts(evs)
		open_ids = set()
		done_ids = set()
		for e in evs:
			if e.get("kind") != "t":
				continue
			try:
				tid = int(e["id"])
			except Exception:
				continue
			ev = e.get("event")
			if ev in ("add", "reopen"):
				open_ids.add(tid)
				done_ids.discard(tid)
			elif ev == "done":
				done_ids.add(tid)
				open_ids.discard(tid)
		for tid in open_ids | done_ids:
			cat = (facts.get(tid) or {}).get("category") or "uncategorized"
			gc = group_counts.setdefault(cat, {"open": 0, "done": 0})
			if tid in open_ids:
				gc["open"] += 1
			else:
				gc["done"] += 1
	except Exception:
		pass

	all_groups = set(group_counts) | set(sec_day["category"]["tokens"]) | set(sec_week["category"]["tokens"]) \
		| set(sec_day["category"]["usd"]) | set(sec_week["category"]["usd"])
	by_task_group = []
	for g in all_groups:
		gc = group_counts.get(g, {"open": 0, "done": 0})
		by_task_group.append({
			"group": g,
			"open": gc["open"],
			"done": gc["done"],
			"daily_tokens": int(sec_day["category"]["tokens"].get(g, 0)),
			"weekly_tokens": int(sec_week["category"]["tokens"].get(g, 0)),
			"daily_usd": round(float(sec_day["category"]["usd"].get(g, 0.0)), 2),
			"weekly_usd": round(float(sec_week["category"]["usd"].get(g, 0.0)), 2),
		})
	by_task_group.sort(key=lambda r: (-r["weekly_tokens"], -r["daily_tokens"], -(r["open"] + r["done"]), r["group"]))

	# Agent split: combine sub-agent token-ledger.jsonl runs + session-stats.jsonl sessions/agents
	agents_map = {}

	def _agent_row(agent_key, model_name):
		key = (agent_key, model_name or "")
		return agents_map.setdefault(key, {
			"agent": agent_key,
			"model": model_name or "",
			"daily_tokens": 0,
			"weekly_tokens": 0,
			"daily_runs": 0,
			"weekly_runs": 0,
		})

	for r in M._jsonl(M.LEDGER):
		ts = M._epoch(r.get("time"))
		if ts is None or ts < week_lo or ts >= hi:
			continue
		name = r.get("kind") or r.get("agent") or "agent"
		model = r.get("model_id") or r.get("model") or ""
		tok = int(M._num(r.get("tokens")))
		row = _agent_row(name, model)
		row["weekly_tokens"] += tok
		row["weekly_runs"] += 1
		if ts >= day_lo:
			row["daily_tokens"] += tok
			row["daily_runs"] += 1

	for r in stats_rows:
		ts = M._utc_epoch(r.get("start"))
		if ts is None or ts < week_lo or ts >= hi:
			continue
		prov = r.get("provider") or "claude"
		kind = r.get("kind") or "session"
		label = f"{prov} ({kind})"
		model = r.get("model") or ""
		fresh = int(M._num(r.get("fresh"))) or int(M._num(r.get("input")) + M._num(r.get("cache_creation")) + M._num(r.get("output")))
		row = _agent_row(label, model)
		row["weekly_tokens"] += fresh
		row["weekly_runs"] += 1
		if ts >= day_lo:
			row["daily_tokens"] += fresh
			row["daily_runs"] += 1

	by_agent = sorted(agents_map.values(), key=lambda r: (-r["weekly_tokens"], -r["daily_tokens"], r["agent"]))[:50]

	return {
		"windows": {
			"daily": {
				"fresh": int(ov_day.get("fresh", 0)),
				"total_in": int(ov_day.get("in", 0)),
				"est_usd": round(float(ov_day.get("est_usd", 0.0)), 2),
				"sessions": int(ov_day.get("sessions", 0)),
				"agents": int(ov_day.get("agents", 0)),
			},
			"weekly": {
				"fresh": int(ov_week.get("fresh", 0)),
				"total_in": int(ov_week.get("in", 0)),
				"est_usd": round(float(ov_week.get("est_usd", 0.0)), 2),
				"sessions": int(ov_week.get("sessions", 0)),
				"agents": int(ov_week.get("agents", 0)),
			},
		},
		"by_task_group": by_task_group[:50],
		"by_agent": by_agent,
	}


_HOURLY_CACHE = {}


def _iso_to_utc_epoch(s):
	if not s:
		return None
	raw = str(s).strip()
	import calendar
	for fmt, n in (("%Y-%m-%dT%H:%M:%S", 19), ("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%dT%H:%M", 16), ("%Y-%m-%d %H:%M", 16)):
		if len(raw) >= n:
			try:
				return float(calendar.timegm(time.strptime(raw[:n], fmt)))
			except ValueError:
				pass
	return None


def _collect_hourly_tokens_24h(stats_rows, now=None, window_days=1):
	"""Return hourly token buckets for a trailing window, cached per range for dashboard refreshes."""
	now_ts = time.time() if now is None else float(now)
	window_days = max(1, int(window_days))
	hour_count = window_days * 24
	cache = _HOURLY_CACHE.get(window_days)
	if now is None and cache and (now_ts - cache["ts"]) < 15.0:
		return cache["data"]

	end_hour = int(now_ts // 3600) * 3600
	start_hour = end_hour - (hour_count - 1) * 3600

	def _empty_buckets():
		out = {}
		for i in range(hour_count):
			h = start_hour + i * 3600
			out[h] = {
				"epoch": h,
				"hour": time.strftime("%H:00", time.localtime(h)),
				"iso": time.strftime("%Y-%m-%dT%H:00Z", time.gmtime(h)),
				"input": 0,
				"cache_creation": 0,
				"output": 0,
				"cache_read": 0,
				"fresh": 0,
				"requests": 0,
			}
		return out

	by_prov = {"all": _empty_buckets(), "claude": _empty_buckets(), "gemini": _empty_buckets(), "gpt": _empty_buckets()}

	def _add(prov, ts_epoch, inp, cc, out, cr, reqs=1):
		if ts_epoch is None:
			return
		h = int(ts_epoch // 3600) * 3600
		p = str(prov or "claude").lower()
		if p not in by_prov:
			by_prov[p] = _empty_buckets()
		inp, cc, out, cr, reqs = int(inp or 0), int(cc or 0), int(out or 0), int(cr or 0), int(reqs or 0)
		for key in ("all", p):
			b = by_prov[key].get(h)
			if b is None:
				continue
			b["input"] += inp
			b["cache_creation"] += cc
			b["output"] += out
			b["cache_read"] += cr
			b["fresh"] += inp + cc + out
			b["requests"] += reqs

	parsed_paths = set()
	try:
		sessions = P.discover_sessions(M.PROJECT)
	except Exception:
		sessions = []

	for s in sessions:
		s_prov = s.get("provider") or "claude"
		for path, _kind in s.get("files") or []:
			try:
				if os.path.getmtime(path) < start_hour - 3600:
					continue
			except OSError:
				continue
			parsed_paths.add(os.path.abspath(path))
			fmt = P.detect_transcript_format(path)
			try:
				if fmt in ("antigravity", "gemini-cli", "codex"):
					parser = {
						"antigravity": P.parse_antigravity_transcript,
						"gemini-cli": P.parse_gemini_cli_transcript,
						"codex": P.parse_codex_transcript,
					}[fmt]
					for ev in parser(path):
						if ev.get("kind") == "request":
							_add(s_prov, _iso_to_utc_epoch(ev.get("ts")),
							     ev.get("input"), ev.get("cache_creation"),
							     ev.get("output"), ev.get("cache_read"), 1)
				else:
					seen = set()
					with open(path, encoding="utf-8", errors="replace") as f:
						for line in f:
							try:
								r = json.loads(line)
							except ValueError:
								continue
							if not isinstance(r, dict) or r.get("type") != "assistant":
								continue
							m = r.get("message") or {}
							mid = m.get("id")
							u = m.get("usage")
							if u and mid not in seen:
								seen.add(mid)
								_add(s_prov, _iso_to_utc_epoch(r.get("timestamp")),
								     u.get("input_tokens"), u.get("cache_creation_input_tokens"),
								     u.get("output_tokens"), u.get("cache_read_input_tokens"), 1)
			except Exception:
				continue

	# Fallback for stats_rows whose transcript file was not parsed on disk (e.g. synthetic fixtures or moved logs)
	for r in stats_rows or []:
		fp = r.get("file") or ""
		r_prov = r.get("provider") or "claude"
		if r_prov not in by_prov:
			by_prov[r_prov] = _empty_buckets()
		if fp and os.path.abspath(fp) in parsed_paths:
			continue
		if fp and os.path.abspath(os.path.join(M.PROJECT, fp)) in parsed_paths:
			continue
		st_ep = _iso_to_utc_epoch(r.get("start"))
		if st_ep is None and r.get("start"):
			try:
				st_ep = float(M._utc_epoch(r.get("start")))
			except Exception:
				st_ep = None
		if st_ep is not None and st_ep >= start_hour:
			r_in = r.get("input")
			r_cc = r.get("cache_creation")
			r_out = r.get("output")
			if r_in is None and r_cc is None and r_out is None and r.get("fresh"):
				r_in = r.get("fresh")
			_add(r_prov, st_ep, r_in, r_cc, r_out, r.get("cache_read"), r.get("requests") or 1)

	ordered = {p: [bm[start_hour + i * 3600] for i in range(hour_count)] for p, bm in by_prov.items()}
	res = (ordered["all"], ordered)
	if now is None:
		_HOURLY_CACHE[window_days] = {"ts": now_ts, "data": res}
	return res


_PROV_LABELS = {"all": "All providers", "claude": "Claude Code", "gemini": "Gemini", "gpt": "OpenAI / GPT"}


def _render_token_chart_24h(buckets_by_prov, e, chart_id="chart", range_label="last 24 hours", include_provider_select=True):
	"""Render a range-specific SVG stacked bar chart while retaining shared provider and series controls."""
	if isinstance(buckets_by_prov, list):
		buckets_by_prov = {"all": buckets_by_prov}
	if not buckets_by_prov or not buckets_by_prov.get("all"):
		return "", f"<p class='muted'>No token usage in {e(range_label)}</p>"

	prov_keys = ["all"] + [p for p in ("claude", "gemini", "gpt") if p in buckets_by_prov]
	for p in sorted(buckets_by_prov):
		if p not in prov_keys:
			prov_keys.append(p)

	def _build_svg(buckets, include_cache):
		w, h = 720, 172
		pad_l, pad_r, pad_t, pad_b = 46, 12, 12, 26
		plot_w = w - pad_l - pad_r
		plot_h = h - pad_t - pad_b
		vals = [
			(b.get("input") or 0) + (b.get("cache_creation") or 0) + (b.get("output") or 0) + ((b.get("cache_read") or 0) if include_cache else 0)
			for b in buckets
		]
		ymax = max(vals) if any(vals) else 1000
		grid = []
		for frac in (0.0, 0.5, 1.0):
			y = pad_t + plot_h * (1.0 - frac)
			yv = int(round(ymax * frac))
			grid.append(f"<line x1='{pad_l}' y1='{y:.1f}' x2='{w - pad_r}' y2='{y:.1f}' stroke='#2b313f' stroke-dasharray='2,3'/>")
			grid.append(f"<text x='{pad_l - 6}' y='{y + 3:.1f}' text-anchor='end' fill='#8b949e' font-size='10'>{e(_fmt_k(yv))}</text>")
		slot_w = plot_w / float(len(buckets))
		bar_w = max(6.0, slot_w - 6.0)
		bars = []
		labels = []
		for idx, b in enumerate(buckets):
			x = pad_l + idx * slot_w + (slot_w - bar_w) / 2.0
			segs = []
			if include_cache:
				segs.append(("cache_read", b.get("cache_read") or 0, "#d29922"))
			segs.append(("input", b.get("input") or 0, "#58a6ff"))
			segs.append(("cache_creation", b.get("cache_creation") or 0, "#a371f7"))
			segs.append(("output", b.get("output") or 0, "#3fb950"))
			tip = (
				f"{b.get('hour', '')} ({b.get('requests', 0)} reqs)\n"
				f"Input: {_fmt_k(b.get('input') or 0)} · Cache create: {_fmt_k(b.get('cache_creation') or 0)}\n"
				f"Output: {_fmt_k(b.get('output') or 0)} · Cache read: {_fmt_k(b.get('cache_read') or 0)}"
			)
			cur_y = pad_t + plot_h
			group_rects = []
			for _name, val, color in segs:
				if val <= 0:
					continue
				sh = max(1.5, (val / float(ymax)) * plot_h)
				cur_y -= sh
				group_rects.append(f"<rect x='{x:.1f}' y='{cur_y:.1f}' width='{bar_w:.1f}' height='{sh:.1f}' fill='{color}' rx='1.5'/>")
			if not group_rects:
				group_rects.append(f"<rect x='{x:.1f}' y='{pad_t + plot_h - 1.5:.1f}' width='{bar_w:.1f}' height='1.5' fill='#2b313f'/>")
			bars.append(f"<g><title>{e(tip)}</title>{''.join(group_rects)}</g>")
			if idx % max(1, len(buckets) // 6) == 0 or idx == len(buckets) - 1:
				lx = x + bar_w / 2.0
				labels.append(f"<text x='{lx:.1f}' y='{h - 6}' text-anchor='middle' fill='#8b949e' font-size='10'>{e(b.get('hour', ''))}</text>")
		return (
			f"<svg viewBox='0 0 {w} {h}' style='width:100%;height:auto;display:block' role='img' aria-label='Token usage {e(range_label)}'>"
			f"{''.join(grid)}{''.join(bars)}{''.join(labels)}</svg>"
		)

	opts = []
	views = []
	for p in prov_keys:
		buckets = buckets_by_prov[p]
		tot_in = sum(b.get("input") or 0 for b in buckets)
		tot_cc = sum(b.get("cache_creation") or 0 for b in buckets)
		tot_out = sum(b.get("output") or 0 for b in buckets)
		tot_cr = sum(b.get("cache_read") or 0 for b in buckets)
		tot_req = sum(b.get("requests") or 0 for b in buckets)
		lbl = _PROV_LABELS.get(p, p.capitalize())
		opts.append(f"<option value='{e(p)}'>{e(lbl)}{f' ({tot_req})' if p != 'all' and tot_req else ''}</option>")
		# Prepare HTML outside f-string expressions for Python 3.8 through 3.11.
		creation_legend = f'<span><i style="background:#a371f7"></i>Cache create <b>{_fmt_k(tot_cc)}</b></span>' if tot_cc else ""
		legend = (
			"<div class='chart-legend'>"
			f"<span><i style='background:#58a6ff'></i>Input <b>{_fmt_k(tot_in)}</b></span>"
			f"<span><i style='background:#3fb950'></i>Output <b>{_fmt_k(tot_out)}</b></span>"
			f"{creation_legend}"
			f"<span><i style='background:#d29922'></i>Cache read <b>{_fmt_k(tot_cr)}</b></span>"
			f"<span class='muted'>{tot_req:,} reqs</span>"
			"</div>"
		)
		disp = "" if p == "all" else " style='display:none'"
		id_prefix = "smk-chart" if chart_id == "chart" else f"smk-chart-{e(chart_id)}"
		fresh_id = f' id="{id_prefix}-fresh"' if p == "all" else ""
		all_id = f' id="{id_prefix}-all"' if p == "all" else ""
		views.append(
			f"<div class='chart-prov-view' data-chart-prov='{e(p)}'{disp}>"
			f"<div class='chart-mode-fresh'{fresh_id}>{_build_svg(buckets, False)}</div>"
			f"<div class='chart-mode-all'{all_id} style='display:none'>{_build_svg(buckets, True)}</div>"
			f"{legend}"
			f"</div>"
		)
	select_html = f"<select id='smk-chart-provider' class='chart-select' aria-label='Filter token chart by provider'>{''.join(opts)}</select>" if include_provider_select else ""
	return select_html, f"<div class='chart-wrap'>{''.join(views)}</div>"


_TOKEN_CHART_RANGES = (("24h", "24 hours", 1), ("weekly", "Weekly", 7), ("2weeks", "2 weeks", 14), ("monthly", "Monthly", 30))


def _rollup_token_buckets(buckets, days):
	"""Aggregate the trailing hourly buckets into daily bars for longer chart ranges."""
	window = list(buckets or [])[-int(days) * 24:]
	if days == 1:
		return window
	rolled = []
	for start in range(0, len(window), 24):
		group = window[start:start + 24]
		if not group:
			continue
		row = {"epoch": group[0].get("epoch"), "hour": time.strftime("%b %d", time.localtime(group[0].get("epoch") or 0))}
		for key in ("input", "cache_creation", "output", "cache_read", "fresh", "requests"):
			row[key] = sum(int(b.get(key) or 0) for b in group)
		rolled.append(row)
	return rolled


def _render_token_chart_ranges(buckets_by_prov, e, chart_key, default_range, include_provider_select=False):
	"""Render selectable hourly/daily chart views with the requested range selected by default."""
	select_id = "smk-chart-range-" + chart_key
	select = "<select id='%s' class='chart-select chart-range-select' data-chart-range-select='%s' aria-label='%s token usage range'>%s</select>" % (
		e(select_id), e(chart_key), e(chart_key.title()), "".join(
			"<option value='%s'%s>%s</option>" % (e(key), " selected" if key == default_range else "", e(label))
			for key, label, _days in _TOKEN_CHART_RANGES
		))
	provider_select = ""
	views = []
	for key, label, days in _TOKEN_CHART_RANGES:
		rolled = {prov: _rollup_token_buckets(rows, days) for prov, rows in (buckets_by_prov or {}).items()}
		range_dom_id = "chart" if chart_key == "upper" and key == "24h" else chart_key + "-" + key
		this_select, chart_html = _render_token_chart_24h(
			rolled, e, chart_id=range_dom_id, range_label=label,
			include_provider_select=include_provider_select and key == "24h",
		)
		if this_select:
			provider_select = this_select
		display = "" if key == default_range else " style='display:none'"
		views.append("<div class='chart-range-view' data-chart-range='%s'%s>%s</div>" % (e(key), display, chart_html))
	return provider_select, select, "<div class='chart-range-group' data-chart-group='%s'>%s</div>" % (e(chart_key), "".join(views))


def _active_agent_stats(agents, rows):
	"""Attach at most one recording to each live registration. Historical rows still feed the charts."""
	if not agents:
		return {}
	by_id = {e["agent_id"]: name for name, e in agents.items() if e.get("agent_id")}
	latest = {}
	for row in rows:
		kind = row.get("kind") or ""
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
	return {name: pair[1] for name, pair in latest.items()}


def collect_snapshot():
	"""Assemble live project snapshot from master.json, procs.json, ledger.jsonl, file-locks.json, and session-stats.jsonl."""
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
		procs.append({
			"kind": e.get("kind", "proc"),
			"name": e.get("agent") or str(e.get("pid") or ""),
			"owner": e.get("owner") or "",
			"state": st,
			"what": e.get("what") or "",
			"status": e.get("status") or "",
		})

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

	mc = M.CONFIG.get("main_context") if isinstance(M.CONFIG.get("main_context"), dict) else {}
	lim = P.resolve_provider_limits(mc, defaults={"soft": 200000, "hard": 300000})

	cc = M.CONFIG.get("context_cap") if isinstance(M.CONFIG.get("context_cap"), dict) else {}
	def _subagent_cap(prov_name):
		base_cap = int(cc.get("tokens") or 150000)
		bp_cfg = cc.get("by_provider") if isinstance(cc.get("by_provider"), dict) else {}
		p_cfg = bp_cfg.get(prov_name) if isinstance(bp_cfg.get(prov_name), dict) else {}
		return int(p_cfg.get("tokens") or base_cap)

	agent_stats = _active_agent_stats(active_agents, stats_rows)
	subagent_contexts = []
	for name in active_agents:
		r = agent_stats.get(name, {})
		prov = r.get("provider") or latest_prov or lock.get("provider") or "claude"
		cap = _subagent_cap(prov)
		last_c = int(r.get("last_context") or r.get("peak_context") or 0)
		peak_c = int(r.get("peak_context") or last_c)
		subagent_contexts.append({
			"name": name[:48],
			"provider": prov,
			# Only show observed settings. Brief defaults may differ from the actual run.
			"model": "" if r.get("model") in ("?", "gpt", "unknown") else r.get("model") or "",
			"effort": r.get("effort") or r.get("reasoning_effort") or "",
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

	file_locks = M.read_file_locks(prune=True) if hasattr(M, "read_file_locks") else {}
	inbox_posts, inbox_cur = M.read_inbox() if hasattr(M, "read_inbox") else ([], 0)
	inbox_unread = max(0, len(inbox_posts) - int(inbox_cur or 0))
	usage_reports = _collect_window_breakdowns(stats_rows)

	token_usage_30d_all, token_usage_30d_by_prov = _collect_hourly_tokens_24h(stats_rows, window_days=30)
	hourly_all = token_usage_30d_all[-24:]
	hourly_by_prov = {prov: buckets[-24:] for prov, buckets in token_usage_30d_by_prov.items()}
	master_prov = lock.get("provider") or latest_prov or ""
	observed_acts = [k for k, _ in sorted(by_activity.items(), key=lambda kv: -kv[1])]
	general_settings = _read_general_settings(master_provider=master_prov, extra_activities=observed_acts)
	sqlite_stats = _collect_sqlite_stats()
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
			"subagents": subagent_contexts,
		},
		"totals": {
			"transcripts": len(stats_rows),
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
		"file_locks": file_locks,
		"sqlite": sqlite_stats,
	}


def _fmt_k(n):
	if n >= 1_000_000:
		return f"{n / 1_000_000:.2f}M"
	if n >= 1_000:
		return f"{n / 1_000:.0f}k"
	return str(int(n))


def _fmt_bytes(n):
	n = float(n or 0)
	if n < 1024:
		return f"{int(n)} B"
	for unit in ("KB", "MB", "GB", "TB"):
		n /= 1024.0
		if n < 1024.0 or unit == "TB":
			return f"{n:.2f} {unit}" if n < 10 else (f"{n:.1f} {unit}" if n < 100 else f"{n:.0f} {unit}")
	return f"{n:.1f} TB"


def _fmt_ms(ms):
	if ms is None:
		return "—"
	v = float(ms)
	if v < 10.0:
		return f"{v:.2f} ms"
	if v < 100.0:
		return f"{v:.1f} ms"
	return f"{v:.0f} ms"


def _fmt_dur(sec):
	if TP is not None:
		return TP.format_duration(sec)
	if sec is None:
		return "—"
	s = int(abs(sec))
	if s < 60:
		return f"{s}s"
	h, rem = divmod(s, 3600)
	m = rem // 60
	return (f"{h}h {m}m" if h else f"{m}m")


def _recorded_session_timing(row):
	"""Older stats rows contain a span only. Never infer activity from that span."""
	start = row.get("start")
	start = start.strip() if isinstance(start, str) else ""
	def seconds(key):
		try:
			value = int(row.get(key))
			return value if value >= 0 else None
		except (TypeError, ValueError, OverflowError):
			return None
	duration_s = seconds("duration_s") or None
	active_s = seconds("active_s")
	basis = row.get("active_basis")
	if basis not in ("turns", "partial", "estimate") or active_s is None or duration_s is None or active_s > duration_s:
		active_s, basis = None, ""
	return {"start": start, "duration_s": duration_s, "active_s": active_s, "active_basis": basis}


def _active_time(row):
	suffix = {"partial": " (so far)", "estimate": " (est.)"}.get(row.get("active_basis"), "")
	return _fmt_dur(row.get("active_s")) + suffix


def _render_task_cards(tasks_detail, fallback_open_tasks, e, closable=False, resettable=False):
	if not tasks_detail:
		if not fallback_open_tasks:
			return "<p class='muted'>No open tasks</p>"
		return "<ul>" + "".join(f"<li>{e(t)}</li>" for t in fallback_open_tasks) + "</ul>"

	items = []
	for t in tasks_detail:
		tid = t.get("id", t.get("task_id", ""))
		title = t.get("title") or ""
		state = t.get("state") or "idle"
		state_label = state.replace("_", " ").upper()
		imp = (t.get("importance") or "medium").lower()
		imp_label = imp.upper()
		pct = max(0, min(100, int(t.get("progress_pct") or 0)))
		est = t.get("est_seconds")
		init_est = t.get("initial_est_seconds")
		elapsed = t.get("elapsed_seconds") or 0
		rem = t.get("remaining_seconds")
		overdue = bool(t.get("overdue"))
		eta_disp = t.get("eta_display") or "—"
		updated_by = t.get("updated_by") or ""
		progress_source = t.get("progress_source") or "none"
		progress_label = "reported" if progress_source == "explicit" else ("estimate-derived" if progress_source == "time" else "")
		note = t.get("note") or t.get("task") or ""

		if overdue or state == "failed":
			bar_cls = "danger"
		elif state == "blocked":
			bar_cls = "warn"
		elif state in ("done", "review"):
			bar_cls = "ok"
		elif state == "in_progress":
			bar_cls = "accent"
		else:
			bar_cls = "idle"

		est_txt = _fmt_dur(est) if est is not None else "no est"
		if init_est is not None and est is not None and init_est != est:
			est_txt += f" (was {_fmt_dur(init_est)})"

		pct_text = "—" if progress_source == "none" and not pct else f"{pct}%"
		progress_meta = f" <span class='muted'>({progress_label})</span>" if progress_label else ""
		project = t.get("project") or ""
		meta_parts = [e(project or "Unassigned"), f"<b id='task-progress-label-{e(str(tid))}'>{pct_text}</b>{progress_meta}", f"Est {est_txt}"]
		if state == "idle":
			meta_parts.append("Not started")
		elif state == "done":
			meta_parts.append(f"Actual {_fmt_dur(elapsed)}")
		else:
			meta_parts.append(f"Elapsed {_fmt_dur(elapsed)}")
			if overdue and rem is not None:
				meta_parts.append(f"<span class='overdue'>Overdue +{_fmt_dur(abs(rem))}</span>")
			elif rem is not None:
				meta_parts.append(f"Rem {_fmt_dur(rem)}")
			if eta_disp and eta_disp != "—":
				meta_parts.append(f"ETA <b>{e(eta_disp)}</b>")
		if updated_by:
			meta_parts.append(f"by {e(updated_by)}")

		comp_model = str(t.get("completed_model") or "").strip()
		comp_prov = str(t.get("completed_provider") or "").strip()
		tok_total = int(t.get("tokens_total") or 0)
		tok_fresh = t.get("tokens_fresh")
		tok_out = t.get("tokens_output")
		tok_src = str(t.get("tokens_source") or "none")
		tok_usd = float(t.get("tokens_est_usd") or 0.0)
		tok_models = t.get("tokens_models") or {}
		tok_k = int(t.get("tokens_session_tasks") or 0)
		named_m_cnt = len([m for m in tok_models.keys() if m and m != "?"])

		model_pill_html = ""
		contributing = t.get("models") or []
		if contributing:
			model_pill_html = "".join(f"<span class='pill pill-model'>{e((m.get('provider') + ':' if m.get('provider') else '') + m.get('model', ''))}</span>" for m in contributing)
		if comp_model:
			if not contributing:
				m_label = f"{comp_model} +{named_m_cnt - 1}" if named_m_cnt > 1 else comp_model
				m_tip_parts = [f"Model: {comp_model}"]
				if comp_prov:
					m_tip_parts.append(f"provider: {comp_prov}")
				if named_m_cnt > 1:
					m_tip_parts.append("models: " + ", ".join(f"{m} ({_fmt_k(v)})" for m, v in sorted(tok_models.items(), key=lambda kv: -kv[1]) if m != "?"))
				model_pill_html += f"<span class='pill pill-model' title='{e(' · '.join(m_tip_parts))}'>{e(m_label)}</span>"
		quality_pill = f"<span class='pill'>Q: {e(str(t['quality']))}/5</span>" if t.get("quality") is not None else ""
		complexity_pill = f"<span class='pill'>{e(str(t['complexity']).replace('_', ' '))}</span>" if t.get("complexity") else ""

		ov_prov = str(t.get("override_provider") or "").strip()
		ov_model = str(t.get("override_model") or "").strip()
		override_pill_html = ""
		if (ov_prov or ov_model) and state != "done":
			ov_lbl = " / ".join(x for x in (ov_prov, ov_model) if x)
			override_pill_html = (
				f"<span class='pill pill-override' title='Explicit provider/model override: {e(ov_lbl)}'>"
				f"Override: {e(ov_lbl)}</span>"
			)

		if tok_total > 0:
			is_est = tok_src in ("session", "session-share")
			tok_prefix = "~" if is_est else ""
			tok_disp = f"{tok_prefix}{_fmt_k(tok_total)} tok"
			if tok_usd >= 0.005:
				tok_disp += f" (~${tok_usd:.2f})"
			tok_tip = [f"Total: {tok_prefix}{tok_total:,} tokens"]
			if tok_fresh is not None:
				tok_tip.append(f"fresh: {int(tok_fresh):,}")
			if tok_out is not None:
				tok_tip.append(f"output: {int(tok_out):,}")
			if tok_src == "ledger":
				tok_tip.append("source: recorded in ledger")
			elif tok_src == "session":
				tok_tip.append("source: completing session")
			elif tok_src == "session-share":
				tok_tip.append(f"source: 1/{tok_k} share of session {t.get('completed_session') or ''}".strip())
			src_tag = f" (1/{tok_k} sess)" if tok_src == "session-share" else (" (sess)" if tok_src == "session" else "")
			meta_parts.append(f"<span class='task-tok-chip' title='{e(' · '.join(tok_tip))}'><b>{e(tok_disp)}</b>{e(src_tag)}</span>")

		note_html = f"<div class='task-note muted'>{e(note)}</div>" if note else ""
		bar_w = pct
		action_btns_html = ""
		if closable and state != "done":
			next_imp_map = {"low": "medium", "medium": "high", "high": "critical", "critical": "critical"}
			next_imp = next_imp_map.get(imp, "high")
			start_dis = " disabled" if state == "in_progress" else ""
			start_title = (
				f"Task T{tid} is already in progress"
				if state == "in_progress"
				else f"Start task T{tid} now (marks in_progress and triggers master)"
			)
			prio_dis = " disabled" if imp == "critical" else ""
			prio_title = (
				f"Task T{tid} is already CRITICAL (max priority)"
				if imp == "critical"
				else f"Prioritize task T{tid} ({imp.upper()} -> {next_imp.upper()})"
			)
			action_btns_html = (
				f"<button type='button' class='item-start-btn' data-start-task='{e(str(tid))}'{start_dis} "
				f"title='{e(start_title)}' aria-label='Start task T{e(str(tid))}'>Start</button>"
				f"<button type='button' class='item-prio-btn' data-prio-task='{e(str(tid))}'{prio_dis} "
				f"title='{e(prio_title)}' aria-label='Prioritize task T{e(str(tid))}'>Prioritize</button>"
				f"<button type='button' class='item-close-btn' data-close-kind='task' data-close-id='{e(str(tid))}' "
				f"title='Close task T{e(str(tid))}' aria-label='Close task T{e(str(tid))}'>Close</button>"
			)
			if t.get("editable"):
				action_btns_html += f"<button type='button' class='item-prio-btn' data-edit-task='{e(str(tid))}' aria-label='Edit task T{e(str(tid))}'>Edit</button>"
		elif resettable and state == "done":
			action_btns_html = f"<button type='button' class='item-prio-btn' data-reset-task='{e(str(tid))}' aria-label='Reset task T{e(str(tid))}' title='Reopen this task'>Reset</button>"
		items.append(
			f"<div class='task-item clickable' role='button' tabindex='0' data-kind='task' data-project='{e(project)}' data-id='{e(str(tid))}' title='Click for task details'>"
			f"<div class='task-head'><span class='task-title'><b>T{e(str(tid))}</b> · {e(title)}</span>"
			f"<span class='pill-group'>{override_pill_html}{model_pill_html}{quality_pill}{complexity_pill}<span class='pill imp-{e(imp)}'>{e(imp_label)}</span><span class='pill pill-{e(state)}'>{e(state_label)}</span>{action_btns_html}</span></div>"
			f"<div class='meter'><div id='task-progress-bar-{e(str(tid))}' class='{bar_cls}' style='width:{bar_w}%'></div></div>"
			f"<div class='task-meta muted'>{' · '.join(meta_parts)}</div>"
			f"{note_html}"
			f"</div>"
		)
	return "".join(items)


def _render_question_cards(questions_detail, fallback_open_questions, e, closable=False):
	if not questions_detail:
		if not fallback_open_questions:
			return "<p class='muted'>No open questions</p>"
		return "<ul>" + "".join(f"<li>{e(q)}</li>" for q in fallback_open_questions) + "</ul>"

	items = []
	for q in questions_detail:
		qid = q.get("id", "")
		title = q.get("title") or ""
		status = (q.get("status") or "open").strip()
		st_cls = "blocked" if "asked" in status.lower() else "idle"
		default_txt = q.get("default") or ""
		meta = [f"Asked {q['asked']}"] if q.get("asked") else []
		if default_txt:
			meta.append(f"Default: {default_txt[:60]}")
		meta_html = f"<div class='task-meta muted'>{' · '.join(e(x) for x in meta)}</div>" if meta else ""
		close_btn_html = (
			f"<button type='button' class='item-close-btn' data-close-kind='question' data-close-id='{e(str(qid))}' "
			f"title='Close question Q{e(str(qid))}' aria-label='Close question Q{e(str(qid))}'>Close</button>"
			if closable else ""
		)
		items.append(
			f"<div class='task-item clickable' role='button' tabindex='0' data-kind='question' data-id='{e(str(qid))}' title='Click for question details'>"
			f"<div class='task-head'><span class='task-title'><b>Q{e(str(qid))}</b> · {e(title)}</span>"
			f"<span class='pill-group'><span class='pill pill-{st_cls}'>{e(status.upper())}</span>{close_btn_html}</span></div>"
			f"{meta_html}"
			f"</div>"
		)
	return "".join(items)


def _safe_json_for_script(obj):
	return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


_FAVICON_SVG = (
	'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
	'<rect width="64" height="64" rx="14" fill="#0f1117"/>'
	'<rect x="4" y="4" width="56" height="56" rx="11" fill="none" stroke="#2b313f" stroke-width="2"/>'
	'<rect x="13" y="34" width="9" height="17" rx="2.5" fill="#58a6ff"/>'
	'<rect x="27" y="23" width="9" height="28" rx="2.5" fill="#3fb950"/>'
	'<rect x="41" y="14" width="9" height="37" rx="2.5" fill="#d29922"/>'
	'</svg>'
)
_FAVICON_DATA_URI = (
	"data:image/svg+xml,"
	+ _FAVICON_SVG.replace("%", "%25").replace("#", "%23").replace('"', "'").replace("<", "%3C").replace(">", "%3E")
)


def _load_favicon():
	"""Return (raw_bytes, mime_type, data_uri) from configured dashboard.favicon, kit favicon.png, or fallback SVG."""
	dcfg = M.CONFIG.get("dashboard") if isinstance(M.CONFIG.get("dashboard"), dict) else {}
	candidates = []
	if dcfg.get("favicon"):
		p = str(dcfg["favicon"])
		candidates.append(p if os.path.isabs(p) else os.path.join(M.PROJECT, p))
	candidates.append(os.path.join(KIT_DIR, "favicon.png"))
	for p in candidates:
		if os.path.isfile(p):
			try:
				with open(p, "rb") as f:
					raw = f.read()
				ext = os.path.splitext(p)[1].lower()
				mime = {".png": "image/png", ".ico": "image/x-icon", ".svg": "image/svg+xml"}.get(ext, "image/png")
				uri = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
				return raw, mime, uri
			except OSError:
				pass
	return _FAVICON_SVG.encode("utf-8"), "image/svg+xml; charset=utf-8", _FAVICON_DATA_URI


def _render_provider_model_availability(pc, e=html.escape):
	"""Render only provider models with an explicit availability signal."""
	m_details = pc.get("models_detail") or []
	m_spans = []
	for md in m_details:
		m_name = str(md.get("name") or "")
		if not m_name:
			continue
		if md.get("available") is True:
			m_spans.append(f"<span class='gs-model-tag'>{e(m_name)}</span>")
	if m_spans:
		return " · ".join(m_spans)
	if pc.get("is_local") and pc.get("model_discovery") == "empty":
		return "<span class='muted'>No models installed</span>"
	if pc.get("is_local") and pc.get("model_discovery") == "unavailable":
		return "<span class='muted'>Ollama model probe unavailable</span>"
	if pc.get("id") == "gpt":
		if pc.get("model_discovery") == "empty":
			return "<span class='muted'>No models listed by Codex</span>"
		return "<span class='muted'>Codex model probe unavailable</span>"
	return "<span class='muted'>Model availability not verified by this kit</span>"


def render_html(snap, auto_refresh=True, server_id=None):
	restart_button = (f'<button type="button" id="smk-restart" class="reset-btn" data-server="{html.escape(server_id)}" '
	                  'title="Restart the dashboard server with the latest code on disk">Restart</button>') if server_id else ""
	e = html.escape
	_fav_raw, fav_mime, fav_uri = _load_favicon()
	ctx = snap["context"]
	tot = snap["totals"]
	pct = min(100, int(ctx["last_tokens"] * 100 / max(ctx["hard"], 1)))
	bar_cls = "danger" if ctx["last_tokens"] >= ctx["hard"] else ("warn" if ctx["last_tokens"] >= ctx["soft"] else "ok")
	m = snap["master"]
	ctx_started = e(ctx.get("start") or "—")
	ctx_span = e(_fmt_dur(ctx.get("duration_s")))
	timing_title = ("Session span is the first-to-last recorded event and may include idle gaps. "
	                "Active time sums recorded turns through the last event. Estimates count gaps of five minutes or less. "
	                "A dash means insufficient timing data.")

	prov_rows = "".join(
		f"<tr class='data-row' data-prov='{e(p)}' data-sessions='{v['sessions']}' data-fresh='{v['fresh']}' data-total-in='{v['total_in']}' data-usd='{v['est_usd']:.6f}'><td>{e(p)}</td><td>{v['sessions']}</td><td>{_fmt_k(v['fresh'])}</td><td>{_fmt_k(v['total_in'])}</td><td>${v['est_usd']:.2f}</td></tr>"
		for p, v in sorted(snap["by_provider"].items())
	) or "<tr><td colspan='5'>No transcript data yet</td></tr>"

	max_act = max([v for _, v in snap["by_activity"]] + [1])
	act_rows = "".join(
		f"<div class='bar-row'><span class='lbl'>{e(k)}</span>"
		f"<div class='bar-wrap'><div class='bar' style='width:{max(2, int(v * 100 / max_act))}%'></div></div>"
		f"<span class='val'>{_fmt_k(v)}</span></div>"
		for k, v in snap["by_activity"]
	) or "<p class='muted'>No activity stats recorded yet.</p>"

	sub_ctxs = ctx.get("subagents") or []
	if sub_ctxs:
		sub_rows = []
		for sc in sub_ctxs:
			sc_pct = min(100, max(0, int(sc.get("pct") or 0)))
			sc_cap = int(sc.get("cap") or 150000)
			sc_soft = int(sc.get("soft") or int(sc_cap * 0.75))
			sc_last = int(sc.get("last_tokens") or 0)
			sc_peak = int(sc.get("peak_tokens") or sc_last)
			sc_cls = "danger" if sc_last >= sc_cap else ("warn" if sc_last >= sc_soft else "ok")
			sc_st = (sc.get("state") or "RECORDED").upper()
			sc_pill = "in_progress" if sc_st == "RUNNING" else "idle"
			sc_started = e(sc.get("start") or "—")
			sc_span = e(_fmt_dur(sc.get("duration_s")))
			sc_meta = " · ".join(x for x in (sc.get("provider"), sc.get("model")) if x)
			if sc.get("effort"):
				sc_meta += f" · effort {sc['effort']}"
			peak_note = f" (peak {_fmt_k(sc_peak)})" if sc_peak > sc_last else ""
			sc_meta_html = f' <span class="muted">{e(sc_meta)}</span>' if sc_meta else ""
			sub_rows.append(
				f"<div class='subctx-row' data-state='{e(sc_st)}'>"
				f"<div class='subctx-head'><span><b>{e(sc.get('name') or 'agent')}</b>"
				f"{sc_meta_html}</span>"
				f"<span><span class='muted'>{_fmt_k(sc_last)} / {_fmt_k(sc_cap)}{peak_note}</span> "
				f"<span class='pill pill-{sc_pill}'>{e(sc_st)}</span></span></div>"
				f"<div class='muted' title='{e(timing_title)}'>Started {sc_started} · Session span {sc_span} · Active {_active_time(sc)}</div>"
				f"<div class='meter meter-sm'><div class='{sc_cls}' style='width:{max(2, sc_pct) if sc_last else 0}%'></div></div>"
				f"</div>"
			)
		subctx_html = f"<div class='subctx-wrap'><div class='subctx-title muted'>Subagents ({len(sub_ctxs)})</div>{''.join(sub_rows)}</div>"
	else:
		subctx_html = "<div class='subctx-wrap muted' style='font-size:11px'>No running subagents</div>"

	task_projects = {t.get("project") or "" for t in snap.get("tasks_detail") or []}
	project_options = "".join(f'<option value="p:{e(name)}">{e(name or "Unassigned")}</option>'
	                          for name in sorted(task_projects, key=str.casefold))
	task_html = f"<div class='tasks-open-list'>{_render_task_cards(snap.get('tasks_detail') or [], snap['open_tasks'], e, closable=bool(auto_refresh))}</div>"
	chart_provider_select_html, chart_upper_range_select_html, chart_upper_html = _render_token_chart_ranges(snap.get("token_usage_30d_by_provider") or {}, e, "upper", "24h", include_provider_select=True)
	_, chart_lower_range_select_html, chart_lower_html = _render_token_chart_ranges(snap.get("token_usage_30d_by_provider") or {}, e, "lower", "weekly")
	recent_done = snap.get("recent_done_tasks") or []
	if recent_done:
		done_cards = _render_task_cards(recent_done, [], e, resettable=bool(auto_refresh))
		open_attr = " open" if not snap["open_tasks"] else ""
		task_html += (
			f"<details class='tasks-recent-details' data-details-id='tasks-recent'{open_attr} style='margin-top:12px'>"
			f"<summary class='muted tasks-recent-summary' style='cursor:pointer;font-size:12px'>Recently Completed ({len(recent_done)})</summary>"
			f"<div class='tasks-recent-list' style='margin-top:8px'>{done_cards}</div></details>"
		)
	q_html = _render_question_cards(snap.get("questions_detail") or [], snap["open_questions"], e, closable=bool(auto_refresh))
	improvement_notes_html = _render_improvement_notes(snap.get("improvement_notes_detail") or [], e, interactive=bool(server_id))
	try:
		task_cats = list(M._submod("ledger").T_CATEGORIES)
	except Exception:
		task_cats = list(M.CONFIG.get("task_categories") or ("code", "ui", "test", "docs", "ops", "kit"))
	embedded_data = _safe_json_for_script({
		"project": snap.get("project", ""),
		"project_key": hashlib.sha256(os.fsencode(os.path.realpath(M.PROJECT))).hexdigest()[:20],
		"tasks": (snap.get("tasks_detail") or []) + recent_done,
		"questions": snap.get("questions_detail") or [],
		"master": snap.get("master") or {},
		"general_settings": snap.get("general_settings") or {},
		"sqlite": snap.get("sqlite") or {},
		"has_task_progress": bool(TP is not None),
		"task_categories": task_cats,
		"auto_refresh": bool(auto_refresh),
		"refresh_seconds": int(snap.get("refresh_seconds") or 5),
	})
	gs = snap.get("general_settings") or _read_general_settings(m.get("provider"))
	gs_disabled = "" if auto_refresh else " disabled"
	gs_rows = []
	for pc in gs.get("providers_catalog") or []:
		chk = " checked" if pc.get("enabled") else ""
		master_pill = "<span class='pill pill-in_progress'>MASTER</span>" if pc.get("is_master") else ""
		avail_pill = "<span class='pill pill-done'>AVAILABLE</span>" if pc.get("detected") else "<span class='pill pill-idle'>NOT DETECTED</span>"
		q = pc.get("quota") or {}
		q_st = q.get("status") or "unknown"
		q_rem = q.get("remaining_pct")
		q_win = q.get("window") or ""
		q_plan = q.get("plan") or ""
		q_wins = q.get("windows") or []
		q_rec = q.get("recovered_note") or ""
		u24 = int(q.get("used_24h_tokens") or 0)
		u7 = int(q.get("used_7d_tokens") or 0)
		usd24 = float(q.get("used_24h_usd") or 0.0)
		usd7 = float(q.get("used_7d_usd") or 0.0)
		is_active = bool(pc.get("is_master") or pc.get("enabled") or pc.get("detected") or (q_rem is not None) or (u7 > 0))
		if q_rem is not None:
			used_pct = round(max(0.0, min(100.0, 100.0 - float(q_rem))), 1)
			bar_w = max(2.0, used_pct) if used_pct > 0 else 0
			bar_cls_q = "danger" if q_st == "exhausted" else ("warn" if q_st == "low" else "ok")
			if q_st == "exhausted":
				q_lbl = f"EXHAUSTED ({used_pct:.0f}% used)"
				quota_pill = f"<span class='pill pill-failed' title='{e(q.get('detail') or '')}'>{e(q_lbl)}</span>"
			elif q_st == "low":
				q_lbl = f"LOW ({used_pct:.0f}% used)"
				quota_pill = f"<span class='pill pill-blocked' title='{e(q.get('detail') or '')}'>{e(q_lbl)}</span>"
			else:
				q_lbl = f"{used_pct:.0f}% used"
				quota_pill = f"<span class='pill pill-done' title='{e(q.get('detail') or '')}'>{e(q_lbl)}</span>"
			q_meta = [f"<b>{used_pct:.0f}%</b> used · <b>{float(q_rem):.0f}%</b> left"]
			if len(q_wins) > 1:
				q_meta.append(" / ".join(f"{e(w.get('window') or '')}: {float(w.get('used_pct') or 0):.0f}%" for w in q_wins))
			elif q_win:
				q_meta.append(f"Window: {e(q_win)}")
			if q_plan:
				q_meta.append(f"Plan: {e(q_plan)}")
			if q.get("resets_at"):
				q_meta.append(f"Resets: {e(q['resets_at'])}")
			if u7 > 0:
				q_meta.append(f"7d: {_fmt_k(u7)} (${usd7:.2f})")
			if q.get("source"):
				q_meta.append(e(q["source"]))
		else:
			bar_w = 0
			bar_cls_q = "idle"
			q_lbl = f"7d: {_fmt_k(u7)}" if u7 > 0 else "NO LIMIT SET"
			quota_pill = f"<span class='pill pill-idle' title='{e(q.get('detail') or 'No quota signal')}'>{e(q_lbl)}</span>"
			q_meta = [f"24h: {_fmt_k(u24)} (${usd24:.2f})", f"7d: {_fmt_k(u7)} (${usd7:.2f})"]
			if q_rec:
				q_meta.append(e(q_rec))
		quota_btn = (
			f"<button type='button' class='gs-quota-btn' data-gs-quota-prov='{e(pc['id'])}' "
			f"title='Set or clear used/remaining quota for {e(pc['label'])}'>Set Quota</button>"
			if auto_refresh else ""
		)
		p_acts = pc.get("activities") or []
		p_instr = str(pc.get("instructions") or "").strip()
		p_complexity = str(pc.get("complexity") or "")
		has_rules = bool(p_acts or p_instr or p_complexity)
		tasks_lbl = f"Tasks ({len(p_acts)})" if p_acts else ("Tasks ·" if p_instr or p_complexity else "Tasks")
		tasks_btn = (
			f"<button type='button' class='gs-quota-btn gs-tasks-btn{' active' if has_rules else ''}' "
			f"data-gs-tasks-prov='{e(pc['id'])}' "
			f"title='Configure sub-agent task activities and instructions for {e(pc['label'])}'>{e(tasks_lbl)}</button>"
			if auto_refresh else ""
		)
		rule_parts = [f"<span class='gs-act-chip'>{e(a)}</span>" for a in p_acts]
		if p_complexity:
			rule_parts.append(f"<span class='gs-cplx-chip'>Complexity: {e(_COMPLEXITY_LABELS.get(p_complexity, p_complexity))}</span>")
		if p_instr:
			short_instr = p_instr if len(p_instr) <= 90 else (p_instr[:87] + "...")
			rule_parts.append(f"<span class='gs-rule-note' title='{e(p_instr)}'>&ldquo;{e(short_instr)}&rdquo;</span>")
		rules_line = (
			f"<span class='gs-prov-rules' data-gs-rules-prov='{e(pc['id'])}'>{''.join(rule_parts)}</span>"
			if rule_parts else
			f"<span class='gs-prov-rules muted' data-gs-rules-prov='{e(pc['id'])}' style='display:none'></span>"
		)
		models_html = _render_provider_model_availability(pc, e)
		quota_bar_html = (
			f"<div class='gs-quota-meter'><div class='meter'><div class='{bar_cls_q}' style='width:{bar_w}%'></div></div>"
			f"<div class='gs-quota-meta muted'>{' · '.join(q_meta)}</div></div>"
		)
		quality = pc.get("quality_summary") or {}
		quality_line = ""
		if quality.get("count"):
			avg = quality.get("avg_quality")
			conf = quality.get("latest_confidence") or "unknown"
			note = (quality.get("confidence_notes") or [""])[-1]
			quality_line = f"<div class='gs-prov-models muted'>Quality: {e(f'{avg:.1f}/5' if avg is not None else 'unrated')} · {int(quality['count'])} tasks · confidence {e(conf)}{(' — ' + e(note)) if note else ''}</div>"
		gs_rows.append(
			f"<div class='gs-prov-row' data-gs-active='{'1' if is_active else '0'}' data-gs-prov-row='{e(pc['id'])}'>"
			f"<input type='checkbox' id='smk-gs-cb-{e(pc['id'])}' name='gs_prov_{e(pc['id'])}' data-gs-prov='{e(pc['id'])}'{chk}{gs_disabled}>"
			f"<label class='gs-prov-info' for='smk-gs-cb-{e(pc['id'])}'><span class='gs-prov-head'><b>{e(pc['label'])}</b>"
			f"<span class='pill-group'>{master_pill}{avail_pill}{quota_pill}{tasks_btn}{quota_btn}</span></span>"
			f"<span class='gs-prov-models muted'>{models_html}</span>"
			f"{quality_line}"
			f"{quota_bar_html}"
			f"{rules_line}</label></div>"
		)
	gs_prov_html = "".join(gs_rows)
	gs_enabled_labels = [pc["label"] for pc in (gs.get("providers_catalog") or []) if pc.get("enabled")]
	gs_warn_list = gs.get("quota_warnings") or []
	gs_warn_suffix = (" · ⚠ " + "; ".join(gs_warn_list)) if gs_warn_list else ""
	if gs.get("cross_provider_allowed"):
		gs_policy_cls = "gs-policy multi" + (" warn" if gs_warn_list else "")
		gs_policy_txt = f"Multi-provider enabled: master session can use models from {', '.join(gs_enabled_labels)}.{gs_warn_suffix}"
	else:
		gs_policy_cls = "gs-policy" + (" warn" if gs_warn_list else "")
		gs_policy_txt = f"Master provider only (default): using models from {', '.join(gs_enabled_labels) or gs.get('master_provider', 'master')}.{gs_warn_suffix}"
	qt = gs.get("quota_thresholds") or {"warn_below_pct": 20, "block_below_pct": 5, "skip_exhausted": True}
	qt_skip_chk = " checked" if qt.get("skip_exhausted", True) else ""
	gs_quota_cfg_html = (
		f"<div class='gs-quota-cfg'>"
		f"<label>Warn &le; <input id='smk-gs-warn-pct' type='number' min='0' max='100' step='1' value='{int(round(float(qt.get('warn_below_pct', 20))))}'{gs_disabled}>%</label>"
		f"<label>Skip &le; <input id='smk-gs-block-pct' type='number' min='0' max='100' step='1' value='{int(round(float(qt.get('block_below_pct', 5))))}'{gs_disabled}>%</label>"
		f"<label><input id='smk-gs-skip-ex' type='checkbox'{qt_skip_chk}{gs_disabled}> Auto-skip exhausted</label>"
		f"</div>"
	)
	gs_deleg_instr = str(gs.get("delegation_instructions") or "")
	gs_instr_save_btn = (
		"<button type='button' id='smk-gs-instr-save' class='gs-quota-btn'>Save instructions</button>"
		if auto_refresh else ""
	)
	gs_instr_html = (
		f"<div class='gs-instr-box'>"
		f"<div class='gs-instr-head'><label for='smk-gs-deleg-instr'>Sub-agent delegation instructions</label>{gs_instr_save_btn}</div>"
		f"<textarea id='smk-gs-deleg-instr' class='gs-instr-input' rows='2' maxlength='{_MAX_INSTRUCTIONS_LEN}' "
		f"placeholder='Optional free-text routing guidance (e.g. use GPT for backend coding/tests, Gemini for doc/image work)...'{gs_disabled}>{e(gs_deleg_instr)}</textarea>"
		f"</div>"
	)
	gs_reset_html = (
		"<div class='gs-actions'><button type='button' id='smk-gs-defaults' class='reset-btn' title='Apply sensible default task activities &amp; instructions to enabled non-master providers'>Load default tasks</button>"
		"<button type='button' id='smk-gs-reset' class='reset-btn'>Default (master only)</button>"
		"<span id='smk-gs-status' class='q-status'></span></div>"
		if auto_refresh else ""
	)
	add_task_btn_html = (
		'<button type="button" id="smk-add-task-btn" class="btn-add-task" '
		'title="Submit a new task for the master session to process &amp; decide">+ Add Task</button>'
		if auto_refresh else ""
	)
	fence_badge_html = f" · fence #{m['fence_token']}" if m.get("fence_token") else ""
	inbox_unread = int(m.get("inbox_unread") or 0)
	inbox_badge_html = (
		f" · <span style='color:var(--accent)'>Inbox: <b>{inbox_unread}</b> unread</span>"
		if inbox_unread else ""
	)
	proc_rows = "".join(
		f"<tr class='data-row' data-state='{e((p['state'] or '').upper())}'><td>{e(p['kind'])}</td><td>{e(p['name'])}</td><td>{e(p['state'])}</td><td>{e(p['what'][:80])}</td></tr>"
		for p in snap["procs"]
	) or "<tr><td colspan='4' class='muted'>No active processes or agents</td></tr>"
	lock_rows = "".join(
		f"<li class='data-row'><code>{e(fp)}</code> — {e(info.get('owner', ''))} (pid {e(str(info.get('pid', '')))})</li>"
		for fp, info in sorted((snap.get("file_locks") or {}).items())
	) or "<li class='muted'>No active file locks</li>"

	win = snap.get("usage_windows") or {}
	w_day = win.get("daily") or {}
	w_week = win.get("weekly") or {}

	tg_rows = "".join(
		f"<tr class='data-row' data-group='{e(r['group'])}' data-daily='{r['daily_tokens']}' data-weekly='{r['weekly_tokens']}'><td>{e(r['group'])}</td><td>{r['open']} / {r['done']}</td>"
		f"<td>{_fmt_k(r['daily_tokens'])}</td><td>{_fmt_k(r['weekly_tokens'])}</td></tr>"
		for r in (snap.get("tokens_by_task_group") or [])
	) or "<tr><td colspan='4' class='muted'>No task group data yet</td></tr>"

	agent_rows = "".join(
		f"<tr class='data-row' data-agent='{e(r['agent'])}' data-daily='{r['daily_tokens']}' data-weekly='{r['weekly_tokens']}'><td>{e(r['agent'])}</td><td class='muted'>{e(r['model'] or '—')}</td>"
		f"<td>{_fmt_k(r['daily_tokens'])}</td><td>{_fmt_k(r['weekly_tokens'])}</td></tr>"
		for r in (snap.get("tokens_by_agent") or [])
	) or "<tr><td colspan='4' class='muted'>No agent token usage yet</td></tr>"

	sq = snap.get("sqlite") or {}
	sq_dbs = sq.get("dbs") or []
	if sq.get("avg_query_ms") is not None:
		sq_q_kpi = _fmt_ms(sq["avg_query_ms"])
		sq_q_sub = f"p95 {_fmt_ms(sq.get('p95_query_ms'))} · {sq.get('total_queries', 0)} queries"
	else:
		sq_q_kpi = _fmt_ms(sq.get("avg_probe_ms"))
		sq_q_sub = "read probe · 0 CLI queries"
	sq_wal_sub = f"WAL {_fmt_bytes(sq.get('total_wal_bytes', 0))}" if sq.get("total_wal_bytes") else f"{sq.get('db_count', 0)} DBs"
	sq_rows = []
	for db in sq_dbs:
		st_val = db.get("status") or "ok"
		st_cls = "pill-failed" if st_val == "error" else ("pill-blocked" if st_val == "warn" else "pill-done")
		if db.get("avg_query_ms") is not None:
			q_cell = f"<b>{_fmt_ms(db['avg_query_ms'])}</b> <span class='muted'>({db['query_count']})</span>"
			sort_ms = float(db["avg_query_ms"])
		else:
			q_cell = f"<span class='muted'>probe</span> {_fmt_ms(db.get('probe_avg_ms'))}"
			sort_ms = float(db.get("probe_avg_ms") or 0.0)
		wal_note = f" <span class='muted'>+{_fmt_bytes(db['wal_bytes'])} WAL</span>" if db.get("wal_bytes") else ""
		jm = (db.get("journal_mode") or "?").upper()
		frag_txt = f"{db.get('wasted_pct', 0):.1f}%"
		sq_rows.append(
			f"<tr class='data-row clickable sq-db-row' data-kind='sqlite' data-id='{e(db['name'])}' "
			f"data-db='{e(db['name'])}' data-bytes='{int(db.get('total_bytes') or 0)}' "
			f"data-avg-ms='{sort_ms:.4f}' data-queries='{int(db.get('query_count') or 0)}' "
			f"data-rows='{int(db.get('total_rows') or 0)}' data-wasted='{float(db.get('wasted_pct') or 0.0):.2f}' "
			f"tabindex='0' role='button' title='Click for tables, PRAGMA, and query details'>"
			f"<td><code>{e(db['name'])}</code></td>"
			f"<td>{_fmt_bytes(db.get('total_bytes', 0))}{wal_note}</td>"
			f"<td>{q_cell}</td>"
			f"<td>{_fmt_k(db.get('total_rows', 0))} <span class='muted'>({db.get('table_count', 0)}t)</span></td>"
			f"<td><span class='pill {st_cls}'>{e(jm)}</span> <span class='muted'>{frag_txt}</span></td>"
			f"</tr>"
		)
	sq_table_rows = "".join(sq_rows) or "<tr><td colspan='5' class='muted'>No SQLite databases found in state dir</td></tr>"
	sq_err_html = (
		f" · <span style='color:var(--danger)'>Errors: <b>{sq.get('total_errors', 0)}</b></span>"
		if sq.get("total_errors") else ""
	)
	sq_summary_line = (
		f"<div class='muted sq-details-line' style='margin-top:6px'>"
		f"Tables: <b>{sq.get('total_tables', 0)}</b> · Indexes: <b>{sq.get('total_indexes', 0)}</b> · "
		f"Freelist: <b>{_fmt_bytes(sq.get('total_wasted_bytes', 0))}</b> ({sq.get('wasted_pct', 0):.1f}%) · "
		f"Avg probe: <b>{_fmt_ms(sq.get('avg_probe_ms'))}</b>{sq_err_html}</div>"
	)
	rag_tools = (("doc-search", "Docs RAG"), ("code-search", "Code RAG"))
	rag_rows = []
	index_rows = []
	for tool, label in rag_tools:
		metric = (sq.get("rag_reads") or {}).get(tool) or {}
		count = int(metric.get("read_count") or 0)
		if count:
			yield_html = f"{float(metric.get('yield_pct') or 0.0):.1f}%"
			avg_html = _fmt_ms(metric.get("avg_command_ms"))
		else:
			yield_html = avg_html = "—"
		rag_rows.append(
			f"<tr><td>{label}</td><td>{count}</td><td>{int(metric.get('matched_reads') or 0)}</td>"
			f"<td>{int(metric.get('empty_reads') or 0)}</td><td>{yield_html}</td>"
			f"<td>{int(metric.get('result_rows') or 0)}</td><td>{avg_html}</td><td>{_fmt_ms(metric.get('p95_command_ms'))}</td></tr>"
		)
		reuse = metric.get("reuse_pct")
		reuse_html = f"{reuse:.1f}%" if reuse is not None else "—"
		index_rows.append(
			f"<tr><td>{label}</td><td>{metric.get('checks', 0)}</td><td>{metric.get('reused', 0)}</td>"
			f"<td>{metric.get('changed', 0)}</td><td>{metric.get('removed', 0)}</td><td>{reuse_html}</td>"
			f"<td>{e(metric.get('last_check') or '—')}</td><td>{e(metric.get('last_refresh') or '—')}</td></tr>"
		)
	sq_rag_html = (
		"<div class='sq-rag-metrics' style='margin:10px 0'>"
		"<h3 style='margin:0 0 4px'>RAG read yield</h3>"
		f"<div class='muted' style='margin-bottom:6px'>A matched read returned at least one indexed result; this is not SQLite's internal page-cache hit rate. Content-free metrics: {int(sq.get('recorded_metric_rows') or 0)} retained SQLite operations (rolls over to the last 1,000 after 256 KiB).</div>"
		"<table><tr><th>Index</th><th>Read calls</th><th>With results</th><th>Empty</th><th>Yield</th><th>Result rows</th><th>Avg command</th><th>P95 command</th></tr>"
		+ "".join(rag_rows) + "</table>"
		"<h3 style='margin:10px 0 4px'>Index reuse and freshness</h3>"
		"<div class='muted'>Docs checks files on each read. Code checks on index runs. Reuse counts unchanged files across retained checks. A refresh includes additions, edits or removals.</div>"
		"<table><tr><th>Index</th><th>Checks</th><th>Reused</th><th>Reindexed</th><th>Removed</th><th>Reuse</th><th>Last check</th><th>Last refresh</th></tr>"
		+ "".join(index_rows) + "</table></div>"
	)

	return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Session Master Kit — {e(snap['project'])}</title>
<link rel="icon" type="{e(fav_mime.split(';')[0])}" href="{fav_uri}">
<style>
  :root {{ --bg:#0f1117; --card:#171a23; --fg:#e6edf3; --muted:#8b949e; --ok:#3fb950; --warn:#d29922; --danger:#f85149; --accent:#58a6ff; --border:#2b313f; }}
  body {{ margin:0; padding:16px; background:var(--bg); color:var(--fg); font:13px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif; }}
  h1 {{ font-size:16px; margin:0 0 12px; display:flex; justify-content:space-between; align-items:center; }}
  h2 {{ font-size:13px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); margin:0 0 8px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:12px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:12px; position:relative; display:flex; flex-direction:column; }}
  .card-body {{ max-height:420px; overflow-y:auto; overflow-x:auto; padding-right:2px; scrollbar-width:thin; scrollbar-color:#2b313f transparent; }}
  .card-body::-webkit-scrollbar {{ width:6px; height:6px; }}
  .card-body::-webkit-scrollbar-track {{ background:transparent; }}
  .card-body::-webkit-scrollbar-thumb {{ background:#2b313f; border-radius:3px; }}
  .card-body::-webkit-scrollbar-thumb:hover {{ background:#484f58; }}
  .kpi {{ font-size:22px; font-weight:600; }}
  .muted {{ color:var(--muted); }}
  .meter {{ height:10px; background:#222736; border-radius:5px; overflow:hidden; margin:6px 0; }}
  .meter-sm {{ height:6px; margin:3px 0 0; }}
  .meter > div {{ height:100%; }}
  .subctx-wrap {{ margin-top:10px; padding-top:8px; border-top:1px solid var(--border); }}
  .subctx-title {{ font-size:11px; text-transform:uppercase; letter-spacing:.04em; margin-bottom:4px; }}
  .subctx-row {{ padding:4px 0; }}
  .subctx-head {{ display:flex; justify-content:space-between; align-items:center; gap:6px; font-size:11px; }}
  .meter .ok {{ background:var(--ok); }} .meter .warn {{ background:var(--warn); }} .meter .danger {{ background:var(--danger); }} .meter .accent {{ background:var(--accent); }} .meter .idle {{ background:#484f58; }}
  .card-wide {{ grid-column:span 2; }}
  @media (max-width:720px) {{ .card-wide {{ grid-column:span 1; }} }}
  .task-item {{ padding:8px 6px; margin:0; border-bottom:1px solid var(--border); border-radius:6px; transition:background .12s ease; }}
  .task-item:last-child {{ border-bottom:none; }}
  .clickable {{ cursor:pointer; }}
  .clickable:hover, .clickable:focus {{ background:#1e2330; outline:none; }}
  .modal-backdrop {{ position:fixed; inset:0; background:rgba(0,0,0,.68); display:none; align-items:center; justify-content:center; padding:16px; z-index:999; }}
  .modal-backdrop.open {{ display:flex; }}
  .modal {{ background:var(--card); border:1px solid var(--border); border-radius:10px; max-width:680px; width:100%; max-height:85vh; overflow:auto; padding:16px 18px; box-shadow:0 16px 48px rgba(0,0,0,.6); }}
  .modal-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; margin-bottom:10px; }}
  .modal-title {{ font-size:15px; font-weight:600; }}
  .modal-close {{ background:#222736; color:var(--fg); border:1px solid var(--border); border-radius:6px; padding:2px 9px; font-size:15px; cursor:pointer; }}
  .modal-close:hover {{ background:#2f3649; }}
  .detail-section {{ margin-top:12px; padding-top:10px; border-top:1px solid var(--border); }}
  .detail-label {{ font-size:11px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); margin-bottom:4px; }}
  .detail-body {{ white-space:pre-wrap; font-size:13px; line-height:1.55; }}
  .kv-grid {{ display:grid; grid-template-columns:130px 1fr; gap:4px 10px; font-size:12px; }}
  .kv-k {{ color:var(--muted); }}
  .cmd-box {{ background:#0f1117; border:1px solid var(--border); border-radius:6px; padding:7px 9px; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:11px; overflow-x:auto; color:#a5d6ff; }}
  .task-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .task-title {{ font-size:13px; }}
  .task-meta {{ font-size:11px; margin-top:2px; }}
  .task-note {{ font-size:11px; margin-top:2px; font-style:italic; display:-webkit-box; -webkit-line-clamp:3; line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; }}
  .overdue {{ color:var(--danger); font-weight:600; }}
  .pill {{ padding:1px 7px; border-radius:10px; font-size:10px; font-weight:600; letter-spacing:.03em; white-space:nowrap; }}
  .pill-group {{ display:inline-flex; gap:4px; align-items:center; flex-shrink:0; }}
  .imp-critical {{ background:#4a151b; color:#ff7b72; border:1px solid #9e2a2b; }}
  .imp-high {{ background:#3d2511; color:#ffa657; border:1px solid #7d4e1d; }}
  .imp-medium {{ background:#1b2638; color:#8ecae6; border:1px solid #304766; }}
  .imp-low {{ background:#1f232c; color:var(--muted); border:1px solid var(--border); }}
  .pill-idle {{ background:#222736; color:var(--muted); border:1px solid var(--border); }}
  .pill-in_progress {{ background:#16304d; color:var(--accent); border:1px solid #2b5a8a; }}
  .pill-blocked {{ background:#3d2f14; color:var(--warn); border:1px solid #6e521b; }}
  .pill-review {{ background:#143622; color:var(--ok); border:1px solid #24613b; }}
  .pill-done {{ background:#143622; color:var(--ok); border:1px solid #24613b; }}
  .pill-failed {{ background:#421b1b; color:var(--danger); border:1px solid #7a2e2e; }}
  .pill-model {{ background:#1d1b38; color:#c8b6ff; border:1px solid #443b7a; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-weight:500; max-width:190px; overflow:hidden; text-overflow:ellipsis; }}
  .pill-override {{ background:#2b2312; color:#f2cc60; border:1px solid #8a6d1b; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-weight:500; max-width:210px; overflow:hidden; text-overflow:ellipsis; }}
  .task-tok-chip {{ color:#a5d6ff; }}
  table {{ width:100%; border-collapse:collapse; font-size:12px; }}
  th,td {{ text-align:left; padding:4px 6px; border-bottom:1px solid var(--border); }}
  .bar-row {{ display:flex; align-items:center; gap:8px; margin:4px 0; font-size:12px; }}
  .bar-row .lbl {{ width:125px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
  .bar-row .bar-wrap {{ flex:1; height:8px; background:#222736; border-radius:4px; overflow:hidden; }}
  .bar-row .bar {{ height:100%; background:var(--accent); }}
  .bar-row .val {{ width:48px; text-align:right; color:var(--muted); }}
  ul {{ margin:0; padding-left:18px; }}
  .badge {{ padding:2px 6px; border-radius:4px; font-size:11px; background:#222736; }}
  .chart-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px; }}
  .chart-tabs {{ display:inline-flex; gap:4px; }}
  .chart-tab {{ background:#222736; color:var(--muted); border:1px solid var(--border); border-radius:6px; padding:2px 8px; font-size:11px; cursor:pointer; }}
  .chart-tab.active {{ background:#16304d; color:var(--accent); border-color:#2b5a8a; }}
  .chart-select {{ background:#222736; color:var(--fg); border:1px solid var(--border); border-radius:6px; padding:2px 6px; font-size:11px; cursor:pointer; }}
  .chart-legend {{ display:flex; flex-wrap:wrap; gap:12px; margin-top:6px; font-size:11px; align-items:center; }}
  .chart-legend i {{ display:inline-block; width:9px; height:9px; border-radius:2px; margin-right:4px; vertical-align:middle; }}
  .card[draggable="true"] > h2, .card[draggable="true"] .chart-head h2 {{ cursor:grab; user-select:none; }}
  .card[draggable="true"] > h2::before, .card[draggable="true"] .chart-head h2::before {{ content:"⋮⋮ "; color:#484f58; font-weight:700; letter-spacing:-1px; margin-right:2px; }}
  .card[draggable="true"]:hover > h2::before, .card[draggable="true"]:hover .chart-head h2::before {{ color:var(--muted); }}
  .card.dragging {{ opacity:.42; cursor:grabbing; }}
  .card.drag-over {{ border:1px dashed var(--accent); box-shadow:0 0 0 2px rgba(88,166,255,.18); }}
  .hdr-right {{ display:inline-flex; align-items:center; gap:8px; position:relative; }}
  .reset-btn {{ background:#222736; color:var(--muted); border:1px solid var(--border); border-radius:4px; padding:2px 7px; font-size:11px; cursor:pointer; }}
  .reset-btn:hover {{ color:var(--fg); border-color:var(--accent); }}
  .panels-menu {{ position:absolute; top:28px; left:0; min-width:220px; background:var(--card); border:1px solid var(--border); border-radius:8px; padding:8px 10px; box-shadow:0 12px 32px rgba(0,0,0,.6); z-index:900; display:none; }}
  .panels-menu.open {{ display:block; }}
  .panels-menu-title {{ font-size:11px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); margin-bottom:6px; display:flex; justify-content:space-between; align-items:center; }}
  .panels-menu label {{ display:flex; align-items:center; gap:7px; padding:3px 2px; font-size:12px; cursor:pointer; color:var(--fg); }}
  .panels-menu label:hover {{ color:var(--accent); }}
  .panel-close {{ position:absolute; top:8px; right:8px; background:transparent; color:var(--muted); border:1px solid transparent; border-radius:4px; width:20px; height:20px; line-height:16px; text-align:center; font-size:14px; cursor:pointer; padding:0; }}
  .panel-close:hover {{ color:var(--fg); background:#222736; border-color:var(--border); }}
  .panel-settings-btn {{ position:absolute; top:8px; right:30px; background:transparent; color:var(--muted); border:1px solid transparent; border-radius:4px; width:20px; height:20px; line-height:16px; text-align:center; font-size:13px; cursor:pointer; padding:0; }}
  .panel-settings-btn:hover, .panel-settings-btn.active {{ color:var(--fg); background:#222736; border-color:var(--border); }}
  .panel-settings-btn.has-custom {{ color:var(--accent); }}
  .panel-settings-pop {{ position:absolute; top:32px; right:8px; width:272px; max-width:calc(100vw - 32px); background:var(--card); border:1px solid var(--border); border-radius:8px; padding:10px 12px; box-shadow:0 14px 36px rgba(0,0,0,.68); z-index:910; }}
  .ps-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px; padding-bottom:6px; border-bottom:1px solid var(--border); }}
  .ps-title {{ font-size:11px; font-weight:600; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
  .ps-row {{ margin:7px 0; font-size:12px; }}
  .ps-row-inline {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .ps-row label {{ display:flex; align-items:center; gap:7px; cursor:pointer; color:var(--fg); }}
  .ps-label {{ color:var(--fg); font-size:12px; display:block; margin-bottom:3px; }}
  .ps-hint {{ color:var(--muted); font-size:10px; font-weight:400; margin-left:4px; }}
  .ps-input {{ width:64px; background:#0f1117; color:var(--fg); border:1px solid var(--border); border-radius:5px; padding:3px 6px; font-size:12px; text-align:right; }}
  .ps-input:focus, .ps-select:focus {{ outline:none; border-color:var(--accent); }}
  .ps-select {{ width:100%; background:#0f1117; color:var(--fg); border:1px solid var(--border); border-radius:5px; padding:4px 6px; font-size:12px; cursor:pointer; }}
  .ps-presets {{ display:flex; flex-wrap:wrap; gap:4px; margin-top:4px; }}
  .ps-chip {{ background:#222736; color:var(--muted); border:1px solid var(--border); border-radius:4px; padding:1px 6px; font-size:10px; cursor:pointer; }}
  .ps-chip:hover {{ color:var(--fg); border-color:var(--accent); }}
  .ps-chip.active {{ background:#16304d; color:var(--accent); border-color:#2b5a8a; }}
  .panel-limit-note {{ font-size:11px; margin-top:6px; display:flex; align-items:center; gap:5px; }}
  .link-btn {{ background:none; border:none; padding:0; color:var(--accent); font:inherit; font-size:11px; cursor:pointer; text-decoration:underline; }}
  .link-btn:hover {{ color:#79c0ff; }}
  .card[data-panel-id] > h2, .card[data-panel-id] .chart-head {{ padding-right:48px; }}
  .card.panel-hidden {{ display:none; }}
  .q-form {{ display:flex; flex-direction:column; gap:8px; }}
  .q-textarea {{ width:100%; min-height:66px; background:#0f1117; color:var(--fg); border:1px solid var(--border); border-radius:6px; padding:8px 10px; font:inherit; font-size:13px; resize:vertical; }}
  .q-textarea:focus {{ outline:none; border-color:var(--accent); }}
  .q-actions {{ display:flex; flex-wrap:wrap; align-items:center; gap:8px; }}
  .btn-primary {{ background:#1f6feb; color:#fff; border:1px solid #388bfd; border-radius:6px; padding:5px 12px; font-size:12px; font-weight:600; cursor:pointer; }}
  .btn-primary:hover {{ background:#388bfd; }}
  .btn-primary:disabled {{ opacity:.5; cursor:default; }}
  .q-quick-opts {{ display:flex; flex-wrap:wrap; gap:6px; }}
  .q-status {{ font-size:12px; }}
  .q-status.ok {{ color:var(--ok); }}
  .q-status.err {{ color:var(--danger); }}
  .btn-add-task {{ background:#16304d; color:var(--accent); border:1px solid #2b5a8a; border-radius:6px; padding:2px 9px; font-size:11px; font-weight:600; cursor:pointer; white-space:nowrap; }}
  .btn-add-task:hover {{ background:#1f6feb; color:#fff; border-color:#388bfd; }}
  .item-start-btn {{ background:#132a1d; color:#3fb950; border:1px solid #238636; border-radius:10px; padding:1px 7px; font-size:10px; font-weight:600; cursor:pointer; line-height:1.4; white-space:nowrap; }}
  .item-start-btn:hover:not(:disabled) {{ color:#fff; background:#238636; border-color:#3fb950; }}
  .item-start-btn:disabled {{ opacity:.45; cursor:default; }}
  .item-prio-btn {{ background:#2b2313; color:#d29922; border:1px solid #6e5013; border-radius:10px; padding:1px 7px; font-size:10px; font-weight:600; cursor:pointer; line-height:1.4; white-space:nowrap; }}
  .item-prio-btn:hover:not(:disabled) {{ color:#fff; background:#9e6a03; border-color:#d29922; }}
  .item-prio-btn:disabled {{ opacity:.45; cursor:default; }}
  .item-close-btn {{ background:#222736; color:var(--muted); border:1px solid var(--border); border-radius:10px; padding:1px 7px; font-size:10px; font-weight:600; cursor:pointer; line-height:1.4; white-space:nowrap; }}
  .item-close-btn:hover {{ color:#ff7b72; background:#421b1b; border-color:#7a2e2e; }}
  .btn-success {{ background:#238636; color:#fff; border:1px solid #2ea043; border-radius:6px; padding:5px 12px; font-size:12px; font-weight:600; cursor:pointer; }}
  .btn-success:hover:not(:disabled) {{ background:#2ea043; }}
  .btn-success:disabled {{ opacity:.5; cursor:default; }}
  .btn-warn {{ background:#9e6a03; color:#fff; border:1px solid #d29922; border-radius:6px; padding:5px 12px; font-size:12px; font-weight:600; cursor:pointer; }}
  .btn-warn:hover:not(:disabled) {{ background:#bb8009; }}
  .btn-warn:disabled {{ opacity:.5; cursor:default; }}
  .btn-danger {{ background:#8b2635; color:#fff; border:1px solid #da3633; border-radius:6px; padding:5px 12px; font-size:12px; font-weight:600; cursor:pointer; }}
  .btn-danger:hover {{ background:#b62324; }}
  .btn-danger:disabled {{ opacity:.5; cursor:default; }}
  .t-form {{ display:flex; flex-direction:column; gap:10px; }}
  .t-field {{ display:flex; flex-direction:column; gap:4px; }}
  .t-field label {{ font-size:11px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }}
  .t-input, .t-select {{ width:100%; box-sizing:border-box; background:#0f1117; color:var(--fg); border:1px solid var(--border); border-radius:6px; padding:7px 9px; font:inherit; font-size:13px; }}
  .t-input:focus, .t-select:focus {{ outline:none; border-color:var(--accent); }}
  .t-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:8px; }}
  .t-note-box {{ background:#121824; border:1px solid #23324a; border-radius:6px; padding:8px 10px; font-size:12px; color:#9ecbff; }}
  .gs-prov-list {{ display:flex; flex-direction:column; gap:6px; }}
  .gs-prov-row {{ display:flex; align-items:flex-start; gap:8px; padding:6px 8px; border:1px solid var(--border); border-radius:6px; background:#12151e; cursor:pointer; }}
  .gs-prov-row:hover {{ border-color:#3a4459; }}
  .gs-prov-row input {{ margin-top:3px; cursor:pointer; }}
  .gs-prov-info {{ display:flex; flex-direction:column; flex:1; min-width:0; gap:2px; }}
  .gs-prov-head {{ display:flex; justify-content:space-between; align-items:center; gap:6px; font-size:12px; }}
  .gs-prov-models {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:11px; display:flex; flex-wrap:wrap; align-items:center; gap:4px; }}
  .gs-model-tag {{ color:var(--fg); }}
  .gs-model-tag.unavail {{ color:#57606a; opacity:.55; text-decoration:line-through; cursor:not-allowed; }}
  .gs-quota-meter {{ margin-top:4px; }}
  .gs-quota-meter .meter {{ height:6px; margin:2px 0 3px; }}
  .gs-quota-meta {{ font-size:10px; line-height:1.35; }}
  .gs-policy {{ margin-top:8px; padding:7px 9px; border-radius:6px; font-size:11px; background:#121824; border:1px solid var(--border); color:var(--muted); }}
  .gs-policy.multi {{ border-color:#2b5a8a; color:#9ecbff; }}
  .gs-policy.warn {{ border-color:#9e6a03; color:#f2cc60; }}
  .gs-quota-btn {{ background:#1a2232; color:var(--muted); border:1px solid var(--border); border-radius:10px; padding:1px 6px; font-size:10px; font-weight:600; cursor:pointer; line-height:1.4; }}
  .gs-quota-btn:hover {{ color:var(--fg); border-color:var(--accent); }}
  .gs-tasks-btn.active {{ color:#9ecbff; border-color:#2b5a8a; background:#142238; }}
  .gs-prov-rules {{ display:flex; flex-wrap:wrap; align-items:center; gap:4px; margin-top:3px; font-size:10px; }}
  .gs-act-chip {{ display:inline-block; padding:1px 6px; border-radius:9px; background:#162033; border:1px solid #2b456b; color:#a8d1ff; font-size:10px; line-height:1.35; }}
  .gs-cplx-chip {{ display:inline-block; padding:1px 6px; border-radius:9px; background:#292036; border:1px solid #57416e; color:#d9b8ff; font-size:10px; line-height:1.35; }}
  .gs-rule-note {{ color:var(--muted); font-style:italic; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:100%; }}
  .gs-instr-box {{ margin-top:8px; display:flex; flex-direction:column; gap:4px; }}
  .gs-instr-head {{ display:flex; justify-content:space-between; align-items:center; gap:6px; font-size:11px; color:var(--muted); }}
  .gs-instr-input {{ width:100%; box-sizing:border-box; resize:vertical; background:#0f1117; color:var(--fg); border:1px solid var(--border); border-radius:6px; padding:6px 8px; font-size:11px; font-family:inherit; line-height:1.4; }}
  .gs-instr-input:focus {{ outline:none; border-color:var(--accent); }}
  .gs-act-grid {{ display:flex; flex-wrap:wrap; gap:6px; margin-top:6px; }}
  .gs-act-opt {{ display:inline-flex; align-items:center; gap:5px; padding:4px 9px; border-radius:14px; border:1px solid var(--border); background:#12151e; color:var(--fg); font-size:12px; cursor:pointer; user-select:none; }}
  .gs-act-opt:hover {{ border-color:#3a4459; }}
  .gs-act-opt.checked {{ border-color:var(--accent); background:#16243a; color:#c2deff; }}
  .gs-act-opt input {{ margin:0; cursor:pointer; }}
  .gs-act-bar {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .gs-act-links {{ display:flex; gap:8px; font-size:11px; }}
  .gs-act-links button {{ background:none; border:none; color:var(--accent); cursor:pointer; padding:0; font-size:11px; }}
  .gs-act-links button:hover {{ text-decoration:underline; }}
  .gs-act-add {{ display:flex; gap:6px; margin-top:8px; }}
  .gs-act-add input {{ flex:1; }}
  .gs-quota-cfg {{ display:flex; flex-wrap:wrap; align-items:center; gap:10px; margin-top:8px; font-size:11px; color:var(--muted); }}
  .gs-quota-cfg input[type="number"] {{ width:46px; background:#0f1117; color:var(--fg); border:1px solid var(--border); border-radius:4px; padding:2px 4px; font-size:11px; }}
  .gs-actions {{ display:flex; align-items:center; gap:8px; margin-top:8px; }}
  .uq-list {{ display:flex; flex-direction:column; gap:8px; }}
  .uq-item {{ border:1px solid var(--border); border-radius:8px; padding:7px 9px; background:#12151e; }}
  .uq-item .meter {{ height:7px; margin:5px 0 4px; }}
  .sq-kpis {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; margin-bottom:8px; }}
  .sq-kpi {{ border:1px solid var(--border); border-radius:6px; padding:6px 8px; background:#12151e; }}
  .sq-kpi-lbl {{ font-size:10px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }}
  .sq-kpi-val {{ font-size:15px; font-weight:600; margin-top:1px; }}
  .sq-kpi-sub {{ font-size:11px; color:var(--muted); }}
  tr.sq-db-row:hover td {{ background:#1e2330; }}
</style>
</head>
<body>
<h1><span>Session Master Kit — {e(snap['project'])}</span><span class="hdr-right"><select id="smk-refresh-select" class="chart-select" title="Dashboard auto-refresh interval" aria-label="Auto-refresh interval"><option value="0">Refresh: Off</option><option value="5">Refresh: 5s</option><option value="10">Refresh: 10s</option><option value="30">Refresh: 30s</option><option value="60">Refresh: 60s</option><option value="300">Refresh: 5m</option></select><button type="button" id="smk-panels-btn" class="reset-btn" aria-expanded="false" aria-controls="smk-panels-menu">Panels ▾</button><div id="smk-panels-menu" class="panels-menu" role="menu"></div><button type="button" id="smk-reset-layout" class="reset-btn" title="Reset panel order, visibility, and settings to default">Reset layout</button>{restart_button}<span id="smk-refresh-badge" class="badge">kit {e(snap['kit_version'])} · auto-refresh 5s · {e(snap['generated_at'])}</span></span></h1>
<div class="grid" id="smk-grid">
  <div class="card" data-panel-id="context" draggable="true">
    <h2>Context Window ({e(ctx['provider'] or 'n/a')} · {e(ctx['model'] or 'n/a')})</h2>
    <div class="card-body">
      <div class="kpi">{_fmt_k(ctx['last_tokens'])} <span class="muted" style="font-size:12px">/ {_fmt_k(ctx['hard'])} hard</span></div>
      <div class="meter"><div class="{bar_cls}" style="width:{pct}%"></div></div>
      <div class="muted" title="{e(timing_title)}">Started {ctx_started} · Session span {ctx_span} · Active {_active_time(ctx)}</div>
      <div class="muted">Soft {_fmt_k(ctx['soft'])} · Hard {_fmt_k(ctx['hard'])} · Master: {e(m['name'])} ({e((m.get('state') or ('alive' if m['alive'] else 'none')).upper())}{fence_badge_html}){inbox_badge_html}</div>
      {subctx_html}
    </div>
  </div>
  <div class="card" data-panel-id="efficiency" draggable="true">
    <h2>Efficiency &amp; Spend</h2>
    <div class="card-body">
      <div class="kpi">${tot['est_usd']:.2f} <span class="muted" style="font-size:12px">est. USD</span></div>
      <div>Cache hit: <b>{tot['cache_hit_pct']}%</b> ({_fmt_k(tot['cache_read'])} / {_fmt_k(tot['total_in'])})</div>
      <div class="muted eff-details-line">Fresh: {_fmt_k(tot['fresh'])} · Re-reads: {tot['rereads']} · Transcripts: {tot['transcripts']}</div>
      {f"<div class='muted cold-cache-line' style='margin-top:4px;color:var(--warn)'>Cold-cache spikes: <b>{tot.get('cold_cache_spikes', 0)}</b> ({_fmt_k(tot.get('cold_cache_tokens', 0))} fresh)</div>" if tot.get('cold_cache_spikes') else ""}
    </div>
  </div>
  <div class="card card-wide" data-panel-id="general-settings" draggable="true">
    <h2>Providers Settings</h2>
    <div class="card-body">
      <div class="detail-label" style="margin-top:0">Session Providers &amp; Quotas</div>
      <div class="gs-prov-list" id="smk-gs-providers">{gs_prov_html}</div>
      {gs_quota_cfg_html}
      {gs_instr_html}
      <div id="smk-gs-policy" class="{gs_policy_cls}">{e(gs_policy_txt)}</div>
      {gs_reset_html}
      <div class="gs-by-prov-wrap">
        <div class="detail-label" style="margin-top:10px">Usage by Provider</div>
        <table class="gs-by-prov-table"><tr><th>Provider</th><th>Rows</th><th>Fresh</th><th>Total In</th><th>Est USD</th></tr>{prov_rows}</table>
      </div>
    </div>
  </div>
  <div class="card card-wide" data-panel-id="chart-24h" draggable="true">
    <div class="chart-head">
      <h2 class="token-chart-title" style="margin:0">Token Usage (Last 24h)</h2>
      <div class="chart-tabs">
        {chart_upper_range_select_html}
        {chart_provider_select_html}
        <button type="button" class="chart-tab active" data-chart-mode="fresh">Fresh (In / Out)</button>
        <button type="button" class="chart-tab" data-chart-mode="all">All (+ Cache Read)</button>
      </div>
    </div>
    <div class="card-body">
      {chart_upper_html}
    </div>
  </div>
  <div class="card card-wide" data-panel-id="chart-history" draggable="true">
    <div class="chart-head">
      <h2 class="token-chart-title" style="margin:0">Token Usage (Weekly)</h2>
      <div class="chart-tabs">{chart_lower_range_select_html}<span class="muted">Provider and series controls above apply to both charts</span></div>
    </div>
    <div class="card-body">
      {chart_lower_html}
    </div>
  </div>
  <div class="card" data-panel-id="task-groups" draggable="true">
    <h2>Daily / Weekly Tokens by Task Group</h2>
    <div class="card-body">
      <table><tr><th>Task Group</th><th>Open/Done</th><th>Daily (24h)</th><th>Weekly (7d)</th></tr>{tg_rows}</table>
      <div class="muted" style="margin-top:6px">Window fresh: Daily {_fmt_k(w_day.get('fresh', 0))} (${w_day.get('est_usd', 0.0):.2f}) · Weekly {_fmt_k(w_week.get('fresh', 0))} (${w_week.get('est_usd', 0.0):.2f})</div>
    </div>
  </div>
  <div class="card" data-panel-id="agents" draggable="true">
    <h2>Daily / Weekly Tokens by Agent</h2>
    <div class="card-body">
      <table><tr><th>Agent / Kind</th><th>Model</th><th>Daily (24h)</th><th>Weekly (7d)</th></tr>{agent_rows}</table>
    </div>
  </div>
  <div class="card" data-panel-id="activities" draggable="true">
    <h2>Top Activities (Cost Weight)</h2>
    <div class="card-body">
      {act_rows}
    </div>
  </div>
  <div class="card card-wide" data-panel-id="tasks" draggable="true">
    <div class="chart-head">
      <h2 style="margin:0">Open Tasks (<span id="smk-open-count">{len(snap['open_tasks'])}</span>) <span class="muted" style="font-weight:400;text-transform:none">(click for details)</span></h2>
      <select id="smk-task-project" class="chart-select" aria-label="Filter open tasks by project" style="max-width:45%">
        <option value="">All projects</option>{project_options}
      </select>
      {add_task_btn_html}
    </div>
    <div class="card-body">
      {task_html}
    </div>
  </div>
  <div class="card" data-panel-id="questions" draggable="true">
    <h2>Open Questions ({len(snap['open_questions'])}) <span class="muted" style="font-weight:400;text-transform:none">(click for details)</span></h2>
    <div class="card-body">
      {q_html}
    </div>
  </div>
  <div class="card card-wide" data-panel-id="improvements" draggable="true">
    <h2>Self-improvement Notes ({len(snap.get('improvement_notes_detail') or [])})</h2>
    <div class="card-body">
      {improvement_notes_html}
    </div>
  </div>
  <div class="card" data-panel-id="procs" draggable="true">
    <h2>Processes &amp; Agents</h2>
    <div class="card-body">
      <table><tr><th>Kind</th><th>Name</th><th>State</th><th>What</th></tr>{proc_rows}</table>
    </div>
  </div>
  <div class="card" data-panel-id="locks" draggable="true">
    <h2>Advisory File Locks</h2>
    <div class="card-body">
      <ul>{lock_rows}</ul>
    </div>
  </div>
  <div class="card card-wide" data-panel-id="sqlite" draggable="true">
    <h2>SQLite ({sq.get('db_count', 0)}) <span class="muted" style="font-weight:400;text-transform:none">(v{e(sq.get('sqlite_version') or '?')} · click for details)</span></h2>
    <div class="card-body">
      <div class="sq-kpis">
        <div class="sq-kpi"><div class="sq-kpi-lbl">Total Size</div><div class="sq-kpi-val">{_fmt_bytes(sq.get('total_bytes', 0))}</div><div class="sq-kpi-sub">{sq_wal_sub}</div></div>
        <div class="sq-kpi"><div class="sq-kpi-lbl">Avg Query</div><div class="sq-kpi-val">{sq_q_kpi}</div><div class="sq-kpi-sub">{sq_q_sub}</div></div>
        <div class="sq-kpi"><div class="sq-kpi-lbl">Total Rows</div><div class="sq-kpi-val">{_fmt_k(sq.get('total_rows', 0))}</div><div class="sq-kpi-sub">{sq.get('total_tables', 0)} tables · {sq.get('wasted_pct', 0):.1f}% free</div></div>
      </div>
      {sq_rag_html}
      <table><tr><th>Database</th><th>Size</th><th>Avg Query</th><th>Rows</th><th>Mode / Free</th></tr>{sq_table_rows}</table>
      {sq_summary_line}
    </div>
  </div>
</div>
<div id="smk-modal" class="modal-backdrop" role="dialog" aria-modal="true" aria-hidden="true">
  <div class="modal">
    <div class="modal-head">
      <div><div id="smk-modal-title" class="modal-title"></div><div id="smk-modal-sub" class="muted" style="font-size:12px;margin-top:3px"></div></div>
      <button id="smk-modal-close" class="modal-close" type="button" aria-label="Close">&times;</button>
    </div>
    <div id="smk-modal-body"></div>
  </div>
</div>
<script id="smk-data" type="application/json">{embedded_data}</script>
<script>
(function() {{
  const data = JSON.parse(document.getElementById('smk-data').textContent);
  const taskProgressPageLoadMs = Date.now();
  (data.tasks || []).forEach(function(t) {{ t._progressElapsedAtLoad = Number(t.elapsed_seconds || 0); }});
  const modal = document.getElementById('smk-modal');
  const titleEl = document.getElementById('smk-modal-title');
  const subEl = document.getElementById('smk-modal-sub');
  const bodyEl = document.getElementById('smk-modal-body');
  const closeBtn = document.getElementById('smk-modal-close');
  const badgeEl = document.getElementById('smk-refresh-badge');
  const refreshSel = document.getElementById('smk-refresh-select');
  let origBadge = badgeEl ? badgeEl.textContent : '';
  let refreshSeconds = data.auto_refresh ? (data.refresh_seconds || 5) : 0;
  let modalOpen = false;
  let openTaskId = null;
  let panelsMenuOpen = false;
  let settingsPanelOpen = null;
  let draggingCard = null;
  let refreshTimer = null;

  function esc(s) {{
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }}

  function fmtDur(sec) {{
    if (sec == null) return '—';
    const neg = sec < 0;
    const s = Math.round(Math.abs(sec));
    let txt;
    if (s < 60) txt = s + 's';
    else {{
      const d = Math.floor(s / 86400);
      const h = Math.floor((s % 86400) / 3600);
      const m = Math.floor((s % 3600) / 60);
      const parts = [];
      if (d) parts.push(d + 'd');
      if (h) parts.push(h + 'h');
      if (m || !parts.length) parts.push(m + 'm');
      txt = parts.slice(0, 2).join(' ');
    }}
    return neg ? '-' + txt : txt;
  }}

  function formatRefreshLabel(sec) {{
    if (!sec || sec <= 0) return 'auto-refresh off';
    if (sec >= 60 && sec % 60 === 0) return 'auto-refresh ' + (sec / 60) + 'm';
    return 'auto-refresh ' + sec + 's';
  }}

  function applyRefreshInterval(sec, persist) {{
    const n = parseInt(sec, 10);
    refreshSeconds = (!isNaN(n) && n >= 0) ? n : 5;
    if (refreshTimer) {{ clearInterval(refreshTimer); refreshTimer = null; }}
    if (refreshSel) refreshSel.value = String(refreshSeconds);
    if (badgeEl) {{
      origBadge = origBadge.replace(/auto-refresh [^·]+/, formatRefreshLabel(refreshSeconds) + ' ');
      if (!modalOpen) badgeEl.textContent = origBadge;
    }}
    if (persist) writeCookie('smk_refresh_sec', String(refreshSeconds), 31536000);
    if (data.auto_refresh && refreshSeconds > 0) {{
      refreshTimer = setInterval(function() {{
        const ae = document.activeElement;
        const editing = ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.tagName === 'SELECT');
        if (!modalOpen && !draggingCard && !panelsMenuOpen && !settingsPanelOpen && !editing) window.location.reload();
      }}, refreshSeconds * 1000);
    }}
  }}

  const restart = document.getElementById('smk-restart');
  if (restart) restart.addEventListener('click', async function() {{
    restart.disabled = true;
    restart.textContent = 'Restarting…';
    clearInterval(refreshTimer);
    try {{
      const response = await fetch('/api/restart', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{server_id: restart.dataset.server}})
      }});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Restart failed');
      for (let i = 0; i < 60; i++) {{
        await new Promise(resolve => setTimeout(resolve, i === 0 ? 1000 : 250));
        try {{
          const status = await fetch('/api/server-id', {{cache: 'no-store'}});
          if (status.ok && (await status.json()).server_id !== restart.dataset.server) {{
            window.location.reload();
            return;
          }}
        }} catch (_) {{ /* The listener is being replaced. */ }}
      }}
      throw new Error('Dashboard did not reconnect. Check the server log.');
    }} catch (error) {{
      restart.disabled = false;
      restart.textContent = 'Restart';
      window.alert(error.message);
      startRefresh();
    }}
  }});

  function startRefresh() {{
    const saved = readCookie('smk_refresh_sec');
    if (saved !== '' && !isNaN(parseInt(saved, 10))) {{
      applyRefreshInterval(parseInt(saved, 10), false);
    }} else {{
      applyRefreshInterval(refreshSeconds, false);
    }}
  }}

  function closeModal() {{
    if (document.activeElement && modal.contains(document.activeElement) && typeof document.activeElement.blur === 'function') {{
      document.activeElement.blur();
    }}
    modalOpen = false;
    openTaskId = null;
    modal.classList.remove('open');
    modal.setAttribute('aria-hidden', 'true');
    if (badgeEl) badgeEl.textContent = origBadge;
  }}

  function fmtK(n) {{
    const v = Number(n || 0);
    if (v >= 1000000) return (v / 1000000).toFixed(1) + 'M';
    if (v >= 1000) return Math.round(v / 1000) + 'k';
    return String(Math.round(v));
  }}

  function openTask(id) {{
    const t = (data.tasks || []).find(function(x) {{ return String(x.id) === String(id); }});
    if (!t) return;
    openTaskId = String(t.id);
    const state = t.state || 'idle';
    const imp = (t.importance || 'medium').toLowerCase();
    const pct = Math.max(0, Math.min(100, Number(t.progress_pct || 0)));
    const progressSourceLabel = t.progress_source === 'explicit' ? 'reported' : (t.progress_source === 'time' ? 'estimate-derived' : (t.progress_source || 'none'));
    const barCls = (t.overdue || state === 'failed') ? 'danger' : (state === 'blocked' ? 'warn' : ((state === 'done' || state === 'review') ? 'ok' : (state === 'in_progress' ? 'accent' : 'idle')));
    const estTxt = t.est_seconds != null ? fmtDur(t.est_seconds) + (t.initial_est_seconds != null && t.initial_est_seconds !== t.est_seconds ? ' (initial ' + fmtDur(t.initial_est_seconds) + ')' : '') : 'no estimate';
    const remTxt = t.overdue && t.remaining_seconds != null ? '<span class="overdue">Overdue +' + esc(fmtDur(Math.abs(t.remaining_seconds))) + '</span>' : esc(fmtDur(t.remaining_seconds));

    titleEl.innerHTML = 'T' + esc(t.id) + ' · ' + esc(t.title) + ' <span class="pill imp-' + esc(imp) + '">' + esc(imp.toUpperCase()) + '</span> <span class="pill pill-' + esc(state) + '">' + esc(state.replace('_', ' ').toUpperCase()) + '</span>';
    subEl.textContent = 'Ledger status: ' + (t.ledger_status || 'open') + (t.updated_by ? ' · last updated by ' + t.updated_by : '');

    let html = '<div class="meter"><div id="task-detail-progress-bar" class="' + barCls + '" style="width:' + pct + '%"></div></div>';
    if (t.excerpt) {{
      html += '<div class="detail-section task-excerpt"><div class="detail-label">' + (state === 'done' ? 'Completion summary' : 'Recent progress') + '</div><div class="detail-body">' + esc(t.excerpt) + '</div></div>';
    }}
    html += '<div class="kv-grid" style="margin-top:8px">';
    html += '<div class="kv-k">Importance</div><div><span class="pill imp-' + esc(imp) + '">' + esc(imp.toUpperCase()) + '</span></div>';
    html += '<div class="kv-k">Progress</div><div><b id="task-detail-progress-value">' + (progressSourceLabel === 'none' && !pct ? '—' : pct + '%') + '</b> <span class="muted">(' + esc(progressSourceLabel) + ')</span></div>';
    if (t.override_provider || t.override_model) {{
      const ovLabel = [t.override_provider, t.override_model].filter(Boolean).join(' / ');
      html += '<div class="kv-k">Model Override</div><div><span class="pill pill-override">' + esc(ovLabel) + '</span> <span class="muted">(overrides Providers Settings routing)</span></div>';
    }}
    if (t.completed_model) {{
      const mMeta = [];
      if (t.completed_provider) mMeta.push(t.completed_provider);
      if (t.completed_session) mMeta.push(t.completed_session);
      html += '<div class="kv-k">Completed By</div><div><span class="pill pill-model">' + esc(t.completed_model) + '</span>' + (mMeta.length ? ' <span class="muted">(' + esc(mMeta.join(' · ')) + ')</span>' : '') + '</div>';
    }}
    if (t.models && t.models.length) {{
      const models = t.models.map(function(m) {{ return (m.provider ? m.provider + ':' : '') + m.model; }});
      html += '<div class="kv-k">Contributing Models</div><div>' + models.map(function(m) {{ return '<span class="pill pill-model">' + esc(m) + '</span>'; }}).join(' ') + '</div>';
    }}
    if (t.quality != null) html += '<div class="kv-k">Quality</div><div><span class="pill">Q: ' + esc(t.quality) + '/5</span></div>';
    if (t.complexity) html += '<div class="kv-k">Complexity</div><div><span class="pill">' + esc(t.complexity.replace('_', ' ')) + '</span></div>';
    if (t.confidence || t.confidence_note) html += '<div class="kv-k">Confidence</div><div>' + esc(t.confidence || '') + (t.confidence_note ? ' — ' + esc(t.confidence_note) : '') + '</div>';
    if (t.tokens_total > 0) {{
      const isEst = (t.tokens_source === 'session' || t.tokens_source === 'session-share');
      const pfx = isEst ? '~' : '';
      const tBits = [];
      if (t.tokens_fresh != null) tBits.push('fresh ' + fmtK(t.tokens_fresh));
      if (t.tokens_output != null) tBits.push('out ' + fmtK(t.tokens_output));
      if (t.tokens_est_usd >= 0.005) tBits.push('est. $' + Number(t.tokens_est_usd).toFixed(2));
      if (t.tokens_source === 'ledger') tBits.push('recorded in ledger');
      else if (t.tokens_source === 'session') tBits.push('completing session');
      else if (t.tokens_source === 'session-share') tBits.push('1/' + (t.tokens_session_tasks || 1) + ' session share');
      if ((t.tokens_agents || []).length) tBits.push('agents: ' + t.tokens_agents.join(', '));
      html += '<div class="kv-k">Tokens Used</div><div><b>' + esc(pfx + fmtK(t.tokens_total)) + '</b> <span class="muted">(' + esc(pfx + Number(t.tokens_total).toLocaleString()) + (tBits.length ? ' · ' + esc(tBits.join(' · ')) : '') + ')</span></div>';
    }}
    const mEntries = Object.entries(t.tokens_models || {{}}).filter(function(kv) {{ return kv[0] && kv[0] !== '?'; }}).sort(function(a, b) {{ return b[1] - a[1]; }});
    if (mEntries.length > 1) {{
      html += '<div class="kv-k">Models Used</div><div>' + mEntries.map(function(kv) {{ return '<span class="pill pill-model">' + esc(kv[0]) + '</span> <span class="muted">' + esc(fmtK(kv[1])) + '</span>'; }}).join(' · ') + '</div>';
    }}
    html += '<div class="kv-k">Estimate</div><div>' + esc(estTxt) + '</div>';
    html += '<div class="kv-k">Elapsed</div><div>' + esc(fmtDur(t.elapsed_seconds || 0)) + '</div>';
    html += '<div class="kv-k">Remaining</div><div>' + remTxt + '</div>';
    html += '<div class="kv-k">Est. Completion</div><div><b>' + esc(t.eta_display || '—') + '</b>' + (t.eta_iso ? ' <span class="muted">(' + esc(t.eta_iso) + ')</span>' : '') + '</div>';
    if (t.note) html += '<div class="kv-k">Progress Note</div><div>' + esc(t.note) + '</div>';
    html += '</div>';

    if (t.task) {{
      html += '<div class="detail-section"><div class="detail-label">Task Description</div><div class="detail-body">' + esc(t.task) + '</div></div>';
    }}
    const extraFields = (t.fields || []).filter(function(f) {{ return f.key !== 'Task'; }});
    if (extraFields.length) {{
      html += '<div class="detail-section"><div class="detail-label">Ledger Fields</div><div class="kv-grid">';
      extraFields.forEach(function(f) {{ html += '<div class="kv-k">' + esc(f.key) + '</div><div class="detail-body">' + esc(f.value) + '</div>'; }});
      html += '</div></div>';
    }}
    if ((t.history || []).length) {{
      html += '<div class="detail-section"><div class="detail-label">Estimate &amp; Status History (latest first)</div>';
      html += '<table><tr><th>Time</th><th>By</th><th>State</th><th>%</th><th>Est</th><th>Rem</th><th>Note</th></tr>';
      t.history.forEach(function(h) {{
        html += '<tr><td>' + esc(h.time) + '</td><td>' + esc(h.actor) + '</td><td>' + esc(h.state) + '</td><td>' + (h.progress_pct != null ? esc(h.progress_pct) + '%' : '—') + '</td><td>' + esc(fmtDur(h.est_seconds)) + '</td><td>' + esc(fmtDur(h.remaining_seconds)) + '</td><td>' + esc(h.note) + '</td></tr>';
      }});
      html += '</table></div>';
    }}
    html += '<div class="detail-section"><div class="detail-label">Update Estimate (Master or Sub-Agent)</div>';
    html += '<div class="cmd-box">python3 -I session-master-kit/master.py t-est ' + esc(t.id) + ' --state in_progress --pct 50 --remaining 30m --by agent-name --note "milestone"</div></div>';
    if (data.auto_refresh && state !== 'done') {{
      const startDis = state === 'in_progress' ? ' disabled' : '';
      const prioDis = imp === 'critical' ? ' disabled' : '';
      html += '<div class="detail-section"><div class="q-actions">'
        + (t.editable ? '<button type="button" id="smk-modal-edit-task-btn" class="btn-primary">Edit T' + esc(t.id) + '</button>' : '')
        + '<button type="button" id="smk-modal-start-task-btn" class="btn-success"' + startDis + '>Start T' + esc(t.id) + '</button>'
        + '<button type="button" id="smk-modal-prio-task-btn" class="btn-warn"' + prioDis + '>Prioritize T' + esc(t.id) + '</button>'
        + '<button type="button" id="smk-modal-close-task-btn" class="btn-danger">Close Task T' + esc(t.id) + '</button>'
        + '<span id="smk-modal-task-action-status" class="q-status"></span>'
        + '</div></div>';
    }}

    bodyEl.innerHTML = html;
    const modalTaskSt = document.getElementById('smk-modal-task-action-status');
    const editTaskBtn = document.getElementById('smk-modal-edit-task-btn');
    if (editTaskBtn) editTaskBtn.addEventListener('click', () => openAddTaskModal(t));
    const modalStartTaskBtn = document.getElementById('smk-modal-start-task-btn');
    if (modalStartTaskBtn) {{
      modalStartTaskBtn.addEventListener('click', function() {{ triggerTaskAction('start', t.id, modalStartTaskBtn, modalTaskSt); }});
    }}
    const modalPrioTaskBtn = document.getElementById('smk-modal-prio-task-btn');
    if (modalPrioTaskBtn) {{
      modalPrioTaskBtn.addEventListener('click', function() {{ triggerTaskAction('prioritize', t.id, modalPrioTaskBtn, modalTaskSt); }});
    }}
    const modalCloseTaskBtn = document.getElementById('smk-modal-close-task-btn');
    if (modalCloseTaskBtn) {{
      modalCloseTaskBtn.addEventListener('click', function() {{ openCloseItemModal('task', t.id); }});
    }}
    modalOpen = true;
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
  }}

  function updateEstimateProgress() {{
    const nowMs = Date.now();
    (data.tasks || []).forEach(function(t) {{
      const state = t.state || 'idle';
      const estimate = Number(t.est_seconds);
      if (t.progress_source !== 'time' || (state !== 'in_progress' && state !== 'review') || !Number.isFinite(estimate) || estimate <= 0) return;
      const elapsed = Math.max(0, Number(t._progressElapsedAtLoad || 0) + (nowMs - taskProgressPageLoadMs) / 1000);
      const pct = Math.max(0, Math.min(99, Math.round(elapsed * 100 / estimate)));
      t.progress_pct = pct;
      t.elapsed_seconds = elapsed;
      const bar = document.getElementById('task-progress-bar-' + String(t.id));
      const label = document.getElementById('task-progress-label-' + String(t.id));
      if (bar) bar.style.width = pct + '%';
      if (label) label.textContent = pct + '%';
      if (modalOpen && openTaskId === String(t.id)) {{
        const detailBar = document.getElementById('task-detail-progress-bar');
        const detailValue = document.getElementById('task-detail-progress-value');
        if (detailBar) detailBar.style.width = pct + '%';
        if (detailValue) detailValue.textContent = pct + '%';
      }}
    }});
  }}
  setInterval(updateEstimateProgress, 1000);

  function fmtBytes(n) {{
    let v = Number(n || 0);
    if (v < 1024) return Math.round(v) + ' B';
    const units = ['KB', 'MB', 'GB', 'TB'];
    for (let i = 0; i < units.length; i++) {{
      v /= 1024;
      if (v < 1024 || i === units.length - 1) {{
        return (v < 10 ? v.toFixed(2) : (v < 100 ? v.toFixed(1) : v.toFixed(0))) + ' ' + units[i];
      }}
    }}
    return v.toFixed(1) + ' TB';
  }}

  function fmtMs(ms) {{
    if (ms == null) return '—';
    const v = Number(ms);
    if (isNaN(v)) return '—';
    if (v < 10) return v.toFixed(2) + ' ms';
    if (v < 100) return v.toFixed(1) + ' ms';
    return Math.round(v) + ' ms';
  }}

  function openSqliteDb(name) {{
    const sq = data.sqlite || {{}};
    const db = (sq.dbs || []).find(function(x) {{ return String(x.name) === String(name); }});
    if (!db) return;
    const st = db.status || 'ok';
    const stCls = st === 'error' ? 'pill-failed' : (st === 'warn' ? 'pill-blocked' : 'pill-done');
    titleEl.innerHTML = 'SQLite · <code>' + esc(db.name) + '</code> <span class="pill ' + stCls + '">' + esc(st.toUpperCase()) + '</span>';
    subEl.textContent = (db.path || '') + (db.mtime ? ' · updated ' + db.mtime : '');

    let html = '<div class="kv-grid">';
    html += '<div class="kv-k">Total Size</div><div><b>' + esc(fmtBytes(db.total_bytes)) + '</b> <span class="muted">(DB ' + esc(fmtBytes(db.size_bytes)) + ' · WAL ' + esc(fmtBytes(db.wal_bytes)) + ' · SHM ' + esc(fmtBytes(db.shm_bytes)) + ')</span></div>';
    html += '<div class="kv-k">Pages / Freelist</div><div>' + esc(String(db.page_count || 0)) + ' × ' + esc(String(db.page_size || 0)) + ' B · freelist ' + esc(String(db.freelist_count || 0)) + ' (' + esc(fmtBytes(db.wasted_bytes)) + ', ' + esc(String(db.wasted_pct || 0)) + '%)</div>';
    html += '<div class="kv-k">Journal / Pragma</div><div><code>' + esc(db.journal_mode || 'unknown') + '</code> · user_version ' + esc(String(db.user_version || 0)) + ' · auto_vacuum ' + esc(String(db.auto_vacuum || 0)) + '</div>';
    html += '<div class="kv-k">Schema</div><div><b>' + esc(String(db.total_rows || 0)) + '</b> rows · ' + esc(String(db.table_count || 0)) + ' tables · ' + esc(String(db.index_count || 0)) + ' indexes' + ((db.fts_tables || []).length ? (' · FTS: <code>' + esc((db.fts_tables || []).join(', ')) + '</code>') : '') + '</div>';
    if (db.query_count > 0) {{
      html += '<div class="kv-k">Recorded Queries</div><div><b>' + esc(String(db.query_count)) + '</b> queries (errors: ' + esc(String(db.error_count || 0)) + ') · avg <b>' + esc(fmtMs(db.avg_query_ms)) + '</b> · p95 ' + esc(fmtMs(db.p95_query_ms)) + ' · min ' + esc(fmtMs(db.min_query_ms)) + ' · max ' + esc(fmtMs(db.max_query_ms)) + '</div>';
      html += '<div class="kv-k">Last Query</div><div><code>' + esc(db.last_op || '—') + '</code> · ' + esc(fmtMs(db.last_query_ms)) + (db.last_query_at ? (' <span class="muted">at ' + esc(db.last_query_at) + '</span>') : '') + '</div>';
    }} else {{
      html += '<div class="kv-k">Recorded Queries</div><div class="muted">0 recorded CLI queries yet (run doc-search.py / code-search.py to record timings)</div>';
    }}
    html += '<div class="kv-k">Live Read Probe</div><div>last <b>' + esc(fmtMs(db.probe_ms)) + '</b> · avg ' + esc(fmtMs(db.probe_avg_ms)) + ' · p95 ' + esc(fmtMs(db.probe_p95_ms)) + ' <span class="muted">(' + esc(String(db.probe_samples || 0)) + ' samples)</span></div>';
    if (db.error) {{
      html += '<div class="kv-k">Error</div><div style="color:var(--danger)">' + esc(db.error) + '</div>';
    }}
    html += '</div>';

    if ((db.tables || []).length) {{
      html += '<div class="detail-section"><div class="detail-label">Tables (' + db.tables.length + ')</div>';
      html += '<table><tr><th>Table</th><th>Rows</th></tr>';
      db.tables.forEach(function(t) {{
        html += '<tr><td><code>' + esc(t.name) + '</code></td><td>' + esc(String(t.rows)) + '</td></tr>';
      }});
      html += '</table></div>';
    }}
    if ((db.indexes || []).length) {{
      html += '<div class="detail-section"><div class="detail-label">Indexes (' + db.indexes.length + ')</div>';
      html += '<div class="detail-body"><code>' + esc(db.indexes.join(', ')) + '</code></div></div>';
    }}
    if ((db.recent_queries || []).length) {{
      html += '<div class="detail-section"><div class="detail-label">Recent Queries (latest first)</div>';
      html += '<table><tr><th>Time</th><th>Tool</th><th>Op</th><th>Duration</th><th>Status</th></tr>';
      db.recent_queries.forEach(function(q) {{
        html += '<tr><td>' + esc(q.time || '—') + '</td><td>' + esc(q.tool || '—') + '</td><td><code>' + esc(q.op || 'query') + '</code></td><td><b>' + esc(fmtMs(q.ms)) + '</b></td><td>' + (q.ok ? '<span class="pill pill-done">OK</span>' : '<span class="pill pill-failed">ERR</span>') + '</td></tr>';
      }});
      html += '</table></div>';
    }}

    bodyEl.innerHTML = html;
    modalOpen = true;
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
  }}

  function openQuestion(id) {{
    const q = (data.questions || []).find(function(x) {{ return String(x.id) === String(id); }});
    if (!q) return;
    titleEl.innerHTML = 'Q' + esc(q.id) + ' · ' + esc(q.title) + ' <span class="pill pill-blocked">' + esc((q.status || 'open').toUpperCase()) + '</span>';
    subEl.textContent = (q.asked ? 'Asked: ' + q.asked : '') + (q.board ? ' · Board: ' + q.board : '');

    let html = '';
    if (q.question) {{
      html += '<div class="detail-section" style="margin-top:0;border-top:none;padding-top:0"><div class="detail-label">Question</div><div class="detail-body">' + esc(q.question) + '</div></div>';
    }}
    if (q.default) {{
      html += '<div class="detail-section"><div class="detail-label">Default (bare "OK")</div><div class="detail-body"><b>' + esc(q.default) + '</b></div></div>';
    }}
    const extraFields = (q.fields || []).filter(function(f) {{ return f.key !== 'Question' && f.key !== 'Default (OK =)'; }});
    if (extraFields.length) {{
      html += '<div class="detail-section"><div class="detail-label">Details</div><div class="kv-grid">';
      extraFields.forEach(function(f) {{ html += '<div class="kv-k">' + esc(f.key) + '</div><div class="detail-body">' + esc(f.value) + '</div>'; }});
      html += '</div></div>';
    }}
    if (data.auto_refresh) {{
      const optMatches = String(q.question || '').match(/\\([a-z]\\)\\s*[^()\\n;]+/gi) || [];
      html += '<div class="detail-section"><div class="detail-label">Answer Question</div><div class="q-form">';
      if (q.default || optMatches.length) {{
        html += '<div class="q-quick-opts">';
        if (q.default) {{
          html += '<button type="button" class="reset-btn" data-q-fill="OK">Accept Default (OK)</button>';
        }}
        optMatches.slice(0, 6).forEach(function(opt) {{
          const clean = opt.trim().replace(/[?.!,;\\s]+$/, '');
          const label = clean.length > 42 ? clean.slice(0, 40) + '…' : clean;
          html += '<button type="button" class="reset-btn" data-q-fill="' + esc(clean) + '">' + esc(label) + '</button>';
        }});
        html += '</div>';
      }}
      html += '<textarea id="smk-q-answer-input" name="q_answer" class="q-textarea" placeholder="Type your answer (or click an option above)..."></textarea>';
      html += '<div class="q-actions"><button type="button" id="smk-q-answer-submit" class="btn-primary">Submit Answer</button><button type="button" id="smk-modal-close-q-btn" class="btn-danger">Close Question</button><span id="smk-q-answer-status" class="q-status"></span></div>';
      html += '</div></div>';
    }}
    html += '<div class="detail-section"><div class="detail-label">Answer via CLI</div>';
    html += '<div class="cmd-box">python3 -I session-master-kit/master.py q-answer ' + esc(q.id) + ' "answer text"</div></div>';

    bodyEl.innerHTML = html;
    const ansInput = document.getElementById('smk-q-answer-input');
    const ansBtn = document.getElementById('smk-q-answer-submit');
    const modalCloseQBtn = document.getElementById('smk-modal-close-q-btn');
    const ansStatus = document.getElementById('smk-q-answer-status');
    if (modalCloseQBtn) {{
      modalCloseQBtn.addEventListener('click', function() {{ openCloseItemModal('question', q.id); }});
    }}
    bodyEl.querySelectorAll('button[data-q-fill]').forEach(function(b) {{
      b.addEventListener('click', function() {{
        if (ansInput) {{ ansInput.value = b.dataset.qFill; ansInput.focus(); }}
      }});
    }});
    if (ansBtn && ansInput) {{
      ansBtn.addEventListener('click', function() {{
        const ans = ansInput.value.trim();
        if (!ans) {{
          if (ansStatus) {{ ansStatus.className = 'q-status err'; ansStatus.textContent = 'Please enter an answer first.'; }}
          ansInput.focus();
          return;
        }}
        ansBtn.disabled = true;
        if (ansStatus) {{ ansStatus.className = 'q-status muted'; ansStatus.textContent = 'Saving answer...'; }}
        fetch('/api/q-answer', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ id: q.id, answer: ans }})
        }}).then(function(resp) {{
          return resp.json().then(function(j) {{ return {{ ok: resp.ok && j.ok, data: j }}; }});
        }}).then(function(res) {{
          if (res.ok) {{
            if (ansStatus) {{ ansStatus.className = 'q-status ok'; ansStatus.textContent = 'Answered! Refreshing...'; }}
            setTimeout(function() {{ window.location.reload(); }}, 350);
          }} else {{
            ansBtn.disabled = false;
            if (ansStatus) {{ ansStatus.className = 'q-status err'; ansStatus.textContent = (res.data && res.data.error) || 'Failed to save answer.'; }}
          }}
        }}).catch(function(err) {{
          ansBtn.disabled = false;
          if (ansStatus) {{ ansStatus.className = 'q-status err'; ansStatus.textContent = 'Request failed: ' + err; }}
        }});
      }});
    }}
    modalOpen = true;
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
  }}

  document.querySelectorAll('[data-comment-note]').forEach(button => {{
    button.addEventListener('click', () => {{
      const id = button.dataset.commentNote;
      titleEl.textContent = 'Comment on ' + id;
      subEl.textContent = 'Saved in the project improvement ledger';
      bodyEl.innerHTML = '<form class="t-form"><label for="smk-note-text">Comment or instruction</label>'
        + '<textarea id="smk-note-text" class="t-input" rows="5" maxlength="4000" required></textarea>'
        + '<div><button class="btn-primary" type="submit">Save comment</button></div><div role="status"></div></form>';
      const form = bodyEl.querySelector('form');
      const input = form.querySelector('textarea');
      form.addEventListener('submit', async ev => {{
        ev.preventDefault();
        const save = form.querySelector('button');
        const status = form.querySelector('[role=status]');
        save.disabled = true;
        try {{
          const response = await fetch('/api/improvement-comment', {{
            method: 'POST', headers: {{'Content-Type': 'application/json'}},
            body: JSON.stringify({{id, text: input.value, fence: data.master.fence_token, server_id: restart.dataset.server}})
          }});
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || 'Comment failed');
          window.location.reload();
        }} catch (error) {{
          status.textContent = error.message;
          save.disabled = false;
        }}
      }});
      modalOpen = true;
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      input.focus();
    }});
  }});

  function openAddTaskModal(editTask) {{
    if (!data.auto_refresh) return;
    if (typeof closePanelSettings === 'function' && settingsPanelOpen) closePanelSettings();
    if (typeof setPanelsMenuOpen === 'function' && panelsMenuOpen) setPanelsMenuOpen(false);
    const m = data.master || {{}};
    const mName = m.name || '(none)';
    const mState = (m.state || (m.alive ? 'alive' : 'none')).toUpperCase();
    titleEl.innerHTML = 'New Task <span class="pill pill-in_progress">FOR MASTER TRIAGE</span>';
    subEl.textContent = 'Target master: ' + mName + ' (' + mState + ') · Added to open tasks & posted to master inbox';

    let html = '<div class="t-note-box">Submitted tasks are added to the project ledger and posted to the <b>master session inbox</b> so the master can review, estimate, clarify, or delegate them.</div>';
    html += '<form id="smk-t-form" class="t-form" style="margin-top:10px">';
    html += '<div class="t-field"><label for="smk-t-title">Task Title *</label><input id="smk-t-title" name="t_title" type="text" class="t-input" maxlength="200" required placeholder="Short imperative title (e.g. Add OAuth token refresh)"></div>';
    html += '<div class="t-field"><label for="smk-t-desc">Description / Context for Master</label><textarea id="smk-t-desc" name="t_desc" class="q-textarea" maxlength="4000" placeholder="Goals, constraints, files, or open questions for the master session to process &amp; decide..."></textarea></div>';
    html += '<div class="t-grid">';
    const selectedProject = projectFilter.value.slice(2) || data.project;
    const projects = new Set([data.project, ...data.tasks.map(t => t.project).filter(Boolean)]);
    html += '<div class="t-field"><label for="smk-t-project">Target project</label><input id="smk-t-project" class="t-input" list="smk-projects" maxlength="120" required value="' + esc(selectedProject) + '"><datalist id="smk-projects">';
    projects.forEach(name => {{ html += '<option value="' + esc(name) + '"></option>'; }});
    html += '</datalist></div>';
    html += '<div class="t-field"><label for="smk-t-imp">Priority</label><select id="smk-t-imp" name="t_importance" class="t-select"><option value="critical">Critical</option><option value="high">High</option><option value="medium" selected>Medium</option><option value="low">Low</option></select></div>';
    html += '<div class="t-field"><label for="smk-t-cat">Category (optional)</label><select id="smk-t-cat" name="t_category" class="t-select"><option value="">(master decides)</option>';
    (data.task_categories || []).forEach(function(c) {{
      html += '<option value="' + esc(c) + '">' + esc(c) + '</option>';
    }});
    html += '</select></div>';
    if (data.has_task_progress) {{
      html += '<div class="t-field"><label for="smk-t-est">Estimate (optional)</label><input id="smk-t-est" name="t_est" type="text" class="t-input" maxlength="30" placeholder="e.g. 30m, 2h"></div>';
    }}
    const gsCatalog = (data.general_settings && data.general_settings.providers_catalog) || [];
    html += '<div class="t-field"><label for="smk-t-prov">Provider override (optional)</label><select id="smk-t-prov" name="t_provider" class="t-select"><option value="">(auto — Providers Settings)</option>';
    gsCatalog.forEach(function(pc) {{
      const tags = [];
      if (pc.is_master) tags.push('master');
      else if (pc.enabled) tags.push('enabled');
      else if (pc.detected) tags.push('available');
      const pq = pc.quota || {{}};
      if (pq.remaining_pct != null) {{
        const remS = Math.round(Number(pq.remaining_pct)) + '% left';
        tags.push(pq.status === 'exhausted' ? (remS + ' — exhausted') : (pq.status === 'low' ? (remS + ' — low') : remS));
      }} else if (pc.is_local) {{
        tags.push('local');
      }}
      const noLocal = pc.is_local && !(pc.installed_models || []).length;
      if (noLocal) tags.push(pc.model_discovery === 'empty' ? 'no local models' : 'model probe unavailable');
      const suffix = tags.length ? (' [' + tags.join(', ') + ']') : '';
      html += '<option value="' + esc(pc.id) + '"' + (noLocal ? ' disabled' : '') + '>' + esc((pc.label || pc.id) + suffix) + '</option>';
    }});
    html += '</select></div>';
    html += '<div class="t-field"><label for="smk-t-model">Model override (optional)</label><select id="smk-t-model" name="t_model" class="t-select"><option value="">(auto / provider default)</option></select>'
      + '<input id="smk-t-model-custom" type="text" class="t-input" maxlength="80" placeholder="Enter custom model id (e.g. o3, qwen2.5-coder:32b)" style="display:none;margin-top:4px"></div>';
    html += '</div>';
    html += '<div class="q-actions"><button type="submit" id="smk-t-submit" class="btn-primary">Submit to Master</button><span id="smk-t-status" class="q-status"></span></div>';
    html += '</form>';

    bodyEl.innerHTML = html;
    const formEl = document.getElementById('smk-t-form');
    const titleInp = document.getElementById('smk-t-title');
    const descInp = document.getElementById('smk-t-desc');
    const impSel = document.getElementById('smk-t-imp');
    const catInp = document.getElementById('smk-t-cat');
    const estInp = document.getElementById('smk-t-est');
    const provSel = document.getElementById('smk-t-prov');
    const modelSel = document.getElementById('smk-t-model');
    const modelCustomInp = document.getElementById('smk-t-model-custom');
    const subBtn = document.getElementById('smk-t-submit');
    const stEl = document.getElementById('smk-t-status');
    if (editTask) {{
      titleEl.textContent = 'Edit T' + editTask.id;
      subEl.textContent = 'Only tasks that have never started can be edited.';
      bodyEl.querySelector('.t-note-box').hidden = true;
      openTaskId = null;
      bodyEl.scrollTop = 0;
      impSel.value = editTask.importance;
      catInp.value = editTask.category || '';
      if (editTask.category) catInp.options[0].disabled = true;
      if (estInp && editTask.est_seconds != null) {{
        estInp.value = editTask.est_seconds % 60 ? editTask.est_seconds + 's' : (editTask.est_seconds / 60) + 'm';
        estInp.required = true;
      }}
      const projectInp = document.getElementById('smk-t-project');
      if (projectInp) {{
        projectInp.value = editTask.project || '';
        projectInp.required = !!editTask.project;
      }}
      titleInp.value = editTask.title;
      descInp.value = editTask.task;
      subBtn.textContent = 'Save changes';
    }}

    function populateModelOptions(selectedProv) {{
      if (!modelSel) return;
      const prev = modelSel.value;
      let mhtml = '<option value="">(auto / provider default)</option>';
      function renderModelOpt(md, provId) {{
        if (md.available !== true) return '';
        const pAttr = provId ? (' data-prov="' + esc(provId) + '"') : '';
        return '<option value="' + esc(md.name) + '"' + pAttr + '>' + esc(md.name) + '</option>';
      }}
      if (selectedProv) {{
        const pc = gsCatalog.find(function(x) {{ return x.id === selectedProv; }});
        const details = (pc && pc.models_detail) || [];
        details.forEach(function(md) {{ mhtml += renderModelOpt(md, ''); }});
      }} else {{
        const shown = gsCatalog.filter(function(pc) {{ return pc.enabled || pc.detected; }});
        (shown.length ? shown : gsCatalog).forEach(function(pc) {{
          const details = pc.models_detail || [];
          if (!details.length) return;
          const pq = pc.quota || {{}};
          let grpTag = '';
          if (pq.remaining_pct != null) {{
            const remS = Math.round(Number(pq.remaining_pct)) + '% left';
            grpTag = ' (' + (pq.status === 'exhausted' ? (remS + ' — exhausted') : remS) + ')';
          }} else if (pc.is_local) {{
            grpTag = ' (local)';
          }}
          mhtml += '<optgroup label="' + esc((pc.label || pc.id) + grpTag) + '">';
          details.forEach(function(md) {{ mhtml += renderModelOpt(md, pc.id); }});
          mhtml += '</optgroup>';
        }});
      }}
      mhtml += '<option value="__custom__">Custom model...</option>';
      modelSel.innerHTML = mhtml;
      if (prev && Array.from(modelSel.options).some(function(o) {{ return o.value === prev; }})) {{
        modelSel.value = prev;
      }} else {{
        modelSel.value = '';
      }}
      if (modelCustomInp) modelCustomInp.style.display = (modelSel.value === '__custom__') ? '' : 'none';
    }}
    if (editTask && editTask.override_provider) provSel.value = editTask.override_provider;
    populateModelOptions(provSel.value);
    if (editTask && editTask.override_model) {{
      modelSel.value = editTask.override_model;
      if (!modelSel.value) {{
        modelSel.value = '__custom__';
        modelCustomInp.value = editTask.override_model;
        modelCustomInp.style.display = '';
      }}
    }}
    // Omit unchanged scheduling and routing fields, including unavailable model overrides.
    const initialProvider = provSel.value;
    const initialEstimate = estInp ? estInp.value : '';
    if (provSel) provSel.addEventListener('change', function() {{
      populateModelOptions(provSel.value);
    }});
    if (modelSel) modelSel.addEventListener('change', function() {{
      const isCust = modelSel.value === '__custom__';
      if (modelCustomInp) {{
        modelCustomInp.style.display = isCust ? '' : 'none';
        if (isCust) setTimeout(function() {{ modelCustomInp.focus(); }}, 10);
      }}
      const opt = modelSel.options[modelSel.selectedIndex];
      if (!isCust && opt && opt.dataset && opt.dataset.prov && provSel && !provSel.value) {{
        provSel.value = opt.dataset.prov;
      }}
    }});

    function submitTask(ev) {{
      if (ev) ev.preventDefault();
      const title = titleInp ? titleInp.value.trim() : '';
      const description = descInp ? descInp.value.trim() : '';
      const importance = impSel ? impSel.value : 'medium';
      const project = document.getElementById('smk-t-project').value;
      const category = catInp ? catInp.value.trim() : '';
      const est = estInp ? estInp.value.trim() : '';
      const provider = provSel ? provSel.value.trim() : '';
      const rawModel = modelSel ? modelSel.value : '';
      const model = (rawModel === '__custom__') ? (modelCustomInp ? modelCustomInp.value.trim() : '') : rawModel.trim();
      if (!title) {{
        if (stEl) {{ stEl.className = 'q-status err'; stEl.textContent = 'Please enter a task title.'; }}
        if (titleInp) titleInp.focus();
        return;
      }}
      if (subBtn) subBtn.disabled = true;
      const changes = {{}};
      if (editTask) {{
        if (importance !== editTask.importance) changes.importance = importance;
        if (est !== initialEstimate) changes.est = est;
        if (category && category !== editTask.category) changes.category = category;
        if (provider !== initialProvider || model !== editTask.override_model) Object.assign(changes, {{provider, model}});
        const projectInp = document.getElementById('smk-t-project');
        if (projectInp && projectInp.value !== editTask.project) changes.project = projectInp.value;
      }}
      if (stEl) {{ stEl.className = 'q-status muted'; stEl.textContent = editTask ? 'Saving changes...' : 'Submitting task to master...'; }}
      fetch(editTask ? '/api/t-edit' : '/api/t-add', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(editTask ? {{id: editTask.id, version: editTask.edit_version, title, description, ...changes}} : {{ title: title, description: description, project: project, importance: importance, category: category, est: est, provider: provider, model: model }})
      }}).then(function(resp) {{
        return resp.json().then(function(j) {{ return {{ ok: resp.ok && j.ok, data: j }}; }});
      }}).then(function(res) {{
        if (res.ok) {{
          if (!editTask && projectFilter.value && projectFilter.value !== 'p:' + project.trim()) {{
            try {{ sessionStorage.removeItem(projectFilterKey); }} catch (e) {{}}
          }}
          if (stEl) {{ stEl.className = 'q-status ok'; stEl.textContent = (res.data && res.data.message) ? (res.data.message + ' Refreshing...') : 'Task submitted! Refreshing...'; }}
          setTimeout(function() {{ window.location.reload(); }}, 450);
        }} else {{
          if (subBtn) subBtn.disabled = false;
          if (stEl) {{ stEl.className = 'q-status err'; stEl.textContent = (res.data && res.data.error) || 'Failed to add task.'; }}
        }}
      }}).catch(function(err) {{
        if (subBtn) subBtn.disabled = false;
        if (stEl) {{ stEl.className = 'q-status err'; stEl.textContent = 'Request failed: ' + err; }}
      }});
    }}

    if (formEl) formEl.addEventListener('submit', submitTask);
    if (descInp) {{
      descInp.addEventListener('keydown', function(ev) {{
        if ((ev.metaKey || ev.ctrlKey) && ev.key === 'Enter') submitTask(ev);
      }});
    }}
    modalOpen = true;
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
    if (titleInp) setTimeout(function() {{ titleInp.focus(); }}, 10);
  }}
  const addTaskBtn = document.getElementById('smk-add-task-btn');
  if (addTaskBtn) {{
    addTaskBtn.addEventListener('click', function(ev) {{
      ev.stopPropagation();
      openAddTaskModal();
    }});
  }}

  function openCloseItemModal(kind, id) {{
    if (!data.auto_refresh) return;
    if (typeof closePanelSettings === 'function' && settingsPanelOpen) closePanelSettings();
    if (typeof setPanelsMenuOpen === 'function' && panelsMenuOpen) setPanelsMenuOpen(false);
    const isTask = kind === 'task';
    const item = isTask
      ? (data.tasks || []).find(function(x) {{ return String(x.id) === String(id); }})
      : (data.questions || []).find(function(x) {{ return String(x.id) === String(id); }});
    const label = (isTask ? 'T' : 'Q') + String(id);
    const itemTitle = item ? (item.title || '') : '';
    titleEl.innerHTML = 'Close ' + (isTask ? 'Task ' : 'Question ') + esc(label);
    subEl.textContent = itemTitle;

    let html = '<form id="smk-close-item-form" class="t-form">';
    if (isTask) {{
      html += '<div class="t-field"><label for="smk-close-outcome">Outcome</label><select id="smk-close-outcome" name="close_outcome" class="t-select">';
      html += '<option value="done" selected>Done (completed)</option>';
      html += '<option value="cancelled">Cancelled</option>';
      html += '<option value="superseded">Superseded</option>';
      html += '<option value="duplicate">Duplicate</option>';
      html += '<option value="failed">Failed</option>';
      html += '</select></div>';
      html += '<div class="t-field"><label for="smk-close-note">Closing Note / Result (optional)</label><input id="smk-close-note" name="close_note" type="text" class="t-input" maxlength="1000" placeholder="Closed from dashboard"></div>';
    }} else {{
      if (item && item.default) {{
        html += '<div class="q-quick-opts"><button type="button" class="reset-btn" id="smk-close-q-default">Accept Default (OK)</button></div>';
      }}
      html += '<div class="t-field"><label for="smk-close-note">Closing Answer / Reason (optional)</label><input id="smk-close-note" name="close_note" type="text" class="t-input" maxlength="1000" placeholder="Closed from dashboard"></div>';
    }}
    html += '<div class="q-actions"><button type="submit" id="smk-close-submit" class="btn-danger">Close ' + esc(label) + '</button><button type="button" id="smk-close-cancel" class="reset-btn">Cancel</button><span id="smk-close-status" class="q-status"></span></div>';
    html += '</form>';

    bodyEl.innerHTML = html;
    const formEl = document.getElementById('smk-close-item-form');
    const outSel = document.getElementById('smk-close-outcome');
    const noteInp = document.getElementById('smk-close-note');
    const defBtn = document.getElementById('smk-close-q-default');
    const subBtn = document.getElementById('smk-close-submit');
    const cancelBtn = document.getElementById('smk-close-cancel');
    const stEl = document.getElementById('smk-close-status');
    if (cancelBtn) cancelBtn.addEventListener('click', closeModal);
    if (defBtn && noteInp) {{
      defBtn.addEventListener('click', function() {{ noteInp.value = 'OK'; noteInp.focus(); }});
    }}
    if (formEl) {{
      formEl.addEventListener('submit', function(ev) {{
        ev.preventDefault();
        if (subBtn) subBtn.disabled = true;
        if (stEl) {{ stEl.className = 'q-status muted'; stEl.textContent = 'Closing ' + label + '...'; }}
        const endpoint = isTask ? '/api/t-close' : '/api/q-close';
        const payload = isTask
          ? {{ id: id, outcome: outSel ? outSel.value : 'done', result: noteInp ? noteInp.value.trim() : '' }}
          : {{ id: id, reason: noteInp ? noteInp.value.trim() : '' }};
        fetch(endpoint, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(payload)
        }}).then(function(resp) {{
          return resp.json().then(function(j) {{ return {{ ok: resp.ok && j.ok, data: j }}; }});
        }}).then(function(res) {{
          if (res.ok) {{
            if (stEl) {{ stEl.className = 'q-status ok'; stEl.textContent = (res.data && res.data.message) ? (res.data.message + ' Refreshing...') : (label + ' closed! Refreshing...'); }}
            setTimeout(function() {{ window.location.reload(); }}, 350);
          }} else {{
            if (subBtn) subBtn.disabled = false;
            if (stEl) {{ stEl.className = 'q-status err'; stEl.textContent = (res.data && res.data.error) || ('Failed to close ' + label + '.'); }}
          }}
        }}).catch(function(err) {{
          if (subBtn) subBtn.disabled = false;
          if (stEl) {{ stEl.className = 'q-status err'; stEl.textContent = 'Request failed: ' + err; }}
        }});
      }});
    }}
    modalOpen = true;
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
    if (noteInp) setTimeout(function() {{ noteInp.focus(); }}, 10);
  }}

  function triggerTaskAction(action, id, btnEl, statusEl) {{
    if (!data.auto_refresh) return;
    const isStart = action === 'start';
    const endpoint = '/api/t-' + action;
    const origText = btnEl ? btnEl.textContent : '';
    if (btnEl) {{
      btnEl.disabled = true;
      btnEl.textContent = action === 'reset' ? 'Resetting...' : (isStart ? 'Starting...' : 'Bumping...');
    }}
    if (statusEl) {{
      statusEl.className = 'q-status muted';
      statusEl.textContent = (isStart ? 'Starting T' : 'Prioritizing T') + id + '...';
    }}
    fetch(endpoint, {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ id: id }})
    }}).then(function(resp) {{
      return resp.json().then(function(j) {{ return {{ ok: resp.ok && j.ok, data: j }}; }});
    }}).then(function(res) {{
      if (res.ok) {{
        if (statusEl) {{
          statusEl.className = 'q-status ok';
          statusEl.textContent = ((res.data && res.data.message) || 'Updated!') + ' Refreshing...';
        }}
        setTimeout(function() {{ window.location.reload(); }}, 300);
      }} else {{
        if (btnEl) {{ btnEl.disabled = false; btnEl.textContent = origText; }}
        const errMsg = (res.data && res.data.error) || ('Failed to ' + action + ' T' + id);
        if (statusEl) {{ statusEl.className = 'q-status err'; statusEl.textContent = errMsg; }}
        else if (action === 'reset') window.alert(errMsg);
      }}
    }}).catch(function(err) {{
      if (btnEl) {{ btnEl.disabled = false; btnEl.textContent = origText; }}
      if (statusEl) {{ statusEl.className = 'q-status err'; statusEl.textContent = 'Request failed: ' + err; }}
    }});
  }}

  document.addEventListener('click', function(ev) {{
    const resetBtn = ev.target.closest('[data-reset-task]');
    if (resetBtn) {{
      if (!resetBtn.disabled) triggerTaskAction('reset', resetBtn.dataset.resetTask, resetBtn, null);
      return;
    }}
    const editBtn = ev.target.closest('[data-edit-task]');
    if (editBtn) {{
      const task = data.tasks.find(t => String(t.id) === editBtn.dataset.editTask);
      if (task && task.editable) openAddTaskModal(task);
      return;
    }}
    const startTaskBtn = ev.target && ev.target.closest ? ev.target.closest('.item-start-btn[data-start-task]') : null;
    if (startTaskBtn) {{
      ev.stopPropagation();
      if (!startTaskBtn.disabled) triggerTaskAction('start', startTaskBtn.dataset.startTask, startTaskBtn, null);
      return;
    }}
    const prioTaskBtn = ev.target && ev.target.closest ? ev.target.closest('.item-prio-btn[data-prio-task]') : null;
    if (prioTaskBtn) {{
      ev.stopPropagation();
      if (!prioTaskBtn.disabled) triggerTaskAction('prioritize', prioTaskBtn.dataset.prioTask, prioTaskBtn, null);
      return;
    }}
    const closeItemBtn = ev.target && ev.target.closest ? ev.target.closest('.item-close-btn[data-close-kind]') : null;
    if (closeItemBtn) {{
      ev.stopPropagation();
      openCloseItemModal(closeItemBtn.dataset.closeKind, closeItemBtn.dataset.closeId);
      return;
    }}
    const card = ev.target.closest('.clickable[data-kind]');
    if (card) {{
      if (card.dataset.kind === 'task') openTask(card.dataset.id);
      else if (card.dataset.kind === 'question') openQuestion(card.dataset.id);
      else if (card.dataset.kind === 'sqlite') openSqliteDb(card.dataset.id);
    }}
  }});
  document.addEventListener('keydown', function(ev) {{
    if (ev.key === 'Escape' && modalOpen) {{ closeModal(); return; }}
    if ((ev.key === 'Enter' || ev.key === ' ') && document.activeElement && document.activeElement.matches('.clickable[data-kind]')) {{
      ev.preventDefault();
      const card = document.activeElement;
      if (card.dataset.kind === 'task') openTask(card.dataset.id);
      else if (card.dataset.kind === 'question') openQuestion(card.dataset.id);
      else if (card.dataset.kind === 'sqlite') openSqliteDb(card.dataset.id);
    }}
  }});
  closeBtn.addEventListener('click', closeModal);
  modal.addEventListener('click', function(ev) {{ if (ev.target === modal) closeModal(); }});
  function setChartMode(mode) {{
    const isAll = mode === 'all';
    document.querySelectorAll('.chart-prov-view').forEach(function(v) {{
      const f = v.querySelector('.chart-mode-fresh');
      const a = v.querySelector('.chart-mode-all');
      if (f) f.style.display = isAll ? 'none' : '';
      if (a) a.style.display = isAll ? '' : 'none';
    }});
    document.querySelectorAll('.chart-tab').forEach(function(btn) {{
      btn.classList.toggle('active', btn.dataset.chartMode === (isAll ? 'all' : 'fresh'));
    }});
    try {{ sessionStorage.setItem('smk_chart_mode', isAll ? 'all' : 'fresh'); }} catch (e) {{}}
    writeCookie('smk_chart_mode', isAll ? 'all' : 'fresh', 31536000);
    if (settingsPanelOpen === 'chart-24h') {{
      const psSel = document.querySelector('.panel-settings-pop select[data-ps-key="mode"]');
      if (psSel) psSel.value = isAll ? 'all' : 'fresh';
    }}
    updateSettingsBtnState('chart-24h');
  }}
  function setChartProvider(prov) {{
    const sel = document.getElementById('smk-chart-provider');
    const views = document.querySelectorAll('.chart-prov-view');
    let matched = false;
    views.forEach(function(v) {{
      const hit = v.dataset.chartProv === prov;
      if (hit) matched = true;
    }});
    const target = matched ? prov : 'all';
    views.forEach(function(v) {{
      v.style.display = v.dataset.chartProv === target ? '' : 'none';
    }});
    if (sel) sel.value = target;
    writeCookie('smk_chart_provider', target, 31536000);
    if (settingsPanelOpen === 'chart-24h') {{
      const psSel = document.querySelector('.panel-settings-pop select[data-ps-key="provider"]');
      if (psSel) psSel.value = target;
    }}
    updateSettingsBtnState('chart-24h');
  }}
  // Keep each chart range independent and cookie-persisted while sharing the provider/series controls.
  function setTokenChartRange(chartKey, range) {{
    const choices = ['24h', 'weekly', '2weeks', 'monthly'];
    const fallback = chartKey === 'upper' ? '24h' : 'weekly';
    const target = choices.indexOf(range) >= 0 ? range : fallback;
    const group = document.querySelector('.chart-range-group[data-chart-group="' + chartKey + '"]');
    if (!group) return;
    group.querySelectorAll('.chart-range-view').forEach(function(view) {{
      view.style.display = view.dataset.chartRange === target ? '' : 'none';
    }});
    const selector = document.querySelector('.chart-range-select[data-chart-range-select="' + chartKey + '"]');
    if (selector) selector.value = target;
    const panelId = chartKey === 'upper' ? 'chart-24h' : 'chart-history';
    const card = document.querySelector('.card[data-panel-id="' + panelId + '"]');
    const title = card && card.querySelector('.token-chart-title');
    const labels = {{'24h': 'Last 24h', weekly: 'Weekly', '2weeks': '2 Weeks', monthly: 'Monthly'}};
    if (title) title.textContent = 'Token Usage (' + labels[target] + ')';
    writeCookie('smk_chart_range_' + chartKey, target, 31536000);
  }}
  document.querySelectorAll('.chart-range-select').forEach(function(sel) {{
    sel.addEventListener('change', function() {{ setTokenChartRange(sel.dataset.chartRangeSelect, sel.value); }});
  }});
  document.querySelectorAll('.chart-tab').forEach(function(btn) {{
    btn.addEventListener('click', function() {{ setChartMode(btn.dataset.chartMode); }});
  }});
  const chartProvSel = document.getElementById('smk-chart-provider');
  if (chartProvSel) {{
    chartProvSel.addEventListener('change', function() {{ setChartProvider(chartProvSel.value); }});
  }}

  // Drag-and-drop panel reordering & per-panel settings persisted in cookies
  const COOKIE_NAME = 'smk_panel_order';
  const HIDDEN_COOKIE = 'smk_hidden_panels';
  const SETTINGS_COOKIE = 'smk_panel_settings';
  const grid = document.getElementById('smk-grid');
  const SCROLL_STATE_KEY = 'smk_scroll_v1:' + encodeURIComponent(data.project_key || data.project || window.location.pathname);
  const projectFilter = document.getElementById('smk-task-project');
  const projectFilterKey = 'smk_task_project:' + data.project_key;
  try {{
    projectFilter.value = sessionStorage.getItem(projectFilterKey) || '';
    if (projectFilter.selectedIndex < 0) {{
      projectFilter.value = '';
      sessionStorage.removeItem(projectFilterKey);
    }}
  }} catch (e) {{}}
  projectFilter.addEventListener('change', function() {{
    try {{ sessionStorage.setItem(projectFilterKey, projectFilter.value); }} catch (e) {{}}
    applyPanelSettings('tasks');
    projectFilter.closest('.card').querySelector('.card-body').scrollTop = 0;
  }});
  let savedScrollState = null;
  let scrollSaveTimer = null;
  let scrollRestoreReady = false;
  const panelsBtn = document.getElementById('smk-panels-btn');
  const panelsMenu = document.getElementById('smk-panels-menu');
  const MAX_HEIGHT_FIELD = {{ key: 'maxHeight', label: 'Max height (scroll)', type: 'select', def: '420', options: [['260', 'Compact (260px)'], ['420', 'Standard (420px)'], ['640', 'Tall (640px)'], ['0', 'Auto (no scroll)']] }};
  const PANEL_SCHEMAS = {{
    'context': [
      {{ key: 'subagentsLimit', label: 'Max subagents', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 0] }},
      {{ key: 'showSubagents', label: 'Show subagents list', type: 'bool', def: true }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }}
    ],
    'efficiency': [
      {{ key: 'showDetails', label: 'Show fresh / re-reads line', type: 'bool', def: true }},
      {{ key: 'showColdCache', label: 'Show cold-cache warnings', type: 'bool', def: true }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }}
    ],
    'chart-24h': [
      {{ key: 'mode', label: 'Series mode', type: 'select', def: 'fresh', sync: 'chartMode', options: [['fresh', 'Fresh (In / Out)'], ['all', 'All (+ Cache Read)']] }},
      {{ key: 'provider', label: 'Provider filter', type: 'chartProvider', def: 'all', sync: 'chartProvider' }},
      {{ key: 'showLegend', label: 'Show legend', type: 'bool', def: true }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: true }}
    ],
    'task-groups': [
      {{ key: 'limit', label: 'Max rows', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 0] }},
      {{ key: 'sortBy', label: 'Sort by', type: 'select', def: 'weekly', options: [['weekly', 'Weekly tokens (high)'], ['daily', 'Daily tokens (high)'], ['group', 'Group name (A-Z)']] }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }}
    ],
    'agents': [
      {{ key: 'limit', label: 'Max rows', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 0] }},
      {{ key: 'sortBy', label: 'Sort by', type: 'select', def: 'weekly', options: [['weekly', 'Weekly tokens (high)'], ['daily', 'Daily tokens (high)'], ['agent', 'Agent name (A-Z)']] }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }}
    ],
    'activities': [
      {{ key: 'limit', label: 'Top N activities', type: 'number', min: 0, max: 30, def: 5, hint: '0 = all', presets: [5, 10, 20, 0] }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }}
    ],
    'tasks': [
      {{ key: 'recentLimit', label: 'Last N completed tasks', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 25, 0] }},
      {{ key: 'openLimit', label: 'Max open tasks', type: 'number', min: 0, max: 50, def: 0, hint: '0 = all', presets: [5, 10, 0] }},
      {{ key: 'showRecent', label: 'Show recently completed', type: 'bool', def: true }},
      {{ key: 'recentExpanded', label: 'Completed section', type: 'select', def: 'auto', options: [['auto', 'Auto (open if no open tasks)'], ['always', 'Always expanded'], ['never', 'Collapsed by default']] }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: true }}
    ],
    'questions': [
      {{ key: 'limit', label: 'Max questions', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [3, 5, 10, 0] }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }}
    ],
    'procs': [
      {{ key: 'limit', label: 'Max rows', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [5, 10, 25, 0] }},
      {{ key: 'runningOnly', label: 'Running only', type: 'bool', def: false }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }}
    ],
    'locks': [
      {{ key: 'limit', label: 'Max locks', type: 'number', min: 0, max: 50, def: 5, hint: '0 = all', presets: [5, 10, 25, 0] }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: false }}
    ],
    'general-settings': [
      {{ key: 'showAll', label: 'Show undetected providers', type: 'bool', def: false }},
      {{ key: 'showUsageTable', label: 'Show usage by provider table', type: 'bool', def: true }},
      {{ key: 'sortBy', label: 'Sort usage table by', type: 'select', def: 'provider', options: [['provider', 'Provider (A-Z)'], ['est_usd', 'Est. USD (high)'], ['fresh', 'Fresh tokens (high)'], ['total_in', 'Total In (high)'], ['sessions', 'Rows (high)']] }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: true }}
    ],
    'sqlite': [
      {{ key: 'sortBy', label: 'Sort databases by', type: 'select', def: 'bytes', options: [['bytes', 'Size (largest)'], ['avg_ms', 'Avg query ms (slowest)'], ['queries', 'Query count (most)'], ['rows', 'Rows (most)'], ['name', 'Name (A-Z)']] }},
      {{ key: 'showDetails', label: 'Show storage & probe summary', type: 'bool', def: true }},
      MAX_HEIGHT_FIELD,
      {{ key: 'wide', label: 'Wide (2 columns)', type: 'bool', def: true }}
    ]
  }};
  function readCookie(name) {{
    const m = document.cookie.match(new RegExp('(?:^|; )' + name.replace(/[.$?*|{{}}()[\\]\\\\/+^]/g, '\\\\$&') + '=([^;]*)'));
    return m ? decodeURIComponent(m[1]) : '';
  }}
  function writeCookie(name, val, maxAgeSec) {{
    document.cookie = name + '=' + encodeURIComponent(val) + '; path=/; max-age=' + maxAgeSec + '; SameSite=Lax';
  }}
  function readScrollState() {{
    try {{
      const value = JSON.parse(sessionStorage.getItem(SCROLL_STATE_KEY) || 'null');
      return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
    }} catch (e) {{ return null; }}
  }}
  function restoreCardScroll(card) {{
    if (!savedScrollState || !card || card.classList.contains('panel-hidden')) return;
    const panelId = card.dataset.panelId;
    const body = card.querySelector(':scope > .card-body');
    const position = savedScrollState.panels && savedScrollState.panels[panelId];
    if (!body || !position || !body.getClientRects().length) return;
    const top = Number(position.top);
    const left = Number(position.left);
    if (isFinite(top)) body.scrollTop = Math.max(0, top);
    if (isFinite(left)) body.scrollLeft = Math.max(0, left);
  }}
  function restoreScrollState() {{
    if (!grid || !savedScrollState) return;
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(restoreCardScroll);
    const x = Number(savedScrollState.x);
    const y = Number(savedScrollState.y);
    window.scrollTo(isFinite(x) ? Math.max(0, x) : 0, isFinite(y) ? Math.max(0, y) : 0);
  }}
  function saveScrollState() {{
    if (!grid || !scrollRestoreReady) return;
    const panels = {{}};
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(card) {{
      const panelId = card.dataset.panelId;
      const body = card.querySelector(':scope > .card-body');
      if (!panelId || !body) return;
      if (card.classList.contains('panel-hidden')) {{
        const previous = savedScrollState && savedScrollState.panels && savedScrollState.panels[panelId];
        if (previous) panels[panelId] = previous;
        return;
      }}
      panels[panelId] = {{top: body.scrollTop, left: body.scrollLeft}};
    }});
    savedScrollState = {{x: window.scrollX || 0, y: window.scrollY || 0, panels: panels}};
    try {{ sessionStorage.setItem(SCROLL_STATE_KEY, JSON.stringify(savedScrollState)); }} catch (e) {{}}
  }}
  function scheduleScrollSave() {{
    if (!scrollRestoreReady || scrollSaveTimer) return;
    scrollSaveTimer = window.setTimeout(function() {{
      scrollSaveTimer = null;
      saveScrollState();
    }}, 120);
  }}
  savedScrollState = readScrollState();
  const DETAILS_STATE_KEY = 'smk_details_v1';
  const programmaticDetailsOpen = new WeakMap();
  function readDetailsState() {{
    try {{
      const value = JSON.parse(localStorage.getItem(DETAILS_STATE_KEY) || '{{}}');
      return value && typeof value === 'object' && !Array.isArray(value) ? value : {{}};
    }} catch (e) {{ return {{}}; }}
  }}
  function saveDetailsState(details, isOpen) {{
    const id = details && details.dataset.detailsId;
    if (!id) return;
    const state = readDetailsState();
    state[id] = !!isOpen;
    try {{ localStorage.setItem(DETAILS_STATE_KEY, JSON.stringify(state)); }} catch (e) {{}}
  }}
  function clearDetailsState(id) {{
    if (!id) return;
    const state = readDetailsState();
    if (!Object.prototype.hasOwnProperty.call(state, id)) return;
    delete state[id];
    try {{ localStorage.setItem(DETAILS_STATE_KEY, JSON.stringify(state)); }} catch (e) {{}}
  }}
  function setDetailsOpen(details, isOpen) {{
    if (!details) return;
    const want = !!isOpen;
    if (details.open === want) return;
    programmaticDetailsOpen.set(details, want);
    details.open = want;
  }}
  document.querySelectorAll('details').forEach(function(details, idx) {{
    if (!details.dataset.detailsId) {{
      const card = details.closest('.card[data-panel-id]');
      details.dataset.detailsId = (card ? card.dataset.panelId : 'page') + ':details:' + idx;
    }}
    const state = readDetailsState();
    if (Object.prototype.hasOwnProperty.call(state, details.dataset.detailsId)) setDetailsOpen(details, !!state[details.dataset.detailsId]);
    details.addEventListener('toggle', function() {{
      if (programmaticDetailsOpen.has(details)) {{
        const expected = programmaticDetailsOpen.get(details);
        programmaticDetailsOpen.delete(details);
        if (details.open === expected) return;
      }}
      saveDetailsState(details, details.open);
    }});
  }});
  function readPanelSettings() {{
    const raw = readCookie(SETTINGS_COOKIE);
    if (!raw) return {{}};
    try {{
      const parsed = JSON.parse(raw);
      return (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) ? parsed : {{}};
    }} catch (e) {{
      return {{}};
    }}
  }}
  function savePanelSettings(obj) {{
    const cleaned = {{}};
    Object.keys(obj || {{}}).forEach(function(pid) {{
      const schema = PANEL_SCHEMAS[pid] || [];
      const cur = obj[pid] || {{}};
      const diff = {{}};
      schema.forEach(function(f) {{
        if (f.sync) return;
        if (Object.prototype.hasOwnProperty.call(cur, f.key) && cur[f.key] !== f.def) {{
          diff[f.key] = cur[f.key];
        }}
      }});
      if (Object.keys(diff).length) cleaned[pid] = diff;
    }});
    if (Object.keys(cleaned).length) {{
      writeCookie(SETTINGS_COOKIE, JSON.stringify(cleaned), 31536000);
    }} else {{
      writeCookie(SETTINGS_COOKIE, '', 0);
    }}
  }}
  function getPanelConfig(panelId) {{
    const schema = PANEL_SCHEMAS[panelId] || [];
    const saved = readPanelSettings()[panelId] || {{}};
    const cfg = {{}};
    schema.forEach(function(f) {{
      if (f.sync === 'chartMode') {{
        const activeTab = document.querySelector('.chart-tab.active');
        cfg[f.key] = activeTab ? (activeTab.dataset.chartMode || f.def) : (readCookie('smk_chart_mode') || f.def);
      }} else if (f.sync === 'chartProvider') {{
        const sel = document.getElementById('smk-chart-provider');
        cfg[f.key] = sel ? (sel.value || f.def) : (readCookie('smk_chart_provider') || f.def);
      }} else if (Object.prototype.hasOwnProperty.call(saved, f.key)) {{
        cfg[f.key] = saved[f.key];
      }} else {{
        cfg[f.key] = f.def;
      }}
    }});
    return cfg;
  }}
  function hasCustomPanelSettings(panelId) {{
    const saved = readPanelSettings()[panelId];
    if (saved && Object.keys(saved).length > 0) return true;
    if (panelId === 'chart-24h') {{
      const cfg = getPanelConfig('chart-24h');
      if (cfg.mode !== 'fresh' || cfg.provider !== 'all') return true;
    }}
    return false;
  }}
  function setPanelSetting(panelId, key, val) {{
    const schema = PANEL_SCHEMAS[panelId] || [];
    const field = schema.find(function(f) {{ return f.key === key; }});
    if (!field) return;
    if (field.sync === 'chartMode') {{
      setChartMode(String(val));
      updateSettingsBtnState(panelId);
      return;
    }}
    if (field.sync === 'chartProvider') {{
      setChartProvider(String(val));
      updateSettingsBtnState(panelId);
      return;
    }}
    const all = readPanelSettings();
    const cur = Object.assign({{}}, all[panelId] || {{}});
    if (field.type === 'number') {{
      let n = parseInt(val, 10);
      if (isNaN(n)) n = field.def;
      if (field.min != null && n < field.min) n = field.min;
      if (field.max != null && n > field.max) n = field.max;
      cur[key] = n;
    }} else if (field.type === 'bool') {{
      cur[key] = !!val;
    }} else {{
      cur[key] = String(val);
    }}
    all[panelId] = cur;
    savePanelSettings(all);
    if (panelId === 'tasks' && key === 'recentExpanded') {{
      clearDetailsState('tasks-recent');
    }}
    applyPanelSettings(panelId);
  }}
  function resetPanelSettings(panelId) {{
    const all = readPanelSettings();
    delete all[panelId];
    savePanelSettings(all);
    if (panelId === 'tasks') {{
      clearDetailsState('tasks-recent');
    }}
    if (panelId === 'chart-24h') {{
      setChartMode('fresh');
      setChartProvider('all');
    }}
    applyPanelSettings(panelId);
  }}
  function updateSettingsBtnState(panelId) {{
    if (!grid) return;
    const card = grid.querySelector(':scope > .card[data-panel-id="' + panelId + '"]');
    if (!card) return;
    const btn = card.querySelector(':scope > .panel-settings-btn');
    if (btn) btn.classList.toggle('has-custom', hasCustomPanelSettings(panelId));
  }}
  function setLimitNote(container, shown, total, panelId, noun, emptyMsg) {{
    if (!container) return;
    Array.from(container.querySelectorAll(':scope > .panel-limit-note')).forEach(function(n) {{ n.remove(); }});
    if (total <= 0) return;
    let msg = '';
    if (shown === 0 && emptyMsg) {{
      msg = emptyMsg;
    }} else if (shown < total) {{
      msg = 'Showing ' + shown + ' of ' + total + ' ' + noun;
    }}
    if (!msg) return;
    const div = document.createElement('div');
    div.className = 'panel-limit-note muted';
    div.innerHTML = '<span>' + esc(msg) + '</span><span>·</span><button type="button" class="link-btn" data-open-settings="' + esc(panelId) + '">⚙ settings</button>';
    container.appendChild(div);
  }}
  function sortTableRows(table, cmp) {{
    if (!table) return;
    const tbody = table.tBodies && table.tBodies[0] ? table.tBodies[0] : table;
    const rows = Array.from(table.querySelectorAll('tr.data-row'));
    if (rows.length < 2) return;
    rows.sort(cmp);
    rows.forEach(function(r) {{ tbody.appendChild(r); }});
  }}
  function applyLimitToItems(items, limit) {{
    const cap = (limit && limit > 0) ? limit : items.length;
    let shown = 0;
    items.forEach(function(el, idx) {{
      const show = idx < cap;
      el.style.display = show ? '' : 'none';
      if (show) shown += 1;
    }});
    return shown;
  }}
  function applyPanelSettings(panelId) {{
    if (!grid) return;
    const card = grid.querySelector(':scope > .card[data-panel-id="' + panelId + '"]');
    if (!card) return;
    const cfg = getPanelConfig(panelId);
    const body = card.querySelector(':scope > .card-body') || card;
    if (Object.prototype.hasOwnProperty.call(cfg, 'wide')) {{
      card.classList.toggle('card-wide', !!cfg.wide);
    }}
    if (Object.prototype.hasOwnProperty.call(cfg, 'maxHeight') && body !== card) {{
      const mh = parseInt(cfg.maxHeight, 10);
      body.style.maxHeight = (mh > 0) ? (mh + 'px') : 'none';
    }}
    if (panelId === 'tasks') {{
      const openWrap = card.querySelector('.tasks-open-list');
      const openItems = openWrap ? Array.from(openWrap.querySelectorAll(':scope > .task-item')) : [];
      const selected = projectFilter.value;
      const matching = openItems.filter(function(el) {{
        const match = !selected || selected === 'p:' + el.dataset.project;
        if (!match) el.style.display = 'none';
        return match;
      }});
      if (openItems.length) document.getElementById('smk-open-count').textContent =
        selected ? matching.length + ' of ' + openItems.length : openItems.length;
      const openShown = applyLimitToItems(matching, cfg.openLimit);
      setLimitNote(openWrap, openShown, matching.length, 'tasks', 'open tasks');

      const recentDetails = card.querySelector('.tasks-recent-details');
      if (recentDetails) {{
        recentDetails.style.display = cfg.showRecent ? '' : 'none';
        const savedDetails = readDetailsState();
        if (Object.prototype.hasOwnProperty.call(savedDetails, recentDetails.dataset.detailsId)) setDetailsOpen(recentDetails, !!savedDetails[recentDetails.dataset.detailsId]);
        else if (cfg.recentExpanded === 'always') setDetailsOpen(recentDetails, true);
        else if (cfg.recentExpanded === 'never') setDetailsOpen(recentDetails, false);
        else setDetailsOpen(recentDetails, openItems.length === 0);
        const recentList = recentDetails.querySelector('.tasks-recent-list');
        const recentItems = recentList ? Array.from(recentList.querySelectorAll(':scope > .task-item')) : [];
        const recentShown = applyLimitToItems(recentItems, cfg.recentLimit);
        const summary = recentDetails.querySelector('.tasks-recent-summary');
        if (summary) {{
          summary.textContent = (recentShown < recentItems.length)
            ? ('Recently Completed (' + recentShown + ' of ' + recentItems.length + ')')
            : ('Recently Completed (' + recentItems.length + ')');
        }}
        setLimitNote(recentList, recentShown, recentItems.length, 'tasks', 'completed tasks');
      }}
    }} else if (panelId === 'context') {{
      const wrap = card.querySelector('.subctx-wrap');
      if (wrap) {{
        wrap.style.display = cfg.showSubagents ? '' : 'none';
        const rows = Array.from(wrap.querySelectorAll(':scope > .subctx-row'));
        const shown = applyLimitToItems(rows, cfg.subagentsLimit);
        const title = wrap.querySelector('.subctx-title');
        if (title) title.textContent = 'Subagents (' + (shown < rows.length ? shown + ' of ' : '') + rows.length + ')';
        setLimitNote(wrap, shown, rows.length, 'context', 'subagents');
      }}
    }} else if (panelId === 'efficiency') {{
      const det = card.querySelector('.eff-details-line');
      if (det) det.style.display = cfg.showDetails ? '' : 'none';
      const cold = card.querySelector('.cold-cache-line');
      if (cold) cold.style.display = cfg.showColdCache ? '' : 'none';
    }} else if (panelId === 'general-settings') {{
      const list = body.querySelector('#smk-gs-providers');
      if (list) {{
        const items = Array.from(list.querySelectorAll(':scope > .gs-prov-row'));
        let shown = 0;
        items.forEach(function(item) {{
          const active = item.dataset.gsActive === '1';
          const vis = cfg.showAll || active;
          item.style.display = vis ? '' : 'none';
          if (vis) shown += 1;
        }});
        setLimitNote(list, shown, items.length, 'general-settings', 'providers');
      }}
      const bpWrap = body.querySelector('.gs-by-prov-wrap');
      if (bpWrap) bpWrap.style.display = (cfg.showUsageTable === false) ? 'none' : '';
      const bpTable = body.querySelector('table.gs-by-prov-table');
      sortTableRows(bpTable, function(a, b) {{
        if (cfg.sortBy === 'est_usd') return parseFloat(b.dataset.usd || 0) - parseFloat(a.dataset.usd || 0);
        if (cfg.sortBy === 'fresh') return parseInt(b.dataset.fresh || 0, 10) - parseInt(a.dataset.fresh || 0, 10);
        if (cfg.sortBy === 'total_in') return parseInt(b.dataset.totalIn || 0, 10) - parseInt(a.dataset.totalIn || 0, 10);
        if (cfg.sortBy === 'sessions') return parseInt(b.dataset.sessions || 0, 10) - parseInt(a.dataset.sessions || 0, 10);
        return String(a.dataset.prov || '').localeCompare(String(b.dataset.prov || ''));
      }});
    }} else if (panelId === 'sqlite') {{
      const table = card.querySelector('table');
      sortTableRows(table, function(a, b) {{
        if (cfg.sortBy === 'avg_ms') return parseFloat(b.dataset.avgMs || 0) - parseFloat(a.dataset.avgMs || 0);
        if (cfg.sortBy === 'queries') return parseInt(b.dataset.queries || 0, 10) - parseInt(a.dataset.queries || 0, 10);
        if (cfg.sortBy === 'rows') return parseInt(b.dataset.rows || 0, 10) - parseInt(a.dataset.rows || 0, 10);
        if (cfg.sortBy === 'name') return String(a.dataset.db || '').localeCompare(String(b.dataset.db || ''));
        return parseInt(b.dataset.bytes || 0, 10) - parseInt(a.dataset.bytes || 0, 10);
      }});
      const det = card.querySelector('.sq-details-line');
      if (det) det.style.display = cfg.showDetails ? '' : 'none';
    }} else if (panelId === 'chart-24h') {{
      card.querySelectorAll('.chart-legend').forEach(function(el) {{
        el.style.display = cfg.showLegend ? '' : 'none';
      }});
    }} else if (panelId === 'task-groups') {{
      const table = card.querySelector('table');
      sortTableRows(table, function(a, b) {{
        if (cfg.sortBy === 'daily') return parseInt(b.dataset.daily || 0, 10) - parseInt(a.dataset.daily || 0, 10);
        if (cfg.sortBy === 'group') return String(a.dataset.group || '').localeCompare(String(b.dataset.group || ''));
        return parseInt(b.dataset.weekly || 0, 10) - parseInt(a.dataset.weekly || 0, 10);
      }});
      const rows = table ? Array.from(table.querySelectorAll('tr.data-row')) : [];
      const shown = applyLimitToItems(rows, cfg.limit);
      setLimitNote(body, shown, rows.length, 'task-groups', 'task groups');
    }} else if (panelId === 'agents') {{
      const table = card.querySelector('table');
      sortTableRows(table, function(a, b) {{
        if (cfg.sortBy === 'daily') return parseInt(b.dataset.daily || 0, 10) - parseInt(a.dataset.daily || 0, 10);
        if (cfg.sortBy === 'agent') return String(a.dataset.agent || '').localeCompare(String(b.dataset.agent || ''));
        return parseInt(b.dataset.weekly || 0, 10) - parseInt(a.dataset.weekly || 0, 10);
      }});
      const rows = table ? Array.from(table.querySelectorAll('tr.data-row')) : [];
      const shown = applyLimitToItems(rows, cfg.limit);
      setLimitNote(body, shown, rows.length, 'agents', 'agents');
    }} else if (panelId === 'activities') {{
      const rows = Array.from(body.querySelectorAll(':scope > .bar-row'));
      const shown = applyLimitToItems(rows, cfg.limit);
      setLimitNote(body, shown, rows.length, 'activities', 'activities');
    }} else if (panelId === 'questions') {{
      const items = Array.from(body.querySelectorAll(':scope > .task-item'));
      const shown = applyLimitToItems(items, cfg.limit);
      setLimitNote(body, shown, items.length, 'questions', 'questions');
    }} else if (panelId === 'procs') {{
      const table = card.querySelector('table');
      const rows = table ? Array.from(table.querySelectorAll('tr.data-row')) : [];
      const cap = (cfg.limit && cfg.limit > 0) ? cfg.limit : rows.length;
      let shown = 0;
      rows.forEach(function(row) {{
        const ok = !cfg.runningOnly || (row.dataset.state || '').toUpperCase() === 'RUNNING';
        const visible = ok && shown < cap;
        row.style.display = visible ? '' : 'none';
        if (visible) shown += 1;
      }});
      setLimitNote(body, shown, rows.length, 'procs', 'processes', cfg.runningOnly ? ('No running processes (' + rows.length + ' total)') : '');
    }} else if (panelId === 'locks') {{
      const items = Array.from(card.querySelectorAll('ul > li.data-row'));
      const shown = applyLimitToItems(items, cfg.limit);
      setLimitNote(body, shown, items.length, 'locks', 'file locks');
    }}
    updateSettingsBtnState(panelId);
  }}
  function applyAllPanelSettings() {{
    if (!grid) return;
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(card) {{
      applyPanelSettings(card.dataset.panelId);
    }});
  }}
  function closePanelSettings() {{
    if (!grid) return;
    grid.querySelectorAll('.panel-settings-pop').forEach(function(el) {{ el.remove(); }});
    grid.querySelectorAll('.panel-settings-btn.active').forEach(function(b) {{
      b.classList.remove('active');
      b.setAttribute('aria-expanded', 'false');
    }});
    settingsPanelOpen = null;
  }}
  function openPanelSettings(card) {{
    if (!card) return;
    const panelId = card.dataset.panelId;
    if (settingsPanelOpen === panelId) {{
      closePanelSettings();
      return;
    }}
    closePanelSettings();
    if (panelsMenuOpen) setPanelsMenuOpen(false);
    const schema = PANEL_SCHEMAS[panelId] || [];
    if (!schema.length) return;
    const cfg = getPanelConfig(panelId);
    const pop = document.createElement('div');
    pop.className = 'panel-settings-pop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', panelLabel(card) + ' settings');
    let html = '<div class="ps-head"><span class="ps-title">' + esc(panelLabel(card)) + '</span><button type="button" class="reset-btn" data-ps-reset="1">Reset</button></div>';
    schema.forEach(function(f) {{
      const val = cfg[f.key];
      const fname = 'ps-' + panelId + '-' + f.key;
      if (f.type === 'number') {{
        html += '<div class="ps-row"><div class="ps-row-inline"><span class="ps-label" style="margin:0">' + esc(f.label) + (f.hint ? '<span class="ps-hint">(' + esc(f.hint) + ')</span>' : '') + '</span>';
        html += '<input type="number" name="' + esc(fname) + '" class="ps-input" data-ps-key="' + esc(f.key) + '" min="' + (f.min != null ? f.min : 0) + '" max="' + (f.max != null ? f.max : 100) + '" value="' + esc(val) + '"></div>';
        if (f.presets && f.presets.length) {{
          html += '<div class="ps-presets">';
          f.presets.forEach(function(p) {{
            const active = Number(val) === Number(p) ? ' active' : '';
            html += '<button type="button" class="ps-chip' + active + '" data-ps-preset-key="' + esc(f.key) + '" data-ps-preset-val="' + esc(p) + '">' + (p === 0 ? 'All' : esc(p)) + '</button>';
          }});
          html += '</div>';
        }}
        html += '</div>';
      }} else if (f.type === 'bool') {{
        html += '<div class="ps-row"><label><input type="checkbox" name="' + esc(fname) + '" data-ps-key="' + esc(f.key) + '"' + (val ? ' checked' : '') + '><span>' + esc(f.label) + '</span></label></div>';
      }} else if (f.type === 'select' || f.type === 'chartProvider') {{
        let opts = f.options || [];
        if (f.type === 'chartProvider') {{
          const provSel = document.getElementById('smk-chart-provider');
          if (provSel) {{
            opts = Array.from(provSel.options).map(function(o) {{ return [o.value, o.textContent]; }});
          }} else {{
            opts = [['all', 'All Providers']];
          }}
        }}
        html += '<div class="ps-row"><span class="ps-label">' + esc(f.label) + '</span><select name="' + esc(fname) + '" class="ps-select" data-ps-key="' + esc(f.key) + '">';
        opts.forEach(function(o) {{
          const selAttr = String(val) === String(o[0]) ? ' selected' : '';
          html += '<option value="' + esc(o[0]) + '"' + selAttr + '>' + esc(o[1]) + '</option>';
        }});
        html += '</select></div>';
      }}
    }});
    pop.innerHTML = html;
    pop.addEventListener('click', function(ev) {{ ev.stopPropagation(); }});
    pop.querySelectorAll('input[data-ps-key]').forEach(function(inp) {{
      const k = inp.dataset.psKey;
      const evName = inp.type === 'checkbox' ? 'change' : 'input';
      inp.addEventListener(evName, function() {{
        const v = inp.type === 'checkbox' ? inp.checked : inp.value;
        setPanelSetting(panelId, k, v);
        if (inp.type === 'number') {{
          const nv = parseInt(inp.value, 10);
          pop.querySelectorAll('button[data-ps-preset-key="' + k + '"]').forEach(function(ch) {{
            ch.classList.toggle('active', !isNaN(nv) && Number(ch.dataset.psPresetVal) === nv);
          }});
        }}
      }});
    }});
    pop.querySelectorAll('select[data-ps-key]').forEach(function(sel) {{
      sel.addEventListener('change', function() {{
        setPanelSetting(panelId, sel.dataset.psKey, sel.value);
      }});
    }});
    pop.querySelectorAll('button[data-ps-preset-key]').forEach(function(btn) {{
      btn.addEventListener('click', function() {{
        const k = btn.dataset.psPresetKey;
        const v = parseInt(btn.dataset.psPresetVal, 10);
        setPanelSetting(panelId, k, v);
        const inp = pop.querySelector('input[data-ps-key="' + k + '"]');
        if (inp) inp.value = String(v);
        pop.querySelectorAll('button[data-ps-preset-key="' + k + '"]').forEach(function(ch) {{
          ch.classList.toggle('active', ch === btn);
        }});
      }});
    }});
    const rst = pop.querySelector('button[data-ps-reset]');
    if (rst) {{
      rst.addEventListener('click', function() {{
        resetPanelSettings(panelId);
        closePanelSettings();
        openPanelSettings(card);
      }});
    }}
    card.appendChild(pop);
    const btn = card.querySelector(':scope > .panel-settings-btn');
    if (btn) {{
      btn.classList.add('active');
      btn.setAttribute('aria-expanded', 'true');
    }}
    settingsPanelOpen = panelId;
  }}
  function readHiddenSet() {{
    const raw = readCookie(HIDDEN_COOKIE);
    return new Set(raw ? raw.split(',').filter(Boolean) : []);
  }}
  function saveHiddenSet(set) {{
    writeCookie(HIDDEN_COOKIE, Array.from(set).join(','), 31536000);
  }}
  function panelLabel(card) {{
    const h = card.querySelector('h2');
    if (!h) return card.dataset.panelId || 'Panel';
    const clone = h.cloneNode(true);
    clone.querySelectorAll('span.muted').forEach(function(s) {{ s.remove(); }});
    return (clone.textContent || card.dataset.panelId || 'Panel').trim();
  }}
  function applyHiddenPanels(hiddenSet) {{
    if (!grid) return;
    saveScrollState();
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(card) {{
      const hide = hiddenSet.has(card.dataset.panelId);
      const wasHidden = card.classList.contains('panel-hidden');
      card.classList.toggle('panel-hidden', hide);
      if (!hide && wasHidden && scrollRestoreReady) restoreCardScroll(card);
    }});
    if (panelsBtn) {{
      panelsBtn.textContent = hiddenSet.size ? ('Panels (' + hiddenSet.size + ' hidden) ▾') : 'Panels ▾';
    }}
  }}
  function renderPanelsMenu() {{
    if (!grid || !panelsMenu) return;
    const hiddenSet = readHiddenSet();
    const cards = Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]'));
    let html = '<div class="panels-menu-title"><span>Visible panels</span><button type="button" class="reset-btn" id="smk-show-all-panels">Show all</button></div>';
    cards.forEach(function(card) {{
      const id = card.dataset.panelId;
      const checked = hiddenSet.has(id) ? '' : ' checked';
      html += '<label><input type="checkbox" data-toggle-panel="' + esc(id) + '"' + checked + '><span>' + esc(panelLabel(card)) + '</span></label>';
    }});
    panelsMenu.innerHTML = html;
    const showAllBtn = document.getElementById('smk-show-all-panels');
    if (showAllBtn) {{
      showAllBtn.addEventListener('click', function() {{
        const empty = new Set();
        saveHiddenSet(empty);
        applyHiddenPanels(empty);
        renderPanelsMenu();
      }});
    }}
    panelsMenu.querySelectorAll('input[data-toggle-panel]').forEach(function(cb) {{
      cb.addEventListener('change', function() {{
        const hs = readHiddenSet();
        if (cb.checked) hs.delete(cb.dataset.togglePanel);
        else hs.add(cb.dataset.togglePanel);
        saveHiddenSet(hs);
        applyHiddenPanels(hs);
      }});
    }});
  }}
  function setPanelsMenuOpen(open) {{
    panelsMenuOpen = !!open;
    if (panelsMenu) panelsMenu.classList.toggle('open', panelsMenuOpen);
    if (panelsBtn) panelsBtn.setAttribute('aria-expanded', panelsMenuOpen ? 'true' : 'false');
    if (panelsMenuOpen) renderPanelsMenu();
  }}
  function attachCloseButtons() {{
    if (!grid) return;
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(card) {{
      const pid = card.dataset.panelId;
      if (PANEL_SCHEMAS[pid] && !card.querySelector(':scope > .panel-settings-btn')) {{
        const sbtn = document.createElement('button');
        sbtn.type = 'button';
        sbtn.className = 'panel-settings-btn';
        sbtn.title = 'Panel settings';
        sbtn.setAttribute('aria-label', panelLabel(card) + ' settings');
        sbtn.setAttribute('aria-expanded', 'false');
        sbtn.innerHTML = '&#9881;';
        sbtn.addEventListener('click', function(ev) {{
          ev.stopPropagation();
          openPanelSettings(card);
        }});
        card.appendChild(sbtn);
      }}
      if (card.querySelector(':scope > .panel-close')) return;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'panel-close';
      btn.title = 'Hide panel';
      btn.setAttribute('aria-label', 'Hide ' + panelLabel(card));
      btn.innerHTML = '&times;';
      btn.addEventListener('click', function(ev) {{
        ev.stopPropagation();
        if (settingsPanelOpen === pid) closePanelSettings();
        const hs = readHiddenSet();
        hs.add(pid);
        saveHiddenSet(hs);
        applyHiddenPanels(hs);
        if (panelsMenuOpen) renderPanelsMenu();
      }});
      card.appendChild(btn);
    }});
  }}
  function savePanelOrder() {{
    if (!grid) return;
    const ids = Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).map(function(el) {{ return el.dataset.panelId; }});
    writeCookie(COOKIE_NAME, ids.join(','), 31536000);
  }}
  function restorePanelOrder() {{
    if (!grid) return;
    const raw = readCookie(COOKIE_NAME);
    if (!raw) return;
    const order = raw.split(',').filter(Boolean);
    const byId = {{}};
    Array.from(grid.querySelectorAll(':scope > .card[data-panel-id]')).forEach(function(el) {{
      byId[el.dataset.panelId] = el;
    }});
    order.forEach(function(id) {{
      if (byId[id]) grid.appendChild(byId[id]);
    }});
  }}
  if (grid) {{
    restorePanelOrder();
    attachCloseButtons();
    applyHiddenPanels(readHiddenSet());
    const savedChartProv = readCookie('smk_chart_provider');
    if (savedChartProv) setChartProvider(savedChartProv);
    setTokenChartRange('upper', readCookie('smk_chart_range_upper') || '24h');
    setTokenChartRange('lower', readCookie('smk_chart_range_lower') || 'weekly');
    const savedChartMode = readCookie('smk_chart_mode') || (function() {{ try {{ return sessionStorage.getItem('smk_chart_mode'); }} catch (e) {{ return ''; }} }})();
    if (savedChartMode) setChartMode(savedChartMode);
    applyAllPanelSettings();
    grid.addEventListener('scroll', scheduleScrollSave, true);
    window.addEventListener('scroll', scheduleScrollSave, {{passive: true}});
    window.addEventListener('pagehide', function() {{
      if (scrollSaveTimer) {{ window.clearTimeout(scrollSaveTimer); scrollSaveTimer = null; }}
      saveScrollState();
    }});
    window.requestAnimationFrame(function() {{
      window.requestAnimationFrame(function() {{
        restoreScrollState();
        scrollRestoreReady = true;
      }});
    }});
    function findCard(node) {{
      const el = node && node.nodeType === 1 ? node : (node && node.parentElement);
      const c = el && el.closest ? el.closest('.card[data-panel-id]') : null;
      return (c && c.parentElement === grid) ? c : null;
    }}
    grid.addEventListener('dragstart', function(ev) {{
      const origin = ev.target && ev.target.nodeType === 1 ? ev.target : (ev.target && ev.target.parentElement);
      if (origin && origin.closest && origin.closest('button, select, input, textarea, a, .panel-settings-pop')) {{
        ev.preventDefault();
        return;
      }}
      if (settingsPanelOpen) closePanelSettings();
      const card = findCard(ev.target);
      if (!card) return;
      draggingCard = card;
      card.classList.add('dragging');
      if (ev.dataTransfer) {{
        ev.dataTransfer.effectAllowed = 'move';
        ev.dataTransfer.setData('text/plain', card.dataset.panelId || '');
      }}
    }});
    grid.addEventListener('dragover', function(ev) {{
      if (!draggingCard) return;
      const target = findCard(ev.target);
      if (!target || target === draggingCard) return;
      ev.preventDefault();
      if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
      grid.querySelectorAll(':scope > .card.drag-over').forEach(function(el) {{
        if (el !== target) el.classList.remove('drag-over');
      }});
      target.classList.add('drag-over');
    }});
    grid.addEventListener('dragleave', function(ev) {{
      const target = findCard(ev.target);
      if (target && !target.contains(ev.relatedTarget)) target.classList.remove('drag-over');
    }});
    grid.addEventListener('drop', function(ev) {{
      if (!draggingCard) return;
      const target = findCard(ev.target);
      if (!target || target === draggingCard) return;
      ev.preventDefault();
      target.classList.remove('drag-over');
      const cards = Array.from(grid.children);
      const fromIdx = cards.indexOf(draggingCard);
      const toIdx = cards.indexOf(target);
      if (fromIdx >= 0 && toIdx >= 0) {{
        grid.insertBefore(draggingCard, fromIdx < toIdx ? target.nextSibling : target);
        savePanelOrder();
      }}
    }});
    grid.addEventListener('dragend', function() {{
      if (draggingCard) draggingCard.classList.remove('dragging');
      grid.querySelectorAll(':scope > .card.drag-over').forEach(function(el) {{ el.classList.remove('drag-over'); }});
      draggingCard = null;
    }});
  }}
  if (panelsBtn) {{
    panelsBtn.addEventListener('click', function(ev) {{
      ev.stopPropagation();
      setPanelsMenuOpen(!panelsMenuOpen);
    }});
  }}
  document.addEventListener('click', function(ev) {{
    const openSettingsBtn = ev.target && ev.target.closest ? ev.target.closest('button[data-open-settings]') : null;
    if (openSettingsBtn && grid) {{
      ev.stopPropagation();
      const targetCard = grid.querySelector(':scope > .card[data-panel-id="' + openSettingsBtn.dataset.openSettings + '"]');
      if (targetCard) openPanelSettings(targetCard);
      return;
    }}
    if (panelsMenuOpen && panelsMenu && !panelsMenu.contains(ev.target) && ev.target !== panelsBtn) {{
      setPanelsMenuOpen(false);
    }}
    if (settingsPanelOpen && (!ev.target || !ev.target.closest || (!ev.target.closest('.panel-settings-pop') && !ev.target.closest('.panel-settings-btn')))) {{
      closePanelSettings();
    }}
  }});
  document.addEventListener('keydown', function(ev) {{
    if (ev.key === 'Escape' && panelsMenuOpen) setPanelsMenuOpen(false);
    if (ev.key === 'Escape' && settingsPanelOpen) closePanelSettings();
  }});
  const resetBtn = document.getElementById('smk-reset-layout');
  if (resetBtn) {{
    resetBtn.addEventListener('click', function() {{
      scrollRestoreReady = false;
      if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
      window.scrollTo(0, 0);
      writeCookie(COOKIE_NAME, '', 0);
      writeCookie(HIDDEN_COOKIE, '', 0);
      writeCookie(SETTINGS_COOKIE, '', 0);
      try {{ localStorage.removeItem(DETAILS_STATE_KEY); }} catch (e) {{}}
      if (scrollSaveTimer) {{ window.clearTimeout(scrollSaveTimer); scrollSaveTimer = null; }}
      try {{ sessionStorage.removeItem(projectFilterKey); }} catch (e) {{}}
      try {{ sessionStorage.removeItem(SCROLL_STATE_KEY); }} catch (e) {{}}
      savedScrollState = null;
      writeCookie('smk_chart_mode', '', 0);
      writeCookie('smk_chart_provider', '', 0);
      writeCookie('smk_chart_range_upper', '', 0);
      writeCookie('smk_chart_range_lower', '', 0);
      try {{ sessionStorage.removeItem('smk_chart_mode'); }} catch (e) {{}}
      window.location.reload();
    }});
  }}
  if (refreshSel) {{
    refreshSel.addEventListener('change', function() {{
      applyRefreshInterval(refreshSel.value, true);
    }});
  }}
  (function initGeneralSettings() {{
    const listEl = document.getElementById('smk-gs-providers');
    const policyEl = document.getElementById('smk-gs-policy');
    const statusEl = document.getElementById('smk-gs-status');
    const resetGsBtn = document.getElementById('smk-gs-reset');
    const warnInp = document.getElementById('smk-gs-warn-pct');
    const blockInp = document.getElementById('smk-gs-block-pct');
    const skipExCb = document.getElementById('smk-gs-skip-ex');
    const delegInstrEl = document.getElementById('smk-gs-deleg-instr');
    const delegSaveBtn = document.getElementById('smk-gs-instr-save');
    if (!listEl || !data.auto_refresh) return;
    const catalogById = {{}};
    ((data.general_settings && data.general_settings.providers_catalog) || []).forEach(function(pc) {{
      catalogById[pc.id] = pc;
    }});
    function updatePolicyUi(gs) {{
      if (!gs) return;
      (gs.providers_catalog || []).forEach(function(pc) {{ catalogById[pc.id] = pc; }});
      const enabled = gs.enabled_providers || [];
      listEl.querySelectorAll('input[data-gs-prov]').forEach(function(cb) {{
        cb.checked = enabled.indexOf(cb.dataset.gsProv) !== -1;
      }});
      (gs.providers_catalog || []).forEach(function(pc) {{
        const acts = pc.activities || [];
        const instr = (pc.instructions || '').trim();
        const complexity = (pc.complexity || '').trim();
        const hasRules = Boolean(acts.length || instr || complexity);
        const tbtn = listEl.querySelector('.gs-tasks-btn[data-gs-tasks-prov="' + pc.id + '"]');
        if (tbtn) {{
          tbtn.textContent = acts.length ? ('Tasks (' + acts.length + ')') : (instr || complexity ? 'Tasks ·' : 'Tasks');
          tbtn.classList.toggle('active', hasRules);
        }}
        const rEl = listEl.querySelector('.gs-prov-rules[data-gs-rules-prov="' + pc.id + '"]');
        if (rEl) {{
          let rhtml = '';
          acts.forEach(function(a) {{ rhtml += '<span class="gs-act-chip">' + esc(a) + '</span>'; }});
          if (complexity) {{
            const complexityLabel = ((gs.complexity_levels || []).find(function(level) {{ return level.id === complexity; }}) || {{ label: complexity }}).label;
            rhtml += '<span class="gs-cplx-chip">Complexity: ' + esc(complexityLabel) + '</span>';
          }}
          if (instr) {{
            const shortI = instr.length <= 90 ? instr : (instr.slice(0, 87) + '...');
            rhtml += '<span class="gs-rule-note" title="' + esc(instr) + '">&ldquo;' + esc(shortI) + '&rdquo;</span>';
          }}
          rEl.innerHTML = rhtml;
          rEl.style.display = rhtml ? '' : 'none';
        }}
      }});
      if (delegInstrEl && document.activeElement !== delegInstrEl) {{
        delegInstrEl.value = gs.delegation_instructions || '';
      }}
      const labels = enabled.map(function(id) {{ return (catalogById[id] && catalogById[id].label) || id; }});
      const warns = gs.quota_warnings || [];
      const warnSuffix = warns.length ? (' · ⚠ ' + warns.join('; ')) : '';
      if (policyEl) {{
        policyEl.className = (gs.cross_provider_allowed ? 'gs-policy multi' : 'gs-policy') + (warns.length ? ' warn' : '');
        policyEl.textContent = (gs.cross_provider_allowed
          ? ('Multi-provider enabled: master session can use models from ' + labels.join(', ') + '.')
          : ('Master provider only (default): using models from ' + (labels.join(', ') || gs.master_provider || 'master') + '.')) + warnSuffix;
      }}
    }}
    function saveGeneralSettings(payload, onDone) {{
      if (statusEl) {{ statusEl.className = 'q-status muted'; statusEl.textContent = 'Saving...'; }}
      fetch('/api/general-settings', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(payload)
      }}).then(function(resp) {{
        return resp.json().then(function(j) {{ return {{ ok: resp.ok && j.ok, data: j }}; }});
      }}).then(function(res) {{
        if (res.ok && res.data && res.data.general_settings) {{
          data.general_settings = res.data.general_settings;
          updatePolicyUi(res.data.general_settings);
          if (statusEl) {{ statusEl.className = 'q-status ok'; statusEl.textContent = 'Saved'; }}
        }} else {{
          if (statusEl) {{ statusEl.className = 'q-status err'; statusEl.textContent = (res.data && res.data.error) || 'Failed to save'; }}
        }}
        if (typeof onDone === 'function') onDone(res);
      }}).catch(function(err) {{
        if (statusEl) {{ statusEl.className = 'q-status err'; statusEl.textContent = 'Error: ' + err; }}
        if (typeof onDone === 'function') onDone({{ ok: false, data: {{ error: String(err) }} }});
      }});
    }}
    function openProviderRulesModal(pid) {{
      const pc = catalogById[pid];
      if (!pc) return;
      const gs = data.general_settings || {{}};
      const selected = new Set(pc.activities || []);
      const allActs = [];
      ((gs.activities_catalog || []).concat(pc.activities || [])).forEach(function(a) {{
        const s = String(a || '').trim();
        if (s && allActs.indexOf(s) === -1) allActs.push(s);
      }});
      titleEl.innerHTML = 'Sub-Agent Tasks · ' + esc(pc.label);
      subEl.textContent = 'Specify which activities and free-text instructions apply when delegating to ' + pc.label;
      let html = '<form id="smk-pr-form" class="t-form">';
      html += '<div class="t-field"><div class="gs-act-bar"><label>Activities (leave empty = any task)</label>'
        + '<span class="gs-act-links"><button type="button" id="smk-pr-default">Use default</button>'
        + '<button type="button" id="smk-pr-all">Select all</button>'
        + '<button type="button" id="smk-pr-none">Clear</button></span></div>'
        + '<div class="gs-act-grid" id="smk-pr-acts">';
      allActs.forEach(function(act) {{
        const isChk = selected.has(act);
        html += '<label class="gs-act-opt' + (isChk ? ' checked' : '') + '">'
          + '<input type="checkbox" value="' + esc(act) + '"' + (isChk ? ' checked' : '') + '> ' + esc(act) + '</label>';
      }});
      html += '</div>';
      html += '<div class="gs-act-add"><input id="smk-pr-custom" type="text" class="t-input" maxlength="80" placeholder="Add custom activity (e.g. code review, sql tuning)...">'
        + '<button type="button" id="smk-pr-add" class="reset-btn">+ Add</button></div></div>';
      html += '<div class="t-field"><label for="smk-pt-complexity">Task Complexity Level</label><select id="smk-pt-complexity" class="t-select"><option value="">(not set)</option>';
      (gs.complexity_levels || []).forEach(function(level) {{
        html += '<option value="' + esc(level.id) + '"' + (pc.complexity === level.id ? ' selected' : '') + '>' + esc(level.label) + '</option>';
      }});
      html += '</select></div>';
      html += '<div class="t-field"><label for="smk-pr-instr">Free-text instructions for ' + esc(pc.label) + '</label>'
        + '<textarea id="smk-pr-instr" class="t-textarea" rows="3" maxlength="2000" placeholder="e.g. Use for backend coding, refactoring, and writing tests; avoid UI/image tasks.">' + esc(pc.instructions || '') + '</textarea></div>';
      html += '<div class="q-actions"><button type="submit" id="smk-pr-save" class="btn-primary">Save Rules</button>'
        + '<button type="button" id="smk-pr-clear" class="reset-btn">Clear Rules</button>'
        + '<span id="smk-pr-status" class="q-status"></span></div></form>';
      bodyEl.innerHTML = html;
      const formEl = document.getElementById('smk-pr-form');
      const gridEl = document.getElementById('smk-pr-acts');
      const customInp = document.getElementById('smk-pr-custom');
      const addBtn = document.getElementById('smk-pr-add');
      const instrEl = document.getElementById('smk-pr-instr');
      const complexityEl = document.getElementById('smk-pt-complexity');
      const allBtn = document.getElementById('smk-pr-all');
      const noneBtn = document.getElementById('smk-pr-none');
      const dfltBtn = document.getElementById('smk-pr-default');
      const clearBtn = document.getElementById('smk-pr-clear');
      const stEl = document.getElementById('smk-pr-status');
      function bindOpt(lbl) {{
        const cb = lbl.querySelector('input[type="checkbox"]');
        if (!cb) return;
        cb.addEventListener('change', function() {{
          lbl.classList.toggle('checked', cb.checked);
        }});
      }}
      if (gridEl) gridEl.querySelectorAll('.gs-act-opt').forEach(bindOpt);
      function addCustomActivity() {{
        if (!customInp || !gridEl) return;
        const val = customInp.value.trim();
        if (!val) return;
        let existingCb = null;
        gridEl.querySelectorAll('input[type="checkbox"]').forEach(function(cb) {{
          if (cb.value.toLowerCase() === val.toLowerCase()) existingCb = cb;
        }});
        if (existingCb) {{
          existingCb.checked = true;
          if (existingCb.parentElement) existingCb.parentElement.classList.add('checked');
        }} else {{
          const lbl = document.createElement('label');
          lbl.className = 'gs-act-opt checked';
          const cb = document.createElement('input');
          cb.type = 'checkbox';
          cb.value = val;
          cb.checked = true;
          lbl.appendChild(cb);
          lbl.appendChild(document.createTextNode(' ' + val));
          gridEl.appendChild(lbl);
          bindOpt(lbl);
        }}
        customInp.value = '';
      }}
      if (addBtn) addBtn.addEventListener('click', addCustomActivity);
      if (customInp) customInp.addEventListener('keydown', function(ev) {{
        if (ev.key === 'Enter') {{ ev.preventDefault(); addCustomActivity(); }}
      }});
      if (dfltBtn) dfltBtn.addEventListener('click', function() {{
        const dflts = (data.general_settings && data.general_settings.default_provider_rules) || {{}};
        const d = dflts[pid];
        if (!d || !gridEl) return;
        allBtn.click();
        if (instrEl && d.instructions) instrEl.value = d.instructions;
        if (complexityEl) complexityEl.value = d.complexity || '';
      }});
      if (allBtn) allBtn.addEventListener('click', function() {{
        if (!gridEl) return;
        gridEl.querySelectorAll('.gs-act-opt').forEach(function(lbl) {{
          const cb = lbl.querySelector('input[type="checkbox"]');
          if (cb) {{ cb.checked = true; lbl.classList.add('checked'); }}
        }});
      }});
      if (noneBtn) noneBtn.addEventListener('click', function() {{
        if (!gridEl) return;
        gridEl.querySelectorAll('.gs-act-opt').forEach(function(lbl) {{
          const cb = lbl.querySelector('input[type="checkbox"]');
          if (cb) {{ cb.checked = false; lbl.classList.remove('checked'); }}
        }});
      }});
      function submitRules(ruleObj) {{
        if (stEl) {{ stEl.className = 'q-status muted'; stEl.textContent = 'Saving...'; }}
        const prPayload = {{}};
        prPayload[pid] = ruleObj;
        saveGeneralSettings({{ provider_rules: prPayload }}, function(res) {{
          if (res.ok) {{
            if (stEl) {{ stEl.className = 'q-status ok'; stEl.textContent = 'Saved!'; }}
            setTimeout(closeModal, 220);
          }} else {{
            if (stEl) {{ stEl.className = 'q-status err'; stEl.textContent = (res.data && res.data.error) || 'Failed to save'; }}
          }}
        }});
      }}
      if (formEl) formEl.addEventListener('submit', function(ev) {{
        ev.preventDefault();
        const acts = gridEl
          ? Array.from(gridEl.querySelectorAll('input[type="checkbox"]:checked')).map(function(cb) {{ return cb.value; }})
          : [];
        const instr = instrEl ? instrEl.value.trim() : '';
        submitRules({{ activities: acts, instructions: instr, complexity: complexityEl ? complexityEl.value : '' }});
      }});
      if (clearBtn) clearBtn.addEventListener('click', function() {{
        if (complexityEl) complexityEl.value = '';
        submitRules({{ activities: [], instructions: '', complexity: '' }});
      }});
      modalOpen = true;
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
      if (instrEl) setTimeout(function() {{ instrEl.focus(); }}, 10);
    }}
    function openQuotaModal(pid) {{
      const pc = catalogById[pid];
      if (!pc) return;
      const q = pc.quota || {{}};
      titleEl.innerHTML = 'Provider Quota · ' + esc(pc.label);
      subEl.textContent = q.detail || 'Record observed remaining quota % (e.g. from /usage)';
      const curRem = (q.remaining_pct != null) ? String(q.remaining_pct) : '';
      const curWin = q.window || 'weekly';
      let html = '<form id="smk-pq-form" class="t-form">';
      html += '<div class="t-grid">';
      html += '<div class="t-field"><label for="smk-pq-pct">Remaining % (0-100)</label><input id="smk-pq-pct" type="number" min="0" max="100" step="0.5" class="t-input" value="' + esc(curRem) + '" placeholder="e.g. 1 or 85"></div>';
      html += '<div class="t-field"><label for="smk-pq-win">Window</label><select id="smk-pq-win" class="t-select">';
      const winOpts = ['weekly', 'daily', '5h', 'rolling', 'monthly'];
      if (curWin && winOpts.indexOf(curWin) === -1) winOpts.push(curWin);
      winOpts.forEach(function(w) {{
        html += '<option value="' + esc(w) + '"' + (curWin === w ? ' selected' : '') + '>' + esc(w) + '</option>';
      }});
      html += '</select></div>';
      html += '<div class="t-field"><label for="smk-pq-reset">Resets at (optional ISO)</label><input id="smk-pq-reset" type="text" class="t-input" value="' + esc(q.resets_at || '') + '" placeholder="e.g. 2026-12-18T00:00"></div>';
      html += '</div>';
      html += '<div class="q-actions"><button type="submit" id="smk-pq-save" class="btn-primary">Save Quota</button>'
        + '<button type="button" id="smk-pq-clear" class="reset-btn">Clear Override</button>'
        + '<span id="smk-pq-status" class="q-status"></span></div></form>';
      bodyEl.innerHTML = html;
      const fEl = document.getElementById('smk-pq-form');
      const pctEl = document.getElementById('smk-pq-pct');
      const winEl = document.getElementById('smk-pq-win');
      const rstEl = document.getElementById('smk-pq-reset');
      const clrBtn = document.getElementById('smk-pq-clear');
      const stEl = document.getElementById('smk-pq-status');
      function sendQuota(body) {{
        if (stEl) {{ stEl.className = 'q-status muted'; stEl.textContent = 'Saving...'; }}
        fetch('/api/provider-quota', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(body)
        }}).then(function(r) {{ return r.json().then(function(j) {{ return {{ ok: r.ok && j.ok, data: j }}; }}); }})
          .then(function(res) {{
            if (res.ok) {{
              if (stEl) {{ stEl.className = 'q-status ok'; stEl.textContent = (res.data.message || 'Saved!') + ' Refreshing...'; }}
              setTimeout(function() {{ window.location.reload(); }}, 300);
            }} else {{
              if (stEl) {{ stEl.className = 'q-status err'; stEl.textContent = (res.data && res.data.error) || 'Failed'; }}
            }}
          }}).catch(function(err) {{
            if (stEl) {{ stEl.className = 'q-status err'; stEl.textContent = 'Error: ' + err; }}
          }});
      }}
      if (fEl) fEl.addEventListener('submit', function(ev) {{
        ev.preventDefault();
        sendQuota({{ provider: pid, remaining_pct: pctEl ? pctEl.value : '', window: winEl ? winEl.value : 'weekly', resets_at: rstEl ? rstEl.value.trim() : '' }});
      }});
      if (clrBtn) clrBtn.addEventListener('click', function() {{
        sendQuota({{ provider: pid, clear: true }});
      }});
      modalOpen = true;
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      if (badgeEl) badgeEl.textContent = origBadge + ' · refresh paused';
      if (pctEl) setTimeout(function() {{ pctEl.focus(); }}, 10);
    }}
    listEl.querySelectorAll('input[data-gs-prov]').forEach(function(cb) {{
      cb.addEventListener('change', function() {{
        const checked = Array.from(listEl.querySelectorAll('input[data-gs-prov]:checked')).map(function(el) {{ return el.dataset.gsProv; }});
        if (!checked.length) {{
          cb.checked = true;
          if (statusEl) {{ statusEl.className = 'q-status err'; statusEl.textContent = 'Select at least one provider.'; }}
          return;
        }}
        const payload = {{ enabled_providers: checked, follow_master_only: false }};
        const pc = catalogById[cb.dataset.gsProv];
        if (cb.checked && pc && !pc.is_master && !(pc.activities || []).length && !(pc.instructions || '').trim() && !(pc.complexity || '').trim()) {{
          payload.apply_default_rules = [cb.dataset.gsProv];
        }}
        saveGeneralSettings(payload);
      }});
    }});
    const defaultsGsBtn = document.getElementById('smk-gs-defaults');
    if (defaultsGsBtn) {{
      defaultsGsBtn.addEventListener('click', function() {{
        saveGeneralSettings({{ apply_default_rules: true }});
      }});
    }}
    document.querySelectorAll('.gs-tasks-btn[data-gs-tasks-prov]').forEach(function(btn) {{
      btn.addEventListener('click', function(ev) {{
        ev.preventDefault();
        ev.stopPropagation();
        openProviderRulesModal(btn.dataset.gsTasksProv);
      }});
    }});
    document.querySelectorAll('.gs-quota-btn[data-gs-quota-prov]').forEach(function(btn) {{
      btn.addEventListener('click', function(ev) {{
        ev.preventDefault();
        ev.stopPropagation();
        openQuotaModal(btn.dataset.gsQuotaProv);
      }});
    }});
    function saveDelegationInstructions() {{
      if (!delegInstrEl) return;
      saveGeneralSettings({{ delegation_instructions: delegInstrEl.value.trim() }});
    }}
    if (delegSaveBtn) delegSaveBtn.addEventListener('click', saveDelegationInstructions);
    if (delegInstrEl) delegInstrEl.addEventListener('keydown', function(ev) {{
      if ((ev.metaKey || ev.ctrlKey) && ev.key === 'Enter') {{
        ev.preventDefault();
        saveDelegationInstructions();
      }}
    }});
    function saveThresholds() {{
      saveGeneralSettings({{
        quota_thresholds: {{
          warn_below_pct: warnInp ? Number(warnInp.value) : 20,
          block_below_pct: blockInp ? Number(blockInp.value) : 5,
          skip_exhausted: skipExCb ? Boolean(skipExCb.checked) : true
        }}
      }});
    }}
    if (warnInp) warnInp.addEventListener('change', saveThresholds);
    if (blockInp) blockInp.addEventListener('change', saveThresholds);
    if (skipExCb) skipExCb.addEventListener('change', saveThresholds);
    if (resetGsBtn) {{
      resetGsBtn.addEventListener('click', function() {{
        saveGeneralSettings({{ follow_master_only: true }});
      }});
    }}
  }})();
  startRefresh();
}})();
</script>
</body>
</html>
"""


def _master_env():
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
			[sys.executable, "-I", os.path.join(KIT_DIR, "master.py"), "q-answer", str(n), text],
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
		cmd.append(clean_desc)
	else:
		cmd = [
			sys.executable, "-I", master_py, "t-add",
			"--title", clean_title,
			"--source", "dashboard",
		]
		if clean_cat:
			cmd += ["--category", clean_cat]
		cmd.append(clean_desc)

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
	return os.path.join(M.STATE, "task-overrides.json")


def _load_task_model_overrides():
	try:
		with open(_task_model_overrides_path(), encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else {}
	except Exception:
		return {}


def _save_task_model_override(tid, provider="", model=""):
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
	tmp = f"{path}.tmp.{os.getpid()}"
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump(data, f, indent=2)
		f.flush()
		os.fsync(f.fileno())
	os.replace(tmp, path)


def _task_priority_overrides_path():
	return os.path.join(M.STATE, "task-priorities.json")


def _load_task_priority_overrides():
	try:
		with open(_task_priority_overrides_path(), encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else {}
	except Exception:
		return {}


def _save_task_priority_override(tid, imp):
	path = _task_priority_overrides_path()
	os.makedirs(os.path.dirname(path), exist_ok=True)
	data = _load_task_priority_overrides()
	data[str(tid)] = imp
	tmp = f"{path}.tmp.{os.getpid()}"
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump(data, f, indent=2)
		f.flush()
		os.fsync(f.fileno())
	os.replace(tmp, path)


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
			[sys.executable, "-I", master_py, "t-done", str(n), "--outcome", clean_out, clean_res],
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


def serve(port=8765):
	server_id = os.urandom(16).hex()
	restarting = threading.Event()
	write_lock = threading.Lock()
	command = [sys.executable, "-I", os.path.abspath(__file__)]

	class Handler(BaseHTTPRequestHandler):
		def log_message(self, fmt, *args):
			pass

		def _send_json(self, code, payload):
			body = json.dumps(payload, indent=2).encode("utf-8")
			self.send_response(code)
			self.send_header("Content-Type", "application/json; charset=utf-8")
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def do_GET(self):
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
			snap = collect_snapshot()
			if self.path.startswith("/api/snapshot"):
				self._send_json(200, snap)
				return
			body = render_html(snap, auto_refresh=True, server_id=server_id).encode("utf-8")
			self.send_response(200)
			self.send_header("Content-Type", "text/html; charset=utf-8")
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def do_POST(self):
			route = self.path.split("?", 1)[0]
			if route not in ("/api/improvement-comment", "/api/restart", "/api/q-answer", "/api/t-add", "/api/t-edit", "/api/t-reset", "/api/t-close", "/api/t-start", "/api/t-prioritize", "/api/q-close", "/api/general-settings", "/api/provider-quota"):
				self._send_json(404, {"ok": False, "error": "not found"})
				return
			origin = self.headers.get("Origin") or ""
			if origin and not (origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost")):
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
			if route in ("/api/improvement-comment", "/api/restart"):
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
	print(f"session-master dashboard listening on http://127.0.0.1:{port}/  (JSON: /api/snapshot; Ctrl-C to stop)")
	try:
		srv.serve_forever()
	except KeyboardInterrupt:
		pass
	finally:
		srv.server_close()
	if restarting.is_set():
		# Preserve the interpreter, project environment and actual bound port. No command comes from the request.
		os.execv(sys.executable, command + ["--port", str(srv.server_port)])


def main(argv=None):
	a = list(sys.argv[1:] if argv is None else argv)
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
