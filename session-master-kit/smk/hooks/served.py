"""The hook process of the SMK server (the table of hook names: smk/session/hook_calls.py). On POSIX that process imports the
hook code once and forks one child per call (a few ms instead of a Python start); the child takes the caller's environment,
folder, stdin and parent pid, runs the hook and sends back its exit code and output. Modules keep what they read from the
environment while they are imported, so the process records those variables; a call with other values goes to another hook process.
Windows has no fork: the server runs the hook script as a child process instead."""
import io
import os
import signal
import socket
import sys
import time

from smk.session.hook_calls import GUARDS, HOOKS, NAME_HEADER, QUEUED, SAFETY, join_body, log, recv_msg, send_msg	# noqa: F401 (names of the hook clients)

# Imported once; every child starts with these modules and all they pull in, with the values they read at import (_READ).
_PRELOAD = ("before_tool", "agent", "stop", "prompt", "after_tool", "session_start", "events", "write_gate", "agent_brief",
            "main_context", "context_cap", "reread_guard", "codex_patch", "statusline")
_READ = {}	# environment variables read during the preload -> value then (None: not set)
_FOLDERS = {}	# project folders as configured -> resolved folder during the preload


class _Recording(type(os.environ)):
	"""Class of os.environ during the preload: notes every variable that is looked up."""

	def __getitem__(self, name):
		"""The value of NAME, as without the recording."""
		_READ.setdefault(name, None)
		_READ[name] = value = super().__getitem__(name)
		return value


def run_here(kit, name, stdin_bytes, args=()):
	"""Run hook NAME in this process with STDIN_BYTES as its input; return (exit code, stdout bytes, stderr bytes)."""
	from smk.base import suspension
	if suspension.active() and name not in GUARDS and name != "session-hook":
		return 0, b"", b""
	script, fixed = HOOKS[name]
	out, err = io.BytesIO(), io.BytesIO()
	saved = sys.stdin, sys.stdout, sys.stderr, sys.argv
	wrappers = (io.TextIOWrapper(out, encoding="utf-8", errors="replace", write_through=True),
	            io.TextIOWrapper(err, encoding="utf-8", errors="replace", write_through=True))
	sys.stdin = io.TextIOWrapper(io.BytesIO(stdin_bytes), encoding="utf-8", errors="replace")
	sys.stdout, sys.stderr = wrappers
	sys.argv = [os.path.join(kit, script), *fixed, *args]
	try:
		main = sys.modules.get("__main__")
		if script == "master.py" and hasattr(main, "_run_hook"):
			rc = main._run_hook(fixed[0])
		else:
			import runpy
			runpy.run_path(sys.argv[0], run_name="__main__")
			rc = 0
	except SystemExit as ex:
		rc = ex.code if isinstance(ex.code, int) else (0 if ex.code is None else 1)
		if not isinstance(ex.code, (int, type(None))):
			sys.stderr.write(str(ex.code) + "\n")
	except BaseException:	# the error is logged; a safety check that could not run refuses the call, every other hook lets it go on
		from smk.hooks import entry
		rc = entry.fail_open("served." + name)
		if name in SAFETY:
			rc = 2
			sys.stderr.write("BLOCKED: the safety check '%s' failed to run. Try again; if it stays, report it to the master.\n" % name)
	finally:
		for stream in wrappers:
			try:
				stream.flush()
				stream.detach()	# a collected wrapper would close the buffer before its bytes are read
			except Exception:
				pass
		sys.stdin, sys.stdout, sys.stderr, sys.argv = saved
	return int(rc or 0), out.getvalue(), err.getvalue()


# ---- the hook process (POSIX) ----

def _child(conn, kit):
	"""In the forked child: one hook call on CONN, then exit."""
	if hasattr(signal, "SIGCHLD"):
		signal.signal(signal.SIGCHLD, signal.SIG_DFL)	# the hook waits for its own children
	try:
		send_msg(conn, {"pid": os.getpid(), "read": _READ, "folders": _FOLDERS})
		req = recv_msg(conn)
		if req is None:	# the caller has other values of the variables in _READ, or a project folder moved: another hook process takes the call
			return
		t0 = time.perf_counter()
		os.environ.clear()
		os.environ.update(req["env"])
		time.tzset()	# the caller's time zone, also in time.tzname and time.timezone
		try:
			os.chdir(req["cwd"])
		except (OSError, TypeError):
			pass
		caller = req.get("caller")
		if isinstance(caller, int) and caller > 1:
			os.getppid = lambda: caller	# the session walk starts where a hook process of the caller would start
		rc, out, err = run_here(kit, req["name"], req["stdin"].encode("latin-1"), req.get("args") or ())
		send_msg(conn, {"rc": rc, "out": out.decode("latin-1"), "err": err.decode("latin-1"), "ms": (time.perf_counter() - t0) * 1000})
	except BaseException:	# the server answers 503 and the client falls back; the reason goes to hook-server.log
		import traceback
		try:
			traceback.print_exc(file=sys.__stderr__)
			sys.__stderr__.flush()
		except Exception:
			pass
	finally:
		os._exit(0)


def zygote(kit, fd):
	"""Main loop of the hook process: import the hook code, then fork one child per connection received on the socket FD."""
	from importlib import import_module
	plain, os.environ.__class__ = os.environ.__class__, _Recording
	for mod in _PRELOAD:
		try:
			import_module("smk.hooks." + mod)
		except Exception:
			pass
	os.environ.__class__ = plain
	projects = getattr(sys.modules.get("smk.session.home"), "PROJECTS", None)
	_FOLDERS.update(projects.configured if projects else {})
	ctrl = socket.socket(fileno=fd)
	from smk.base import suspension
	ctrl.settimeout(1)
	signal.signal(signal.SIGCHLD, signal.SIG_IGN)	# children are reaped by the system
	while True:
		if suspension.active():
			return 0
		try:	# a stream socket: calls sent at once can arrive in one read, so take up to 64 sockets (one per byte "h")
			data, fds, _, _ = socket.recv_fds(ctrl, 64, 64)
		except (InterruptedError, TimeoutError):
			if suspension.active():
				return 0
			continue
		except OSError:
			return 0
		if not data:
			return 0	# the server closed its end
		conns = [socket.socket(fileno=fd) for fd in fds]
		for i, conn in enumerate(conns):
			if data[:1] == b"a":
				try:
					conn.send(b"+")	# the socket has arrived: the server drops its copy
				except OSError:
					pass	# the server gave up on this call
			if os.fork() == 0:
				ctrl.close()
				for other in conns[:i] + conns[i + 1:]:
					other.close()
				_child(conn, kit)
			conn.close()
