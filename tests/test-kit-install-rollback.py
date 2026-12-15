#!/usr/bin/env python3
"""Install self-test and rollback (any OS, Python 3.8+, stdlib only): an upgrade keeps one previous version, a kit that does not work
(module, command, hook, hook output, time limit, failed copy) puts the previous version back byte by byte with its file times, project
files stay, `--rollback`, `--no-self-test`, first install, same version, downgrade, --prune, a killed install, a file that cannot be
replaced, a restore that fails, two installs at once. Temporary kits and projects only.
Usage: python3 test-kit-install-rollback.py KIT_PROJECT_ROOT"""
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
V2 = source("v2", "2.0.0", {"newdir/added.txt": "new\n", "added_mod.py": '"""New module."""\nX = 1\n'})
ONLY_V1 = "gone_later.py"

# ---- 1. first install
P = project("proj one é")
rc, out = install(V1, P)
ok(rc == 0 and "self-test: the installed kit works" in out and version(P) == "1.0.0", "first install passes the self-test: " + out[-200:].strip())
ok(not stores() and not marker(P).exists(), "a first install keeps no previous version and leaves no marker")
(P / "session-master-kit" / "plugins").mkdir()
(P / "session-master-kit" / "plugins" / "mine.py").write_text("raise RuntimeError('the self-test must not load project plugins')\n")
(P / "session-master-kit" / "session-master-config.json").write_text('{"keep": true}\n')
(P / "session-master-kit" / "user-notes.txt").write_text("mine\n")
with open(str(P / "session-master-kit" / "ledger.py"), "a") as f:
	f.write("# local edit\n")

# ---- 2. broken versions: the previous version is back, byte by byte
before = snap(P)
BROKEN = [
	("syntax", "module ledger.py", {"append": {"ledger.py": "\ndef broken(:\n"}}),
	("import", "module provider_quota.py", {"append": {"provider_quota.py": "\nimport no_such_module_x\n"}}),
	("provider", "module providers/gemini.py", {"append": {"providers/gemini.py": "\nraise RuntimeError('x')\n"}}),
	("command", "command t-list", {"append": {"ledger.py": "\n\ndef t_list(*a, **k):\n\traise RuntimeError('no list')\n"}}),
	("hook-exit", "hook write-gate-hook.py", {"files": {"write-gate-hook.py": "import sys\nsys.stderr.write('no\\n')\nsys.exit(2)\n"}}),
	("hook-json", "hook reread-guard-hook.py", {"files": {"reread-guard-hook.py": "print('{\"a\": ')\n"}}),
	("hook-deny", "hook agent-brief-hook.py", {"files": {"agent-brief-hook.py": "print('{\"decision\": \"block\"}')\n"}}),
]
for name, check, change in BROKEN:
	kit = source("broken-" + name, "3.0.0", dict(change.get("files", {}), **{"newdir/deep/added.txt": "x"}), change.get("append"), remove=[])
	rc, out = install(kit, P)
	ok(rc == 1 and ("FAILED " + check) in out and "version 1.0.0 is back" in out, "%s: exit 1 and the failing check is named: %s" % (name, out[-400:].strip()))
	ok(snap(P) == before and not (P / "session-master-kit" / "newdir").exists(), "%s: the project is as before (files, times, no added file or folder)" % name)
ok(len(stores()) == 1, "one previous version is kept")
ok(LEDGER.read_text() == "{}\n" and [p.name for p in STATE.iterdir()] == [stores()[0].name], "the self-test leaves the ledger and the state folder alone")

# ---- 3. working upgrade, same version, rollback, downgrade
rc, out = install(V2, P)
m = json.loads((stores()[0] / "manifest.json").read_text(encoding="utf-8"))
ok(rc == 0 and version(P) == "2.0.0" and m["version"] == "1.0.0" and "added_mod.py" in m["added"], "upgrade: version 1.0.0 is kept: " + out[-200:].strip())
names = {r.replace(os.sep, "/") for r in m["files"]}
ok("ledger.py" in names and not {n for n in names if n.startswith(("plugins/", "briefs/", ".state/", "session-master-config", "user-notes"))},
   "the kept version has the kit files only: no plugin, configuration, state or user file")
