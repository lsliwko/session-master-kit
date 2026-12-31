#!/usr/bin/env python3
"""Dashboard self-restart after kit files changed (any OS, Python 3.12+, stdlib only): a changed kit file is served on the same port
by one server, an unchanged kit keeps the same process, a changed module that fails its startup check leaves the old server
answering (and a later fix restarts it), and SESSION_MASTER_DASHBOARD_AUTO_RESTART=0 switches it off. Temporary projects, free ports.
Run via integration/run.py --only live-dashboard-autorestart"""
import atexit
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitdashrestart-")
procs = []
dashboards = []


def cleanup():
	"""Stop every dashboard this test started and remove the temporary folder."""
	for dashboard in dashboards:
		dashboard.shutdown()
	for p in procs:
		try:
			p.kill()
			p.wait(50)
		except Exception:
			pass
	shutil.rmtree(T, ignore_errors=True)


atexit.register(cleanup)


ok = tkit.ok


free_port = tkit.free_port


class Dash:
	"""One dashboard on its own copy of the kit, own port and own state."""

	def __init__(self, name, extra_env=None, config=None):
		"""Copy the kit and prepare its docs and state folders."""
		self.root = os.path.join(T, name)
		shutil.copytree(SRC, self.root, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "benchmark"))
		docs = os.path.join(self.root, "docs")
		os.makedirs(docs, exist_ok=True)
		self.state = state = os.path.join(T, name + "-state")
		self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.root, SESSION_MASTER_PROJECT_DIR=self.root, CLAUDE_MASTER_DIR=state,
		                SESSION_MASTER_DIR=state, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		                MASTER_NO_SELF_TEST="1", MASTER_QUESTIONS_FILE=os.path.join(docs, "q.md"), MASTER_TASKS_FILE=os.path.join(docs, "t.md"),
		                MASTER_LEDGER_FILE=os.path.join(docs, "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
		                SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8", **(extra_env or {}))
		self.env.pop("MASTER_TASK_PROJECT", None)
		self.env["MASTER_TEST_LOAD"] = "1"
		self.kit = os.path.join(self.root, "session-master-kit")
		if config is not None:
			with open(os.path.join(self.kit, "session-master-config.json"), "w", encoding="utf-8") as f:
				json.dump(config, f)
		path = os.path.join(self.kit, "smk", "dashboard", "restart.py")
		with open(path, encoding="utf-8", newline="") as f:
			code = f.read()
		with open(path, "w", encoding="utf-8", newline="") as f:
			f.write(code.replace("_VERSION_CHECK_SECONDS = 30", "_VERSION_CHECK_SECONDS = 1"))
		self.last = None
		self.port = free_port()
		assert self.port != 8765
		self.log = os.path.join(T, name + ".log")
		with open(self.log, "ab") as log:
			self.proc = subprocess.Popen([sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(self.port)],
			                             env=self.env, cwd=self.root, stdout=log, stderr=log)
		procs.append(self.proc)
		dashboards.append(self)

	def get(self, path):
		"""GET PATH; return the parsed JSON or None when the server does not answer."""
		try:
			c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=50)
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
		"""Edit smk/dashboard/server.py of this copy so the server id answer carries marker TEXT: a restart then shows the new code."""
		path = os.path.join(self.kit, "smk", "dashboard", "server.py")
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
			with open(os.path.join(tkit.kit_state(self.kit, self.env), "dashboard-%d.pid" % self.port), encoding="utf-8") as f:
				return int(f.read().strip())
		except (OSError, ValueError):
			return None

	def version(self, text):
		"""Write a release number into this fixture's installed VERSION file."""
		with open(os.path.join(self.kit, "VERSION"), "w", encoding="utf-8") as f:
			f.write(text + "\n")

	def meta(self):
		"""Read the current server build and any restart error."""
		return (self.get("/api/v2/meta") or {}).get("data", {})

	def shutdown(self):
		"""Stop the answering process only when it identifies the fixture's project."""
		meta = self.meta()
		key = hashlib.sha256(os.fsencode(os.path.realpath(self.root))).hexdigest()[:20]
		if meta.get("project_key") != key:
			return
		try:
			c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=25)
			origin = "http://127.0.0.1:%d" % self.port
			c.request("POST", "/api/v2/server/shutdown", json.dumps({"server_id": meta["server_id"]}),
			          {"Origin": origin, "Content-Type": "application/json"})
			c.getresponse().read()
			c.close()
			self.wait(lambda d: d.server_id() is None, 50)
		except (OSError, http.client.HTTPException):
			pass

def pid_alive(pid):
	"""True when a process with PID exists (os.kill(pid, 0) is no check on Windows)."""
	return subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import platform_compat as p; sys.exit(not p.pid_alive(int(sys.argv[2])))",
	                       a.kit, str(pid)]).returncode == 0


a = Dash("auto")
ok(a.wait(lambda d: d.server_id(), 300), "dashboard started on its own port")
sid0, pid0 = a.server_id(), a.wait(lambda d: d.pid(), 50)
ok(bool(sid0) and bool(pid0) and a.marker() is None, "server id answers and the pid file exists (pid %s)" % pid0)

