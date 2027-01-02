"""The registry file of running agents and processes."""
import marshal
import os

from smk.session import home
from smk.session import locking


PROCS = os.path.join(home.STATE, "procs.json")
_READ_PROCS = None


def agent_project(name):
	"""Look up a registered sender by job or host id, including completed runs."""
	if home.PROJECTS:
		return next((e.get("project_id", "home") for e in reversed(read_procs())
		             if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id"))), None)


def read_procs():
	"""Return the process registry as a list (empty when missing or corrupt)."""
	global _READ_PROCS
	# Windows st_ctime can be the creation time, so a restored mtime can hide an edit.
	stamp = None if locking.PC.is_windows() else locking.state_files._stamp(PROCS)
	key = PROCS, bool(home.PROJECTS), stamp
	cached = _READ_PROCS
	if stamp is not None and cached and cached[0] == key and PROCS not in locking._STATE_UNREADABLE:
		return marshal.loads(cached[1])
	rows = locking._read_state_json(PROCS, list)
	for row in rows:
		row.pop("schema", None)	# Registry claims compare the projected rows before and after a write.
		if home.PROJECTS:
			row.setdefault("project_id", "home")
	# Empty results can be errors. A replacement during the read must be checked again.
	if rows and stamp is not None and stamp == locking.state_files._stamp(PROCS):
		_READ_PROCS = key, marshal.dumps(rows)
	return rows


def write_procs(procs):
	"""Atomically write the process registry."""
	from smk.base import local_rows
	old = locking._read_state_json(PROCS, list)
	rows = [local_rows.new("procs.json", p) if p not in old else p for p in procs]
	locking._write_state_json(PROCS, rows)	# 10.8.1: fsync + replace_retry; refused after a failed read
