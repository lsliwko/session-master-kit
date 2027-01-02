"""Operating-system differences of the kit (macOS, Linux, Windows) in ONE module. Python 3 stdlib only.

Every OS-specific branch and every OS-specific call (file locks, process table, process liveness, detached spawn, process-tree kill,
keep-awake, host uptime, shell quoting, console encodings) lives here; the rest of the kit calls these functions and never tests the
platform itself. Tests monkeypatch the module-level PLATFORM ("win32", "linux", "darwin").

Load it from a kit script without a package: `_KL.load("smk_platform_compat", <kit dir>/platform_compat.py, shared=True)` (kit_loader.py);
the module is registered as sys.modules["smk_platform_compat"] so every caller shares one PLATFORM.
"""
import builtins
import contextlib
import errno
import json
import os
import random
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import unicodedata

PLATFORM = sys.platform  # tests monkeypatch this ("win32", "linux", "darwin")

KEEPAWAKE_MARKER = "master-keep-awake"
KEEPAWAKE_NAMES = ("caffeinate", "systemd-inhibit", KEEPAWAKE_MARKER)	# command-line fragments of the kit's keep-awake processes
GIT_SAFE = ("-c", "core.fsmonitor=false", "-c", "safe.bareRepository=explicit")	# as SAFE of git_guard.py, which runs on its own

_WIN_NEW_GROUP = 0x00000200	# CREATE_NEW_PROCESS_GROUP
_WIN_DETACHED = 0x00000008		# DETACHED_PROCESS
_WIN_NO_WINDOW = 0x08000000		# CREATE_NO_WINDOW


def platform_name():
	"""The platform name in force (sys.platform, or the value a test set): "win32", "linux", "darwin"."""
	return PLATFORM


def is_windows():
	"""True on Windows."""
	return PLATFORM.startswith("win")


def socket_path_limit():
	"""Bytes a Unix socket path may take with its closing zero: 108 on Linux, 104 on macOS and BSD; None on Windows, where programs use pipes."""
	if is_windows():
		return None
	return 108 if platform_name().startswith("linux") else 104


def system_temp():
	"""The temporary folder that the system shares between programs, whatever TMPDIR says."""
	return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Temp") if is_windows() else "/tmp"


def walk_needs_junction_check():
	"""True when a directory walk can descend into junctions even with followlinks disabled."""
	return is_windows()


def has_proc():
	"""True when /proc is available (Linux)."""
	return PLATFORM.startswith("linux") and os.path.isdir("/proc/self")


TEMP_PLACE = None	# function: path -> the temporary folder of the project that holds PATH, or None (set by smk/session/home.py)


def state_files():
	"""Import on first use so platform-only programs need no state module."""
	from smk.base import state_files
	return state_files


if __name__ == "smk_platform_compat" and __name__ in sys.modules:
	# A standalone caller loaded this file by path with isolated Python. Bind the same
	# platform instance for package imports, including changes to PLATFORM and TEMP_PLACE.
	sys.modules.setdefault("smk.base.platform_compat", sys.modules[__name__])
	sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
	try:
		import smk.base
	finally:
		sys.path.pop(0)


# ---- text files ----

_AGENT_RESTART = re.compile(rb"^(?:- \d{4}-\d\d-\d\d \d\d:\d\d successor briefed: |"
                            rb"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d Follow-up started\.$)")
_STATUS_MARKUP = re.compile(rb"(?:^[ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)?(?:\*{1,2}|_{1,2}|`)?[ \t]*|;[ \t]+)"
                            rb"STATUS(?:\*{1,2}|_{1,2})?:[ \t]*(?:(?:\*{1,2}|_{1,2})[ \t]*)?")
_FOLLOWUP = re.compile(rb"^[ \t]*(?:[-+*] )?(?:\d{4}-\d\d-\d\d \d\d:\d\d(?::\d\d)? )?Follow-up started\b")


_STATUS_MEMO = {}
_STATUS_MEMO_MAX = 8192
_STATUS_MEMO_SETTLE = 2.0


def latest_agent_status(path, decorated=False):
	"""latest_agent_status_read() with a memo: a command asks for the same status file many times, so the file is read once while its
	stat (file, mtime, size) is unchanged; a write by this or another process changes the stat and so drops the entry."""
	try:
		st = os.stat(path)
	except (OSError, TypeError, ValueError):
		return None
	key, stamp = (path, bool(decorated)), (st.st_ino, st.st_mtime_ns, st.st_size)
	hit = _STATUS_MEMO.get(key)
	if hit is not None and hit[0] == stamp:
		return hit[1]
	cache = sys.modules.get("smk.base.facts_cache")	# missing when a script loaded this file directly
	read = lambda: latest_agent_status_read(path, decorated)
	value = cache.fact("status-lines", "%d %s" % (bool(decorated), path), st, read, str) if cache else read()
	if time.time() - st.st_mtime > _STATUS_MEMO_SETTLE:	# a file written just now could be rewritten within the timestamp granularity
		if len(_STATUS_MEMO) >= _STATUS_MEMO_MAX:
			_STATUS_MEMO.clear()
		_STATUS_MEMO[key] = (stamp, value)
	return value


def latest_agent_status_read(path, decorated=False):
	"""Read backward to the latest status. In decorated mode normalize markup and return restart records verbatim."""
	try:
		with open(path, "rb") as f:
			end = f.seek(0, os.SEEK_END)
			partial = b""
			while end:
				start = max(0, end - 16384)
				f.seek(start)
				lines = f.read(end - start).split(b"\n")
				lines[-1] += partial
				partial = lines.pop(0) if start else b""
				for line in reversed(lines):
					if decorated:
						if _AGENT_RESTART.match(line.rstrip()) or _FOLLOWUP.match(line):
							return line.decode("utf-8", "replace").strip()
						match = _STATUS_MARKUP.search(line)
						if match:
							return "STATUS: " + line[match.end():].decode("utf-8", "replace").rstrip()
					if line.startswith(b"STATUS:"):
						return line.decode("utf-8", "replace").rstrip()
					if _AGENT_RESTART.match(line.rstrip()):
						return "STATUS: RUNNING"
				end = start
	except (OSError, TypeError, ValueError):
		pass
	return None


def terminal_text(text):
	"""Blank C0, DEL and C1 controls in external text, keeping tabs and line feeds."""
	return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", " ", text)


def text_open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, **k):
	"""open() that reads and writes text as UTF-8 by default on Windows (its default encodings differ); plain open() elsewhere."""
	if not is_windows():
		return builtins.open(file, mode, buffering, encoding, errors, newline, **k)
	return builtins.open(file, mode, buffering, None if "b" in mode else (encoding or "utf-8"), errors, newline, **k)


# ---- locks ----

def backoff(attempt, base=0.02, cap=0.5):
	"""Bounded exponential backoff with jitter (50-100 % of the step) so parallel agents do not retry in lockstep."""
	return min(cap, base * (2 ** min(int(attempt), 16))) * (0.5 + random.random() / 2)


def lock_ex(f, timeout=None):
	"""Exclusive lock on the open file F. Returns True when the lock is held, False when it is not free within TIMEOUT seconds; without
	TIMEOUT it waits without a limit. Windows: one byte at offset 0 via msvcrt.locking; the wait is one in the kernel, polled where that
	is not possible."""
	if timeout is None and not is_windows():
		import fcntl
		fcntl.flock(f, fcntl.LOCK_EX)
		return True
	n, t0, kernel = 0, time.monotonic(), is_windows()
	while not lock_try(f):
		left = _WAIT_SLICE if timeout is None else timeout - (time.monotonic() - t0)
		if left <= 0:
			return False
		got = _wait_windows(f, min(left, _WAIT_SLICE)) if kernel else None
		if got:
			return True
		if got is None:
			kernel = False	# for the rest of this wait
			time.sleep(backoff(n, 0.005, 0.1))
			n += 1
	return True


_WAIT_SLICE = 0.5	# seconds of one wait in the Windows kernel at most: Ctrl-C is seen only between two of them


def _wait_windows(f, seconds):
	"""Windows: wait up to SECONDS for the byte that lock_try takes; the system hands it over as soon as its holder lets go. True = locked,
	False = still held, None = no such wait for this file (network drive, refused call): the caller polls."""
	try:
		import ctypes
		import msvcrt
		api = ctypes.WinDLL("kernel32", use_last_error=True)
		number, pointer = ctypes.c_ulong, ctypes.c_void_p
		api.LockFileEx.argtypes = [pointer, number, number, number, number, pointer]
		api.GetFinalPathNameByHandleW.argtypes = [pointer, pointer, number, number]
		api.OpenThread.argtypes, api.OpenThread.restype = [number, ctypes.c_int, number], pointer
		api.CancelSynchronousIo.argtypes = api.CloseHandle.argtypes = [pointer]
		handle, name = msvcrt.get_osfhandle(f.fileno()), ctypes.create_unicode_buffer(32768)
		if not api.GetFinalPathNameByHandleW(handle, name, len(name), 0) or name.value.upper().startswith("\\\\?\\UNC\\"):
			return None
		thread = api.OpenThread(1, False, api.GetCurrentThreadId())	# THREAD_TERMINATE: what CancelSynchronousIo asks for
	except (AttributeError, ImportError, OSError, ValueError):
		return None
	if not thread:
		return None
	gate, ended = threading.Lock(), threading.Event()

	def stop():
		"""Cancel the wait at its limit, and again until it has ended: the limit can pass before the call has begun to wait."""
		pause = seconds
		while not ended.wait(pause):
			with gate:	# never a later call of that thread
				if not ended.is_set():
					api.CancelSynchronousIo(thread)
			pause = 0.002

	try:
		threading.Thread(target=stop, daemon=True).start()
		try:
			# exclusive, one byte; the zeroed OVERLAPPED says offset 0. The handle of a Python file is synchronous: the call returns when it is over.
			got = api.LockFileEx(handle, 2, 0, 1, 0, (ctypes.c_size_t * 5)())
			error = ctypes.get_last_error()
		finally:
			with gate:
				ended.set()
	except RuntimeError:	# no new thread, for example while Python ends
		return None
	finally:
		api.CloseHandle(thread)
	return True if got else False if error == 995 else None	# ERROR_OPERATION_ABORTED: cancelled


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


def lock_held(path):
	"""True when another process holds a lock on the file PATH: a shared, non-blocking probe that changes nothing. False for a
	missing or unreadable file and on Windows."""
	if is_windows():
		return False
	import fcntl
	try:
		with open(path, "rb") as f:
			try:
				fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
			except BlockingIOError:
				return True
	except OSError:
		pass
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


def lock_best_effort(f, timeout=30.0):
	"""Exclusive lock on F that never raises and waits at most TIMEOUT seconds (an unsupported platform, a failing lock call or a lock that
	stays busy leaves F unlocked)."""
	try:
		lock_ex(f, timeout)
	except (ImportError, OSError):
		pass


# ---- process table ----

_PS_RE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\w{3}\s+\w{3}\s+\d+\s+[\d:]+\s+\d{4})\s+(.*)$")
_WIN_CACHE = [0.0, []]


def format_seconds(value, unit=True):
	"""Display a duration to hundredths of a second. Tables may supply the unit in the heading."""
	return f"{float(value):.2f}" + (" s" if unit else "")


def subprocess_error(exc):
	"""Keep command arguments out of timeout messages and round the remaining wait reported by subprocess."""
	if isinstance(exc, subprocess.TimeoutExpired) and exc.timeout is not None:
		return "timed out after " + format_seconds(exc.timeout)
	return str(exc)


def cpu_rss(pid):
	"""(CPU seconds used so far, resident bytes) of the process PID, or None."""
	if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
		return None
	try:
		if os.name == "nt":
			return _cpu_rss_windows(pid)
		if has_proc():
			with open("/proc/%d/stat" % pid, encoding="utf-8", errors="replace") as f:
				stat = f.read()
			fields = stat[stat.rfind(")") + 2:].split()
			with open("/proc/%d/statm" % pid, encoding="ascii") as f:
				pages = int(f.read().split()[1])
			return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK"), pages * os.sysconf("SC_PAGE_SIZE")
		out = subprocess.run(["ps", "-p", str(pid), "-o", "time=,rss="], capture_output=True, text=True, timeout=5,
		                     env=dict(os.environ, LC_ALL="C")).stdout.split()
		whole, _, part = out[0].partition(".")
		return etime_seconds(whole) + float("0." + (part or "0")), int(out[1]) * 1024
	except (OSError, ValueError, IndexError, subprocess.SubprocessError):
		return None


