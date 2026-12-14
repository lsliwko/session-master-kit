#!/usr/bin/env python3
"""Provider token/quota availability probe & delegation guard for session-master-kit.

Zero-dependency Python 3.8+ module. Checks remaining provider quota before cross-provider delegation:
  1. Manual/CLI quota overrides stored in <state>/provider-quotas.json (auto-expires after resets_at)
  2. Optional user-configured CLI probe commands (config: provider_quotas.probe_commands.<provider>)
  3. Authenticated live Codex account limits via `codex app-server` (short cached), then native local provider telemetry:
     - Gemini/Antigravity: `agy usage --json` live quota buckets (cached on disk) with cli.log 429 fallback
     - Claude Code: recent ~/.claude/projects/*/*.jsonl structured rate_limit_info (7d lookback + resetsAt)
     - GPT/Codex fallback: latest ~/.codex/sessions/*/*/*/rollout-*.jsonl rate_limits (primary/secondary used_percent)
     - Others: recent transcript rate-limit error scan
  4. Local rolling budget fallback: aggregates 24h & 7d usage from <state>/session-stats.jsonl
     against configured daily/weekly token or USD budgets (config: provider_quotas.budgets.<provider>).

CLI usage:
  python3 -I session-master-kit/provider_quota.py status [--json]
  python3 -I session-master-kit/provider_quota.py check <provider> [--json]   # exit 0=ok/unknown, 1=low, 2=exhausted
  python3 -I session-master-kit/provider_quota.py set <provider> --remaining-pct N [--window weekly|daily|5h] [--resets-at ISO] [--note TEXT]
  python3 -I session-master-kit/provider_quota.py clear <provider>
"""
import calendar
import datetime
import glob
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

KIT_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_THRESHOLDS = {
	"warn_below_pct": 20.0,
	"block_below_pct": 5.0,
	"skip_exhausted": True,
}

_RATE_LIMIT_PATTERNS = (
	re.compile(r"hit your (?:weekly |daily |usage |rate )?limit", re.I),
	re.compile(r"rate[_\s-]?limit[_\s-]?(?:error|exceeded|reached)", re.I),
	re.compile(r"RESOURCE_EXHAUSTED", re.I),
	re.compile(r"quota[_\s-]?exceeded", re.I),
	re.compile(r"usage limit reached", re.I),
)


def _load_providers():
	"""Load providers.py of this folder as a private module, without writing bytecode."""
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = importlib.util.spec_from_file_location("smk_pq_providers", os.path.join(KIT_DIR, "providers.py"))
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


P = _load_providers()

# 10.8.1: cache-only mode (hooks): no live CLI probes (codex app-server, agy usage, configured probe commands); cached results up to
# CACHE_ONLY_MAX_AGE seconds old are used instead. Live probes run from the dashboard and the `status`/`check` CLI, which refresh
# the caches. Set by set_cache_only(True) or $SMK_QUOTA_CACHE_ONLY=1.
CACHE_ONLY = [False]
CACHE_ONLY_MAX_AGE = 1800.0


def set_cache_only(on=True):
	"""Switch cache-only mode on or off for this process (no live quota probes while on)."""
	CACHE_ONLY[0] = bool(on)


def cache_only():
	"""Return True when quota probes must use cached results only (set in this process or by SMK_QUOTA_CACHE_ONLY=1)."""
	return CACHE_ONLY[0] or os.environ.get("SMK_QUOTA_CACHE_ONLY") == "1"


def _cache_limit(ttl):
	"""Return the maximum age in seconds of a usable cached result: `ttl`, or the longer cache-only limit in cache-only mode."""
	return max(float(ttl), CACHE_ONLY_MAX_AGE) if cache_only() else float(ttl)


def _resolve_project_and_config():
	"""Return (project dir, state dir, config dict) for the kit install or the env/cwd project."""
	proj =os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (P.env_project_dir() or os.getcwd())
	cfg = P.load_config(proj, KIT_DIR)
	state = P.env_state_dir() or (
		os.path.normpath(os.path.join(proj, os.path.expanduser(cfg["state_dir"])))
		if cfg.get("state_dir")
		else os.path.expanduser("~/.cache/claude-master/" + os.path.basename(os.path.abspath(proj)))
	)
	return proj, state, cfg


def _parse_iso_epoch(val):
	"""Parse an ISO-8601 timestamp (or an epoch number) to epoch seconds; None when invalid."""
	if val is None or val == "":
		return None
	if isinstance(val, (int, float)):
		return float(val)
	s = str(val).strip()
	if not s:
		return None
	if re.fullmatch(r"\d+(\.\d+)?", s):
		return float(s)
	try:
		if s.endswith("Z"):
			s = s[:-1] + "+00:00"
		dt = datetime.datetime.fromisoformat(s)
		if dt.tzinfo is None:
			return dt.timestamp()
		return dt.timestamp()
	except Exception:
		return None


def _fmt_epoch_iso(ts):
	"""Format epoch seconds as a local `YYYY-MM-DD HH:MM`; empty when invalid."""
	if not ts:
		return ""
	try:
		return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
	except Exception:
		return ""


def _quotas_file(state_dir):
	"""Path of provider-quotas.json in the state folder."""
	return os.path.join(state_dir, "provider-quotas.json")


