"""Reading and writing the kit's state files (JSON and JSONL).

Operations: read_json, write_json, update_json (locked read-modify-write), read_jsonl, append_jsonl, rewrite_jsonl.

Policy:
- A JSONL line that is not valid is skipped by readers, kept unchanged by rewrites and reported once per process on stderr.
- A damaged JSON file (not JSON, or JSON of another type) is copied to `<file>.<tag>-<time>` before it is overwritten.
- A file that exists but cannot be read is never overwritten.
- A lock that cannot be taken within COMMAND_WAIT is an error (LockTimeout). A hook waits HOOK_WAIT and then goes on without writing.

The session and provider entry points select their own lock, backup and write policies.
"""
import itertools
import json
import os
import stat
import sys
import threading
import time
import weakref

from smk.base import platform_compat as PC
from smk.base.errors import KitError

COMMAND_WAIT = 30.0	# seconds a command waits for a lock before it fails
HOOK_WAIT = 2.0	# seconds a hook waits for a lock before it goes on without writing
LOCK_COMMAND = "unknown"	# only registered command names supplied by the dispatcher
_READ_RETRY_SECONDS = 2.0	# Windows: how long a read is retried while another process replaces the file
_SEQ = itertools.count()
_REPORTED = {}	# path -> number of damaged lines already reported; name of a backup -> 1


class LockTimeout(OSError):
	"""The lock of a state file is still held by another process after the wait time."""


_LOCK_MARK = b"SMK1 "
_LOCK_SELF = (None, None)


def lock_identity():
	"""Cache only our own start token, keyed by PID so a fork gets a new identity. Look it up before taking the lock."""
	global _LOCK_SELF
	pid = os.getpid()
	if _LOCK_SELF[0] != pid:
		try:
			start = PC.lock_process_start(pid)
		except Exception:
			start = None
		_LOCK_SELF = (pid, start or None)
	return _LOCK_SELF


def record_lock(f, identity):
	"""Record the last acquisition in a dedicated guard, never replacing the locked inode or overwriting foreign data."""
	try:
		fd = f.fileno()
		st = os.fstat(fd)
		if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 1024 or os.path.islink(f.name):
			return
		# Leave byte zero to Windows byte-range locking. Use the same descriptor throughout.
		pos = os.lseek(fd, 0, os.SEEK_CUR)
		try:
			if st.st_size:
				os.lseek(fd, 0, os.SEEK_SET)
				# A failed first write may have left only the reserved byte.
				if os.read(fd, 1 + len(_LOCK_MARK)) not in (b"\0", b"\0" + _LOCK_MARK):
					return
			rec = dict(pid=identity[0], lstart=identity[1], acquired=time.time())
			if LOCK_COMMAND != "unknown":
				rec["command"] = LOCK_COMMAND[:64]	# a registered command name, never its arguments
			raw = json.dumps(rec).encode("ascii")
			os.ftruncate(fd, 1)
			os.lseek(fd, 1, os.SEEK_SET)
			os.write(fd, _LOCK_MARK + raw)
		finally:
			os.lseek(fd, pos, os.SEEK_SET)
	except Exception:
		pass	# A diagnostic write must never invalidate a successful acquisition.


def lock_record(f):
	"""Read a bounded snapshot after byte zero. A concurrent rewrite can leave an incomplete record."""
	try:
		fd = f.fileno()
		if not stat.S_ISREG(os.fstat(fd).st_mode):
			return {}
		pos = os.lseek(fd, 0, os.SEEK_CUR)
		try:
			os.lseek(fd, 1, os.SEEK_SET)
			raw = os.read(fd, 1024)
		finally:
			os.lseek(fd, pos, os.SEEK_SET)
		if raw.startswith(_LOCK_MARK):
			rec = json.loads(raw[len(_LOCK_MARK):])
			if isinstance(rec, dict):
				return rec
	except (AttributeError, OSError, TypeError, ValueError, RecursionError):
		pass
	return {}


