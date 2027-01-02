"""Hooks in the SMK server: `POST /api/v3/hook` (the call of `hook.sh` / `hook.cmd` / hook_client.py; the answer is stdout then
stderr, split by the header X-SMK-Out-Bytes). The hook code runs in a hook process (smk/hooks/served.py),
one forked child per call. Callers whose environments differ in a variable that the hook code reads while it is imported (such as the
selected project) get different hook processes; one that resolved a project folder before its link was changed ends. Windows runs the
hook script as a child process. A repeated request id gets the first answer."""
import json
import os
import select
import socket
import subprocess
import sys
import threading
import time

from smk.base import platform_compat as PC
from smk.dashboard import shared
from smk.project import registry
from smk.session import home, hook_calls, server_client

CALL_TIMEOUT = 4.5	# seconds one hook may run in the server: below the client budget of 5 s
HAND_OVER = 1.0	# seconds the server keeps its copy of a child's socket without a sign of the child
_KEEP = 300	# seconds a result stays for a retry of the same request id
_CONF = "server.curl"	# curl config of the hook launchers: url + key header (owner-only file)
_MAX_PROCESSES = 6	# hook processes kept; the one unused for longest ends first
_LOCK = threading.Lock()
_Z = []	# the hook processes, last used last: {"proc", "ctrl", "sig", "read": environment variables read at import -> value, "names": _NAMES at its start,
	# "folders": project folders as configured -> resolved at import}
_NAMES = set()	# every variable that a hook process has read at import
_RESULTS = {}	# (request id, project of the caller) -> (time, result dict) or threading.Event while it runs


def conf_paths():
	"""The curl config files to write: the state folder's, and the kit's default when the server has the project's own state folder."""
	paths = [os.path.join(shared.M.STATE, _CONF)]
	try:
		from smk.project import folders
		if os.path.realpath(folders.state_dir(shared.M.PROJECT, shared.M.CONFIG, use_environment=False)) == os.path.realpath(shared.M.STATE):
			paths.append(os.path.join(home.KIT_STATE, _CONF))
	except Exception:
		pass
	return paths


def publish(port):
	"""Write the curl config of the launchers (owner-only): the server pid (a killed server leaves the file; the launcher checks the
	pid first), the hook URL of PORT and the key header."""
	key = server_client.ensure_key(shared.M.STATE)
	text = '# pid %d\nurl = "http://127.0.0.1:%d/api/v3/hook"\nnoproxy = "*"\nheader = "%s: %s"\n' % (os.getpid(), port, server_client.KEY_HEADER, key)
	for path in conf_paths():
		try:
			PC.state_files().write_file(path, text, fsync=False, mode=0o600)	# its temp name is one that the maintenance removes
		except OSError as ex:
			hook_calls.log(shared.M.STATE, "publish", "%s: %s" % (path, ex))


def stale():
	"""True when a curl config of the launchers is missing or names a process that is gone."""
	for path in conf_paths():
		try:
			with open(path, encoding="ascii") as f:
				pid = int(f.readline().split()[2])
		except (OSError, ValueError, IndexError):
			return True
		if not PC.pid_running(pid):
			return True
	return False


def unpublish(port):
	"""Remove the curl configs that still name PORT."""
	for path in conf_paths():
		try:
			with open(path, encoding="ascii") as f:
				if ":%d/" % port in f.read():
					os.remove(path)
		except OSError:
			pass


def _config_sig():
	"""Times of the configuration files: a change starts a new hook process (it read the configuration at its start)."""
	sig = []
	for path in home.config_paths():
		try:
			sig.append(os.stat(path).st_mtime_ns)
		except OSError:
			sig.append(None)
	return tuple(sig)


def _fits(read, env):
	"""True when a hook process that read the variables READ at import can serve a caller with the environment ENV."""
	return all(env.get(name) == value for name, value in read.items())