def load_quota_overrides(state_dir):
	"""Load manually/CLI recorded provider quota snapshots from <state>/provider-quotas.json."""
	if not state_dir:
		return {}
	path = _quotas_file(state_dir)
	try:
		with open(path, encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else {}
	except Exception:
		return {}


def save_quota_override(state_dir, provider, remaining_pct=None, window="weekly", resets_at="", note="", source="manual"):
	"""Persist a provider quota snapshot atomically to <state>/provider-quotas.json."""
	prov = str(provider or "").strip().lower()
	if prov not in P.PROVIDERS:
		return False, f"unknown provider: {prov} (known: {', '.join(P.PROVIDERS)})"
	if remaining_pct is None:
		return False, "remaining_pct is required"
	try:
		pct = float(remaining_pct)
	except (TypeError, ValueError):
		return False, "remaining_pct must be a number (0..100)"
	if pct < 0.0 or pct > 100.0:
		return False, "remaining_pct must be between 0 and 100"
	clean_win = str(window or "weekly").strip().lower()
	if clean_win not in ("5h", "daily", "weekly", "monthly", "rolling", "custom"):
		clean_win = "weekly"
	resets_epoch = _parse_iso_epoch(resets_at)
	os.makedirs(state_dir, exist_ok=True)
	data = load_quota_overrides(state_dir)
	data[prov] = {
		"remaining_pct": round(pct, 1),
		"window": clean_win,
		"resets_at": str(resets_at or "").strip(),
		"resets_epoch": resets_epoch,
		"note": str(note or "").strip()[:300],
		"source": str(source or "manual").strip(),
		"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
		"updated_epoch": time.time(),
	}
	path = _quotas_file(state_dir)
	tmp = f"{path}.tmp.{os.getpid()}"
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump(data, f, indent=2)
		f.flush()
		os.fsync(f.fileno())
	P.replace_retry(tmp, path)
	return True, data[prov]


def clear_quota_override(state_dir, provider):
	"""Remove a recorded quota override for PROVIDER."""
	prov = str(provider or "").strip().lower()
	if prov not in P.PROVIDERS:
		return False, f"unknown provider: {prov}"
	data = load_quota_overrides(state_dir)
	if prov in data:
		del data[prov]
		os.makedirs(state_dir, exist_ok=True)
		path = _quotas_file(state_dir)
		tmp = f"{path}.tmp.{os.getpid()}"
		with open(tmp, "w", encoding="utf-8") as f:
			json.dump(data, f, indent=2)
			f.flush()
			os.fsync(f.fileno())
		P.replace_retry(tmp, path)
	return True, f"cleared quota override for {prov}"


def resolve_thresholds(config=None, general_settings=None):
	"""Quota thresholds from the defaults, then the `provider_quotas` config, then the dashboard settings."""
	out = dict(DEFAULT_THRESHOLDS)
	for src in (
		(config or {}).get("provider_quotas") if isinstance(config, dict) else None,
		(general_settings or {}).get("quota_thresholds") if isinstance(general_settings, dict) else None,
	):
		if not isinstance(src, dict):
			continue
		if src.get("warn_below_pct") is not None:
			try:
				out["warn_below_pct"] = max(0.0, min(100.0, float(src["warn_below_pct"])))
			except (TypeError, ValueError):
				pass
		if src.get("block_below_pct") is not None:
			try:
				out["block_below_pct"] = max(0.0, min(100.0, float(src["block_below_pct"])))
			except (TypeError, ValueError):
				pass
		if "skip_exhausted" in src:
			out["skip_exhausted"] = bool(src["skip_exhausted"])
	if out["block_below_pct"] > out["warn_below_pct"]:
		out["warn_below_pct"] = out["block_below_pct"]
	return out


def _collect_local_stats_usage(state_dir, config=None, now=None):
	"""Aggregate 24h and 7d token + estimated USD usage per provider from <state>/session-stats.jsonl."""
	now_ts = time.time() if now is None else float(now)
	cut_24h = now_ts - 86400.0
	cut_7d = now_ts - 7.0 * 86400.0
	pricing = config.get("pricing") if isinstance(config, dict) else None
	per = {p: {"tokens_24h": 0, "tokens_7d": 0, "usd_24h": 0.0, "usd_7d": 0.0, "sessions_7d": 0} for p in P.PROVIDERS}
	if not state_dir:
		return per
	stats_path = os.path.join(state_dir, "session-stats.jsonl")
	if not os.path.isfile(stats_path):
		return per
	latest_by_session = {}
	try:
		with open(stats_path, encoding="utf-8", errors="ignore") as f:
			for line in f:
				line = line.strip()
				if not line:
					continue
				try:
					row = json.loads(line)
				except Exception:
					continue
				if not isinstance(row, dict) or row.get("kind") == "archive_rollup":
					continue
				sid = row.get("file") or row.get("session") or row.get("session_id") or row.get("agent") or ""
				ts = _parse_iso_epoch(row.get("ts") or row.get("recorded_at") or row.get("mtime"))
				if ts is None and row.get("start"):
					st_ts = _parse_iso_epoch(row.get("start"))
					if st_ts is not None:
						dur = 0.0
						try:
							dur = max(0.0, float(row.get("duration_s") or 0.0))
						except (TypeError, ValueError):
							dur = 0.0
						ts = min(now_ts, st_ts + dur)
				if ts is None:
					ts = now_ts
				key = (str(row.get("provider") or ""), str(sid), str(row.get("kind") or ""))
				prev = latest_by_session.get(key)
				if prev is None or ts >= prev[0]:
					latest_by_session[key] = (ts, row)
	except Exception:
		return per

	for (prov_raw, _sid, _kind), (ts, row) in latest_by_session.items():
		try:	# the window is chosen by the row's start (UTC), as the dashboard usage windows do
			ts = calendar.timegm(time.strptime(str(row.get("start"))[:16], "%Y-%m-%dT%H:%M"))
		except Exception:
			pass
		if ts < cut_7d:
			continue
		prov = prov_raw.strip().lower()
		if prov not in per:
			prov = P.infer_provider_from_model(row.get("model"))
			if prov not in per:
				continue
		try:
			if row.get("fresh") is not None:
				toks = int(row.get("fresh") or 0)	# same figure as the dashboard windows (cache reads excluded)
			else:
				toks = int(row.get("input") or 0) + int(row.get("cache_creation") or 0) + int(row.get("output") or row.get("out") or 0)
		except (TypeError, ValueError):
			continue
		if row.get("est_usd") is not None:
			try:
				usd = float(row.get("est_usd") or 0.0)
			except (TypeError, ValueError):
				usd = 0.0
		elif hasattr(P, "estimate_usd"):
			usd = float(P.estimate_usd(row, pricing) or 0.0)
		else:
			usd = 0.0
		per[prov]["tokens_7d"] += toks
		per[prov]["usd_7d"] += usd
		per[prov]["sessions_7d"] += 1
		if ts >= cut_24h:
			per[prov]["tokens_24h"] += toks
			per[prov]["usd_24h"] += usd
	for p in per:
		per[p]["usd_24h"] = round(per[p]["usd_24h"], 4)
		per[p]["usd_7d"] = round(per[p]["usd_7d"], 4)
	return per


def _format_window_minutes(win_mins):
	"""Name of a quota window from its length in minutes (monthly, weekly, daily, or hours)."""
	if not win_mins:
		return "window"
	wm = int(win_mins)
	if wm >= 40000:
		return "monthly"
	if wm >= 9000:
		return "weekly"
	if wm >= 1200:
		return "daily"
	if wm >= 60 and wm % 60 == 0:
		return f"{wm // 60}h"
	return f"{wm}m"


def _codex_visible_models(send, receive, timeout):
	"""Return the complete picker list, or None on a failed or incomplete read."""
	deadline = time.monotonic() + min(timeout, 2.0)
	params = {"includeHidden": False, "limit": 100, "modelProvider": "openai"}
	models = []
	for request_id in range(3, 13):
		send({"jsonrpc": "2.0", "id": request_id, "method": "model/list", "params": dict(params)})
		message = receive(request_id, deadline)
		page = message.get("result") if isinstance(message, dict) else None
		if not isinstance(page, dict) or not isinstance(page.get("data"), list):
			return None
		for entry in page["data"]:
			if not isinstance(entry, dict):
				return None
			if entry.get("hidden", False) is not False:
				continue
			name = entry.get("model") or entry.get("id")
			if not isinstance(name, str) or not name.strip():
				return None
			if name.strip() not in models:
				models.append(name.strip())
		cursor = page.get("nextCursor")
		if cursor is None:
			return models
		if not isinstance(cursor, str) or not cursor or cursor == params.get("cursor"):
			return None
		params["cursor"] = cursor
	return None


def _with_codex_app_server(codex_bin, request, timeout):
	"""Run one metadata request through Codex app-server without handling auth tokens."""
	proc = None
	lines = queue.Queue()
	try:
		proc = subprocess.Popen(
			[codex_bin, "app-server", "--listen", "stdio://"],
			stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
			text=True, bufsize=1,
		)
		def _read_stdout():
			"""Reader thread: push the app-server's output lines into a queue; None marks the end."""
			try:
				for line in proc.stdout:
					lines.put(line)
			finally:
				lines.put(None)
		threading.Thread(target=_read_stdout, daemon=True).start()

		def _send(message):
			"""Write one JSON-RPC message to the app-server's stdin."""
			proc.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
			proc.stdin.flush()

		def _receive(request_id, deadline=None):
			"""Return the response with REQUEST_ID, skipping other messages; None on timeout or end of output."""
			if deadline is None:
				deadline = time.monotonic() + timeout
			while time.monotonic() < deadline:
				try:
					line = lines.get(timeout=max(0.01, deadline - time.monotonic()))
				except queue.Empty:
					return None
				if line is None:
					return None
				try:
					message = json.loads(line)
				except (TypeError, ValueError):
					continue
				if isinstance(message, dict) and message.get("id") == request_id:
					return message if "error" not in message else None
			return None

		_send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
			"clientInfo": {"name": "session-master-provider-quota", "title": "Session Master provider quota", "version": "1.0.0"},
			"capabilities": {},
		}})
		if _receive(1) is None:
			return None
		_send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
		return request(_send, _receive, timeout)
	except Exception:
		return None
	finally:
		if proc is not None:
			try:
				proc.stdin.close()
			except Exception:
				pass
			try:
				proc.wait(timeout=1)
			except Exception:
				try:
					proc.terminate()
					proc.wait(timeout=1)
				except Exception:
					try:
						proc.kill()
					except Exception:
						pass


_CODEX_MODELS_CACHE = None


def probe_codex_models():
	"""Dashboard-only metadata probe. Keep quota-only checks independent."""
	global _CODEX_MODELS_CACHE
	codex_bin = shutil.which("codex")
	if not codex_bin:
		return None
	key = (codex_bin, os.environ.get("CODEX_HOME"))
	if _CODEX_MODELS_CACHE is not None:
		saved_key, expires, models = _CODEX_MODELS_CACHE
		if saved_key == key and time.monotonic() < expires:
			return models
	models = _with_codex_app_server(codex_bin, _codex_visible_models, 2.0)
	_CODEX_MODELS_CACHE = (key, time.monotonic() + (60 if models is not None else 15), models)
	return models


def _request_codex_rate_limits(codex_bin, timeout=10):
	"""Ask the Codex app-server for the account rate limits; the raw result dict or None."""
	def _read(send, receive, _timeout):
		"""Send the rate-limit request and return its result object, else None."""
		send({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}})
		response = receive(2)
		return response.get("result") if isinstance(response, dict) and isinstance(response.get("result"), dict) else None
	return _with_codex_app_server(codex_bin, _read, timeout)


