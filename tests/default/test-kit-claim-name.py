#!/usr/bin/env python3
"""`claim` rejects an option-like NAME (`claim --help`, `claim -h`) with its help text instead of taking the master lock under it.
Usage: python3 -I test-kit-claim-name.py [KIT_ROOT]"""
import atexit
import shutil
import os, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitclaimname-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ, STATE = os.path.join(TMP, "proj"), os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))}
ENV.update(CLAUDE_SESSION_PID=str(os.getpid()), CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
           MASTER_LEDGER_FILE=os.path.join(PROJ, "l.jsonl"))
MASTER = tkit.kit_path("master", folder=tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), str(ROOT / "session-master-kit")))	# a copy: the kit takes its own checkout for the project, which would be written


ok = tkit.ok


def run(*args):
	"""Run master.py with ARGS in the isolated project; return (exit code, output)."""
	p = subprocess.run([sys.executable, "-I", MASTER] + list(args), env=ENV, cwd=PROJ, capture_output=True, text=True, timeout=300)
	return p.returncode, p.stdout + p.stderr


for bad in ("--help", "-h"):
	code, out = run("claim", bad)
	ok(code == 0 and "claim NAME" in out and "MASTER = " + bad not in out, "claim %s prints the help of claim" % bad)
	code, out = run("who")
	ok(bad not in out, "claim %s took no lock" % bad)
code, out = run("claim", "kit-test-master")
ok(code == 0 and "MASTER = kit-test-master" in out, "claim with a plain NAME still claims")
print("claim-name: %s" % ("PASS" if not tkit.failures() else "FAIL %d" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)