def _zygote(env):
	"""The hook process for a caller with the environment ENV (under _LOCK); dead ones and those older than the configuration end.
	A new one gets the server's environment with the caller's values of _NAMES."""
	sig = _config_sig()
	for z in [z for z in _Z if z["proc"].poll() is not None or z["sig"] != sig]:
		_end(z)
	z = next((z for z in _Z if _fits(z["read"], env)), None)
	if z is not None and registry.moved(z["folders"]):
		_end(z)
		z = None
	if z is not None:
		_Z.remove(z)
		_Z.append(z)
		return z
	if len(_Z) >= _MAX_PROCESSES:
		_end(_Z[0])
	read = {name: env.get(name) for name in _NAMES}
	own = {k: v for k, v in os.environ.items() if k not in read}
	own.update({k: v for k, v in read.items() if v is not None}, SESSION_MASTER_PROJECT_DIR=shared.M.PROJECT,
	           SESSION_MASTER_DIR=shared.M.STATE, **{server_client.CHILD_ENV: "1"})
	own["TZ"] = "UTC0"	# macOS: started with a zone file, every forked child reads it again at each local time call (each child sets its caller's zone)
	mine, theirs = socket.socketpair()
	log = open(os.path.join(shared.M.STATE, "hook-server.log"), "ab")
	try:
		proc = subprocess.Popen([sys.executable, "-I", os.path.join(shared.KIT_DIR, "master.py"), "hook-server", str(theirs.fileno())],
		                        pass_fds=(theirs.fileno(),), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
		                        cwd=shared.M.PROJECT, env=own)
	finally:
		theirs.close()
		log.close()
	z = {"proc": proc, "ctrl": mine, "sig": sig, "read": read, "names": set(read), "folders": {}}
	_Z.append(z)
	return z


def _end(z):
	"""Stop the hook process Z; calls it has taken still finish."""
	_Z.remove(z)
	z["ctrl"].close()	# the hook process ends at EOF
	try:
		z["proc"].wait(2)
	except subprocess.TimeoutExpired:
		z["proc"].kill()


def stop():
	"""Stop the hook processes."""
	with _LOCK:
		for z in list(_Z):
			_end(z)


def _hand_over(mine, theirs, proc, end):
	"""Close the server's copy THEIRS of the child's socket: once it has arrived (MINE is readable: the hook process
	says so before it forks the child), the hook process PROC has ended, or after HAND_OVER seconds, never after END
	(time.monotonic), which the child's first message has to meet too. A child lost later ends the read at once. Not at once: macOS can shut down the receiving side
	of a socket that its sender closes while it is on the way."""
	ready = select.poll()
	ready.register(mine, select.POLLIN)
	close = min(time.monotonic() + HAND_OVER, end)
	while not ready.poll(50) and proc.poll() is None and time.monotonic() < close:
		pass
	theirs.close()
	mine.settimeout(max(end - time.monotonic(), 0.001))	# what is left of the call's time
	if mine.recv(1, socket.MSG_PEEK) == b"+":
		mine.recv(1)	# that sign of the hook process; the child's messages follow


def _forked(req, again=True, end=None):
	"""One call in a forked child of a hook process: (rc, out bytes, err bytes). From the first send to the greeting of the child that takes
	the request at most CALL_TIMEOUT pass (END), with all new tries: the caller has given up by then and runs the hook itself."""
	mine, theirs = socket.socketpair()
	try:
		try:
			with _LOCK:	# sent under the lock: another call cannot end this hook process in between
				z = _zygote(req["env"])
				socket.send_fds(z["ctrl"], [b"a"], [theirs.fileno()])	# "a": say when the socket has arrived
			end = end or time.monotonic() + CALL_TIMEOUT
			_hand_over(mine, theirs, z["proc"], end)
			child = hook_calls.recv_msg(mine)
			if child is None:
				raise ConnectionResetError("no hook child")
			pid, read, folders = child["pid"], child["read"], child["folders"]
			with _LOCK:	# other calls choose their hook process by these
				z["read"], z["folders"] = read, folders
				_NAMES.update(read)
			if registry.moved(folders):	# since this process started; the next choice ends it
				if not again:
					raise OSError("a project folder is being changed")
				return _forked(req, again=False, end=end)
			if not _fits(read, req["env"]):	# never run with another caller's values
				if set(read) <= z["names"]:
					raise OSError("no hook process for this environment")
				return _forked(req, again, end)	# this process started before all variables were known
			mine.settimeout(CALL_TIMEOUT)	# for the request and the answer
			hook_calls.send_msg(mine, req)
		except (BrokenPipeError, ConnectionResetError):	# rare under load: the child never got the request, so the hook did not run
			if not again:
				raise
			hook_calls.log(shared.M.STATE, "retry", "%s: the hook child did not take the request; one new child" % req["name"])
			return _forked(req, again=False, end=end)
		try:
			res = hook_calls.recv_msg(mine)
		except TimeoutError:
			if pid:
				try:
					PC.kill_process(pid)	# the stuck child (this path is POSIX only)
				except OSError:
					pass
			raise
		if res is None:
			raise OSError("the hook child ended without an answer")
		return int(res["rc"]), res["out"].encode("latin-1"), res["err"].encode("latin-1")
	finally:
		mine.close()
		theirs.close()	# already closed after a good hand-over