def lock_details(record, waited=None):
	"""Describe a guard or lease observation without changing the lock. A matching PID alone cannot establish identity."""
	pid, start, acquired = (record.get(k) for k in ("pid", "lstart", "acquired"))
	if type(pid) is not int or not 0 < pid <= 2147483647:
		pid = None
	if not isinstance(start, str) or not start.strip() or start == "0" or len(start) > 128 or not start.isprintable():
		start = None
	now = time.time()
	if type(acquired) not in (int, float) or not 0 < acquired <= now:
		acquired = None
	state = "unknown"
	if pid:
		try:
			current = PC.lock_process_start(pid)
			if current == "":
				state = "stale"
			elif start and current and current != "0":
				state = "alive" if current == start else "recycled"
		except Exception:
			pass	# Inaccessible process information is inconclusive.
	info = dict(pid=pid, lstart=start, acquired=acquired, owner_state=state,
	            held_seconds=now - acquired if acquired else None, waited_seconds=waited)
	command = record.get("command")
	if isinstance(command, str) and 0 < len(command) <= 64 and command.isprintable():
		info["command"] = command
	return info


def lock_info(path):
	"""Return the observed owner of a busy guard, or None for a free or missing guard. Never create a lock on inspection."""
	try:
		with open(path, "rb", buffering=0) as f:
			if PC.lock_try(f):
				PC.lock_un(f)
				return None
			record = lock_record(f)
	except FileNotFoundError:
		return None
	except OSError:
		record = {}
	return lock_details(record)


def log_error(folder, line, limit=65536):
	"""Append a bounded diagnostic without waiting for the log or following redirected files."""
	path = os.path.join(folder, "hook-errors.log")
	for target in (path, path + ".lock"):
		if os.path.lexists(target):
			st = os.lstat(target)
			if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
				return
	data = (line + "\n").encode("utf-8")
	with locked(path, 0):
		with open(path, "ab") as f:
			if f.tell() + len(data) > limit:
				f.truncate(0)
			f.write(data)


def lock_timeout(path, began, guard=None, lease=None, *, log_master=False):
	"""Build a one-line timeout with structured details. Do not retry the lock or read protected data after the deadline."""
	waited = max(0.0, time.monotonic() - began)
	if lease is None:
		record = lock_record(guard)
		message = "%s is locked by another process" % path
	else:
		record = lease
		message = "lease %s held by %s" % (path, record.get("holder") or "unknown")
	info = lock_details(record, waited)
	message += " (waited %s)" % PC.format_seconds(waited)
	if info["pid"]:
		message += " recorded owner pid=%d (%s)" % (info["pid"], info["owner_state"])
		if info.get("command"):
			message += " command=%s" % info["command"]
		if info["lstart"]:
			message += " lstart=%s" % info["lstart"]
	if info["acquired"]:
		message += " acquired=%s held %s" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(info["acquired"])),
		                                     PC.format_seconds(info["held_seconds"]))
	error = (LockTimeout if lease is None else TimeoutError)(message)
	error.details = info
	if log_master and os.path.basename(path) == "master.json.flock":
		try:
			# The record can predate the current holder. Never copy its free-form start token or the command arguments.
			line = ("%s LockTimeout lock=master.json.flock command=%s waiter_pid=%d waited_seconds=%.3f "
			        "recorded_owner_pid=%s owner_state=%s acquired=%s held_seconds=%s" %
			        (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), LOCK_COMMAND[:64], os.getpid(), waited,
			         info["pid"], info["owner_state"], info["acquired"], info["held_seconds"]))
			log_error(os.path.dirname(path), line)
		except Exception:
			pass	# A busy or unwritable log must not replace the original error.
	return error


_HELD = threading.local()	# .files: weak references to the lock files of this thread, the newest last


def entered(f):
	"""Note that this thread has locked the open file F; its locked section lasts until F is closed."""
	_HELD.files = [ref for ref in getattr(_HELD, "files", ()) if in_section(ref)] + [weakref.ref(f)]


def in_section(ref):
	"""True while the locked section REF (from section()) has not ended; None is no section."""
	f = ref and ref()
	return f is not None and not f.closed


