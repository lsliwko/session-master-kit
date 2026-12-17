"""Platform helpers, locks, leases, process table and master-lock primitives of master.py; run inside its namespace by master._include."""
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)
open = PC.text_open  # text files are UTF-8 on every OS: shadow the builtin open() in this namespace only (plain open() off Windows)


for _s in (sys.stdin, sys.stdout, sys.stderr):  # hook JSON and output are UTF-8 on every OS (Windows default is cp1252)
	try:
		_s.reconfigure(encoding="utf-8", errors="replace")
	except Exception:
		pass


LOCK_WAIT = None	# seconds lock_ex waits; None = state_files.COMMAND_WAIT, master.main() sets HOOK_WAIT for the hook commands


def lock_ex(f, wait=None):
	"""Exclusive lock on the open file F, for at most WAIT seconds (default LOCK_WAIT); raises state_files.LockTimeout when it stays
	busy, so the code after it never runs without the lock."""
	sf = PC.state_files()
	wait = wait if wait is not None else LOCK_WAIT if LOCK_WAIT is not None else sf.COMMAND_WAIT
	if not PC.lock_ex(f, timeout=wait):
		raise sf.LockTimeout("%s is locked by another process (waited %g s)" % (getattr(f, "name", "lock file"), wait))


lock_try = PC.lock_try	# non-blocking; lock_un = release
lock_un = PC.lock_un
_backoff = PC.backoff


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


def locked_json_update(path, fn, default=None, wait=None):
	"""Read-modify-write of the JSON file PATH under an exclusive lock on PATH.lock, so concurrent sessions never lose an update.
	FN(state) mutates and returns the new state (None = leave the file untouched); the state is DEFAULT (or {}) when the file is
	missing or invalid (an invalid file is backed up before it is replaced). The file is replaced atomically. Returns what FN returned;
	raises OSError when the lock is not free within WAIT seconds (default as in lock_ex) or the file cannot be read or written."""
	return PC.state_files().update_json(path, fn, default, wait=LOCK_WAIT if wait is None else wait, ensure_ascii=False)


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
	my_start = proc_start_time(me)	# once, not one lookup per retry
	deadline = None if timeout is None else time.time() + timeout
	n = denied = 0
	while True:
		tok = {"pid": me, "lstart": my_start, "token": "%d-%d-%d" % (me, int(time.time() * 1000), n),
		       "heartbeat": time.time(), "ttl": ttl, "holder": holder}
		try:
			fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | PC.O_BINARY)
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
		time.sleep(_backoff(n, 0.005, 0.25))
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


etime_seconds = PC.etime_seconds
_ps_env = PC._ps_env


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


_rows_ps = PC._rows_ps	# process-table readers: platform_compat.py
_row_proc = PC._row_proc
_rows_win = PC._rows_win
_WIN_CACHE = PC._WIN_CACHE
_has_proc = PC.has_proc
proc_rows = PC.list_processes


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
			_WIN_CACHE[0] = 0.0	# a listing cached before this block may show a process that has ended since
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
	return PC.process_row(pid)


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
		if PC.pid_alive(pid) is False:	# never os.kill(pid, 0) on Windows: platform_compat decides
			return "dead"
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
	return PC.parent_gone(r)


_cwd_libproc = PC._cwd_libproc
proc_cwd = PC.proc_cwd	# working directory of a process; None when unknown
terminate = PC.terminate	# SIGTERM (POSIX) / TerminateProcess (Windows)
cmd_tokens = PC.cmd_tokens
exe_name = PC.exe_name


def _load_providers():
	"""Load providers/__init__.py from this folder (without writing bytecode) and return the module."""
	import importlib.util
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers", "__init__.py")
		spec = _KL.spec("session_master_providers", path)
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


P = _load_providers()
is_claude_cmd = P.is_claude_cmd	# the claude CLI process test lives in providers/claude.py (Provider.matches_process)


def detect_provider_cmd(cmd):
	"""10.4.0: provider id of CMD (an entry of providers.PROVIDERS) or None."""
	return P.detect_provider_cmd(cmd)


def is_agent_session_cmd(cmd):
	"""10.4.0: True for any supported AI session process (any registered provider)."""
	return detect_provider_cmd(cmd) is not None


