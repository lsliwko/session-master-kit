#!/usr/bin/env python3
"""Settings merge, concurrent edits, migration and validation. Full setup runs in live-installer-setup."""
import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SRC = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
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


def backups(folder):
	"""Return the sorted names of the `.bak` copies in FOLDER."""
	return sorted(p.name for p in Path(folder).glob("*.bak*"))


FOREIGN = {"permissions": {"allow": ["Bash(ls)"]}, "env": {"NAME": "Zoë"},
           "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo foreign-bash"}]},
                                    {"matcher": "Edit|Write|MultiEdit|Bash", "hooks": [{"type": "command", "command": "echo foreign-edit", "timeout": 3}]}],
                     "Stop": [{"hooks": [{"type": "command", "command": "echo foreign-stop"}]}]}}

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
