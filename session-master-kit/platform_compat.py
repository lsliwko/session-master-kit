"""Operating-system differences of the kit (macOS, Linux, Windows) in ONE module. Python 3 stdlib only.

Every OS-specific branch and every OS-specific call (file locks, process table, process liveness, detached spawn, process-tree kill,
keep-awake, host uptime, shell quoting, console encodings) lives here; the rest of the kit calls these functions and never tests the
platform itself. Tests monkeypatch the module-level PLATFORM ("win32", "linux", "darwin").

Load it from a kit script without a package: `importlib.util.spec_from_file_location("smk_platform_compat", <kit dir>/platform_compat.py)`
and register the module as sys.modules["smk_platform_compat"] so every caller shares one PLATFORM.
"""
import builtins
import json
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

PLATFORM = sys.platform  # tests monkeypatch this ("win32", "linux", "darwin")

KEEPAWAKE_MARKER = "master-keep-awake"
KEEPAWAKE_NAMES = ("caffeinate", "systemd-inhibit", KEEPAWAKE_MARKER)	# command-line fragments of the kit's keep-awake processes

_WIN_NEW_GROUP = 0x00000200		# CREATE_NEW_PROCESS_GROUP
_WIN_DETACHED = 0x00000008		# DETACHED_PROCESS
_WIN_NO_WINDOW = 0x08000000		# CREATE_NO_WINDOW


def platform_name():
	"""The platform name in force (sys.platform, or the value a test set): "win32", "linux", "darwin"."""
	return PLATFORM


def is_windows():
	"""True on Windows."""
	return PLATFORM.startswith("win")


def has_proc():
	"""True when /proc is available (Linux)."""
	return PLATFORM.startswith("linux") and os.path.isdir("/proc/self")


# ---- text files ----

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
	"""Exclusive lock on the open file F (blocks). Windows: one byte at offset 0 via msvcrt.locking, polled (TIMEOUT seconds, then
	False). Returns True when the lock is held."""
	if is_windows():
		import msvcrt
		n = 0
		t0 = time.time()
		while True:
			try:
				f.seek(0)
				msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
				return True
			except OSError:
				if timeout is not None and time.time() - t0 >= timeout:
					return False
				time.sleep(backoff(n, 0.02, 0.25))
				n += 1
	import fcntl
	fcntl.flock(f, fcntl.LOCK_EX)
	return True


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


def lock_best_effort(f):
	"""Exclusive lock on F that never raises (an unsupported platform or a failing lock call leaves F unlocked)."""
	try:
		lock_ex(f)
	except (ImportError, OSError):
		pass


def append_locked(path):
	"""Open PATH for appending text (UTF-8) under an exclusive lock and return (file, guard); close both with close_locked().
	Windows locks are mandatory: the lock is taken on a sidecar `.lock` file so readers can still open PATH."""
	guard = None
	if is_windows():
		guard = builtins.open(path + ".lock", "a+b")
		lock_ex(guard)
		f = builtins.open(path, "a", encoding="utf-8")
		return f, guard
	f = builtins.open(path, "a", encoding="utf-8")
	lock_ex(f)
	return f, guard


def close_locked(f, guard):
	"""Close the pair returned by append_locked (releases the lock)."""
	f.close()
	if guard is not None:
		guard.close()


# ---- process table ----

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
	"""`ps lstart` is rendered in the observer's TZ and locale; a fixed UTC/C environment makes it comparable across processes."""
	env = dict(os.environ)
	lc_all = env.pop("LC_ALL", None)	# LC_ALL would override LC_TIME; keep its character set for the command column
	if lc_all:
		env["LC_CTYPE"] = lc_all
	env.update({"TZ": "UTC0", "LC_TIME": "C"})
	return env


def _rows_ps(pid=None):
	"""macOS (and Linux without /proc): rows from `ps`. Row = {pid, ppid, cmd, start (ps lstart text, UTC), age (seconds)}."""
	args = ["ps", "-o", "pid=,ppid=,etime=,lstart=,command=", "-p", str(pid)] if pid else ["ps", "-axo", "pid=,ppid=,etime=,lstart=,command="]
	try:
		out = subprocess.run(args, capture_output=True, **text_kwargs(), timeout=15, env=_ps_env()).stdout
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


def list_processes():
	"""All processes: list of {pid, ppid, cmd, start, age} (Linux /proc, macOS `ps`, Windows one PowerShell call)."""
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