b = Dash("off", {"SESSION_MASTER_DASHBOARD_AUTO_RESTART": "0"})	# its changed-kit wait runs next to the waits of the first dashboard
ok(b.wait(lambda d: d.server_id(), 300), "second dashboard (auto restart off) started")
sidb = b.server_id()
b.patch("m1")
b.version("90.1.0")
c = Dash("config-off", config={"dashboard_auto_restart": False})
ok(c.wait(lambda d: d.server_id(), 300), "dashboard with project auto restart disabled started")
sidc = c.server_id()
c.version("90.4.0")

time.sleep(14)
ok(a.server_id() == sid0 and a.pid() == pid0, "no change: same server process after several checks")

pending = os.path.join(tkit.kit_state(a.kit, a.env), "install.pending")
with open(pending, "w") as f:
	f.write("upgrade")
a.patch("m1")
time.sleep(14)
ok(a.server_id() == sid0 and a.marker() is None, "an install is pending: no restart into a half-copied kit")
os.unlink(pending)
ok(a.wait(lambda d: d.marker() == "m1", 450), "changed kit file: the same port answers with the new code")
sid1 = a.server_id()
ok(sid1 not in (None, sid0), "the answering server is a new process (new server id)")
pid1 = a.pid()
# the old process may still be exiting when its replacement answers first (measured: up to ~0.2 s at load 16)
ok(pid1 is not None and pid_alive(pid1) and (pid1 == a.proc.pid or a.wait(lambda d: d.proc.poll() is not None, 50)),
   "pid file names the live new server; the old process is gone (pid %s -> %s)" % (pid0, pid1))
time.sleep(14)
ok(a.server_id() == sid1, "after the restart the kit is unchanged: no second restart")

# a changed module that fails its startup check: the old server keeps answering
bad = os.path.join(a.kit, "smk", "usage", "reporting.py")
with open(bad, encoding="utf-8", newline="") as f:
	good = f.read()
with open(bad, "w", encoding="utf-8", newline="") as f:
	f.write(good + "\ndef broken(:\n")
a.patch("m2")
time.sleep(22)
ok(a.server_id() == sid1 and a.marker() == "m1", "syntax error in a changed module: the old server still answers, unchanged")
with open(bad, "w", encoding="utf-8", newline="") as f:
	f.write(good)
ok(a.wait(lambda d: d.marker() == "m2", 450), "module fixed: the server restarts with the new code")

ok(b.server_id() == sidb and b.marker() is None, "off switch: a changed kit does not restart the server")

sid2 = a.server_id()
with open(pending, "w") as f:
	f.write("upgrade")
a.version("90.2.0")
time.sleep(3)
ok(a.server_id() == sid2 and a.meta().get("kit_version") != "90.2.0", "a pending upgrade keeps the old server and running version")
os.unlink(pending)
ok(a.wait(lambda d: d.server_id() not in (None, sid2) and d.meta().get("kit_version") == "90.2.0", 120),
   "new stable kit version answers on the same port")

sid3 = a.server_id()
with open(bad, "a", encoding="utf-8") as f:
	f.write("\ndef broken(:\n")
a.version("90.3.0")
ok(a.wait(lambda d: "90.3.0" in (d.meta().get("restart_error") or ""), 90) and a.server_id() == sid3,
   "broken release leaves the old server listening and exposes the reason")
with open(bad, "w", encoding="utf-8", newline="") as f:
	f.write(good)
time.sleep(4)
ok(a.server_id() == sid3 and bool(a.meta().get("restart_error")), "fixing files in the failed version does not retry it")
ok(b.server_id() == sidb and b.meta().get("kit_version") != "90.1.0", "off switch ignores a new version on disk")
ok(c.server_id() == sidc and c.meta().get("kit_version") != "90.4.0", "project configuration disables automatic restarts")

# This release compiles and passes --json, but exits before it starts the HTTP server.
path = os.path.join(a.kit, "dashboard.py")
with open(path, encoding="utf-8", newline="") as f:
	code = f.read()
with open(path, "w", encoding="utf-8", newline="") as f:
	f.write(code.replace('if __name__ == "__main__":', 'if __name__ == "__main__":\n\tif "--json" not in sys.argv:\n\t\tsys.exit(41)', 1))
a.version("90.5.0")
ok(a.wait(lambda d: "90.5.0 failed: replacement unavailable" in (d.meta().get("restart_error") or ""), 110) and a.server_id() == sid3,
   "failed replacement bind/start restores the original server on the same port")
with open(a.log, encoding="utf-8") as f:
	log = f.read()
ok("restarting on port %d for kit 90.2.0" % a.port in log and "90.5.0 failed" in log,
   "successful and failed handoffs are logged to the original file")
with open(os.path.join(a.state, "dashboard-port"), encoding="utf-8") as f:
	ok(int(f.read()) == a.port, "restart and failed handoff preserve the remembered port")

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
