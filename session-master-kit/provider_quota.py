#!/usr/bin/env python3
"""Provider token/quota availability probe & delegation guard for session-master-kit.

Zero-dependency Python 3.8+ module. Checks remaining provider quota before cross-provider delegation:
  1. Manual/CLI quota overrides stored in <state>/provider-quotas.json (auto-expires after resets_at)
  2. Optional user-configured CLI probe commands (config: provider_quotas.probe_commands.<provider>)
  3. The host's own signals, each read by its providers/<id>.py: a live account snapshot (Provider.quota_live, comes before 1 and 2),
     then local usage files, logs and transcripts (Provider.quota_native; default: the recent transcript rate-limit error scan)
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
import importlib.util
import json
import os
import re
import sys
import time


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
	"""Load providers/__init__.py of this folder as a private module, without writing bytecode."""
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = _KL.spec("smk_pq_providers", os.path.join(KIT_DIR, "providers", "__init__.py"))
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


P = _load_providers()


class _QuotaView(object):
	"""Attribute view of this module's globals: the QUOTA argument of the provider quota methods (patched helpers stay visible)."""

	def __getattr__(self, name):
		"""Return the module global NAME, or raise AttributeError."""
		try:
			return globals()[name]
		except KeyError:
			raise AttributeError(name)


_QUOTA = _QuotaView()

# 10.8.1: cache-only mode (hooks): no live CLI probes (provider CLIs, configured probe commands); cached results up to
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
	return proj, P.state_dir(proj, cfg), cfg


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
	if str(resets_at or "").strip() and resets_epoch is None:
		return False, "resets_at must be an ISO date/time or an epoch number"
	os.makedirs(state_dir, exist_ok=True)
	entry = {
		"remaining_pct": round(pct, 1),
		"window": clean_win,
		"resets_at": str(resets_at or "").strip(),
		"resets_epoch": resets_epoch,
		"note": str(note or "").strip()[:300],
		"source": str(source or "manual").strip(),
		"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
		"updated_epoch": time.time(),
	}
	try:
		P.locked_json_update(_quotas_file(state_dir), lambda data: data.__setitem__(prov, entry), hook=False)
	except OSError as ex:
		return False, f"quota not saved: {ex}"
	return True, entry


def clear_quota_override(state_dir, provider):
	"""Remove a recorded quota override for PROVIDER."""
	prov = str(provider or "").strip().lower()
	if prov not in P.PROVIDERS:
		return False, f"unknown provider: {prov}"
	if prov in load_quota_overrides(state_dir):
		os.makedirs(state_dir, exist_ok=True)
		try:
			P.locked_json_update(_quotas_file(state_dir), lambda data: (data.pop(prov, None), None)[1], hook=False)
		except OSError as ex:
			return False, f"quota not cleared: {ex}"
	return True, f"cleared quota override for {prov}"


RESERVE_STALE_HOURS = 24.0
_LOW_FORM = re.compile(r"^\s*(only|not|use)\s*:\s*(.+?)\s*$", re.I)


def parse_low_text(text):
	"""Split low-reserve instructions into the forms the scorer applies and the rest.

	Forms (one per line or separated by `;`): `only: art, video` (only these kinds of work may use the provider while it is low),
	`not: code` (these kinds may not), `use: PROVIDER or MODEL` (leave the provider and prefer the named one). Any other text has no
	effect on scoring; it is printed word for word in recommendations and briefs.
	Returns {"only": [...], "not": [...], "use": [...], "rest": [text left over]}."""
	out = {"only": [], "not": [], "use": [], "rest": []}
	for part in re.split(r"[;\n]+", str(text or "")):
		m = _LOW_FORM.match(part)
		if not m:
			if part.strip():
				out["rest"].append(part.strip())
			continue
		key, value = m.group(1).lower(), m.group(2)
		items = re.split(r"\s+or\s+", value, flags=re.I) if key == "use" else re.split(r",|\s+and\s+", value, flags=re.I)
		out[key] += [i.strip().lower() for i in items if i.strip()]
	return out


