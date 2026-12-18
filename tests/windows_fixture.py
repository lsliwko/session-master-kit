"""Temporary project, process and result helpers for Windows platform tests."""
import atexit
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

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
src = ARGS[0] if ARGS else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
	r = subprocess.run([PY, "-I", MASTER] + list(a), input=stdin, capture_output=True, text=True, env=env or ENV, timeout=120)
	return r.returncode, r.stdout + r.stderr


def sleeper():
	"""Hold a Python child on a pipe until terminated."""
	p = subprocess.Popen([PY, "-c", "import sys;print('ready',flush=True);sys.stdin.read()"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
	assert p.stdout.readline().strip() == b"ready"
	return p


def load_master(env):
	"""Import master.py as a module (PROJECT/STATE from the process env, so set env first)."""
	os.environ.update(env)
	spec = importlib.util.spec_from_file_location("master_under_test", MASTER)
	m = importlib.util.module_from_spec(spec)
	sys.modules["master_under_test"] = m
	spec.loader.exec_module(m)
	return m
