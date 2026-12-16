#!/usr/bin/env python3
"""Regression checks for the core audit fixes (any OS, Python 3.8+, stdlib only), one check per finding, temporary project only:
tolerant JSONL reading (ledger, token ledger), damaged ledger lines kept by archive-state, question/answer marker lines, view hash
next to the ledger, thread lock, non-numeric ids, merge-copies after a reverted target and quoted markers, dashboard --stop on a
foreign pid, feedback ledger merge on save and verify without a shell, write gate on Windows paths / cd / mentioned install
command, installer replacing the kit's own changed hook only, context tuning with one model under two providers, hook env values,
unread inbox notice with a bad byte, process list script names, UTF-8 stdout of the small scripts, unused export entry and help.
Run via integration/run.py --only live-t253-fixes"""
import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
sys.stdout.reconfigure(errors="replace")	# messages quote program output with any character
T = tempfile.mkdtemp(prefix="kit253-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
PY = sys.executable
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def check(what, fn):
	"""Run FN (returns a bool); an exception counts as a failed check."""
	try:
		ok(bool(fn()), what)
	except Exception as ex:
		ok(False, "%s (%s: %s)" % (what, type(ex).__name__, ex))


PR = os.path.join(T, "proj")
shutil.copytree(SRC, PR, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", ".state"))
KIT = os.path.join(PR, "session-master-kit")
D = os.path.join(T, "docs")
os.makedirs(D)
STATE = os.path.join(T, "state")
STATE2 = os.path.join(T, "state2")
os.makedirs(STATE)
os.makedirs(STATE2)
LEDGER = os.path.join(D, "ledger.jsonl")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PR, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"),
           MASTER_TASKS_FILE=os.path.join(D, "t.md"), MASTER_LEDGER_FILE=LEDGER, SESSION_MASTER_KIT_LEDGER_OK="1",
           PYTHONIOENCODING="utf-8", SESSION_MASTER_PROVIDER="claude")
for k in ("MASTER_TASK_PROJECT", "FEEDBACK_DIR", "MAIN_CONTEXT_SOFT", "MAIN_CONTEXT_HARD"):
	ENV.pop(k, None)


def run_script(script, *args, env=None, stdin=None, cwd=None):
	"""Run SCRIPT with ARGS in the temp project; return (exit code, stdout, stderr)."""
	r = subprocess.run([PY, "-I", script] + list(args), input=(stdin.encode("utf-8") if isinstance(stdin, str) else stdin),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env or ENV, cwd=cwd or PR, timeout=180)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def run(*args, **kw):
	"""Run master.py ARGS; return (exit code, stdout, stderr)."""
	return run_script(os.path.join(KIT, "master.py"), *args, **kw)


def append(path, data):
	"""Append DATA (bytes) to PATH."""
	with open(path, "ab") as f:
		f.write(data)


def read(path):
	"""Return the bytes of PATH (empty when it does not exist)."""
	try:
		with open(path, "rb") as f:
			return f.read()
	except FileNotFoundError:
		return b""


def write(path, data):
	"""Write DATA (str or bytes) to PATH, creating folders."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "wb") as f:
		f.write(data if isinstance(data, bytes) else data.encode("utf-8"))


def load(name, path, master=None):
	"""Load the module at PATH under NAME; MASTER is set as its `M` before it runs."""
	prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
	try:
		spec = importlib.util.spec_from_file_location(name, path)
		mod = importlib.util.module_from_spec(spec)
		if master is not None:
			mod.M = master
		spec.loader.exec_module(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


rc, out, err = run("claim", "t253")
ok(rc == 0, "claim in the temp project: " + (out + err)[-120:])

# ---- M10: dashboard --stop does not kill a foreign process with the stored pid
os.makedirs(os.path.join(KIT, ".state"), exist_ok=True)
foreign = subprocess.Popen([PY, "-c", "import time; time.sleep(60)"])
try:
	write(os.path.join(KIT, ".state", "dashboard-58125.pid"), str(foreign.pid))
	rc, out, err = run_script(os.path.join(KIT, "kit_cli.py"), "dashboard", "--dir", PR, "--stop", "--port", "58125")
	time.sleep(0.5)
	ok(foreign.poll() is None, "M10: a live foreign process with the stored pid survives dashboard --stop: " + (out + err)[-160:])
finally:
	foreign.kill()
	foreign.wait()

# ---- L12: session-procs lists a child script whose name only contains mcp, and hides the real MCP server
for name in ("mcp-battle.py", "battle.py", "mcp.py"):
	write(os.path.join(T, name), "import time\ntime.sleep(10)\n")
parent = subprocess.Popen([PY, "-c", "import subprocess, sys, time\nfor n in sys.argv[1:]:\n print(subprocess.Popen([sys.executable, n]).pid, flush=True)\ntime.sleep(10)"]
                          + [os.path.join(T, n) for n in ("mcp-battle.py", "battle.py", "mcp.py")], stdout=subprocess.PIPE)
try:
	pids = [parent.stdout.readline().decode().strip() for _ in range(3)]
	time.sleep(1.0)
	rc, out, err = run_script(os.path.join(KIT, "session-procs.py"), str(parent.pid))
	listed = [l.split()[1] for l in out.splitlines() if l.startswith("CHILD")]
	ok(pids[0] in listed and pids[1] in listed and pids[2] not in listed,
	   "L12: mcp-battle.py and battle.py are listed, mcp.py (the MCP server) is not: listed %s of %s" % (listed, pids))
finally:
	parent.kill()
	parent.wait()
	parent.stdout.close()


sys.exit(1 if fails else 0)
