"""API v3 of the SMK server: the one writer of master.py commands (`POST /api/v3/run`), `GET /api/v3/ping`, the key check,
the server record and the waiting folder (smk/session/server_client.py is the client side)."""
import json
import os
import subprocess
import sys
import threading
from threading import Event
import time

from smk.providers.files import sqlite_ro_uri
from smk.base import platform_compat
from smk.dashboard import shared
from smk.session import server_client

RUN_TIMEOUT = 600	# seconds one forwarded command may take
_OUT_CAP = 4 << 20	# bytes of stdout/stderr kept per command
_WRITER = threading.Lock()	# one forwarded command at a time: two masters never write at once
_READY = threading.Event()	# set once the waiting folder is taken in: new requests run after the waiting ones
SWEEP_SECONDS = 60	# how often a running server looks for commands and hook calls in the waiting folder
_STOP = threading.Event()	# set when the server stops
# the hooks that only record; a replay of the others marks notices as given, so they wait for the next server start
SWEPT = ("agent-hook", "event-hook")
_STATE = {"port": None, "server_id": None, "started": None, "waiting_done": 0, "waiting_failed": 0, "intake": False}
REPUBLISH_SECONDS = 10	# how often the running server checks its record and hook config
_RECORD = threading.Lock()	# no record is written while or after the server stops


def _read_fd(fd, sink):
	"""Read the raw descriptor FD to EOF into SINK (a daemon thread never blocks in a buffered reader at interpreter exit)."""
	try:
		while True:	# to EOF: a child with a full pipe would wait until the timeout
			chunk = os.read(fd, 65536)
			if not chunk:
				break
			sink.extend(chunk[:max(0, _OUT_CAP + 1 - len(sink))])	# one byte over the limit tells that it was cut
	except OSError:
		pass


