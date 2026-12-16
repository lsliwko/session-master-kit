#!/usr/bin/env python3
"""Claim re-owns the running agents of a restarted master: `adopt` sets the new session pid on non-final registry agents of the SAME
master name whose owner session is gone; agents of other owners and finished agents stay unchanged.
Usage: python3 -I test-kit-claim-reown.py [KIT_ROOT]"""
import atexit
import importlib.util, io, json, os, shutil, subprocess, sys, tempfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitreown-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ, STATE = os.path.join(TMP, "proj"), os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
shutil.copytree(ROOT / "session-master-kit", os.path.join(PROJ, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
for k in [k for k in os.environ if k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))]:
	del os.environ[k]
OLD = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
NEW = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
os.environ.update(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(NEW.pid), MASTER_NO_CAFFEINE="1",
                  MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_LEDGER_FILE=os.path.join(PROJ, "l.jsonl"))
spec = importlib.util.spec_from_file_location("kit_master_reown", os.path.join(PROJ, "session-master-kit", "master.py"))
M = importlib.util.module_from_spec(spec)
sys.modules["kit_master_reown"] = M
spec.loader.exec_module(M)
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	fails += not cond


def add(owner, name, pid):
	"""Register agent NAME of OWNER under session pid PID."""
	with redirect_stdout(io.StringIO()):
		M.agent_add(owner, name, "w", "docs/agent-status/%s.md" % name, me=pid)


add("MASTER A", "a1", OLD.pid)
add("MASTER B", "b1", OLD.pid)
add("MASTER A", "a2", OLD.pid)
os.makedirs(os.path.join(PROJ, "docs", "agent-status"), exist_ok=True)
open(os.path.join(PROJ, "docs", "agent-status", "a2.md"), "w").write("STATUS: DONE ok\n")
OLD.kill()
OLD.wait()
st = lambda n: M.agent_state(next(e for e in M.read_procs() if e.get("agent") == n))
ok(st("a1") == "ORPHANED" and st("b1") == "ORPHANED", "owner session gone: agents ORPHANED before the claim")
with redirect_stdout(io.StringIO()):
	live = M.adopt("MASTER A")
ok(st("a1") == "RUNNING", "same master name: agent re-owned, RUNNING")
ok(st("b1") == "ORPHANED", "other owner: stays ORPHANED")
ok(st("a2") == "DONE", "finished agent unchanged")
ok(next(e for e in M.read_procs() if e.get("agent") == "a1")["pid"] != OLD.pid, "new session pid set")
NEW.kill()
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if fails else 0)
