#!/usr/bin/env python3
"""Install self-test and rollback (any OS, Python 3.8+, stdlib only): an upgrade keeps one previous version, a kit that does not work
(module, command, hook, hook output, time limit, failed copy) puts the previous version back byte by byte with its file times, project
files stay, `--rollback`, `--no-self-test`, first install, same version, downgrade, --prune, a killed install, a file that cannot be
replaced, a restore that fails, two installs at once. Temporary kits and projects only.
Run via integration/run.py --only live-install-rollback"""
import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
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
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def source(name, version, files=None, append=None, remove=()):
	"""Make a kit checkout NAME with VERSION: FILES {path: text} replaced or added, APPEND {path: text} added at the end, REMOVE deleted."""
	kit = T / "src" / name / "session-master-kit"
	shutil.copytree(KIT, kit, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store", ".state"))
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


def install(kit, proj, *args):
	"""Run `master.py install PROJ ARGS` of the checkout KIT -> (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", str(kit / "master.py"), "install", str(proj)] + list(args), stdin=subprocess.DEVNULL,
	                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, timeout=300)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def project(name):
	"""Create an empty project folder NAME."""
	p = T / name
	p.mkdir()
	return p


def snap(proj, leave_out="pycache"):
	"""{path: (bytes, modification time)} of every file in the project PROJ, without the folders named LEAVE_OUT (the compiled-code cache)."""
	return {str(p.relative_to(proj)): (p.read_bytes(), p.stat().st_mtime_ns) for p in proj.rglob("*") if p.is_file() and leave_out not in p.parts}


def stale_cache(proj):
	"""Put a file into the compiled-code cache of PROJ's kit -> its path."""
	f = proj / "session-master-kit" / ".state" / "pycache" / "stale.bin"
	f.parent.mkdir(parents=True, exist_ok=True)
	f.write_bytes(b"old")
	return f


def version(proj):
	"""Installed VERSION text of PROJ, or None."""
	f = proj / "session-master-kit" / "VERSION"
	return f.read_text().strip() if f.is_file() else None


def stores():
	"""The kept previous versions in the state folder."""
	return sorted(STATE.glob("kit-previous-*")) if STATE.is_dir() else []


def marker(proj):
	"""Path of the pending-install marker of PROJ."""
	return proj / "session-master-kit" / ".state" / "install.pending"


V1 = source("v1", "1.0.0", {"gone_later.py": '"""Old module."""\n'})
# ---- 8. time limit: the check is named and its process is gone
os.environ.update({k: v for k, v in ENV.items() if k.startswith(("SESSION_MASTER", "MASTER_"))})
sys.argv = ["master.py"]
slow = source("slow", "5.0.0", {"reread-guard-hook.py": "import os, time\nopen(os.path.join(%r, 'pid'), 'w').write(str(os.getpid()))\ntime.sleep(600)\n" % str(T)})
# the module check ends at the same limit, so the sleeping file must not be loaded there
(slow / "reread-guard-hook.py").write_text("import sys\nif __name__ != '__main__':\n\tsys.exit(0)\n" + (slow / "reread-guard-hook.py").read_text())
spec = importlib.util.spec_from_file_location("smk_rollback_master", str(slow / "master.py"))
M = importlib.util.module_from_spec(spec)
sys.modules["smk_rollback_master"] = M
spec.loader.exec_module(M)
t = time.time()
res = M._submod("install_check").run(str(slow), M.kit_payload(str(slow)), limit=15)
ok([c for c, r in res] == ["hook reread-guard-hook.py"] and "time limit" in res[0][1] and time.time() - t < 60, "a hook that hangs fails at the time limit: %s" % res)
ok((T / "pid").is_file() and not M.alive(int((T / "pid").read_text())), "the hanging process was stopped")
ok(M._submod("install_check").run(str(V1), M.kit_payload(str(V1)), limit=0.001) != [], "no time at all is a failure, not a pass")


sys.exit(1 if fails else 0)