def _spawned(req):
	"""One call as a child process (Windows): (rc, out bytes, err bytes)."""
	script, fixed = hook_calls.HOOKS[req["name"]]
	path = os.path.join(shared.KIT_DIR, script)
	caller = req.get("caller")
	if isinstance(caller, int) and caller > 1:	# as in the POSIX child: the session walk starts at the caller's process
		cmd = [sys.executable, "-I", "-c", "import os, runpy, sys; c = int(sys.argv[1]); os.getppid = lambda: c; sys.argv = sys.argv[2:];"
		       " runpy.run_path(sys.argv[0], run_name='__main__')", str(caller), path, *fixed]
	else:
		cmd = [sys.executable, "-I", path, *fixed]
	r = subprocess.run(cmd, input=req["stdin"].encode("latin-1"),
	                   capture_output=True, env=req["env"], cwd=req["cwd"], timeout=CALL_TIMEOUT)
	return r.returncode, r.stdout, r.stderr


def _call_id(rid, stdin):
	"""The id of one call: a reused id with another input (a shell without $RANDOM, a reused pid) is another call."""
	import hashlib
	return rid + "." + hashlib.blake2b(stdin, digest_size=8).hexdigest()


def run(name, stdin, env, cwd, caller, rid):
	"""Run hook NAME once per request id RID and project of ENV; result {rc, out, err (bytes), ms, repeated}."""
	rid = (rid, env.get("SESSION_MASTER_PROJECT_ID"))
	with _LOCK:
		_prune()
		hit = _RESULTS.get(rid)
		if hit is None:
			_RESULTS[rid] = mine = threading.Event()
	if isinstance(hit, threading.Event):	# the first try still runs: wait for its answer
		first = hit
		first.wait(CALL_TIMEOUT + 0.5)
		if getattr(first, "error", None) is not None:
			raise first.error	# the first try failed: waiting callers get that, they do not run it each
		hit = _RESULTS.get(rid)
	if isinstance(hit, tuple):
		return dict(hit[1], repeated=True)
	if hit is not None:
		raise TimeoutError("the first call of request %s did not finish" % rid[0])
	t0 = time.perf_counter()
	env = dict(env, SESSION_MASTER_PROJECT_DIR=shared.M.PROJECT, SESSION_MASTER_DIR=shared.M.STATE, **{server_client.CHILD_ENV: "1"})
	req = {"name": name, "stdin": stdin.decode("latin-1"), "env": env, "cwd": cwd if os.path.isdir(cwd or "") else shared.M.PROJECT,
	       "caller": caller}
	try:
		rc, out, err = (_spawned if PC.is_windows() else _forked)(req)
	except BaseException as ex:
		with _LOCK:
			event = _RESULTS.pop(rid, None)
		if isinstance(event, threading.Event):
			event.error = ex
			event.set()
		hook_calls.log(shared.M.STATE, "timeout" if isinstance(ex, (TimeoutError, subprocess.TimeoutExpired)) else "server-run", "%s: %s" % (name, ex))
		raise
	ms = (time.perf_counter() - t0) * 1000
	res = {"rc": rc, "out": out, "err": err, "ms": ms}
	with _LOCK:
		event = _RESULTS.get(rid)
		_RESULTS[rid] = (time.time(), res)
	if isinstance(event, threading.Event):
		event.set()
	return dict(res, repeated=False)


def _prune():
	"""Drop results older than _KEEP (under _LOCK)."""
	limit = time.time() - _KEEP
	for rid in [r for r, v in _RESULTS.items() if isinstance(v, tuple) and v[0] < limit]:
		del _RESULTS[rid]


