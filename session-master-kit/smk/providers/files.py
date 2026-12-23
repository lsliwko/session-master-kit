"""File helpers of the registry: retrying replace/unlink/open, atomic writes, the file lock and a locked JSON update."""
import os
import time

from smk.base import platform_compat as PC


# while any other process has the target open (Python opens files without FILE_SHARE_DELETE), and open() fails the same way while
# a replace onto that file is in progress. Every kit writer/reader of shared state uses these helpers: they retry PermissionError
# with a short jittered backoff for up to RETRY_SECONDS and then raise the last error. POSIX never hits the retry path.
RETRY_SECONDS = 2.0


def _retry_sleep(attempt):
	"""Return the jittered backoff in seconds before retry number `attempt` (exponential, at most 0.1 s)."""
	import random
	return min(0.1, 0.005 * (2 ** min(int(attempt), 8))) * (0.5 + random.random() / 2)


def replace_retry(tmp, dst, seconds=None):
	"""os.replace(TMP, DST) through PC.replace_atomic: a Windows sharing violation is retried with backoff, elsewhere a
	PermissionError is raised at once. SECONDS is kept for older callers; the retry count is the one of replace_atomic."""
	PC.replace_atomic(tmp, dst)


def unlink_retry(path, seconds=None, missing_ok=True):
	"""os.unlink(PATH), retried on PermissionError; a missing file is fine when MISSING_OK. -> True when the file was removed."""
	deadline = time.time() + (RETRY_SECONDS if seconds is None else seconds)
	n = 0
	while True:
		try:
			os.unlink(path)
			return True
		except FileNotFoundError:
			if missing_ok:
				return False
			raise
		except PermissionError:
			if time.time() >= deadline:
				raise
			time.sleep(_retry_sleep(n))
			n += 1


def open_retry(path, mode="r", seconds=None, **kw):
	"""open(PATH, MODE, **KW), retried on PermissionError (a concurrent replace onto PATH on Windows). FileNotFoundError is raised at once."""
	deadline = time.time() + (RETRY_SECONDS if seconds is None else seconds)
	if "b" not in mode:
		kw.setdefault("encoding", "utf-8")
	n = 0
	while True:
		try:
			return open(path, mode, **kw)
		except PermissionError:
			if time.time() >= deadline:
				raise
			time.sleep(_retry_sleep(n))
			n += 1


def sqlite_ro_uri(path):
	"""10.8.1: read-only SQLite URI for PATH with the path percent-encoded ('?', '#', '%' and Windows drive paths are safe)."""
	import pathlib
	return pathlib.Path(os.path.abspath(path)).as_uri() + "?mode=ro"


def write_atomic(path, data, fsync=True):
	"""Write DATA (str or bytes) to a unique temp file (state_files.temp_folder), fsync it, then replace_retry() it into PATH; the temp file is removed on error."""
	PC.state_files().write_file(path, data, fsync, replace_retry)


class file_lock:
	"""Exclusive lock on `<path>.lock` for a read-modify-write of the shared file PATH. Raises state_files.LockTimeout when another
	process holds it for 2 s; the body runs without the lock only when the lock file cannot be opened. For plugins; kit code uses
	state_files.locked."""

	def __init__(self, path):
		"""Remember the lock file name for PATH."""
		self.path = path + ".lock"
		self.f = None

	def __enter__(self):
		"""Open the lock file and wait up to 2 s for the exclusive lock."""
		sf = PC.state_files()
		identity = sf.lock_identity()
		try:
			os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
			self.f = open(self.path, "a+")
		except OSError:
			return self
		try:
			began = time.monotonic()
			if not PC.lock_ex(self.f, timeout=2.0):
				raise sf.lock_timeout(self.path, began, self.f)
			sf.record_lock(self.f, identity)
		except BaseException:
			self.__exit__()
			raise
		return self

	def __exit__(self, *exc):
		"""Close the lock file, which releases the lock."""
		try:
			if self.f:
				self.f.close()
		except Exception:
			pass


def keep_damaged(path):
	"""Move the unreadable state file PATH aside to `<path>.damaged-<time>` so a rewrite does not destroy it; returns the new name or None."""
	aside = "%s.damaged-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
	try:
		PC.replace_atomic(path, aside)
		return aside
	except OSError:
		return None


def locked_json_update(path, update, default=None, hook=True):
	"""Read the JSON file PATH (DEFAULT, or {}, when missing or corrupt), call UPDATE(state), write the result atomically; returns the new state.

	UPDATE may mutate the state in place and return None, or return a replacement. The whole step runs under the lock `<path>.lock`, so
	parallel hooks do not lose each other's updates. A corrupt file is copied to `<path>.damaged-<time>` before the new state is written.
	With HOOK (default) nothing is raised: without the lock, or with a file that cannot be read or written, the file stays untouched and
	the state is still returned. HOOK false (commands): these cases raise OSError. See state_files.update_json.
	"""
	def run(state):
		"""UPDATE with "mutated in place" (None) turned into the state."""
		result = update(state)
		return state if result is None else result
	return PC.state_files().update_json(path, run, default, hook=hook, fsync=False, tag="damaged", replace=replace_retry)


def safe_int(value, default):
	"""Return int(VALUE), or DEFAULT when VALUE is missing, `true` or not a number (configuration and environment values must never crash a hook)."""
	try:
		return int(value) if value not in (None, "") and value is not True else default
	except (TypeError, ValueError):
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
