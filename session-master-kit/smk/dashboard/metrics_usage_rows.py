"""Metrics: stored usage rows of the transcripts and their cache."""
from itertools import chain
import json
import os
import re
import sys
import threading
import time

from smk.base import timefmt
from smk.dashboard import metrics_runs
from smk.dashboard import metrics_sqlite
from smk.dashboard import shared


_HOURLY_CACHE = {}
_USAGE_ROWS_CACHE = {}	# transcript path -> {"ino", "offset", "rows": {message id: (epoch, in, cache_creation, out, cache_read, model, cache_creation_1h, price_extra)}}
_USAGE_ROWS_LOCK = threading.Lock()
_USAGE_DISK = {"path": None, "saved_at": 0.0, "dirty": False}	# the copy of _USAGE_ROWS_CACHE in the state folder: loaded once per process
_USAGE_DISK_VERSION = 4
_READ_BLOCK = 1 << 20
_USAGE_SAVE_S = 300.0	# at most one write per this time after the first; a restart reads the bytes appended since from the transcripts


def _usage_project(row):
	"""Resolve a native message's working directory as in the project dashboard."""
	return shared.M.PROJECTS.of(row[3]) if getattr(shared.M, "PROJECTS", None) else "home"


def _usage_rows_path():
	"""Path of the saved transcript usage rows in the state folder; None while the module is unbound."""
	state = getattr(shared.bound("M"), "STATE", None)
	return os.path.join(state, "dashboard-usage-rows.json") if state else None


def _load_usage_rows():
	"""Fill the usage row cache from the state folder, once per process and state folder, so a restart parses only new transcript lines.

	A missing, damaged or older-format file is ignored: the transcripts are read again."""
	path = _usage_rows_path()
	with _USAGE_ROWS_LOCK:
		if not path or _USAGE_DISK["path"] == path:
			return
		_USAGE_DISK.update(path=path, saved_at=0.0, dirty=False)
		try:
			with open(path, encoding="utf-8") as f:
				data = json.load(f)
			if data["version"] != _USAGE_DISK_VERSION:
				return
			loaded = {p: {"ino": int(ino), "offset": int(offset), "rows": {mid: _stored_row(row) for mid, row in rows.items()}}
			          for p, (ino, offset, rows) in data["files"].items()}
			if any(len(row) != 8 for ent in loaded.values() for row in ent["rows"].values()):
				return
		except (OSError, ValueError, KeyError, TypeError, AttributeError):
			return
		for p, ent in loaded.items():
			_USAGE_ROWS_CACHE.setdefault(p, ent)


def _stored_row(row):
	"""The tuple of a saved row, the model name shared between rows."""
	if len(row) == 8 and type(row[5]) is str:
		row[5] = sys.intern(row[5])
	return tuple(row)


def _save_usage_rows():
	"""Write the usage row cache (token counts and message ids, no prompt text) to the state folder when it changed, at most every _USAGE_SAVE_S."""
	with _USAGE_ROWS_LOCK:
		path = _USAGE_DISK["path"]
		if not path or not _USAGE_DISK["dirty"] or 0 <= time.time() - _USAGE_DISK["saved_at"] < _USAGE_SAVE_S:
			return
		text = json.dumps({"version": _USAGE_DISK_VERSION, "files": {p: [e["ino"], e["offset"], e["rows"]] for p, e in _USAGE_ROWS_CACHE.items()}},
		                  separators=(",", ":"))
		_USAGE_DISK.update(saved_at=time.time(), dirty=False)
	try:
		metrics_sqlite._registry().write_atomic(path, text)
	except OSError:
		pass	# a read-only or full state folder costs only the faster start


def _claude_usage_rows(path, fmt=None, st=None):
	"""Usage rows of a transcript of the USAGE_LINE_FORMATS format FMT (None = the default format), first row per message id. Reads only
	bytes appended since the last call (complete lines); a shrunk or replaced file is read again from the start. ST = os.stat of the
	file by this request: a file which it shows as read to its end is not asked again.
	Serialized: the dashboard serves requests on several threads."""
	with _USAGE_ROWS_LOCK:
		ent = _USAGE_ROWS_CACHE.get(path) if st else None
		if ent and (ent["ino"], ent["offset"]) == (st.st_ino, st.st_size):
			return list(ent["rows"].values())
		return _claude_usage_rows_locked(path, fmt)


_PARSED_EVENTS_CACHE = {}


