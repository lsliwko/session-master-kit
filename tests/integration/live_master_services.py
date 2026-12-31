#!/usr/bin/env python3
"""Services of the master with a real dashboard (stdlib only): claim starts it with a clean environment and an owner tag, a second
claim by the same session leaves it alone, a claim after a former master adopts it (one of another kit
version is restarted), a self-restart after a kit change keeps the
owner and the clean environment, `dashboard --stop` makes the next claim leave it stopped, and the task-loop step restarts a crashed
dashboard. Temporary project, free port. Run via integration/run.py --only live-master-services"""
import atexit
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitservices-")
P = os.path.join(T, "proj")
STATE = os.path.join(T, "state")
KIT = os.path.join(P, "session-master-kit")
SESSION_VARS = ("CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID")
ok = tkit.ok
PORT = tkit.free_port()
assert PORT != 8765
started = []

ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE,
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1",
           MASTER_QUESTIONS_FILE=os.path.join(T, "docs", "q.md"), MASTER_TASKS_FILE=os.path.join(T, "docs", "t.md"),
           MASTER_LEDGER_FILE=os.path.join(T, "docs", "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
           SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8", MASTER_TEST_LOAD="1", HOME=T, USERPROFILE=T,
           CODEX_HOME=os.path.join(T, ".codex"), SESSION_MASTER_NO_TASK_LOOP="1")
ENV.pop("MASTER_TASK_PROJECT", None)
ENV.update({name: "fixture-value-%d" % i for i, name in enumerate(SESSION_VARS)})	# per-session values a service must not keep
os.makedirs(os.path.join(T, "docs"))
os.makedirs(STATE)
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", ".state", "tests", "benchmark"))
restart_py = os.path.join(KIT, "smk", "dashboard", "restart.py")
with open(restart_py, encoding="utf-8", newline="") as f:
	code = f.read()
with open(restart_py, "w", encoding="utf-8", newline="") as f:
	f.write(code.replace("_VERSION_CHECK_SECONDS = 30", "_VERSION_CHECK_SECONDS = 1"))
with open(os.path.join(STATE, "dashboard-port"), "w", encoding="utf-8") as f:
	f.write("%d\n" % PORT)	# the project uses a dashboard on this port


def cli(*args, script="master.py"):
	"""Run a kit script in the isolated project; return (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, script)] + list(args), capture_output=True, env=ENV, cwd=P, timeout=900)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def service_line(out):
	"""The dashboard line of a claim output."""
	return next((line for line in out.splitlines() if line.startswith("service dashboard:")), "")


def sidecar():
	"""The dashboard record of this port."""
	try:
		with open(os.path.join(tkit.kit_state(KIT, ENV), "dashboard-%d.pid.json" % PORT), encoding="utf-8") as f:
			return json.load(f)
	except (OSError, ValueError):
		return {}


def master_pid():
	"""The pid in the master lock."""
	with open(os.path.join(STATE, "master.json"), encoding="utf-8") as f:
		return json.load(f)["pid"]


def server_id():
	"""The id of the answering server, else None."""
	try:
		c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=50)
		c.request("GET", "/api/server-id", headers={"Host": "127.0.0.1:%d" % PORT})
		r = c.getresponse()
		body = r.read()
		c.close()
		return json.loads(body).get("server_id") if r.status == 200 else None
	except (OSError, ValueError, http.client.HTTPException):
		return None


def wait(pred, seconds):
	"""Poll PRED until it is true or SECONDS pass; return its last value."""
	end = time.time() + seconds
	while time.time() < end:
		v = pred()
		if v:
			return v
		time.sleep(0.5)
	return pred()


def env_names(pid):
	"""Names of the environment variables of PID that are readable here (None when the OS hides them); values are never printed."""
	sys.path.insert(0, KIT)
	try:
		from smk.base import platform_compat as PC
		text = PC.process_environment(pid, "")
	finally:
		sys.path.pop(0)
	if "SESSION_MASTER_PROJECT_DIR=" not in text:
		return None
	return {name for name in SESSION_VARS + ("SESSION_MASTER_SERVICE_OWNER",) if (name + "=") in text}


def check_clean(pid, label):
	"""The service PID keeps no per-session variable and carries the owner tag."""
	names = env_names(pid) if pid else None
	if names is None:
		print("SKIP environment of pid %s is not readable here (%s)" % (pid, label))
		return
	ok(not names & set(SESSION_VARS), "%s: no per-session variable in the environment" % label)
	ok("SESSION_MASTER_SERVICE_OWNER" in names, "%s: owner tag in the environment" % label)


def kill_own(pid):
	"""SIGKILL PID when it runs from this test's folder. A detached dashboard is no child of this process, so the signal is sent
	by a helper process (the test runner only lets this process signal its own children)."""
	if T not in (tkit.load("platform_compat").command_line_of(int(pid)) or ""):	# /proc on Linux: images without ps
		return
	subprocess.run([sys.executable, "-I", "-c", "import os, signal, sys; os.kill(int(sys.argv[1]), signal.SIGKILL)", str(int(pid))],
	               capture_output=True, timeout=150)


def cleanup():
	"""Stop the dashboard of this project and every process this test started; remove the folder."""
	if os.path.isdir(KIT):
		cli("dashboard", "--stop", "--dir", P, "--port", str(PORT), script="kit_cli.py")
	for pid in started + [sidecar().get("pid")]:
		try:
			kill_own(pid)
		except (TypeError, ValueError, OSError, subprocess.SubprocessError):
			pass
	shutil.rmtree(T, ignore_errors=True)


atexit.register(cleanup)

code, out = cli("claim", "M1")
line = service_line(out)
ok(code == 0 and "service dashboard: started (pid" in line, "claim starts the project's dashboard: " + line)
ok(wait(server_id, 300), "the dashboard answers on its port")
rec = sidecar()
pid1 = rec.get("pid")
started.append(pid1)
owner = rec.get("owner") or {}
ok((owner.get("name"), owner.get("pid")) == ("M1", master_pid()), "the record names the claiming session as owner")
check_clean(pid1, "started by claim")

code, out = cli("claim", "M1")
line = service_line(out)
ok("owned by this session" in line and sidecar().get("pid") == pid1, "a second claim by the same session leaves it alone: " + line)

sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True)
started.append(sleeper.pid)
sys.path.insert(0, os.path.join(SRC, "session-master-kit"))
from smk.base import platform_compat as PC  # noqa: E402
sys.path.pop(0)
RECORDS = os.path.join(STATE, "services.json")


def former_master(**changes):
	"""Make the service record name a former master as the owner of the dashboard, with CHANGES; the program's own record stays."""
	with open(RECORDS, encoding="utf-8") as f:
		records = json.load(f)
	records["dashboard"].update(owner={"name": "OLD", "fence": 1, "pid": sleeper.pid,
	                                   "lstart": PC.fresh_process_row(sleeper.pid)["start"]}, adopted=True, **changes)
	with open(RECORDS, "w", encoding="utf-8") as f:
		json.dump(records, f)