def section():
	"""The innermost locked section this thread is in, or None."""
	return next((ref for ref in reversed(getattr(_HELD, "files", ())) if in_section(ref)), None)


def acquire(f, wait, *, record=True, policy="session", identity=None, path=None):
	"""Lock an open file. Session guards can also be ordinary files. State locks measure the elapsed
	wait and hold time. Plugin locks have no effect on the current thread's session read guards."""
	if path is None:
		path = str(getattr(f, "name", "lock file"))
	if identity is None and (record or policy == "session"):
		identity = lock_identity()
	began = time.monotonic()
	if policy == "session" and os.path.basename(path) == "master.json.flock":
		end, attempt = began + wait, 0
		while not PC.lock_try(f):
			remaining = end - time.monotonic()
			if remaining <= 0:
				raise lock_timeout(path, began, f, log_master=record and wait > 0)
			time.sleep(min(remaining, PC.backoff(attempt, 0.005, 0.025)))
			attempt += 1
	elif policy == "state":
		if not PC.lock_ex(f, began + wait - time.monotonic()):
			raise lock_timeout(path, began, f, log_master=wait > 0)
	elif not PC.lock_ex(f, timeout=wait):
		raise lock_timeout(path, began, f)
	timing = (began, time.monotonic()) if policy == "state" else None
	if record and (policy != "session" or path.endswith((".lock", ".flock", ".guard"))):
		record_lock(f, identity)
	if policy != "plugin":
		entered(f)
	return timing


class blocking_lock:
	"""A binary guard with a caller-supplied blocking OS lock and no owner record."""

	def __init__(self, folder, name, take):
		os.makedirs(folder, exist_ok=True)
		self.path = os.path.join(folder, name)
		self.take = take

	def __enter__(self):
		self.f = open(self.path, "a+b")
		self.take(self.f)
		return self

	def __exit__(self, *exc):
		self.f.close()


class locked:
	"""Context manager: exclusive lock on `PATH + SUFFIX`, waited for at most WAIT seconds; raises LockTimeout, or OSError when the lock file cannot be opened.
	RECORD false preserves the existing owner record. OPTIONAL_OPEN selects the plugin policy on open and close errors."""

	def __init__(self, path, wait=COMMAND_WAIT, suffix=".lock", *, record=True, optional_open=False):
		"""Remember the lock file name and the wait time."""
		self.optional_open = optional_open
		self.path, self.wait, self.record, self.f = path + suffix, wait, record, None

	def __enter__(self):
		"""Take the lock."""
		identity = lock_identity() if self.optional_open else None
		try:
			os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
			f = open(self.path, "a+")
		except OSError:
			if self.optional_open:
				return self
			raise
		try:
			if self.optional_open:
				self.f = f
				acquire(f, self.wait, path=self.path, identity=identity, policy="plugin")
			else:
				self.began, self.acquired = acquire(f, self.wait, path=self.path, record=self.record, policy="state")
		except BaseException:
			if self.optional_open:
				self.__exit__()
			else:
				f.close()
			raise
		self.f = f
		return self

	def __exit__(self, *exc):
		"""Close the guard. The plugin interface ignores close errors."""
		if not self.optional_open:
			self.f.close()
			return
		try:
			if self.f:
				self.f.close()
		except Exception:
			pass


def retry_sleep(attempt):
	"""Return the jittered backoff in seconds before retry number `attempt` (exponential, at most 0.1 s)."""
	import random
	return min(0.1, 0.005 * (2 ** min(int(attempt), 8))) * (0.5 + random.random() / 2)


def unlink_retry(path, seconds=2.0, missing_ok=True):
	"""os.unlink(PATH), retried on PermissionError; a missing file is fine when MISSING_OK. -> True when the file was removed."""
	deadline = time.time() + seconds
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
			time.sleep(retry_sleep(n))
			n += 1