def handle(handler, method, path):
	"""Answer the hook paths of API v3 (the key is checked by the caller)."""
	if method != "POST" or path != "/api/v3/hook":
		handler._send_json(404, {"ok": False, "error": "not found"})
		return
	t0 = time.perf_counter()
	h = handler.headers
	name, rid = h.get(hook_calls.NAME_HEADER) or "", h.get("X-SMK-Id") or ""
	if name not in hook_calls.HOOKS or not (8 <= len(rid) <= 64 and all(c.isalnum() or c in "-_" for c in rid)):
		handler._send_json(400, {"ok": False, "error": "bad hook call: %s and X-SMK-Id are required" % hook_calls.NAME_HEADER})
		return
	try:
		size = int(h.get("Content-Length") or 0)
		body = handler.rfile.read(size) if 0 <= size <= (64 << 20) else None
	except (ValueError, OSError):
		body = None
	if body is None:
		handler._send_json(400, {"ok": False, "error": "bad request body"})
		return
	try:
		env_bytes = int(h.get("X-SMK-Env-Bytes") or -1)	# hook.cmd: stdin, "&", then the env lines of `set` (no 0x1e in cmd)
	except ValueError:
		env_bytes = -1
	try:
		if 0 <= env_bytes < len(body):
			stdin, env = body[:len(body) - env_bytes - 1], hook_calls.split_set(body[len(body) - env_bytes:])
		else:
			stdin, env = hook_calls.split_body(body)
	except (ValueError, LookupError):	# undecodable
		stdin, env = b"", {}
	from urllib.parse import unquote
	cwd = unquote(h.get("X-SMK-Cwd") or "") or env.get("PWD") or env.get("CD") or ""	# hook.sh sends no folder header: PWD of its env
	if not env:	# never the server's own environment: the launcher falls back to hook_client.py, where a guard checks the call itself
		handler._send_json(400, {"ok": False, "error": "bad hook call: no environment, or one that can be read in two ways"})
		return
	try:
		caller = int(h.get("X-SMK-Pid") or 0)
	except ValueError:
		caller = 0
	try:
		res = run(name, stdin, env, cwd, caller, _call_id(rid, stdin))
	except BaseException as ex:
		handler._send_json(503, {"ok": False, "error": "hook %s failed in the server: %s" % (name, ex)})
		return
	part = h.get("X-SMK-Part") or ""	# hook.cmd cannot split bytes: "out" or "err" answers one part (a repeat of the same call)
	_raw(handler, 200, res["out"] if part == "out" else res["err"] if part == "err" else res["out"] + res["err"], {"X-SMK-Rc": str(res["rc"]), "X-SMK-Out-Bytes": str(len(res["out"])),
	                                "X-SMK-Err-Bytes": str(len(res["err"])), "X-SMK-Id": rid,
	                                "X-SMK-Ms": "%.1f" % res["ms"], "X-SMK-Total-Ms": "%.1f" % ((time.perf_counter() - t0) * 1000),
	                                "X-SMK-Repeated": "1" if res["repeated"] else "0"})


def _raw(handler, code, body, headers=None):
	"""Send BODY bytes as the answer."""
	handler.send_response(code)
	handler.send_header("Content-Type", "application/octet-stream")
	handler.send_header("Content-Length", str(len(body)))
	for k, v in (headers or {}).items():
		handler.send_header(k, v)
	handler.end_headers()
	handler.wfile.write(body)


def run_waiting(req):
	"""A hook call of the waiting folder (written by hook_client.py while the server was down): (http code, result dict)."""
	if not req.get("env"):
		return 200, {"rc": 2, "out": "", "err": "hook %s: the waiting call has no environment" % req.get("hook")}
	try:
		stdin = req["stdin"].encode("latin-1")
		res = run(req["hook"], stdin, req["env"], req.get("cwd") or "", int(req.get("caller") or 0), _call_id(req["id"], stdin))
	except BaseException as ex:
		return 200, {"rc": 2, "out": "", "err": "hook %s: %s" % (req.get("hook"), ex)}
	return 200, {"rc": 0, "hook_rc": res["rc"], "out": res["out"].decode("utf-8", "replace")[-2000:], "err": res["err"].decode("utf-8", "replace")[-2000:]}
