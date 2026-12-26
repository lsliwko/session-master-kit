#!/usr/bin/env python3
"""Python client of the hook launchers (hook.sh, hook.cmd) when curl or the server did not answer:
  hook_client.py NAME REQUEST-ID BODY-FILE
BODY-FILE = the hook input only (the environment is this process's own, so no environment value is written to disk). Starts the server when none runs and
sends the call with the same request id (3 tries, within 5 s). No answer: a guard runs here (it needs no server), a hook whose
records are kept waits in the waiting folder, every other hook answers nothing. Never fails the host: errors go to the hook log
(<state folder>/hook-errors.log); exit 0 unless the hook itself answered otherwise."""
import os
import sys
import time

T0 = time.monotonic()
BUDGET = float(os.environ.get("SMK_HOOK_BUDGET") or 5.0)	# seconds of the whole call (hook.sh: 1 after a curl timeout); hosts stop a hook at 8 s
START_GAP = 60	# seconds after a start attempt in which no new start is tried (a failed start does not slow every hook)
START_RUN = 6	# seconds a start attempt may still be running


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


KIT = os.path.dirname(os.path.abspath(__file__))
SAFETY = ("hook", "write-gate", "codex-patch")	# as smk/session/hook_calls.py, which a broken kit may not load
INPUT = []	# the hook input once read: a guard still checks it after an error of this client


def left():
	"""Seconds left of the budget."""
	return BUDGET - (time.monotonic() - T0)


def log(state, kind, text):
	"""One line in the rotating hook log (smk/hooks/served.py)."""
	from smk.hooks import served
	served.log(state, kind, text)


def _send(rec, key, name, rid, body):
	"""One try of the hook call: (status, rc, stdout bytes, stderr bytes) or None without an answer."""
	import http.client
	from urllib.parse import quote
	from smk.hooks import served
	conn = http.client.HTTPConnection("127.0.0.1", rec["port"], timeout=max(0.2, left()))
	try:
		conn.request("POST", "/api/v3/hook", body, {"X-SMK-Key": key, served.NAME_HEADER: name, "X-SMK-Id": rid, "X-SMK-Pid": str(os.getppid()),
		             "X-SMK-Cwd": quote(os.getcwd()), "Content-Type": "application/octet-stream"})
		r = conn.getresponse()
		out = r.read()
		if r.status != 200:
			return r.status, None, out, b""
		n = int(r.getheader("X-SMK-Out-Bytes") or len(out))
		return 200, int(r.getheader("X-SMK-Rc") or 0), out[:n], out[n:]
	except (OSError, ValueError, http.client.HTTPException):
		return None
	finally:
		conn.close()


def _wait_for_server(home, server_client, name):
	"""The record of a running server: start one when none started lately, wait for it within the budget; else None."""
	if server_client.ping(home.STATE, home.PROJECT, timeout=min(0.5, max(0.1, left()))) is not None:
		return server_client.read_record(home.STATE)
	stamp = os.path.join(home.STATE, "server-start.stamp")
	try:
		age = time.time() - os.path.getmtime(stamp)
	except OSError:
		age = None
	if age is None or age > START_GAP:
		try:
			with open(stamp, "w", encoding="ascii") as f:
				f.write("%d\n" % time.time())
		except OSError:
			pass
		ok, line = server_client.start_server(home, "hook " + name, wait=False)
		if not ok:
			log(home.STATE, "start", line)
			return None
		until = left() - 0.6
	elif age < START_RUN:
		until = min(left() - 0.6, START_RUN - age)	# another hook started it: wait for that start
	else:
		return None	# a start failed less than START_GAP ago
	end = time.monotonic() + until
	while time.monotonic() < end:
		if server_client.ping(home.STATE, home.PROJECT, timeout=0.3) is not None:
			return server_client.read_record(home.STATE)
		time.sleep(0.1)
	log(home.STATE, "start", "no server answered %.1f s after the start (start log: %s)" % (BUDGET, server_client.start_log_dir(home.STATE)))
	return None


def _run_local(name, stdin):
	"""A guard without the server: its script in a child process with this environment; (rc, out, err)."""
	import subprocess
	from smk.hooks import served
	script, fixed = served.HOOKS[name]
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, script), *fixed], input=stdin, capture_output=True, timeout=max(1.0, left() + 2.5))
	return r.returncode, r.stdout, r.stderr


