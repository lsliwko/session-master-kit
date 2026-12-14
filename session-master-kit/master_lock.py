"""Platform helpers, locks, leases, process table and master-lock primitives of master.py; run inside its namespace by master._include."""
PLATFORM = sys.platform  # tests monkeypatch this ("win32", "linux", "darwin")


def is_windows():
	"""True on Windows."""
	return PLATFORM.startswith("win")


for _s in (sys.stdin, sys.stdout, sys.stderr):  # hook JSON and output are UTF-8 on every OS (Windows default is cp1252)
	try:
		_s.reconfigure(encoding="utf-8", errors="replace")
	except Exception:
		pass

if is_windows():  # text files are UTF-8 on every OS: shadow the builtin open() in this module only
	import builtins as _builtins

	def open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, **k):
		"""open() that reads and writes text as UTF-8 by default (Windows default encodings differ)."""
		return _builtins.open(file, mode, buffering, None if "b" in mode else (encoding or "utf-8"), errors, newline, **k)


def lock_ex(f):
	"""Exclusive lock on the open file F (blocks). Windows: one byte at offset 0 via msvcrt.locking, polled."""
	if is_windows():
		import msvcrt
		n = 0
		while True:
			try:
				f.seek(0)
				msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
				return
			except OSError:
				time.sleep(_backoff(n, 0.02, 0.25))	# 10.8.0: bounded jittered backoff instead of a fixed 50 ms poll
				n += 1
	else:
		import fcntl
		fcntl.flock(f, fcntl.LOCK_EX)


def lock_try(f):
	"""Non-blocking exclusive lock: True = got it, False = somebody else holds it."""
	if is_windows():
		import msvcrt
		try:
			f.seek(0)
			msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
			return True
		except OSError:
			return False
	import fcntl
	try:
		fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
		return True
	except OSError:
		return False


def lock_un(f):
	"""Release the lock taken by lock_ex / lock_try on F."""
	if is_windows():
		import msvcrt
		try:
			f.seek(0)
			msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
		except OSError:
			pass
	else:
		import fcntl
		fcntl.flock(f, fcntl.LOCK_UN)


def _backoff(attempt, base=0.02, cap=0.5):
	"""10.8.0: bounded exponential backoff with jitter (50-100 % of the step) so parallel agents do not retry in lockstep."""
	import random
	return min(cap, base * (2 ** min(int(attempt), 16))) * (0.5 + random.random() / 2)


# ---- 10.8.0 lease locks (T63): a lease is a file {pid, lstart, token, heartbeat, ttl}. The holder refreshes `heartbeat` every ttl/3.
# A lease is reclaimed only when ALL hold: heartbeat older than ttl, owner_state() == "dead" (positive evidence), and the same
# facts hold again under the reclaim guard. A live holder (even a hung one) and an unknown owner are never reclaimed.
LEASE_TTL = 30.0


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


def locked_json_update(path, fn, default=None):
	"""Read-modify-write of the JSON file PATH under an exclusive lock on PATH.lock, so concurrent sessions never lose an update.
	FN(state) mutates and returns the new state (None = leave the file untouched); the state is DEFAULT (or {}) when the file is
	missing or invalid. The file is replaced atomically. Returns what FN returned."""
	os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
	with open(path + ".lock", "a+") as g:
		lock_ex(g)
		try:
			with _open_retry(path, encoding="utf-8") as f:
				state = json.load(f)
		except Exception:
			state = {} if default is None else default
		new = fn(state)
		if new is not None:
			_write_json_atomic(path, new)
		return new


