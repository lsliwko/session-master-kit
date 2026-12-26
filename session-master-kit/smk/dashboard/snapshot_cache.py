"""Cache of the expensive snapshot parts and the file signature that keys it."""
import copy
from contextlib import contextmanager
from contextvars import ContextVar
import os
import threading

_SNAP_FLIGHT = {"lock": threading.Lock(), "events": {}, "generation": 0, "sequence": 0, "published": 0}
_REQUEST_GENERATION = ContextVar("snapshot_generation", default=None)
_WORK_DIR_SIZES = {}	# work folder -> (next check at, size text)
# Live sub-agent name -> {"transcript", "status"} file paths, refreshed by every snapshot. The paths stay on the server: the
# /api/agent-output endpoint resolves a listed agent name to them, so a request can never name an arbitrary file.
_AGENT_SOURCES = {}
_COMPACTION_SOURCES = {}	# "master" or "agent:<name>" -> (provider, session id, transcript, hook log) of the sessions shown in the context panel
_SNAP_CACHE = {}	# part name -> (key, value): results of the expensive snapshot parts, valid while their key is unchanged
_SNAP_CACHE_LOCK = threading.Lock()


def invalidate_sources():
	"""Advance the write generation under the memo lock. Retire both source maps in the same step."""
	global _AGENT_SOURCES, _COMPACTION_SOURCES
	with _SNAP_FLIGHT["lock"]:
		_SNAP_FLIGHT["generation"] += 1
		_AGENT_SOURCES, _COMPACTION_SOURCES = {}, {}
		return _SNAP_FLIGHT["generation"]


@contextmanager
def generation(number):
	"""Carry the memo's generation across collection, including a write just before the flight lock."""
	token = _REQUEST_GENERATION.set(number)
	try:
		yield
	finally:
		_REQUEST_GENERATION.reset(token)


def current_generation():
	"""Return the request's original generation or the current one for direct callers."""
	number = _REQUEST_GENERATION.get()
	return _SNAP_FLIGHT["generation"] if number is None else number


def source_ticket():
	"""Order competing collections by start, including live requests and timeout retries."""
	with _SNAP_FLIGHT["lock"]:
		_SNAP_FLIGHT["sequence"] += 1
		return current_generation(), _SNAP_FLIGHT["sequence"]


def publish_sources(ticket, agents, compactions):
	"""Publish a complete pair only after a successful collection of the current generation."""
	global _AGENT_SOURCES, _COMPACTION_SOURCES
	number, sequence = ticket
	with _SNAP_FLIGHT["lock"]:
		if number == _SNAP_FLIGHT["generation"] and sequence > _SNAP_FLIGHT["published"]:
			_AGENT_SOURCES, _COMPACTION_SOURCES = agents, compactions
			_SNAP_FLIGHT["published"] = sequence


def source(kind, key):
	"""Return one entry from the last fully published pair."""
	with _SNAP_FLIGHT["lock"]:
		return (_AGENT_SOURCES if kind == "agent" else _COMPACTION_SOURCES).get(key)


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