def open_retry(path, mode="r", seconds=2.0, **kw):
	"""open(PATH, MODE, **KW), retried on PermissionError (a concurrent replace onto PATH on Windows). FileNotFoundError is raised at once."""
	deadline = time.time() + seconds
	if "b" not in mode:
		kw.setdefault("encoding", "utf-8")
	n = 0
	while True:
		try:
			return open(path, mode, **kw)
		except PermissionError:
			if time.time() >= deadline:
				raise
			time.sleep(retry_sleep(n))
			n += 1


def _read_bytes(path):
	"""Return the bytes of PATH; a Windows sharing violation (a replace in progress) is retried for up to 2 s."""
	end, n = time.monotonic() + _READ_RETRY_SECONDS, 0
	while True:
		try:
			with open(path, "rb") as f:
				return f.read()
		except PermissionError:
			if not PC.is_windows() or time.monotonic() >= end:
				raise
			time.sleep(PC.backoff(n, 0.005, 0.1))
			n += 1


def temp_folder(path):
	"""The folder for a temp file that is moved over PATH: the temporary folder of its project, elsewhere the folder of PATH."""
	return PC.TEMP_PLACE and PC.TEMP_PLACE(path) or os.path.dirname(os.path.abspath(path))


def temp_name(path, sequence=None):
	"""Each caller can keep its own sequence of project-local temporary names."""
	folder = temp_folder(path)
	suffix = ".tmp.%d.%d.%d" % (os.getpid(), int(time.time() * 1e6), next(_SEQ if sequence is None else sequence))
	tmp = os.path.join(folder, os.path.basename(path) + suffix)
	if PC.is_windows() and len(tmp.encode("utf-16-le", "surrogatepass")) >= 520:	# MAX_PATH includes the terminating zero
		return os.path.join(folder, "smk" + suffix)
	return tmp


def write_file(path, data, fsync=True, replace=None, mode=0o666, *, stage=False, installer_temp=None):
	"""Write bytes or UTF-8 text to a temporary file and replace PATH, or return the staged name.
	State files use MODE less the umask. The installer applies its mode after closing the file."""
	if installer_temp:
		os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
		tmp = installer_temp(path)
	else:
		os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
		tmp = temp_name(path)
		if isinstance(data, str):
			data = data.encode("utf-8")
	try:
		if installer_temp:
			f = PC.text_open(tmp, "wb")
		else:
			f = open(tmp, "wb", opener=lambda name, flags: os.open(name, flags, mode))
		with f:
			f.write(data.encode("utf-8") if installer_temp and not isinstance(data, bytes) else data)
			if fsync:
				f.flush()
				os.fsync(f.fileno())
		if installer_temp and mode is not None:
			PC.apply_mode(tmp, mode)
		if stage:
			return tmp
		(replace or PC.replace_atomic)(tmp, path)
	except BaseException:
		if installer_temp:
			if os.path.exists(tmp):
				os.unlink(tmp)
		else:
			try:
				os.unlink(tmp)
			except OSError:
				pass
		raise


# ---- JSON files ----

_PARSED = {}	# path -> (stamp, kind) of the content this process parsed last without an error


def _stamp(path):
	"""Identity of the content and the permissions of PATH (writers replace the file: a new content has a new inode); None without a file."""
	try:
		st = os.stat(path)
	except OSError:
		return None
	return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def load_json(path, kind=None, decode=None):
	"""Read the JSON file PATH and return (status, data, why): status "ok", "missing", "damaged" (not JSON, or not of type KIND) or
	"unreadable" (any other OS error); data is None and WHY names the reason unless the status is "ok". DECODE(bytes) replaces the parse."""
	stamp = _stamp(path)	# before the read: a file replaced during it is parsed again
	try:
		raw = _read_bytes(path)
		if not decode and (os.path.basename(path).endswith(".decision-exports.json") or os.path.basename(path) in (
		        "procs.json", "command-refusals.json", "author-shown.json", "general-settings.json", "dashboard-view-settings.json", "runners.json")):
			from smk.base import local_rows, versions
			data = local_rows.document(path, versions.loads(raw))
		else:
			data = decode(raw) if decode else json.loads(raw.decode("utf-8"))
	except FileNotFoundError:
		return "missing", None, "no such file"
	except OSError as ex:
		return "unreadable", None, str(ex)
	except (ValueError, RecursionError) as ex:
		return "damaged", None, str(ex)
	if kind is not None and not isinstance(data, kind):
		return "damaged", None, "not a JSON " + kind.__name__
	_PARSED[path] = stamp, kind
	return "ok", data, ""