def _lease_read(path):
	"""Return the lease file's dictionary, or None when it is missing, unreadable or not a JSON object."""
	try:
		with _open_retry(path, encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else None
	except (OSError, ValueError):
		return None


class _LeaseGuard:
	"""Short flock on PATH.guard: serializes reclaim, heartbeat and release of one lease (flock dies with the process)."""
	def __init__(self, path):
		"""Guard file lock next to PATH (PATH.guard)."""
		self.path = path + ".guard"

	def __enter__(self):
		"""Open the guard file and take its exclusive lock."""
		self.f = _builtins_open(self.path, "a+")
		lock_ex(self.f)
		return self

	def __exit__(self, *a):
		"""Release the guard lock and close the file."""
		try:
			lock_un(self.f)
		finally:
			self.f.close()


def _builtins_open(*a, **k):
	"""The real built-in open() (the module shadows open() on Windows for UTF-8)."""
	import builtins
	return builtins.open(*a, **k)


def lease_state(path, ttl=None, now=None):
	"""-> 'free' | 'held' (fresh heartbeat) | 'alive' (stale heartbeat, live owner: kept) | 'unknown' (kept) | 'stale' (reclaimable)."""
	d = _lease_read(path)
	now = time.time() if now is None else now
	if d is None:
		if not os.path.exists(path):
			return "free"
		try:
			age = now - os.path.getmtime(path)
		except OSError:
			return "free"
		# unreadable/empty: a crash between the O_EXCL create and the write. A live holder rewrites it within microseconds and then
		# heartbeats (mtime moves), so an unchanged mtime older than 2 * ttl is reclaimable (10.8.1: was 10 * ttl > every caller's timeout)
		return "stale" if age > 2 * (ttl or LEASE_TTL) else "unknown"
	t = float(d.get("ttl") or ttl or LEASE_TTL)
	if -t <= now - float(d.get("heartbeat") or 0) <= t:	# a heartbeat more than a TTL in the future = the clock was stepped back: judged by the owner, not trusted
		return "held"
	st = owner_state({"pid": d.get("pid"), "lstart": d.get("lstart")})
	return {"dead": "stale", "alive": "alive"}.get(st, "unknown")


def lease_acquire(path, ttl=None, holder="", timeout=None):
	"""Take the lease at PATH (creates it with O_EXCL); wait with bounded jittered backoff, reclaiming a dead holder's lease after its TTL.
	-> token dict (pass to lease_heartbeat / lease_release). TimeoutError when TIMEOUT seconds pass."""
	ttl = float(ttl or LEASE_TTL)
	os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
	me = os.getpid()
	my_start = proc_start_time(me)	# 10.8.1: once (Windows: one PowerShell process listing, not one per retry)
	deadline = None if timeout is None else time.time() + timeout
	n = denied = 0
	while True:
		tok = {"pid": me, "lstart": my_start, "token": "%d-%d-%d" % (me, int(time.time() * 1000), n),
		       "heartbeat": time.time(), "ttl": ttl, "holder": holder}
		try:
			fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
		except FileExistsError:
			fd, denied = None, 0
		except PermissionError:	# Windows: PermissionError while the file is being deleted = busy; a permanent one (read-only folder) ends in OSError
			fd = None
			denied = denied + 1 if not os.path.exists(path) else 0
			if denied >= 20:
				raise OSError("cannot create lease %s: permission denied" % path)
		if fd is not None:
			with os.fdopen(fd, "wb") as f:
				f.write(json.dumps(tok).encode("utf-8"))
			return tok
		if lease_state(path, ttl) == "stale":
			with _LeaseGuard(path):
				if lease_state(path, ttl) == "stale":	# recheck under the guard: the holder may have heartbeated or been replaced
					try:
						_unlink_retry(path)
					except PermissionError:
						pass	# still open elsewhere: treat as busy and retry
					else:
						continue
		if deadline is not None and time.time() >= deadline:
			raise TimeoutError("lease %s held by %s" % (path, (_lease_read(path) or {}).get("holder") or "unknown"))
		time.sleep(_backoff(n))
		n += 1


def lease_heartbeat(path, tok):
	"""Refresh the heartbeat; False when the lease is no longer ours (reclaimed or replaced)."""
	with _LeaseGuard(path):
		d = _lease_read(path)
		if not d or d.get("token") != tok["token"]:
			return False
		d["heartbeat"] = tok["heartbeat"] = time.time()
		P.write_atomic(path, json.dumps(d), fsync=False)	# 10.8.1: unique tmp + replace_retry (Windows sharing violations)
		return True


def lease_release(path, tok):
	"""Delete the lease file when it still carries the token `tok` (a lease taken over by someone else is left alone)."""
	with _LeaseGuard(path):
		d = _lease_read(path)
		if d and d.get("token") == tok["token"]:
			_unlink_retry(path)	# 10.8.1: retried on Windows; a lease left behind would block waiters for >= ttl


class lease:
	"""with lease(path, ttl, holder): ... holds the lease; a daemon thread refreshes the heartbeat every ttl/3 while the block runs."""
	def __init__(self, path, ttl=None, holder="", timeout=None):
		"""Lease at PATH with the given TTL, holder label and acquire timeout."""
		self.path, self.ttl, self.holder, self.timeout = path, float(ttl or LEASE_TTL), holder, timeout

	def __enter__(self):
		"""Acquire the lease and start the heartbeat thread."""
		import threading
		self.tok = lease_acquire(self.path, self.ttl, self.holder, self.timeout)
		self._stop = threading.Event()
		def beat():
			"""Refresh the lease heartbeat every third of the TTL until stopped or the lease is lost."""
			while not self._stop.wait(self.ttl / 3):
				try:
					if not lease_heartbeat(self.path, self.tok):
						return
				except Exception:
					pass
		self._t = threading.Thread(target=beat, daemon=True)
		self._t.start()
		return self.tok

	def __exit__(self, *a):
		"""Stop the heartbeat and release the lease."""
		self._stop.set()
		self._t.join(2)
		lease_release(self.path, self.tok)


_PS_RE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\w{3}\s+\w{3}\s+\d+\s+[\d:]+\s+\d{4})\s+(.*)$")
_WIN_PS_SCRIPT = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ErrorActionPreference='SilentlyContinue';"
                  "Get-CimInstance Win32_Process | ForEach-Object { [pscustomobject]@{p=[int]$_.ProcessId;pp=[int]$_.ParentProcessId;"
                  "c=$(if($_.CommandLine){$_.CommandLine}else{$_.Name});"
                  "s=$(if($_.CreationDate){([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds()}else{0})} } | ConvertTo-Json -Compress")
