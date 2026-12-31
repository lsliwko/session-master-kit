#!/usr/bin/env python3
"""Dashboard port choice (any OS, Python 3.12+, stdlib only): without --port try the last bound port before searching from the start port; an explicit
taken port is one stderr line and a non-zero exit, a running dashboard of the same kit is announced and not started twice (dashboard.py and
kit_cli.py), `--stop` stops only that dashboard, a restart keeps the port, a stale pid file is ignored. The start port is injected
(SESSION_MASTER_DASHBOARD_START_PORT) so no check touches port 8765; every run has its own kit copy and state folder.
Run via integration/run.py --only live-dashboard-port"""
import atexit
import http.client
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitdashport-")
procs, socks = [], []
root = KIT = ENV = None


def cleanup():
	"""Stop every dashboard this test started, close the blocking sockets and remove the temporary folder."""
	for s in socks:
		s.close()
	for p in procs:
		try:
			p.kill()
			p.wait(50)
		except Exception:
			pass
	if os.path.isdir(KIT):
		for _ in range(3):	# a dashboard started detached by kit_cli.py
			subprocess.run([sys.executable, "-I", tkit.kit_path("kit_cli", folder=KIT), "dashboard", "--dir", root, "--stop"], env=ENV, cwd=root,
			               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	shutil.rmtree(T, ignore_errors=True)


atexit.register(cleanup)


ok = tkit.ok


def free_run(n):
	"""Return B such that ports B..B+n-1 on 127.0.0.1 can all be bound now (never 8765 in the run)."""
	for _ in range(50):
		base = random.randrange(20000, 30000 - n)	# outside the usual ephemeral range used by our HTTP probes
		held = []
		try:
			for p in range(base, base + n):
				t = socket.socket()
				t.bind(("127.0.0.1", p))
				held.append(t)
		except OSError:
			continue
		finally:
			for t in held:
				t.close()
		if len(held) == n:
			return base
	raise SystemExit("no free port run")


def block(port):
	"""Listen on PORT (a foreign program) until cleanup."""
	s = socket.socket()
	s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
	s.bind(("127.0.0.1", port))
	s.listen(5)
	socks.append(s)
	return s


root = os.path.join(T, "kit")
shutil.copytree(SRC, root, ignore=shutil.ignore_patterns(".git", ".state", "__pycache__", ".DS_Store", "tests", "benchmark"))
os.makedirs(os.path.join(root, "docs"), exist_ok=True)
state = os.path.join(T, "state")
KIT = os.path.join(root, "session-master-kit")
BASE = free_run(8)
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=root, SESSION_MASTER_PROJECT_DIR=root, CLAUDE_MASTER_DIR=state, SESSION_MASTER_DIR=state,
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1",
           MASTER_QUESTIONS_FILE=os.path.join(root, "docs", "q.md"), MASTER_TASKS_FILE=os.path.join(root, "docs", "t.md"),
           MASTER_LEDGER_FILE=os.path.join(root, "docs", "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
           SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8", SESSION_MASTER_DASHBOARD_START_PORT=str(BASE),
           SESSION_MASTER_DASHBOARD_BIND_WAIT="0.5", MASTER_TEST_LOAD="1")	# the load of the machine does not postpone the restart
ENV.pop("MASTER_TASK_PROJECT", None)
PIDDIR = tkit.kit_state(KIT, ENV)


def run(script, *args, timeout=450):
	"""Run kit script SCRIPT with ARGS; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, script), *args], env=ENV, cwd=root, capture_output=True, text=True, timeout=timeout)
	return r.returncode, r.stdout, r.stderr


def server_id(port):
	"""The id the dashboard on PORT answers, else None."""
	try:
		c = http.client.HTTPConnection("127.0.0.1", port, timeout=25)
		c.request("GET", "/api/server-id", headers={"Host": "127.0.0.1:%d" % port})
		r = c.getresponse()
		body = r.read()
		c.close()
		return json.loads(body).get("server_id") if r.status == 200 else None
	except (OSError, ValueError, http.client.HTTPException):
		return None


def wait(pred, seconds):
	"""Poll PRED until true or SECONDS passed; return its last value."""
	end = time.time() + seconds
	while time.time() < end:
		v = pred()
		if v:
			return v
		time.sleep(0.3)
	return pred()


def pidfiles():
	"""Sorted names of the dashboard pid files of the kit copy."""
	return sorted(n for n in (os.listdir(PIDDIR) if os.path.isdir(PIDDIR) else []) if n.startswith("dashboard-") and n.endswith(".pid"))


def recorded(port):
	"""True when the ownership record of PORT names the dashboard which answers there: before that --stop refuses it."""
	try:
		with open(os.path.join(PIDDIR, "dashboard-%d.pid.json" % port), encoding="utf-8") as f:
			return json.load(f).get("server_id") == server_id(port) is not None
	except (OSError, ValueError):
		return False


def start_and_stop(port, *args):
	"""Start the test project's dashboard, verify its announced port and stop it."""
	code, out, err = run("kit_cli.py", "dashboard", "--dir", root, *args)
	ok(code == 0 and "dashboard started" in out and ("127.0.0.1:%d/v2/dashboard" % port) in out,
	   "dashboard binds %d (%s %s)" % (port, out.strip(), err.strip()))
	ok(wait(lambda: recorded(port), 300), "the dashboard on %d is recorded" % port)
	code, out, err = run("kit_cli.py", "dashboard", "--dir", root, "--stop")
	ok(code == 0 and wait(lambda: server_id(port) is None, 100), "test dashboard stopped (%s %s)" % (out.strip(), err.strip()))


# 1. the start port is taken by another program: the next one is bound
block(BASE)
srv1 = subprocess.Popen([sys.executable, "-I", tkit.kit_path("dashboard", folder=KIT)], env=ENV, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
procs.append(srv1)
# Reap foreground children while the separate --stop command waits for PID disappearance.
threading.Thread(target=srv1.wait, daemon=True).start()
ok(wait(lambda: server_id(BASE + 1), 300), "start port taken: the dashboard listens on the next port (%d)" % (BASE + 1))
ok(pidfiles() == ["dashboard-%d.pid" % (BASE + 1)], "the pid file names the port in use")
sid1 = server_id(BASE + 1)

# 2. the same kit again: announced, no second server
code, out, err = run("dashboard.py")
ok(code == 0 and ("127.0.0.1:%d/v2/dashboard" % (BASE + 1)) in out and "already running" in out, "dashboard.py again prints the running URL (%s)" % out.strip())
ok(pidfiles() == ["dashboard-%d.pid" % (BASE + 1)] and server_id(BASE + 1) == sid1, "no second dashboard, the first one is untouched")
code, out, err = run("kit_cli.py", "dashboard", "--dir", root)
ok(code == 0 and ("127.0.0.1:%d/v2/dashboard" % (BASE + 1)) in out and "already running" in out, "kit_cli dashboard prints the running URL (%s)" % out.strip())
ok(pidfiles() == ["dashboard-%d.pid" % (BASE + 1)], "kit_cli started no second dashboard")

# 3. explicit port taken: one line, non-zero exit, no traceback
code, out, err = run("dashboard.py", "--port", str(BASE))
ok(code != 0 and str(BASE) in err and "Traceback" not in err and len(err.strip().splitlines()) == 1, "explicit taken port: exit %s, one stderr line naming the port" % code)
code, out, err = run("dashboard.py", "--port", str(BASE + 1))
ok(code != 0 and str(BASE + 1) in err and "Traceback" not in err, "explicit port of our own dashboard: exit %s, no second server" % code)

# 4. stop (no port) stops this project's dashboard only
code, out, err = run("kit_cli.py", "dashboard", "--dir", root, "--stop")
ok(code == 0 and ("port %d" % (BASE + 1)) in out and wait(lambda: server_id(BASE + 1) is None, 100), "--stop without a port stops the recorded dashboard (%s)" % out.strip())
ok(pidfiles() == [], "the pid file is removed by --stop")
code, out, err = run("kit_cli.py", "dashboard", "--dir", root, "--stop")
ok(code != 0, "--stop with nothing recorded: exit %s" % code)

# 5. several ports taken: kit_cli starts detached on the first free one
block(BASE + 1)
block(BASE + 2)
code, out, err = run("kit_cli.py", "dashboard", "--dir", root)
ok(code == 0 and ("127.0.0.1:%d/v2/dashboard" % (BASE + 3)) in out, "three ports taken: kit_cli starts on %d (%s)" % (BASE + 3, out.strip()))
sid3 = wait(lambda: server_id(BASE + 3), 150)
ok(bool(sid3) and pidfiles() == ["dashboard-%d.pid" % (BASE + 3)], "detached dashboard answers and records its port")

# 6. restart keeps the port (changed kit file)
path = os.path.join(KIT, "smk", "dashboard", "server.py")
with open(path, encoding="utf-8", newline="") as f:
	code_text = f.read()
old = '{"server_id": server_id}'
assert old in code_text
with open(path, "w", encoding="utf-8", newline="") as f:
	f.write(code_text.replace(old, '{"server_id": server_id, "marker": "m1"}', 1))
ok(wait(lambda: (server_id(BASE + 3) not in (None, sid3)), 450), "kit file changed: the restarted dashboard answers on the same port %d" % (BASE + 3))
ok(pidfiles() == ["dashboard-%d.pid" % (BASE + 3)] and not server_id(BASE + 4), "the restart did not move to the next port")

ok(wait(lambda: recorded(BASE + 3), 300), "the restarted dashboard is recorded")

# 7. stale pid file of a dead process is ignored; port 8765-range untouched
code, out, err = run("kit_cli.py", "dashboard", "--dir", root, "--stop")
ok(code == 0 and wait(lambda: server_id(BASE + 3) is None, 100), "stop after the restart")
stale = os.path.join(PIDDIR, "dashboard-%d.pid" % (BASE + 5))
with open(stale, "w", encoding="utf-8") as f:
	f.write("999999")
srv2 = subprocess.Popen([sys.executable, "-I", tkit.kit_path("dashboard", folder=KIT)], env=ENV, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
procs.append(srv2)
threading.Thread(target=srv2.wait, daemon=True).start()
ok(wait(lambda: server_id(BASE + 3), 300), "a stale pid file for another port does not stop a new start (port %d)" % (BASE + 3))
Path(stale).unlink(missing_ok=True)  # The launcher can already have cleared this dead PID.

# 8. a second project whose pid file names the dashboard of the first one (reused pid): it is neither announced nor stopped
root2 = os.path.join(T, "other", os.path.basename(root))
shutil.copytree(root, root2)
KIT2 = os.path.join(root2, os.path.basename(KIT))
pid2 = os.path.join(tkit.kit_state(KIT2, ENV), "dashboard-%d.pid" % (BASE + 3))
os.makedirs(os.path.dirname(pid2), exist_ok=True)
for what in ("--stop", "--port"):
	with open(pid2, "w", encoding="utf-8") as f:
		f.write(str(srv2.pid))
	args = ["--stop"] if what == "--stop" else ["--port", str(BASE + 3)]
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT2, "kit_cli.py"), "dashboard", "--dir", root2] + args, env=ENV, cwd=root2, stdin=subprocess.DEVNULL,
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=450)
	ok(r.returncode != 0 and srv2.poll() is None and server_id(BASE + 3), "another project's dashboard is left alone by %s (%s)" % (what, r.stdout.strip()))

# 9. a successful exact bind becomes the next automatic choice, even when a lower port is free
run("kit_cli.py", "dashboard", "--dir", root, "--stop")
saved = os.path.join(state, "dashboard-port")
start_and_stop(BASE + 6, "--port", str(BASE + 6))
ok(os.path.isfile(saved), "successful exact bind records the port in the project state")
start_and_stop(BASE + 6)
block(BASE + 6)
code, _, _ = run("dashboard.py", "--port", str(BASE + 6))
ok(code != 0 and os.path.isfile(saved) and Path(saved).read_text(encoding="utf-8").strip() == str(BASE + 6),
   "failed exact bind leaves the remembered port alone")
start_and_stop(BASE + 3)
ok(os.path.isfile(saved) and Path(saved).read_text(encoding="utf-8").strip() == str(BASE + 3), "the successful fallback becomes the remembered port")
os.makedirs(state, exist_ok=True)
for broken in (b"\xff", b"not a port", b"70000", b"0"):
	with open(saved, "wb") as f:
		f.write(broken)
	start_and_stop(BASE + 3)

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
