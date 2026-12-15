#!/usr/bin/env python3
"""Dashboard self-restart after kit files changed (any OS, Python 3.8+, stdlib only): a changed kit file is served on the same port
by one server, an unchanged kit keeps the same process, a changed module that fails its startup check leaves the old server
answering (and a later fix restarts it), and SESSION_MASTER_DASHBOARD_AUTO_RESTART=0 switches it off. Temporary projects, free ports.
Usage: python3 test-kit-dashboard-autorestart.py KIT_PROJECT_ROOT"""
import atexit
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitdashrestart-")
procs = []


def cleanup():
	"""Stop every dashboard this test started and remove the temporary folder."""
	for p in procs:
		try:
			p.kill()
			p.wait(10)
		except Exception:
			pass
	shutil.rmtree(T, ignore_errors=True)


atexit.register(cleanup)
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def free_port():
	"""Return a free TCP port on 127.0.0.1."""
	s = socket.socket()
	s.bind(("127.0.0.1", 0))
	port = s.getsockname()[1]
	s.close()
	return port


class Dash:
	"""One dashboard on its own copy of the kit, own port and own state."""

	def __init__(self, name, extra_env=None):
		"""Copy the kit and prepare its docs and state folders."""
		self.root = os.path.join(T, name)
		shutil.copytree(SRC, self.root, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "benchmark"))
		docs = os.path.join(self.root, "docs")
		os.makedirs(docs, exist_ok=True)
		state = os.path.join(T, name + "-state")
		self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.root, SESSION_MASTER_PROJECT_DIR=self.root, CLAUDE_MASTER_DIR=state,
		                SESSION_MASTER_DIR=state, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		                MASTER_NO_SELF_TEST="1", MASTER_QUESTIONS_FILE=os.path.join(docs, "q.md"), MASTER_TASKS_FILE=os.path.join(docs, "t.md"),
		                MASTER_LEDGER_FILE=os.path.join(docs, "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
		                SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8", **(extra_env or {}))
		self.env.pop("MASTER_TASK_PROJECT", None)
		self.kit = os.path.join(self.root, "session-master-kit")
		self.last = None
		self.port = free_port()
		assert self.port != 8765
		self.proc = subprocess.Popen([sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(self.port)],
		                             env=self.env, cwd=self.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		procs.append(self.proc)

	def get(self, path):
		"""GET PATH; return the parsed JSON or None when the server does not answer."""
		try:
			c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
			c.request("GET", path, headers={"Host": "127.0.0.1:%d" % self.port})
			r = c.getresponse()
			body = r.read()
			c.close()
			return json.loads(body) if r.status == 200 else None
		except (OSError, ValueError, http.client.HTTPException):
			return None

	def wait(self, pred, seconds):
		"""Poll until PRED(self) is true; return its last value."""
		end = time.time() + seconds
		while time.time() < end:
			v = pred(self)
			if v:
				return v
			time.sleep(0.5)
		return pred(self)

	def marker(self):
		"""The `marker` field of /api/server-id (present only in code patched by `patch`), else None."""
		return (self.get("/api/server-id") or {}).get("marker")

	def patch(self, text):
		"""Edit dashboard.py of this copy so the server id answer carries marker TEXT: a restart then shows the new code."""
		path = os.path.join(self.kit, "dashboard.py")
		with open(path, encoding="utf-8", newline="") as f:
			code = f.read()
		old = '{"server_id": server_id}' if '"marker"' not in code else '"marker": "%s"' % self.last
		new = '{"server_id": server_id, "marker": "%s"}' % text if '"marker"' not in code else '"marker": "%s"' % text
		assert old in code
		self.last = text
		with open(path, "w", encoding="utf-8", newline="") as f:
			f.write(code.replace(old, new, 1))

	def server_id(self):
		"""The random id of the answering server process, else None."""
		return (self.get("/api/server-id") or {}).get("server_id")

	def pid(self):
		"""The pid the running server wrote to its pid file, else None."""
		try:
			with open(os.path.join(self.kit, ".state", "dashboard-%d.pid" % self.port), encoding="utf-8") as f:
				return int(f.read().strip())
		except (OSError, ValueError):
			return None

def pid_alive(pid):
	"""True when a process with PID exists (os.kill(pid, 0) is no check on Windows)."""
	return subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import platform_compat as p; sys.exit(not p.pid_alive(int(sys.argv[2])))",
	                       a.kit, str(pid)]).returncode == 0


a = Dash("auto")
ok(a.wait(lambda d: d.server_id(), 60), "dashboard started on its own port")
sid0, pid0 = a.server_id(), a.wait(lambda d: d.pid(), 10)
ok(bool(sid0) and bool(pid0) and a.marker() is None, "server id answers and the pid file exists (pid %s)" % pid0)

b = Dash("off", {"SESSION_MASTER_DASHBOARD_AUTO_RESTART": "0"})	# its changed-kit wait runs next to the waits of the first dashboard
ok(b.wait(lambda d: d.server_id(), 60), "second dashboard (auto restart off) started")
sidb = b.server_id()
b.patch("m1")

time.sleep(14)
ok(a.server_id() == sid0 and a.pid() == pid0, "no change: same server process after several checks")

pending = os.path.join(a.kit, ".state", "install.pending")
with open(pending, "w") as f:
	f.write("upgrade")
a.patch("m1")
time.sleep(14)
ok(a.server_id() == sid0 and a.marker() is None, "an install is pending: no restart into a half-copied kit")
os.unlink(pending)
ok(a.wait(lambda d: d.marker() == "m1", 90), "changed kit file: the same port answers with the new code")
sid1 = a.server_id()
ok(sid1 not in (None, sid0), "the answering server is a new process (new server id)")
pid1 = a.pid()
ok(pid1 is not None and pid_alive(pid1) and (pid1 == a.proc.pid or a.proc.poll() is not None),
   "pid file names the live new server; the old process is gone (pid %s -> %s)" % (pid0, pid1))
time.sleep(14)
ok(a.server_id() == sid1, "after the restart the kit is unchanged: no second restart")

# a changed module that fails its startup check: the old server keeps answering
bad = os.path.join(a.kit, "reporting.py")
with open(bad, encoding="utf-8", newline="") as f:
	good = f.read()
with open(bad, "w", encoding="utf-8", newline="") as f:
	f.write(good + "\ndef broken(:\n")
a.patch("m2")
time.sleep(22)
ok(a.server_id() == sid1 and a.marker() == "m1", "syntax error in a changed module: the old server still answers, unchanged")
with open(bad, "w", encoding="utf-8", newline="") as f:
	f.write(good)
ok(a.wait(lambda d: d.marker() == "m2", 90), "module fixed: the server restarts with the new code")

ok(b.server_id() == sidb and b.marker() is None, "off switch: a changed kit does not restart the server")

print("FAILS: %d" % fails)
sys.exit(1 if fails else 0)