def read_json(path, default=None, kind=None):
	"""Return the JSON content of PATH, or DEFAULT when it is missing, unreadable, damaged or not of type KIND. The file is not changed."""
	status, data, _ = load_json(path, kind)
	return data if status == "ok" else default


class Unreadable(threading.local):
	"""State files whose read failed with an OS error (not missing, not corrupt), per thread: never overwritten with what that thread made of
	the empty result. A later successful read ends that, but not while the locked section (`lock_ex`, `state_files.locked`) of the failed
	read lasts: in it the first, empty result is still in use."""

	def __init__(self):
		self.paths = {}	# path -> section of the failed read; None = the next successful read ends the mark

	def add(self, path, section=None):
		self.paths[path] = section

	def read(self, path):
		"""PATH was read now."""
		if path in self.paths and not in_section(self.paths[path]):
			del self.paths[path]

	def __contains__(self, path):
		return path in self.paths

	def clear(self):
		self.paths.clear()


def state_corrupt(path, why, empty, backed_up):
	"""10.8.1: a corrupt state file is copied to PATH.corrupt-<ts> once (with a warning) before a writer can replace it."""
	if path not in backed_up:
		backed_up.add(path)
		try:
			backup_damaged(path, why)
		except OSError:
			pass
	return empty


def read_state_json(path, kind, unreadable, backed_up):
	"""Read a JSON state file of type KIND (list/dict): missing -> empty; corrupt -> backup + empty; OS error -> empty + write refused."""
	status, data, why = load_json(path, kind)
	if status == "unreadable":
		unreadable.add(path, section())
		return kind()
	unreadable.read(path)
	if status == "damaged":
		return state_corrupt(path, why, kind(), backed_up)
	return data if status == "ok" else kind()


def write_state_json(path, data, unreadable):
	"""Atomically write a state file; raise OSError instead when its previous content could not be read (to avoid overwriting it)."""
	if path in unreadable:
		unreadable.add(path)	# refused until the file has been read again
		raise OSError("%s could not be read; not overwriting it (retry)" % path)
	write_json(path, data, indent=1, ensure_ascii=False)


def read_text_json(path, opener, retries=0, pause=0.1):
	"""Read JSON through a text opener. A missing file never waits."""
	for again in range(retries, -1, -1):
		try:
			with opener(path) as f:
				return json.load(f)
		except FileNotFoundError:
			raise
		except OSError:
			if not again:
				raise
			time.sleep(pause)


def write_text_if_changed(path, text, tmp, replace):
	"""Publish text with native newlines. Leave a failed temporary file for the next attempt."""
	try:
		with open(path, encoding="utf-8") as f:
			if f.read() == text:
				return
	except (OSError, ValueError):
		pass
	with open(tmp, "w", encoding="utf-8") as f:
		f.write(text)
	replace(tmp, path)


def _backup_name(path, tag):
	"""First dated name for a copy or a move beside the original."""
	return "%s.%s-%s" % (path, tag, time.strftime("%Y%m%d-%H%M%S"))


def backup_damaged(path, why, tag="corrupt"):
	"""Copy the damaged file PATH to `PATH.<TAG>-<time>`, report it on stderr (once per process) and return the copy's name; raises OSError when the copy fails.
	An existing copy with the same content is reused and no existing copy is overwritten."""
	import glob
	raw = _read_bytes(path)
	for old in glob.glob("%s.%s-*" % (glob.escape(path), tag)):
		try:
			if os.path.getsize(old) == len(raw) and _read_bytes(old) == raw:
				break
		except OSError:
			continue
	else:
		base = old = _backup_name(path, tag)
		n = 1
		while os.path.exists(old):
			n += 1
			old = "%s-%d" % (base, n)
		write_file(old, raw)
	if old not in _REPORTED:
		_REPORTED[old] = 1
		_warn("%s is corrupt (%s): copied to %s; starting from an empty state" % (path, why, old))
	return old


