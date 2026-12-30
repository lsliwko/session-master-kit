"""Transcripts: provider formats, project fit, tail readers and the parsing of a record."""
import json
import os
import re

from smk.base import timefmt
from .protocol import protocol_owner
from .registry import DEFAULT_PROVIDER, iter_providers, providers


def provider_of_format(fmt):
	"""Return the provider that writes the transcript format FMT (the DEFAULT_TRANSCRIPT provider for an unknown format)."""
	for p in providers():
		if fmt in p.TRANSCRIPT_FORMATS:
			return p
	return next((p for p in providers() if p.DEFAULT_TRANSCRIPT), None)


# path -> ((file stamp, provider order), format) of the files whose records named their format: not opened again while unchanged
_FORMATS = {}
_FORMATS_MOST = 4096


def _stamp(st):
	return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def detect_transcript_format(path):
	"""Sniff the transcript file format: the format name a provider recognises in the file, else the default transcript format."""
	provs = sorted(providers(), key=lambda p: p.SNIFF_PRIORITY)
	for p in provs:
		fmt = p.sniff_path(path)
		if fmt:
			return fmt
	order = tuple(map(id, provs))
	try:
		stamp = _stamp(os.stat(path))
		kept = _FORMATS.get(path)
		if kept is not None and kept[0] == (stamp, order):
			return kept[1]
		with open(path, encoding="utf-8", errors="replace") as f:
			for _ in range(10):
				line = f.readline()
				if not line:
					break
				line = line.strip()
				if not line:
					continue
				r = json.loads(line)
				if not isinstance(r, dict):
					continue
				for p in provs:
					fmt = p.sniff_record(r)
					if fmt:
						if _stamp(os.fstat(f.fileno())) == stamp:
							if len(_FORMATS) >= _FORMATS_MOST:
								_FORMATS.clear()
							_FORMATS[path] = ((stamp, order), fmt)
						return fmt
	except Exception:
		pass
	dflt = provider_of_format(None)
	return dflt.TRANSCRIPT_FORMATS[0] if dflt is not None and dflt.TRANSCRIPT_FORMATS else DEFAULT_PROVIDER


def provider_id_of_format(fmt):
	"""Return the id of the provider that writes the transcript format FMT (DEFAULT_PROVIDER when no provider is loaded)."""
	p = provider_of_format(fmt)
	return p.NAME if p is not None else DEFAULT_PROVIDER


def provider_of_transcript(path):
	"""Map the transcript file format to the provider id that wrote it."""
	return provider_id_of_format(detect_transcript_format(path))


def has_event_parser(fmt):
	"""True when the provider of the transcript format FMT turns it into normalized events (Provider.EVENT_FORMATS)."""
	p = provider_of_format(fmt)
	return bool(p) and fmt in p.EVENT_FORMATS


def parse_transcript(fmt, path, include_timing=False, include_agents=False):
	"""Return the normalized events of the transcript PATH of format FMT (Provider.parse_events), or [] for a format without a parser."""
	if not has_event_parser(fmt):
		return []
	return provider_of_format(fmt).parse_events(fmt, path, include_timing=include_timing, include_agents=include_agents)


def has_usage_lines(fmt):
	"""True when the token usage of the transcript format FMT is read line by line (Provider.USAGE_LINE_FORMATS, usage_rows)."""
	p = provider_of_format(fmt)
	return bool(p) and fmt in p.USAGE_LINE_FORMATS


def record_items(record):
	"""Return the readable parts of a transcript record from the first provider that knows its shape (Provider.record_items), else None."""
	for p in sorted(iter_providers(), key=lambda p: p.SNIFF_PRIORITY):
		items = p.record_items(record)
		if items is not None:
			return items
	return None


def is_agent_transcript(path, first=None):
	"""True when a provider recognises the transcript PATH (FIRST = its first record, when known) as one of a sub-agent."""
	return any(p.is_agent_transcript(path, first) for p in iter_providers())


def agent_transcript_path(main_path, session_id, agent_id):
	"""Return the existing transcript of the sub-agent AGENT_ID started from the main transcript MAIN_PATH, or ""."""
	return next(filter(None, (p.agent_transcript_path(main_path, session_id, agent_id) for p in iter_providers())), "")


def transcript_agent_id(path):
	"""Return the sub-agent id the transcript file name PATH carries (Provider.transcript_agent_id), or ""."""
	return next(filter(None, (p.transcript_agent_id(path) for p in iter_providers())), "")


def transcript_read_paths(path, agent):
	"""Return the paths that the read tools of an agent's own transcript named (Provider.transcript_read_paths), or []."""
	return next(filter(None, (p.transcript_read_paths(path, agent) for p in iter_providers())), [])


def hook_agent_id(data):
	"""Return the sub-agent id of the normalised hook payload DATA (Provider.hook_agent_id of the provider owning its protocol), or ""."""
	owner = protocol_owner(data.get("_protocol")) if isinstance(data, dict) else None
	return (owner.hook_agent_id(data) if owner else "") or ""