def _cpu_rss_windows(pid):
	"""cpu_rss through the Win32 API."""
	import ctypes

	class Memory(ctypes.Structure):
		_fields_ = [("cb", ctypes.c_ulong), ("faults", ctypes.c_ulong)] + [(n, ctypes.c_size_t) for n in
		            ("peak_set", "working_set", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]

	kernel = ctypes.WinDLL("kernel32")
	kernel.OpenProcess.restype = ctypes.c_void_p
	handle = kernel.OpenProcess(0x1000, False, pid)	# PROCESS_QUERY_LIMITED_INFORMATION
	if not handle:
		return None
	handle = ctypes.c_void_p(handle)
	try:
		times, memory = [ctypes.c_uint64() for _ in range(4)], Memory()
		memory.cb = ctypes.sizeof(memory)
		if not kernel.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
			return None
		if not ctypes.WinDLL("psapi").GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
			return None
		return (times[2].value + times[3].value) / 1e7, memory.working_set
	finally:
		kernel.CloseHandle(handle)


def etime_seconds(s):
	"""Convert a `ps` elapsed time ([[dd-]hh:]mm:ss) to seconds."""
	days, _, rest = s.strip().rpartition("-")
	parts = [int(x) for x in rest.split(":")]
	while len(parts) < 3:
		parts.insert(0, 0)
	return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def _ps_env():
	"""`ps lstart` is rendered in the observer's TZ and locale; a fixed UTC/C environment makes it comparable across processes."""
	env = dict(os.environ)
	lc_all = env.pop("LC_ALL", None)	# LC_ALL would override LC_TIME; keep its character set for the command column
	if lc_all:
		env["LC_CTYPE"] = lc_all
	env.update({"TZ": "UTC0", "LC_TIME": "C"})
	return env


_PS_PATH = []


def _ps_program():
	"""Full path of `ps`, looked up once: with a full path and close_fds=False subprocess starts it by posix_spawn, ~1 ms cheaper
	than fork + exec on macOS. Our descriptors are not inheritable (PEP 446), so close_fds=False passes none of them on."""
	if not _PS_PATH:
		_PS_PATH.append(shutil.which("ps") or "ps")
	return _PS_PATH[0]


def _rows_ps(pid=None, timeout=15):
	"""macOS (and Linux without /proc): rows from `ps`. Row = {pid, ppid, cmd, start (ps lstart text, UTC), age (seconds)}."""
	ps = _ps_program()
	args = [ps, "-o", "pid=,ppid=,etime=,lstart=,command=", "-p", str(pid)] if pid else [ps, "-axo", "pid=,ppid=,etime=,lstart=,command="]
	try:
		out = subprocess.run(args, capture_output=True, **text_kwargs(), timeout=timeout, env=_ps_env(), close_fds=False).stdout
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


_MAC_CALLS = []


def _mac_calls():
	"""The system library of macOS with the calls used here, bound once per process; None = the programs (`ps`, `sysctl`) answer."""
	if not _MAC_CALLS:
		try:
			import ctypes as c
			lib = c.CDLL(None)
			lib.proc_pidinfo.argtypes = (c.c_int, c.c_int, c.c_uint64, c.c_void_p, c.c_int)
			lib.sysctlbyname.argtypes = (c.c_char_p, c.c_void_p, c.POINTER(c.c_size_t), c.c_void_p, c.c_size_t)
		except Exception:
			lib = None
		_MAC_CALLS.append(lib)
	return _MAC_CALLS[0]


def _mac_process(pid):
	"""macOS: (start as `ps` prints it, True for a zombie) of PID asked from the kernel. None = ask `ps`: no such process, one of
	another user, or no such call. None is no proof of an end."""
	lib = _mac_calls() if PLATFORM == "darwin" and type(pid) is int and pid > 0 else None
	if lib is None:
		return None
	import ctypes
	buf = ctypes.create_string_buffer(136)	# struct proc_bsdinfo: status at 4, pid at 12, start in seconds at 120
	if lib.proc_pidinfo(pid, 3, 1, buf, 136) != 136:	# PROC_PIDTBSDINFO; 1 = a zombie too
		return None
	num = lambda at, length: int.from_bytes(buf.raw[at:at + length], sys.byteorder)
	start = num(120, 8)
	if num(12, 4) != pid or not start:
		return None
	return time.asctime(time.gmtime(start)), num(4, 4) == 5	# asctime: English and day padded with a space, as ps in the C locale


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


def _rows_win_api():
	"""Windows: the process table from the Win32 API (a few milliseconds); None when it cannot be read. A process that this user may not
	open is listed with its program name instead of its command line."""
	try:
		import ctypes
		nt, k, need = ctypes.WinDLL("ntdll"), ctypes.WinDLL("kernel32"), ctypes.c_ulong()
		k.OpenProcess.restype = ctypes.c_void_p
		size, status = 1 << 19, 0xC0000004
		while status == 0xC0000004 and size <= 1 << 26:	# STATUS_INFO_LENGTH_MISMATCH: more processes than fit
			buf = ctypes.create_string_buffer(size)
			status = nt.NtQuerySystemInformation(5, buf, size, ctypes.byref(need)) & 0xFFFFFFFF	# SystemProcessInformation
			size *= 2
		if status:
			return None
		raw, base, ptr, cmdline = buf.raw, ctypes.addressof(buf), ctypes.sizeof(ctypes.c_void_p), ctypes.create_string_buffer(1 << 16)

		def num(at, length):
			"""Unsigned number of LENGTH bytes at offset AT."""
			return int.from_bytes(raw[at:at + length], "little")

		rows, at, step, now = [], 0, 1, time.time()
		while step:	# SYSTEM_PROCESS_INFORMATION: next entry 0, threads 4, created 32, name 56 (length, pointer), pid and parent after it
			step, pid, created, name = num(at, 4), num(at + 56 + 3 * ptr, ptr), num(at + 32, 8), num(at + 56 + ptr, ptr) - base
			cmd = raw[name:name + num(at + 56, 2)].decode("utf-16-le", "replace") if name > 0 else "System Idle Process"
			h = k.OpenProcess(0x1000, False, pid) if pid else None	# PROCESS_QUERY_LIMITED_INFORMATION
			if h:
				h = ctypes.c_void_p(h)
				if nt.NtQueryInformationProcess(h, 60, cmdline, len(cmdline), ctypes.byref(need)) == 0:	# ProcessCommandLineInformation
					length = int.from_bytes(cmdline[:2], "little")
					cmd = cmdline[2 * ptr:2 * ptr + length].decode("utf-16-le", "replace") or cmd
				k.CloseHandle(h)
			start = (created - 116444736000000000) // 10000000 if created else 0
			if num(at + 4, 4):	# no threads = already ended
				rows.append({"pid": pid, "ppid": num(at + 56 + 4 * ptr, ptr), "cmd": cmd, "start": str(start),
				             "age": max(0, int(now - start)) if start else 0})
			at += step
		return rows
	except Exception:
		return None


def _rows_win():
	"""Windows: the process table, cached ~1 s per invocation; [] when it cannot be read."""
	if time.time() - _WIN_CACHE[0] >= 1.0 or not _WIN_CACHE[1]:
		_WIN_CACHE[1] = _rows_win_api() or []
		_WIN_CACHE[0] = time.time()
	return _WIN_CACHE[1]


def list_processes():
	"""All processes: list of {pid, ppid, cmd, start, age} (Linux /proc, macOS `ps`, Windows the Win32 API)."""
	if is_windows():
		return _rows_win()
	if has_proc():
		try:
			with open("/proc/uptime") as f:
				up = float(f.read().split()[0])
		except Exception:
			up = 0.0
		hz = os.sysconf("SC_CLK_TCK")
		rows = (_row_proc(int(n), hz, up) for n in os.listdir("/proc") if n.isdigit())
		return [r for r in rows if r]
	return _rows_ps()


def _win_open(k, pid):
	"""A handle of process PID that can be asked for its numbers and, where the system allows it, for its end; None = gone or refused."""
	import ctypes
	k.OpenProcess.restype = ctypes.c_void_p
	h = k.OpenProcess(0x101000, False, int(pid)) or k.OpenProcess(0x1000, False, int(pid))	# SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
	return ctypes.c_void_p(h) if h else None


def _win_runs(k, h, code):
	"""True when the process of handle H with the exit code CODE runs. 259 (STILL_ACTIVE) can also be the code it ended with: a
	handle that is signalled (0) belongs to an ended process."""
	return code == 259 and k.WaitForSingleObject(h, 0) != 0


def _win_start(pid):
	"""Windows: start time of the running process PID as in the process table (epoch seconds as text), "" when there is no such process,
	None when the Win32 API cannot tell."""
	try:
		import ctypes
		k = ctypes.WinDLL("kernel32", use_last_error=True)
		h = _win_open(k, pid)
		if not h:
			return "" if ctypes.get_last_error() == 87 else None	# ERROR_INVALID_PARAMETER: no such process
		code, times = ctypes.c_ulong(), [ctypes.c_uint64() for _ in range(4)]
		try:
			if not k.GetExitCodeProcess(h, ctypes.byref(code)) or not k.GetProcessTimes(h, *[ctypes.byref(t) for t in times]):
				return None
			runs = _win_runs(k, h, code.value)
		finally:
			k.CloseHandle(h)
		return str((times[0].value - 116444736000000000) // 10000000) if runs else ""
	except Exception:
		return None


def process_row(pid):
	"""The process-table row of PID read now (None when it does not exist). Windows: a process of the last listing is checked by its start
	time, so a lookup under a lock reads no new table; a process that started after it is read from a new one."""
	if is_windows():
		if _WIN_CACHE[0]:
			row, start = next((r for r in _WIN_CACHE[1] if r["pid"] == pid), None), _win_start(pid)
			if start == "":
				return None
			if row is not None and start and start == row["start"]:
				return dict(row, age=max(0, int(time.time() - float(start))))
			if start:
				_WIN_CACHE[0] = 0.0	# the process started after the last listing
		return next((r for r in _rows_win() if r["pid"] == pid), None)
	if has_proc():
		return _row_proc(pid)
	rows = _rows_ps(pid) if pid else None	# without a number `ps` would list every process
	return rows[0] if rows else None


def fresh_process_row(pid):
	"""Bypass the Windows listing cache for a decision that may lead to a signal."""
	_WIN_CACHE[0] = 0.0
	return process_row(pid)


def process_start(pid, fresh=False):
	"""The start token of PID as its process-table row has it, without its command line (macOS: no `ps` for a process of this user).
	None = no readable row, no proof of an end. FRESH: never from the listing Windows keeps."""
	found = _mac_process(pid)
	if found and not found[1]:
		return found[0]
	row = (fresh_process_row if fresh else process_row)(pid)
	return row.get("start") if row and row.get("pid") == pid else None


def lock_process_start(pid):
	"""Read one start token for diagnostics, "" for a missing PID or None if unknown. Bound the ps fallback on short hook paths."""
	if is_windows():
		return _win_start(pid)
	found = _mac_process(pid)
	if found and not found[1]:
		return found[0]
	rows = [_row_proc(pid)] if has_proc() else _rows_ps(pid, timeout=0.2)
	if rows and rows[0] and rows[0].get("pid") == pid:
		return rows[0].get("start") or None
	return "" if pid_alive(pid) is False else None


def pid_alive(pid):
	"""Existence of PID: True = a process answered, False = it does not exist, None = cannot tell. NEVER os.kill(pid, 0) on Windows
	(it terminates the process): there the Win32 API decides, else the process table (None when it does not show this process itself)."""
	try:
		pid = int(pid)
	except (TypeError, ValueError):
		return None
	if is_windows():
		start = _win_start(pid)
		if start is not None:
			return start != ""
		rows = _rows_win()
		if any(r["pid"] == pid for r in rows):
			return True
		return False if any(r["pid"] == os.getpid() for r in rows) else None
	try:
		os.kill(pid, 0)
		return True
	except ProcessLookupError:
		return False
	except (OSError, OverflowError, ValueError):
		return None


def pid_zombie(pid):
	"""True when PID has exited but its parent has not reaped it yet (state Z: /proc on Linux, the kernel or `ps` on macOS), False when it is not a
	zombie, None when the state cannot be read (no /proc and no ps). Windows has no zombies."""
	if is_windows():
		return False
	try:
		pid = int(pid)
		if has_proc():
			with open("/proc/%d/stat" % pid, "rb") as f:
				s = f.read().decode("utf-8", "replace")
			return s[s.rfind(")") + 2:].split()[0] == "Z"
		found = _mac_process(pid)
		if found:
			return found[1]
		out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, **text_kwargs(), timeout=5).stdout
	except FileNotFoundError:
		return False if has_proc() else None
	except (OSError, ValueError, IndexError, subprocess.SubprocessError):
		return None
	return out.strip().startswith("Z")


def is_orphan(row, by_pid):
	"""True when ROW's parent is gone: init (pid 1) on POSIX, absent from BY_PID (dict pid -> row) on Windows."""
	if is_windows():
		return row["ppid"] not in by_pid
	return row["ppid"] == 1


def parent_gone(row):
	"""True when the parent of process ROW is init (POSIX) or no longer in the process table (Windows)."""
	if is_windows():
		return not any(x["pid"] == row["ppid"] for x in _rows_win())
	return row["ppid"] == 1


def _cwd_libproc(pid):
	"""macOS: working directory via libproc proc_pidinfo(PROC_PIDVNODEPATHINFO) (ctypes); None when unreadable."""
	try:
		import ctypes, ctypes.util
		lib = ctypes.CDLL(ctypes.util.find_library("proc"), use_errno=True)
		buf = ctypes.create_string_buffer(2352)	# struct proc_vnodepathinfo: cdir path at offset 152, 1024 bytes
		if lib.proc_pidinfo(int(pid), 9, 0, buf, 2352) != 2352:
			return None
		return buf.raw[152:152 + 1024].split(b"\0")[0].decode("utf-8", "replace") or None
	except Exception:
		return None


def proc_cwd(pid):
	"""Working directory of a process; None when unknown (Windows has no cheap way)."""
	if is_windows():
		return None
	if has_proc():
		try:
			return os.readlink("/proc/%d/cwd" % int(pid))
		except OSError:
			return None
	if PLATFORM == "darwin":
		cwd = _cwd_libproc(pid)
		if cwd:
			return cwd
	try:
		out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, **text_kwargs(), timeout=10).stdout
	except Exception:
		return None
	return next((l[1:] for l in out.splitlines() if l.startswith("n")), None)