_WIN_CACHE = [0.0, []]


def etime_seconds(s):
	"""Convert a `ps` elapsed time ([[dd-]hh:]mm:ss) to seconds."""
	days, _, rest = s.strip().rpartition("-")
	parts = [int(x) for x in rest.split(":")]
	while len(parts) < 3:
		parts.insert(0, 0)
	return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def _ps_env():
	"""10.8.1: `ps lstart` is rendered in the observer's TZ and locale; a fixed UTC/C environment makes it comparable across processes."""
	env = dict(os.environ)
	lc_all = env.pop("LC_ALL", None)	# LC_ALL would override LC_TIME; keep its character set for the command column
	if lc_all:
		env["LC_CTYPE"] = lc_all
	env.update({"TZ": "UTC0", "LC_TIME": "C"})
	return env


_LSTART_FMT = "%a %b %d %H:%M:%S %Y"


def _lstart_epochs(s):
	"""Epoch candidates of a ps lstart text: as UTC and as this process's local time (lock files written before 10.8.1 hold local text)."""
	import calendar as _cal
	try:
		t = time.strptime(" ".join(str(s).split()), _LSTART_FMT)
	except (TypeError, ValueError):
		return ()
	out = [_cal.timegm(t)]
	try:
		out.append(time.mktime(t))
	except (OverflowError, ValueError):
		pass
	return tuple(out)


def same_start(stored, current):
	"""10.8.1: True when STORED (from a lock/registry) and CURRENT (proc_start_time now) name the same process incarnation.
	Plain equality, else ps lstart texts compared as epochs (+-1 s), so a TZ/locale difference between writer and reader is not 'dead'."""
	if not stored or stored == current:
		return True
	if not current:
		return False
	cur = _lstart_epochs(current)
	if not cur:
		return False
	old = _lstart_epochs(stored)
	if old:
		return any(abs(a - cur[0]) <= 1 for a in old)
	# stored text from before 10.8.1 in a non-English LC_TIME (month/day names not parseable): compare its numbers (day, time, year)
	# with CURRENT rendered in this process's local time, the form such a lock was written in
	nums = sorted(int(n) for n in re.findall(r"\d+", str(stored)))
	lt = time.localtime(cur[0])
	return len(nums) == 5 and nums == sorted([lt.tm_mday, lt.tm_hour, lt.tm_min, lt.tm_sec, lt.tm_year])


def _rows_ps(pid=None):
	"""macOS (and Linux without /proc): rows from `ps`. Row = {pid, ppid, cmd, start (ps lstart text, UTC), age (seconds)}."""
	args = ["ps", "-o", "pid=,ppid=,etime=,lstart=,command=", "-p", str(pid)] if pid else ["ps", "-axo", "pid=,ppid=,etime=,lstart=,command="]
	try:
		out = subprocess.run(args, capture_output=True, text=True, timeout=15, env=_ps_env()).stdout
	except Exception:
		return []
	rows = []
	for line in out.splitlines():
		m = _PS_RE.match(line)
		if m:
			try:
				age = etime_seconds(m.group(3))
			except Exception:
				age = 0
			rows.append({"pid": int(m.group(1)), "ppid": int(m.group(2)), "cmd": m.group(5).strip(), "start": m.group(4), "age": age})
	return rows


def _row_proc(pid, hz=None, up=None):
	"""Linux: one row from /proc/PID (None = gone or zombie)."""
	try:
		with open("/proc/%d/stat" % pid, "rb") as f:
			s = f.read().decode("utf-8", "replace")
		with open("/proc/%d/cmdline" % pid, "rb") as f:
			raw = f.read().decode("utf-8", "replace")
	except OSError:
		return None
	rest = s[s.rfind(")") + 2:].split()
	if len(rest) < 20 or rest[0] == "Z":
		return None
	hz = hz or os.sysconf("SC_CLK_TCK")
	if up is None:
		try:
			with open("/proc/uptime") as f:
				up = float(f.read().split()[0])
		except Exception:
			up = 0.0
	cmd = raw.replace("\0", " ").strip() or "[" + s[s.find("(") + 1:s.rfind(")")] + "]"
	return {"pid": pid, "ppid": int(rest[1]), "cmd": cmd, "start": rest[19], "age": max(0, int(up - int(rest[19]) / float(hz)))}


def _rows_win():
	"""Windows: one PowerShell call, cached ~1 s per invocation."""
	if time.time() - _WIN_CACHE[0] < 1.0 and _WIN_CACHE[1]:
		return _WIN_CACHE[1]
	rows = []
	for exe in ("powershell", "pwsh"):
		try:
			out = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", _WIN_PS_SCRIPT], capture_output=True, timeout=60).stdout
			data = json.loads(out.decode("utf-8", "replace").strip() or "[]")
		except Exception:
			continue
		if isinstance(data, dict):
			data = [data]
		now = time.time()
		for d in data:
			rows.append({"pid": int(d["p"]), "ppid": int(d["pp"]), "cmd": str(d.get("c") or ""), "start": str(d.get("s", 0)),
			             "age": max(0, int(now - float(d.get("s") or now)))})
		break
	_WIN_CACHE[0], _WIN_CACHE[1] = time.time(), rows
	return rows


