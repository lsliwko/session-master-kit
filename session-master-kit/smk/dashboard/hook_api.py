"""Hooks in the SMK server: `POST /api/v3/hook` (the call of `hook.sh` / `hook.cmd` / hook_client.py; the answer is stdout then
stderr, split by the header X-SMK-Out-Bytes). The hook code runs in the hook process (smk/hooks/served.py),
one forked child per call; Windows runs the hook script as a child process. A repeated request id gets the first answer."""
import json
import os
import socket
import subprocess
import sys
import threading
import time

from smk.base import platform_compat as PC
from smk.dashboard import shared
from smk.session import hook_calls, server_client

CALL_TIMEOUT = 4.5	# seconds one hook may run in the server: below the client budget of 5 s
_KEEP = 300	# seconds a result stays for a retry of the same request id
_CONF = "server.curl"	# curl config of the hook launchers: url + key header (owner-only file)
_LOCK = threading.Lock()
_SEND = threading.Lock()
_Z = {"proc": None, "ctrl": None, "sig": None}
_RESULTS = {}	# request id -> (time, result dict) or threading.Event while it runs


def conf_paths():
	"""The curl config files to write: the state folder's, and the kit's default when the server has the project's own state folder."""
	paths = [os.path.join(shared.M.STATE, _CONF)]
	try:
		from smk.project import folders
		if os.path.realpath(folders.state_dir(shared.M.PROJECT, shared.M.CONFIG, use_environment=False)) == os.path.realpath(shared.M.STATE):
			paths.append(os.path.join(shared.KIT_DIR, ".state", _CONF))
	except Exception:
		pass
	return paths


def publish(port):
	"""Write the curl config of the launchers (owner-only): the server pid (a killed server leaves the file; the launcher checks the
	pid first), the hook URL of PORT and the key header."""
	key = server_client.ensure_key(shared.M.STATE)
	text = '# pid %d\nurl = "http://127.0.0.1:%d/api/v3/hook"\nheader = "%s: %s"\n' % (os.getpid(), port, server_client.KEY_HEADER, key)
	for path in conf_paths():
		try:
			os.makedirs(os.path.dirname(path), exist_ok=True)
			tmp = "%s.%d.tmp" % (path, os.getpid())
			fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
			with os.fdopen(fd, "w", encoding="ascii") as f:
				f.write(text)
			PC.replace_atomic(tmp, path)
		except OSError as ex:
			hook_calls.log(shared.M.STATE, "publish", "%s: %s" % (path, ex))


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
	from smk.session import home
	for path in home.config_paths():
		try:
			sig.append(os.stat(path).st_mtime_ns)
		except OSError:
			sig.append(None)
	return tuple(sig)


def _zygote():
	"""The control socket of a running hook process; a dead one, or one older than the configuration, is replaced."""
	sig = _config_sig()
	proc = _Z["proc"]
	if proc is not None and proc.poll() is None and _Z["sig"] == sig:
		return _Z["ctrl"]
	stop()
	mine, theirs = socket.socketpair()
	log = open(os.path.join(shared.M.STATE, "hook-server.log"), "ab")
	try:
		proc = subprocess.Popen([sys.executable, "-I", os.path.join(shared.KIT_DIR, "master.py"), "hook-server", str(theirs.fileno())],
		                        pass_fds=(theirs.fileno(),), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
		                        cwd=shared.M.PROJECT, env=dict(os.environ, SESSION_MASTER_PROJECT_DIR=shared.M.PROJECT, SESSION_MASTER_DIR=shared.M.STATE,
		                                 **{server_client.CHILD_ENV: "1"}))
	finally:
		theirs.close()
		log.close()
	_Z.update(proc=proc, ctrl=mine, sig=sig)
	return mine


def stop():
	"""Stop the hook process."""
	ctrl, proc = _Z["ctrl"], _Z["proc"]
	_Z.update(proc=None, ctrl=None)
	if ctrl is not None:
		ctrl.close()	# the hook process ends at EOF
	if proc is not None:
		try:
			proc.wait(2)
		except subprocess.TimeoutExpired:
			proc.kill()


def _forked(req, again=True):
	"""One call in a forked child of the hook process: (rc, out bytes, err bytes)."""
	with _LOCK:
		ctrl = _zygote()
	mine, theirs = socket.socketpair()
	try:
		try:
			with _SEND:
				socket.send_fds(ctrl, [b"h"], [theirs.fileno()])
			theirs.close()
			mine.settimeout(CALL_TIMEOUT)
			pid = (hook_calls.recv_msg(mine) or {}).get("pid")
			hook_calls.send_msg(mine, req)
		except (BrokenPipeError, ConnectionResetError):	# rare under load: the child never got the request, so the hook did not run
			if not again:
				raise
			hook_calls.log(shared.M.STATE, "retry", "%s: the hook child did not take the request; one new child" % req["name"])
			return _forked(req, again=False)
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
		theirs.close()	# already closed after a good send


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


def run(name, stdin, env, cwd, caller, rid):
	"""Run hook NAME once per request id RID; result {rc, out, err (bytes), ms, repeated}."""
	with _LOCK:
		_prune()
		hit = _RESULTS.get(rid)
		if hit is None:
			_RESULTS[rid] = threading.Event()
	if isinstance(hit, threading.Event):	# the first try still runs: wait for its answer
		hit.wait(CALL_TIMEOUT + 0.5)
		hit = _RESULTS.get(rid)
	if isinstance(hit, tuple):
		return dict(hit[1], repeated=True)
	if hit is not None:
		raise TimeoutError("the first call of request %s did not finish" % rid)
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
	name, rid = h.get("X-SMK-Hook") or "", h.get("X-SMK-Id") or ""
	if name not in hook_calls.HOOKS or not (8 <= len(rid) <= 64 and all(c.isalnum() or c in "-_" for c in rid)):
		handler._send_json(400, {"ok": False, "error": "bad hook call: X-SMK-Hook and X-SMK-Id are required"})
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
	if 0 <= env_bytes < len(body):
		stdin, env = hook_calls.split_body(body[:len(body) - env_bytes - 1] + hook_calls.SEPARATOR + body[len(body) - env_bytes:].replace(b"\r\n", b"\n"))
	else:
		stdin, env = hook_calls.split_body(body)
	from urllib.parse import unquote
	cwd = unquote(h.get("X-SMK-Cwd") or "") or env.get("PWD") or env.get("CD") or ""	# hook.sh sends no folder header: PWD of its env
	try:
		caller = int(h.get("X-SMK-Pid") or 0)
	except ValueError:
		caller = 0
	try:
		import hashlib	# a reused id with another input (a shell without $RANDOM, a reused pid) is another call
		res = run(name, stdin, env or dict(os.environ), cwd, caller, rid + "." + hashlib.blake2b(stdin, digest_size=8).hexdigest())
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
	try:
		res = run(req["hook"], req["stdin"].encode("latin-1"), req.get("env") or dict(os.environ), req.get("cwd") or "",
		          int(req.get("caller") or 0), req["id"])
	except BaseException as ex:
		return 200, {"rc": 2, "out": "", "err": "hook %s: %s" % (req.get("hook"), ex)}
	return 200, {"rc": 0, "hook_rc": res["rc"], "out": res["out"].decode("utf-8", "replace")[-2000:], "err": res["err"].decode("utf-8", "replace")[-2000:]}