def _parse_codex_rate_limits_response(response, now=None):
	"""Normalize the authenticated app-server account/rateLimits/read response."""
	if not isinstance(response, dict):
		return None
	now_ts = time.time() if now is None else float(now)
	by_limit = response.get("rateLimitsByLimitId") or response.get("rate_limits_by_limit_id") or {}
	limits = (by_limit.get("codex") if isinstance(by_limit, dict) else None) or response.get("rateLimits") or response.get("rate_limits") or {}
	if not isinstance(limits, dict):
		return None
	windows = []
	used_candidates = []
	reset_epochs = []
	for slot in ("primary", "secondary"):
		block = limits.get(slot) or limits.get(slot + "Window") or limits.get(slot + "_window")
		if not isinstance(block, dict):
			continue
		used = block.get("usedPercent", block.get("used_percent"))
		if used is None:
			continue
		try:
			used = max(0.0, min(100.0, float(used)))
			duration = block.get("windowDurationMins", block.get("window_duration_mins", block.get("window_minutes")))
			if duration is None and block.get("limit_window_seconds") is not None:
				duration = float(block["limit_window_seconds"]) / 60.0
			window_name = _format_window_minutes(duration) if duration else slot
			resets_at = block.get("resetsAt", block.get("resets_at", block.get("reset_at")))
			reset_epoch = _parse_iso_epoch(resets_at)
			if reset_epoch and reset_epoch <= now_ts:
				continue
			remaining = round(100.0 - used, 1)
			windows.append({"slot": slot, "window": window_name, "used_pct": round(used, 1),
			                "remaining_pct": remaining, "resets_at": _fmt_epoch_iso(reset_epoch)})
			used_candidates.append((used, window_name, reset_epoch))
			if reset_epoch:
				reset_epochs.append(reset_epoch)
		except (TypeError, ValueError, OverflowError):
			continue
	if not used_candidates:
		if response.get("ordinaryUsageAllowed") is not False and response.get("ordinary_usage_allowed") is not False:
			return None
		used_pct, best_window, reset_epoch = 100.0, "limit", None
	else:
		used_pct, best_window, reset_epoch = max(used_candidates, key=lambda row: row[0])
	plan = str(limits.get("planType") or limits.get("plan_type") or "").strip()
	limit_reached = limits.get("rateLimitReachedType") or limits.get("rate_limit_reached_type") or limits.get("spendControlReached") or limits.get("spend_control_reached")
	if response.get("ordinaryUsageAllowed") is False or response.get("ordinary_usage_allowed") is False or limit_reached:
		used_pct = 100.0
	rem = round(max(0.0, min(100.0, 100.0 - used_pct)), 1)
	parts = [f"{w['window']}: {w['used_pct']:.0f}% used" for w in windows]
	detail = "OpenAI Codex" + (f" (plan: {plan})" if plan else "")
	if parts:
		detail += " · " + " · ".join(parts)
	elif limit_reached:
		detail += " · rate limit reached"
	credits = limits.get("credits") if isinstance(limits.get("credits"), dict) else {}
	if credits.get("hasCredits", credits.get("has_credits")) and credits.get("balance") is not None:
		detail += f" · credits: {credits['balance']}"
	return {
		"remaining_pct": rem, "window": best_window, "resets_at": _fmt_epoch_iso(reset_epoch),
		"source": "codex-app-server", "plan": plan, "windows": windows, "detail": detail,
		"_reset_epochs": reset_epochs,
	}


def _probe_codex_app_server(state_dir=None, config=None, now=None, force_refresh=False):
	"""Fetch current Codex quota from OpenAI via the signed-in Codex app-server."""
	codex_bin = shutil.which("codex")
	if not codex_bin:
		return None
	now_ts = time.time() if now is None else float(now)
	pq_cfg = (config or {}).get("provider_quotas") if isinstance(config, dict) else None
	ttl = 60.0
	if isinstance(pq_cfg, dict) and pq_cfg.get("codex_cache_ttl_seconds") is not None:
		try:
			ttl = max(0.0, min(300.0, float(pq_cfg["codex_cache_ttl_seconds"])))
		except (TypeError, ValueError):
			ttl = 60.0
	err_ttl = min(20.0, ttl) if ttl > 0 else 0.0
	cache_path = os.path.join(state_dir, "codex-rate-limits-cache.json") if state_dir else None
	if cache_path and not force_refresh and (ttl > 0 or cache_only()):
		try:
			with open(cache_path, encoding="utf-8") as f:
				cached = json.load(f)
			if isinstance(cached, dict) and cached.get("codex_bin") == codex_bin:
				age = now_ts - float(cached.get("fetched_at") or 0.0)
				if cached.get("error") and 0.0 <= age < err_ttl:
					return None
				if isinstance(cached.get("probe"), dict) and 0.0 <= age < _cache_limit(ttl):
					if not any(float(ep) <= now_ts for ep in cached.get("reset_epochs") or [] if ep):
						return dict(cached["probe"])
		except Exception:
			pass
	if cache_only():	# 10.8.1: hooks never start the Codex app-server (10 s + 10 s waits); dashboard/CLI refresh the cache
		return None
	parsed = _parse_codex_rate_limits_response(_request_codex_rate_limits(codex_bin), now=now_ts)
	if cache_path:
		try:
			os.makedirs(state_dir, exist_ok=True)
			if parsed is not None:
				entry = {"fetched_at": now_ts, "codex_bin": codex_bin, "probe": dict(parsed), "reset_epochs": parsed.pop("_reset_epochs", [])}
			else:
				entry = {"fetched_at": now_ts, "codex_bin": codex_bin, "error": True}
			P.write_atomic(cache_path, json.dumps(entry))	# 10.8.1: unique tmp + fsync + replace_retry
		except Exception:
			if parsed is not None:
				parsed.pop("_reset_epochs", None)
	elif parsed is not None:
			parsed.pop("_reset_epochs", None)
	return parsed


def _probe_codex_native(now=None):
	"""Read latest Codex rollout JSONL rate_limits telemetry (local, zero network)."""
	now_ts = time.time() if now is None else float(now)
	codex_home = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
	files = glob.glob(os.path.join(codex_home, "sessions", "*", "*", "*", "rollout-*.jsonl"))
	files += glob.glob(os.path.join(codex_home, "sessions", "*", "rollout-*.jsonl"))
	files = list(dict.fromkeys(files))
	if not files:
		return None
	files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
	for fp in files[:10]:
		try:
			size = os.path.getsize(fp)
			with open(fp, "rb") as f:
				if size > 131072:
					f.seek(size - 131072)
					f.readline()
				lines = f.read().decode("utf-8", errors="ignore").splitlines()
			for line in reversed(lines):
				if "rate_limits" not in line:
					continue
				d = json.loads(line)
				rl = (d.get("payload") or {}).get("rate_limits")
				if not isinstance(rl, dict):
					continue
				plan = str(rl.get("plan_type") or "").strip()
				windows = []
				used_candidates = []
				best_resets = None
				for slot in ("primary", "secondary"):
					blk = rl.get(slot)
					if not isinstance(blk, dict):
						continue
					resets_at = blk.get("resets_at")
					# Skip expired windows
					if resets_at and float(resets_at) < now_ts:
						continue
					up = blk.get("used_percent")
					if up is not None:
						u_val = max(0.0, min(100.0, float(up)))
						r_val = round(100.0 - u_val, 1)
						w_lbl = _format_window_minutes(blk.get("window_minutes"))
						windows.append({
							"slot": slot,
							"window": w_lbl,
							"used_pct": round(u_val, 1),
							"remaining_pct": r_val,
							"resets_at": _fmt_epoch_iso(resets_at),
						})
						used_candidates.append((u_val, w_lbl, resets_at))
						if best_resets is None and resets_at:
							best_resets = resets_at
				if rl.get("rate_limit_reached_type") or rl.get("spend_control_reached"):
					reason = rl.get("rate_limit_reached_type") or "spend_control"
					return {
						"remaining_pct": 0.0,
						"window": windows[0]["window"] if windows else "limit",
						"resets_at": _fmt_epoch_iso(best_resets),
						"source": "codex-telemetry",
						"plan": plan,
						"windows": windows,
						"detail": f"OpenAI Codex rate limit reached ({reason})" + (f" · plan: {plan}" if plan else ""),
					}
				if not used_candidates:
					continue
				used_pct, best_window, resets_at = max(used_candidates, key=lambda x: x[0])
				rem_pct = round(max(0.0, min(100.0, 100.0 - used_pct)), 1)
				win_parts = [f"{w['window']}: {w['used_pct']:.0f}% used" for w in windows]
				credits = rl.get("credits") if isinstance(rl.get("credits"), dict) else {}
				cred_bit = ""
				if credits.get("has_credits") and credits.get("balance") is not None:
					cred_bit = f" · credits: {credits.get('balance')}"
				plan_bit = f" (plan: {plan})" if plan else ""
				detail = f"OpenAI Codex{plan_bit} · " + " · ".join(win_parts) + cred_bit
				return {
					"remaining_pct": rem_pct,
					"window": best_window,
					"resets_at": _fmt_epoch_iso(resets_at),
					"source": "codex-telemetry",
					"plan": plan,
					"windows": windows,
					"detail": detail,
				}
		except Exception:
			continue
	return None