def reserve_rules(config=None, settings=None):
	"""Allowance reserves: {provider: {floor_pct, kinds, deny, use, text, hard_stop_pct, stale_hours, source}}.

	One setting per provider. The config section `provider_quotas.reserve.<provider>` (`floor_pct`, `kinds`, optional `hard_stop_pct`,
	`stale_hours`) is the default; the dashboard's Limits dialog (`provider_rules.<provider>.low_below_pct` and `low_instructions` in
	SETTINGS) replaces its floor and, when it has text, its kinds. A dashboard value without text and without a config entry has no
	effect. Entries that are not understood are ignored. Without any of them the result is empty and nothing changes."""
	section = (config or {}).get("provider_quotas") if isinstance(config, dict) else None
	raw = section.get("reserve") if isinstance(section, dict) else None
	rules = {}
	for prov, rule in (raw.items() if isinstance(raw, dict) else ()):
		if not isinstance(rule, dict) or str(prov).strip().lower() not in P.PROVIDERS:
			continue
		try:
			floor = max(0.0, min(100.0, float(rule["floor_pct"])))
			stop = rule.get("hard_stop_pct")
			stop = None if stop is None else max(0.0, min(100.0, float(stop)))
			stale = float(rule.get("stale_hours", RESERVE_STALE_HOURS))
		except (KeyError, TypeError, ValueError):
			continue
		kinds = rule.get("kinds") or []
		kinds = [kinds] if isinstance(kinds, str) else kinds
		rules[str(prov).strip().lower()] = dict(floor_pct=floor, hard_stop_pct=stop, stale_hours=stale, deny=[], use=[], text="",
		                                        kinds=[str(k).strip().lower() for k in kinds if str(k).strip()], source="config")
	dash = (settings or {}).get("provider_rules") if isinstance(settings, dict) else None
	for prov, own in (dash.items() if isinstance(dash, dict) else ()):
		prov = str(prov).strip().lower()
		if prov not in P.PROVIDERS or not isinstance(own, dict) or type(own.get("low_below_pct")) not in (int, float):
			continue
		text = str(own.get("low_instructions") or "").strip()
		rule = rules.get(prov)
		if not text and not rule:
			continue
		rule = rule or dict(floor_pct=0.0, hard_stop_pct=None, stale_hours=RESERVE_STALE_HOURS, kinds=[], deny=[], use=[], text="", source="")
		forms = parse_low_text(text)
		rule.update(floor_pct=max(0.0, min(100.0, float(own["low_below_pct"]))), text=text, source="dashboard")
		if text:
			rule.update(kinds=forms["only"], deny=forms["not"], use=forms["use"])
		rules[prov] = rule
	return rules


def _reset_text(quota, now):
	"""Return ", resets in N days" for the reset time of a QUOTA snapshot, else ", no reset time known"."""
	epoch = _parse_iso_epoch((quota or {}).get("resets_epoch") or (quota or {}).get("resets_at"))
	if epoch is None or epoch <= now:
		return ", no reset time known"
	days = (epoch - now) / 86400.0
	if days < 1:
		return ", resets in %d hours" % max(1, round(days * 24))
	days = int(round(days))
	return ", resets in %d day%s" % (days, "" if days == 1 else "s")


def reserve_state(provider, quota, rule, now):
	"""Return (state, note): "low" (fresh reading below the floor), "ok", or "unsure" with the reason when the reading is missing,
	older than the rule's `stale_hours`, or already past its reset (the reserve is then not applied)."""
	q = quota if isinstance(quota, dict) else {}
	rem = q.get("remaining_pct")
	if rem is None:
		return "unsure", f"{provider}: no allowance reading, reserve not applied"
	reading = _parse_iso_epoch(q.get("reading_at"))
	if reading is not None and now - reading > rule["stale_hours"] * 3600:
		return "unsure", f"{provider}: reading is {int((now - reading) // 3600)} hours old, reserve not applied"
	epoch = _parse_iso_epoch(q.get("resets_epoch") or q.get("resets_at"))
	if epoch is not None and epoch <= now:
		return "ok", ""
	return ("low" if rem < rule["floor_pct"] else "ok"), ""