def _parsed_events(path, fmt, parser, st=None):
	"""Parsed transcript events of a format without usage lines, cached per path until the file, its mtime or its size changes.
	ST = os.stat of the file by this request: it can prove that nothing changed; before a new parse the file is asked again."""
	with _USAGE_ROWS_LOCK:
		hit = _PARSED_EVENTS_CACHE.get(path)
	if hit and st and hit[0] == (st.st_ino, st.st_mtime_ns, st.st_size, fmt):
		return hit[1]
	try:
		st = os.stat(path)
		key = (st.st_ino, st.st_mtime_ns, st.st_size, fmt)
	except OSError:
		return parser(path)
	if hit and hit[0] == key:
		return hit[1]
	# The hourly chart and agent context share these rows. Only a child launch needs tool arguments.
	events = []
	for event in parser(path):
		match event:
			case {"kind": "tool_use_only"}:
				continue
			case {"kind": "tool_result"} if not event.get("agent_id"):
				continue
			case {"kind": "request", "tool_uses": _}:
				event = event.copy()
				del event["tool_uses"]
		events.append(event)
	with _USAGE_ROWS_LOCK:
		_PARSED_EVENTS_CACHE[path] = (key, events)
	return events


_FORMATS = {}	# transcript path -> ((file, mtime, size), format)


def _transcript_format(path, st):
	"""The format of a transcript; the file is opened for it only when ST (os.stat of it by this request) differs from the last time."""
	key = (st.st_ino, st.st_mtime_ns, st.st_size)
	hit = _FORMATS.get(path)
	if hit and hit[0] == key:
		return hit[1]
	fmt = shared.P.detect_transcript_format(path)
	try:
		with open(path, "rb"):
			_FORMATS[path] = (key, fmt)
	except OSError:	# then it may be the default for a file that could not be read
		pass
	return fmt


def _evict_usage_rows(current_paths):
	"""10.8.1: drop cached transcripts that are no longer discovered (deleted/archived), so a long-running dashboard does not grow."""
	with _USAGE_ROWS_LOCK:
		for p in [p for p in _USAGE_ROWS_CACHE if p not in current_paths]:
			_USAGE_ROWS_CACHE.pop(p, None)
		for p in [p for p in _PARSED_EVENTS_CACHE if p not in current_paths]:
			_PARSED_EVENTS_CACHE.pop(p, None)
		for p in [p for p in list(_FORMATS) if p not in current_paths]:
			_FORMATS.pop(p, None)


def _claude_usage_rows_locked(path, fmt=None):
	"""Parse the lines appended to a transcript since the cached offset and return all cached usage rows; the caller holds the lock.

	Only complete lines are consumed; a truncated or replaced file resets the cache entry.
	"""
	st = os.stat(path)
	ent = _USAGE_ROWS_CACHE.get(path)
	if ent is None or ent["ino"] != st.st_ino or st.st_size < ent["offset"]:
		ent = {"ino": st.st_ino, "offset": 0, "rows": {}}
		_USAGE_ROWS_CACHE[path] = ent
	if st.st_size > ent["offset"]:
		with open(path, "rb") as f:
			f.seek(ent["offset"])
			rows = ent["rows"]
			for mid, ts, inp, cc, out, cr, model, hour, extra in metrics_sqlite._registry().provider_of_format(fmt).usage_rows(fmt, _new_lines(f, ent)):
				if mid not in rows:
					rows[mid] = (_iso_to_utc_epoch(ts), inp, cc, out, cr, sys.intern(model) if type(model) is str else model, hour, extra)
	return list(ent["rows"].values())


def _new_lines(f, ent):
	"""Yield the complete lines of F from its position, a block at a time (a new transcript of hundreds of MB is never held whole),
	and move the offset of ENT behind each block."""
	rest = []	# the pieces of a line that is longer than a block
	while chunk := f.read(_READ_BLOCK):
		end = chunk.rfind(b"\n")
		if end < 0:
			rest.append(chunk)
			continue
		data = b"".join((*rest, chunk[:end + 1]))
		rest = [chunk[end + 1:]]
		yield from data.splitlines()
		ent["offset"] += len(data)	# only once the block was taken: a failure in it is read again
		_USAGE_DISK["dirty"] = True


_iso_to_utc_epoch = timefmt.parse_utc


def _agent_context(events, contexts, launches, bindings, sid, provider=None):
	"""Bind a brief to the launched child by ID, independent of provider defaults or the parent model. Works on the normalized
	events of any format whose parser emits session_meta / agent_started events (include_agents=True); PROVIDER = the session's."""
	session_id = None
	row = {"kind": "agent", "provider": provider or shared.P.DEFAULT_PROVIDER}
	for ev in events:
		if ev["kind"] == "session_meta" and ev.get("session_id"):
			session_id = ev["session_id"]
			row["start"] = ev.get("ts")
		elif ev["kind"] == "agent_started" and ev.get("agent_id") and ev.get("agent_path"):
			# Child paths repeat between sessions. Only accept starts in the parent's own rollout.
			if session_id and (sid == session_id or sid.endswith("-" + session_id)):
				bindings[session_id, ev["agent_path"]] = dict(ev, provider=row["provider"])
		elif ev["kind"] == "turn_context":
			row.update(model=ev.get("model"), effort=ev.get("effort"))
		elif ev["kind"] == "request":
			row.update(model=ev.get("model"), effort=ev.get("effort"))
			fresh_in = sum(int(ev.get(k) or 0) for k in ("input", "cache_creation"))
			row["last_context"] = fresh_in + int(ev.get("cache_read") or 0)
			row["peak_context"] = max(row.get("peak_context", 0), row["last_context"])
			row["requests"] = row.get("requests", 0) + 1
			row["total_in"] = row.get("total_in", 0) + row["last_context"]
			row["output"] = row.get("output", 0) + int(ev.get("output") or 0)
			row["fresh"] = row.get("fresh", 0) + fresh_in + int(ev.get("output") or 0)
		elif ev["kind"] == "tool_result" and ev.get("agent_id"):
			args = ev.get("args") or {}
			match = re.search(r"(?:briefs|agent-status)/([\w.-]+)\.md\b", str(args.get("message") or args.get("prompt") or ""))
			name = match.group(1) if match else args.get("task_name")
			if name:
				launches[ev["agent_id"]] = name
	if session_id and row.get("model") and (sid == session_id or sid.endswith("-" + session_id)):
		contexts[session_id] = dict(row, agent_id=session_id)


