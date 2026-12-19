"""Advisory locks on files for parallel agents."""
import os
import re

from smk.base.errors import KitError
from smk.base import timefmt
from smk.session import home
from smk.session import leases
from smk.session import locking
from smk.session import processes
from smk.session.home import P
from smk.base import platform_compat as PC


FILE_LOCKS = os.path.join(home.STATE, "file-locks.json")


def norm_lock_path(p):
	"""Normalize a path for the file-lock table: repo-relative with forward slashes inside the repo, absolute otherwise."""
	p = PC.posix_path(p)
	if home.PROJECTS:
		p = os.path.realpath(os.path.join(home.PROJECTS.folder(home.PROJECTS.current()), p))
	ap = p if os.path.isabs(p) or re.match(r"^[A-Za-z]:/", p) else os.path.join(home.REPO, p)
	ap = os.path.normpath(ap)
	if home.under(ap, home.REPO):
		return PC.posix_path(home.rel_repo_path(ap))
	return PC.posix_path(ap)


def read_file_locks(prune=True):
	"""10.5.0: advisory file claim leases {rel_path: {owner, pid, since}}. Prunes dead PIDs."""
	locks = locking._read_state_json(FILE_LOCKS, dict)	# 10.8.1: corrupt -> backup + warning; failed read -> writes refused
	if home.PROJECTS:
		for v in locks.values():
			v.setdefault("project_id", "home")
	if prune and locks:
		gone = {p for p in {v.get("pid") for v in locks.values()} if p and processes.owner_state({"pid": p}) == "dead"}	# one lookup per process
		live = {k: v for k, v in locks.items() if v.get("pid") not in gone}
		if len(live) != len(locks):
			def _prune():
				"""Drop the dead entries from the file-lock registry (runs under the lease)."""
				cur = read_file_locks(prune=False)
				write_file_locks({k: v for k, v in cur.items() if k in live or v != locks.get(k)})
			try:
				_with_file_locks_lease(_prune)
			except OSError:	# busy or not writable: the next read drops the entries
				pass
		return live
	return locks


def write_file_locks(locks):
	"""Atomically write the file-lock table."""
	locking._write_state_json(FILE_LOCKS, locks)	# 10.8.1: fsync + replace_retry; refused after a failed read


def lock_files(owner, paths, session_id=None):
	"""Claim the file locks for PATHS on behalf of OWNER; exits when the session process is unknown."""
	me = processes.session_pid()	# the lookups of this process need no lease
	if not me:	# 10.8.1: a claim held by the short-lived calling shell is pruned at the next read and would protect nothing
		raise KitError("lock-files: cannot find this session's agent process (no supported agent ancestor); set SESSION_MASTER_PID to the "
		         "long-lived session process and retry")
	sid = session_id or P.env_session_ids(me, provider=processes.session_provider()).get("session_id") or ""
	return _with_file_locks_lease(_lock_files_locked, owner, paths, me, sid)


def _lock_files_locked(owner, paths, me, sid):
	"""Record advisory file claims for OWNER on PATHS (session process ME, session id SID or ""); the caller holds the file-lock lease.

	Exits when another live holder already claims one of the paths.
	"""
	locks = read_file_locks(prune=True)
	conflicts = []
	for raw_p in paths:
		rp = norm_lock_path(raw_p)
		cur = locks.get(rp)
		if not cur:
			continue
		previous_sid = cur.get("session_id")
		same_session = sid == previous_sid if sid and previous_sid else cur.get("pid") == me
		if cur.get("owner") != owner or not same_session:
			conflicts.append(f"{rp} (held by {cur.get('owner')} pid {cur.get('pid')})")
	if conflicts:
		raise KitError("file lock conflict: " + "; ".join(conflicts))
	now_s = timefmt.format_local()
	for raw_p in paths:
		rp = norm_lock_path(raw_p)
		rec = {"owner": owner, "pid": me, "since": now_s, "project_id": (home.PROJECTS.of(rp) if home.PROJECTS and os.path.isabs(rp) else None) or "home"}
		claim_sid = sid or locks.get(rp, {}).get("session_id")
		if claim_sid:
			rec["session_id"] = claim_sid
		locks[rp] = rec
	write_file_locks(locks)
	print(f"locked {len(paths)} file(s) for {owner}")


def _unlock_files_locked(owner, paths=None, quiet=False):
	"""Remove the file locks of OWNER (all, or the given PATHS); runs under the file-lock lease."""
	locks = read_file_locks(prune=True)
	if not locks:
		if not quiet:
			print("no file locks")
		return
	targets = {norm_lock_path(p) for p in paths} if paths else None
	removed = 0
	for rp in list(locks.keys()):
		if home.PROJECTS and home.PROJECTS.selected and not paths and locks[rp].get("project_id", "home") != home.PROJECTS.selected:
			continue
		if locks[rp].get("owner") == owner and (targets is None or rp in targets):
			locks.pop(rp, None)
			removed += 1
	write_file_locks(locks)
	if not quiet:
		print(f"unlocked {removed} file(s) for {owner}")


_FILE_LOCKS_HELD = [0]


def _with_file_locks_lease(fn, *a, **k):
	"""10.8.0: the file-claim registry is read-modify-write: serialize it across processes with a heartbeat lease (re-entrant in-process)."""
	if _FILE_LOCKS_HELD[0] > 0:
		return fn(*a, **k)
	with leases.lease(FILE_LOCKS + ".lease", 15, "file-locks", timeout=60 if locking.LOCK_WAIT is None else locking.LOCK_WAIT):
		_FILE_LOCKS_HELD[0] += 1
		try:
			return fn(*a, **k)
		finally:
			_FILE_LOCKS_HELD[0] -= 1


def unlock_files(owner, paths=None, quiet=False):
	"""Release the file locks of OWNER (all, or the given PATHS)."""
	return _with_file_locks_lease(_unlock_files_locked, owner, paths, quiet)


def file_locks_list():
	"""Print the active file locks."""
	locks = read_file_locks(prune=True)
	if not locks:
		print("no active file locks")
		return
	for rp, info in sorted(locks.items()):
		tag = "[" + info.get("project_id", "home") + "] " if home.PROJECTS else ""
		print(f"{tag}{rp}  owner={info.get('owner')}  pid={info.get('pid')}  since={info.get('since')}")