def process_cwds(pids):
	"""Working folders of the processes PIDS that can be read cheaply (no program is started per process); empty on Windows."""
	if is_windows():
		return []
	if PLATFORM == "darwin":
		return [c for c in map(_cwd_libproc, pids) if c]
	return [c for c in map(proc_cwd, pids) if c] if has_proc() else []


def cwd_known():
	"""True where proc_cwd can answer (every system but Windows)."""
	return not is_windows()


def process_environment(pid, cmd):
	"""Command line CMD plus the environment text of process PID, where the OS lets it be read (Windows: the command line only)."""
	if is_windows():
		return cmd
	if has_proc():
		try:
			with open("/proc/%d/environ" % pid, "rb") as f:
				return cmd + " " + f.read().decode("utf-8", "replace").replace("\0", " ")
		except OSError:
			return cmd
	try:
		return subprocess.run(["ps", "eww", "-o", "command=", "-p", str(pid)], capture_output=True, **text_kwargs(), timeout=10).stdout
	except Exception:
		return cmd


def command_line_of(pid):
	"""Command line of process PID without the process table where the OS has a cheap source (Linux /proc), else from `ps`; None = unknown."""
	try:
		with open("/proc/%d/cmdline" % int(pid), "rb") as f:
			return f.read().decode("utf-8", "replace")
	except OSError:
		pass
	if is_windows():
		r = process_row(int(pid))
		return r["cmd"] if r else None
	try:
		return subprocess.run(["ps", "-o", "command=", "-p", str(int(pid))], capture_output=True, **text_kwargs(), timeout=5).stdout
	except Exception:
		return None


def terminate(pid):
	"""SIGTERM (POSIX) / TerminateProcess (Windows, via os.kill)."""
	os.kill(int(pid), signal.SIGTERM)


def kill_process(pid):
	"""SIGKILL of one process (POSIX) / TerminateProcess (Windows)."""
	os.kill(int(pid), signal.SIGTERM if is_windows() else signal.SIGKILL)


def cmd_tokens(cmd, win=None):
	"""Command line -> tokens. Windows: quote-aware (paths with spaces); POSIX: plain split. WIN overrides the platform."""
	if win is None:
		win = is_windows()
	if win:
		return [t.strip('"') for t in re.findall(r'"[^"]*"|\S+', cmd or "")]
	return (cmd or "").split()


def exe_name(cmd, win=None):
	"""Executable name of a command line (basename; Windows: lower case without .exe). WIN overrides the platform."""
	if win is None:
		win = is_windows()
	toks = cmd_tokens(cmd, win=win)
	if not toks:
		return ""
	if not win:
		return os.path.basename(toks[0])
	n = re.split(r"[\\/]", toks[0])[-1].lower()
	return n[:-4] if n.endswith(".exe") else n


EXE_SUFFIXES = (".exe", ".cmd", ".bat", ".com")	# Windows executable / launcher suffixes


def exe_base(name):
	"""Plain program name of NAME (a path or file name): its last path part, lower case, without an EXE_SUFFIXES suffix, on every OS.
	Provider detection compares these plain names only (`claude`, `opencode`, `node`)."""
	n = re.split(r"[\\/]", name or "")[-1].lower()
	for suffix in EXE_SUFFIXES:
		if n.endswith(suffix):
			return n[:-len(suffix)]
	return n


def posix_path(p):
	"""Path text with every backslash turned into a forward slash (stable keys and display on every OS); empty for None/empty."""
	return (p or "").replace("\\", "/")


def path_key(p):
	"""Comparison key of a path: normalised (`.`, `..`, doubled separators), separators as "/", lower-cased on Windows and macOS (case-insensitive file systems)."""
	k = posix_path(os.path.normpath(posix_path(p))) if p else ""
	return k.lower() if PLATFORM.startswith(("win", "darwin")) else k


def names_path(text, path):
	"""True when TEXT (a command line or environment text) names PATH or a path below it: either separator, whole folder names only
	(`/work/app` is not found in `/work/app-2`)."""
	key = path_key(path)
	if key.strip("/") in ("", "."):
		return False
	text = posix_path(text)
	if PLATFORM.startswith(("win", "darwin")):
		text = text.lower()
	if key not in text:	# most calls end here: a plain search needs no compiled pattern per path
		return False
	return re.search(re.escape(key) + r"(?![^/\s\0\"':;,)\]])", text) is not None


class FolderForms(tuple):
	"""Result of folder_forms(): row_in_folders() uses these paths as they are."""


def folder_forms(folders):
	"""The absolute and the real path of each of FOLDERS. A loop over process rows makes them once and passes them to row_in_folders()."""
	return FolderForms(f for folder in folders if folder for f in {os.path.abspath(folder), os.path.realpath(folder)})


def row_in_folders(row, folders):
	"""Does the process ROW (list_processes) belong to one of FOLDERS (paths or folder_forms()): True when its command line names one or its
	working folder lies in one, False when neither does, None when its working folder cannot be read. Starts no program."""
	both = folders if isinstance(folders, FolderForms) else folder_forms(folders)
	if any(names_path(row["cmd"], f) for f in both):
		return True
	cwds = process_cwds([row["pid"]])
	if not cwds:
		return None
	return any(path_under(path_key(c), path_key(f)) for c in cwds for f in both)


def strip_trailing_sep(p):
	"""Path text without trailing separators (both / and \\)."""
	return (p or "").rstrip("/\\")


def relative_path(path, root, *, forward=False):
	"""Display a relative path with native or forward separators. Keep a different drive absolute."""
	try:
		rel = os.path.relpath(path, root)
		return posix_path(rel) if forward else rel
	except ValueError:
		return os.path.abspath(path)


def common_root(path, root, *, resolve_path=False):
	"""Compare complete components against an already prepared root. Different drives never match."""
	try:
		return os.path.commonpath((os.path.realpath(path) if resolve_path else path, root)) == root
	except ValueError:
		return False


def normalized_under(path, root, *, absolute=False):
	"""Normalize case and separators without resolving links."""
	normalize = os.path.abspath if absolute else os.path.normpath
	return path_under(os.path.normcase(normalize(path)), os.path.normcase(normalize(root)))


def path_under(path, root, *, separator=None, strip=None):
	"""Compare text at a path boundary. A specific SEPARATOR restricts the match to that spelling.
	STRIP controls which trailing separators are removed from ROOT for the prefix comparison."""
	if separator is not None:
		return path == root or path.startswith(root.rstrip(strip or separator) + separator)
	a, b = path or "", strip_trailing_sep(root)
	return a == root or a.startswith(b + os.sep) or a.startswith(b + "/")


_WIN_RESERVED = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
                          | {p + d for p in ("COM", "LPT") for d in "123456789¹²³"})


def windows_reserved(name):
	"""True when the path component NAME is a Windows device name ("NUL", "con.txt", "COM1 .log").
	Same rule as pathlib's PurePath.is_reserved, which Python 3.15 removed."""
	return name.partition(".")[0].partition(":")[0].rstrip(" ").upper() in _WIN_RESERVED


def _regular_picture(st):
	"""Use only single-link regular files."""
	if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
		raise OSError("not a single-link regular file")


def _windows_picture_path(path, directory, stack, *, list_dir=True):
	"""Pin each Windows directory, rejecting reparse points before using it."""
	import ctypes
	from ctypes import wintypes as w
	import msvcrt
	from pathlib import Path

	kernel = ctypes.WinDLL("kernel32", use_last_error=True)
	create = kernel.CreateFileW
	create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
	create.restype = w.HANDLE
	close = kernel.CloseHandle
	close.argtypes = (w.HANDLE,)
	info = kernel.GetFileInformationByHandleEx
	info.argtypes = (w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD)
	file_type = kernel.GetFileType
	file_type.argtypes = (w.HANDLE,)
	parts = Path(path).parts
	current = parts[0]
	if not re.fullmatch(r"[A-Za-z]:\\", current):
		raise OSError("picture paths require a local drive")
	for i, part in enumerate(parts):
		if i:
			if ":" in part or part.endswith((".", " ")) or windows_reserved(part):
				raise OSError("invalid picture path component")
			current = os.path.join(current, part)
		is_dir = directory or i + 1 < len(parts)
		# OPEN_REPARSE_POINT | BACKUP_SEMANTICS; omit FILE_SHARE_DELETE while using this path.
		handle = create(current, 0x80 if is_dir else 0x80000000, 3 if is_dir else 1, None, 3, 0x02200000, None)
		if handle == ctypes.c_void_p(-1).value:
			raise FileNotFoundError("picture path missing or unavailable")
		with contextlib.ExitStack() as own:
			own.callback(close, handle)
			flags = (w.DWORD * 2)()
			if (not info(handle, 9, flags, ctypes.sizeof(flags)) or flags[0] & 0x400
			        or bool(flags[0] & 0x10) != is_dir or file_type(handle) != 1):
				raise OSError("picture path is not a regular disk path")
			if is_dir:
				stack.enter_context(own.pop_all())
			else:
				fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
				own.pop_all()  # the descriptor now owns the handle
				return fd
	if list_dir:
		return os.listdir(path)


def _directory_fd(path, stack, create=False):
	"""Pin an absolute POSIX directory without following links during the walk."""
	flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
	parent = os.open(os.sep, flags)
	stack.callback(os.close, parent)
	for part in path.split(os.sep)[1:]:
		if not part:
			continue
		try:
			parent = os.open(part, flags, dir_fd=parent)
		except FileNotFoundError:
			if not create:
				raise
			with contextlib.suppress(FileExistsError):
				os.mkdir(part, 0o700, dir_fd=parent)
			parent = os.open(part, flags, dir_fd=parent)
		stack.callback(os.close, parent)
	return parent


def _posix_picture_path(path, directory, stack):
	"""Walk from the filesystem root using directory descriptors and no-follow opens."""
	parent = _directory_fd(path if directory else os.path.dirname(path), stack)
	if directory:
		return os.listdir(parent)
	name = os.path.basename(path)
	before = os.stat(name, dir_fd=parent, follow_symlinks=False)
	_regular_picture(before)
	fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
	try:
		if not os.path.samestat(before, os.fstat(fd)):
			raise OSError("picture changed during open")
	except BaseException:
		os.close(fd)
		raise
	return fd


@contextlib.contextmanager
def picture_path(path, directory=False):
	"""Read a scoped absolute picture path without following links or opening a known special file."""
	with contextlib.ExitStack() as stack:
		result = (_windows_picture_path if is_windows() else _posix_picture_path)(path, directory, stack)
		if directory:
			yield result
		else:
			with os.fdopen(result, "rb") as f:
				_regular_picture(os.fstat(f.fileno()))
				yield f


def checked_write_path(path):
	"""Check a registered local destination before creating parents or opening a file."""
	path = os.path.abspath(path)
	if PLATFORM == "darwin" and path.startswith(("/var/", "/tmp/")):
		path = "/private" + path
	if is_windows():
		from pathlib import Path
		parts = Path(path).parts
		if not re.fullmatch(r"[A-Za-z]:\\", parts[0]) or any(
		        ":" in part or part.endswith((".", " ")) or windows_reserved(part) for part in parts[1:]):
			raise OSError("invalid local write path")
	if os.path.normcase(os.path.realpath(path)) != os.path.normcase(path):
		raise OSError("redirected write path")
	try:
		_regular_picture(os.lstat(path))
	except FileNotFoundError:
		pass
	return path