def set_aside(path, transfer, tag="damaged", *, epoch=False):
	"""Reserve a dated name for TRANSFER and return it, or None on failure. EPOCH moves directly and propagates errors."""
	if epoch:
		# The queue moves directly, even if the same second already has a backup.
		aside = "%s.%s-%d" % (path, tag, int(time.time()))
		transfer(path, aside)
		return aside
	first = aside = _backup_name(path, tag)
	n = 1
	try:
		while True:
			try:
				os.close(os.open(aside, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))	# reserves the name
				break
			except FileExistsError:
				n += 1
				aside = "%s-%d" % (first, n)
		try:
			transfer(path, aside)
		except OSError:
			os.remove(aside)
			raise
		return aside
	except OSError:
		return None


def _guard_old(path, status, why, tag):
	"""Before PATH is replaced: back it up when STATUS is "damaged", refuse with OSError when it is "unreadable"."""
	if status == "unreadable":
		raise OSError("%s could not be read (%s); not overwriting it" % (path, why))
	if status == "damaged":
		backup_damaged(path, why, tag)


def protect(path, kind=None, tag="corrupt"):
	"""Call this before PATH is replaced by other code: a damaged file (not JSON, or not of type KIND) is backed up; raises OSError when
	the file cannot be read or backed up."""
	if path in _PARSED and _PARSED[path] == (_stamp(path), kind):
		return	# parsed by this process and unchanged since
	status, _, why = load_json(path, kind)
	_guard_old(path, status, why, tag)


def _dumps(data, dumps):
	"""json.dumps(); before 3.13 an indented list gets one row per line, each made by the C encoder (indent uses the Python one there)."""
	if sys.version_info >= (3, 13) or dumps.get("indent") is None or type(data) is not list or not data:
		return json.dumps(data, **dumps)
	one = json.JSONEncoder(**dict(dumps, indent=None)).encode
	return "[\n" + ",\n".join([one(x) for x in data]) + "\n]"


def write_json(path, data, fsync=True, tag="corrupt", **dumps):
	"""Replace the JSON file PATH with DATA; a damaged old file is backed up first and an unreadable one is not overwritten (OSError).
	DUMPS = options of json.dumps."""
	from smk.base import local_rows
	text = _dumps(local_rows.document(path, data, True), dumps)
	protect(path, type(data), tag)
	write_file(path, text, fsync)


def update_json(path, fn, default=None, hook=False, wait=None, fsync=True, tag="corrupt", replace=None, codec=None, *, in_place=False, **dumps):
	"""Locked read-modify-write of the JSON file PATH: call FN(state) and write what it returns (None = leave the file as it is).

	With IN_PLACE a result of None saves the mutated state. The state is DEFAULT (or {}) when the file is missing or damaged.
	A file of another JSON type counts as damaged. Returns the result to save. WAIT = seconds to wait for the lock (COMMAND_WAIT, or HOOK_WAIT with HOOK).
	HOOK false: a missed lock, an unreadable file and a failed write raise OSError.
	HOOK true: FN still runs once on the state that can be read, nothing is written and no OSError is raised."""
	default = {} if default is None else default
	lock = None
	try:
		lock = locked(path, (HOOK_WAIT if hook else COMMAND_WAIT) if wait is None else wait).__enter__()
	except OSError:
		if not hook:
			raise
	try:
		status, state, why = load_json(path, type(default), codec and codec.decode)
		if status == "unreadable" and not hook:
			_guard_old(path, status, why, tag)
		current = state if status == "ok" else default
		new = fn(current)
		if in_place and new is None:
			new = current
		if new is not None and lock is not None:
			from smk.base import local_rows
			text = codec.encode(new) if codec else json.dumps(local_rows.document(path, new, True), **dumps)
			try:
				_guard_old(path, status, why, tag)
				write_file(path, text, fsync, replace)
				if codec:
					codec.written(path, new, text)
			except OSError:
				if not hook:
					raise
		return new
	finally:
		if lock is not None:
			lock.__exit__()