def _run_child(argv, cwd, env, timeout=RUN_TIMEOUT):
	"""Run master.py ARGV in CWD with ENV; return (exit code, stdout text, stderr text)."""
	master = os.path.join(shared.KIT_DIR, "master.py")
	p = subprocess.Popen([sys.executable, "-I", master, *argv], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
	                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	out, err = bytearray(), bytearray()
	readers = [threading.Thread(target=_read_fd, args=(pipe.fileno(), sink), daemon=True) for pipe, sink in ((p.stdout, out), (p.stderr, err))]
	for t in readers:
		t.start()
	try:
		rc = p.wait(timeout=timeout)
	except subprocess.TimeoutExpired:
		shared.PC.kill_tree(p)
		rc = p.wait(timeout=10)
		err.extend(b"\nSMK server: the command ran longer than %d s and was stopped\n" % timeout)
	for t in readers:
		t.join(5)
	for pipe in (p.stdout, p.stderr):
		pipe.close()
	for sink in (out, err):
		if len(sink) > _OUT_CAP:
			del sink[_OUT_CAP:]
			err.extend(b"\nSMK server: output cut at %d bytes\n" % _OUT_CAP)
	return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _child_env(client_env):
	"""The environment of a forwarded command: the client's own (identity included), marked as the server's child."""
	env = {str(k): str(v) for k, v in (client_env or {}).items() if isinstance(k, str) and isinstance(v, str)}
	env.update({"SESSION_MASTER_PROJECT_DIR": shared.M.PROJECT, "SESSION_MASTER_DIR": shared.M.STATE, server_client.CHILD_ENV: "1",
	            "MASTER_NO_CAFFEINE": env.get("MASTER_NO_CAFFEINE", "1"), "PYTHONIOENCODING": "utf-8"})
	return env


def saved_in_ledger(rid):
	"""True when an event of request RID is in the active ledger file (written first) or in the ledger database."""
	from smk.ledger import append
	return append.request_saved(rid)


def _foreign(req):
	"""The project that the request REQ was made in when it is not the one served here (two installations share the state folder)."""
	env = req.get("env")
	root = env.get("SESSION_MASTER_PROJECT_DIR") if isinstance(env, dict) else None
	if isinstance(root, str) and root and platform_compat.folder_key(root) != platform_compat.folder_key(shared.M.PROJECT):
		return root
	return None


def run_request(req, waiting=False):
	"""Run one request {id, argv, cwd, env} under the writer lock; a request whose id is already saved is not run again.
	New requests (WAITING false) wait until the waiting folder is taken in."""
	if not waiting and not _READY.wait(RUN_TIMEOUT):
		return 503, {"ok": False, "error": "the server is still taking in the waiting folder"}
	rid, argv = req.get("id"), req.get("argv")
	if not (isinstance(rid, str) and server_client.REQUEST_ID.fullmatch(rid) and isinstance(argv, list) and argv
	        and all(isinstance(a, str) for a in argv)):
		return 400, {"ok": False, "error": "bad request: id and argv are required"}
	if _foreign(req):
		return 409, {"ok": False, "error": "request of another project (%s); not run here" % _foreign(req)}
	cwd = req.get("cwd") if isinstance(req.get("cwd"), str) and os.path.isdir(req["cwd"]) else shared.M.PROJECT
	with _WRITER:
		done = server_client.read_result(shared.M.STATE, rid)
		if done:
			return 200, dict(done, ok=True, repeated=True)
		if saved_in_ledger(rid):
			res = {"rc": 0, "out": "", "err": "SMK server: request %s was saved earlier; not run again\n" % rid}
			return 200, dict(res, ok=True, repeated=True)
		from smk.base import suspension
		if suspension.active():
			return 503, {"ok": False, "error": suspension.ERROR}
		env = _child_env(req.get("env"))
		env[server_client.REQUEST_ENV] = rid
		env["SMK_REQUEST_WAITING"] = "1" if waiting else ""	# smk.ledger.seen
		t0 = time.monotonic()
		rc, out, err = _run_child(argv, cwd, env)
		res = {"rc": rc, "out": out, "err": err, "ms": int((time.monotonic() - t0) * 1000)}
		server_client.write_result(shared.M.STATE, rid, res)
	return 200, dict(res, ok=True)


def drain_waiting(repaired=False):
	"""Run the requests of the waiting folder in name order (written while the server was down); called before the writer
	takes new requests. Each result goes to waiting/done/NAME.json; the waiting file is removed after that. REPAIRED: the
	server runs and has repaired its record; as in a running server, commands and only the SWEPT hooks are run."""
	ready = _READY	# a later start has its own: a late end of this intake does not open it
	folder = server_client.waiting_dir(shared.M.STATE)
	try:
		names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
	except OSError:
		names = []
	try:
		if repaired:
			_sweep_hooks(folder, commands=True, when="after the server record was repaired")
		else:
			_take_in(folder, names)
	finally:
		ready.set()
	return len(names)


def take_in_waiting(repaired=False):
	"""Take in the waiting folder at the start, then once a minute commands and the SWEPT hooks that a running server did not answer."""
	from smk.base import suspension
	if not suspension.ready():
		return
	drain_waiting(repaired)
	while not _STOP.wait(SWEEP_SECONDS):
		try:
			_sweep_hooks(server_client.waiting_dir(shared.M.STATE), commands=True)
		except Exception as ex:	# the next minute tries again
			print("SMK server: waiting requests not taken in: %s" % ex, file=sys.stderr)


def _sweep_hooks(folder, commands=False, when="while the server was running"):
	"""Run the waiting SWEPT calls of FOLDER one at a time; with COMMANDS also the waiting master.py commands."""
	try:
		names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
	except OSError:
		return
	for name in names:
		path = os.path.join(folder, name)
		if os.path.exists(os.path.join(folder, "done", name)):
			_take_in(folder, [name])	# only removes it
			continue
		try:
			with open(path, encoding="utf-8") as f:
				req = json.load(f)
		except (OSError, ValueError):
			continue
		if isinstance(req, dict) and (req.get("hook") in SWEPT or commands and not req.get("hook")):
			_take_in(folder, [name], when)


def _take_in(folder, names, when="when the server started"):
	"""Run the waiting requests NAMES of FOLDER; the failed ones are reported in one inbox post."""
	from smk.base import suspension
	failed = []
	for name in names:
		with open(folder + ".lock", "a+") as lock:	# one take-in at a time, also beside another server: no request runs twice
			platform_compat.lock_ex(lock)
			if suspension.active():
				break
			path, done = os.path.join(folder, name), os.path.join(folder, "done", name)
			if not os.path.exists(path):
				continue
			if os.path.exists(done):
				os.remove(path)
				continue
			try:
				with open(path, encoding="utf-8") as f:
					req = json.load(f)
				if not isinstance(req, dict):
					raise ValueError("not an object")
			except (OSError, ValueError) as ex:
				req, res = None, {"rc": 2, "out": "", "err": "unreadable waiting request: %s\n" % ex}
			if req is not None and _foreign(req):
				res = {"rc": 2, "out": "", "err": "request of another project (%s); not run here\n" % _foreign(req)}
				req = dict(req, env=None, stdin=None)	# kept in the done folder for its owner
			elif req is not None and req.get("hook"):	# a hook call of hook_client.py while the server was down
				from smk.dashboard import hook_api
				code, res = hook_api.run_waiting(req)
				req = dict(req, env=None, stdin=None)	# no environment or tool input in the done folder
			elif req is not None:
				code, res = run_request(req, waiting=True)
				if code != 200:
					res = {"rc": 2, "out": "", "err": res.get("error", "") + "\n"}
			shared.PC.state_files().write_file(os.path.join(folder, "done", name), json.dumps(dict(res, request=req)) + "\n")
			_STATE["waiting_done" if not res.get("rc") else "waiting_failed"] += 1
			if res.get("rc"):
				argv = " ".join(map(str, (req or {}).get("argv") or [])) if isinstance((req or {}).get("argv"), list) else ""
				argv = argv or ("hook %s" % req["hook"] if (req or {}).get("hook") else "")
				last = (str(res.get("err") or "").strip().splitlines() or [""])[-1]
				failed.append("master.py %s -> exit %s: %s" % (argv[:200] or "(unreadable)", res.get("rc"), last[:200]))
			try:
				os.remove(path)
			except OSError:
				pass
	if failed:
		_post_failures(folder, failed, when)


def _post_failures(folder, failed, when):
	"""One inbox post for the waiting writes in FAILED that did not succeed; WHEN says when they ran."""
	text = "SMK server: %d waiting write%s failed %s:\n%s%s\nResults: %s" % (
		len(failed), "" if len(failed) == 1 else "s", when, "\n".join("- " + f for f in failed[:10]),
		"\n- ... %d more" % (len(failed) - 10) if len(failed) > 10 else "", os.path.join(folder, "done"))
	try:
		shared.M.post("smk-server", text, quiet=True)
	except Exception as ex:	# the results stay in the done folder; the post is a notice only
		print("SMK server: inbox post of the failed waiting writes failed: %s" % ex, file=sys.stderr)


def _same_folder(a, b):
	"""True when the paths A and B are one folder."""
	return shared.PC.path_key(os.path.realpath(a)) == shared.PC.path_key(os.path.realpath(b))


def _holder():
	"""The record this server must not write now (without a record: one naming the owner of the state folder), else None.

	Who may write the server record of a state folder. The owner is the project in the folder's owner file; a project that is gone owns
	nothing.
	- A record whose server runs and answers is taken only by a server of the owner from a server of another project. Two servers of one
	  project: the one that holds the record keeps it.
	- Any other record (missing, its process gone, not answering, or naming the port of this server) is written by a server of the owner,
	  or by any server while nobody owns the folder.
	A server that may not write asks again every REPUBLISH_SECONDS, so it takes the record as soon as the rule allows it."""
	from smk.project import folders
	owner = folders.state_owner(shared.M.STATE)
	if owner and folders._project_gone(owner):
		owner = None
	mine = bool(owner) and _same_folder(owner, shared.M.PROJECT)
	rec = server_client.read_record(shared.M.STATE)
	if rec and rec.get("pid") == os.getpid():
		return None
	if (rec and isinstance(rec.get("project"), str) and rec["port"] != _STATE["port"] and shared.PC.pid_running(rec.get("pid"))
	    and server_client.ping(shared.M.STATE, rec["project"], attempts=3)):
		return None if mine and not _same_folder(rec["project"], owner) else rec
	return None if mine or not owner else {"project": owner}


def _write_record():
	"""Write the record of this server."""
	server_client.write_record(shared.M.STATE, {"pid": os.getpid(), "port": _STATE["port"], "server_id": _STATE["server_id"],
	                                            "project": shared.M.PROJECT, "kit_version": shared.M.kit_version(), "started": int(_STATE["started"])})


def republish():
	"""Write the record and the hook config again where they are missing or name a server that is gone, as far as `_holder` allows.
	-> the record of another project (then nothing is written), else None."""
	from smk.dashboard import hook_api
	with _RECORD:
		if _STOP.is_set():
			return None
		held = _holder()
		if held:	# another running server of this project is no other project
			return None if _same_folder(str(held.get("project")), shared.M.PROJECT) else held
		rec = server_client.read_record(shared.M.STATE)
		write = not rec or rec.get("pid") != os.getpid()
		if not write and not hook_api.stale():
			return None
		ready, drain = _READY.is_set(), False
		try:
			if write:
				_READY.clear()	# new requests run after the waiting ones
				_write_record()
			drain = True
			hook_api.publish(_STATE["port"])	# a config that still names another live server is replaced too
		finally:
			if drain:	# what was queued meanwhile is taken in now, not at the next start
				target = drain_waiting if _STATE["intake"] else take_in_waiting
				_STATE["intake"] = True
				threading.Thread(target=target, args=(True,), name="smk-waiting", daemon=True).start()
			elif ready:
				_READY.set()
	return None


def _keep_published():
	"""Check the record and the hook config until the server stops."""
	from smk.base import suspension
	while not _STOP.wait(REPUBLISH_SECONDS) and not suspension.active():
		try:
			republish()
		except Exception as ex:	# the next round tries again
			print("SMK server: record not published: %s" % ex, file=sys.stderr, flush=True)


def started(port, server_id):
	"""Publish the server record and key once the server listens on PORT, then take in the waiting folder. Where `_holder` does not
	allow the record, nothing is published or taken in."""
	_STATE.update(port=port, server_id=server_id, started=time.time(), intake=False)
	server_client.ensure_key(shared.M.STATE)
	_STOP.clear()
	global _READY
	_READY = Event()	# new requests wait for this start's intake
	held = _holder()
	if held:
		print("SMK server: the server record of %s is left to %s%s; running without the server record"
		      % (shared.M.STATE, held["project"], " (port %d)" % held["port"] if "port" in held else ""), file=sys.stderr, flush=True)
		_READY.set()	# nothing is taken in here: new requests do not wait
	else:
		_write_record()
		from smk.dashboard import hook_api
		hook_api.publish(port)
		_STATE["intake"] = True
		threading.Thread(target=take_in_waiting, name="smk-waiting", daemon=True).start()
	threading.Thread(target=_keep_published, name="smk-record", daemon=True).start()


def stopped(server_id):
	"""Remove the server record when it is still ours; stop the hook process."""
	from smk.dashboard import hook_api
	with _RECORD:
		_STOP.set()
	if _STATE["port"]:
		hook_api.unpublish(_STATE["port"])
	hook_api.stop()
	server_client.clear_record(shared.M.STATE, server_id)


def owns(path):
	"""True for the paths of API v3."""
	return path.split("?", 1)[0].startswith("/api/v3/")


def handle(handler, method):
	"""Answer one API v3 request: key check, then ping or run."""
	path = handler.path.split("?", 1)[0]
	if not server_client.key_ok(shared.M.STATE, handler.headers.get(server_client.KEY_HEADER)):
		handler._send_json(403, {"ok": False, "error": "missing or wrong key"})
		return
	if path == "/api/v3/hook":
		from smk.dashboard import hook_api
		hook_api.handle(handler, method, path)
		return
	if method == "GET" and path == "/api/v3/ping":
		handler._send_json(200, {"ok": True, "pid": os.getpid(), "port": _STATE["port"], "project": shared.M.PROJECT,
		                         "kit_version": shared.M.kit_version(), "waiting_done": _STATE["waiting_done"],
		                         "waiting_failed": _STATE["waiting_failed"], "last_failed_start": server_client.last_failed_start(shared.M.STATE)})
		return
	if method == "POST" and path == "/api/v3/record":
		other = republish()
		handler._send_json(200, {"ok": True, "other": other and other["project"]})
		return
	if method == "POST" and path == "/api/v3/run":
		try:
			size = int(handler.headers.get("Content-Length") or 0)
			req = json.loads(handler.rfile.read(size).decode("utf-8")) if 0 < size <= (8 << 20) else None
		except (ValueError, UnicodeDecodeError):
			req = None
		if not isinstance(req, dict):
			handler._send_json(400, {"ok": False, "error": "bad request body"})
			return
		code, payload = run_request(req)
		handler._send_json(code, payload)
		return
	handler._send_json(404, {"ok": False, "error": "not found"})


def startup_report():
	"""Folders, versions and the ledger check for the start log (no key, no environment values)."""
	import shutil
	import sqlite3
	state = shared.M.STATE
	try:
		os.makedirs(state, exist_ok=True)	# the first write of a project can come before anything made its state folder
	except OSError:
		pass	# reported as not writable
	rep = {"state": state, "project": shared.M.PROJECT, "kit_version": shared.M.kit_version(), "python": sys.version.split()[0],
	       "executable": sys.executable, "state_writable": os.access(state, os.W_OK)}
	try:
		rep["free_mb"] = shutil.disk_usage(state).free >> 20
	except OSError as ex:
		rep["free_mb"] = "unknown: %s" % ex
	from smk.ledger import places, store
	path = places.ledger_path()
	rep["ledger"] = path
	try:
		with open(path, "rb") as f:
			for i, line in enumerate(f, 1):
				if line.strip():
					try:
						json.loads(line)
					except ValueError:
						rep["ledger_bad_line"] = "%d: %s" % (i, line[:120].decode("utf-8", "replace"))
						break
	except FileNotFoundError:
		rep["ledger_bad_line"] = None
	except OSError as ex:
		rep["ledger_error"] = str(ex)
	db = store._database_for(path)
	rep["database"] = db
	if db and os.path.exists(db):
		try:
			con = sqlite3.connect(sqlite_ro_uri(db), uri=True, timeout=5)	# "#" or "?" in the path stay part of it
			try:
				rep["database_schema"] = (con.execute("SELECT v FROM meta WHERE k='schema'").fetchone() or [None])[0]
				rep["database_check"] = con.execute("PRAGMA quick_check").fetchone()[0]
			finally:
				con.close()
		except sqlite3.Error as ex:
			rep["database_check"] = "error: %s" % ex
	lock = shared.M.read_lock()
	if isinstance(lock, dict):
		rep["master"] = {k: lock.get(k) for k in ("name", "pid", "fence_token", "provider")}
	return rep