@contextlib.contextmanager
def protected_append(path, *, create=True, exclusive=False):
	"""Open a single-link binary file for append, checking its identity before any write."""
	path = checked_write_path(path)
	folder, name = os.path.split(path)
	with contextlib.ExitStack() as stack:
		flags = os.O_RDWR | os.O_APPEND | O_BINARY
		if is_windows():
			if create:
				os.makedirs(folder, exist_ok=True)
			_windows_picture_path(folder, True, stack, list_dir=False)
			target, parent = path, None
		else:
			parent = _directory_fd(folder, stack, create)
			target = name
			flags |= os.O_NOFOLLOW | os.O_NONBLOCK
		try:
			before = os.lstat(path)
			_regular_picture(before)
			if exclusive:
				raise FileExistsError(path)
		except FileNotFoundError:
			if not create:
				raise
			before = None
			flags |= os.O_CREAT | os.O_EXCL
		fd = os.open(target, flags, 0o600, dir_fd=parent)
		with os.fdopen(fd, "a+b") as f:
			current = os.fstat(fd)
			_regular_picture(current)
			if not os.path.samestat(current, os.lstat(checked_write_path(path))) or (
			        before is not None and not os.path.samestat(before, current)):
				raise OSError("write destination changed")
			yield f


def strip_root(text, root):
	"""TEXT without the "ROOT/" prefix of every path in it (Windows: also "ROOT\\"), so paths below ROOT read relative."""
	text = text.replace(root + "/", "")
	return text.replace(root + "\\", "") if is_windows() else text


def regex_flags():
	"""re flags for matching executable names and paths: case-insensitive on Windows."""
	return re.IGNORECASE if is_windows() else 0


def local_desktop_path(reference):
	"""Accept native paths and local file URIs, excluding network and device syntax."""
	from pathlib import PureWindowsPath
	from urllib.parse import unquote, urlsplit

	if not reference or any(ord(c) < 32 for c in reference):
		raise ValueError("invalid local path")
	if reference.lower().startswith("file:"):
		uri = urlsplit(reference)
		if (not reference.lower().startswith("file://") or uri.netloc.lower() not in ("", "localhost")
		        or not uri.path.startswith("/") or uri.query or uri.fragment):
			raise ValueError("invalid local file URI")
		reference = unquote(uri.path)
		if is_windows() and re.match(r"^/[A-Za-z]:/", reference):
			reference = reference[1:]
	if any(ord(c) < 32 for c in reference) or reference.startswith(("//", "\\\\")):
		raise ValueError("invalid local path")
	if is_windows():
		path = PureWindowsPath(reference)
		if (path.anchor and not re.fullmatch(r"[A-Za-z]:\\", path.anchor)
		        or any(":" in part or part.endswith((".", " ")) and part != ".."
		               or windows_reserved(part) for part in path.parts[bool(path.anchor):])):
			raise ValueError("invalid Windows path")
	elif re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", reference):
		raise ValueError("expected a local path")
	return reference


_DESKTOP_PACKAGES = frozenset((
	".action", ".app", ".appex", ".bundle", ".framework", ".kext", ".mpkg", ".pkg", ".plugin",
	".prefpane", ".service", ".workflow",
))
_DESKTOP_LAUNCHABLE = frozenset((
	".ahk", ".alias", ".applescript", ".application", ".appimage", ".awk", ".bas", ".bash", ".bat",
	".bin", ".cjs", ".cmd", ".com", ".command", ".cpl", ".csh", ".desktop", ".dll", ".exe",
	".fish", ".groovy", ".hta", ".ins", ".isp", ".jar", ".js", ".jse", ".ksh", ".lnk", ".lua",
	".mjs", ".msc", ".msi", ".msix", ".msp", ".php", ".pif", ".pl", ".ps1", ".ps1xml", ".ps2",
	".psc1", ".psd1", ".psm1", ".py", ".pyc", ".pyw", ".pyz", ".pyzw", ".rb", ".reg", ".run",
	".scf", ".scpt", ".scptd", ".scr", ".sct", ".settingcontent-ms", ".sh", ".shb", ".shs",
	".sys", ".tcl", ".tcsh", ".url", ".vb", ".vbe", ".vbs", ".webloc", ".website", ".ws",
	".wsc", ".wsf", ".wsh", ".zsh",
))
_EXECUTABLE_HEADERS = (
	b"#!", b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf",
	b"\xbf\xba\xfe\xca", b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
	b"\xcf\xfa\xed\xfe",
)


def desktop_reveal_folder(path, original, mode):
	"""Return a safe containing folder for a script, executable, launcher or application package."""
	for component in reversed((path, *path.parents)):
		if component.suffix.lower() in _DESKTOP_PACKAGES:
			return component.parent
	suffixes = {path.suffix.lower(), original.suffix.lower()}
	if suffixes & _DESKTOP_PACKAGES:
		return path.parent
	if stat.S_ISDIR(mode):
		return None
	launchable = _DESKTOP_LAUNCHABLE
	if is_windows():
		launchable = launchable.union(filter(None, os.environ.get("PATHEXT", "").lower().split(";")))
	if mode & 0o111 or suffixes & launchable:
		return path.parent
	try:
		with picture_path(str(path)) as stream:
			header = stream.read(16)
			if (header.startswith(_EXECUTABLE_HEADERS)
			        or header[:4] in (b"book", b"alis") and b"\0" in header[4:]):
				return path.parent
	except OSError:
		return path.parent
	return None


def open_desktop_path(path, *, directory):
	"""Send an already checked, absolute path to the native file manager or default viewer."""
	path = str(path)
	if is_windows():
		os.startfile(path, "explore" if directory else "open")
		return
	if PLATFORM == "darwin":
		command = ["/usr/bin/open", "-a", "Finder", path] if directory else ["/usr/bin/open", path]
	else:
		command = ["xdg-open", path]
	subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---- spawn / kill ----

def low_priority_kwargs():
	"""Start a below-normal priority child without a console window on Windows."""
	return {"creationflags": getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def detach_kwargs():
	"""Popen kwargs that detach the child from this process/terminal."""
	if is_windows():
		return {"creationflags": _WIN_DETACHED | _WIN_NEW_GROUP | _WIN_NO_WINDOW}
	return {"start_new_session": True}


def detach_kwargs_visible():
	"""Popen kwargs that detach the child (own session / detached process group) without hiding a console window."""
	if is_windows():
		return {"creationflags": _WIN_DETACHED | _WIN_NEW_GROUP}
	return {"start_new_session": True}


def group_kwargs():
	"""Popen kwargs that put the child in its own process group, so kill_tree() can stop it with its children."""
	if is_windows():
		return {"creationflags": _WIN_NEW_GROUP}
	return {"start_new_session": True}


def session_kwargs():
	"""Popen kwargs that start the child in its own session on POSIX (so kill_tree stops its group); none on Windows."""
	return {} if is_windows() else {"start_new_session": True}


def leave_background():
	"""macOS: end the background state this process set itself or another one gave it. False when the system refused, so the state may
	still hold. Elsewhere nothing, True."""
	if PLATFORM != "darwin":
		return True
	try:
		import ctypes
		own = ctypes.CDLL(None).setpriority(4, 0, 0) == 0	# PRIO_DARWIN_PROCESS
		given = subprocess.run(["/usr/sbin/taskpolicy", "-B", "-p", str(os.getpid())], stdin=subprocess.DEVNULL, capture_output=True,
		                       timeout=10).returncode == 0
	except (OSError, AttributeError, subprocess.SubprocessError):
		return False
	return own and given


def kill_tree(proc, grace=0):
	"""Kill the Popen PROC started with group_kwargs() and everything it started (Windows: taskkill /T, POSIX: its process group)."""
	try:
		if is_windows():
			subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
		else:
			if grace:
				# Give supervisors time to stop nested groups. Keep the leader unreaped until the final signal.
				os.killpg(proc.pid, signal.SIGTERM)
				time.sleep(grace)
			os.killpg(proc.pid, signal.SIGKILL)
	except Exception:
		pass
	try:
		proc.kill()
	except Exception:
		pass


def end_leftover_group(pgid, grace=0.0):
	"""End what is left of the process group PGID after its leader: TERM, then KILL after GRACE seconds. Only for a group whose leader
	was verifiably alive a moment ago: its members keep the number reserved. Windows: nothing (the tree is ended with the leader)."""
	if is_windows():
		return
	try:
		os.killpg(pgid, signal.SIGTERM)
		end = time.monotonic() + grace
		while time.monotonic() < end:
			time.sleep(0.05)
			os.killpg(pgid, 0)
		os.killpg(pgid, signal.SIGKILL)
	except OSError:	# nothing left
		pass


def descendant_rows(rows, roots):
	"""Return (depth, row) for each live root and its descendants."""
	children = {}
	for row in rows:
		if row["pid"] != row["ppid"]:
			children.setdefault(row["ppid"], []).append(row)
	depths = {}
	todo = [(0, row, frozenset()) for row in rows if row["pid"] in roots]
	while todo:
		depth, row, above = todo.pop()
		pid = row["pid"]
		if pid in above or pid in depths and depth <= depths[pid]:	# a reused parent id can close a loop
			continue
		depths[pid] = depth
		todo.extend((depth + 1, child, above | {pid}) for child in children.get(pid, []))
	return [(depths[row["pid"]], row) for row in rows if row["pid"] in depths]


def _agent_run_pids(token):
	"""Find processes still carrying the unique launch token, even after reparenting."""
	if not token or is_windows():
		return []
	marker = "SMK_AGENT_RUN_TOKEN=" + token
	if has_proc():
		found = []
		for name in os.listdir("/proc"):
			if name.isdigit():
				try:
					with open("/proc/%s/environ" % name, "rb") as f:
						if marker.encode() in f.read().split(b"\0"):
							found.append(int(name))
				except OSError:
					pass
		return found
	try:
		out = subprocess.run(["ps", "axeww", "-o", "pid=,command="], capture_output=True,
		                     **text_kwargs(), timeout=10).stdout
	except (OSError, subprocess.TimeoutExpired):
		return []
	return [int(line.split(None, 1)[0]) for line in out.splitlines()
	        if re.search(r"(?:^|\s)" + re.escape(marker) + r"(?:\s|$)", line) and line.split()[0].isdigit()]


def kill_agent_children(token):
	"""Stop orphaned descendants carrying the unique launch token."""
	for pid in _agent_run_pids(token):
		marker = "SMK_AGENT_RUN_TOKEN=" + token
		if marker not in process_environment(pid, "").split():
			continue
		try:
			os.kill(pid, signal.SIGKILL)
		except OSError:
			pass


def kill_agent_tree(proc, token):
	"""Kill a timed-out agent group, separate child groups, and detached children of this launch."""
	if proc.returncode is not None:
		kill_agent_children(token)
		return
	if is_windows():
		kill_tree(proc)
		return
	# Keep an exited group leader unreaped until its group is killed.
	try:
		rows = descendant_rows(list_processes(), {proc.pid})
	except OSError:
		rows = []
	kill_tree(proc)
	# Recheck identities before signalling children that may have left the group.
	try:
		current = {r["pid"]: r["start"] for r in list_processes()} if rows else {}
	except OSError:
		current = {}
	for _depth, row in rows:
		if current.get(row["pid"]) == row["start"] and row["pid"] != proc.pid:
			try:
				os.kill(row["pid"], signal.SIGKILL)
			except OSError:
				pass
	# A double-forked process may no longer have any ancestor in the agent group.
	kill_agent_children(token)


_SPAWN_DETACHED = ("import subprocess,sys\n"
                   "kw={'creationflags':0x00000008|0x00000200|0x08000000} if sys.platform.startswith('win') else {'start_new_session':True}\n"
                   "log=open(sys.argv[1],'a') if sys.argv[1] else sys.stdin\n"
                   "p=subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,close_fds=True,**kw)\n"
                   "print(p.pid)\n")


def spawn_detached(argv, log, env=None):
	"""Start ARGV fully DETACHED from this session: a short-lived middle process starts it in a new session (Windows: detached
	process group) and exits at once, so its parent is init (POSIX) / gone (Windows) and it outlives the session that queued it.
	Output -> LOG (appended). ENV replaces the environment. Returns the pid."""
	# Pass a protected log through the launcher's unused stdin so it never reopens the path.
	stream = hasattr(log, "fileno")
	if not stream:
		os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
	r = subprocess.run([sys.executable, "-I", "-c", _SPAWN_DETACHED, "" if stream else log] + list(argv), stdin=log if stream else subprocess.DEVNULL,
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, env=env)
	return int(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])


class StopRequested(InterruptedError):
	"""A stop signal observed between operations, outside the signal handler."""

	def __init__(self, number):
		"""Record the signal and its shell exit code."""
		self.code = 128 + number
		super().__init__("received signal %d" % number)