def process_row(pid):
	"""The process-table row of PID read now (None when it does not exist)."""
	if is_windows():
		return next((r for r in _rows_win() if r["pid"] == pid), None)
	if has_proc():
		return _row_proc(pid)
	rows = _rows_ps(pid)
	return rows[0] if rows else None


def pid_alive(pid):
	"""Existence of PID: True = a process answered, False = it does not exist, None = cannot tell. NEVER os.kill(pid, 0) on Windows
	(it terminates the process): there the process table decides (None when the table does not show this process itself)."""
	try:
		pid = int(pid)
	except (TypeError, ValueError):
		return None
	if is_windows():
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


def strip_trailing_sep(p):
	"""Path text without trailing separators (both / and \\)."""
	return (p or "").rstrip("/\\")


def path_under(path, root):
	"""True when PATH equals ROOT or lies below it (plain text compare; separators of either kind)."""
	a, b = path or "", strip_trailing_sep(root)
	return a == root or a.startswith(b + os.sep) or a.startswith(b + "/")


def strip_root(text, root):
	"""TEXT without the "ROOT/" prefix of every path in it (Windows: also "ROOT\\"), so paths below ROOT read relative."""
	text = text.replace(root + "/", "")
	return text.replace(root + "\\", "") if is_windows() else text


def regex_flags():
	"""re flags for matching executable names and paths: case-insensitive on Windows."""
	return re.IGNORECASE if is_windows() else 0


# ---- spawn / kill ----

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


def kill_tree(proc):
	"""Kill the Popen PROC started with group_kwargs() and everything it started (Windows: taskkill /T, POSIX: its process group)."""
	try:
		if is_windows():
			subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
		else:
			os.killpg(proc.pid, signal.SIGKILL)
	except Exception:
		pass
	try:
		proc.kill()
	except Exception:
		pass


_SPAWN_DETACHED = ("import subprocess,sys\n"
                   "kw={'creationflags':0x00000008|0x00000200|0x08000000} if sys.platform.startswith('win') else {'start_new_session':True}\n"
                   "log=open(sys.argv[1],'a')\n"
                   "p=subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,close_fds=True,**kw)\n"
                   "print(p.pid)\n")


def spawn_detached(argv, log):
	"""Start ARGV fully DETACHED from this session: a short-lived middle process starts it in a new session (Windows: detached
	process group) and exits at once, so its parent is init (POSIX) / gone (Windows) and it outlives the session that queued it.
	Output -> LOG (appended). Returns the pid."""
	os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
	r = subprocess.run([sys.executable, "-I", "-c", _SPAWN_DETACHED, log] + list(argv), stdin=subprocess.DEVNULL,
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
	return int(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])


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


def run_shell_capture(cmd, timeout=5, cwd=None):
	"""Run the user-configured command CMD through the platform shell (list = no shell) in CWD, stdout/stderr captured as text."""
	if isinstance(cmd, list):
		args, shell = cmd, False
	elif is_windows():
		args, shell = str(cmd), True
	else:
		args, shell = ["sh", "-c", str(cmd)], False
	return subprocess.run(args, capture_output=True, timeout=timeout, shell=shell, cwd=cwd, stdin=subprocess.DEVNULL, **text_kwargs())


def exec_replace(argv):
	"""Replace this process with argv[0] ARGV. Windows: os.execv does not quote argv and detaches from the console, so the new
	process starts as a child and this one exits."""
	if is_windows():
		subprocess.Popen(argv)
		os._exit(0)
	os.execv(sys.executable, argv)


def quote_arg(text):
	"""Quote TEXT as one shell argument for the platform shell (POSIX quoting; cmd.exe quoting on Windows)."""
	return subprocess.list2cmdline([text]) if os.name == "nt" else shlex.quote(text)


def split_command(spec):
	"""Split the command line SPEC into an argv list (Windows: backslashes kept)."""
	return shlex.split(str(spec), posix=os.name != "nt")


# ---- https ----

CA_BUNDLES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")	# macOS/BSD, Debian, RHEL


def urlopen_https(url, timeout=60, opener=None):
	"""urllib.request.urlopen(URL) that verifies certificates: first with the default SSL context, then with each system CA bundle in
	CA_BUNDLES that exists (Python builds without installed CA certificates fail the default context). Verification is never disabled.
	OPENER(url, timeout, context) is a test hook (default urlopen). Non-https URLs go straight to urlopen. Raises OSError naming the
	fix when every option fails certificate verification."""
	import ssl
	import urllib.error
	import urllib.request

	def call(ctx):
		"""One urlopen attempt with the SSL context CTX."""
		if opener is not None:
			return opener(url, timeout, ctx)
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

