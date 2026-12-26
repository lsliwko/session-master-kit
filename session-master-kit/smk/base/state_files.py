"""Reading and writing the kit's state files (JSON and JSONL) with one policy for errors. Loaded by platform_compat.state_files().

Operations: read_json, write_json, update_json (locked read-modify-write), read_jsonl, append_jsonl, rewrite_jsonl.

Policy:
- A JSONL line that is not valid is skipped by readers, kept unchanged by rewrites and reported once per process on stderr.
- A damaged JSON file (not JSON, or JSON of another type) is copied to `<file>.<tag>-<time>` before it is overwritten.
- A file that exists but cannot be read is never overwritten.
- A lock that cannot be taken within COMMAND_WAIT is an error (LockTimeout). A hook waits HOOK_WAIT and then goes on without writing.

Python 3.8+ standard library only. PC (platform_compat) is set by the loader.
"""
import itertools
import json
import os
import stat
import sys
import time

PC = globals().get("PC")	# platform_compat, injected by platform_compat.state_files()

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


class locked:
	"""Context manager: exclusive lock on `PATH + SUFFIX`, polled for at most WAIT seconds; raises LockTimeout, or OSError when the lock file cannot be opened.
	RECORD false leaves the owner record in the lock file as it is."""

	def __init__(self, path, wait=COMMAND_WAIT, suffix=".lock", *, record=True):
		"""Remember the lock file name and the wait time."""
		self.path, self.wait, self.record, self.f = path + suffix, wait, record, None

	def __enter__(self):
		"""Take the lock."""
		os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
		f = open(self.path, "a+")
		try:
			identity = lock_identity()
			began = time.monotonic()
			end, n = began + self.wait, 0
			while not PC.lock_try(f):
				if time.monotonic() >= end:
					raise lock_timeout(self.path, began, f, log_master=self.wait > 0)
				time.sleep(PC.backoff(n, 0.005, 0.1))
				n += 1
			self.began, self.acquired = began, time.monotonic()
			if self.record:
				record_lock(f, identity)
		except BaseException:
			f.close()
			raise
		self.f = f
		return self

	def __exit__(self, *exc):
		"""Release the lock by closing its file."""
		self.f.close()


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


def write_file(path, data, fsync=True, replace=None, mode=0o666):
	"""Write DATA (str or bytes) to a unique temp file in temp_folder(PATH) and move it into place with REPLACE(tmp, path)
	(default platform_compat.replace_atomic); the temp file is removed on error. MODE: access rights of the new file, less the umask."""
	os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
	tmp = "%s.tmp.%d.%d.%d" % (os.path.join(temp_folder(path), os.path.basename(path)), os.getpid(), int(time.time() * 1e6),
	                           next(_SEQ))	# unique per process and per call
	raw = data.encode("utf-8") if isinstance(data, str) else data
	try:
		with open(tmp, "wb", opener=lambda name, flags: os.open(name, flags, mode)) as f:
			f.write(raw)
			if fsync:
				f.flush()
				os.fsync(f.fileno())
		(replace or PC.replace_atomic)(tmp, path)
	except BaseException:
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


def load_json(path, kind=None):
	"""Read the JSON file PATH and return (status, data, why): status "ok", "missing", "damaged" (not JSON, or not of type KIND) or
	"unreadable" (any other OS error); data is None and WHY names the reason unless the status is "ok"."""
	stamp = _stamp(path)	# before the read: a file replaced during it is parsed again
	try:
		data = json.loads(_read_bytes(path).decode("utf-8"))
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
		base = old = "%s.%s-%s" % (path, tag, time.strftime("%Y%m%d-%H%M%S"))
		n = 1
		while os.path.exists(old):
			n += 1
			old = "%s-%d" % (base, n)
		write_file(old, raw)
	if old not in _REPORTED:
		_REPORTED[old] = 1
		_warn("%s is corrupt (%s): copied to %s; starting from an empty state" % (path, why, old))
	return old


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
	text = _dumps(data, dumps)
	protect(path, type(data), tag)
	write_file(path, text, fsync)


def update_json(path, fn, default=None, hook=False, wait=None, fsync=True, tag="corrupt", replace=None, **dumps):
	"""Locked read-modify-write of the JSON file PATH: call FN(state) and write what it returns (None = leave the file as it is).

	The state is DEFAULT (or {}) when the file is missing or damaged; a file of another JSON type counts as damaged. Returns the
	result of FN. WAIT = seconds to wait for the lock (COMMAND_WAIT, or HOOK_WAIT with HOOK).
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
		status, state, why = load_json(path, type(default))
		if status == "unreadable" and not hook:
			_guard_old(path, status, why, tag)
		new = fn(state if status == "ok" else default)
		if new is not None and lock is not None:
			text = json.dumps(new, **dumps)
			try:
				_guard_old(path, status, why, tag)
				write_file(path, text, fsync, replace)
			except OSError:
				if not hook:
					raise
		return new
	finally:
		if lock is not None:
			lock.__exit__()


# ---- JSONL files ----

def read_jsonl(path, valid=None, errors="strict"):
	"""Return [(line number, row, raw)] for the non-empty lines of PATH; a missing file gives [], other OS errors are raised.

	Each line is decoded (ERRORS = the decoding error handler) and parsed on its own: a line that is not JSON, or for which VALID(row) is
	false, has the row None. RAW = the stripped bytes of the line, so a rewrite can keep it."""
	try:
		data = _read_bytes(path)
	except FileNotFoundError:
		return []
	return parse_jsonl(data, valid, errors)


def parse_jsonl(data, valid=None, errors="strict"):
	"""read_jsonl for the bytes DATA."""
	out = []
	for i, raw in enumerate(data.split(b"\n"), 1):
		raw = raw.strip()
		if not raw:
			continue
		try:
			row = json.loads(raw.decode("utf-8", errors))
			if valid is not None and not valid(row):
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
	with f:
		for i, raw in enumerate(f, 1):
			raw = raw.strip()
			if not raw:
				continue
			try:
				row = json.loads(raw.decode("utf-8"))
			except Exception:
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
	data = _lines(rows, dumps)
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
	"""Repair the master inbox PATH when its read cursor is past the last row (the file was overwritten or cut): every row is unread again,
	post numbers go on above all given ones and one alarm post says so. The caller holds the guard of the inbox. True when repaired."""
	cursor = os.path.splitext(path)[0] + ".cursor"
	cur = _inbox_number(cursor)
	if not cur or os.path.exists(path + ".pending"):	# an interrupted archive is finished first
		return False
	rows = read_jsonl(path, is_object, errors="replace")
	if cur <= len(rows):
		return False
	out = [row if row is not None and row.pop("handled", None) is not None else raw for _, row, raw in rows]
	out.append({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": "inbox", "pid": None,
	            "text": "INBOX ALARM: the read position (%d) was past the %d row(s) of %s: it was overwritten or cut, posts may be lost. "
	                    "All rows are unread again." % (cur, len(rows), path)})
	write_file(path + ".offset", str(max(_inbox_number(path + ".offset") + cur, _inbox_number(path + ".top"))))
	write_file(cursor, "0")	# before the rows: a stop in between never leaves them read
	rewrite_jsonl(path, out, ensure_ascii=False)
	return True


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