def reserve_check(provider, quota, config=None, kind=None, now=None, rules=None):
	"""Return (eligible, note) for a job of KIND on PROVIDER under the reserve rules (RULES, else those of CONFIG).

	A provider below its floor is not eligible for general jobs, while a job of a designated kind (`only:`) stays eligible above the
	hard stop; `not:` excludes only the listed kinds; `use:` excludes every kind; free text alone excludes nothing. A missing, stale or
	already reset reading never excludes a provider: the note says so instead. Without a rule: (True, "")."""
	prov = str(provider or "").strip().lower()
	rule = (reserve_rules(config) if rules is None else rules).get(prov)
	if not rule:
		return True, ""
	now = time.time() if now is None else float(now)
	state, note = reserve_state(prov, quota, rule, now)
	if state != "low":
		return True, note
	q = quota if isinstance(quota, dict) else {}
	rem = q["remaining_pct"]
	kind = str(kind or "").strip().lower()
	head = f"{prov}: {rem:g}% left, below {rule['floor_pct']:g}%"
	if kind and kind in rule["deny"]:
		return False, f"{head}, not for {kind} work"
	if rule["kinds"]:
		if kind in rule["kinds"]:
			stop = rule["hard_stop_pct"] if rule["hard_stop_pct"] is not None else resolve_thresholds(config)["block_below_pct"]
			return rem > stop, ("" if rem > stop else f"{prov}: {rem:g}% left, at or below the hard stop of {stop:g}%")
		return False, f"{prov}: {rem:g}% reserved for {', '.join(rule['kinds'])}{_reset_text(q, now)}"
	if rule["use"]:
		return False, f"{head}, use {' or '.join(rule['use'])}"
	if rule["deny"] or (rule["text"] and rule["source"] == "dashboard"):
		return True, ""
	return False, f"{prov}: {rem:g}% reserved for nothing else{_reset_text(q, now)}"


def low_line(provider, quota, rules, now):
	"""Return the line that quotes the low-reserve instructions word for word while PROVIDER is below its floor, else ""."""
	rule = (rules or {}).get(provider)
	if not rule or not rule.get("text") or reserve_state(provider, quota, rule, now)[0] != "low":
		return ""
	return f"{provider} is low ({quota['remaining_pct']:g}% left, below {rule['floor_pct']:g}%), low-reserve instructions: {rule['text']}"


def low_view(provider, quota, config, settings, now=None):
	"""Return {"low_below_pct", "low_now"} of PROVIDER for the dashboard: the effective floor and a short "low now: 8 % left" mark."""
	rule = reserve_rules(config, settings).get(provider)
	if not rule:
		return {"low_below_pct": None, "low_now": ""}
	now = time.time() if now is None else float(now)
	low = reserve_state(provider, quota, rule, now)[0] == "low"
	return {"low_below_pct": rule["floor_pct"], "low_now": "low now: %g %% left" % quota["remaining_pct"] if low else ""}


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
	per = {p: {"tokens_24h": 0, "tokens_7d": 0, "usd_24h": 0.0, "usd_7d": 0.0, "sessions_7d": 0} for p in P.provider_ids()}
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