(P / "session-master-kit" / "user-notes.txt").write_text("changed later\n")
rc, out = install(V2, P)
ok(rc == 0 and "self-test" not in out and json.loads((stores()[0] / "manifest.json").read_text(encoding="utf-8")) == m, "same version again: nothing to do, the previous version stays")
rc, out = install(V2, P, "--rollback", "--dry-run")
ok(rc == 0 and "would restore version 1.0.0" in out and version(P) == "2.0.0", "--rollback --dry-run only names the version: " + out.strip())
before_rb = dict(before, **{os.path.join("session-master-kit", "user-notes.txt"): None})
skills = {k for k in snap(P) if not k.startswith("session-master-kit" + os.sep)}
rc, out = install(P / "session-master-kit", P, "--rollback")
now = snap(P)
ok(rc == 0 and version(P) == "1.0.0" and "2.0.0 -> 1.0.0" in out, "--rollback of the installed kit itself: " + out.strip())
ok(all(now.get(k) == v for k, v in before_rb.items() if v) and set(now) - skills == set(before) - skills, "--rollback: old files with the local edit and old times, added files gone")
ok((P / "session-master-kit" / "user-notes.txt").read_text() == "changed later\n", "--rollback keeps a user file changed after the upgrade")
rc, out = install(V2, P, "--rollback")
ok(rc == 0 and snap(P) == now, "--rollback twice changes nothing")
install(V2, P)
rc, out = install(V1, P)
ok(rc == 0 and version(P) == "1.0.0" and json.loads((stores()[0] / "manifest.json").read_text(encoding="utf-8"))["version"] == "2.0.0", "downgrade: version 2.0.0 is kept")

# ---- 4. --no-self-test, --prune
bad = T / "src" / "broken-hook-exit" / "session-master-kit"
rc, out = install(bad, P, "--no-self-test")
ok(rc == 0 and version(P) == "3.0.0" and not marker(P).exists(), "--no-self-test installs without the test")
cached = stale_cache(P)
rc, out = install(V2, P, "--rollback")
ok(rc == 0 and version(P) == "1.0.0" and not cached.parent.exists(), "--rollback after --no-self-test; the compiled-code cache is empty")
before = snap(P)
cached = stale_cache(P)
rc, out = install(bad, P, "--prune")
ok(rc == 1 and not cached.parent.exists(), "a failed install empties the compiled-code cache")
ok(rc == 1 and {k: v for k, v in snap(P).items() if "pruned-" not in k} == before, "--prune with a failure: the moved files are back")

# ---- 5. first install that fails
Q = project("first")
rc, out = install(bad, Q)
ok(rc == 1 and list(Q.iterdir()) == [] and "the copied files were removed" in out, "failed first install leaves an empty project: " + out[-200:].strip())
(Q / "session-master-kit" / "plugins").mkdir(parents=True)
(Q / "session-master-kit" / "plugins" / "mine.py").write_text("# mine\n")
rc, out = install(bad, Q)
ok(rc == 1 and list(snap(Q)) == [os.path.join("session-master-kit", "plugins", "mine.py")], "failed first install keeps the plugins")
rc, out = install(V1, Q, "--rollback")
ok(rc == 2 and "no previous version" in out, "--rollback without a kept version: exit 2")
rc, out = install(V1, Q, "--rolback")
ok(rc == 2 and "usage" in out, "an unknown option is a usage error")

# ---- 6. a killed install, and parallel installs (in a child process with a patched replace function)
CHILD = ("import importlib.util,os,sys\nkit,proj,mode=sys.argv[1:4]\nsys.argv=['master.py']\n"
         "s=importlib.util.spec_from_file_location('smk_t',os.path.join(kit,'master.py'))\nM=importlib.util.module_from_spec(s)\nsys.modules['smk_t']=M\ns.loader.exec_module(M)\n"
         "I=M._submod('installer')\nreal=I.PC.replace_atomic\nn=[0]\n"
         "def rep(a,b,**k):\n n[0]+=1\n"
         " if mode=='kill' and n[0]>3: os._exit(9)\n"
         " if mode in ('busy','stuck') and os.path.basename(b)=='platform_compat.py': raise PermissionError(13,'file in use',b)\n"
         " if mode=='stuck' and n[0]>3 and os.path.basename(b)=='VERSION': raise PermissionError(13,'file in use',b)\n"
         " return real(a,b,**k)\n"
         "I.PC.replace_atomic=rep\n"
         "if mode=='hold':\n f=open(os.path.join(proj,'session-master-kit','.state','install.pending'),'a+'); assert M.lock_try(f)\n print('held',flush=True); sys.stdin.read(); sys.exit(0)\n"
         "print('pending before', M.install_pending(os.path.join(proj,'session-master-kit')))\n"
         "sys.exit(M.install_kit(proj))\n")