# ---- JSONL files ----

def read_jsonl(path, valid=None, errors="strict", *, preview=False):
	"""Return [(line number, row, raw)] for the non-empty lines of PATH; a missing file gives [], other OS errors are raised.

	Each line is decoded (ERRORS = the decoding error handler) and parsed on its own: a line that is not JSON, or for which VALID(row) is
	false, has the row None. RAW = the stripped bytes of the line, so a rewrite can keep it."""
	try:
		data = _read_bytes(path)
	except FileNotFoundError:
		return []
	return parse_jsonl(data, valid, errors, name=os.path.basename(path), preview=preview)


def parse_jsonl(data, valid=None, errors="strict", *, name=None, preview=False):
	"""read_jsonl for the bytes DATA. Only a read-only preview may skip an unsupported version."""
	from smk.base import local_rows, versions
	versioned = name in local_rows.FIELDS
	out = []
	for i, raw in enumerate(data.split(b"\n"), 1):
		raw = raw.strip()
		if not raw:
			continue
		try:
			text = raw.decode("utf-8", errors)
			row = local_rows.read(name, versions.loads(text)) if versioned else json.loads(text)
			if valid is not None and not valid(row):
				row = None
		except KitError as ex:
			if not preview:
				raise KitError(f"{name} line {i}: {ex}") from ex
			raw = f"{name} line {i}: {ex}".encode("utf-8")
			row = None
		except Exception:
			row = None
		out.append((i, row, raw))
	return out


def is_object(row):
	"""True for a JSON object (the usual VALID of read_jsonl)."""
	return isinstance(row, dict)


def iter_rows(path, damaged=None):
	"""Yield the JSON objects of the JSONL file PATH line by line: neither the whole file nor its raw lines are held next to the rows.
	OS errors (also a missing file) are raised; DAMAGED (a list) collects the numbers of the lines that are not JSON objects."""
	end, n = time.monotonic() + _READ_RETRY_SECONDS, 0
	while True:
		try:
			f = open(path, "rb")
			break
		except PermissionError:	# a Windows sharing violation (a replace in progress), as in _read_bytes
			if not PC.is_windows() or time.monotonic() >= end:
				raise
			time.sleep(PC.backoff(n, 0.005, 0.1))
			n += 1
	from smk.base import local_rows, versions
	name = os.path.basename(path)
	decode = versions.loads if name in local_rows.FIELDS else json.loads
	with f:
		for i, raw in enumerate(f, 1):
			raw = raw.strip()
			if not raw:
				continue
			try:
				row = decode(raw.decode("utf-8"))
				if isinstance(row, dict):
					row = local_rows.read(name, row)
			except KitError:
				if name != "master-inbox.jsonl":
					raise
				row = None
			except (ValueError, RecursionError):
				row = None
			if isinstance(row, dict):
				yield row
			elif damaged is not None:
				damaged.append(i)


def read_rows(path):
	"""Return the JSON objects of the JSONL file PATH ([] when it is missing or unreadable); damaged lines are skipped and reported."""
	damaged = []
	try:
		rows = list(iter_rows(path, damaged))
	except OSError:
		return []
	report_damaged(path, damaged)
	return rows


def report_damaged(path, numbers):
	"""Report the damaged line NUMBERS of PATH on stderr, once per process and again only when there are more of them."""
	if len(numbers) > _REPORTED.get(path, 0):
		_REPORTED[path] = len(numbers)
		_warn("%s: %d damaged line(s) skipped and kept, first: line %d" % (path, len(numbers), numbers[0]))


def _warn(text):
	"""Write one warning line to stderr; never raises."""
	try:
		print("WARNING: " + text, file=sys.stderr)
	except Exception:
		pass