def _probe_recent_rate_limit_errors(provider, now=None, lookback_seconds=3600):
	"""Scan recent local transcript tails for active rate-limit/quota-exhausted error markers."""
	now_ts = time.time() if now is None else float(now)
	cut = now_ts - lookback_seconds
	pobj = P.provider(str(provider or "").strip().lower())
	candidates = pobj.rate_limit_paths(now_ts) if pobj is not None else []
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
				err_text = pobj.quota_error(d)
				if err_text == "":	# a successful answer newer than any earlier rate limit: the quota recovered
					break
				if err_text is None:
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
		# a string command runs through the platform shell (cmd.exe on Windows, which has no `sh`)
		proc = PC.run_shell_capture(cmd, timeout)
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
	pobj = P.provider(prov)
	# A live authenticated account snapshot (provider quota_live) supersedes local/manual snapshots when available.
	if pobj is not None:
		probe = pobj.quota_live(_QUOTA, state_dir, config, now_ts, force_refresh=force_refresh)
	# 1. Manual/CLI override (unless expired past resets_epoch)
	ov = overrides.get(prov)
	if probe is None and isinstance(ov, dict) and ov.get("remaining_pct") is not None:
		re_ep = _parse_iso_epoch(ov.get("resets_epoch") or ov.get("resets_at"))
		try:
			value = float(ov["remaining_pct"])
		except (TypeError, ValueError):
			value = None
		if value is not None and (not re_ep or re_ep > now_ts):
			rem = round(max(0.0, min(100.0, value)), 1)
			win = str(ov.get("window") or "weekly")
			note = str(ov.get("note") or "").strip()
			probe = {
				"remaining_pct": rem,
				"window": win,
				"resets_at": str(ov.get("resets_at") or ""),
				"source": str(ov.get("source") or "manual"),
				"reading_at": ov.get("updated_epoch"),
				"resets_epoch": re_ep,
				"detail": note or f"{rem:.0f}% {win} remaining (recorded {ov.get('updated_at') or ''})".strip(),
			}

	# A stale balance cannot authorize work, but a recorded block with a future reset still applies.
	if probe is None and cache_only() and pobj is not None and pobj.QUOTA_CACHE:
		try:
			with open(os.path.join(state_dir, pobj.QUOTA_CACHE[0]), encoding="utf-8") as f:
				cache = json.load(f)
			last = cache["probe"]
			if (not cache.get("error") and cache["fetched_at"] <= now_ts < (_parse_iso_epoch(last["resets_at"]) or 0)
			        and last["remaining_pct"] <= thresholds["block_below_pct"]):
				probe = dict(last, window=last.get("window", ""), source=last.get("source", "cache"), detail=last.get("detail", ""))
		except (OSError, ValueError, KeyError, TypeError):
			pass

	# 2. Optional user-configured CLI probe command
	if probe is None and isinstance(config, dict) and not cache_only():
		pq_cfg = config.get("provider_quotas")
		cmds = pq_cfg.get("probe_commands") if isinstance(pq_cfg, dict) else None
		if isinstance(cmds, dict) and cmds.get(prov):
			probe = _run_probe_command(cmds.get(prov))

	# 3. Provider-native quota signals (provider quota_native; unregistered providers: the recent rate-limit error scan).
	if probe is None:
		if pobj is not None:
			probe, recovered_note = pobj.quota_native(_QUOTA, state_dir, config, now_ts, force_refresh=force_refresh)
		else:
			probe = _probe_recent_rate_limit_errors(prov, now=now_ts)

	# 4. Local rolling budget fallback (session-stats.jsonl vs configured budgets)
	if probe is None:
		probe = _probe_budget_fallback(prov, st, config=config)

	rem_pct = probe["remaining_pct"] if probe else None
	status = (probe or {}).get("status") or _classify(rem_pct, thresholds)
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
		"source": probe["source"] if probe else (((pobj.QUOTA_SOURCE if pobj is not None else "") or "local-stats") if recovered_note else "local-stats"),
		"detail": probe["detail"] if probe else default_detail,
		"unknown_label": probe.get("unknown_label", "") if probe else (pobj.QUOTA_UNKNOWN_LABEL if pobj is not None else ""),
		"plan": (probe.get("plan") or "") if probe else "",
		"windows": (probe.get("windows") or []) if probe else [],
		"recovered_note": recovered_note,
		"extra_detail": pobj.quota_extra(_QUOTA, state_dir, config, now_ts) if pobj is not None else "",
		"used_24h_tokens": st["tokens_24h"],
		"used_7d_tokens": st["tokens_7d"],
		"used_24h_usd": st["usd_24h"],
		"used_7d_usd": st["usd_7d"],
		"reading_at": probe.get("reading_at") if probe else None,
		"resets_epoch": (probe.get("resets_epoch") or _parse_iso_epoch(probe.get("resets_at"))) if probe else None,
		"has_override": bool(isinstance(ov, dict) and ov.get("remaining_pct") is not None),
		"thresholds": thresholds,
	}