_GLOG_LINE_RE = re.compile(r"^([IWEF])(\d{2})(\d{2})\s+(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?\s+")
_RESET_IN_RE = re.compile(r"Resets in\s+(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?", re.I)


def _parse_glog_epoch(month_s, day_s, hh_s, mm_s, ss_s, now_ts):
	"""Epoch seconds of a glog timestamp (no year): the current year, or the previous one near a year boundary."""
	try:
		now_dt = datetime.datetime.fromtimestamp(now_ts)
		year = now_dt.year
		dt = datetime.datetime(year, int(month_s), int(day_s), int(hh_s), int(mm_s), int(ss_s))
		# Handle year boundary (e.g. Dec 31 log read on Jan 1)
		if dt.timestamp() > now_ts + 86400.0 * 7:
			dt = dt.replace(year=year - 1)
		return dt.timestamp()
	except Exception:
		return None


def _find_agy_bin():
	"""Locate the Antigravity CLI binary (`agy`), respecting AGY_BIN and GEMINI_HOME isolation."""
	if "AGY_BIN" in os.environ:
		val = str(os.environ.get("AGY_BIN") or "").strip()
		if val.lower() in ("", "0", "none", "false", "off"):
			return None
		p = os.path.expanduser(val)
		return p if (os.path.isfile(p) and os.access(p, os.X_OK)) else None
	if "GEMINI_HOME" in os.environ:
		gem_home = os.path.expanduser(os.environ["GEMINI_HOME"])
		cand = os.path.join(gem_home, "bin", "agy")
		return cand if (os.path.isfile(cand) and os.access(cand, os.X_OK)) else None
	on_path = shutil.which("agy")
	if on_path:
		return on_path
	cand = os.path.expanduser("~/.gemini/bin/agy")
	return cand if (os.path.isfile(cand) and os.access(cand, os.X_OK)) else None


def _parse_agy_usage_json(raw_text, now_ts):
	"""Parse `agy usage --json` output into a normalized Gemini quota probe dict."""
	txt = str(raw_text or "").strip()
	if not txt:
		return None
	idx = txt.find("{")
	if idx < 0:
		return None
	try:
		doc = json.loads(txt[idx:])
	except Exception:
		return None
	if not isinstance(doc, dict):
		return None
	cmd = doc.get("command")
	data = cmd.get("data") if isinstance(cmd, dict) else None
	groups = data.get("groups") if isinstance(data, dict) else None
	if not isinstance(groups, list) or not groups:
		return None

	gem_group = None
	for grp in groups:
		if not isinstance(grp, dict):
			continue
		gname = str(grp.get("name") or "").lower()
		buckets = grp.get("buckets") if isinstance(grp.get("buckets"), list) else []
		if "gemini" in gname or any(str((b or {}).get("id") or "").lower().startswith("gemini") for b in buckets if isinstance(b, dict)):
			gem_group = grp
			break
	if gem_group is None and len(groups) == 1 and isinstance(groups[0], dict):
		gem_group = groups[0]
	if not isinstance(gem_group, dict):
		return None

	buckets = gem_group.get("buckets") if isinstance(gem_group.get("buckets"), list) else []
	windows = []
	for b in buckets:
		if not isinstance(b, dict):
			continue
		frac = b.get("remaining_fraction")
		if frac is None and b.get("remaining_pct") is not None:
			try:
				frac = float(b["remaining_pct"]) / 100.0
			except (TypeError, ValueError):
				frac = None
		if frac is None:
			continue
		try:
			rem_pct = round(max(0.0, min(100.0, float(frac) * 100.0)), 1)
		except (TypeError, ValueError):
			continue
		used_pct = round(max(0.0, min(100.0, 100.0 - rem_pct)), 1)
		win_lbl = str(b.get("window") or b.get("id") or "window").strip()
		reset_ep = _parse_iso_epoch(b.get("reset_time") or b.get("resets_at"))
		windows.append({
			"slot": str(b.get("id") or win_lbl),
			"window": win_lbl,
			"used_pct": used_pct,
			"remaining_pct": rem_pct,
			"resets_at": _fmt_epoch_iso(reset_ep) if reset_ep else "",
			"resets_epoch": reset_ep,
		})
	if not windows:
		return None

	best = min(windows, key=lambda w: (w["remaining_pct"], 0 if w["window"] == "weekly" else 1))
	group_name = str(gem_group.get("name") or "Gemini Models").strip()
	win_parts = [f"{w['window']}: {w['used_pct']:.0f}% used ({w['remaining_pct']:.0f}% left)" for w in windows]
	detail = f"Antigravity ({group_name}) · " + " · ".join(win_parts)
	clean_windows = [{k: v for k, v in w.items() if k != "resets_epoch"} for w in windows]
	reset_epochs = [w["resets_epoch"] for w in windows if w.get("resets_epoch")]
	return {
		"remaining_pct": best["remaining_pct"],
		"window": best["window"],
		"resets_at": best["resets_at"],
		"source": "agy-usage",
		"plan": "",
		"windows": clean_windows,
		"detail": detail,
		"_reset_epochs": reset_epochs,
	}


def _probe_gemini_agy_usage(state_dir=None, config=None, now=None, force_refresh=False):
	"""Query Antigravity CLI (`agy usage --json`) for authoritative Gemini weekly/5h quota, with on-disk caching."""
	agy_bin = _find_agy_bin()
	if not agy_bin:
		return None
	now_ts = time.time() if now is None else float(now)
	pq_cfg = (config or {}).get("provider_quotas") if isinstance(config, dict) else None
	ttl = 120.0
	if isinstance(pq_cfg, dict) and pq_cfg.get("agy_cache_ttl_seconds") is not None:
		try:
			ttl = max(0.0, float(pq_cfg["agy_cache_ttl_seconds"]))
		except (TypeError, ValueError):
			ttl = 120.0
	err_ttl = min(30.0, ttl) if ttl > 0 else 0.0
	cache_path = os.path.join(state_dir, "agy-usage-cache.json") if state_dir else None

	if cache_path and not force_refresh and (ttl > 0 or cache_only()):
		try:
			with open(cache_path, encoding="utf-8") as f:
				cached = json.load(f)
			if isinstance(cached, dict) and cached.get("agy_bin") == agy_bin:
				fetched_at = float(cached.get("fetched_at") or 0.0)
				age = now_ts - fetched_at
				if cached.get("error"):
					if 0.0 <= age < err_ttl:
						return None
				elif isinstance(cached.get("probe"), dict) and 0.0 <= age < _cache_limit(ttl):
					reset_eps = cached.get("reset_epochs") or []
					expired_reset = any(fetched_at < float(ep) <= now_ts for ep in reset_eps if ep)
					if not expired_reset:
						return dict(cached["probe"])
		except Exception:
			pass
	if cache_only():	# 10.8.1: hooks never run `agy usage` (~3 s, 10 s timeout); dashboard/CLI refresh the cache
		return None

	parsed = None
	try:
		proc = subprocess.run([agy_bin, "usage", "--json"], capture_output=True, text=True, timeout=10)
		if proc.returncode == 0 and (proc.stdout or "").strip():
			parsed = _parse_agy_usage_json(proc.stdout, now_ts)
	except Exception:
		parsed = None

	if cache_path:
		try:
			os.makedirs(state_dir, exist_ok=True)
			if parsed is not None:
				reset_eps = parsed.pop("_reset_epochs", [])
				entry = {"fetched_at": now_ts, "agy_bin": agy_bin, "probe": parsed, "reset_epochs": reset_eps}
			else:
				entry = {"fetched_at": now_ts, "agy_bin": agy_bin, "error": True}
			P.write_atomic(cache_path, json.dumps(entry))	# 10.8.1: unique tmp + fsync + replace_retry
		except Exception:
			if parsed is not None:
				parsed.pop("_reset_epochs", None)
	elif parsed is not None:
		parsed.pop("_reset_epochs", None)
	return parsed