def child(kit, proj, mode):
	"""Install from KIT into PROJ in a child whose file replacement misbehaves as MODE says -> (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", "-c", CHILD, str(kit), str(proj), mode], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
	                   stderr=subprocess.STDOUT, env=ENV, timeout=300)
	return r.returncode, r.stdout.decode("utf-8", "replace")


# every file of this version differs from 1.0.0, so a kill after three files leaves a mix
V4 = source("v4", "4.0.0", {"added_mod.py": "X = 4\n"}, {f: "\n# 4\n" for f in ("archiver.py", "copies.py", "ledger.py", "platform_compat.py", "reporting.py")})
BAD4 = source("bad4", "4.1.0", {"added_mod.py": "X = 4\n"}, {f: "\n# 4\n" for f in ("archiver.py", "copies.py", "platform_compat.py")})
(BAD4 / "reporting.py").write_text("def broken(:\n")
before = snap(P)


def kit_part(proj):
	"""snap() of the kit folder without its .state folder (it holds the cache too; on Windows a locked file there cannot be read)."""
	return {k: v for k, v in snap(proj, ".state").items() if k.startswith("session-master-kit" + os.sep)}


old_kit = kit_part(P)
rc, out = child(V4, P, "kill")
ok(rc == 9 and kit_part(P) != old_kit and marker(P).stat().st_size > 0, "killed upgrade: mixed kit folder, the marker stays (exit %s)" % rc)
rc, out = child(BAD4, P, "none")
ok(rc == 1 and "pending before True" in out and kit_part(P) == old_kit and not marker(P).exists(), "a broken kit after the killed upgrade: the version before both is back: " + out[-300:].strip())
child(V4, P, "kill")
rc, out = install(V4, P, "--rollback")
ok(rc == 0 and kit_part(P) == old_kit and not marker(P).exists(), "--rollback after a killed upgrade")
child(V4, P, "kill")
rc, out = install(V4, P)
ok(rc == 0 and version(P) == "4.0.0" and json.loads((stores()[0] / "manifest.json").read_text(encoding="utf-8"))["version"] == "1.0.0", "the install again after the kill: complete, 1.0.0 stays the previous version")
install(V4, P, "--rollback")
R1 = project("killed first")
rc, out = child(V1, R1, "kill")
n = len(stores())
rc2, out = install(V1, R1)
ok(rc == 9 and rc2 == 0 and not marker(R1).exists() and install(V1, R1, "--rollback")[0] == 2 and len(stores()) == n, "killed first install: the next one completes it, the partial copy is not a previous version")

# ---- 7. a file that cannot be replaced (Windows: in use), and a restore that fails too
rc, out = child(V4, P, "busy")
ok(rc == 1 and "file in use" in out and "version 1.0.0 is back" in out and kit_part(P) == old_kit, "a file in use during the copy: the previous version is back: " + out[-300:].strip())
(P / "session-master-kit" / "VERSION").write_text("1.0.0\n")
old_kit = kit_part(P)
rc, out = child(V4, P, "stuck")
ok(rc == 3 and "VERSION" in out, "copy and restore with files in use: exit 3 (%s)" % rc)
install(V4, P, "--no-self-test")
(stores()[0] / "files" / "ledger.py").write_text("damaged\n")
rc, out = install(V4, P, "--rollback")
ok(rc == 3 and "damaged" in out and "ledger.py" in out and marker(P).stat().st_size > 0, "a restore that fails: exit 3, the files to copy by hand, the marker stays: " + out[-300:].strip())
rc, out = install(V1, P)
ok(rc == 0 and version(P) == "1.0.0" and not marker(P).exists(), "a later install completes the kit folder: " + out[-200:].strip())

(P / "session-master-kit" / ".state").mkdir(exist_ok=True)
holder = subprocess.Popen([sys.executable, "-I", "-c", CHILD, str(V1), str(P), "hold"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=ENV)
try:
	ok(holder.stdout.readline().strip() == b"held", "another install holds the kit folder")
	before = kit_part(P)
	rc, out = install(V2, P)
	ok(rc == 2 and "another install" in out and kit_part(P) == before, "two installs at once: the second is refused: " + out.strip())
finally:
	holder.communicate(timeout=30)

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

# ---- 9. the parts of the self-test on their own
check = M._submod("install_check")
sys.stdin = open(os.devnull)	# a hook script without a guard reads its event while it loads
ok(check.load_modules(str(V1)) == [], "every module of a good kit loads")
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

print("FAILS: %d" % fails)
sys.exit(1 if fails else 0)
