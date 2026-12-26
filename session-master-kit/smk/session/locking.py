"""Exclusive file locks with a wait limit, locked JSON updates and atomic JSON writes."""
import json
import os
import random
import sqlite3
import sys
import time
from contextlib import contextmanager

from smk.session.home import P
from smk.base import platform_compat as PC


LOCK_WAIT = float(os.environ.get("SESSION_MASTER_LOCK_WAIT") or 0) or None	# seconds lock_ex waits; None = state_files.COMMAND_WAIT.
# The dashboard sets the variable for its commands, master.main() sets HOOK_WAIT for the hook commands.


def lock_ex(f, wait=None, *, record=True):
	"""Exclusive lock on the open file F, for at most WAIT seconds (default LOCK_WAIT); raises state_files.LockTimeout when it stays
	busy, so the code after it never runs without the lock."""
	sf = PC.state_files()
	wait = wait if wait is not None else LOCK_WAIT if LOCK_WAIT is not None else sf.COMMAND_WAIT
	path = str(getattr(f, "name", "lock file"))
	identity = sf.lock_identity()
	began = time.monotonic()
	if os.path.basename(path) == "master.json.flock":
		end, attempt = began + wait, 0
		while not PC.lock_try(f):
			remaining = end - time.monotonic()
			if remaining <= 0:
				raise sf.lock_timeout(path, began, f, log_master=record and wait > 0)
			time.sleep(min(remaining, PC.backoff(attempt, 0.005, 0.025)))
			attempt += 1
	elif not PC.lock_ex(f, timeout=wait):
		raise sf.lock_timeout(path, began, f)
	# Callers may also lock ordinary files. Only dedicated guards carry owner records.
	if record and path.endswith((".lock", ".flock", ".guard")):
		sf.record_lock(f, identity)


START_TRIES, START_PAUSE = 4, (0.5, 3.0)	# tries of one step of an agent start and the random seconds between them


def start_retry(fn, *a, **k):
	"""Run FN(*A, **K), one step of an agent start; a busy lock or ledger database is waited out with a short random pause.
	A hook (LOCK_WAIT set) never tries again."""
	for left in range(START_TRIES - 1, -1, -1):
		try:
			return fn(*a, **k)
		except (PC.state_files().LockTimeout, sqlite3.OperationalError) as ex:
			busy = not isinstance(ex, sqlite3.OperationalError) or "locked" in str(ex)
			if not left or not busy or LOCK_WAIT is not None:
				raise
			print("agent start: %s; trying again" % ex, file=sys.stderr, flush=True)
			time.sleep(random.uniform(*START_PAUSE))


@contextmanager
def master_guard(path, dry_run, wait=None):
	"""Previews wait on an existing guard without creating it or replacing its owner record."""
	try:
		guard = open(path, "r" if dry_run else "a+")
	except FileNotFoundError:
		if not dry_run:
			raise
		yield
		return
	with guard:
		lock_ex(guard, wait=wait, record=not dry_run)
		yield


lock_try = PC.lock_try	# non-blocking; lock_un = release
lock_un = PC.lock_un
_backoff = PC.backoff


def _replace_retry(tmp, dst):
	"""10.8.1: os.replace retried on Windows sharing violations (providers.replace_retry)."""
	P.replace_retry(tmp, dst)


def _unlink_retry(path):
	"""10.8.1: os.unlink retried on Windows sharing violations; a missing file is fine. -> True when removed."""
	return P.unlink_retry(path)


def _open_retry(path, mode="r", **kw):
	"""10.8.1: open() retried on PermissionError (a concurrent replace onto PATH on Windows)."""
	return P.open_retry(path, mode, **kw)


def _write_json_atomic(path, data, indent=None):
	"""10.8.1: JSON -> unique temp file -> fsync -> replace_retry (a crash never leaves a zero-length or half-written file)."""
	P.write_atomic(path, json.dumps(data, indent=indent, ensure_ascii=False))


def locked_json_update(path, fn, default=None, wait=None):
	"""Read-modify-write of the JSON file PATH under an exclusive lock on PATH.lock, so concurrent sessions never lose an update.
	FN(state) mutates and returns the new state (None = leave the file untouched); the state is DEFAULT (or {}) when the file is
	missing or invalid (an invalid file is backed up before it is replaced). The file is replaced atomically. Returns what FN returned;
	raises OSError when the lock is not free within WAIT seconds (default as in lock_ex) or the file cannot be read or written."""
	return PC.state_files().update_json(path, fn, default, wait=LOCK_WAIT if wait is None else wait, ensure_ascii=False)


def _builtins_open(*a, **k):
	"""The real built-in open() (the module shadows open() on Windows for UTF-8)."""
	import builtins
	return builtins.open(*a, **k)


_STATE_UNREADABLE = set()	# 10.8.1: state files whose last read failed with an OS error (not missing, not corrupt): never overwritten
_STATE_BACKED_UP = set()


def _state_corrupt(path, why, empty):
	"""10.8.1: a corrupt state file is copied to PATH.corrupt-<ts> once (with a warning) before a writer can replace it."""
	if path not in _STATE_BACKED_UP:
		_STATE_BACKED_UP.add(path)
		try:
			PC.state_files().backup_damaged(path, why)
		except OSError:
			pass
	return empty


def _read_state_json(path, kind):
	"""Read a JSON state file of type KIND (list/dict): missing -> empty; corrupt -> backup + empty; OS error -> empty + write refused."""
	status, data, why = PC.state_files().load_json(path, kind)
	if status == "unreadable":
		_STATE_UNREADABLE.add(path)
		return kind()
	_STATE_UNREADABLE.discard(path)
	if status == "damaged":
		return _state_corrupt(path, why, kind())
	return data if status == "ok" else kind()


def _write_state_json(path, data):
	"""Atomically write a state file; raise OSError instead when its previous content could not be read (to avoid overwriting it)."""
	if path in _STATE_UNREADABLE:
		raise OSError("%s could not be read; not overwriting it (retry)" % path)
	PC.state_files().write_json(path, data, indent=1, ensure_ascii=False)


def read_json(path, default):
	"""Return the parsed JSON of `path`, or `default` when the file is missing or invalid."""
	try:
		with _open_retry(path) as f:	# 10.8.1: retried on Windows sharing violations
			return json.load(f)
	except Exception:
		return default


def write_json(path, data):
	"""Atomically write `data` as indented JSON; a damaged old file is backed up first, an unreadable one is not overwritten (OSError)."""
	PC.state_files().write_json(path, data, indent=1, ensure_ascii=False)