detach_kwargs = PC.detach_kwargs	# Popen kwargs that detach the child from this process/terminal
run_shell = PC.run_shell	# run a queued command line, output into a file; returns the exit code
KEEPAWAKE_MARKER = PC.KEEPAWAKE_MARKER
keepawake_argv = PC.keepawake_argv	# command that keeps the machine awake for SECONDS, or None when this OS has no tool


def keepawake_alive(pid, start=None):
	"""True when PID is a running keep-awake process of the kit and, with START (recorded start time), still the same process."""
	r = proc_row(pid) if pid else None
	return bool(r) and PC.is_keepawake_cmd(r["cmd"]) and (not start or same_start(start, r["start"]))


def load_1min():
	"""1-minute load average; None where the OS has none (Windows). $MASTER_TEST_LOAD overrides (tests)."""
	v = os.environ.get("MASTER_TEST_LOAD")
	if v:
		return float(v)
	return PC.load_average()


spawn_detached = PC.spawn_detached	# start ARGV fully detached from this session; output -> LOG; returns the pid

KIT_FOLDER = "session-master-kit"	# 10.0.0: installed folder name, <project>/session-master-kit/
KIT_DIR = os.path.dirname(os.path.abspath(__file__))
INSTALL_MARKER = "install.pending"	# in <kit folder>/.state/; holds text while an install or rollback changes the kit files


def install_pending(kit_dir=None):
	"""True while the kit files in KIT_DIR (default: this kit) are being replaced, or an install was killed before it was complete."""
	try:
		return os.path.getsize(os.path.join(kit_dir or KIT_DIR, ".state", INSTALL_MARKER)) > 0
	except OSError:
		return False



def find_project():
	"""Return the installed or discovered project from the shared provider registry."""
	return P.project_dir(KIT_DIR)


def config_paths(project=None, kit_dir=None):
	"""10.9.0: config files in load order: <project>/.claude/ (older location), then the kit folder; in each folder the first of
	session-master-config.json, session-master.json, session-master.example.json that exists (a missing file is still listed
	under the primary name). Keys of a later file replace the same keys of an earlier one. A kit that runs from another folder
	uses the file of the kit installed in the project when there is one."""
	project, kit_dir = project or PROJECT, kit_dir or KIT_DIR
	if P.config_file(os.path.join(project, KIT_FOLDER)):
		kit_dir = os.path.join(project, KIT_FOLDER)
	return [P.config_file(d) or os.path.join(d, P.CONFIG_NAMES[0]) for d in (os.path.join(project, P.default_project_dir()), kit_dir)]


def load_config():
	"""Return the merged configuration dict of config_paths() (JSON5 allowed); unreadable files are skipped."""
	return P.load_config(PROJECT, KIT_DIR)