former_master()
code, out = cli("claim", "M2")
line = service_line(out)
ok("adopted for this session (was OLD (fence #1))" in line and sidecar().get("pid") == pid1, "a former master's dashboard is adopted: " + line)
former_master(kit="0.0.0")
code, out = cli("claim", "M2")
line = service_line(out)
ok("restarted for this session (pid %d ->" % pid1 in line and "was OLD (fence #1)" in line, "one of another kit version is restarted: " + line)
ok(wait(server_id, 300), "the restarted dashboard answers")
pid2 = sidecar().get("pid")
started.append(pid2)
ok(pid2 not in (None, pid1) and (sidecar().get("owner") or {}).get("name") == "M2", "new pid, owner = the new master")
check_clean(pid2, "restarted at claim")

sid2 = server_id()
server_py = os.path.join(KIT, "smk", "dashboard", "server.py")
with open(server_py, encoding="utf-8", newline="") as f:
	code_text = f.read()
with open(server_py, "w", encoding="utf-8", newline="") as f:
	f.write(code_text + "\n# changed by the test\n")
ok(wait(lambda: server_id() not in (None, sid2), 600), "a changed kit file restarts the dashboard by itself")
rec = wait(lambda: sidecar() if sidecar().get("pid") not in (None, pid2) else None, 150) or {}
pid3 = rec.get("pid")
started.append(pid3)
ok((rec.get("owner") or {}).get("name") == "M2", "the self-restart keeps the owner")
check_clean(pid3, "self-restart")

code, out = cli("dashboard", "--stop", "--dir", P, "--port", str(PORT), script="kit_cli.py")
ok(code == 0 and wait(lambda: server_id() is None, 150), "dashboard --stop stops it")
code, out = cli("claim", "M2")
line = service_line(out)
ok("stopped on purpose" in line and server_id() is None, "after --stop the claim does not start it: " + line)

code, out = cli("dashboard", "--dir", P, "--port", str(PORT), script="kit_cli.py")
ok(code == 0 and wait(server_id, 300), "started again by hand (clears the stop mark)")
pid4 = wait(lambda: sidecar().get("pid"), 50)
started.append(pid4)
kill_own(pid4)
ok(wait(lambda: server_id() is None, 150), "the dashboard crashed")
step = ("import sys, json; sys.path.insert(0, sys.argv[1]); import master; from smk.session import services; "
        "print(json.dumps(services.loop_step(post=lambda text: None)))")	# the step the task loop runs every minute
r = subprocess.run([sys.executable, "-I", "-c", step, KIT], capture_output=True, env=ENV, cwd=P, timeout=900)
lines = json.loads((r.stdout.decode().strip().splitlines() or ["[]"])[-1]) if r.returncode == 0 else []
ok(any("was not running; restarted for" in text for text in lines), "the task-loop step restarts the crashed dashboard: %s" % lines,
   r.stderr.decode("utf-8", "replace")[-1500:])
ok(wait(server_id, 300), "the dashboard answers again")
started.append(sidecar().get("pid"))
print("FAILED: %d" % tkit.failures() if tkit.failures() else "all master service checks passed")
sys.exit(1 if tkit.failures() else 0)