def _has_proc():
	"""True when /proc is available (Linux)."""
	return PLATFORM.startswith("linux") and os.path.isdir("/proc/self")


def proc_rows():
	"""All processes: list of {pid, ppid, cmd, start, age}."""
	if is_windows():
		return _rows_win()
	if _has_proc():
		try:
			with open("/proc/uptime") as f:
				up = float(f.read().split()[0])
		except Exception:
			up = 0.0
		hz = os.sysconf("SC_CLK_TCK")
		rows = (_row_proc(int(n), hz, up) for n in os.listdir("/proc") if n.isdigit())
		return [r for r in rows if r]
	return _rows_ps()


import threading as _threading
_PROC_SNAP = _threading.local()	# per thread: only the thread inside the block sees the snapshot (other request threads are unaffected)
_PROC_SNAP_MAX_AGE = 2.0


class proc_table_snapshot:
	"""10.8.1: `with proc_table_snapshot(): ...` -> proc_row/alive/proc_start_time inside the block (same thread) look PIDs up in ONE
	process-table read (at most _PROC_SNAP_MAX_AGE seconds old) instead of one `ps -p PID` per call. Nested blocks share it."""
	def __enter__(self):
		"""Read the process table (unless an outer block already did) and increase the nesting depth of this thread."""
		depth = getattr(_PROC_SNAP, "depth", 0)
		if depth == 0 or getattr(_PROC_SNAP, "rows", None) is None:
			_PROC_SNAP.rows = {r["pid"]: r for r in proc_rows()}
			_PROC_SNAP.ts = time.time()
		_PROC_SNAP.depth = depth + 1
		return self

	def __exit__(self, *a):
		"""Decrease the nesting depth and drop the snapshot when the outermost block ends."""
		_PROC_SNAP.depth = max(0, getattr(_PROC_SNAP, "depth", 1) - 1)
		if _PROC_SNAP.depth == 0:
			_PROC_SNAP.rows = None


def proc_row(pid):
	"""Return the process-table row of `pid` (None when it does not exist), from the active snapshot when there is one."""
	try:
		pid = int(pid)
	except Exception:
		return None
	snap = getattr(_PROC_SNAP, "rows", None)
	if snap is not None:
		if time.time() - getattr(_PROC_SNAP, "ts", 0.0) > _PROC_SNAP_MAX_AGE:	# long block: re-read the whole table once
			snap = _PROC_SNAP.rows = {r["pid"]: r for r in proc_rows()}
			_PROC_SNAP.ts = time.time()
		return snap.get(pid)
	if is_windows():
		return next((r for r in _rows_win() if r["pid"] == pid), None)
	if _has_proc():
		return _row_proc(pid)
	rows = _rows_ps(pid)
	return rows[0] if rows else None


def ps(pid):
	"""(ppid, command) of a live process, else None."""
	r = proc_row(pid)
	return (r["ppid"], r["cmd"]) if r else None


def alive(pid):
	"""True when a process with this PID exists."""
	return bool(pid) and proc_row(pid) is not None


def proc_start_time(pid):
	"""Identity token of a process incarnation (PIDs are reused): ps lstart text (macOS), /proc start ticks (Linux), epoch seconds (Windows)."""
	r = proc_row(pid)
	return r["start"] if r else ""


def owner_state(lock):
	"""Missing process visibility is inconclusive. Only elect after positive evidence of death or PID reuse."""
	if not lock:
		return "none"
	pid = lock.get("pid")
	if type(pid) is not int or pid <= 0:
		return "unknown"
	try:
		row = proc_row(pid)
		if row:
			start = lock.get("lstart")
			if start and row.get("start") in ("", "0", None):
				return "unknown"
			return "dead" if start and not same_start(start, row.get("start")) else "alive"
		if is_windows():
			# Never use kill(pid, 0) on Windows. Require a functioning process inventory.
			rows = _rows_win()
			if any(r["pid"] == os.getpid() for r in rows) and not any(r["pid"] == pid for r in rows):
				return "dead"
		else:
			# A successful existence check alone cannot verify the process incarnation.
			os.kill(pid, 0)
	except ProcessLookupError:
		return "dead"
	except (OSError, OverflowError, ValueError):
		pass
	return "unknown"


def is_detached(pid):
	"""Parent is init (POSIX) or gone (Windows)."""
	r = proc_row(pid)
	if not r:
		return False
	if is_windows():
		return not any(x["pid"] == r["ppid"] for x in _rows_win())
	return r["ppid"] == 1


