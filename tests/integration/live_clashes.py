#!/usr/bin/env python3
"""Clashes between sessions and between projects on one machine, each with a real second party (processes, files of two projects):
a nested session of another provider (session id), parallel writers of the Claude settings file, Codex / Gemini CLI / Claude sessions
of projects with nested or look-alike folders, the guard hook during an install, and `~` in the settings path.
Usage: python3 -I tests/integration/live_clashes.py [KIT_ROOT]"""
import atexit
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KIT = os.path.join(ROOT, "session-master-kit")
TMP = os.path.realpath(tempfile.mkdtemp(prefix="kit308-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
HOME = os.path.join(TMP, "home")
os.makedirs(HOME)
for _k in list(os.environ):
	if _k.startswith(("SESSION_MASTER", "CLAUDE", "CODEX", "GEMINI", "ANTIGRAVITY", "OPENAI_SESSION", "MASTER_")):
		del os.environ[_k]
os.environ.update(HOME=HOME, USERPROFILE=HOME, SESSION_MASTER_DIR=os.path.join(TMP, "state"))
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	fails += not cond


def load(name, filename):
	"""Load the kit file FILENAME as the module NAME."""
	spec = importlib.util.spec_from_file_location(name, os.path.join(KIT, filename))
	mod = importlib.util.module_from_spec(spec)
	sys.modules[name] = mod
	spec.loader.exec_module(mod)
	return mod


Q = load("kit308_quota", "provider_quota.py")
P = Q.P


def write(path, text):
	"""Write TEXT to PATH (creating folders) and return PATH."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(text)
	return path


def jl(*records):
	"""Return the JSON lines of RECORDS."""
	return "".join(json.dumps(r) + "\n" for r in records)


# 6. the guard hook retries while an install replaces the kit
kit = os.path.join(TMP, "proj", "session-master-kit")
shutil.copytree(KIT, kit, ignore=shutil.ignore_patterns("__pycache__", ".state", "*.pyc"))
flag = os.path.join(TMP, "fail.flag")
hooks = os.path.join(kit, "master_hooks.py")
with open(hooks, encoding="utf-8") as f:
	src = f.read()
src = src.replace('	"""Reason why the built-in rules block this tool call (protected files, file locks, master-only commands), else None."""\n',
                  '	"""Test patch."""\n	if os.path.exists(%r):\n		raise RuntimeError("kit files are being replaced")\n	return "BLOCKED by the patched rule"\n' % flag, 1)
with open(hooks, "w", encoding="utf-8") as f:
	f.write(src)
marker = os.path.join(kit, ".state", "install.pending")
penv = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "CLAUDE", "MASTER_"))}
penv.update(SESSION_MASTER_DIR=os.path.join(TMP, "hookstate"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": os.path.join(TMP, "proj", "x.txt")}, "session_id": "s"})


def run_hook():
	"""Run the installed kit's guard hook with the Write payload; return its output."""
	r = subprocess.run([sys.executable, "-I", os.path.join(kit, "master.py"), "hook"], input=payload, env=penv, cwd=os.path.join(TMP, "proj"),
	                   capture_output=True, text=True, timeout=60)
	return r.stdout + r.stderr


run_hook()	# the first run of a new kit copy compiles every module; it is not timed
open(flag, "w").close()
t0 = time.time()
out = run_hook()
ok("BLOCKED" not in out and time.time() - t0 < 5, "6 no install pending: a failing hook still fails open at once (%.1f s)" % (time.time() - t0))
write(marker, "installing")
waiter = subprocess.Popen([sys.executable, "-c", "import os,sys,time; time.sleep(1.0); os.unlink(sys.argv[1])", flag])
out = run_hook()
waiter.wait()
ok("BLOCKED by the patched rule" in out, "6 install pending: the hook is run again until the kit is whole, then blocks")
os.unlink(marker)


sys.exit(1 if fails else 0)
