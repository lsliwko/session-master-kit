#!/usr/bin/env python3
"""Verify that the installer stops a hanging self-test hook in a temporary project.
Run via integration/run.py --only live-install-rollback"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
KIT = SRC / "session-master-kit"
T = Path(tempfile.mkdtemp(prefix="kitinstroll-")).resolve()
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
HOME, STATE = T / "home", T / "state"
HOME.mkdir()
LEDGER = T / "ledger.jsonl"
LEDGER.write_text("{}\n")
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "SESSION_MASTER", "MASTER_"))}
ENV.update(HOME=str(HOME), USERPROFILE=str(HOME), SESSION_MASTER_DIR=str(STATE), MASTER_LEDGER_FILE=str(LEDGER), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")


ok = tkit.ok


def source(name, version, files=None, append=None, remove=()):
	"""Make a kit checkout NAME with VERSION: FILES {path: text} replaced or added, APPEND {path: text} added at the end, REMOVE deleted."""
	kit = T / "src" / name / "session-master-kit"
	tkit.copy_kit(kit, KIT, skip=("__pycache__", ".DS_Store", ".state", ))
	(kit / "VERSION").write_text(version + "\n")
	for rel, text in (files or {}).items():
		(kit / rel).parent.mkdir(parents=True, exist_ok=True)
		(kit / rel).write_text(text, encoding="utf-8")
	for rel, text in (append or {}).items():
		with open(str(kit / rel), "a", encoding="utf-8") as f:
			f.write(text)
	for rel in remove:
		(kit / rel).unlink()
	return kit


V1 = source("v1", "1.0.0", {"gone_later.py": '"""Old module."""\n'})
# ---- 8. time limit: the check is named and its process is gone
os.environ.update({k: v for k, v in ENV.items() if k.startswith(("SESSION_MASTER", "MASTER_"))})
sys.argv = ["master.py"]
slow = source("slow", "5.0.0", {"reread-guard-hook.py": "import os, time\nopen(os.path.join(%r, 'pid'), 'w').write(str(os.getpid()))\ntime.sleep(600)\n" % str(T)})
# the module check ends at the same limit, so the sleeping file must not be loaded there
(slow / "reread-guard-hook.py").write_text("import sys\nif __name__ != '__main__':\n\tsys.exit(0)\n" + (slow / "reread-guard-hook.py").read_text())
M = tkit.load_path("smk_rollback_master", str(slow / "master.py"), register=True)
t = time.time()
res = M._submod("install_check").run(str(slow), M.kit_payload(str(slow)), limit=90)
ok([c for c, r in res] == ["hook reread-guard-hook.py"] and "time limit" in res[0][1] and time.time() - t < 450, "a hook that hangs fails at the time limit: %s" % res)
ok((T / "pid").is_file() and not M.alive(int((T / "pid").read_text())), "the hanging process was stopped")
ok(M._submod("install_check").run(str(V1), M.kit_payload(str(V1)), limit=0.001) != [], "no time at all is a failure, not a pass")


sys.exit(1 if tkit.failures() else 0)