def has_session_prefix(key):
	"""True when the session key KEY starts with a prefix all sessions of its host share (Provider.SESSION_KEY_PREFIX)."""
	return any(p.SESSION_KEY_PREFIX and key.startswith(p.SESSION_KEY_PREFIX) for p in iter_providers())


def is_session_key(key, session_id):
	"""True when the transcript key KEY belongs to the session SESSION_ID: equal, or a prefixed key that ends in "-<session id>"."""
	return bool(session_id) and (key == session_id or (key.endswith(f"-{session_id}") and has_session_prefix(key)))


def _inclusive_input(inp, cached):
	"""10.8.1: Codex `input_tokens` and Gemini `input` (promptTokenCount) already INCLUDE the cached part (cached <= input). Returns
	(context tokens, uncached input). A record with cached > input is treated as separate counts (input + cached)."""
	inp, cached = int(inp or 0), int(cached or 0)
	if cached <= inp:
		return inp, inp - cached
	return inp + cached, inp


def _records_newest_first(path, prov, fmt, nbytes):
	"""Yield the records of the transcript PATH (format FMT of provider PROV), newest first; nothing when it cannot be read.

	The file is read as JSON lines of the last NBYTES.
	"""
	try:
		with open(path, "rb") as fh:
			fh.seek(0, 2)
			size = fh.tell()
			fh.seek(max(0, size - nbytes))
			lines = [line.decode("utf-8", "replace") for line in fh.read().split(b"\n")]	# U+2028 is text inside a JSON line
	except OSError:
		return
	for line in reversed(lines):
		try:
			r = json.loads(line)
		except Exception:
			continue
		if isinstance(r, dict):
			yield r


def context_over_since(path, limit, main_only=True, nbytes=8388608):
	"""UTC epoch seconds of the first request of the newest unbroken run of requests with a context >= LIMIT tokens, or None.

	A compaction or a request below LIMIT ends the run. None: the last request is below LIMIT, or the transcript has no usable record.
	"""
	fmt = detect_transcript_format(path)
	prov = provider_of_format(fmt)
	since = None
	if prov is None:
		return None
	try:
		for r in _records_newest_first(path, prov, fmt, nbytes):
			ctx = prov.ctx_from_record(fmt, r, main_only)
			if ctx is None:
				continue
			if ctx[0] < limit:
				break
			ts = prov.ts_from_record(fmt, r, main_only)
			if ts and ts[0]:
				since = ts[0]
	except Exception:
		pass
	return since


def _last_record(path, fn, nbytes, default, main_only=False, tail=True, fmt=None):
	"""Run the provider's record function FN ("ctx_from_record", ...) over the newest records of the transcript PATH, newest first.

	The first record for which it returns a 1-tuple gives the answer; DEFAULT when none does or the file cannot be read.
	"""
	fmt = fmt or detect_transcript_format(path)
	prov = provider_of_format(fmt)
	if prov is None:
		return default
	f = getattr(prov, fn)	# one of the Provider.*_from_record methods
	try:
		for r in _records_newest_first(path, prov, fmt, nbytes):
			res = f(fmt, r, main_only)
			if res is not None:
				return res[0]
	except Exception:
		pass
	return default


def last_context_tokens(path, main_only=False, nbytes=524288):
	"""Return the last request's total context tokens (input + cache_read + cache_creation) for any provider."""
	return _last_record(path, "ctx_from_record", nbytes, 0, main_only)


def last_model(path, main_only=True, nbytes=262144, fmt=None):
	"""Return the last real request's model id or "". Pass the known format FMT to skip reading the transcript header."""
	return _last_record(path, "model_from_record", nbytes, "", main_only, fmt=fmt)


def _iso_to_epoch(s):
	"""UTC transcript timestamp at second precision."""
	if not isinstance(s, str):
		return None
	# Drop fractional seconds of any length, but keep the offset for conversion.
	suffix = re.fullmatch(r"(?:[.,]\d+)?(?:[Zz]|([+-]\d{2}:?\d{2}))?", s[19:])
	if not suffix:
		return None
	return timefmt.parse_utc(s[:19] + (suffix[1] or "Z"), "%Y-%m-%dT%H:%M:%S%z")


def last_request_timestamp(path, main_only=False, nbytes=524288):
	"""Return UTC epoch seconds of the last model turn/request in PATH, or None."""
	return _last_record(path, "ts_from_record", nbytes, None, main_only)


def last_assistant_text(path, nbytes=262144):
	"""Return text of the last assistant message of the transcript PATH ("" when there is none)."""
	return _last_record(path, "text_from_record", nbytes, "", False)


def parse_antigravity_transcript(path):
	"""Return the list of normalized events of an Antigravity transcript.jsonl for session-stats.py (empty when unreadable)."""
	return parse_transcript("antigravity", path)


def parse_codex_transcript(path, include_timing=False, include_agents=False):
	"""Return the list of normalized events of an OpenAI Codex / GPT session JSONL file (empty when unreadable)."""
	return parse_transcript("codex", path, include_timing=include_timing, include_agents=include_agents)