@contextlib.contextmanager
def stop_requests():
	"""Defer termination until a safe point and restore the caller's handlers on exit."""
	previous = {}
	requested = []

	def request(number, frame):
		"""Remember only the first signal until the next safe point."""
		if not requested:
			requested.append(number)

	def check():
		"""Raise a pending stop request outside the signal handler."""
		if requested:
			raise StopRequested(requested[0])

	try:
		for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
			number = getattr(signal, name, None)
			if number is not None:
				previous[number] = signal.getsignal(number)
		on_stop_signals(request)
		if previous.get(signal.SIGINT) != signal.SIG_IGN:
			try:
				signal.signal(signal.SIGINT, request)
			except ValueError:  # not the main thread
				pass
		yield check
	finally:
		for number, handler in previous.items():
			if signal.getsignal(number) is request:
				signal.signal(number, handler)


class WorkerStopUnconfirmed(Exception):
	"""An agent timeout needs recovery before another worker can start."""


@contextlib.contextmanager
def owned_process(args, **kwargs):
	"""Keep the private group leader unreaped until cancellation has stopped the group."""
	token = (kwargs.get("env") or {}).get("SMK_AGENT_RUN_TOKEN")
	proc = subprocess.Popen(args, **kwargs, **group_kwargs())
	timed_out = False
	try:
		yield proc
	except subprocess.TimeoutExpired:
		timed_out = True
		raise
	finally:
		if proc.returncode is None:
			if token:
				kill_agent_tree(proc, token)
			else:
				kill_tree(proc)
			try:
				proc.wait(timeout=5)
			except subprocess.TimeoutExpired as exc:
				if token:
					raise WorkerStopUnconfirmed("stop requested, worker exit unconfirmed") from exc
				raise
		elif token:
			kill_agent_children(token)
		for stream in (proc.stdin, proc.stdout, proc.stderr):
			if stream is not None:
				stream.close()
		if timed_out and token:
			# other members of the group can end a moment after the reaped leader: they get up to 5 s too
			for _ in range(100):
				if group_gone(proc.pid):
					break
				time.sleep(0.05)
			else:
				raise WorkerStopUnconfirmed("worker exited, process group stop unconfirmed")


def wait_worker(proc, deadline, stop, capture=False):
	"""Check cancellation during long waits. Retrying communicate preserves accumulated output."""
	wait = proc.communicate if capture else proc.wait
	while True:
		stop()
		left = deadline - time.monotonic()
		try:
			return wait(timeout=max(0, min(left, 0.25)))
		except subprocess.TimeoutExpired:
			if left <= 0.25:
				raise


def group_gone(pid):
	"""A surviving private group can outlive its leader. Never signal a stale group to stop it."""
	if is_windows():
		return pid_alive(pid) is False
	try:
		os.killpg(pid, 0)
	except ProcessLookupError:
		return True
	except (OSError, ValueError, OverflowError):
		pass
	return False


def run_shell(cmd, cwd, out, timeout=None, stop=None, env=None):
	"""Run a queued command line, output into file OUT; returns the exit code. $MASTER_SHELL (path to bash) wins; else bash/sh on POSIX,
	cmd.exe (shell=True) on Windows. ENV replaces the environment."""
	kw = dict(cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
	sh = os.environ.get("MASTER_SHELL")
	if not sh and is_windows():
		args = cmd
		kw["shell"] = True
	else:
		args = [sh or shutil.which("bash") or "/bin/sh", "-c", cmd]
	if timeout is None:
		return subprocess.run(args, **kw).returncode
	deadline = time.monotonic() + timeout
	with owned_process(args, **kw) as proc:
		return wait_worker(proc, deadline, stop or (lambda: None))


def run_shell_capture(cmd, timeout=5, cwd=None):
	"""Run the user-configured command CMD through the platform shell (list = no shell) in CWD, stdout/stderr captured as text."""
	if isinstance(cmd, list):
		args, shell = cmd, False
	elif is_windows():
		args, shell = str(cmd), True
	else:
		args, shell = ["sh", "-c", str(cmd)], False
	return subprocess.run(args, capture_output=True, timeout=timeout, shell=shell, cwd=cwd, stdin=subprocess.DEVNULL, **text_kwargs())


def command_args(command):
	"""Return the Popen arguments that run COMMAND, a list. A single entry that is no program is a command line for the shell: $MASTER_SHELL,
	else bash or sh on POSIX and cmd.exe on Windows."""
	found = shutil.which(command[0])
	if len(command) > 1 or found:
		return {"args": [found or command[0]] + command[1:]}
	sh = os.environ.get("MASTER_SHELL") or (None if is_windows() else shutil.which("bash") or "/bin/sh")
	return {"args": [sh, "-c", command[0]]} if sh else {"args": command[0], "shell": True}


def exit_code(returncode):
	"""Return the exit code to pass on for the Popen RETURNCODE: 128 + N for a process ended by the signal N (POSIX); a Windows status above
	the range of sys.exit as its signed value."""
	if returncode < 0 and not is_windows():
		return 128 - returncode
	return returncode - 2 ** 32 if returncode > 0x7fffffff else returncode


def on_stop_signals(handler):
	"""Call HANDLER for the signals that ask this process to end (SIGTERM, SIGHUP, Windows SIGBREAK), except for those that are ignored (nohup)."""
	for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
		number = getattr(signal, name, None)
		try:
			if number is not None and signal.getsignal(number) != signal.SIG_IGN:
				signal.signal(number, handler)
		except ValueError:	# not the main thread
			pass


def stop_tree(pid, force=False):
	"""Stop the process PID and everything it started, found through the process table (POSIX: SIGTERM, with FORCE SIGKILL; Windows: taskkill)."""
	if is_windows():
		subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		return
	children, starts = {}, {}
	for row in list_processes():
		children.setdefault(row["ppid"], []).append(row["pid"])
		starts[row["pid"]] = row.get("start")
	todo, seen = [pid], set()
	while todo:
		one = todo.pop()
		if one in seen:
			continue
		seen.add(one)
		todo += children.get(one, [])
		if one != pid and process_start(one, fresh=True) != starts[one]:	# ended since the listing: the number may be another program's
			continue
		try:
			os.kill(one, signal.SIGKILL if force else signal.SIGTERM)
		except OSError:
			pass


def exec_replace(argv):
	"""Replace this process with argv[0] ARGV. Windows: os.execv does not quote argv and detaches from the console, so the new
	process starts as a child and this one exits."""
	if is_windows():
		subprocess.Popen(argv)
		os._exit(0)
	os.execv(sys.executable, argv)


_REPLACEMENT_READY = "SESSION_MASTER_REPLACEMENT_READY"
LAST_REPLACEMENT = None	# the process of the last replacement that became ready


def replacement_ready_file():
	"""Consume the one-use readiness path so later children inherit only the normal environment."""
	return os.environ.pop(_REPLACEMENT_READY, None)


def start_replacement(argv, state, version, timeout=10, *, accept=None, **launch):
	"""Start ARGV with inherited log handles and wait for VERSION to report readiness.

	The caller releases the listener before calling. On a failed handoff the child is reaped so the caller can bind again.	"""
	global LAST_REPLACEMENT
	import tempfile
	with tempfile.TemporaryDirectory(prefix="dashboard-restart-", dir=state) as tmp:
		ready = os.path.join(tmp, "ready")
		launch.setdefault("stdout", sys.stdout)
		launch.setdefault("stderr", sys.stderr)
		launch["env"] = dict(launch.get("env", os.environ), **{_REPLACEMENT_READY: ready})
		if is_windows():	# the server's priority: a child does not inherit it
			launch["creationflags"] = launch.get("creationflags", 0) | subprocess.HIGH_PRIORITY_CLASS
		proc = subprocess.Popen(argv, **launch)
		started = False
		try:
			deadline = time.monotonic() + timeout
			while time.monotonic() < deadline:
				code = proc.poll()
				if code is not None:
					raise OSError("replacement exited with status %d" % code)
				try:
					with open(ready, encoding="utf-8") as f:
						data = f.read()
					if accept:
						result = accept(proc, data)
						started, LAST_REPLACEMENT = True, proc
						return result
					started = data == version
				except FileNotFoundError:
					pass
				if started:
					return
				time.sleep(0.1)
			raise OSError("replacement did not become ready")
		finally:
			if not started:
				# The unreaped direct child (Windows process handle) belongs to this launch.
				if proc.poll() is None:
					proc.kill()
				try:
					proc.wait(timeout=5)
				except subprocess.TimeoutExpired as ex:
					raise OSError("replacement exit unconfirmed") from ex


def folder_key(path):
	"""Return a short stable key of the folder PATH (hash of its real path); a dashboard publishes it as `project_key`."""
	import hashlib
	return hashlib.sha256(os.fsencode(os.path.realpath(path))).hexdigest()[:20]


def exclusive_bind(sock):
	"""Make SOCK refuse a port another socket already listens on. Windows: SO_EXCLUSIVEADDRUSE (SO_REUSEADDR there lets two servers
	share one port); elsewhere SO_REUSEADDR already fails on a listening port, so nothing is changed."""
	if is_windows():
		import socket
		sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)


def quote_arg(text):
	"""Quote TEXT as one shell argument for the platform shell (POSIX quoting; cmd.exe quoting on Windows)."""
	return subprocess.list2cmdline([text]) if os.name == "nt" else shlex.quote(text)


def split_command(spec):
	"""Split the command line SPEC into an argv list (Windows: backslashes kept)."""
	return shlex.split(str(spec), posix=os.name != "nt")


# ---- https ----

CA_BUNDLES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")	# macOS/BSD, Debian, RHEL


def urlopen_https(url, timeout=60, opener=None, headers=None):
	"""urllib.request.urlopen(URL) that verifies certificates: first with the default SSL context, then with each system CA bundle in
	CA_BUNDLES that exists (Python builds without installed CA certificates fail the default context). Verification is never disabled.
	OPENER(url, timeout, context) is a test hook (default urlopen). Non-https URLs go straight to urlopen. Raises OSError naming the
	fix when every option fails certificate verification. Requests with HEADERS require HTTPS and reject redirects."""
	import ssl
	import urllib.error
	import urllib.request

	class NoRedirect(urllib.request.HTTPRedirectHandler):
		"""Refuse redirects for requests carrying private headers."""

		def redirect_request(self, *args):
			"""Let urllib report the redirect as an HTTP error."""
			return None

	request = url
	if headers:
		if not str(url).lower().startswith("https://"):
			raise ValueError("Request headers require HTTPS")
		request = urllib.request.Request(url)
		for name, value in headers.items():
			request.add_unredirected_header(name, value)

	def call(ctx):
		"""One urlopen attempt with the SSL context CTX."""
		if opener is not None:
			return opener(request, timeout, ctx)
		if headers:
			client = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=ctx))
			return client.open(request, timeout=timeout)
		return urllib.request.urlopen(url, timeout=timeout, context=ctx)

	if not str(url).lower().startswith("https:"):
		return call(None)
	err = None
	contexts = [None] + [c for c in (_ca_context(ssl, p) for p in CA_BUNDLES) if c is not None]
	for ctx in contexts:
		try:
			return call(ctx)
		except (urllib.error.URLError, ssl.SSLError, OSError) as e:
			reason = getattr(e, "reason", e)
			if "CERTIFICATE_VERIFY_FAILED" not in str(reason) and not isinstance(reason, ssl.SSLCertVerificationError):
				raise
			err = e
	raise OSError("HTTPS certificate verification failed (%s). Install the CA certificates (python.org builds: run "
	              "'Install Certificates.command'), or point SSL_CERT_FILE at a CA bundle file." % (err,))


def _ca_context(ssl, path):
	"""A verifying SSL context loaded from the CA bundle file PATH, or None when the file is missing or unreadable."""
	if not os.path.isfile(path):
		return None
	try:
		return ssl.create_default_context(cafile=path)
	except (OSError, ssl.SSLError):
		return None


# ---- files ----

def ntfs_compressed(path):
	"""True if compressed, False if uncompressed, None if unsupported or unreadable."""
	import ctypes
	from ctypes import wintypes

	kernel = ctypes.WinDLL("kernel32", use_last_error=True)
	if path.startswith("\\\\"):	# UNC path
		return None
	volume = ctypes.create_unicode_buffer(32768)
	if not kernel.GetVolumePathNameW(path, volume, len(volume)):
		return None
	if kernel.GetDriveTypeW(volume) not in (2, 3):	# removable or fixed, never mapped network drives
		return None
	fs_name, flags = ctypes.create_unicode_buffer(32), wintypes.DWORD()
	if not kernel.GetVolumeInformationW(volume, None, 0, None, None, ctypes.byref(flags), fs_name, len(fs_name)):
		return None
	if fs_name.value.upper() == "NTFS" and flags.value & 0x10:	# FILE_FILE_COMPRESSION
		return bool(os.stat(path).st_file_attributes & 0x800)	# FILE_ATTRIBUTE_COMPRESSED
	return None