def _map_claude_rate_limit_window(rl_type, text=""):
	"""Map a Claude rate-limit type or message to a window name (weekly, 5h, daily, monthly)."""
	rt = str(rl_type or "").strip().lower()
	if "seven_day" in rt or "week" in rt:
		return "weekly"
	if "five_hour" in rt or "5h" in rt:
		return "5h"
	if "one_day" in rt or "daily" in rt or "24h" in rt:
		return "daily"
	if "month" in rt or "thirty_day" in rt:
		return "monthly"
	tl = str(text or "").lower()
	if "weekly" in tl:
		return "weekly"
	if "5-hour" in tl or "5 hour" in tl:
		return "5h"
	if "daily" in tl:
		return "daily"
	return "limit"


def _extract_claude_message_text(msg):
	"""Plain text of a Claude message: a string, or the joined text parts of a content list."""
	if isinstance(msg, str):
		return msg.strip()
	if not isinstance(msg, dict):
		return ""
	content = msg.get("content")
	if isinstance(content, str):
		return content.strip()
	if isinstance(content, list):
		parts = []
		for blk in content:
			if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
				parts.append(str(blk["text"]).strip())
			elif isinstance(blk, str) and blk.strip():
				parts.append(blk.strip())
		return " ".join(parts).strip()
	return ""


def _probe_claude_native(now=None, lookback_seconds=7 * 86400):
	"""Inspect recent Claude Code transcripts (up to 7d) for structured rate_limit_info and resetsAt."""
	now_ts = time.time() if now is None else float(now)
	claude_home = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
	candidates = glob.glob(os.path.join(claude_home, "projects", "*", "*.jsonl"))
	if not candidates:
		return None
	cut = now_ts - float(lookback_seconds)
	recent = []
	for fp in candidates:
		try:
			mt = os.path.getmtime(fp)
			if mt >= cut:
				recent.append((mt, fp))
		except OSError:
			pass
	if not recent:
		return None
	recent.sort(reverse=True)

	latest_ok_ts = None
	latest_err = None
	for mt, fp in recent[:10]:
		try:
			size = os.path.getsize(fp)
			with open(fp, "rb") as f:
				if size > 131072:
					f.seek(size - 131072)
					f.readline()
				lines = f.read().decode("utf-8", errors="ignore").splitlines()
		except Exception:
			continue
		for line in lines:
			if not line or line[0] != "{":
				continue
			try:
				d = json.loads(line)
			except Exception:
				continue
			if not isinstance(d, dict):
				continue
			ts = _parse_iso_epoch(d.get("timestamp"))
			if ts is None:
				ts = mt
			msg = d.get("message") if isinstance(d.get("message"), dict) else {}
			api_params = d.get("apiErrorParams") if isinstance(d.get("apiErrorParams"), dict) else {}
			rli = api_params.get("rate_limit_info") if isinstance(api_params.get("rate_limit_info"), dict) else None

			is_rl_err = False
			if isinstance(rli, dict) and str(rli.get("status") or "").lower() == "rejected":
				is_rl_err = True
			elif d.get("error") == "rate_limit" or d.get("apiError") == "usage_limit_reached":
				is_rl_err = True
			elif d.get("isApiErrorMessage") is True or d.get("type") in ("error", "api_error", "rate_limit"):
				err_txt = _extract_claude_message_text(msg) or json.dumps(d.get("error") or d.get("message") or "")
				if any(pat.search(err_txt) for pat in _RATE_LIMIT_PATTERNS):
					is_rl_err = True

			if is_rl_err:
				resets_ep = _parse_iso_epoch((rli or {}).get("resetsAt") or (rli or {}).get("resets_at"))
				rl_type = str((rli or {}).get("rateLimitType") or (rli or {}).get("rate_limit_type") or "").strip()
				plan_line = str(api_params.get("plan_limit_line") or "").strip()
				msg_txt = _extract_claude_message_text(msg)
				detail = (plan_line or msg_txt or "Claude Code usage limit reached")[:180]
				win = _map_claude_rate_limit_window(rl_type, detail)
				if latest_err is None or ts >= latest_err["ts"]:
					latest_err = {
						"ts": ts,
						"resets_epoch": resets_ep,
						"rate_limit_type": rl_type,
						"window": win,
						"detail": detail,
					}
				continue

			# Genuine non-synthetic assistant completion marks quota recovery
			if d.get("type") == "assistant" and d.get("isApiErrorMessage") is not True and msg.get("model") != "<synthetic>":
				usage = msg.get("usage")
				if isinstance(usage, dict):
					tok_sum = (
						int(usage.get("input_tokens") or 0)
						+ int(usage.get("output_tokens") or 0)
						+ int(usage.get("cache_read_input_tokens") or 0)
						+ int(usage.get("cache_creation_input_tokens") or 0)
					)
					if tok_sum > 0 and (latest_ok_ts is None or ts > latest_ok_ts):
						latest_ok_ts = ts

	if latest_err is None:
		return None

	recovered = (latest_ok_ts is not None) and (latest_ok_ts > latest_err["ts"])
	resets_ep = latest_err["resets_epoch"]
	active = (not recovered) and (
		(resets_ep is not None and resets_ep > now_ts)
		or (resets_ep is None and (now_ts - latest_err["ts"]) <= 3600.0)
	)
	if active:
		resets_str = _fmt_epoch_iso(resets_ep) if resets_ep else ""
		win = latest_err["window"]
		return {
			"remaining_pct": 0.0,
			"window": win,
			"resets_at": resets_str,
			"source": "claude-telemetry",
			"plan": "",
			"windows": [{
				"slot": latest_err["rate_limit_type"] or win,
				"window": win,
				"used_pct": 100.0,
				"remaining_pct": 0.0,
				"resets_at": resets_str,
			}],
			"detail": latest_err["detail"],
		}
	ref_ep = resets_ep or latest_err["ts"]
	if (now_ts - latest_err["ts"]) <= 86400.0:
		ref_str = _fmt_epoch_iso(ref_ep)
		return {
			"recovered_note": f"Last limit reset {ref_str} (active)",
			"last_reset_at": ref_str,
		}
	return None


def _find_swttch_ext_bin():
	"""Locate the `swttch-ext` CLI (SWTTCH_EXT_BIN overrides; 0/off/none disables)."""
	if "SWTTCH_EXT_BIN" in os.environ:
		val = str(os.environ.get("SWTTCH_EXT_BIN") or "").strip()
		if val.lower() in ("", "0", "none", "false", "off"):
			return None
		p = os.path.expanduser(val)
		return p if (os.path.isfile(p) and os.access(p, os.X_OK)) else None
	return shutil.which("swttch-ext")


_CLAUDE_USAGE_WINDOWS = (
	("five_hour", "5h"),
	("seven_day", "weekly"),
	("seven_day_opus", "weekly-opus"),
	("seven_day_sonnet", "weekly-sonnet"),
)


def _parse_claude_usage_json(raw_text):
	"""Parse `swttch-ext api oauth usage` output into a normalized Claude quota probe dict."""
	txt = str(raw_text or "").strip()
	idx = txt.find("{")
	if idx < 0:
		return None
	try:
		doc = json.loads(txt[idx:])
	except Exception:
		return None
	data = doc.get("data") if isinstance(doc, dict) and doc.get("ok") else None
	if not isinstance(data, dict):
		return None
	windows = []
	for key, label in _CLAUDE_USAGE_WINDOWS:
		blk = data.get(key)
		if not isinstance(blk, dict):
			continue
		util = blk.get("utilization_precise", blk.get("utilization"))
		try:
			used = round(max(0.0, min(100.0, float(util))), 1)
		except (TypeError, ValueError):
			continue
		reset_ep = _parse_iso_epoch(blk.get("resets_at"))
		windows.append({
			"slot": key,
			"window": label,
			"used_pct": used,
			"remaining_pct": round(100.0 - used, 1),
			"resets_at": _fmt_epoch_iso(reset_ep) if reset_ep else "",
		})
	if not windows:
		return None
	best = min(windows, key=lambda w: (w["remaining_pct"], 0 if w["window"] == "weekly" else 1))
	detail = "Claude plan · " + " · ".join(f"{w['window']}: {w['used_pct']:.0f}% used ({w['remaining_pct']:.0f}% left)" for w in windows)
	return {
		"remaining_pct": best["remaining_pct"],
		"window": best["window"],
		"resets_at": best["resets_at"],
		"source": "claude-usage",
		"plan": "",
		"windows": windows,
		"detail": detail,
	}