def proc_cwd(pid):
	"""Working directory of a process; None when unknown (Windows has no cheap way)."""
	if is_windows():
		return None
	if _has_proc():
		try:
			return os.readlink("/proc/%d/cwd" % int(pid))
		except OSError:
			return None
	try:
		out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=10).stdout
	except Exception:
		return None
	return next((l[1:] for l in out.splitlines() if l.startswith("n")), None)


def terminate(pid):
	"""SIGTERM (POSIX) / TerminateProcess (Windows, via os.kill)."""
	import signal
	os.kill(int(pid), signal.SIGTERM)


def cmd_tokens(cmd):
	"""Command line -> tokens. Windows: quote-aware (paths with spaces); POSIX: plain split."""
	if is_windows():
		return [t.strip('"') for t in re.findall(r'"[^"]*"|\S+', cmd)]
	return cmd.split()


def exe_name(cmd):
	"""Executable name of a command line (basename; Windows: lower case without .exe)."""
	toks = cmd_tokens(cmd)
	if not toks:
		return ""
	if not is_windows():
		return os.path.basename(toks[0])
	n = re.split(r"[\\/]", toks[0])[-1].lower()
	return n[:-4] if n.endswith(".exe") else n


def is_claude_cmd(cmd):
	"""The claude CLI: executable `claude` (claude.exe on Windows), or node/bun running a claude-code script."""
	n = exe_name(cmd)
	if n == "claude":
		return True
	if n in ("node", "bun"):
		return any(re.search(r"[\\/]claude-code[\\/]|[\\/]claude[\\/.]|[\\/]claude$", t) for t in cmd_tokens(cmd)[1:4])
	return False


def _load_providers():
	"""Load providers.py from this folder (without writing bytecode) and return the module."""
	import importlib.util
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers.py")
		spec = importlib.util.spec_from_file_location("session_master_providers", path)
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


P = _load_providers()


def detect_provider_cmd(cmd):
	"""10.4.0: provider of CMD ('claude' | 'gemini' | 'gpt' | None)."""
	return P.detect_provider_cmd(cmd, win=is_windows())


def is_agent_session_cmd(cmd):
	"""10.4.0: True for any supported AI session process (Claude, Gemini/Antigravity, GPT/Codex)."""
	return detect_provider_cmd(cmd) is not None


def detach_kwargs():
	"""Popen kwargs that detach the child from this process/terminal."""
	if is_windows():
		return {"creationflags": 0x00000008 | 0x00000200 | 0x08000000}  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
	return {"start_new_session": True}