def btrfs_inode_flags(path):
	"""Mount options and inode flags, or None when this is not Btrfs."""
	import fcntl
	import struct

	fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
	try:
		with open("/proc/self/fdinfo/%d" % fd, encoding="ascii") as info:
			mount_id = next((line.split()[1] for line in info if line.startswith("mnt_id:")), None)
		if mount_id is None:
			return None
		with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as mounts:
			for line in mounts:
				if line.split(" ", 1)[0] != mount_id:
					continue
				left, right = line.strip().split(" - ", 1)
				fs, _device, super_opts = right.split(" ", 2)
				if fs == "btrfs":
					size = struct.calcsize("l")
					flags = fcntl.ioctl(fd, 0x80006601 | (size << 16), bytes(size))	# FS_IOC_GETFLAGS
					return set(left.split()[5].split(",")) | set(super_opts.split(",")), int.from_bytes(flags[:4], sys.byteorder)
				return None
	finally:
		os.close(fd)


def spelling(name):
	"""NAME without what a file system may ignore: the letter case and the Unicode form of accents."""
	return unicodedata.normalize("NFC", name).casefold()


def case_alias(root, rel):
	"""Return the actual relative name if REL opens a differently spelled entry, else None.

	Directory entries distinguish case aliases from two separate names, even hard links.
	"""
	if not os.path.lexists(os.path.join(root, rel)):
		return None
	parts = []
	for part in rel.split(os.sep):
		folder = os.path.join(root, *parts)
		names = os.listdir(folder)
		if part not in names:
			path = os.path.join(folder, part)
			part = next((n for n in names if spelling(n) == spelling(part)
			             and os.path.samefile(path, os.path.join(folder, n))), part)
		parts.append(part)
	actual = os.path.join(*parts)
	return actual if actual != rel else None


CASE_PREFIX = ".smk-case-"	# folders of kits before 15.9.0: the entry in one can be the only copy of a file, so nothing removes it


def rename_case(root, old, new):
	"""Change the spelling of an entry, folder by folder, each by one rename of the system: at every moment the entry has one of both names,
	and no file of another writer is moved or replaced. OSError, with the old spelling kept, where the file system cannot do that."""
	for before, after in zip(old.split(os.sep), new.split(os.sep)):
		src, dst = os.path.join(root, before), os.path.join(root, after)
		if before != after:
			names = os.listdir(root)
			if before not in names and after in names and os.path.isdir(dst):	# a sibling already renamed this folder
				root = dst
				continue
			if after in names:
				raise FileExistsError(dst)
			try:
				_rename_new(src, dst)
			except FileExistsError as ex:
				raise FileExistsError(errno.EEXIST, "the name is taken, or this file system cannot change only the letter case of a name; "
				                      "%s keeps its name, rename it by hand" % src, dst) from ex
			except OSError as ex:	# exFAT and FAT on macOS: both spellings are one entry, so a plain rename has nothing to replace
				unknown = ex.errno == errno.EINVAL and not os.path.lexists(dst)	# NFS, sshfs: no never-replacing rename there
				if not unknown and (PLATFORM != "darwin" or ex.errno != errno.ENOTSUP or not os.path.samestat(os.lstat(src), os.lstat(dst))):
					raise
				os.rename(src, dst)
		root = dst


def _rename_new(src, dst, retries=5):
	"""Rename SRC, an entry of any kind, to the free name DST in one step of the system. FileExistsError when the name is taken, another
	OSError where the system or the file system has no rename that never replaces. On Windows a reader holding the file open raises
	PermissionError, so retry with a short backoff."""
	for attempt in range(retries + 1) if is_windows() else ():
		try:
			return os.rename(src, dst)	# refuses an existing DST
		except PermissionError:
			if attempt == retries:
				raise
			time.sleep(backoff(attempt, 0.02, 0.25))
	import ctypes
	libc, a, b = ctypes.CDLL(None, use_errno=True), os.fsencode(src), os.fsencode(dst)
	try:
		failed = libc.renamex_np(a, b, 4) if PLATFORM == "darwin" else libc.renameat2(-100, a, -100, b, 1)	# RENAME_EXCL, RENAME_NOREPLACE
	except AttributeError:
		raise OSError(errno.ENOTSUP, "this system has no rename that never replaces", dst)
	if failed:
		raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), src, None, dst)


def clone_metadata(path):
	"""Return comparable permissions, ownership, flags and extended attributes for cache clones."""
	st = os.lstat(path)
	attrs = tuple((k, os.getxattr(path, k, follow_symlinks=False))
	              for k in sorted(os.listxattr(path, follow_symlinks=False))) if hasattr(os, "listxattr") else ()
	return st.st_mode, st.st_uid, st.st_gid, getattr(st, "st_flags", 0), attrs


def _darwin_clone(src, dst):
	"""Ask clonefile to create DST without following symlinks or copying ownership."""
	import ctypes
	clonefile = ctypes.CDLL(None).clonefile
	clonefile.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32)
	clonefile.restype = ctypes.c_int
	a, b = os.fsencode(src), os.fsencode(dst)
	return b"\0" not in a and b"\0" not in b and clonefile(a, b, 0x0003) == 0


def supports_tree_clone():
	"""Whether this OS can request a directory clone on a supported volume."""
	return PLATFORM == "darwin"


def clone_tree(src, dst):
	"""Clone a directory into an absent path on macOS. Callers own the private staging folder."""
	try:
		return supports_tree_clone() and stat.S_ISDIR(os.lstat(src).st_mode) and _darwin_clone(src, dst)
	except (OSError, AttributeError, ImportError, ValueError):
		return False


def clear_clone_flags(path, st):
	"""Allow edits and cleanup of a clone without touching the flags on its source."""
	if getattr(st, "st_flags", 0):
		blocked = stat.UF_IMMUTABLE | stat.UF_APPEND | stat.SF_IMMUTABLE | stat.SF_APPEND
		if st.st_flags & blocked:
			os.chflags(path, st.st_flags & ~blocked, follow_symlinks=False)


def link_readonly(src, dst, st):
	"""Link a non-writable Linux file and verify the sampled inode before using the link."""
	if not PLATFORM.startswith("linux") or not stat.S_ISREG(st.st_mode) or st.st_mode & 0o222:
		return False
	try:
		os.link(src, dst, follow_symlinks=False)
	except (OSError, NotImplementedError):
		return False
	now = os.lstat(dst)
	if os.path.samestat(st, now) and now.st_mode == st.st_mode:
		return True
	os.unlink(dst)
	return False


def clone_or_raise(src, dst):
	"""macOS clonefile(2): DST becomes a copy-on-write clone of SRC; OSError with the errno of the system when it cannot."""
	import ctypes
	libc = ctypes.CDLL(None, use_errno=True)
	if libc.clonefile(os.fsencode(src), os.fsencode(dst), 1) != 0:	# 1 = CLONE_NOFOLLOW
		e = ctypes.get_errno()
		raise OSError(e, os.strerror(e), src)


def allocated_bytes(path, info):
	"""Allocated blocks on Unix, compressed size including sparse file savings on Windows."""
	if hasattr(info, "st_blocks"):
		return info.st_blocks * 512
	if not stat.S_ISREG(info.st_mode):
		return 0
	import ctypes
	high = ctypes.c_uint32()
	low = ctypes.windll.kernel32.GetCompressedFileSizeW(path, ctypes.byref(high)) & 0xffffffff
	if low == 0xffffffff and ctypes.windll.kernel32.GetLastError():
		return 0
	return high.value << 32 | low


_PRIVATE_SIZE = []	# the C library of macOS, loaded once


def private_bytes(path, st):
	"""The bytes that only the file PATH (lstat result ST) holds: on macOS its APFS private size, else its allocated blocks, on Windows its
	length. A file system without the number gives the allocated blocks."""
	blocks = getattr(st, "st_blocks", None)
	allocated = st.st_size if blocks is None else blocks * 512
	if sys.platform != "darwin" or not stat.S_ISREG(st.st_mode):
		return allocated
	import ctypes
	import struct
	try:
		if not _PRIVATE_SIZE:
			_PRIVATE_SIZE.append(ctypes.CDLL(None, use_errno=True))
		# attrlist: 5 groups, only forkattr ATTR_CMNEXT_PRIVATESIZE; options FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED
		wanted = ctypes.create_string_buffer(struct.pack("<HH5I", 5, 0, 0, 0, 0, 0, 0x8))
		got = ctypes.create_string_buffer(32)
		if _PRIVATE_SIZE[0].getattrlist(os.fsencode(path), wanted, got, len(got), 0x21):
			return allocated
		return struct.unpack_from("<IQ", got.raw)[1]
	except (OSError, AttributeError, ValueError, struct.error):
		return allocated


def clone_file(src, dst):
	"""Clone a regular file into a new DST. Return False on failure and remove any output created by this call."""
	created = False
	try:
		if PLATFORM == "darwin":
			if not stat.S_ISREG(os.lstat(src).st_mode) or not _darwin_clone(src, dst):
				return False
			created = True
			st = os.lstat(dst)
			if not stat.S_ISREG(st.st_mode):
				os.unlink(dst)
				return False
			clear_clone_flags(dst, st)
		elif PLATFORM.startswith("linux"):
			import fcntl
			fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
			try:
				if not stat.S_ISREG(os.fstat(fd).st_mode):
					return False
				with open(dst, "xb") as out:
					created = True
					fcntl.ioctl(out.fileno(), 0x40049409, fd)  # FICLONE
					os.fchmod(out.fileno(), stat.S_IMODE(os.fstat(fd).st_mode))	# the clone takes the content only
			finally:
				os.close(fd)
			shutil.copystat(src, dst)	# as copy2 keeps it
		else:
			return False
		return True
	except (OSError, AttributeError, ImportError, ValueError):
		if created:
			with contextlib.suppress(FileNotFoundError):
				os.unlink(dst)
		return False


def mode_bits(st):
	"""Permission bits of a stat result (0 on Windows, where they carry no meaning)."""
	return 0 if os.name == "nt" else st.st_mode & 0o777


def exchange_files(tmp, dst):
	"""Put the file TMP in the place of DST in one step; return the path that now holds what DST had. OSError where the system cannot."""
	import ctypes
	backup = tmp + ".previous"
	if os.name == "nt":
		if not ctypes.windll.kernel32.ReplaceFileW(dst, tmp, backup, 0, None, None):
			raise ctypes.WinError()
		return backup
	lib = ctypes.CDLL(None, use_errno=True)
	os.rename(tmp, backup)
	src, dest = os.fsencode(backup), os.fsencode(dst)
	if sys.platform == "darwin":
		rc = lib.renamex_np(src, dest, 2)  # RENAME_SWAP
	elif hasattr(lib, "renameat2"):
		rc = lib.renameat2(-100, src, -100, dest, 2)  # AT_FDCWD, RENAME_EXCHANGE
	else:
		raise OSError("atomic exchange unavailable")
	if rc:
		raise OSError(ctypes.get_errno(), "file exchange failed")
	return backup


def move_to_new(tmp, dst):
	"""Move TMP to DST only when DST does not exist."""
	os.link(tmp, dst)
	os.unlink(tmp)


def apply_mode(path, mode):
	"""chmod PATH to MODE (not on Windows)."""
	if mode and os.name != "nt":
		os.chmod(path, mode)


# ---- text subprocess, priority, atomic replace, load, ssl ----

O_BINARY = getattr(os, "O_BINARY", 0)	# os.open flag: binary mode on Windows, 0 elsewhere


def text_kwargs():
	"""subprocess.run/Popen kwargs for text-mode output decoded as UTF-8 (Windows would use the ANSI code page); undecodable bytes are replaced."""
	return {"encoding": "utf-8", "errors": "replace"}


def lower_priority(*, strict=False):
	"""Lower process priority where os.nice exists. Return True when applied. In strict mode propagate a failed call."""
	if not hasattr(os, "nice"):
		return False
	try:
		os.nice(19)
		return True
	except OSError:
		if strict:
			raise
		return False


def replace_atomic(src, dst, retries=5):
	"""os.replace(SRC, DST); on Windows a reader holding DST open raises PermissionError, so retry with a short backoff."""
	for attempt in range(retries + 1):
		try:
			os.replace(src, dst)
			return
		except PermissionError:
			if not is_windows() or attempt >= retries:
				raise
			time.sleep(backoff(attempt, 0.02, 0.25))


def hard_link(path, name):
	"""Make NAME a second name of the file PATH; FileExistsError when NAME is taken, another OSError on a file system without hard links."""
	os.link(path, name)


