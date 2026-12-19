#!/usr/bin/env python3
"""Real install, validation, rollback, downgrade, partial copy and recovery scenarios."""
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
upgraded = snap(P)
guide = os.path.join("session-master-kit", "UPGRADE-1.0.0-2.0.0.md")
before_rb[guide] = upgraded[guide]  # Project upgrade history survives rollback with its original timestamp.
skills = {k for k in upgraded if not k.startswith("session-master-kit" + os.sep)}
rc, out = install(P / "session-master-kit", P, "--rollback")
now = snap(P)
ok(rc == 0 and version(P) == "1.0.0" and "2.0.0 -> 1.0.0" in out, "--rollback of the installed kit itself: " + out.strip())
ok(all(now.get(k) == v for k, v in before_rb.items() if v) and set(now) - skills == set(before_rb) - skills, "--rollback: old files and upgrade notes keep their contents and times, added modules gone")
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
         "I=M._submod('installer')\nreal=I.PC.replace_atomic\nn=[0]\nbad=[]\n"
         "def rep(a,b,**k):\n n[0]+=1\n"
         " if mode=='kill' and n[0]>3: os._exit(9)\n"
         " if mode=='busy' and os.path.basename(b)=='platform_compat.py': raise PermissionError(13,'file in use',b)\n"
         " if mode=='stuck' and os.path.basename(b)=='VERSION': bad.append(1); raise PermissionError(13,'file in use',b)\n"
         " if mode=='stuck' and bad and os.path.basename(b)=='ledger.py': raise PermissionError(13,'file in use',b)\n"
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
guide = os.path.join("session-master-kit", "UPGRADE-1.0.0-4.0.0.md")
old_kit[guide] = kit_part(P)[guide]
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

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
