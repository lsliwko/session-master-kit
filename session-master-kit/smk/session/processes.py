"""Process table, owner state, session pid and provider detection, detached spawn and load limits."""
import contextlib
import os
import re
import time
import threading as _threading

from smk.session import home
from smk.session.identity import identity_state, process_identity, service_state
from smk.session.home import P
from smk.base import platform_compat as PC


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
	# stored text from before 10.8.1 in a non-English LC_TIME (month/day names not parseable): compare its clock time, day and year
	# with CURRENT rendered in this process's local time, the form such a lock was written in; the name of the month stays unknown
	clock = re.search(r"(\d+):(\d+):(\d+)", str(stored))
	if not clock:
		return False
	lt = time.localtime(cur[0])
	rest = sorted(int(n) for n in re.findall(r"\d+", str(stored)[:clock.start()] + " " + str(stored)[clock.end():]))
	return [int(n) for n in clock.groups()] == [lt.tm_hour, lt.tm_min, lt.tm_sec] and rest == [lt.tm_mday, lt.tm_year]


_rows_ps = PC._rows_ps	# process-table readers: platform_compat.py
_row_proc = PC._row_proc
_rows_win = PC._rows_win
_WIN_CACHE = PC._WIN_CACHE
_has_proc = PC.has_proc
proc_rows = PC.list_processes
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


def ps_snapshot():
	"""proc_table_snapshot() where each PID lookup starts a `ps` (macOS), else a block that changes nothing: Linux reads /proc per PID
	and Windows caches its listing, both cheaper than one whole-table read (29 lookups: macOS 410 ms vs 96 ms, Linux 2 ms vs 15 ms)."""
	return contextlib.nullcontext() if PC.has_proc() or PC.is_windows() else proc_table_snapshot()


def snapshot_rows():
	"""PID map of the current scan, or a single fresh table for a standalone report."""
	rows = getattr(_PROC_SNAP, "rows", None)
	return rows if rows is not None else {r["pid"]: r for r in proc_rows()}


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
	if lock.get("role") == "agent-worker":
		return identity_state(pid, lock.get("lstart"))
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
is_claude_cmd = P.is_claude_cmd	# the claude CLI process test lives in smk/providers/claude.py (Provider.matches_process)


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


def command_rows():
	"""Rows of all running processes (/proc on Linux, `ps` on macOS), or [] on Windows or where the table is unavailable."""
	if not PC.cwd_known():	# no process command-line scan on Windows
		return []
	try:
		return proc_rows()
	except Exception:
		return []


_WALK = {"unreadable": False}	# the last parent walk ended at a process, not proven dead, whose table row could not be read


def walk_unreadable():
	"""True when the last session_pid walk of this process stopped at a process, not proven dead, whose ps row stayed unreadable.
	It only picks the text of a refusal; it never makes a process the master."""
	return _WALK["unreadable"]


def _ps_retry(pid):
	"""ps(PID); a missing row of a live process (a slow or failed ps) is read twice more before giving up."""
	info = ps(pid)
	for pause in (0.2, 0.5):
		if info or PC.pid_alive(pid) is not True:
			break
		time.sleep(pause)
		row = PC.process_row(pid)	# never from the table snapshot of the caller: that is where the row is missing
		info = (row["ppid"], row["cmd"]) if row else None
	return info


def session_pid_and_provider(start=None):
	"""10.4.0: nearest ancestor matching Claude, Gemini/Antigravity, or GPT/Codex -> (pid, provider).
	Fallback: $SESSION_MASTER_PID / $CLAUDE_SESSION_PID / $GEMINI_SESSION_PID / $CODEX_SESSION_PID."""
	pid = start or os.getppid()
	_WALK["unreadable"] = False
	for _ in range(30):
		info = _ps_retry(pid)
		if not info:
			_WALK["unreadable"] = PC.pid_alive(pid) is not False	# None: a sandbox refuses kill(pid, 0) too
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


def proc_alive(e):
	"""Return True when the registry entry `e` still refers to its process: the PID runs and has the recorded start time."""
	# same PID AND same start time (PIDs are reused); 10.8.1: start times compared TZ/locale-independently
	if not alive(e["pid"]):
		return False
	cur, st = proc_start_time(e["pid"]), e.get("lstart")
	return cur == st or (bool(st) and same_start(st, cur))


def proc_ended(e):
	"""True only when the process of the registry entry E surely is over: its number is free, a zombie or belongs to another start
	time. A row that is missing for a moment (a slow or failed process table) is no end."""
	if proc_alive(e):
		return False
	if PC.pid_alive(e["pid"]) is False or PC.pid_zombie(e["pid"]) is True:
		return True
	now, start = PC.process_start(e["pid"], fresh=True), e.get("lstart")
	return bool(now and start and not same_start(start, now))


def load_limit_reason(load):
	"""Describe measured 1-minute load above the configured threshold, or return an empty string."""
	tooling = home.CONFIG.get("tooling")
	lim = float(tooling.get("max_load", home.TOOLING["max_load"]) if isinstance(tooling, dict) else home.TOOLING["max_load"])
	return f"1-minute load {load:.1f} > {lim:g}" if load is not None and load > lim else ""
