#!/usr/bin/env python3
"""`claim` rejects an option-like NAME (`claim --help`, `claim -h`) with its help text instead of taking the master lock under it.
Usage: python3 -I test-kit-claim-name.py [KIT_ROOT]"""
import atexit
import shutil
import os, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="kitclaimname-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ, STATE = os.path.join(TMP, "proj"), os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))}
ENV.update(CLAUDE_SESSION_PID=str(os.getpid()), CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
           MASTER_LEDGER_FILE=os.path.join(PROJ, "l.jsonl"))
MASTER = str(ROOT / "session-master-kit" / "master.py")
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	fails += not cond


def run(*args):
	"""Run master.py with ARGS in the isolated project; return (exit code, output)."""
	p = subprocess.run([sys.executable, "-I", MASTER] + list(args), env=ENV, cwd=PROJ, capture_output=True, text=True, timeout=60)
	return p.returncode, p.stdout + p.stderr


for bad in ("--help", "-h"):
	code, out = run("claim", bad)
	ok(code == 0 and "claim NAME" in out and "MASTER = " + bad not in out, "claim %s prints the help of claim" % bad)
	code, out = run("who")
	ok(bad not in out, "claim %s took no lock" % bad)
code, out = run("claim", "kit-test-master")
ok(code == 0 and "MASTER = kit-test-master" in out, "claim with a plain NAME still claims")
print("claim-name: %s" % ("PASS" if not fails else "FAIL %d" % fails))
sys.exit(1 if fails else 0)