def mode_bits(st):
	"""Permission bits of a stat result (0 on Windows, where they carry no meaning)."""
	return 0 if os.name == "nt" else st.st_mode & 0o777


def apply_mode(path, mode):
	"""chmod PATH to MODE (not on Windows)."""
	if mode and os.name != "nt":
		os.chmod(path, mode)


# ---- text subprocess, priority, atomic replace, load, ssl ----

O_BINARY = getattr(os, "O_BINARY", 0)	# os.open flag: binary mode on Windows, 0 elsewhere


def text_kwargs():
	"""subprocess.run/Popen kwargs for text-mode output decoded as UTF-8 (Windows would use the ANSI code page); undecodable bytes are replaced."""
	return {"encoding": "utf-8", "errors": "replace"}


def lower_priority():
	"""Lower the scheduling priority of this process where the OS has os.nice; no-op elsewhere. Returns True when applied."""
	if not hasattr(os, "nice"):
		return False
	try:
		os.nice(19)
		return True
	except OSError:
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


def move_exclusive(src, dst):
	"""Move the file SRC to DST unless DST exists; True = moved, False = DST exists (SRC stays). Other errors raise OSError.

	A hard link makes the move atomic. Where the file system has no hard links, DST is created exclusively and filled with the bytes of SRC.
	"""
	try:
		os.link(src, dst)
	except FileExistsError:
		return False
	except (OSError, AttributeError, NotImplementedError):
		with builtins.open(src, "rb") as f:
			data = f.read()
		try:
			fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY | O_BINARY)
		except FileExistsError:
			return False
		try:
			os.write(fd, data)
		finally:
			os.close(fd)
	os.remove(src)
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


# ---- keep awake ----

_WIN_AWAKE = ("import ctypes,time;ctypes.windll.kernel32.SetThreadExecutionState(0x80000000|0x1|0x2);time.sleep(%d)  # " + KEEPAWAKE_MARKER)
_MAC_AWAKE = ("import ctypes,ctypes.util,time\n"
              "io=ctypes.CDLL(ctypes.util.find_library('IOKit'));cf=ctypes.CDLL(ctypes.util.find_library('CoreFoundation'))\n"
              "cf.CFStringCreateWithCString.restype=ctypes.c_void_p\n"
              "cf.CFStringCreateWithCString.argtypes=[ctypes.c_void_p,ctypes.c_char_p,ctypes.c_uint32]\n"
              "mk=lambda t:cf.CFStringCreateWithCString(None,t,0x08000100)\n"
              "io.IOPMAssertionCreateWithName.argtypes=[ctypes.c_void_p,ctypes.c_uint32,ctypes.c_void_p,ctypes.c_void_p]\n"
              "i=ctypes.c_uint32()\n"
              "io.IOPMAssertionCreateWithName(mk(b'NoIdleSleepAssertion'),255,mk(b'session-master keep-awake'),ctypes.byref(i))\n"
              "time.sleep(%d)")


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
		k.OpenProcess.restype = ctypes.c_void_p
		h = k.OpenProcess(0x1000, False, int(pid))	# PROCESS_QUERY_LIMITED_INFORMATION
		if not h:
			return False
		code = ctypes.c_ulong()
		ok = k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
		k.CloseHandle(ctypes.c_void_p(h))
		return bool(ok) and code.value == 259	# STILL_ACTIVE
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
	"""(cpu percent since start, resident bytes) of process PID on Linux (/proc), else None."""
	if not pid or os.name != "posix":
		return None
	try:
		if int(pid) <= 0:
			return None
		if PLATFORM.startswith("linux"):
			with open("/proc/uptime", encoding="ascii") as f:
				host_up = float(f.read().split()[0])
			with open("/proc/%d/stat" % int(pid), encoding="ascii") as f:
				stat = f.read()
			fields = stat[stat.rfind(")") + 2:].split()
			tick = float(os.sysconf("SC_CLK_TCK"))
			elapsed = host_up - int(fields[19]) / tick
			cpu = (int(fields[11]) + int(fields[12])) / tick / elapsed * 100.0 if elapsed > 0 else 0.0
			with open("/proc/%d/statm" % int(pid), encoding="ascii") as f:
				rss = int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
			return cpu, rss
	except (OSError, ValueError, IndexError):
		pass
	return None
