"""Hold the notes lock while a real self-test process attempts to write."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F

F.build()
os.environ.update(F.ENV)
sys.path.insert(0, F.KIT)
import platform_compat as PCm
TMP = F.TMP

# ---- D16: self-test and master_notes share one lock ----
lockdir = os.path.join(F.STATE, "plugins", "master_notes")
os.makedirs(lockdir, exist_ok=True)
held = open(os.path.join(lockdir, "master-notes-ledgers.lock"), "a+")
PCm.lock_ex(held)
code = ("import sys\nsys.path.insert(0, %r)\nimport provider_self_test as T\nT.run_throttled([], [], %r, %r, force=True)\n") % (
	F.KIT, os.path.join(TMP, "n2.jsonl"), F.STATE)
blocked = False
try:
	subprocess.run([sys.executable, "-I", "-c", code], timeout=3, capture_output=True)
except subprocess.TimeoutExpired:
	blocked = True
finally:
	PCm.lock_un(held)
	held.close()
assert blocked, "D16 the provider self-test waits for the lock the master_notes plugin holds"
