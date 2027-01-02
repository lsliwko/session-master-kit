"""Advisory locks on files for parallel agents. The claims are rows of the ledger database (smk.ledger.database)."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
import re
import sqlite3
import time

from smk.ledger import access
from smk.base.errors import KitError
from smk.base import timefmt
from smk.ledger import busy, database
from smk.project import registry
from smk.session import home
from smk.session import locking
from smk.session import processes
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod


FILE_LOCKS = os.path.join(home.STATE, "file-locks.json")	# claims of kits before 15.0.0: the next write moves them into the database
_FILE_LOCKS_HELD = ContextVar("file_locks_held", default=None)	# the connection of the open transaction


def norm_lock_path(p):
	"""Normalize a path for the file-lock table: repo-relative with forward slashes inside the repo, absolute otherwise."""
	p = PC.posix_path(p)
	if home.PROJECTS:
		p = os.path.realpath(os.path.join(home.PROJECTS.folder(home.PROJECTS.current()), p))
		if key := home.PROJECTS.on_disk(p):	# one claim per file, however its project folder is spelled
			p = PC.posix_path(registry.respelled(p, home.REPO if key == "home" else home.PROJECTS.folder(key)))
	ap = p if os.path.isabs(p) or re.match(r"^[A-Za-z]:/", p) else os.path.join(home.REPO, p)
	ap = os.path.normpath(ap)
	if home.under(ap, home.REPO):
		return PC.posix_path(home.rel_repo_path(ap))
	return PC.posix_path(ap)


def _stored(con=None):
	"""The claims on the open transaction CON or in the database, with those of an older kit's file (the database wins). OSError or
	KitError when one of both cannot be read: that never counts as "no claims"."""
	status, old, why = PC.state_files().load_json(FILE_LOCKS, dict)	# before the database: a claim that is moved meanwhile is seen there
	if status == "unreadable":
		raise KitError("the file claims of an older kit in %s cannot be read now (%s); try again" % (FILE_LOCKS, why))
	if status == "damaged":
		PC.state_files().backup_damaged(FILE_LOCKS, why)
	with _refusal():
		mine = database.read_claims(con) if con else access.current(_submod).file_claims()
	old = old or {}

	def dead(claim):
		"""True when the process of CLAIM has ended."""
		return bool(claim.get("pid")) and processes.owner_state({"pid": claim["pid"], "lstart": claim.get("lstart")}) == "dead"
	return {**old, **{p: v for p, v in mine.items() if p not in old or not dead(v) or dead(old[p])}}


def _of_home(locks):
	"""LOCKS, those without a project being of the home."""
	if home.PROJECTS:
		for v in locks.values():
			v.setdefault("project_id", "home")
	return locks


def read_file_locks(prune=True):
	"""Advisory file claims {rel_path: {owner, pid, since}} without those of ended processes (PRUNE: also removed from the database)."""
	locks = _of_home(_stored(_FILE_LOCKS_HELD.get()))
	if prune and locks:
		gone = {(p, s) for p, s in {(v.get("pid"), v.get("lstart")) for v in locks.values()}	# one lookup per process
		        if p and processes.owner_state({"pid": p, "lstart": s}) == "dead"}
		live = {k: v for k, v in locks.items() if (v.get("pid"), v.get("lstart")) not in gone}
		if len(live) != len(locks):
			def _prune():
				"""Drop the dead entries of the database; a read leaves the file of an older kit alone (runs in the claim transaction)."""
				con = _FILE_LOCKS_HELD.get()
				cur = _of_home(database.read_claims(con))
				database.write_claims(con, {k: v for k, v in cur.items() if k in live or v != locks.get(k)})
			try:
				_locked(_prune)
			except (OSError, KitError):	# busy or not writable: the next read drops the entries
				pass
		return live
	return locks


def write_file_locks(locks):
	"""Replace the file claims in one transaction."""
	_with_file_locks_lease(lambda: database.write_claims(_FILE_LOCKS_HELD.get(), locks))


def lock_files(owner, paths, session_id=None):
	"""Claim the file locks for PATHS on behalf of OWNER; exits when the session process is unknown."""
	me = processes.session_pid()	# the lookups of this process need no lease
	if not me:	# 10.8.1: a claim held by the short-lived calling shell is pruned at the next read and would protect nothing
		raise KitError("lock-files: cannot find this session's agent process (no supported agent ancestor); set SESSION_MASTER_PID to the "
		         "long-lived session process and retry")
	sid = session_id or P.env_session_ids(me, provider=processes.session_provider()).get("session_id") or ""
	read_file_locks()	# drop the claims of ended processes before the transaction: it must not wait for process lookups
	return _with_file_locks_lease(_lock_files_locked, owner, paths, me, sid)


def _lock_files_locked(owner, paths, me, sid):
	"""Record advisory file claims for OWNER on PATHS (session process ME, session id SID or ""); runs in the claim transaction.

	Exits when another live holder already claims one of the paths.
	"""
	locks = read_file_locks(prune=False)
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
	start = processes.proc_start_time(me)	# tells a reused pid from the claiming process
	for raw_p in paths:
		rp = norm_lock_path(raw_p)
		rec = {"owner": owner, "pid": me, "since": now_s, "project_id": (home.PROJECTS.of(rp) if home.PROJECTS and os.path.isabs(rp) else None) or "home"}
		if start:
			rec["lstart"] = start
		claim_sid = sid or locks.get(rp, {}).get("session_id")
		if claim_sid:
			rec["session_id"] = claim_sid
		locks[rp] = rec
	write_file_locks(locks)
	print(f"locked {len(paths)} file(s) for {owner}")


def _unlock_files_locked(owner, paths=None, quiet=False, *, session_id=None, pid=None):
	"""Remove the file locks of OWNER (all, or the given PATHS); runs in the claim transaction."""
	locks = read_file_locks(prune=False)
	if not locks:
		if not quiet:
			print("no file locks")
		return
	targets = {norm_lock_path(p) for p in paths} if paths else None
	removed = 0
	for rp in list(locks.keys()):
		if home.PROJECTS and home.PROJECTS.selected and not paths and locks[rp].get("project_id", "home") != home.PROJECTS.selected:
			continue
		claim = locks[rp]
		if session_id and (claim.get("session_id") != session_id or claim.get("pid") != pid):
			continue
		if claim.get("owner") == owner and (targets is None or rp in targets):
			locks.pop(rp, None)
			removed += 1
	if removed:
		write_file_locks(locks)
	if not quiet:
		print(f"unlocked {removed} file(s) for {owner}")


def _with_file_locks_lease(fn, *a, **k):
	"""Run FN in one write transaction of the claims, so no other process changes them between its read and its write (re-entrant).
	A file of an older kit is moved into the database first. OSError or KitError when the claims cannot be changed now."""
	if _FILE_LOCKS_HELD.get():
		return fn(*a, **k)
	old = os.path.exists(FILE_LOCKS)

	def change():
		"""Runs in the claim transaction."""
		if old:
			con = _FILE_LOCKS_HELD.get()
			database.write_claims(con, _stored(con))
		return fn(*a, **k)
	result = _locked(change)
	if old:
		locking._unlink_retry(FILE_LOCKS)
	return result


def _locked(fn):
	"""FN() in the open transaction of the claims, else in one of its own."""
	if _FILE_LOCKS_HELD.get():
		return fn()
	with _refusal(), access.current(_submod).claims_transaction(60 if locking.LOCK_WAIT is None else locking.LOCK_WAIT) as con:
		token = _FILE_LOCKS_HELD.set(con)
		try:
			return fn()
		finally:
			_FILE_LOCKS_HELD.reset(token)


@contextmanager
def _refusal():
	"""An error of the claims database as a LockTimeout (it stayed locked) or a KitError."""
	began = time.monotonic()
	try:
		yield
	except sqlite3.Error as ex:
		if busy.is_busy(ex):
			raise PC.state_files().lock_timeout("the file claims (%s)" % ex, began) from ex
		raise KitError("the file claims cannot be read or changed now (%s); try again" % ex) from ex


def unlock_files(owner, paths=None, quiet=False):
	"""Release the file locks of OWNER (all, or the given PATHS)."""
	return _with_file_locks_lease(_unlock_files_locked, owner, paths, quiet)


def unlock_agent_files(agent_id, session_id, pid):
	"""Release only the claims of the native agent in the hook's session and process."""
	if agent_id and session_id and pid:
		_with_file_locks_lease(_unlock_files_locked, agent_id, quiet=True, session_id=session_id, pid=pid)


def file_locks_list():
	"""Print the active file locks."""
	locks = read_file_locks(prune=True)
	if not locks:
		print("no active file locks")
		return
	for rp, info in sorted(locks.items()):
		tag = "[" + info.get("project_id", "home") + "] " if home.PROJECTS else ""
		print(f"{tag}{rp}  owner={info.get('owner')}  pid={info.get('pid')}  since={info.get('since')}")
