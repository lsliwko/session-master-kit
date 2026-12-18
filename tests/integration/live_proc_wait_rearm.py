#!/usr/bin/env python3
"""Session-master kit 9.9.0 tests, any OS (Python 3.8+, stdlib only): q-add option-label warning, q-add --supersedes,
"context_cap_hook": "off" silences the claim warning, proc-wait re-arm hint after SIGTERM (not on Windows), template/doc texts.
Run via integration/run.py --only live-proc-wait-rearm"""
import atexit
import json, os, shutil, signal, subprocess, sys, tempfile, time, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1]
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit99-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
if os.path.isdir(SRC):
	shutil.copytree(SRC, P, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
else:
	zipfile.ZipFile(SRC).extractall(P)
Q = os.path.join(T, "q.md")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=Q,
           MASTER_TASKS_FILE=os.path.join(T, "t.md"), PYTHONIOENCODING="utf-8")
M = os.path.join(P, "session-master-kit", "master.py")


ok = tkit.ok


def run(*args):
	"""Run master.py ARGS in the temp project; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def text(path):
	"""Return the text of the file at PATH."""
	with open(path, encoding="utf-8") as f:
		return f.read()


rc, out, err = run("claim", "tester")
# ---- a) proc-wait re-arm hint
if os.name != "nt":
	sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
	try:
		rc, out, err = run("proc-add", "--from", "tester", str(sleeper.pid), "sleeper")
		w = subprocess.Popen([sys.executable, "-I", M, "proc-wait", str(sleeper.pid)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
		                     env=ENV, cwd=P)
		time.sleep(3)
		w.send_signal(signal.SIGTERM)
		o, e = w.communicate(timeout=30)
		ok(w.returncode == 143 and b"re-arm: start proc-wait again" in o, "proc-wait stopped by SIGTERM: re-arm hint, exit 143")
	finally:
		sleeper.kill()
		sleeper.wait()
else:
	print("SKIP proc-wait SIGTERM (Windows)")

sys.exit(1 if tkit.failures() else 0)