def flush_to_disk(fd):
	"""Flush the open file descriptor FD to the disk itself: F_FULLFSYNC on macOS (fsync there leaves the data in the drive
	cache), os.fsync on Linux and Windows and on a macOS file system without F_FULLFSYNC. Any other error of it is raised: a later fsync can
	succeed although the data never reached the disk."""
	if PLATFORM == "darwin":
		try:
			import fcntl
			fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
			return
		except (ImportError, AttributeError):
			pass
		except OSError as ex:
			if ex.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOTTY, errno.EINVAL, errno.ENOSYS):
				raise
	os.fsync(fd)


RAG_READ_WINDOW = 1024


def _metric_kind(row):
	"""Keep unsuccessful and index-only events from displacing reads in each dashboard row."""
	if not isinstance(row, dict):
		return None
	via = row.get("via")
	try:
		float(row.get("ms"))
		int(row.get("result_count"))
		read = bool(row.get("ok", True) and posix_path(str(row.get("db") or "")).lstrip("./"))
	except (TypeError, ValueError, OverflowError):
		read = False
	return (str(row.get("project_id", "home")), str(row.get("tool")), via if via in ("mcp", "http") else None, read)


def trim_jsonl_by_kind(path, keep=RAG_READ_WINDOW, max_bytes=262144):
	"""Above MAX_BYTES, keep the last KEEP rows per project, tool, route and event kind in file order.

	Rare kinds (MCP or REST rows among many command-line rows) survive the cut. The caller holds the file lock."""
	if os.path.getsize(path) <= max_bytes:
		return
	with open(path, encoding="utf-8", errors="replace") as f:
		lines = f.readlines()
	seen, kept = {}, set()
	for i in range(len(lines) - 1, -1, -1):
		try:
			kind = _metric_kind(json.loads(lines[i]))
		except ValueError:
			kind = None
		seen[kind] = seen.get(kind, 0) + 1
		if seen[kind] <= keep:
			kept.add(i)
	if len(kept) == len(lines):
		return
	tmp = "%s.%d.tmp" % (path, os.getpid())
	with open(tmp, "w", encoding="utf-8") as f:
		f.writelines(lines[i] for i in sorted(kept))
	replace_atomic(tmp, path)


def move_exclusive(src, dst, *, atomic=False):
	"""Move the file SRC to DST unless DST exists; True = moved, False = DST exists (SRC stays). Other errors raise OSError.

	A hard link makes the move atomic. Where the file system has no hard links, DST is created exclusively and filled with the bytes of SRC.
	With atomic=True, Windows uses its exclusive rename and other platforms require a hard link.
	"""
	if atomic and is_windows():
		try:
			os.rename(src, dst)
		except FileExistsError:
			return False
		return True
	try:
		os.link(src, dst)
	except FileExistsError:
		return False
	except (OSError, AttributeError, NotImplementedError) as ex:
		if atomic:
			raise OSError(f"Could not publish {dst} atomically: {ex}") from ex
		with builtins.open(src, "rb") as f:
			data = f.read()
		try:
			fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY | O_BINARY, os.stat(src).st_mode & 0o777)
		except FileExistsError:
			return False
		try:
			with os.fdopen(fd, "wb") as f:
				f.write(data)
		except OSError as failed:	# nothing is removed: the name can hold another writer's file by now
			raise OSError(failed.errno, "%s; the source stays, an incomplete copy can be left at this name" % failed.strerror, dst) from failed
	os.remove(src)
	return True


def place_new(src, dst):
	"""Move the file SRC to DST, which the caller saw free: False when another writer's file is there now (SRC stays). Without hard
	links it is one rename, which cannot tell that. A second name of SRC that cannot be removed is left to the caller's folder."""
	if is_windows():
		return move_exclusive(src, dst, atomic=True)
	try:
		os.link(src, dst)
	except FileExistsError:
		return False
	except (OSError, AttributeError, NotImplementedError):
		if os.path.lexists(dst):
			return False
		replace_atomic(src, dst)
		return True
	try:
		os.remove(src)
	except OSError:
		pass
	return True


# ---- programs and per-user folders ----

PACKAGE_BIN_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")	# where package managers put programs a GUI or cron PATH often lacks


def find_program(name, folders=("$PATH",)):
	"""Path of the executable NAME in the first of FOLDERS that has it, else None.

	"$PATH" stands for the PATH search, "$PACKAGES" for PACKAGE_BIN_DIRS (nothing on Windows); any other entry is a folder ("~" is
	expanded), where Windows also tries the EXE_SUFFIXES.
	"""
	for folder in folders:
		if folder == "$PATH":
			found = [name]
		elif folder == "$PACKAGES":
			found = [] if is_windows() else [d + "/" + name for d in PACKAGE_BIN_DIRS]
		else:
			path = os.path.join(os.path.expanduser(folder), name)
			found = [path + s for s in EXE_SUFFIXES] + [path] if is_windows() else [path]
		hit = next(filter(None, map(shutil.which, found)), None)
		if hit:
			return hit
	return None


def safe_mtime(path):
	"""Modification time of PATH, 0.0 when it does not exist (a file that vanished between a listing and a sort)."""
	try:
		return os.path.getmtime(path)
	except OSError:
		return 0.0


def user_data_dir():
	"""Per-user data folder of the XDG rule: $XDG_DATA_HOME, else ~/.local/share (tools that follow it do so on every OS)."""
	return os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")


def app_cache_folders():
	"""[label, folder] of large per-user folders of desktop tools that only this OS has (macOS; none elsewhere)."""
	if PLATFORM != "darwin":
		return []
	return [["Homebrew cache", "~/Library/Caches/Homebrew"], ["Docker Desktop raw data", "~/Library/Containers/com.docker.docker/Data"]]


def load_average():
	"""1-minute load average, or None when the OS has none (Windows)."""
	try:
		return os.getloadavg()[0]
	except (AttributeError, OSError):
		return None


def mac_files():
	"""The calls of macOS for smk/base/decmpfs.py, on open files. Each raises OSError when the system refuses it."""
	import ctypes
	import struct
	import types
	lib = ctypes.CDLL(None, use_errno=True)
	size_t, position, no_options = ctypes.c_size_t, ctypes.c_uint32, ctypes.c_ulong(0)

	def check(rc):
		"""RC of a call, OSError when it is negative."""
		if rc < 0:
			raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
		return rc

	def wanted(flags=0):
		return struct.pack("<HH5I", 5, 0, 0x1600 | flags, 0, 0, 0, 0)	# created, changed and read, each to the nanosecond

	def times(fd):
		data = ctypes.create_string_buffer(52)
		check(lib.fgetattrlist(fd, wanted(), data, size_t(52), no_options))
		return data.raw[4:]

	def finish(fd, stamps):
		"""Mark the file as compressed (UF_COMPRESSED) and set its times, in one call."""
		check(lib.fsetattrlist(fd, wanted(0x40000), stamps + struct.pack("<I", 0x20), size_t(52), no_options))
		if not os.fstat(fd).st_flags & 0x20:
			raise OSError(errno.ENOTSUP, "the volume does not compress")

	def read(fd, name, at=0, length=4096):
		"""LENGTH bytes of the extended attribute NAME from AT on (an offset only in the resource fork); None when there is none."""
		data = ctypes.create_string_buffer(length)
		got = lib.fgetxattr(fd, name, data, size_t(length), position(at), 0x20)	# XATTR_SHOWCOMPRESSION
		return None if got < 0 and ctypes.get_errno() == 93 else data.raw[:check(got)]	# ENOATTR

	def store(fd, name, value, at=0):
		"""Write VALUE into the attribute NAME from AT on; from 0 on only when there is none yet, else FileExistsError."""
		check(lib.fsetxattr(fd, name, value, size_t(len(value)), position(at), 0x20 if at else 0x22))	# XATTR_CREATE

	def remove(fd, name):
		if lib.fremovexattr(fd, name, 0x20) and ctypes.get_errno() != 93:
			check(-1)

	def may_share(fd):
		"""True when APFS marks the file as possibly sharing blocks with another file."""
		data = ctypes.create_string_buffer(32)  # length, returned attribute masks, extended flags
		wanted = struct.pack("<HH5I", 5, 0, 0x80000000, 0, 0, 0, 0x200)  # ATTR_CMN_RETURNED_ATTRS, ATTR_CMNEXT_EXT_FLAGS
		check(lib.fgetattrlist(fd, wanted, data, size_t(len(data)), ctypes.c_ulong(0x20)))  # FSOPT_ATTR_CMN_EXTENDED
		length, *_, returned, flags = struct.unpack("<6IQ", data)
		if length != len(data) or not returned & 0x200:
			raise OSError(errno.ENOTSUP, "no APFS extended file flags")
		return bool(flags & 0x1)  # EF_MAY_SHARE_BLOCKS

	def apfs(fd):
		"""True when the open file lies on a volume with APFS."""
		data = ctypes.create_string_buffer(4096)	# struct statfs, f_fstypename at 72
		check((getattr(lib, "fstatfs$INODE64", None) or lib.fstatfs)(fd, data))
		return data.raw[72:77] == b"apfs\0"

	lib.setiopolicy_np(2, 0, 1)	# what this process reads keeps its time of the last read
	import fcntl
	return types.SimpleNamespace(times=times, finish=finish, read=read, store=store, remove=remove, may_share=may_share, apfs=apfs,
	                             sync=lambda fd: fcntl.fcntl(fd, 85))	# F_BARRIERFSYNC: nothing done later reaches the disk before this


def _mac_memory_level():
	"""kern.memorystatus_level read from the kernel, or None: then the program `sysctl` answers."""
	lib = _mac_calls()
	if lib is None:
		return None
	import ctypes
	value, size = ctypes.c_int32(-1), ctypes.c_size_t(4)
	if lib.sysctlbyname(b"kern.memorystatus_level", ctypes.byref(value), ctypes.byref(size), None, 0) or size.value != 4:
		return None
	return float(value.value) if 0 <= value.value <= 100 else None


def memory_percent():
	"""The free memory in percent as the system itself judges it, or None."""
	try:
		if PLATFORM == "darwin":
			level = _mac_memory_level()
			if level is not None:
				return level
			return float(subprocess.run(["/usr/sbin/sysctl", "-n", "kern.memorystatus_level"], capture_output=True, text=True, timeout=20).stdout)
		with open("/proc/meminfo") as f:
			rows = dict((line.split(":")[0], int(line.split()[1])) for line in f if len(line.split()) > 1)
		return 100.0 * rows["MemAvailable"] / rows["MemTotal"]
	except (OSError, ValueError, KeyError, subprocess.SubprocessError):
		return None


def memory_total():
	"""The memory of this computer in GB, or None."""
	try:
		return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30
	except (OSError, ValueError, AttributeError):
		return None


def ssl_context():
	"""Verifying SSL context: the default one when the Python build has CA certificates loaded, else the first existing bundle in
	CA_BUNDLES (the same list urlopen_https uses). Verification is never disabled."""
	import ssl
	ctx = ssl.create_default_context()
	if ctx.cert_store_stats().get("x509_ca", 0) > 0:
		return ctx
	for path in CA_BUNDLES:
		alt = _ca_context(ssl, path)
		if alt is not None:
			return alt
	return ctx


# ---- search paths of a fresh session ----

def login_path():
	"""PATH of a login shell, or "" (a dashboard started by a service has a short PATH)."""
	shell = os.environ.get("SHELL") or "/bin/sh"
	if os.path.basename(shell) not in ("sh", "bash", "zsh", "dash", "ksh"):
		shell = "/bin/sh"
	try:
		out = subprocess.run([shell, "-l", "-c", 'printf "\\n__SMK_PATH__%s\\n" "$PATH"'], stdin=subprocess.DEVNULL,
		                     capture_output=True, timeout=10, start_new_session=True).stdout.decode("utf-8", "replace")
	except (OSError, subprocess.SubprocessError):
		return ""
	return next((line[len("__SMK_PATH__"):] for line in out.splitlines() if line.startswith("__SMK_PATH__")), "")


