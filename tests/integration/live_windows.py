#!/usr/bin/env python3
"""Live keep-awake and after-demo processes on the current OS. Run via integration/run.py --only live-windows."""
import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
FAIL = [0]


def ok(cond, what):
	"""Print a PASS or FAIL line for COND and count the failures."""
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		FAIL[0] = 1


T = tempfile.mkdtemp(prefix="kit9win-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
src = ARGS[0]
if os.path.isdir(src):
	shutil.copytree(os.path.join(src, "session-master-kit"), os.path.join(P, "session-master-kit"),
	                ignore=shutil.ignore_patterns("__pycache__", "session-master-config.json", "plugins", "briefs"))
	for n in ("examples/hooks/claude.settings.hooks.example.json", "examples/hooks/claude.settings.hooks.windows.example.json", "session-master-config.json"):
		if os.path.exists(os.path.join(src, n)):
			shutil.copy(os.path.join(src, n), P)
else:
	zipfile.ZipFile(src).extractall(P)
MASTER = os.path.join(P, "session-master-kit", "master.py")
STATE = os.path.join(T, "state")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"),
           MASTER_TASKS_FILE=os.path.join(T, "t.md"), AFTER_DEMO_POLL="0.5")
ENV.pop("CLAUDE_SESSION_PID", None)
PY = sys.executable


def M(*a, stdin=None, env=None):
	"""Run master.py with the arguments A; return (exit code, output)."""
	r = subprocess.run([PY, "-I", MASTER] + list(a), input=stdin, capture_output=True, text=True, env=env or ENV, timeout=600)
	return r.returncode, r.stdout + r.stderr


def sleeper(sec=60):
	"""Start a Python process that sleeps SEC seconds."""
	return subprocess.Popen([PY, "-c", "import time;time.sleep(%d)" % sec], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def load_master(env):
	"""Import master.py as a module (PROJECT/STATE from the process env, so set env first)."""
	os.environ.update(env)
	return tkit.load_path("master_under_test", MASTER)


m = load_master(ENV)
try:
	# keep-awake
	rc, out = M("caffeine", "1")
	ok(rc == 0, 'keep-awake: start')
	rc2, out2 = M("caffeine", "status")
	if not m.keepawake_argv(60):
		ok(rc2 == 0 and "caffeine: off" in out2 and not os.path.exists(os.path.join(STATE, "caffeine.json")),
		   "keep-awake: no-op without a system tool")
	else:
		ok(rc2 == 0 and "on until" in out2, "keep-awake: status on")
		pid = json.load(open(os.path.join(STATE, "caffeine.json")))["pid"]
		time.sleep(1.5)
		ok(subprocess.run([PY, "-I", "-c", "import importlib.util,sys\nsp=importlib.util.spec_from_file_location('m',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)\nsys.exit(0 if m.keepawake_alive(int(sys.argv[2])) else 1)", MASTER, str(pid)], env=ENV).returncode == 0,
		   "keep-awake: process alive and recognised")
		ok(M("caffeine", "stop")[0] == 0, "keep-awake: stop")
		time.sleep(2.5)
		ok(subprocess.run([PY, "-I", "-c", "import importlib.util,sys\nsp=importlib.util.spec_from_file_location('m',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)\nsys.exit(1 if m.alive(int(sys.argv[2])) else 0)", MASTER, str(pid)], env=ENV).returncode == 0,
		   "keep-awake: stopped")
	w = sleeper(3)
	done = os.path.join(T, "ran.txt")
	rc, out = M("after-demo", "--pid", str(w.pid), "echo ran> " + '"' + done + '"')
	ok(rc == 0 and "queued #1" in out, "after-demo queued")
	w.wait()
	for _ in range(300):
		if os.path.exists(done):
			break
		time.sleep(0.5)
	ok(os.path.exists(done), "after-demo watcher ran the command after the PID ended")
	time.sleep(2)
	ok("queue empty" in M("after-demo-list")[1], "after-demo queue empty afterwards")
finally:
	M("caffeine", "stop")
	shutil.rmtree(T, ignore_errors=True)
sys.exit(FAIL[0])
