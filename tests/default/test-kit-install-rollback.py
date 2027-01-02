#!/usr/bin/env python3
"""Installer self-test primitives. Complete installs run in live-install-transactions."""
import atexit
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock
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

os.environ.update({k: v for k, v in ENV.items() if k.startswith(("SESSION_MASTER", "MASTER_"))})
sys.argv = ["master.py"]
M = tkit.load_path("smk_rollback_master", str(V1 / "master.py"), register=True)
# ---- 9. the parts of the self-test on their own
check = M._submod("install_check")
sys.stdin = open(os.devnull)	# a hook script without a guard reads its event while it loads
ok(check.load_modules(str(V1)) == [], "every module of a good kit loads")
out = subprocess.check_output([sys.executable, "-I", str(V1 / "install_check.py"), str(V1)],
                              stdin=subprocess.DEVNULL, cwd=T, env=ENV, timeout=300)
ok(json.loads(out) == [], "the standalone installer check loads a clean package and prints only JSON")
probe = ("import sys, json; sys.path.insert(0, sys.argv[1]); import install_check; "
         "print(json.dumps(install_check.package_files(sys.argv[1])))")
out = subprocess.check_output([sys.executable, "-I", "-c", probe, str(V1)], cwd=T, env=ENV, timeout=300)
ok(json.loads(out) == check.package_files(str(V1)), "a cold import exposes the same installer checks as the master")
found = check.hook_commands(str(V1), M.kit_payload(str(V1)))
from smk.session.hook_calls import GUARDS, HOOKS  # noqa: E402  (the package of V1, loaded with its master.py)
ok({(HOOKS[n][0], tuple(HOOKS[n][1])) for n in GUARDS} <= {(s, tuple(a)) for s, a in found} and all((V1 / s).is_file() for s, _ in found),
   "the self-test finds the hooks of the templates, every guard among them: %s" % found)
loose = T / "loose"
(loose / "providers").mkdir(parents=True)
(loose / "master.py").write_text("X = 1\n")
(loose / "late.py").write_text("raise RuntimeError('late')\n")
(loose / "script.py").write_text("import sys\nsys.exit(0)\n")
(loose / "providers" / "base.py").write_text("B = 1\n")
(loose / "providers" / "one.py").write_text("from provider_base import B\n")
ok(check.load_modules(str(loose)) == [("late.py", "RuntimeError: late")], "a module that fails while it loads is named, a script that exits is not")
(loose / "master.py").write_text("raise ValueError('no')\n")
ok(check.load_modules(str(loose)) == [("master.py", "ValueError: no")], "a master.py that fails is the only cause named")
(loose / "late.py").write_text("def broken(:\n")
ok([n for n, r in check.load_modules(str(loose))] == ["late.py"], "a file that does not compile is the only cause named")
ok(check.hook_event("agent-brief-hook.py", [], "p")["tool_name"] == "Agent" and check.hook_event("codex-patch-hook.py", [], "p")["tool_name"] == "apply_patch"
   and check.hook_event("write-gate-hook.py", [], "p")["tool_name"] == "Bash", "each hook script gets an event of its tool")
ok(check._judge_hook("write-gate-hook.py", "{broken").startswith("invalid JSON") and check._judge_hook("write-gate-hook.py", "text") == ""
   and check._judge_hook("statusline.py", "{broken") == "" and check._judge_hook("write-gate-hook.py", '{"decision": "block"}').startswith("a harmless event"),
   "the output of a hook is judged: broken JSON and a block fail, plain text and the status line pass")

# ---- 10. the .smk/ folder of a first install that fails
installer = M._submod("installer")
with mock.patch.object(check, "LIMIT", -1), contextlib.redirect_stderr(io.StringIO()) as warning:
	ok(installer.install_kit(str(HOME), report_hooks=False) == 0 and (HOME / "session-master-kit/master.py").is_file()
	   and "kit-check --self-test" in warning.getvalue(), "an expired self-test keeps the install and gives the retry command")


def first_install(name, code, data=(), had=False):
	"""install_kit into a new project whose copy step writes .smk/ and DATA below it, then ends with CODE -> the files below .smk/, or None."""
	proj = T / name
	proj.mkdir()
	temp = proj / ".smk"
	if had:
		temp.mkdir()

	def step(dest, action):
		"""Write data into the folder the installer made, then run the step."""
		(temp / "tmp").mkdir(parents=True, exist_ok=True)
		for rel, text in ((".gitignore", "*\n"),) + tuple((r, "x") for r in data):
			(temp / rel).parent.mkdir(parents=True, exist_ok=True)
			(temp / rel).write_text(text)
		return code

	with mock.patch.object(installer, "_with_marker", step), contextlib.redirect_stdout(io.StringIO()):
		rc = installer.install_kit(str(proj), report_hooks=False)
	ok(rc == code, "%s: install_kit returns the code of its copy step: %s" % (name, rc))
	return sorted(p.relative_to(temp).as_posix() for p in temp.rglob("*") if p.is_file()) if temp.is_dir() else None


ok(first_install("fail-clean", 1) is None, "failed first install: the .smk/ it made is gone")
for name, rel in (("fail-file", "note"), ("fail-db", "db/code.sqlite"), ("fail-tmp", "tmp/x/y")):
	left = first_install(name, 1, (rel,))
	ok(left == sorted([".gitignore", rel]), "data written during a failed first install stays, with its .gitignore: %s" % left)
for code in (2, 3):
	ok(first_install("exit-%d" % code, code) == [".gitignore"], "exit %d (other install, incomplete kit folder) leaves .smk/ as it is" % code)
ok(first_install("had-smk", 1, had=True) == [".gitignore"], "a .smk/ that was there before stays")
bare = T / "bare" / ".smk"
(bare / "tmp").mkdir(parents=True)
installer._remove_empty_temp(str(bare))
ok(not bare.exists(), "an empty .smk/ without a .gitignore is removed")
late = T / "late" / ".smk"
(late / "tmp").mkdir(parents=True)
(late / ".gitignore").write_text("*\n")
real_rmdir = os.rmdir


def rmdir_after_a_write(path):
	"""Another process writes into .smk/ just before the folder itself is removed."""
	if Path(path) == late:
		(late / "later").write_text("x")
	real_rmdir(path)


with mock.patch.object(os, "rmdir", rmdir_after_a_write):
	installer._remove_empty_temp(str(late))
ok((late / "later").is_file() and (late / ".gitignore").is_file() and (late / ".gitignore").read_text() == "*\n",
   "a folder that cannot be removed stays hidden from git")

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