def _store_usage_events(since):
	"""Return native usage events whose session folder belongs to the project or a registered copy."""
	if shared.bound("M") is None:
		return ()
	reg = metrics_sqlite._registry()
	roots = [r["folder"] for r in shared.M.PROJECTS.rows.values()] if getattr(shared.M, "PROJECTS", None) else [shared.M.PROJECT]
	copies = reg.PC.state_files().read_json(os.path.join(shared.M.STATE, "copies.json"), default={}, kind=dict)
	roots.extend(entry["path"] for entry in copies.values() if isinstance(entry, dict)
	             and isinstance(entry.get("path"), str) and "\0" not in entry["path"] and os.path.isabs(entry["path"]))
	belongs = {}
	events = []
	jobs = reg.PC.state_files().read_json(os.path.join(shared.M.STATE, "procs.json"), default=[], kind=list)
	stores = {}
	for job in jobs:
		run = job.get("agent_run") if isinstance(job, dict) else None
		if isinstance(run, dict) and isinstance(run.get("provider"), str) and isinstance(run.get("work"), str) and os.path.isabs(run["work"]):
			stores.setdefault(run.get("provider"), set()).add(run["work"])
	for provider in reg.iter_providers():
		seen = set()
		managed = (provider.managed_usage(work, since) for work in stores.get(provider.NAME, ()))
		for row in chain(provider.usage_events(since), chain.from_iterable(managed)):
			mid, _stamp, sid, cwd = row[:4]
			if not isinstance(cwd, str) or "\0" in cwd or not os.path.isabs(cwd):
				continue
			if cwd not in belongs:
				belongs[cwd] = any(reg.cwd_belongs(cwd, root) for root in roots)
			if belongs[cwd] and (sid, mid) not in seen:
				seen.add((sid, mid))
				events.append((provider.NAME, row))
	return tuple(events)


def _store_usage_totals(events, pricing, now=None):
	"""Summarize native usage per provider for the provider table and its rolling usage windows."""
	now = time.time() if now is None else now
	windows = (("all", float("inf")), ("24h", 86400), ("7d", 7 * 86400))
	totals = {key: {} for key, _ in windows}
	for provider, (_mid, stamp, sid, _cwd, model, inp, cc, out, cr, usd) in events:
		names = []
		if usd is None:
			names = metrics_sqlite._registry().unpriced(dict(model=model, provider=provider, input=inp, cache_creation=cc, output=out, cache_read=cr), pricing)
			usd = metrics_sqlite._registry().estimate_usd(dict(model=model, input=inp, cache_creation=cc, output=out, cache_read=cr, time=stamp), pricing)
		for key, length in windows:
			if not 0 <= now - stamp <= length:
				continue
			row = totals[key].setdefault(provider, dict(fresh=0, total_in=0, cache_read=0, est_usd=0.0, sessions=set()))
			row["fresh"] += inp + cc + out
			row["total_in"] += inp + cc + cr
			row["cache_read"] += cr
			row["est_usd"] += usd
			metrics_sqlite._registry().mark_unpriced(row, names)
			row["sessions"].add(sid)
	for by_provider in totals.values():
		for row in by_provider.values():
			row["sessions"] = len(row["sessions"])
	return totals


def _unique_usage_events(stats_rows, events):
	"""Keep native messages only for sessions without a transcript in the same provider and project."""
	known = set()
	for row in stats_rows:
		if row.get("kind") == "session" and row.get("model") not in metrics_sqlite._registry().synthetic_models():
			for key in metrics_runs._session_keys(row, metrics_runs._transcript_key(row.get("file")).rsplit("/", 1)[-1]):
				known.add((row.get("project_id", "home"), metrics_sqlite._registry().canonical_provider(row.get("provider")), key))
	return tuple((provider, row) for provider, row in events
	             if (_usage_project(row), provider, row[2]) not in known)
