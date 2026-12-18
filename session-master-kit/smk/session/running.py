"""The registry file of running agents and processes."""
import os

from smk.session import home
from smk.session import locking


PROCS = os.path.join(home.STATE, "procs.json")


def agent_project(name):
	"""Look up a registered sender by job or host id, including completed runs."""
	if home.PROJECTS:
		return next((e.get("project_id", "home") for e in reversed(read_procs())
		             if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id"))), None)


def read_procs():
	"""Return the process registry as a list (empty when missing or corrupt)."""
	rows = locking._read_state_json(PROCS, list)
	if home.PROJECTS:
		for row in rows:
			row.setdefault("project_id", "home")
	return rows


def write_procs(procs):
	"""Atomically write the process registry."""
	locking._write_state_json(PROCS, procs)	# 10.8.1: fsync + replace_retry; refused after a failed read