def winget_path():
	"""The winget link folder and the PATH of a new Windows session (registry)."""
	parts = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links")]
	try:
		import winreg
		for root, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
		                  (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
			with winreg.OpenKey(root, key) as handle:
				parts.append(os.path.expandvars(winreg.QueryValueEx(handle, "Path")[0]))
	except (ImportError, OSError):
		pass
	return os.pathsep.join(parts)


# ---- keep awake ----

_WIN_AWAKE = ("import ctypes,time\n"
              "set_state = ctypes.windll.kernel32.SetThreadExecutionState\n"
              "if not set_state(0x80000003): raise ctypes.WinError()\n"
              "try:\n    time.sleep(%d)  # " + KEEPAWAKE_MARKER + "\n"
              "finally:\n    set_state(0x80000000)\n")
_MAC_AWAKE = ("import ctypes,ctypes.util,time\n"
              "io=ctypes.CDLL(ctypes.util.find_library('IOKit'));cf=ctypes.CDLL(ctypes.util.find_library('CoreFoundation'))\n"
              "cf.CFStringCreateWithCString.restype=ctypes.c_void_p\n"
              "cf.CFStringCreateWithCString.argtypes=[ctypes.c_void_p,ctypes.c_char_p,ctypes.c_uint32]\n"
              "mk=lambda t:cf.CFStringCreateWithCString(None,t,0x08000100)\n"
              "io.IOPMAssertionCreateWithName.argtypes=[ctypes.c_void_p,ctypes.c_uint32,ctypes.c_void_p,ctypes.c_void_p]\n"
              "i=ctypes.c_uint32()\n"
              "io.IOPMAssertionCreateWithName(mk(b'NoIdleSleepAssertion'),255,mk(b'session-master keep-awake'),ctypes.byref(i))\n"
              "time.sleep(%d)  # " + KEEPAWAKE_MARKER)


def keepawake_argv(seconds):
	"""Command that keeps the machine awake for SECONDS (macOS caffeinate, Linux systemd-inhibit, Windows a Python child), or None
	when this OS has no tool (then keep-awake is a no-op)."""
	if is_windows():
		return [sys.executable, "-I", "-c", _WIN_AWAKE % seconds]
	if shutil.which("caffeinate"):
		return ["caffeinate", "-dimsu", "-t", str(seconds)]
	if shutil.which("systemd-inhibit"):
		return ["systemd-inhibit", "--what=idle:sleep", "--who=session-master", "--why=agents working",
		        sys.executable, "-I", "-c", "import time;time.sleep(%d)  # %s" % (seconds, KEEPAWAKE_MARKER)]
	return None


def system_awake_argv(seconds):
	"""Command of the system's own program that blocks sleep for SECONDS (caffeinate, systemd-inhibit, Python on Windows), None without one."""
	if PLATFORM == "darwin":
		program, rest = "caffeinate", ["-dimsu", "-t", str(seconds)]
	elif is_windows():
		return keepawake_argv(seconds)
	else:
		program, rest = "systemd-inhibit", ["--what=idle:sleep", "--who=keep-awake", "--why=long run", "sleep", str(seconds)]
	path = shutil.which(program)
	return [path] + rest if path else None


def end_group(pid):
	"""End the process PID that this kit started detached, with its own process group where the system has them."""
	if is_windows():
		terminate(pid)
	else:
		os.killpg(int(pid), signal.SIGTERM)


def keepawake_python_argv(seconds):
	"""Keep-awake as a Python child with no external program (macOS IOKit assertion, Windows SetThreadExecutionState), or None."""
	if PLATFORM == "darwin":
		return [sys.executable, "-c", _MAC_AWAKE % seconds]
	if PLATFORM == "win32":
		return [sys.executable, "-c", _WIN_AWAKE % seconds]
	return None


def is_keepawake_cmd(cmd):
	"""True when the command line CMD belongs to a keep-awake process of the kit."""
	return any(k in cmd for k in KEEPAWAKE_NAMES)


def pid_running(pid):
	"""True when process PID is running (Windows: exit-code query through the Win32 API, never a signal)."""
	if not pid:
		return False
	if PLATFORM == "win32":
		import ctypes
		k = ctypes.windll.kernel32
		h = _win_open(k, pid)
		if not h:
			return False
		code = ctypes.c_ulong()
		runs = bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and _win_runs(k, h, code.value)
		k.CloseHandle(h)
		return runs
	try:
		os.kill(pid, 0)
		return True
	except OSError:
		return False


def stop_process(pid):
	"""Stop process PID (SIGTERM; Windows terminates it); OSError is ignored."""
	try:
		os.kill(int(pid), signal.SIGTERM)
	except OSError:
		pass


def stop_process_wait(pid, grace=5.0, *, still_owned, group=False):
	"""Check ownership before each signal. Only a detached group leader can authorize a group stop."""
	def send(force):
		"""Return False without sending anything if the target cannot be verified."""
		try:
			if type(pid) is not int or pid <= 1 or pid == os.getpid() or not still_owned(pid):
				return False
			sig = getattr(signal, "SIGKILL", signal.SIGTERM) if force else signal.SIGTERM
			if group and is_windows():
				subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], timeout=grace + 1,
				               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
			elif group:
				if os.getpgid(pid) != pid:
					return False
				os.killpg(pid, sig)
			else:
				os.kill(pid, sig)
			return True
		except (OSError, subprocess.SubprocessError):
			return False

	for force, wait in ((False, grace), (True, 1.0)):
		if not send(force):
			return False
		end = time.monotonic() + wait
		while True:
			if pid_alive(pid) is False or pid_zombie(pid) is True:	# an unreaped zombie has exited too
				return True
			if time.monotonic() >= end:
				break
			time.sleep(0.05)
	return False


# ---- the end of processes that are no children ----

def _ends_kqueue(pids, seconds):
	"""macOS: see _first_ends."""
	import select
	queue, gone, watched = select.kqueue(), [], 0
	try:
		for pid in pids:
			try:
				queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD | select.KQ_EV_ONESHOT, select.KQ_NOTE_EXIT)], 0, 0)
				watched += 1
			except ProcessLookupError:	# gone, or a zombie
				gone.append(pid)
			except OSError:
				pass
		if gone or not watched:
			return gone or None
		return [event.ident for event in queue.control(None, watched, seconds)]
	finally:
		queue.close()


def _ends_pidfd(pids, seconds):
	"""Linux 5.3 and later: see _first_ends."""
	import select
	found, gone, poll = {}, [], select.poll()
	try:
		for pid in pids:
			try:
				fd = os.pidfd_open(pid)
			except ProcessLookupError:
				gone.append(pid)
			except OSError:
				pass
			else:
				if len(found) == 64:	# enough open descriptors: of the others only an end up to now counts
					try:
						ended = select.poll()
						ended.register(fd, select.POLLIN)
						gone += [pid] if ended.poll(0) else []
					finally:
						os.close(fd)
					continue
				found[fd] = pid
				poll.register(fd, select.POLLIN)
		if gone or not found:
			return gone or None
		return [found[fd] for fd, _event in poll.poll(max(1, int(seconds * 1000)))]
	finally:
		for fd in found:
			os.close(fd)


def _ends_windows(pids, seconds):
	"""Windows: see _first_ends. It waits in slices, so that Ctrl-C and stop requests come through."""
	import ctypes
	k = ctypes.WinDLL("kernel32", use_last_error=True)
	k.OpenProcess.restype = ctypes.c_void_p
	found, gone, end = [], [], time.monotonic() + seconds
	try:
		for pid in pids:
			handle = k.OpenProcess(0x100000, False, pid)	# SYNCHRONIZE
			if handle and len(found) == 64:	# MAXIMUM_WAIT_OBJECTS: of the others only an end up to now counts
				if k.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0:
					gone.append(pid)
				k.CloseHandle(ctypes.c_void_p(handle))
			elif handle:
				found.append((pid, handle))
			elif ctypes.get_last_error() == 87:	# no such process
				gone.append(pid)
		if gone or not found:
			return gone or None
		handles = (ctypes.c_void_p * len(found))(*[handle for _pid, handle in found])
		while True:
			left = max(0.0, end - time.monotonic())
			answer = k.WaitForMultipleObjects(len(found), handles, False, int(min(left, 0.5) * 1000)) & 0xFFFFFFFF
			if answer < len(found):
				return [found[answer][0]]
			if answer != 258:	# neither an end nor WAIT_TIMEOUT
				time.sleep(left)
				return []
			if not left:
				return []
	finally:
		for _pid, handle in found:
			k.CloseHandle(ctypes.c_void_p(handle))


def _first_ends(pids, seconds):
	"""Wait at most SECONDS for the first end among PIDS -> the ended ones, [] after the time; None = the system cannot tell, not waited."""
	try:
		if is_windows():
			return _ends_windows(pids, seconds)
		if PLATFORM == "darwin":
			return _ends_kqueue(pids, seconds)
		return _ends_pidfd(pids, seconds) if has_proc() else None
	except (OSError, AttributeError, ImportError):	# no descriptor left, or a system without the call
		return None


class EndWatch:
	"""The pause of a loop that looks after processes which are no children of this one: it ends early when one of them ends.
	That is a wake-up and nothing more. The loop checks as after every pause (a number can belong to another process by now), and each
	number wakes it once: a process that stays listed after its end is looked at in the ordinary time."""
	REAPED = 0.2	# so long the ended process may still wait for its parent before the loop goes on

	def __init__(self):
		self._woke = set()

	def wait(self, pids, seconds):
		"""Sleep SECONDS, or until one of PIDS ends: then True."""
		pids = [p for p in dict.fromkeys(pids) if type(p) is int and 1 < p < 1 << 31 and p not in self._woke]
		ended = _first_ends(pids, seconds) if pids and seconds > 0 else None
		if ended is None:
			time.sleep(max(0, seconds))
		if not ended:
			return False
		self._woke.update(ended)
		end = time.monotonic() + min(self.REAPED, seconds)
		while any(pid_alive(p) for p in ended) and time.monotonic() < end:
			time.sleep(0.01)
		return True


def tree_changes(folder, skip=()):
	"""A watch that tells whether the system reported a change below FOLDER (smk/base/tree_changes.py), outside of the folders with a
	name of SKIP; None = this system has no such reports, or none for this folder."""
	try:
		from smk.base import tree_changes as reports
		kind = reports.FSEvents if PLATFORM == "darwin" else reports.Inotify if has_proc() else None
		return kind(os.path.realpath(folder), frozenset(skip)) if kind else None
	except (OSError, AttributeError, ImportError):
		return None


# ---- host numbers ----

def host_uptime():
	"""Host uptime as {"status", "value_seconds", "source"} (Linux /proc/uptime, Windows GetTickCount64, else unavailable)."""
	if PLATFORM.startswith("linux"):
		try:
			with open("/proc/uptime", encoding="ascii") as f:
				return {"status": "observed", "value_seconds": float(f.read().split()[0]), "source": "os:/proc/uptime"}
		except (OSError, ValueError, IndexError):
			pass
	elif is_windows():
		try:
			import ctypes
			ticks = ctypes.windll.kernel32.GetTickCount64
			ticks.restype = ctypes.c_uint64
			return {"status": "observed", "value_seconds": float(ticks() / 1000.0), "source": "Windows GetTickCount64"}
		except Exception:
			pass
	return {"status": "unavailable", "value_seconds": None, "source": "host uptime API unavailable"}


def process_uptime(pid):
	"""Uptime of process PID as {"status", "value_seconds", "source"} (Linux /proc only, else unavailable)."""
	try:
		pid = int(pid)
		if pid <= 0:
			return {"status": "unavailable", "value_seconds": None, "source": "process ID unavailable"}
		if PLATFORM.startswith("linux"):
			with open("/proc/uptime", encoding="ascii") as f:
				host_up = float(f.read().split()[0])
			with open("/proc/%d/stat" % pid, encoding="ascii") as f:
				stat = f.read()
			fields = stat[stat.rfind(")") + 2:].split()
			start_ticks = int(fields[19])
			return {"status": "observed", "value_seconds": max(0.0, host_up - start_ticks / float(os.sysconf("SC_CLK_TCK"))), "source": "os:/proc/<pid>/stat"}
	except (OSError, ValueError, IndexError):
		pass
	return {"status": "unavailable", "value_seconds": None, "source": "process start time unavailable"}


def process_sample(pid):
	"""(CPU percent since start, resident bytes) on Linux or macOS, or None when unavailable."""
	if not pid or os.name != "posix":
		return None
	try:
		pid = int(pid)
		if pid <= 0:
			return None
		if PLATFORM == "darwin":
			out = subprocess.run(["ps", "-p", str(pid), "-o", "time=,etime=,rss="], capture_output=True,
			                     text=True, check=True, timeout=2, env=dict(os.environ, LC_ALL="C")).stdout
			cpu_time, elapsed_time, rss = out.split()
			whole, _, fraction = cpu_time.partition(".")
			cpu_seconds = etime_seconds(whole) + float("0." + fraction)
			elapsed = etime_seconds(elapsed_time)
			return (cpu_seconds / elapsed * 100.0 if elapsed > 0 else 0.0), int(rss) * 1024
		if PLATFORM.startswith("linux"):
			with open("/proc/uptime", encoding="ascii") as f:
				host_up = float(f.read().split()[0])
			with open("/proc/%d/stat" % pid, encoding="ascii") as f:
				stat = f.read()
			fields = stat[stat.rfind(")") + 2:].split()
			tick = float(os.sysconf("SC_CLK_TCK"))
			elapsed = host_up - int(fields[19]) / tick
			cpu = (int(fields[11]) + int(fields[12])) / tick / elapsed * 100.0 if elapsed > 0 else 0.0
			with open("/proc/%d/statm" % pid, encoding="ascii") as f:
				rss = int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
			return cpu, rss
	except (OSError, ValueError, IndexError, TypeError, OverflowError, subprocess.SubprocessError):
		pass
	return None
