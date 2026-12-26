"""Results a long-running reader (the dashboard) keeps between requests while the files behind them are unchanged.

Only inside `on()`: a command reads once and ends, and keeps nothing. Callers copy what they change.
"""
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar

_ON = ContextVar("reuse_on", default=False)
_KEPT = {}	# name -> (state, computed at, value)
_LOCKS = {}	# name -> lock: requests that come at the same time share one computation


@contextmanager
def on():
	"""Within this block `kept` reuses results."""
	token = _ON.set(True)
	try:
		yield
	finally:
		_ON.reset(token)


def stamp(*paths):
	"""Inode, size and modification time of each of PATHS, None for a missing one."""
	out = []
	for path in paths:
		try:
			s = os.stat(path)
			out.append((s.st_ino, s.st_size, s.st_mtime_ns))
		except OSError:
			out.append(None)
	return tuple(out)


def kept(name, state, compute, max_age=None):
	"""compute() of the first call for NAME, again when STATE differs or the value is MAX_AGE seconds old. Outside `on()`: compute()."""
	if not _ON.get():
		return compute()
	with _LOCKS.setdefault(name, threading.RLock()):
		hit = _KEPT.get(name)
		if hit is None or hit[0] != state or max_age is not None and time.monotonic() - hit[1] >= max_age:
			start = time.monotonic()
			hit = _KEPT[name] = (state, start, compute())
		return hit[2]
