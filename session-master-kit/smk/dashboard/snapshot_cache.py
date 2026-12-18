"""Cache of the expensive snapshot parts and the file signature that keys it."""
import copy
import os
import threading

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