def _lines(rows, dumps):
	"""Return the bytes of the JSONL ROWS; a row given as bytes is a line that is written unchanged."""
	return b"".join((r if isinstance(r, bytes) else json.dumps(r, **dumps).encode("utf-8")) + b"\n" for r in rows)


def append_jsonl(path, rows, fsync=False, **dumps):
	"""Append ROWS to PATH in one write; the caller holds the lock of the file. When the last line is cut (no line end), a line end is
	written first, so the new row stays readable."""
	from smk.base import local_rows
	data = _lines(local_rows.append(path, rows), dumps)
	if not data:
		return
	os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
	with open(path, "a+b") as f:
		if f.seek(0, 2):
			f.seek(-1, 2)
			if f.read(1) != b"\n":
				data = b"\n" + data
			f.seek(0, 2)
		f.write(data)
		if fsync:
			f.flush()
			os.fsync(f.fileno())


def _inbox_number(path):
	"""The number a file beside an inbox holds (cursor, offset, top); 0 when it is missing or damaged."""
	try:
		return max(0, int(_read_bytes(path).strip() or 0))
	except (FileNotFoundError, ValueError):
		return 0


def heal_inbox(path):
	"""Repair the master inbox PATH when its read cursor is past the last row or a given post number is (the file was overwritten or cut):
	every row is unread again, post numbers go on above all given ones and one alarm post says so. The caller holds the guard of the inbox. True when repaired."""
	cursor = os.path.splitext(path)[0] + ".cursor"
	cur = _inbox_number(cursor)
	if os.path.exists(path + ".pending"):	# an interrupted archive is finished first
		return False
	try:
		count = sum(1 for line in _read_bytes(path).split(b"\n") if line.strip())
	except FileNotFoundError:
		count = 0
	if cur <= count and not (_inbox_number(path + ".top") > _inbox_number(path + ".offset") + count):
		return False
	rows = read_jsonl(path, is_object, errors="replace")
	out = [row if row is not None and row.pop("handled", None) is not None else raw for _, row, raw in rows]
	out.append({"schema": 1, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "project_id": "home", "from": "inbox", "pid": None,
	            "text": "INBOX ALARM: the read position (%d) was past the %d row(s) of %s: it was overwritten or cut, posts may be lost. "
	                    "All rows are unread again." % (cur, len(rows), path)})
	write_file(path + ".offset", str(max(_inbox_number(path + ".offset") + cur, _inbox_number(path + ".top"))))
	write_file(cursor, "0")	# before the rows: a stop in between never leaves them read
	rewrite_jsonl(path, out, ensure_ascii=False)
	return True


def preview_inbox(path, *, heal=True):
	"""Read live or archived posts with physical positions intact. Only repair a readable live inbox under its guard."""
	if heal:
		try:
			heal_inbox(path)
		except KitError as ex:
			_warn(f"Inbox repair unavailable: {ex}")
	try:
		data = _read_bytes(path)
	except FileNotFoundError:
		return []
	return parse_jsonl(data, is_object, errors="replace", name="master-inbox.jsonl", preview=True)


def append_inbox(path, entry):
	"""Append the post ENTRY to the master inbox PATH (repaired first) and return its number. The caller holds the guard of the inbox."""
	heal_inbox(path)
	append_jsonl(path, [entry], ensure_ascii=False)	# a cut last line (writer killed mid-append) does not swallow this post
	with open(path, "rb") as f:	# bytes: one invalid UTF-8 byte must not fail the post after it is stored
		n = _inbox_number(path + ".offset") + sum(1 for line in f if line.strip())
	try:	# the highest number given, for a later repair
		write_file(path + ".top", str(max(n, _inbox_number(path + ".top"))), fsync=False)
	except OSError:
		pass
	return n


def rewrite_jsonl(path, rows, fsync=True, **dumps):
	"""Replace PATH atomically with ROWS; the caller holds the lock of the file and passes damaged lines as their raw bytes."""
	write_file(path, _lines(rows, dumps), fsync)
