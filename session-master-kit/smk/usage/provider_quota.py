#!/usr/bin/env python3
"""Provider token/quota availability probe & delegation guard for session-master-kit.

Zero-dependency Python 3.8+ module. Checks remaining provider quota before cross-provider delegation:
  1. Manual/CLI quota overrides stored in <state>/provider-quotas.json (auto-expires after resets_at)
  2. Optional user-configured CLI probe commands (config: provider_quotas.probe_commands.<provider>)
  3. The host's own signals, each read by its smk/providers/<id>.py: a live account snapshot (Provider.quota_live, comes before 1 and 2),
     then local usage files, logs and transcripts (Provider.quota_native; default: the recent transcript rate-limit error scan)
  4. Local rolling budget fallback: aggregates 24h & 7d usage from <state>/session-stats.jsonl
     against configured daily/weekly token or USD budgets (config: provider_quotas.budgets.<provider>).

CLI usage:
  python3 -I session-master-kit/provider_quota.py status [--json]
  python3 -I session-master-kit/provider_quota.py check <provider> [--json]   # exit 0=ok/unknown, 1=low, 2=blocked
  python3 -I session-master-kit/provider_quota.py set <provider> --remaining-pct N [--window weekly|daily|5h] [--resets-at ISO] [--note TEXT]
  python3 -I session-master-kit/provider_quota.py clear <provider>
  python3 -I session-master-kit/provider_quota.py retire-probe <provider>
"""
import contextlib
import contextvars
import copy
import hashlib
import json
import marshal
import math
import os
import re
import stat
import sys
import tempfile
import time

