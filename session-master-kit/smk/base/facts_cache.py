"""Facts read from status files (last STATUS line, milestone times), kept in one JSON file per kind in the state folder, so the next
command takes them from there instead of reading thousands of files. Only the commands that look up many facts use it (`on`): a single
lookup is cheaper without reading a cache file. An entry holds while the inode, size and modification time of its file are unchanged,
and a cache file while the kit version, the parser modules and the time zone are. A fault of the cache only costs reading a file again.

Python 3.8+ standard library only.
"""
import json
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar

from smk.base import platform_compat as PC

SETTLE = 2.0	# a file written just now could be rewritten within the timestamp granularity: not kept
SAVE_AFTER = 20	# fewer new entries than this cost less to read again than to write the file
LIMIT = 20000	# entries per kind; the ones stored longest ago go first
PARSERS = ("base/platform_compat.py", "base/timefmt.py", "ledger/format.py", "ledger/timing.py")	# below smk/: what makes the values
_SMK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_FOLDER = None
_ON = ContextVar("facts_cache_on", default=False)
_KINDS = {}	# cache file -> [tag, entries, number of new entries]


def _code():
	"""Kit version and size and modification time of the parser modules, as they are on disk; None when a module cannot be read."""
	version = ""
	for part in ("..", "../.."):
		try:
			with open(os.path.join(_SMK, part, "VERSION"), encoding="utf-8") as f:
				version = f.read().strip()
			break
		except (OSError, ValueError):
			pass
	try:
		stats = [os.stat(os.path.join(_SMK, name)) for name in PARSERS]
	except OSError:
		return None
	return "%s %s" % (version, " ".join("%d:%d" % (st.st_size, st.st_mtime_ns) for st in stats))


_LOADED = _code()	# of the code this process runs: the parsers are loaded at the same time


def use(folder):
	"""Keep the cache files in FOLDER."""
	global _FOLDER
	_FOLDER = folder


@contextmanager
def on():
	"""Within this block, or the decorated function, fact() uses the cache; at its end the new entries are written."""
	token = _ON.set(True)
	try:
		yield
	finally:
		_ON.reset(token)
		save()


def fact(kind, key, st, parse, of):
	"""parse() of a file with the stat ST; within on() taken from the KIND cache when it holds KEY for that stat. OF = the type of
	the result, str or a list of floats. None is not kept."""
	if not _ON.get() or _FOLDER is None or _LOADED is None:
		return parse()
	path = os.path.join(_FOLDER, kind + "-cache.json")
	tag = "%s %s %d %d" % (_LOADED, time.tzname, time.timezone, time.altzone)
	box = _KINDS.get(path)
	if box is None or box[0] != tag:
		box = _KINDS[path] = [tag, _load(path, tag), 0]
	stamp = [st.st_ino, st.st_size, st.st_mtime_ns]
	hit = box[1].get(key)
	if type(hit) is list and len(hit) == 2 and hit[0] == stamp and type(hit[1]) is of and (of is str or all(type(x) is float for x in hit[1])):
		return hit[1]
	value = parse()
	if value is not None and time.time() - st.st_mtime > SETTLE:
		box[1].pop(key, None)	# a stored entry moves to the end
		box[1][key] = [stamp, value]
		box[2] += 1
	return value


def _load(path, tag):
	"""The entries of the cache file PATH; empty when it is missing, damaged or written under another TAG."""
	try:
		with open(path, "rb") as f:
			data = json.loads(f.read())
		return data["entries"] if data["tag"] == tag and type(data["entries"]) is dict else {}
	except Exception:
		return {}


def save():
	"""Write each cache with enough new entries (the last writer wins). Nothing is written once the kit files on disk are no longer
	those of this process; a failed write is ignored."""
	try:
		for path, box in list(_KINDS.items()):
			tag, entries, new = box
			if new < SAVE_AFTER or _code() != _LOADED:
				continue
			if len(entries) > LIMIT:
				entries = dict(list(entries.items())[-LIMIT:])
			PC.state_files().write_file(path, json.dumps({"tag": tag, "entries": entries}, separators=(",", ":")), fsync=False)
			box[2] = 0
	except Exception:
		pass