def _probe_claude_usage(state_dir=None, config=None, now=None, force_refresh=False):
	"""Read the Claude plan windows (5h/weekly used %, reset) via `swttch-ext api oauth usage`, with on-disk caching."""
	bin_path = _find_swttch_ext_bin()
	if not bin_path:
		return None
	now_ts = time.time() if now is None else float(now)
	pq_cfg = (config or {}).get("provider_quotas") if isinstance(config, dict) else None
	ttl = 120.0
	if isinstance(pq_cfg, dict) and pq_cfg.get("claude_usage_cache_ttl_seconds") is not None:
		try:
			ttl = max(0.0, float(pq_cfg["claude_usage_cache_ttl_seconds"]))
		except (TypeError, ValueError):
			ttl = 120.0
	err_ttl = min(30.0, ttl) if ttl > 0 else 0.0
	cache_path = os.path.join(state_dir, "claude-usage-cache.json") if state_dir else None
	if cache_path and not force_refresh and ttl > 0:
		try:
			with open(cache_path, encoding="utf-8") as f:
				cached = json.load(f)
			if isinstance(cached, dict) and cached.get("bin") == bin_path:
				age = now_ts - float(cached.get("fetched_at") or 0.0)
				if cached.get("error"):
					if 0.0 <= age < err_ttl:
						return None
				elif isinstance(cached.get("probe"), dict) and 0.0 <= age < ttl:
					return dict(cached["probe"])
		except Exception:
			pass
	parsed = None
	try:
		proc = subprocess.run([bin_path, "api", "oauth", "usage", "--json"], capture_output=True, text=True, timeout=15)
		if proc.returncode == 0 and (proc.stdout or "").strip():
			parsed = _parse_claude_usage_json(proc.stdout)
	except Exception:
		parsed = None
	if cache_path:
		try:
			os.makedirs(state_dir, exist_ok=True)
			entry = {"fetched_at": now_ts, "bin": bin_path, "probe": parsed} if parsed is not None else {"fetched_at": now_ts, "bin": bin_path, "error": True}
			tmp = f"{cache_path}.tmp.{os.getpid()}"
			with open(tmp, "w", encoding="utf-8") as f:
				json.dump(entry, f)
			os.replace(tmp, cache_path)
		except Exception:
			pass
	return parsed


def _probe_gemini_native(now=None):
	"""Inspect Antigravity/Gemini local CLI logs for HTTP 429 RESOURCE_EXHAUSTED cooldown & recovery (zero network)."""
	now_ts = time.time() if now is None else float(now)
	gem_home = os.path.expanduser(os.environ.get("GEMINI_HOME") or "~/.gemini")
	log_files = glob.glob(os.path.join(gem_home, "antigravity", "log", "cli-*.log"))
	cli_link = os.path.join(gem_home, "antigravity", "cli.log")
	if not log_files and os.path.isfile(cli_link):
		log_files = [cli_link]
	if not log_files:
		return None
	log_files.sort(key=lambda p: os.path.getmtime(p), reverse=True)

	latest_err_ts = None
	latest_reset_epoch = None
	latest_ok_ts = None
	for fp in log_files[:2]:
		try:
			size = os.path.getsize(fp)
			with open(fp, "rb") as f:
				if size > 524288:
					f.seek(size - 524288)
					f.readline()
				lines = f.read().decode("utf-8", errors="ignore").splitlines()
		except Exception:
			continue
		for line in lines:
			m = _GLOG_LINE_RE.match(line)
			if not m:
				continue
			lvl, mo, dy, hh, mm, ss = m.groups()
			ts = _parse_glog_epoch(mo, dy, hh, mm, ss, now_ts)
			if ts is None:
				continue
			if ("RESOURCE_EXHAUSTED" in line or "HTTP 429" in line or "Individual quota reached" in line):
				if latest_err_ts is None or ts >= latest_err_ts:
					latest_err_ts = ts
					rm = _RESET_IN_RE.search(line)
					if rm and any(rm.groups()):
						hrs = int(rm.group(1) or 0)
						mins = int(rm.group(2) or 0)
						secs = int(rm.group(3) or 0)
						latest_reset_epoch = ts + hrs * 3600 + mins * 60 + secs
					else:
						latest_reset_epoch = None
			elif lvl == "I" and ("streamGenerateContent" in line or "generateContent" in line):
				if latest_ok_ts is None or ts >= latest_ok_ts:
					latest_ok_ts = ts

	if latest_err_ts is None:
		return None

	recovered_by_request = (latest_ok_ts is not None) and (latest_ok_ts > latest_err_ts)
	active_cooldown = (
		(not recovered_by_request)
		and (
			(latest_reset_epoch is not None and latest_reset_epoch > now_ts)
			or (latest_reset_epoch is None and (now_ts - latest_err_ts) <= 3600.0)
		)
	)
	if active_cooldown:
		resets_str = _fmt_epoch_iso(latest_reset_epoch) if latest_reset_epoch else ""
		detail = "Antigravity quota reached (429)" + (f" · resets {resets_str}" if resets_str else "")
		return {
			"remaining_pct": 0.0,
			"window": "rolling",
			"resets_at": resets_str,
			"source": "antigravity-log",
			"detail": detail,
		}
	# Recent 429 within last 24h that has already reset/recovered: surface context without falsely marking exhausted
	if (now_ts - latest_err_ts) <= 86400.0:
		ref_str = _fmt_epoch_iso(latest_reset_epoch or latest_err_ts)
		return {
			"recovered_note": f"Last 429 reset {ref_str} (active)",
			"last_reset_at": ref_str,
		}
	return None


def _probe_recent_rate_limit_errors(provider, now=None, lookback_seconds=3600):
	"""Scan recent local transcript tails for active rate-limit/quota-exhausted error markers."""
	now_ts = time.time() if now is None else float(now)
	cut = now_ts - lookback_seconds
	candidates = []
	if provider == "claude":
		claude_home = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
		candidates = glob.glob(os.path.join(claude_home, "projects", "*", "*.jsonl"))
	elif provider == "gemini":
		gem_home = os.path.expanduser(os.environ.get("GEMINI_HOME") or "~/.gemini")
		candidates = glob.glob(os.path.join(gem_home, "antigravity", "brain", "*", ".system_generated", "logs", "transcript.jsonl"))
	if not candidates:
		return None
	recent = []
	for fp in candidates:
		try:
			mt = os.path.getmtime(fp)
			if mt >= cut:
				recent.append((mt, fp))
		except OSError:
			pass
	recent.sort(reverse=True)
	for _mt, fp in recent[:3]:
		try:
			size = os.path.getsize(fp)
			with open(fp, "rb") as f:
				if size > 32768:
					f.seek(size - 32768)
					f.readline()
				tail = f.read().decode("utf-8", errors="ignore")
			for line in reversed(tail.splitlines()[-40:]):
				try:
					d = json.loads(line)
				except Exception:
					continue
				if not isinstance(d, dict):
					continue
				# If a newer successful assistant response exists after any earlier rate-limit, stop — quota recovered
				if d.get("type") == "assistant" and d.get("isApiErrorMessage") is not True:
					msg = d.get("message")
					if isinstance(msg, dict) and msg.get("usage"):
						break
				if d.get("role") == "assistant" and not d.get("error") and d.get("usage"):
					break
				err_text = ""
				if d.get("isApiErrorMessage") is True:
					msg = d.get("message")
					err_text = json.dumps(msg) if isinstance(msg, (dict, list)) else str(msg or "")
				elif d.get("type") in ("error", "api_error", "rate_limit"):
					err_text = json.dumps(d.get("error") or d.get("message") or "")
				elif isinstance(d.get("error"), dict):
					err_text = json.dumps(d["error"])
				if not err_text:
					continue
				for pat in _RATE_LIMIT_PATTERNS:
					if pat.search(err_text):
						return {
							"remaining_pct": 0.0,
							"window": "limit",
							"resets_at": "",
							"source": f"{provider}-transcript-error",
							"detail": "Recent rate/quota limit error detected in local transcript",
						}
		except Exception:
			continue
	return None


