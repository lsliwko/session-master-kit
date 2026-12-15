#!/usr/bin/env python3
"""Installer and hook-merge edge cases (any OS, Python 3.8+, stdlib only).

`installer.py setup` over: a settings.json with foreign hooks, top-level keys and Unicode (kept, `.bak` made, merged hooks
added), invalid JSON and duplicate keys (refused, file untouched, no backup), a read-only settings folder (non-zero exit, file
untouched), repeated runs (idempotent hook list, no new backup), a stale file change between preview and write, a symlinked
settings file, an install killed half-way (rerun completes it, `--drift` clean), a project path with spaces and Unicode, and
`.mcp.json` merging. Also the pure helpers `_merge_hooks`, `_unique_object`, `_merge_mcp_entry`, and `migrate` with a repath of
config paths, an invalid old config and `--update-settings` that would produce invalid JSON.
Usage: python3 test-kit-installer-merge.py KIT_PROJECT_ROOT"""
import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SRC = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
KIT = SRC / "session-master-kit"
INSTALLER = KIT / "installer.py"
T = Path(tempfile.mkdtemp(prefix="kitinstmerge-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
HOME = T / "home"
(HOME / ".claude").mkdir(parents=True)
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "SESSION_MASTER", "MASTER_"))}
ENV.update(HOME=str(HOME), USERPROFILE=str(HOME), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def project(name):
	"""Create an empty project folder NAME (may contain spaces and Unicode) under the temp root and return its Path."""
	p = T / name
	p.mkdir(parents=True)
	return p


def setup(proj, *args, stdin=""):
	"""Run `installer.py setup PROJ ARGS` (provider claude); return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", str(INSTALLER), "setup", str(proj), "--provider", "claude", *args], input=stdin.encode(),
	                   capture_output=True, env=ENV, timeout=180)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def hook_commands(settings_path):
	"""Return the list of every hook command string in the settings file at SETTINGS_PATH."""
	data = json.loads(Path(settings_path).read_text(encoding="utf-8"))
	return [h.get("command") for ev in data.get("hooks", {}).values() for g in ev for h in g.get("hooks", [])]


def backups(folder):
	"""Return the sorted names of the `.bak` copies in FOLDER."""
	return sorted(p.name for p in Path(folder).glob("*.bak*"))


FOREIGN = {"permissions": {"allow": ["Bash(ls)"]}, "env": {"NAME": "Zoë"},
           "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo foreign-bash"}]},
                                    {"matcher": "Edit|Write|MultiEdit|Bash", "hooks": [{"type": "command", "command": "echo foreign-edit", "timeout": 3}]}],
                     "Stop": [{"hooks": [{"type": "command", "command": "echo foreign-stop"}]}]}}

# ---- 1. foreign hooks and keys survive; backup is byte-identical; kit hooks added once
P1 = project("proj one with spaces é")
sj = P1 / ".claude" / "settings.json"
sj.parent.mkdir()
orig = (json.dumps(FOREIGN, indent=4, ensure_ascii=False) + "\n").encode("utf-8")
sj.write_bytes(orig)
rc, out = setup(P1, "--yes")
ok(rc == 0, "setup over a settings.json with foreign hooks exits 0: " + out[-200:])
cmds = hook_commands(sj)
ok({"echo foreign-bash", "echo foreign-edit", "echo foreign-stop"} <= set(cmds), "foreign hook commands are kept")
ok(any("master.py" in (c or "") and "hook" in (c or "") for c in cmds), "kit hooks are merged in")
data = json.loads(sj.read_text(encoding="utf-8"))
ok(data["permissions"] == FOREIGN["permissions"] and data["env"] == {"NAME": "Zoë"}, "foreign top-level keys and Unicode values are kept")
bk = backups(sj.parent)
ok(len(bk) == 1 and (sj.parent / bk[0]).read_bytes() == orig, "exactly one backup, byte-identical to the original")
ok((P1 / "session-master-kit" / "master.py").is_file() and (P1 / "session-master-kit" / "VERSION").is_file(), "kit files installed into the project path with spaces and Unicode")
kit_version = (KIT / "VERSION").read_text().strip()
ok((P1 / "session-master-kit" / "VERSION").read_text().strip() == kit_version, "installed VERSION matches the kit")
r = subprocess.run([sys.executable, "-I", str(INSTALLER), "--drift", str(P1)], capture_output=True, env=ENV, timeout=60)
ok(r.returncode == 0, "--drift reports the fresh install as identical: " + r.stdout.decode()[:200])

# ---- 2. repeat run: idempotent
before = sj.read_bytes()
n_cmds = len(hook_commands(sj))
rc, out = setup(P1, "--yes")
ok(rc == 0 and "unchanged" in out, "second run reports unchanged: " + out[-200:])
ok(sj.read_bytes() == before and len(hook_commands(sj)) == n_cmds, "second run changes no byte and adds no hook")
ok(len(backups(sj.parent)) == 1, "second run makes no new backup")
rc, out = setup(P1, "--yes")
ok(rc == 0 and len(hook_commands(sj)) == n_cmds, "third run still idempotent")
dups = [c for c in hook_commands(sj) if c and "kit" in c and hook_commands(sj).count(c) > 1]
ok(not dups, "no kit hook command appears twice: " + str(dups[:2]))

# ---- 3. invalid JSON, duplicate keys, wrong shape: refused, untouched
for label, text in (("invalid JSON", b"{not json"), ("duplicate key", b'{"hooks": {}, "hooks": {}}'), ("array root", b"[]"),
                    ("hooks is a list", b'{"hooks": []}'), ("event is an object", b'{"hooks": {"PreToolUse": {}}}'),
                    ("group is a string", b'{"hooks": {"PreToolUse": ["x"]}}')):
	p = project("bad " + label.replace(" ", "-"))
	(p / ".claude").mkdir()
	(p / ".claude" / "settings.json").write_bytes(text)
	rc, out = setup(p, "--yes")
	ok(rc != 0 and "cannot merge" in out, f"{label}: refused with a clear message (exit {rc}): " + out[-120:].strip())
	ok((p / ".claude" / "settings.json").read_bytes() == text and not backups(p / ".claude"), f"{label}: file untouched and no backup")

# ---- 4. read-only settings folder
if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0:
	p = project("readonly")
	(p / ".claude").mkdir()
	s = p / ".claude" / "settings.json"
	s.write_bytes(orig)
	os.chmod(p / ".claude", 0o555)
	try:
		rc, out = setup(p, "--yes")
		ok(rc != 0, f"read-only .claude: exit code is non-zero ({rc})")
		ok("setup cancelled" in out or "cannot" in out.lower() or "Permission" in out, "read-only .claude: message names the failure: " + out[-160:].strip())
		ok(s.read_bytes() == orig, "read-only .claude: settings.json unchanged")
		ok(not list((p / ".claude").glob("*.tmp*")), "read-only .claude: no temporary file left")
	finally:
		os.chmod(p / ".claude", 0o755)
	rc, out = setup(p, "--yes")
	ok(rc == 0 and any("master.py" in (c or "") for c in hook_commands(s)), "after making the folder writable, rerun succeeds")
else:
	print("SKIP read-only settings folder (Windows or root)")

# ---- 5. dry-run and answers
p = project("dry")
rc, out = setup(p, "--dry-run")
ok(rc == 0 and not (p / "session-master-kit").exists() and not (p / ".claude").exists(), "--dry-run writes nothing")
rc, out = setup(p, stdin="n\n")
ok(rc == 1 and "Cancelled" in out and not (p / ".claude").exists() and not (p / "session-master-kit").exists(), "answer n: cancelled, nothing written")
rc, out = setup(p, stdin="")
ok(rc != 0 and not (p / ".claude" / "settings.json").exists(), "closed stdin without --yes does not apply changes (exit %d)" % rc)
rc, out = setup(p, stdin="y\n")
ok(rc == 0 and (p / ".claude" / "settings.json").is_file(), "answer y: applied")

# ---- 6. symlinked settings refused
if hasattr(os, "symlink") and os.name != "nt":
	p = project("linked")
	(p / ".claude").mkdir()
	target = T / "elsewhere.json"
	target.write_text("{}\n")
	os.symlink(target, p / ".claude" / "settings.json")
	rc, out = setup(p, "--yes")
	ok(rc != 0 and "linked" in out and target.read_text() == "{}\n", "symlinked settings.json is refused and the target is untouched")
else:
	print("SKIP symlinked settings (Windows)")

# ---- 7. file changed between preview and write
spec = importlib.util.spec_from_file_location("smk_installer_test", INSTALLER)
inst = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inst)
p = project("race")
f = p / "settings.json"
f.write_bytes(b'{"a": 1}\n')
changed_before = False
try:
	inst._save_hooks(f.resolve(), b'{"a": 2}\n', b'{"a": 3}\n')
except ValueError as ex:
	changed_before = "changed" in str(ex)
ok(changed_before and f.read_bytes() == b'{"a": 1}\n', "_save_hooks refuses when the file differs from what was previewed")
inst._save_hooks(f.resolve(), b'{"a": 1}\n', b'{"a": 9}\n')
ok(f.read_bytes() == b'{"a": 9}\n' and backups(p) == ["settings.json.bak"], "_save_hooks writes and keeps one .bak")
(p / "settings.json.bak").write_bytes(b"x")
inst._save_hooks(f.resolve(), b'{"a": 9}\n', b'{"a": 10}\n')
ok(len(backups(p)) == 2 and (p / "settings.json.bak").read_bytes() == b"x", "an existing .bak is not overwritten (timestamped copy added)")

# ---- 8. kill mid-install, rerun repairs
P8 = project("killed install")
code = ("import os,sys,importlib.util\n"
        "sys.argv=['installer.py','setup',%r,'--provider','claude','--yes']\n"
        "spec=importlib.util.spec_from_file_location('i',%r)\nm=importlib.util.module_from_spec(spec)\nspec.loader.exec_module(m)\n"
        "n=[0]\nreal=os.replace\n"
        "def die(a,b):\n n[0]+=1\n if n[0]>12: os._exit(9)\n real(a,b)\n"
        "os.replace=die\nsys.exit(m.cli())\n") % (str(P8), str(INSTALLER))
r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, env=ENV, timeout=180)
ok(r.returncode == 9, f"installer killed after 12 file replacements (exit {r.returncode})")
payload = [p_ for p_ in (P8 / "session-master-kit").rglob("*") if p_.is_file()]
ok(0 < len(payload) < len(inst.kit_payload(str(KIT))) + 50, "half-finished install has some files")
ok(any(".tmp-" in q.name for q in payload), "the kill left a temporary file behind")
ok(not (P8 / ".claude" / "settings.json").exists(), "killed before the hooks step: no settings.json written")
rc, out = setup(P8, "--yes")
ok(rc == 0 and (P8 / ".claude" / "settings.json").is_file(), "rerun after the kill completes: " + out[-150:].strip())
r = subprocess.run([sys.executable, "-I", str(INSTALLER), "--drift", str(P8)], capture_output=True, env=ENV, timeout=60)
leftovers = [l for l in r.stdout.decode().splitlines() if l.startswith("  ")]
ok(r.returncode == 0 and not leftovers, "after the rerun the install matches the kit, stray temporary files are gone: " + "; ".join(leftovers[:3]))

# ---- 9. install keeps project-owned files
P9 = project("owned")
(P9 / "session-master-kit" / "plugins").mkdir(parents=True)
(P9 / "session-master-kit" / "plugins" / "mine.py").write_text("# mine\n")
(P9 / "session-master-kit" / "session-master-config.json").write_text('{"keep": true}\n')
rc, out = setup(P9, "--yes")
ok(rc == 0 and (P9 / "session-master-kit" / "plugins" / "mine.py").read_text() == "# mine\n", "install keeps the project's plugins/")
ok(json.loads((P9 / "session-master-kit" / "session-master-config.json").read_text()) == {"keep": True}, "install keeps the project's configuration file")

# ---- 10. .mcp.json merge
P10 = project("mcp")
(P10 / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
rc, out = setup(P10, "--yes", "--mcp")
m = json.loads((P10 / ".mcp.json").read_text(encoding="utf-8"))
ok(rc == 0 and "other" in m["mcpServers"] and "session-master-search" in m["mcpServers"], "--mcp adds the search server and keeps the other one")
before = (P10 / ".mcp.json").read_bytes()
rc, out = setup(P10, "--yes", "--mcp")
ok(rc == 0 and (P10 / ".mcp.json").read_bytes() == before, "--mcp twice changes nothing")
(P10 / ".mcp.json").write_text('{"mcpServers": []}')
rc, out = setup(P10, "--yes", "--mcp")
ok(rc != 0 and "cannot merge" in out and (P10 / ".mcp.json").read_text() == '{"mcpServers": []}', "--mcp refuses a non-object mcpServers and leaves the file")
custom = {"mcpServers": {"session-master-search": {"command": "mine"}}}
ok(inst._merge_mcp_entry(json.loads(json.dumps(custom))) == custom, "_merge_mcp_entry keeps an existing session-master-search entry")

# ---- 11. pure helpers
tmpl = json.loads((KIT / "templates" / "hooks.claude.example.json").read_text(encoding="utf-8"))
merged = inst._merge_hooks({}, tmpl)
ok(inst._merge_hooks(json.loads(json.dumps(merged)), tmpl) == merged, "_merge_hooks twice equals once (idempotent)")
mixed = inst._merge_hooks(json.loads(json.dumps(FOREIGN)), tmpl)
pre = mixed["hooks"]["PreToolUse"]
ok(sum(1 for g in pre if g.get("matcher") == "Edit|Write|MultiEdit|Bash") == 1, "a group with the same matcher is extended, not duplicated")
ok(any(h.get("command") == "echo foreign-edit" and h.get("timeout") == 3 for g in pre for h in g["hooks"]), "foreign hook options (timeout) are not changed")
for bad in ([], "x", None):
	try:
		inst._merge_hooks(bad, tmpl)
		ok(False, f"_merge_hooks rejects settings {bad!r}")
	except ValueError:
		ok(True, f"_merge_hooks rejects settings {bad!r}")
try:
	inst._merge_hooks({"version": 99}, dict(tmpl, version=1))
	ok(False, "_merge_hooks rejects an incompatible version")
except ValueError:
	ok(True, "_merge_hooks rejects an incompatible version")
try:
	json.loads('{"a": 1, "a": 2}', object_pairs_hook=inst._unique_object)
	ok(False, "_unique_object rejects duplicate keys")
except ValueError:
	ok(True, "_unique_object rejects duplicate keys")
ok(json.loads('{"a": {"b": 1}, "c": [{"b": 2}]}', object_pairs_hook=inst._unique_object) == {"a": {"b": 1}, "c": [{"b": 2}]},
   "_unique_object keeps unique and repeated nested keys in different objects")

# ---- 12. migrate: repath, invalid old config, --update-settings
P12 = project("migrate me")
shutil.copytree(KIT, P12 / "session-master-kit", ignore=shutil.ignore_patterns("__pycache__", ".state"))
old = P12 / "tools" / "session-master"
(old / "plugins").mkdir(parents=True)
(old / "plugins" / "p.py").write_text("# plugin\n")
(old / "session-master-config.json").write_text(json.dumps({"tooling": {"briefs_dir": "tools/session-master/briefs"},
                                                           "paths": ["tools/session-master/x", "tools\\session-master\\y", "other/tools/session-master/z"],
                                                           "keep": "tools/session-master-extra"}))
(P12 / ".claude").mkdir()
hook = 'python3 tools/session-master/master.py hook'
(P12 / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": hook}]}]}}))


def migrate(*args):
	"""Run the installed master.py migrate with ARGS in project P12; return (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", str(P12 / "session-master-kit" / "master.py"), "migrate", *args], capture_output=True, env=dict(ENV, CLAUDE_PROJECT_DIR=str(P12), SESSION_MASTER_PROJECT_DIR=str(P12)), cwd=str(P12), timeout=120)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


rc, out = migrate("--dry-run")
ok(rc == 0 and (old / "plugins" / "p.py").exists() and (old / "session-master-config.json").exists(), "migrate --dry-run changes nothing")
rc, out = migrate()
ok(rc == 0 and (P12 / "session-master-kit" / "plugins" / "p.py").is_file() and not (old / "plugins" / "p.py").exists(), "migrate moves the plugin: " + out[-200:].strip())
cfg = json.loads((P12 / "session-master-kit" / "session-master-config.json").read_text())
ok(cfg["tooling"]["briefs_dir"] == "session-master-kit/briefs", "repath: a path into the old folder points into the kit folder")
ok(cfg["paths"][0] == "session-master-kit/x" and cfg["paths"][1] == "session-master-kit/y", "repath: both separators are rewritten")
ok(cfg["paths"][2] == "other/tools/session-master/z" and cfg["keep"] == "tools/session-master-extra", "repath: look-alike paths are not rewritten")
ok("tools/session-master/master.py" in (P12 / ".claude" / "settings.json").read_text(), "settings.json is only hinted without --update-settings")
rc, out = migrate("--update-settings")
ok(rc == 0 and "session-master-kit/master.py hook" in (P12 / ".claude" / "settings.json").read_text(), "--update-settings rewrites the hook path")
rc, out = migrate()
ok(rc == 0, "migrate twice is harmless (exit %d)" % rc)
P13 = project("migrate invalid")
shutil.copytree(KIT, P13 / "session-master-kit", ignore=shutil.ignore_patterns("__pycache__", ".state"))
(P13 / "tools" / "session-master").mkdir(parents=True)
(P13 / "tools" / "session-master" / "session-master-config.json").write_text("{not json")
r = subprocess.run([sys.executable, "-I", str(P13 / "session-master-kit" / "master.py"), "migrate"], capture_output=True, env=dict(ENV, CLAUDE_PROJECT_DIR=str(P13), SESSION_MASTER_PROJECT_DIR=str(P13)), cwd=str(P13), timeout=120)
out = (r.stdout + r.stderr).decode("utf-8", "replace")
ok(r.returncode == 0 and "KEPT" in out and (P13 / "tools" / "session-master" / "session-master-config.json").read_text() == "{not json", "migrate keeps an invalid old config and says so: " + out[:160].strip())

shutil.rmtree(T, ignore_errors=True)
print("FAILS:", fails)
sys.exit(1 if fails else 0)