from smk.base import reuse
from smk.base import bounds
from smk.base import once
from smk.base import timefmt
from smk.base import platform_compat as PC
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_THRESHOLDS = {
	"warn_below_pct": 5.0,
	"block_below_pct": 2.0,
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
	"""Return the provider registry of this folder."""
	return _KL.providers(KIT_DIR)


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
_CACHE_ONLY_HERE = contextvars.ContextVar("smk_quota_cache_only", default=False)	# one call's override, not the process's
BACKGROUND = [False]	# a server that shows the last value: a slow live read runs beside the request
CACHE_ONLY_MAX_AGE = 1800.0


@contextlib.contextmanager
def cache_only_here():
	"""Cached results only for this thread's call; overlapping calls do not undo each other."""
	token = _CACHE_ONLY_HERE.set(True)
	try:
		yield
	finally:
		_CACHE_ONLY_HERE.reset(token)


def set_cache_only(on=True):
	"""Switch cache-only mode on or off for this process (no live quota probes while on)."""
	CACHE_ONLY[0] = bool(on)


def cache_only():
	"""Return True when quota probes must use cached results only (set in this process or by SMK_QUOTA_CACHE_ONLY=1)."""
	return CACHE_ONLY[0] or _CACHE_ONLY_HERE.get() or os.environ.get("SMK_QUOTA_CACHE_ONLY") == "1"


def _cache_limit(ttl):
	"""Return the maximum age in seconds of a usable cached result: `ttl`, or the longer cache-only limit in cache-only mode."""
	return max(float(ttl), CACHE_ONLY_MAX_AGE) if cache_only() else float(ttl)


def _resolve_project_and_config():
	"""Return (project dir, state dir, config dict) for the kit install or the env/cwd project."""
	proj =os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (P.env_project_dir() or os.getcwd())
	cfg = P.load_config(proj, KIT_DIR)
	return proj, P.state_dir(proj, cfg), cfg


_NUMBER = re.compile(r"\d+(\.\d+)?([eE][+-]?\d+)?")


def _parse_iso_epoch(val):
	"""Parse an ISO-8601 timestamp (or an epoch number) to epoch seconds; None when invalid, also for a number behind the year 9999."""
	if val is None or val == "":
		return None
	s = str(val).strip()
	if isinstance(val, (int, float)) or _NUMBER.fullmatch(s):
		try:
			number = float(val)
		except OverflowError:
			return None
		return number if abs(number) <= EPOCH_MAX else None
	moment = timefmt.parse_local(s) if s else None
	return moment if moment is not None and moment <= EPOCH_MAX else None	# with its offset a time of 9999 can lie behind it


def _fmt_epoch_iso(ts):
	"""Format epoch seconds as a local `YYYY-MM-DD HH:MM`; empty when invalid."""
	if not ts:
		return ""
	try:
		return timefmt.format_local(float(ts), "%Y-%m-%d %H:%M")
	except Exception:
		return ""


def _quotas_file(state_dir):
	"""Path of provider-quotas.json in the state folder."""
	return os.path.join(state_dir, "provider-quotas.json")


QUOTA_WINDOWS = ("5h", "daily", "weekly", "monthly", "rolling", "custom")
NOTE_MAX = 300
EPOCH_MAX = 253402300799	# 9999-12-31 23:59:59 UTC


def _usable(entry):
	"""False for a saved quota record whose percentage or reset time is no number in range."""
	if not isinstance(entry, dict):
		return True
	pct, reset, stated = entry.get("remaining_pct"), entry.get("resets_epoch"), str(entry.get("resets_at") or "").strip()
	if reset is None and _parse_iso_epoch(stated) is None and (_NUMBER.fullmatch(stated) or timefmt.parse_local(stated) is not None):
		return False
	return all(v is None or type(v) in (int, float) and 0 <= v <= high for v, high in ((pct, 100), (reset, EPOCH_MAX)))


def ignored_quotas(state_dir):
	"""Return one line per saved quota record that is not used."""
	try:
		with open(_quotas_file(state_dir), encoding="utf-8") as f:
			d = json.load(f)
		return ["quota record of %s is not used: record it again" % k for k, v in sorted(d.items()) if not _usable(v)]
	except Exception:
		return []


def load_quota_overrides(state_dir):
	"""Load manually/CLI recorded provider quota snapshots from <state>/provider-quotas.json."""
	if not state_dir:
		return {}
	path = _quotas_file(state_dir)
	try:
		with open(path, encoding="utf-8") as f:
			d = json.load(f)
		return {k: v for k, v in d.items() if _usable(v)} if isinstance(d, dict) else {}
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
		pct = float("nan") if isinstance(remaining_pct, bool) else float(remaining_pct)
	except (TypeError, ValueError, OverflowError):
		pct = float("nan")
	if not 0.0 <= pct <= 100.0:
		return False, "remaining_pct must be a number from 0 to 100"
	clean_win = str(window or "weekly").strip().lower()
	if clean_win not in QUOTA_WINDOWS:
		return False, "window must be one of " + ", ".join(QUOTA_WINDOWS)
	if len(str(note or "").strip()) > NOTE_MAX:
		return False, "note must be at most %d characters" % NOTE_MAX
	resets_epoch = _parse_iso_epoch(resets_at)
	if str(resets_at or "").strip() and (resets_epoch is None or not 0 <= resets_epoch <= EPOCH_MAX):
		return False, "resets_at must be an ISO date/time or an epoch number up to the year 9999"
	if resets_epoch is not None and resets_epoch < time.time():
		return False, "The reset time is in the past: enter a later date and time, or leave it empty"
	os.makedirs(state_dir, exist_ok=True)
	entry = {
		"remaining_pct": round(pct, 1),
		"window": clean_win,
		"resets_at": str(resets_at or "").strip(),
		"resets_epoch": resets_epoch,
		"note": str(note or "").strip(),
		"source": str(source or "manual").strip(),
		"updated_at": timefmt.format_local(),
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


def threshold_value(name, value):
	"""Return VALUE as the quota threshold NAME (a percentage with at most one decimal, or the switch), else raise ValueError."""
	if name == "skip_exhausted":
		if not isinstance(value, bool):
			raise ValueError("skip_exhausted must be true or false")
		return value
	if type(value) not in (int, float) or not bounds.PERCENT_MIN <= value <= bounds.PERCENT_MAX or round(value, 1) != value:
		raise ValueError("%s must be a number from 0 to 100 with at most one decimal" % name)
	return float(value)


def ignored_thresholds(config=None, general_settings=None):
	"""Return one line per configured or saved quota threshold that is invalid and therefore not used."""
	out = []
	for where, src in (("provider_quotas", (config or {}).get("provider_quotas")), ("quota_thresholds", (general_settings or {}).get("quota_thresholds"))):
		for name in DEFAULT_THRESHOLDS:
			if isinstance(src, dict) and src.get(name) is not None:
				try:
					threshold_value(name, src[name])
				except ValueError as ex:
					out.append("%s.%s is not used: %s" % (where, name, ex))
	got = resolve_thresholds(config, general_settings, clamp=False)
	if got["block_below_pct"] > got["warn_below_pct"]:
		out.append("quota threshold block_below_pct is above warn_below_pct: warn_below_pct is raised to it")
	return out


def resolve_thresholds(config=None, general_settings=None, *, clamp=True):
	"""Quota thresholds from the defaults, then the `provider_quotas` config, then the dashboard settings."""
	out = dict(DEFAULT_THRESHOLDS)
	for src in (
		(config or {}).get("provider_quotas") if isinstance(config, dict) else None,
		(general_settings or {}).get("quota_thresholds") if isinstance(general_settings, dict) else None,
	):
		if not isinstance(src, dict):
			continue
		for name in DEFAULT_THRESHOLDS:
			if src.get(name) is not None:
				try:
					out[name] = threshold_value(name, src[name])
				except ValueError:
					pass
	if clamp and out["block_below_pct"] > out["warn_below_pct"]:
		out["warn_below_pct"] = out["block_below_pct"]
	return out


class _UnreadableStats(dict):
	"""Zeroed usage of a session-stats file that exists but cannot be read: the usage is unknown, not zero."""
	unreadable = True


# The newest row of every session, kept between short processes so that each parses only the lines appended since the last one.
STATS_CACHE = "session-stats.latest"


def _latest_stats(rows, latest):
	"""Add ROWS to LATEST: (provider, session, kind, project) -> (time or None for now, whether the time comes from the start, row)."""
	for row in rows:
		if row.get("kind") == "archive_rollup":
			continue
		sid = row.get("file") or row.get("session") or row.get("session_id") or row.get("agent") or ""
		ts, by_start = _parse_iso_epoch(row.get("ts") or row.get("recorded_at") or row.get("mtime")), False
		if ts is None and row.get("start"):
			st_ts = _parse_iso_epoch(row.get("start"))
			if st_ts is not None:
				dur = 0.0
				try:
					dur = max(0.0, float(row.get("duration_s") or 0.0))
				except (TypeError, ValueError):
					dur = 0.0
				ts, by_start = st_ts + dur, True
		key = (str(row.get("provider") or ""), str(sid), str(row.get("kind") or ""), str(row.get("project_id") or "home"))
		prev = latest.get(key)
		if prev is None or prev[0] is None or ts is not None and ts >= prev[0]:	# a row without time never ends a dated one
			latest[key] = (ts, by_start, {k: v for k, v in row.items() if k not in UNUSED_FIELDS})
	return latest


# Large fields of a statistics row that neither the token sums nor the prices read.
UNUSED_FIELDS = frozenset(reuse.PACKED) | {"activities", "tools", "activity_hours", "reread"}


_LATEST = {}	# statistics file -> (its stamp and that of its cache, the latest rows): a service reads an unchanged file once


def _latest_stats_from_disk(state_dir, stats_path):
	"""`_latest_stats` of the whole file STATS_PATH: the lines read before, unchanged byte for byte, come from STATS_CACHE.
	The file is read a block and a line at a time, never held whole."""
	cache = os.path.join(state_dir, STATS_CACHE)
	stamp = reuse.stamp(stats_path, cache)
	kept = _LATEST.get(stats_path)
	if kept and kept[0] == stamp:
		return kept[1]
	seen, hashed, latest = 0, b"", {}
	try:
		with open(cache, "rb") as f:
			seen, hashed, latest = marshal.loads(f.read())
		if not all(len(k) == 4 and len(v) == 3 and isinstance(v[2], dict) for k, v in latest.items()):
			raise ValueError("not a cache of latest rows")
	except Exception:	# no cache yet, or one that cannot be read: the whole file is parsed
		seen, latest = 0, {}
	tail = []	# a line still being written is parsed for this answer and again next time
	with open(stats_path, "rb") as f:
		digest, left = hashlib.sha1(), seen
		while left and (chunk := f.read(min(left, 1 << 20))):
			digest.update(chunk)
			left -= len(chunk)
		if not seen or left or digest.digest() != hashed:
			seen, latest, digest = 0, {}, hashlib.sha1()
		f.seek(seen)
		end = seen

		def complete():
			"""The whole lines behind the part read before."""
			nonlocal end
			for raw in f:
				if not raw.endswith(b"\n"):
					tail.append(raw)
					return
				end += len(raw)
				digest.update(raw)
				yield raw

		_latest_stats(_json_rows(complete()), latest)
	if end > seen:
		temp = ""
		try:
			fd, temp = tempfile.mkstemp(dir=state_dir, prefix=STATS_CACHE + ".")	# two writers never share a file
			with os.fdopen(fd, "wb") as f:
				f.write(marshal.dumps((end, digest.digest(), latest)))
			PC.replace_atomic(temp, cache)
		except (OSError, ValueError):	# the cache only saves time
			with contextlib.suppress(OSError):
				os.remove(temp)
	latest = _latest_stats(_json_rows(tail), latest)
	if None not in stamp and stamp == reuse.stamp(stats_path, cache):	# both files are there and nothing was written meanwhile
		_LATEST[stats_path] = stamp, latest
	return latest


def _json_rows(lines):
	"""The JSON objects of the JSONL LINES (bytes); other lines are skipped."""
	for raw in lines:
		if raw.strip():
			try:
				row = json.loads(raw.strip().decode("utf-8"))
			except ValueError:
				continue
			if isinstance(row, dict):
				yield row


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
	try:
		if not stat.S_ISREG(os.stat(stats_path).st_mode):
			return _UnreadableStats(per)	# a folder or a pipe in its place is not "no usage"
	except FileNotFoundError:
		return per
	except OSError:
		return _UnreadableStats(per)
	try:
		if reuse.active():	# a long-lived process: the rows are kept in memory
			latest_by_session = _latest_stats(reuse.jsonl_rows(stats_path), {})
		else:
			latest_by_session = _latest_stats_from_disk(state_dir, stats_path)
	except Exception:
		return _UnreadableStats(per)

	for (prov_raw, _sid, _kind, _project), (ts, by_start, row) in latest_by_session.items():
		if ts is None:
			ts = now_ts
		elif by_start:
			ts = min(now_ts, ts)
		start = timefmt.parse_utc(str(row.get("start"))[:16], "%Y-%m-%dT%H:%M")
		if start is not None:
			ts = start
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
		names = row.get("unpriced") if row.get("est_usd") is not None else P.unpriced(row, pricing)
		P.mark_unpriced(per[prov], names, "unpriced_7d")
		if ts >= cut_24h:
			P.mark_unpriced(per[prov], names, "unpriced_24h")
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


def _shared_stats_usage(state_dir, config, now):
	"""`_collect_local_stats_usage` once per request (smk.base.once) while the statistics file and the prices are unchanged."""
	try:
		st = os.stat(os.path.join(state_dir or "", "session-stats.jsonl"))
		stamp = st.st_mtime_ns, st.st_size, st.st_ino, repr(config.get("pricing") if isinstance(config, dict) else None)
	except OSError:
		stamp = None
	def collect():
		return _collect_local_stats_usage(state_dir, config=config, now=now)

	# A long-running reader (within reuse.on) keeps the sums 60 s while the file is the same: the windows move with the time.
	return once.once(("stats", state_dir), stamp, lambda: copy.deepcopy(reuse.kept(("quota-usage", state_dir), stamp, collect, max_age=60)) if reuse.active() else collect())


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


_AUTH_ERROR = re.compile(
	r"\b(?:token[_ -]expired|(?:access |refresh )?token (?:has )?expired|not[_ -]logged[_ -]in|not signed in|"
	r"not authenticated|authentication required|please (?:log|sign) in|bad credentials|please run: gh auth login)\b|"
	r"(?:^|(?:http(?:/\d(?:\.\d)?)?|status(?:[_ ]?code)?|code|error|message)[\"']?[\s:=]+[\"']?)401\b|\b401\s+unauthorized\b",
	re.I | re.M)


def _auth_error(*parts):
	"""Match login diagnostics in quota replies without mistaking a usage count of 401 for an HTTP status."""
	return any(_AUTH_ERROR.search(str(part)) for part in parts if part)


def _saved_login(provider, source):
	"""Use the same account check when reading and when comparing under the file lock."""
	if source and P.provider(provider) and P.provider(provider).agent_quota_advisory(source, saved=True):
		return None
	return source


def _login_source(state_dir, provider):
	"""Return the source of the last unresolved sign-in failure, independent of the quota cache TTL."""
	if not state_dir:
		return None
	source = PC.state_files().read_json(os.path.join(state_dir, "provider-login-errors.json"), default={}, kind=dict).get(provider)
	return _saved_login(provider, source)


def login_warning(state_dir, provider):
	"""Return the cached reason to refuse a job, without running a probe."""
	source = _login_source(state_dir, provider)
	return P.provider(provider).login_required(source)["detail"] if source and P.provider(provider) else ""


def _update_login_source(state_dir, provider, expected, failed):
	"""Change only the refusal observed before probing. A missed write cannot confirm recovery."""
	def update(errors):
		"""Check the provider again under the file lock."""
		if _saved_login(provider, errors.get(provider)) != expected:
			raise OSError("the saved login failure changed during the check")
		if failed:
			errors[provider] = failed
		else:
			errors.pop(provider)
	P.locked_json_update(os.path.join(state_dir, "provider-login-errors.json"), update, hook=cache_only() and bool(failed))


def _probe_command(config, provider):
	"""Return the configured quota command for this provider, if any."""
	section = config.get("provider_quotas") if isinstance(config, dict) else None
	commands = section.get("probe_commands") if isinstance(section, dict) else None
	return commands.get(provider) if isinstance(commands, dict) else None


def retire_probe(state_dir, config, provider):
	"""Retire a removed custom command only after a new authenticated account reading for this provider."""
	prov = str(provider).strip().lower()
	pobj = P.provider(prov)
	if not pobj or _login_source(state_dir, prov) != "probe-cmd":
		return False, f"{prov}: no saved custom probe failure"
	if _probe_command(config, prov):
		return False, f"{prov}: the custom probe is still configured"
	if cache_only():
		return False, f"{prov}: retirement requires a live quota check"
	if not pobj.QUOTA_CACHE and prov != "claude":
		return False, f"{prov}: no account probe available. Restore the custom command and retry it."

	# A forced refresh may still return an earlier snapshot or fall back to local telemetry.
	# Account probes stamp their successful writes with the exact time supplied by the caller.
	name = pobj.QUOTA_CACHE[0] if pobj.QUOTA_CACHE else "claude-statusline.json"
	path = os.path.join(state_dir, name)
	previous = PC.state_files().read_json(path, default={}, kind=dict).get("fetched_at")
	now = time.time()
	probe = pobj.quota_live(_QUOTA, state_dir, config, now, force_refresh=True)
	# Worker token probes always run live and never write the shared display cache.
	live_worker = (probe or {}).get("source") == "github-cli-worker"
	if probe is None:
		probe, _ = pobj.quota_native(_QUOTA, state_dir, config, now, force_refresh=True)
	snapshot = PC.state_files().read_json(path, default={}, kind=dict)
	if pobj.QUOTA_CACHE:
		matches = snapshot.get("probe") == probe
	else:
		matches = snapshot.get("source") == (probe or {}).get("source") == "claude-usage"
	fresh_cache = matches and not snapshot.get("error") and previous != now and snapshot.get("fetched_at") == now
	if not probe or not probe.get("source") or probe.get("status") == "login_required" or not (live_worker or fresh_cache):
		return False, f"{prov}: no fresh account reading. The custom probe failure remains in effect."
	try:
		_update_login_source(state_dir, prov, "probe-cmd", None)
	except OSError as ex:
		return False, f"{prov}: could not retire the custom probe: {ex}"
	return True, f"{prov}: retired the custom probe after a fresh reading from {probe['source']}"


def _run_probe_command(cmd, timeout=5, provider=None):
	"""Run an optional user-configured quota probe command returning JSON or a percentage number."""
	if not cmd:
		return None
	try:
		# a string command runs through the platform shell (cmd.exe on Windows, which has no `sh`)
		proc = PC.run_shell_capture(cmd, timeout)
		if provider is not None and _auth_error(proc.stderr, proc.stdout):
			return provider.login_required("probe-cmd")
		if proc.returncode != 0:
			return None
		out = (proc.stdout or "").strip()
		if not out:
			return None
		if out.startswith("{"):
			d = json.loads(out)
			if not (isinstance(d, dict) and d.get("remaining_pct") is not None and math.isfinite(float(d["remaining_pct"]))):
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
			names = stats_entry.get("unpriced_7d" if win == "weekly" else "unpriced_24h") if "USD" in label else None
			amount = f"{label}: {used:.2f}/{float(lim):.2f}" if "USD" in label else f"{label}: {int(used):,}/{int(lim):,}"
			if names:	# only unpriced use has no used amount to show
				amount = f"{label}: {P.usd_text(used, names)}, budget {float(lim):.2f}" if used < 0.005 else f"{amount} ({P.usd_text(0, names)})"
			candidates.append((rem, win, amount))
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
	stats_all = _stats if _stats is not None else _shared_stats_usage(state_dir, config, now_ts)
	st = stats_all.get(prov) or {"tokens_24h": 0, "tokens_7d": 0, "usd_24h": 0.0, "usd_7d": 0.0, "sessions_7d": 0}
	unreadable = bool(getattr(stats_all, "unreadable", False))
	overrides = _overrides if _overrides is not None else load_quota_overrides(state_dir)

	probe = None
	recovered_note = ""
	pobj = P.provider(prov)
	blocked = _login_source(state_dir, prov) if pobj is not None else None
	# A live authenticated account snapshot (provider quota_live) supersedes local/manual snapshots when available.
	if blocked and cache_only():
		probe = pobj.login_required(blocked)
	elif pobj is not None and blocked != "probe-cmd":
		probe = pobj.quota_live(_QUOTA, state_dir, config, now_ts, force_refresh=force_refresh)
	# 1. Manual/CLI override (unless expired past resets_epoch)
	ov = overrides.get(prov)
	if probe is None and not blocked and isinstance(ov, dict) and ov.get("remaining_pct") is not None:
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
			if (isinstance(last, dict) and not cache.get("error") and not pobj.agent_quota_advisory(last.get("source"), saved=True)
			        and cache["fetched_at"] <= now_ts < (_parse_iso_epoch(last["resets_at"]) or 0)
			        and last["remaining_pct"] <= thresholds["block_below_pct"]):
				probe = dict(last, window=last.get("window", ""), source=last.get("source", "cache"), detail=last.get("detail", ""))
		except (OSError, ValueError, KeyError, TypeError):
			pass

	# 2. Optional user-configured CLI probe command
	command = _probe_command(config, prov)
	if probe is None and blocked in (None, "probe-cmd") and command and not cache_only():
		probe = _run_probe_command(command, provider=pobj)

	# 3. Provider-native quota signals (provider quota_native; unregistered providers: the recent rate-limit error scan).
	if probe is None and blocked != "probe-cmd":
		if pobj is not None:
			probe, recovered_note = pobj.quota_native(_QUOTA, state_dir, config, now_ts, force_refresh=force_refresh)
		else:
			probe = _probe_recent_rate_limit_errors(prov, now=now_ts)

	# Only a successful reading from the failed probe can clear its block. Never save raw diagnostics.
	if blocked and (not probe or probe["source"] != blocked):
		probe, recovered_note = pobj.login_required(blocked), ""
	if blocked == "probe-cmd" and not command:
		probe["detail"] = f"Custom quota command missing. Restore it or run `provider_quota.py retire-probe {prov}`."
	failed = probe["source"] if probe and probe.get("status") == "login_required" else None
	if state_dir and _saved_login(prov, failed) != blocked:
		try:
			_update_login_source(state_dir, prov, blocked, failed)
		except OSError:
			failed = _login_source(state_dir, prov) or blocked or failed
			probe, recovered_note = pobj.login_required(failed), ""
			probe["detail"] += " Could not update the saved login state. Retry the check."

	# 4. Local rolling budget fallback (session-stats.jsonl vs configured budgets)
	if probe is None and not unreadable:	# unreadable usage must not turn a budget into 100 % left
		probe = _probe_budget_fallback(prov, st, config=config)
	budget_unmeasured = bool(unreadable and probe is None and _probe_budget_fallback(prov, {"tokens_7d": 0, "tokens_24h": 0, "usd_7d": 0.0, "usd_24h": 0.0}, config=config))

	rem_pct = probe["remaining_pct"] if probe else None
	status = (probe or {}).get("status") or _classify(rem_pct, thresholds)
	default_detail = (
		"Local usage unreadable" if unreadable else
		f"7d local usage: {st['tokens_7d']:,} tok ({P.usd_text(st['usd_7d'], st.get('unpriced_7d'))})" if st["tokens_7d"] > 0 else "No quota signal recorded"
	)
	if recovered_note:
		default_detail = f"{recovered_note} · {default_detail}" if st["tokens_7d"] > 0 else recovered_note
	quota = {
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
		"budget_unmeasured": budget_unmeasured,
		"extra_detail": pobj.quota_extra(_QUOTA, state_dir, config, now_ts) if pobj is not None and not failed else "",
		"used_24h_tokens": None if unreadable else st["tokens_24h"],
		"used_7d_tokens": None if unreadable else st["tokens_7d"],
		"used_24h_usd": None if unreadable else st["usd_24h"],
		"used_7d_usd": None if unreadable else st["usd_7d"],
		"reading_at": probe.get("reading_at") if probe else None,
		"resets_epoch": (probe.get("resets_epoch") or _parse_iso_epoch(probe.get("resets_at"))) if probe else None,
		"has_override": bool(isinstance(ov, dict) and ov.get("remaining_pct") is not None),
		"thresholds": thresholds,
	}
	if not unreadable:
		for key, window in (("used_24h_unpriced", "unpriced_24h"), ("used_7d_unpriced", "unpriced_7d")):
			P.mark_unpriced(quota, st.get(window), key)
	return quota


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
				if not key.startswith("unpriced"):
					stats[pid][key] += usage.get(key, 0)
			for key in ("unpriced_24h", "unpriced_7d"):
				P.mark_unpriced(stats[pid], usage.get(key), key)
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

	if status == "login_required":
		return (4, 0.0, 0)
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
			if master in P.PROVIDERS and P.get_provider(master).AGENT_OPT_IN:
				if notes is not None:
					notes.append(f"{master}: enable delegation in the Providers settings first")
				return [], {}
			pool = [master]
	with cache_only_here():
		quotas = probe_all_providers(state, config or {}, settings, now=now, providers=pool)
	quotas = {pid: P.get_provider(pid).worker_quota(q) for pid, q in quotas.items()}
	usable = []
	for pid in dict.fromkeys(pool):
		q = quotas.get(pid, {})
		if q.get("status") == "login_required":
			if notes is not None:
				notes.append(f"{pid}: {q['detail']}")
			continue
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
	order = [p for p in dict.fromkeys(prefer) if p in ranked] + [p for p in ranked if p not in prefer]
	if backends is None:	# general work: a provider rated very_low is for tests, it is named after all others
		saved = settings.get("provider_rules") or {}
		order.sort(key=lambda p: (saved.get(p) or {}).get("complexity", P.provider(p).DEFAULT_RULE.get("complexity")) == "very_low")
	return order, quotas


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
		if P.get_provider(prov).AGENT_OPT_IN:
			return False, f"{prov}: enable delegation in the Providers settings first"
		if prov != master:
			return False, f"{prov} is not allowed for sessions and agents (the Providers settings follow the master provider {master} only)"
	elif prov not in listed:
		return False, f"{prov} is disabled in the Providers settings"
	if not P.detect_provider_available(prov):
		return False, f"{prov} is not installed on this machine"
	if quota is None:
		try:
			with cache_only_here():
				quota = probe_provider_quota(prov, state_dir=state_dir, config=config, general_settings=settings, now=now)
		except Exception:
			quota = None
			warning = login_warning(state_dir, prov)	# a saved sign-in or probe block needs no usage figures
			if warning:
				return False, f"{prov}: {warning}"
	if isinstance(quota, dict) and P.get_provider(prov).agent_quota_advisory(quota.get("source")):
		return True, ""
	if isinstance(quota, dict) and quota.get("status") == "login_required":
		return False, f"{prov}: {quota['detail']}"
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
	all_q = {pid: P.get_provider(pid).worker_quota(q) for pid, q in all_q.items()}
	if prov not in all_q:
		return {"allowed": False, "provider": prov, "status": "unknown", "reason": f"unknown provider: {prov}", "alternatives": [], "ranked_providers": []}
	q = all_q[prov]
	th = q["thresholds"]
	# 10.8.1: without an enabled list only providers that are installed here (CLI / config dir, local server answering) are suggested
	full_pool = [p for p in (enabled_providers or [x for x in P.provider_ids() if x == prov or _provider_present(x) and not P.get_provider(x).AGENT_OPT_IN]) if p in all_q]
	ranked_all = rank_providers_by_quota([p for p in full_pool if all_q[p]["status"] != "login_required"], all_q)
	pool = [p for p in ranked_all if p != prov]
	alts = [p for p in pool if all_q[p]["status"] in ("ok", "unknown")]
	if not alts:
		alts = [p for p in pool if all_q[p]["status"] == "low"]

	if q["status"] == "login_required":
		return {"allowed": False, "provider": prov, "status": q["status"], "quota": q, "reason": q["detail"], "alternatives": alts, "ranked_providers": ranked_all}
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
		print("usage: provider_quota.py status [--json] | check <provider> [--json] | set <provider> --remaining-pct N [--window weekly|daily|5h] [--resets-at ISO] [--note TEXT] | clear <provider> | retire-probe <provider>")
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

	if cmd == "retire-probe" and len(args) != 2:
		print("usage: provider_quota.py retire-probe <provider>", file=sys.stderr)
		return 1

	if cmd in ("clear", "retire-probe") and len(args) >= 2:
		ok, msg = retire_probe(state_dir, cfg, args[1]) if cmd == "retire-probe" else clear_quota_override(state_dir, args[1])
		if not ok:
			print(f"error: {msg}", file=sys.stderr)
			return 1
		print(msg)
		return 0

	print("error: unknown subcommand (use status, check, set, clear, retire-probe)", file=sys.stderr)
	return 1