def _run_probe_command(cmd, timeout=5):
	"""Run an optional user-configured quota probe command returning JSON or a percentage number."""
	if not cmd:
		return None
	try:
		# 10.8.1: a string command runs through the platform shell (cmd.exe on Windows, which has no `sh`)
		if isinstance(cmd, list):
			args, shell = cmd, False
		elif sys.platform.startswith("win"):
			args, shell = str(cmd), True
		else:
			args, shell = ["sh", "-c", str(cmd)], False
		proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, shell=shell, stdin=subprocess.DEVNULL)
		if proc.returncode != 0:
			return None
		out = (proc.stdout or "").strip()
		if not out:
			return None
		if out.startswith("{"):
			d = json.loads(out)
			if not (isinstance(d, dict) and d.get("remaining_pct") is not None):
				return None	# 10.8.1: JSON without remaining_pct (e.g. {"used_pct": 90}) is no remaining-% signal
			if isinstance(d, dict) and d.get("remaining_pct") is not None:
				return {
					"remaining_pct": round(max(0.0, min(100.0, float(d["remaining_pct"]))), 1),
					"window": str(d.get("window") or "custom"),
					"resets_at": str(d.get("resets_at") or ""),
					"source": "probe-cmd",
					"detail": str(d.get("detail") or f"CLI probe: {float(d['remaining_pct']):.0f}% remaining"),
				}
		# 10.8.1: the number directly before a "%" (not the first number: "5h window: 72% left" is 72), or a bare number output
		m = re.search(r"(\d+(?:\.\d+)?)\s*%", out) or re.match(r"^(\d+(?:\.\d+)?)$", out)
		if m:
			pct = round(max(0.0, min(100.0, float(m.group(1)))), 1)
			return {
				"remaining_pct": pct,
				"window": "custom",
				"resets_at": "",
				"source": "probe-cmd",
				"detail": f"CLI probe: {pct:.0f}% remaining",
			}
	except Exception:
		return None
	return None


def _probe_budget_fallback(provider, stats_entry, config=None):
	"""Compute remaining % from configured daily/weekly token or USD budgets if present."""
	pq_cfg = (config or {}).get("provider_quotas") if isinstance(config, dict) else None
	budgets = (pq_cfg or {}).get("budgets") if isinstance(pq_cfg, dict) else None
	b = (budgets or {}).get(provider) if isinstance(budgets, dict) else None
	if not isinstance(b, dict):
		return None
	candidates = []
	for key, used, win, label in (
		("weekly_token_budget", stats_entry["tokens_7d"], "weekly", "7d tokens"),
		("daily_token_budget", stats_entry["tokens_24h"], "daily", "24h tokens"),
		("weekly_usd_budget", stats_entry["usd_7d"], "weekly", "7d USD"),
		("daily_usd_budget", stats_entry["usd_24h"], "daily", "24h USD"),
	):
		lim = b.get(key)
		if lim and float(lim) > 0:
			rem = max(0.0, min(100.0, 100.0 * (1.0 - (float(used) / float(lim)))))
			candidates.append((rem, win, f"{label}: {used:.2f}/{float(lim):.2f}" if "USD" in label else f"{label}: {int(used):,}/{int(lim):,}"))
	if not candidates:
		return None
	rem_pct, win, detail = min(candidates, key=lambda x: x[0])
	return {
		"remaining_pct": round(rem_pct, 1),
		"window": win,
		"resets_at": "",
		"source": "local-budget",
		"detail": f"Budget ({detail})",
	}


def _classify(remaining_pct, thresholds):
	"""Quota status of a remaining percentage: unknown, exhausted, low or ok."""
	if remaining_pct is None:
		return "unknown"
	if remaining_pct <= thresholds["block_below_pct"]:
		return "exhausted"
	if remaining_pct <= thresholds["warn_below_pct"]:
		return "low"
	return "ok"


def probe_provider_quota(provider, state_dir=None, config=None, general_settings=None, now=None, _stats=None, _overrides=None, force_refresh=False):
	"""Probe remaining quota/availability for a single provider."""
	prov = str(provider or "").strip().lower()
	now_ts = time.time() if now is None else float(now)
	if state_dir is None or config is None:
		_proj, def_state, def_cfg = _resolve_project_and_config()
		state_dir = state_dir or def_state
		config = config if config is not None else def_cfg
	thresholds = resolve_thresholds(config=config, general_settings=general_settings)
	stats_all = _stats if _stats is not None else _collect_local_stats_usage(state_dir, config=config, now=now_ts)
	st = stats_all.get(prov) or {"tokens_24h": 0, "tokens_7d": 0, "usd_24h": 0.0, "usd_7d": 0.0, "sessions_7d": 0}
	overrides = _overrides if _overrides is not None else load_quota_overrides(state_dir)

	probe = None
	recovered_note = ""
	# Codex's authenticated live account snapshot supersedes local/manual snapshots when available.
	if prov == "gpt":
		probe = _probe_codex_app_server(state_dir=state_dir, config=config, now=now_ts, force_refresh=force_refresh)
	# 1. Manual/CLI override (unless expired past resets_epoch)
	ov = overrides.get(prov)
	if probe is None and isinstance(ov, dict) and ov.get("remaining_pct") is not None:
		re_ep = ov.get("resets_epoch") or _parse_iso_epoch(ov.get("resets_at"))
		if not re_ep or re_ep > now_ts:
			rem = round(max(0.0, min(100.0, float(ov["remaining_pct"]))), 1)
			win = str(ov.get("window") or "weekly")
			note = str(ov.get("note") or "").strip()
			probe = {
				"remaining_pct": rem,
				"window": win,
				"resets_at": str(ov.get("resets_at") or ""),
				"source": str(ov.get("source") or "manual"),
				"detail": note or f"{rem:.0f}% {win} remaining (recorded {ov.get('updated_at') or ''})".strip(),
			}

	# 2. Optional user-configured CLI probe command
	if probe is None and isinstance(config, dict) and not cache_only():
		pq_cfg = config.get("provider_quotas")
		cmds = pq_cfg.get("probe_commands") if isinstance(pq_cfg, dict) else None
		if isinstance(cmds, dict) and cmds.get(prov):
			probe = _run_probe_command(cmds.get(prov))

	# 3. Provider-native quota signals; Codex live account data takes precedence over local rollout snapshots.
	if probe is None:
		if prov == "gpt":
			probe = _probe_codex_native(now=now_ts)
		elif prov == "gemini":
			probe = _probe_gemini_agy_usage(state_dir=state_dir, config=config, now=now_ts, force_refresh=force_refresh)
			if probe is None:
				gem_native = _probe_gemini_native(now=now_ts)
				if isinstance(gem_native, dict):
					if gem_native.get("remaining_pct") is not None:
						probe = gem_native
					elif gem_native.get("recovered_note"):
						recovered_note = gem_native["recovered_note"]
		elif prov == "claude":
			probe = _probe_claude_usage(state_dir=state_dir, config=config, now=now_ts, force_refresh=force_refresh)
			cl_native = _probe_claude_native(now=now_ts) if probe is None else None
			if isinstance(cl_native, dict):
				if cl_native.get("remaining_pct") is not None:
					probe = cl_native
				elif cl_native.get("recovered_note"):
					recovered_note = cl_native["recovered_note"]
		if probe is None and prov != "claude":
			probe = _probe_recent_rate_limit_errors(prov, now=now_ts)

	# 4. Local rolling budget fallback (session-stats.jsonl vs configured budgets)
	if probe is None:
		probe = _probe_budget_fallback(prov, st, config=config)

	rem_pct = probe["remaining_pct"] if probe else None
	status = _classify(rem_pct, thresholds)
	default_detail = (
		f"7d local usage: {st['tokens_7d']:,} tok (${st['usd_7d']:.2f})" if st["tokens_7d"] > 0 else "No quota signal recorded"
	)
	if recovered_note:
		default_detail = f"{recovered_note} · {default_detail}" if st["tokens_7d"] > 0 else recovered_note
	return {
		"provider": prov,
		"remaining_pct": rem_pct,
		"status": status,
		"window": probe["window"] if probe else "",
		"resets_at": probe["resets_at"] if probe else "",
		"source": probe["source"] if probe else (("claude-telemetry" if prov == "claude" else "antigravity-log") if recovered_note else "local-stats"),
		"detail": probe["detail"] if probe else default_detail,
		"plan": (probe.get("plan") or "") if probe else "",
		"windows": (probe.get("windows") or []) if probe else [],
		"recovered_note": recovered_note,
		"used_24h_tokens": st["tokens_24h"],
		"used_7d_tokens": st["tokens_7d"],
		"used_24h_usd": st["usd_24h"],
		"used_7d_usd": st["usd_7d"],
		"has_override": bool(isinstance(ov, dict) and ov.get("remaining_pct") is not None),
		"thresholds": thresholds,
	}