def probe_all_providers(state_dir=None, config=None, general_settings=None, now=None, force_refresh=False, providers=None, usage_stats=None, measured_usage=False):
	"""Probe quota status for every known provider (10.8.1: or only PROVIDERS, e.g. the enabled ones)."""
	now_ts = time.time() if now is None else float(now)
	if state_dir is None or config is None:
		_proj, def_state, def_cfg = _resolve_project_and_config()
		state_dir = state_dir or def_state
		config = config if config is not None else def_cfg
	stats = (_collect_local_stats_usage(state_dir, config=config, now=now_ts) if not measured_usage else
	         {p: dict(tokens_24h=0, tokens_7d=0, usd_24h=0.0, usd_7d=0.0, sessions_7d=0) for p in P.provider_ids()})
	for pid, usage in (usage_stats or {}).items():
		if pid in stats:
			for key in stats[pid]:
				stats[pid][key] += usage.get(key, 0)
	overrides = load_quota_overrides(state_dir)
	known = P.provider_ids()
	pool = [p for p in (providers if providers is not None else known) if p in known]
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


def cached_order(state, config, settings, master=None, backends=None, now=None, kind=None, notes=None):
	"""Return usable providers and their snapshots in quota order. Helper backends have their own installation and enablement checks.

	With `provider_quotas.reserve` configured, providers below their floor are left out for jobs of KIND (None = general work) and one
	line per excluded or doubtful provider is appended to the list NOTES."""
	pool = backends
	if pool is None:
		pool = [p for p in settings.get("enabled_providers") or [] if p in P.PROVIDERS]
		if settings.get("follow_master_only", True) or not pool:
			pool = [master]
	prev = CACHE_ONLY[0]
	try:
		set_cache_only()
		quotas = probe_all_providers(state, config or {}, settings, now=now, providers=pool)
	finally:
		set_cache_only(prev)
	usable = []
	for pid in dict.fromkeys(pool):
		q = quotas.get(pid, {})
		if q.get("status") == "exhausted":
			continue
		if backends is not None or pid == master or provider_usable(pid, state, config, settings, master, quota=q, reserve=False)[0]:
			usable.append(pid)
	rules = reserve_rules(config, settings)
	prefer = []
	if rules:
		now_ts = time.time() if now is None else now
		kept = []
		for pid in usable:
			ok, note = reserve_check(pid, quotas.get(pid), config, kind, now_ts, rules)
			quoted = low_line(pid, quotas.get(pid), rules, now_ts)
			for line in (note, quoted):
				if line and notes is not None:
					notes.append(line)
			if ok:
				kept.append(pid)
			elif rules[pid]["use"]:
				prefer += [t for t in rules[pid]["use"] if t in P.PROVIDERS] + \
				          [P.infer_provider_from_model(t) for t in rules[pid]["use"] if t not in P.PROVIDERS]
		usable = kept
	ranked = rank_providers_by_quota(usable, quotas)
	return [p for p in dict.fromkeys(prefer) if p in ranked] + [p for p in ranked if p not in prefer], quotas


def quota_label(pid, quotas):
	"""Describe the cached remaining allowance without inventing a percentage."""
	pct = quotas.get(pid, {}).get("remaining_pct")
	if pct is not None:
		return f"{pct:g}% remaining"
	return "local" if pid in P.LOCAL_PROVIDERS else "quota unknown"


def _provider_present(provider):
	"""Installed/reachable on this machine: local providers must answer, cloud providers need their CLI or config dir."""
	try:
		if provider in getattr(P, "LOCAL_PROVIDERS", ()):
			return P.local_models(provider, timeout=0.5)[0] != "unavailable"
		return bool(P.detect_provider_available(provider))
	except Exception:
		return False