PROJECT = find_project()
KIT_REL = os.path.relpath(KIT_DIR, PROJECT).replace(os.sep, "/") if os.path.splitdrive(KIT_DIR)[0] == os.path.splitdrive(PROJECT)[0] else KIT_DIR
CONFIG = load_config()
STATE = P.state_dir(PROJECT, CONFIG)
PROJECTS = P.project_registry(KIT_DIR, CONFIG, STATE)
LOCK = os.path.join(STATE, "master.json")
GUARD = LOCK + ".flock"
FENCE_FILE = os.path.join(STATE, "master-fence.token")
INBOX = os.path.join(STATE, "master-inbox.jsonl")
CURSOR = INBOX.replace(".jsonl", ".cursor")
# 10.0.0: texts a project may reword (config "messages": {KEY: "text with {fields}"}); a bad template falls back to the default
MESSAGES = {
	"blocked_protected": "protected files are written only by the master session",	# {file}
	"blocked_master_only": "this command is master-only",	# {marker}; " (allowed with ...)" is added when private_marker is set
	"blocked_rules": "see the project's " + "/".join(P.instruction_files()) + " 'Master session' rules.",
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
if CONFIG.get("handover_file") and CONFIG["handover_file"] not in PROTECTED_FILES:
	PROTECTED_FILES += (CONFIG["handover_file"],)
# Existing project configurations predate the optional improvement ledger.
if "docs/master-improvement-ledger.jsonl" not in PROTECTED_FILES:
	PROTECTED_FILES += ("docs/master-improvement-ledger.jsonl",)
_cmds = CONFIG.get("master_only_commands", [])
MAIN_CACHE_TOOLS = re.compile("|".join("(?:%s)" % c for c in _cmds)) if _cmds else None
PRIVATE_MARKER = CONFIG.get("private_marker", "")
WRITE_HINT = re.compile(r"sed\s+-i|open\([^)]*['\"][wa]|\.write|tee\s|cp\s|mv\s|python3?\s+-\s*<<")
_FD_REDIRECT = re.compile(r"\d*>&\d+|\d*>>?\s*/dev/null")


_WRITE_HINT_OTHER = re.compile(r"sed\s+-i|open\([^)]*['\"][wa]|\.write|tee\s|python3?\s+-\s*<<")	# WRITE_HINT without cp / mv


def _protected_spelling(stmt, cwd, files):
	"""STMT with every word that names a protected file (relative to CWD; `.`, `..`, doubled and backslash separators and case
	normalised as platform_compat decides) rewritten to the configured spelling of that file."""
	keys = {PC.path_key(os.path.join(REPO, p)): p for p in files}

	def fix(m):
		"""The configured spelling for a word naming a protected file, else the word."""
		w = PC.posix_path(m.group(0))
		return keys.get(PC.path_key(w if os.path.isabs(w) else os.path.join(cwd, w)), m.group(0))
	return re.sub(r"[^\s'\"<>|;&()=]+", fix, stmt)


def _statement_writes_protected(stmt, files):
	"""writes_protected() for ONE statement: a copy or move writes its LAST operand only."""
	named = [p for p in files if p in stmt]
	if not named:
		return False
	if _WRITE_HINT_OTHER.search(stmt):
		return True
	if WRITE_HINT.search(stmt):	# only cp / mv: the file counts when it is the destination
		return stmt.split()[-1].strip("'\"") in named
	plain = _FD_REDIRECT.sub(" ", stmt)
	return any(re.search(r">>?\s*['\"]?\S*" + re.escape(p), plain) for p in named)


def writes_protected(cmd, protected=None):
	"""True when shell command CMD names a protected file and looks like writing it: an output redirect INTO the file (fd redirects
	such as `2>&1` and `2>/dev/null` are ignored), an editing/write idiom (WRITE_HINT) or a cp / mv with the file as destination.
	Words are compared as normalised paths (`docs/./x`, `docs//x`, a leading `cd DIR`)."""
	files = list(PROTECTED_FILES if protected is None else protected)
	cwd = REPO
	for stmt in (re.split(r"&&|\|\||;", cmd) if re.search(r"\bcd\s", cmd) else [cmd]):
		cd = re.match(r"\s*cd\s+['\"]?([^\s'\";&|]+)", stmt)
		if cd:
			cwd = os.path.join(cwd, PC.posix_path(cd.group(1)))
			continue
		if _statement_writes_protected(_protected_spelling(stmt, cwd, files), files):
			return True
	return False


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
	"""Nearest ancestor whose command is a supported agent session (any registered provider), or session PID env var."""
	return session_pid_and_provider(start)[0]


def session_provider(start=None):
	"""10.4.0: detected provider id of the current session (an entry of providers.PROVIDERS) or None. An explicit $SESSION_MASTER_PROVIDER wins."""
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
			if PROJECTS:
				lock.setdefault("project_id", "home")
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
	if PROJECTS:
		data.setdefault("project_id", "home")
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


_FENCE_RE = re.compile(rb'"(?:actor_)?fence(?:_token)?":\s*"?(\d{1,15})\b')


def _recorded_fence_token():
	"""Return the highest fence token found in the files that record one (0 = none): the master lock and its backups, the other state
	files, the inbox, the plugins' state, the JSONL ledgers next to the task ledger, and the archives. Reads the raw bytes, so a damaged
	file counts too; an unreadable file is skipped."""
	state = glob.escape(os.path.dirname(os.path.abspath(FENCE_FILE)))
	docs = glob.escape(os.path.dirname(os.path.abspath(_submod("ledger").ledger_path())))
	top = 0
	for pattern in (glob.escape(LOCK) + "*", os.path.join(state, "*.json"), os.path.join(state, "master-inbox*.jsonl"),
	                os.path.join(state, "archive", "*.jsonl"), os.path.join(state, "plugins", "*", "*.json"),
	                os.path.join(docs, "*.jsonl"), os.path.join(docs, "archive", "*.jsonl")):
		for path in glob.glob(pattern):
			try:
				with _builtins_open(path, "rb") as f:
					for line in f:
						top = max([top] + [int(n) for n in _FENCE_RE.findall(line)])
			except OSError:
				continue
	return top


def _next_fence_token(old_lock=None):
	"""Allocate and persist the next strictly monotonic fencing token (caller holds GUARD lock). Without a valid number in the fence
	file it goes on after the highest recorded token; raises OSError when the fence file exists but cannot be read."""
	try:
		with _open_retry(FENCE_FILE, "rb") as f:
			raw = f.read().strip()
	except FileNotFoundError:
		raw = None
	if raw is not None and re.match(rb"\d{1,15}$", raw):
		cur = int(raw)
	else:
		cur = _recorded_fence_token()
		if raw is not None:
			print("WARNING: %s holds no valid number; going on after the highest recorded fence token, %d" % (FENCE_FILE, cur), file=sys.stderr)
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
	# Forks of some hosts share a root ID and agent process. A thread ID can exclude a sibling, never grant ownership.
	thread = P.env_fork_ids(ids.get("provider"))[1]
	if thread:
		ids["thread_id"] = thread
	title = P.session_title(pid, ids.get("provider"))
	if title:
		ids["title"] = title
	return ids


def _claim_state():
	"""Record the project as the owner of its state folder before the lock is written. When another project of the same name owns the folder
	found at start-up, the same command runs again as a child process, which finds the folder of this project."""
	folder, other = P.claim_state_dir(PROJECT, CONFIG, STATE)
	if other:
		print(P.shared_state_warning(PROJECT, folder, other), file=sys.stderr)
	if PC.path_key(folder) != PC.path_key(STATE):
		sys.exit(subprocess.call([sys.executable] + (["-I"] if sys.flags.isolated else []) + [os.path.join(KIT_DIR, "master.py")] + sys.argv[1:]))


def _same_session(lock, ids):
	"""True when LOCK is a named lock of a process proven dead and IDS (session_ids()) are those of the same host session: equal non-empty
	session id and provider, and the same thread id (or none on both sides)."""
	return bool(lock.get("name") and ids.get("session_id") and ids.get("provider")
	            and all(lock.get(k) == ids.get(k) for k in ("session_id", "provider", "thread_id"))
	            and owner_state(lock) == "dead")


def resume_master(data):
	"""Give a restarted or resumed master session its role back: the hook payload DATA carries the session id of the lock and the process
	of the lock is proven dead. Returns the line for the session, or None when nothing changed. Hook input of a sub-agent (it carries the
	session id of its main session) never claims."""
	import contextlib
	import io
	sid, lock = data.get("session_id"), read_lock() or {}
	if not isinstance(sid, str) or not sid.strip() or lock.get("session_id") != sid or data.get("agent_id") or P.hook_agent_id(data) \
	   or P.transcript_agent_id(str(data.get("transcript_path") or "")) or owner_state(lock) != "dead":
		return None
	try:
		with contextlib.redirect_stdout(io.StringIO()):	# the stdout of a hook is its JSON answer
			claim(lock.get("name"), session_id=sid)
	except (Exception, SystemExit):	# refused, or stopped after the lock was written: the lock tells
		pass
	new = read_lock() or {}
	if new.get("fence_token") == lock.get("fence_token") or new.get("session_id") != sid or new.get("pid") != session_pid():
		return None
	return ("Master role: RECLAIMED. This session was restarted (same session id, its old process %s is gone) and is MASTER `%s` again: pid %s, fence #%s."
	        % (lock.get("pid"), new.get("name"), new.get("pid"), new.get("fence_token")))


def claim(name, session_id=None):
	"""Make the calling session the master under `name`.

	Under the guard lock: moves a corrupt lock aside, refuses when the previous owner cannot be verified or the fence token
	is stale, records still-running older masters, writes the lock with a new fence token and prints the start-up hints
	(older sessions, unread inbox, adopted processes, statistics). Exits with a message when the session process is unknown.
	With SESSION_ID (resume_master) it claims only a lock of that same host session whose process is dead, and skips the hints.
	"""
	me, prov = session_pid_and_provider()
	if not me or me == os.getpid():
		sys.exit("cannot find this session's agent process. Retry with host process access or a verified SESSION_MASTER_PID. Session IDs alone do not prove ownership.")
	_claim_state()
	main = P.main_checkout(PROJECT)
	if main and os.path.isfile(os.path.join(main, "session-master-kit", "master.py")):
		print("WARNING: %s is a git worktree; the main checkout is %s and has its own master lock and inbox." % (PROJECT, main), file=sys.stderr)
	os.makedirs(os.path.dirname(LOCK), exist_ok=True)
	start, ids = proc_start_time(me), session_ids(me)	# facts of this session: looked up before the guard
	if session_id:
		ids["session_id"] = session_id
	with open(GUARD, "a+") as g:
		lock_ex(g)
		old = read_lock() or {}
		if session_id and not _same_session(old, ids):	# checked under the guard: of two processes with one session id the first wins
			sys.exit("the master lock does not belong to an ended process of this session. Lock unchanged.")
		if lock_unreadable(old):	# 10.8.1: a corrupt master.json holds no owner facts; an explicit claim moves it aside
			bak = backup_unreadable_lock()
			print("master lock was unreadable -> moved to %s; writing a new lock" % (bak or "(already gone)"), file=sys.stderr)
			old = {}
		if owner_state(old) == "unknown":
			sys.exit("master ownership UNKNOWN: cannot verify the prior process. Retry with host process access. Lock unchanged.")
		if not start or start == "0":
			sys.exit("cannot verify this session's process start time. Lock unchanged.")
		expected = os.environ.get("SESSION_MASTER_FENCE_TOKEN")
		if expected and expected != str(current_fence_token()):
			sys.exit("stale fence: master changed before claim. Lock unchanged.")
		prev = [p for p in old.get("previous", []) if owner_state(p) in ("alive", "unknown")]
		if old.get("pid") and old.get("pid") != me and owner_state(old) == "alive":
			prev.insert(0, {k: old.get(k) for k in ("name", "pid", "since", "session_id", "socket", "lstart", "title", "provider")})
		prev = [p for p in prev if p.get("pid") != me]
		try:
			fence = _next_fence_token(old)
		except OSError as ex:
			sys.exit("cannot read or write the fence token (%s). Lock unchanged." % ex)
		write_lock({"name": name, "pid": me, "lstart": start, "fence_token": fence, "since": time.strftime("%Y-%m-%d %H:%M:%S"), "previous": prev, **ids})
		stored_name = P.store_project_name(PROJECT, KIT_DIR) if not session_id and "project_name" not in CONFIG else None
	print(f"MASTER = {name} (pid {me}, fence #{fence}" + (f", provider {prov}" if prov else "") + ")")
	if stored_name:
		project_name, settings_path = stored_name
		CONFIG["project_name"] = project_name
		if PROJECTS:
			PROJECTS.rows["home"]["name"] = project_name
		print(f"Stored project name {project_name!r}. Change project_name in {settings_path}.")
	plugin_event("master_claim", name=name, pid=me, fence_token=fence, previous_master=old.get("name") if old.get("pid") != me else None,
	             older_sessions=[p.get("name") for p in prev], lock_path=LOCK, inbox_path=INBOX)	# 10.1.0
	if session_id:	# inside a hook: no hints, little time
		adopt(name)
		_submod("machine_runs").register(name, me, start, prov)
		return
	for p in prev:
		# a resumed/restarted session keeps its pid but ListAgents may show it under ANOTHER name than the one it claimed with; match it by pid/socket (cross-session messages show from="uds:<socket>"), archive it by session id.
		title = P.session_title(p.get("pid"), p.get("provider") or P.DEFAULT_PROVIDER) or p.get("title") or ""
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
	_submod("ledger").print_unhandled_answers()
	live = adopt(name)
	if live:
		print(f"ADOPTED {len(live)} running process(es)/agent(s) -> `master.py procs`; watch: Bash run_in_background `master.py proc-wait`")
	unreg_lines(claim_view=True)
	handover_stale_line()
	start_load_line()
	_submod("maintenance").hook_warning_line()
	_submod("machine_runs").register(name, me, start, prov)	# for the masters of other projects on this machine
	other = _submod("machine_runs").other_masters_line()
	if other:
		print(other)
	lessons_claim_lines()	# 9.6.0: close-status hints, context-cap check, build hint
	plugin_print("claim")	# 9.10.0: plugin claim lines (load problems: stderr, printed by main)
	if os.environ.get("MASTER_NO_STATS") != "1":
		run_stats(["brief"])	# 9.1.0: record the token statistics of the newest session + its agents (best effort)