def probe_all_providers(state_dir=None, config=None, general_settings=None, now=None, force_refresh=False, providers=None):
	"""Probe quota status for every known provider (10.8.1: or only PROVIDERS, e.g. the enabled ones)."""
	now_ts = time.time() if now is None else float(now)
	if state_dir is None or config is None:
		_proj, def_state, def_cfg = _resolve_project_and_config()
		state_dir = state_dir or def_state
		config = config if config is not None else def_cfg
	stats = _collect_local_stats_usage(state_dir, config=config, now=now_ts)
	overrides = load_quota_overrides(state_dir)
	pool = [p for p in (providers if providers is not None else P.PROVIDERS) if p in P.PROVIDERS]
	return {
		p: probe_provider_quota(p, state_dir=state_dir, config=config, general_settings=general_settings, now=now_ts, _stats=stats, _overrides=overrides, force_refresh=force_refresh)
		for p in pool
	}


def provider_quota_rank_key(provider, quota, local_providers=None):
	"""Return a sort key favoring providers with more remaining quota (lower = higher preference).

	Tiers:
	  0: healthy known quota ('ok') or unlimited local provider (not low/exhausted), highest remaining_pct first
	  1: unknown cloud quota (no signal recorded yet)
	  2: low quota (<= warn_below_pct), highest remaining_pct first
	  3: exhausted quota (<= block_below_pct), lowest preference (highest remaining_pct first)
	"""
	prov = str(provider or "").strip().lower()
	q = quota if isinstance(quota, dict) else {}
	status = str(q.get("status") or "unknown").strip().lower()
	raw_rem = q.get("remaining_pct")
	rem = None
	if raw_rem is not None:
		try:
			rem = max(0.0, min(100.0, float(raw_rem)))
		except (TypeError, ValueError):
			rem = None
	locs = getattr(P, "LOCAL_PROVIDERS", ()) if local_providers is None else local_providers
	is_local = prov in locs

	if status == "exhausted":
		return (3, -(rem if rem is not None else 0.0), 0)
	if status == "low":
		return (2, -(rem if rem is not None else 0.0), 0)
	if status == "ok":
		return (0, -(rem if rem is not None else 50.0), 0)
	if is_local:
		return (0, -(rem if rem is not None else 100.0), 1 if rem is None else 0)
	return (1, 0.0, 0)


def rank_providers_by_quota(providers, quotas, local_providers=None):
	"""Return providers ordered by remaining quota preference (highest remaining first, exhausted last)."""
	qmap = quotas if isinstance(quotas, dict) else {}
	return sorted(providers, key=lambda p: provider_quota_rank_key(p, qmap.get(p), local_providers=local_providers))


def _provider_present(provider):
	"""Installed/reachable on this machine: local providers must answer (Ollama), cloud providers need their CLI or config dir."""
	try:
		if provider in getattr(P, "LOCAL_PROVIDERS", ()):
			return P.probe_ollama_models(timeout=0.5)[0] != "unavailable"
		return bool(P.detect_provider_available(provider))
	except Exception:
		return False


def check_delegation(provider, state_dir=None, config=None, general_settings=None, enabled_providers=None, now=None, force_refresh=False):
	"""Evaluate whether delegating work to PROVIDER is advisable given current quota & thresholds."""
	prov = str(provider or "").strip().lower()
	all_q = probe_all_providers(state_dir=state_dir, config=config, general_settings=general_settings, now=now, force_refresh=force_refresh)
	if prov not in all_q:
		return {"allowed": False, "provider": prov, "status": "unknown", "reason": f"unknown provider: {prov}", "alternatives": [], "ranked_providers": []}
	q = all_q[prov]
	th = q["thresholds"]
	# 10.8.1: without an enabled list only providers that are installed here (CLI / config dir, Ollama answering) are suggested
	full_pool = [p for p in (enabled_providers or [x for x in P.PROVIDERS if x == prov or _provider_present(x)]) if p in all_q]
	ranked_all = rank_providers_by_quota(full_pool, all_q)
	pool = [p for p in ranked_all if p != prov]
	alts = [p for p in pool if all_q[p]["status"] in ("ok", "unknown")]
	if not alts:
		alts = [p for p in pool if all_q[p]["status"] == "low"]

	if q["status"] == "exhausted" and th.get("skip_exhausted", True):
		reason = f"{prov} quota exhausted ({q['remaining_pct']}% {q['window']} <= {th['block_below_pct']}% threshold)"
		return {"allowed": False, "provider": prov, "status": "exhausted", "quota": q, "reason": reason, "alternatives": alts, "ranked_providers": ranked_all}
	if q["status"] == "low":
		reason = f"{prov} quota low ({q['remaining_pct']}% {q['window']} <= {th['warn_below_pct']}% warn threshold)"
		return {"allowed": True, "warning": True, "provider": prov, "status": "low", "quota": q, "reason": reason, "alternatives": alts, "ranked_providers": ranked_all}
	return {"allowed": True, "warning": False, "provider": prov, "status": q["status"], "quota": q, "reason": q["detail"], "alternatives": alts, "ranked_providers": ranked_all}


def main(argv=None):
	"""Command line entry point: show the quota status or record a provider's remaining quota."""
	args = list(sys.argv[1:] if argv is None else argv)
	_proj, state_dir, cfg = _resolve_project_and_config()
	gs = {}
	try:
		with open(os.path.join(state_dir, "general-settings.json"), encoding="utf-8") as f:
			gs = json.load(f)
	except Exception:
		pass

	if not args or args[0] in ("-h", "--help"):
		print("usage: provider_quota.py status [--json] | check <provider> [--json] | set <provider> --remaining-pct N [--window weekly|daily|5h] [--resets-at ISO] [--note TEXT] | clear <provider>")
		return 0

	cmd = args[0]
	as_json = "--json" in args
	force_refresh = "--refresh" in args
	if cmd == "status":
		res = probe_all_providers(state_dir=state_dir, config=cfg, general_settings=gs, force_refresh=force_refresh)
		if as_json:
			print(json.dumps(res, indent=2))
			return 0
		for pid, q in res.items():
			pct_txt = f"{q['remaining_pct']:.0f}% left" if q["remaining_pct"] is not None else "n/a"
			win_txt = f" ({q['window']})" if q["window"] else ""
			print(f"{pid:10s} [{q['status'].upper():9s}] {pct_txt:10s}{win_txt} | {q['source']} | {q['detail']}")
		return 0

	if cmd == "check" and len(args) >= 2:
		prov = args[1]
		enabled = gs.get("enabled_providers") if isinstance(gs, dict) else None
		chk = check_delegation(prov, state_dir=state_dir, config=cfg, general_settings=gs, enabled_providers=enabled, force_refresh=force_refresh)
		if as_json:
			print(json.dumps(chk, indent=2))
		else:
			alt_txt = f" -> prefer: {', '.join(chk['alternatives'])}" if chk["alternatives"] else ""
			print(f"{prov}: {chk['status'].upper()} (allowed={chk['allowed']}) — {chk['reason']}{alt_txt}")
		if not chk["allowed"]:
			return 2
		if chk.get("warning"):
			return 1
		return 0

	if cmd == "set" and len(args) >= 2:
		prov = args[1]
		rem = None
		win = "weekly"
		resets = ""
		note = ""
		i = 2
		while i < len(args):
			if args[i] == "--remaining-pct" and i + 1 < len(args):
				rem = args[i + 1]; i += 2
			elif args[i] == "--window" and i + 1 < len(args):
				win = args[i + 1]; i += 2
			elif args[i] == "--resets-at" and i + 1 < len(args):
				resets = args[i + 1]; i += 2
			elif args[i] == "--note" and i + 1 < len(args):
				note = args[i + 1]; i += 2
			else:
				i += 1
		ok, payload = save_quota_override(state_dir, prov, remaining_pct=rem, window=win, resets_at=resets, note=note, source="cli")
		if not ok:
			print(f"error: {payload}", file=sys.stderr)
			return 1
		print(f"{prov}: recorded {payload['remaining_pct']:.0f}% {payload['window']} remaining")
		return 0

	if cmd == "clear" and len(args) >= 2:
		ok, msg = clear_quota_override(state_dir, args[1])
		if not ok:
			print(f"error: {msg}", file=sys.stderr)
			return 1
		print(msg)
		return 0

	print("error: unknown subcommand (use status, check, set, clear)", file=sys.stderr)
	return 1


if __name__ == "__main__":
	sys.exit(main())