def run_shell(cmd, cwd, out):
	"""Run a queued command line, output into file OUT; returns the exit code. $MASTER_SHELL (path to bash) wins; else bash/sh on POSIX,
	cmd.exe (shell=True) on Windows."""
	kw = dict(cwd=cwd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
	sh = os.environ.get("MASTER_SHELL")
	if sh:
		return subprocess.run([sh, "-c", cmd], **kw).returncode
	if is_windows():
		return subprocess.run(cmd, shell=True, **kw).returncode
	return subprocess.run([shutil.which("bash") or "/bin/sh", "-c", cmd], **kw).returncode


KEEPAWAKE_MARKER = "master-keep-awake"
_WIN_AWAKE = ("import ctypes,time;ctypes.windll.kernel32.SetThreadExecutionState(0x80000000|0x1|0x2);time.sleep(%d)  # " + KEEPAWAKE_MARKER)


def keepawake_argv(seconds):
	"""Command that keeps the machine awake for SECONDS, or None when this OS has no tool (then keep-awake is a no-op)."""
	if is_windows():
		return [sys.executable, "-I", "-c", _WIN_AWAKE % seconds]
	if shutil.which("caffeinate"):
		return ["caffeinate", "-dimsu", "-t", str(seconds)]
	if shutil.which("systemd-inhibit") and shutil.which("sleep"):
		return ["systemd-inhibit", "--what=idle:sleep", "--who=session-master", "--why=agents working", "sleep", str(seconds)]
	return None


def keepawake_alive(pid):
	"""True when PID is a running keep-awake process of the kit."""
	r = proc_row(pid) if pid else None
	return bool(r) and any(k in r["cmd"] for k in ("caffeinate", "systemd-inhibit", KEEPAWAKE_MARKER))


def load_1min():
	"""1-minute load average; None where the OS has none (Windows). $MASTER_TEST_LOAD overrides (tests)."""
	v = os.environ.get("MASTER_TEST_LOAD")
	if v:
		return float(v)
	try:
		return os.getloadavg()[0]
	except (AttributeError, OSError):
		return None


_SPAWN_DETACHED = ("import subprocess,sys\n"
                   "kw={'creationflags':0x00000008|0x00000200|0x08000000} if sys.platform.startswith('win') else {'start_new_session':True}\n"
                   "log=open(sys.argv[1],'a')\n"
                   "p=subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,close_fds=True,**kw)\n"
                   "print(p.pid)\n")


def spawn_detached(argv, log):
	"""9.3.0: start ARGV fully DETACHED from this session: a short-lived middle process starts it in a new session (Windows: detached
	process group) and exits at once, so its parent is init (POSIX) / gone (Windows) and it outlives the session that queued it.
	Output -> LOG (appended). Returns the pid."""
	os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
	r = subprocess.run([sys.executable, "-I", "-c", _SPAWN_DETACHED, log] + list(argv), stdin=subprocess.DEVNULL,
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
	return int(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])

KIT_FOLDER = "session-master-kit"	# 10.0.0: installed folder name, <project>/session-master-kit/
KIT_DIR = os.path.dirname(os.path.abspath(__file__))


def find_project():
	"""10.0.0: master.py in <project>/session-master-kit/ -> <project> (independent of cwd, so imported tools resolve the same project).
	Other locations: $SESSION_MASTER_PROJECT_DIR and provider-specific compatibility aliases, else nearest folder above cwd with project markers."""
	if os.path.basename(KIT_DIR) == KIT_FOLDER:
		return os.path.dirname(KIT_DIR)
	p = P.env_project_dir()
	if p:
		return p
	d = os.getcwd()
	while d != os.path.dirname(d):
		if any(os.path.isdir(os.path.join(d, m)) for m in (".git", ".claude", ".agents", ".gemini", ".codex")):
			return d
		d = os.path.dirname(d)
	return os.getcwd()


def config_paths(project=None, kit_dir=None):
	"""10.9.0: config files in load order: <project>/.claude/ (older location), then the kit folder; in each folder the first of
	session-master-config.json, session-master.json, session-master.example.json that exists (a missing file is still listed
	under the primary name). Keys of a later file replace the same keys of an earlier one."""
	project, kit_dir = project or PROJECT, kit_dir or KIT_DIR
	return [P.config_file(d) or os.path.join(d, P.CONFIG_NAMES[0]) for d in (os.path.join(project, ".claude"), kit_dir)]


def load_config():
	"""Return the merged configuration dict of config_paths() (JSON5 allowed); unreadable files are skipped."""
	return P.load_config(PROJECT, KIT_DIR)


PROJECT = find_project()
KIT_REL = os.path.relpath(KIT_DIR, PROJECT).replace(os.sep, "/") if os.path.splitdrive(KIT_DIR)[0] == os.path.splitdrive(PROJECT)[0] else KIT_DIR
CONFIG = load_config()
STATE = P.env_state_dir() or (os.path.normpath(os.path.join(PROJECT, os.path.expanduser(CONFIG["state_dir"])))
                              if CONFIG.get("state_dir") else
                              os.path.expanduser("~/.cache/claude-master/" + os.path.basename(PROJECT)))
LOCK = os.path.join(STATE, "master.json")
GUARD = LOCK + ".flock"
FENCE_FILE = os.path.join(STATE, "master-fence.token")
INBOX = os.path.join(STATE, "master-inbox.jsonl")
CURSOR = INBOX.replace(".jsonl", ".cursor")
# 10.0.0: texts a project may reword (config "messages": {KEY: "text with {fields}"}); a bad template falls back to the default
MESSAGES = {
	"blocked_protected": "protected files are written only by the master session",	# {file}
	"blocked_master_only": "this command is master-only",	# {marker}; " (allowed with ...)" is added when private_marker is set
	"blocked_rules": "see the project's AGENTS.md/CLAUDE.md 'Master session' rules.",
	"stop_hook": "q-add before asking (the last message asks the user a question without a Q<n> number: master.py q-add --title T "
	             "\"question\", then name it by number)",
	"inbox_act": "-> act on them (handover 'Running'/'Open user items'), then: master.py ack {n}",
	"older_session_close": "{kit}/session-procs.py {pid}",	# {kit} = this folder relative to the project, {pid}
	"elected": "'no master lock: you are elected (youngest), run {kit}/master.py claim <your name>'",
	"brief_fill": "now fill sections 1 (user's words), 2 goal, 3 acceptance checks, 4 out of scope",
}


def msg(key, **fields):
	"""MESSAGES[key] (or config "messages"[key]) formatted with FIELDS (+ kit = KIT_REL)."""
	fields.setdefault("kit", KIT_REL)
	custom = (CONFIG.get("messages") or {}).get(key) if isinstance(CONFIG.get("messages"), dict) else None
	for t in ([custom] if isinstance(custom, str) else []) + [MESSAGES[key]]:
		try:
			return t.format(**fields)
		except Exception:
			continue
	return MESSAGES[key]


PROTECTED_FILES = tuple(CONFIG.get("protected_files", ["docs/handover.md", "docs/open-questions.md", "docs/open-tasks.md", "docs/ledger.jsonl"]))
# Existing project configurations predate the optional improvement ledger.
if "docs/master-improvement-ledger.jsonl" not in PROTECTED_FILES:
	PROTECTED_FILES += ("docs/master-improvement-ledger.jsonl",)
_cmds = CONFIG.get("master_only_commands", [])
MAIN_CACHE_TOOLS = re.compile("|".join("(?:%s)" % c for c in _cmds)) if _cmds else None
PRIVATE_MARKER = CONFIG.get("private_marker", "")
WRITE_HINT = re.compile(r"sed\s+-i|open\([^)]*['\"][wa]|\.write|tee\s|cp\s|mv\s|python3?\s+-\s*<<")
_FD_REDIRECT = re.compile(r"\d*>&\d+|\d*>>?\s*/dev/null")


def writes_protected(cmd, protected=None):
	"""True when shell command CMD names a protected file and looks like writing it: an output redirect INTO the file (fd redirects
	such as `2>&1` and `2>/dev/null` are ignored) or an editing/copy/write idiom (WRITE_HINT)."""
	files = [p for p in (PROTECTED_FILES if protected is None else protected) if p in cmd]
	if not files:
		return False
	if WRITE_HINT.search(cmd):
		return True
	plain = _FD_REDIRECT.sub(" ", cmd)
	return any(re.search(r">>?\s*['\"]?\S*" + re.escape(p), plain) for p in files)


def session_pid_and_provider(start=None):
	"""10.4.0: nearest ancestor matching Claude, Gemini/Antigravity, or GPT/Codex -> (pid, provider).
	Fallback: $SESSION_MASTER_PID / $CLAUDE_SESSION_PID / $GEMINI_SESSION_PID / $CODEX_SESSION_PID."""
	pid = start or os.getppid()
	for _ in range(30):
		info = ps(pid)
		if not info:
			break
		ppid, cmd = info
		prov = detect_provider_cmd(cmd)
		if prov:
			return pid, prov
		if pid <= 1:
			break
		pid = ppid
	env_pid = P.env_session_pid()
	if env_pid and env_pid != os.getpid() and alive(env_pid):
		info = ps(env_pid)
		prov = detect_provider_cmd(info[1]) if info else None
		return env_pid, prov or P.env_provider_hint()
	return None, P.env_provider_hint()


def session_pid(start=None):
	"""Nearest ancestor whose command is a supported agent session (claude, agy/gemini, codex), or session PID env var."""
	return session_pid_and_provider(start)[0]


def session_provider(start=None):
	"""10.4.0: detected provider of the current session ('claude' | 'gemini' | 'gpt' | None). An explicit $SESSION_MASTER_PROVIDER wins."""
	explicit = (os.environ.get("SESSION_MASTER_PROVIDER") or "").strip().lower()
	if explicit in P.PROVIDERS:
		return explicit
	return session_pid_and_provider(start)[1]


UNREADABLE_LOCK_NAME = "unreadable master lock"


def read_lock():
	"""Return the master lock dictionary, None when there is no lock file, or a placeholder marked `unreadable` for a corrupt one."""
	try:
		with _open_retry(LOCK) as f:
			lock = json.load(f)
		if isinstance(lock, dict) and lock:
			return lock
	except FileNotFoundError:
		return None
	except (OSError, ValueError):
		pass
	return {"name": UNREADABLE_LOCK_NAME, "pid": None, "unreadable": True}


def lock_unreadable(lock):
	"""10.8.1: True for read_lock()'s placeholder of a corrupt/empty master.json (no process facts at all)."""
	return isinstance(lock, dict) and bool(lock.get("unreadable")) and lock.get("pid") is None


def backup_unreadable_lock():
	"""10.8.1: move a corrupt master.json aside (master.json.corrupt-<ts>) so `claim` can write a fresh lock. -> backup path or None."""
	dst = "%s.corrupt-%s" % (LOCK, time.strftime("%Y%m%d-%H%M%S"))
	try:
		_replace_retry(LOCK, dst)
		return dst
	except FileNotFoundError:
		return None


def write_lock(data):
	"""Atomically write the master lock file."""
	_write_json_atomic(LOCK, data, indent=1)	# 10.8.1: unique tmp + fsync + replace_retry


def current_fence_token():
	"""Return the current monotonic master fencing token (int >= 0)."""
	lock = read_lock()
	if isinstance(lock, dict) and lock.get("fence_token") is not None:
		try:
			return int(lock["fence_token"])
		except (TypeError, ValueError):
			pass
	try:
		with open(FENCE_FILE) as f:
			return int(f.read().strip() or 0)
	except Exception:
		return 0


def _next_fence_token(old_lock=None):
	"""Allocate and persist the next strictly monotonic fencing token (caller holds GUARD lock)."""
	cur = 0
	try:
		with open(FENCE_FILE) as f:
			cur = int(f.read().strip() or 0)
	except Exception:
		cur = 0
	if isinstance(old_lock, dict) and old_lock.get("fence_token") is not None:
		try:
			cur = max(cur, int(old_lock["fence_token"]))
		except (TypeError, ValueError):
			pass
	nxt = cur + 1
	P.write_atomic(FENCE_FILE, str(nxt))	# 10.8.1: fsync + replace_retry
	return nxt


def session_ids(pid):
	"""9.4.0 / 10.4.0: this session's provider, session id, and optional messaging socket."""
	ids = P.env_session_ids(pid, provider=session_provider())
	# Codex forks can share a root ID and agent process. A thread ID can exclude a sibling, never grant ownership.
	if ids.get("provider") == "gpt" and os.environ.get("CODEX_THREAD_ID"):
		ids["thread_id"] = os.environ["CODEX_THREAD_ID"]
	title = P.session_title(pid, ids.get("provider"))
	if title:
		ids["title"] = title
	return ids


def claim(name):
	"""Make the calling session the master under `name`.

	Under the guard lock: moves a corrupt lock aside, refuses when the previous owner cannot be verified or the fence token
	is stale, records still-running older masters, writes the lock with a new fence token and prints the start-up hints
	(older sessions, unread inbox, adopted processes, statistics). Exits with a message when the session process is unknown.
	"""
	me, prov = session_pid_and_provider()
	if not me or me == os.getpid():
		sys.exit("cannot find this session's agent process. Retry with host process access or a verified SESSION_MASTER_PID. Session IDs alone do not prove ownership.")
	os.makedirs(os.path.dirname(LOCK), exist_ok=True)
	with open(GUARD, "a+") as g:
		lock_ex(g)
		old = read_lock() or {}
		if lock_unreadable(old):	# 10.8.1: a corrupt master.json holds no owner facts; an explicit claim moves it aside
			bak = backup_unreadable_lock()
			print("master lock was unreadable -> moved to %s; writing a new lock" % (bak or "(already gone)"), file=sys.stderr)
			old = {}
		if owner_state(old) == "unknown":
			sys.exit("master ownership UNKNOWN: cannot verify the prior process. Retry with host process access. Lock unchanged.")
		start = proc_start_time(me)
		if not start or start == "0":
			sys.exit("cannot verify this session's process start time. Lock unchanged.")
		expected = os.environ.get("SESSION_MASTER_FENCE_TOKEN")
		if expected and expected != str(current_fence_token()):
			sys.exit("stale fence: master changed before claim. Lock unchanged.")
		prev = [p for p in old.get("previous", []) if owner_state(p) in ("alive", "unknown")]
		if old.get("pid") and old.get("pid") != me and owner_state(old) == "alive":
			prev.insert(0, {k: old.get(k) for k in ("name", "pid", "since", "session_id", "socket", "lstart", "title", "provider")})
		prev = [p for p in prev if p.get("pid") != me]
		fence = _next_fence_token(old)
		write_lock({"name": name, "pid": me, "lstart": start, "fence_token": fence, "since": time.strftime("%Y-%m-%d %H:%M:%S"), "previous": prev, **session_ids(me)})
	print(f"MASTER = {name} (pid {me}, fence #{fence}" + (f", provider {prov}" if prov else "") + ")")
	plugin_event("master_claim", name=name, pid=me, fence_token=fence, previous_master=old.get("name") if old.get("pid") != me else None,
	             older_sessions=[p.get("name") for p in prev], lock_path=LOCK, inbox_path=INBOX)	# 10.1.0
	for p in prev:
		# a resumed/restarted session keeps its pid but ListAgents may show it under ANOTHER name than the one it claimed with; match it by pid/socket (cross-session messages show from="uds:<socket>"), archive it by session id.
		title = P.session_title(p.get("pid"), p.get("provider") or "claude") or p.get("title") or ""
		shown = f"'{title}' (claimed as '{p['name']}')" if title and title != p["name"] else f"'{p['name']}'"
		if title:
			ids = f"; message it as '{title}' (the name the session list shows)" + (f"; messaging socket {p['socket']}" if p.get("socket") else "")
		elif p.get("socket"):
			ids = f"; messaging socket {p['socket']} (= the from=\"uds:...\" of its messages; its session-list name may differ from '{p['name']}')"
		else:
			ids = f"; its session-list name may differ from '{p['name']}': match it by pid"
		arch = f"; archive target session id {p['session_id']}" if p.get("session_id") else ""
		print(f"older session still alive: {shown} pid {p['pid']}{ids}{arch} -> tell it you are master; close it via "
		      + msg("older_session_close", pid=p["pid"]))
	posts, cur = read_inbox()
	if len(posts) > cur and not os.environ.get("MASTER_NO_INBOX_HINT"):	# T80: handover-start prints the inbox block itself
		print(f"INBOX: {len(posts) - cur} unread post(s) from older sessions -> master.py inbox")
	live = adopt(name)
	if live:
		print(f"ADOPTED {len(live)} running process(es)/agent(s) -> `master.py procs`; watch: Bash run_in_background `master.py proc-wait`")
	unreg_lines(claim_view=True)
	handover_stale_line()
	start_load_line()
	lessons_claim_lines()	# 9.6.0: close-status hints, context-cap check, build hint
	plugin_print("claim")	# 9.10.0: plugin claim lines (load problems: stderr, printed by main)
	if os.environ.get("MASTER_NO_STATS") != "1":
		run_stats(["brief"])	# 9.1.0: record the token statistics of the newest session + its agents (best effort)