def provider_usable(provider, state_dir=None, config=None, general_settings=None, master_provider=None, now=None, quota=None, kind=None, reserve=True):
	"""Return (True, "") when PROVIDER can run work now, else (False, reason). The one decision behind tasks bound to a provider.

	Checks, in order: known provider; allowed by the Providers settings (follow-master-only: only the master's provider; an explicit list:
	only the listed providers); installed here (CLI or config dir, no network call); quota not used up (cached or local snapshot only, never a
	live probe; missing quota data does not block). QUOTA is an already probed quota dict of the provider.
	"""
	prov = str(provider or "").strip().lower()
	if prov not in P.PROVIDERS:
		return False, f"unknown provider: {prov or '(none)'}"
	if state_dir is None or config is None:
		_proj, def_state, def_cfg = _resolve_project_and_config()
		state_dir = state_dir or def_state
		config = config if config is not None else def_cfg
	settings = general_settings if general_settings is not None else P.saved_settings(state_dir, config)
	listed = [p for p in (settings.get("enabled_providers") or []) if p in P.PROVIDERS]
	if settings.get("follow_master_only", True) or not listed:
		master = str(master_provider or "").strip().lower()
		if master not in P.PROVIDERS:
			master = P.env_provider_hint() or P.DEFAULT_PROVIDER
		if prov != master:
			return False, f"{prov} is not allowed for sessions and agents (the Providers settings follow the master provider {master} only)"
	elif prov not in listed:
		return False, f"{prov} is disabled in the Providers settings"
	if not P.detect_provider_available(prov):
		return False, f"{prov} is not installed on this machine"
	if quota is None:
		prev = CACHE_ONLY[0]
		CACHE_ONLY[0] = True
		try:
			quota = probe_provider_quota(prov, state_dir=state_dir, config=config, general_settings=settings, now=now)
		except Exception:
			quota = None
		finally:
			CACHE_ONLY[0] = prev
	if isinstance(quota, dict) and quota.get("status") == "exhausted" and (quota.get("thresholds") or DEFAULT_THRESHOLDS).get("skip_exhausted", True):
		return False, f"{prov} quota is used up ({quota.get('detail') or 'no quota left'})"
	ok, note = reserve_check(prov, quota, config, kind, now, reserve_rules(config, settings)) if reserve else (True, "")
	if not ok:
		return False, f"{prov} allowance is held back: {note.split(': ', 1)[-1]}"
	return True, ""


def check_delegation(provider, state_dir=None, config=None, general_settings=None, enabled_providers=None, now=None, force_refresh=False):
	"""Evaluate whether delegating work to PROVIDER is advisable given current quota & thresholds."""
	prov = str(provider or "").strip().lower()
	all_q = probe_all_providers(state_dir=state_dir, config=config, general_settings=general_settings, now=now, force_refresh=force_refresh)
	if prov not in all_q:
		return {"allowed": False, "provider": prov, "status": "unknown", "reason": f"unknown provider: {prov}", "alternatives": [], "ranked_providers": []}
	q = all_q[prov]
	th = q["thresholds"]
	# 10.8.1: without an enabled list only providers that are installed here (CLI / config dir, local server answering) are suggested
	full_pool = [p for p in (enabled_providers or [x for x in P.provider_ids() if x == prov or _provider_present(x)]) if p in all_q]
	ranked_all = rank_providers_by_quota(full_pool, all_q)
	pool = [p for p in ranked_all if p != prov]
	alts = [p for p in pool if all_q[p]["status"] in ("ok", "unknown")]
	if not alts:
		alts = [p for p in pool if all_q[p]["status"] == "low"]

	if q["status"] == "exhausted" and th.get("skip_exhausted", True):
		why = f"{q['remaining_pct']}% {q['window']} <= {th['block_below_pct']}% threshold" if q["remaining_pct"] is not None else q["detail"]
		reason = f"{prov} quota exhausted ({why})"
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
