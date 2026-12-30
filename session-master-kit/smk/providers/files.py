"""File helpers of the registry: retrying replace/unlink/open, atomic writes, the file lock and a locked JSON update."""
import os
import shutil
import time  # shared clock used by callers of keep_damaged

from smk.base import platform_compat as PC, state_files


# Opening or unlinking a shared file can fail with PermissionError while another process replaces it.
# These two operations retry on every platform. Replacement itself retries only on Windows.
RETRY_SECONDS = 2.0


_retry_sleep = state_files.retry_sleep


def replace_retry(tmp, dst, seconds=None):
	"""os.replace(TMP, DST) through PC.replace_atomic: a Windows sharing violation is retried with backoff, elsewhere a
	PermissionError is raised at once. SECONDS is kept for older callers; the retry count is the one of replace_atomic."""
	PC.replace_atomic(tmp, dst)


def unlink_retry(path, seconds=None, missing_ok=True):
	"""os.unlink(PATH), retried on PermissionError; a missing file is fine when MISSING_OK. -> True when the file was removed."""
	return state_files.unlink_retry(path, RETRY_SECONDS if seconds is None else seconds, missing_ok)


def open_retry(path, mode="r", seconds=None, **kw):
	"""open(PATH, MODE, **KW), retried on PermissionError (a concurrent replace onto PATH on Windows). FileNotFoundError is raised at once."""
	return state_files.open_retry(path, mode, RETRY_SECONDS if seconds is None else seconds, **kw)


def sqlite_ro_uri(path):
	"""10.8.1: read-only SQLite URI for PATH with the path percent-encoded ('?', '#', '%' and Windows drive paths are safe)."""
	import pathlib
	return pathlib.Path(os.path.abspath(path)).as_uri() + "?mode=ro"


def write_atomic(path, data, fsync=True):
	"""Write DATA (str or bytes) to a unique temp file (state_files.temp_folder), fsync it, then replace_retry() it into PATH; the temp file is removed on error."""
	state_files.write_file(path, data, fsync, replace_retry)


class file_lock(state_files.locked):
	"""Plugin lock on PATH.lock. Only an open failure permits the body to run unlocked."""

	def __init__(self, path):
		"""Wait two seconds for the guard."""
		super().__init__(path, wait=2.0, optional_open=True)


def keep_damaged(path):
	"""Move the unreadable state file PATH aside to `<path>.damaged-<time>` so a rewrite does not destroy it; a second one of the same
	second gets -2, -3, ... Returns the new name or None."""
	return state_files.set_aside(path, PC.replace_atomic)


def copy_damaged(path):
	"""keep_damaged() that leaves PATH in place."""
	return state_files.set_aside(path, shutil.copy2)


def locked_json_update(path, update, default=None, hook=True):
	"""Read the JSON file PATH (DEFAULT, or {}, when missing or corrupt), call UPDATE(state), write the result atomically; returns the new state.

	UPDATE may mutate the state in place and return None, or return a replacement. The whole step runs under the lock `<path>.lock`, so
	parallel hooks do not lose each other's updates. A corrupt file is copied to `<path>.damaged-<time>` before the new state is written.
	With HOOK (default) nothing is raised: without the lock, or with a file that cannot be read or written, the file stays untouched and
	the state is still returned. HOOK false (commands): these cases raise OSError. See state_files.update_json.
	"""
	return state_files.update_json(path, update, default, hook=hook, fsync=False, tag="damaged", replace=replace_retry, in_place=True)


def safe_int(value, default):
	"""Return int(VALUE), or DEFAULT when VALUE is missing, `true` or not a number (configuration and environment values must never crash a hook)."""
	try:
		return int(value) if value not in (None, "") and value is not True else default
	except (TypeError, ValueError, OverflowError):
		try:
			return int(float(value))
		except (TypeError, ValueError, OverflowError):
			return default


def safe_float(value, default):
	"""Return float(VALUE), or DEFAULT when VALUE is missing or not a number."""
	try:
		return float(value) if value not in (None, "") else default
	except (TypeError, ValueError):
		return default