def main(argv):
	"""Run hook ARGV[0] with request id ARGV[1] and the body file ARGV[2]; return the exit code for the host."""
	if len(argv) != 3:
		sys.stderr.write("usage: hook_client.py NAME REQUEST-ID BODY-FILE\n")
		return 0
	name, rid, body_file = argv
	_KL = _kit_loader()
	_KL.install()
	from smk.base import flat
	if flat.KL is None:	# the entry-file setup of master.py: smk.session.home needs the loader and the kit folder
		flat.KL, flat.KIT = _KL, KIT
		from smk.pluginhost.facade import stand_in
		flat.stand_in = stand_in
	from smk.hooks import served
	if name not in served.HOOKS:
		sys.stderr.write("SMK hooks: unknown hook %s\n" % name)
		return 0
	if body_file == "-":	# the launcher could not write a temp file (disk full): the input is still on stdin
		stdin = sys.stdin.buffer.read()
	else:
		with open(body_file, "rb") as f:
			stdin = f.read()
	INPUT.append(stdin)
	body = served.join_body(stdin, os.environ)
	from smk.session import home, server_client
	state = home.STATE
	rec = _wait_for_server(home, server_client, name)
	key = server_client.read_key(state)
	why = "no server" if not rec else "no key" if not key else ""
	if rec and key:
		for attempt in range(3):
			if attempt:
				time.sleep(min(server_client.BACKOFF[attempt - 1], max(0.0, left() - 0.3)))
			if left() <= 0.2:
				break
			r = _send(rec, key, name, rid, body)
			if r and r[0] == 200:
				sys.stdout.buffer.write(r[2])
				sys.stderr.buffer.write(r[3])
				return r[1]
			why = "no answer" if r is None else "HTTP %d: %s" % (r[0], r[2][:200].decode("utf-8", "replace"))
			if r is not None and r[0] < 500:
				break	# 4xx: the same call would get the same answer
			rec = server_client.read_record(state) or rec	# a restarted server has a new port
	if name in served.GUARDS:
		log(state, "guard-local", "%s ran without the server (%s)" % (name, why))
		rc, out, err = _run_local(name, stdin)
		sys.stdout.buffer.write(out)
		sys.stderr.buffer.write(err)
		return rc
	if name in served.QUEUED:
		env = {k: v for k, v in os.environ.items() if k in server_client._SECRET_OK or not server_client._SECRET.search(k)}
		path = server_client.queue(state, {"id": rid, "hook": name, "stdin": stdin.decode("latin-1"), "env": env, "cwd": os.getcwd(),
		                                   "caller": os.getppid(), "sent": time.time()})
		log(state, "queued", "%s waits in %s (%s)" % (name, path, why))
		sys.stderr.write("SMK hooks: the server did not answer (%s); %s waits in %s\n" % (why, name, path))
		return 0
	log(state, "skipped", "%s answered nothing (%s)" % (name, why))
	return 0


if __name__ == "__main__":
	_name = sys.argv[1] if len(sys.argv) > 1 else ""
	try:
		code = main(sys.argv[1:])
	except BaseException as ex:	# the error goes to the hook log; only a safety check that could not run refuses the call
		if isinstance(ex, SystemExit) and _name not in SAFETY:
			raise
		code = 2 if _name in SAFETY else 0
		try:
			from smk.hooks import served
			state = os.environ.get("SESSION_MASTER_DIR") or _KL.kit_state(KIT)	# no smk.session.home here: it may be what failed
			try:
				from smk.session import home
				state = home.STATE
			except Exception:
				pass
			log(state, "client-error", "%s: %s: %s" % (_name, type(ex).__name__, ex))
			# a guard keeps its check: its script runs here with the input (not a second time after it ran out of time)
			if _name in served.GUARDS and INPUT and type(ex).__name__ != "TimeoutExpired":
				code, _out, _err = _run_local(_name, INPUT[0])
				sys.stdout.buffer.write(_out)
				sys.stderr.buffer.write(_err)
		except Exception:
			pass
	if _name in SAFETY and code not in (0, 2):
		sys.stderr.write("BLOCKED: the safety check '%s' could not run (exit code %s).\n" % (_name, code))
		code = 2
	sys.exit(code)
