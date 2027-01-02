#!/usr/bin/env python3
"""Settings merge, concurrent edits, migration and validation. Full setup runs in live-installer-setup."""
import atexit
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
KIT = SRC / "session-master-kit"
INSTALLER = Path(tkit.kit_path("installer", folder=KIT))
T = Path(tempfile.mkdtemp(prefix="kitinstmerge-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
HOME = T / "home"
(HOME / ".claude").mkdir(parents=True)
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "SESSION_MASTER", "MASTER_"))}
ENV.update(HOME=str(HOME), USERPROFILE=str(HOME), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")


ok = tkit.ok


def project(name):
	"""Create an empty project folder NAME (may contain spaces and Unicode) under the temp root and return its Path."""
	p = T / name
	p.mkdir(parents=True)
	return p


def backups(file):
	"""Return the kept copies of the settings FILE; a copy inside the project is a failure."""
	inside = list(Path(file).parent.glob("*.bak*"))
	ok(not inside, "no backup lies in the project", inside) if inside else None
	return [Path(p) for p in tkit.kept(file, "old")]


FOREIGN = {"permissions": {"allow": ["Bash(ls)"]}, "env": {"NAME": "Zoë"},
           "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo foreign-bash"}]},
                                    {"matcher": "Edit|Write|MultiEdit|Bash", "hooks": [{"type": "command", "command": "echo foreign-edit", "timeout": 3}]}],
                     "Stop": [{"hooks": [{"type": "command", "command": "echo foreign-stop"}]}]}}

# ---- 7. file changed between preview and write
inst = tkit.load_path("smk_installer_test", INSTALLER)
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
ok(f.read_bytes() == b'{"a": 9}\n' and [b.read_bytes() for b in backups(f)] == [b'{"a": 1}\n'], "_save_hooks writes and keeps one backup outside the project")
inst._save_hooks(f.resolve(), b'{"a": 9}\n', b'{"a": 10}\n')
ok(sorted(b.read_bytes() for b in backups(f)) == [b'{"a": 1}\n', b'{"a": 9}\n'], "an existing backup is not overwritten")

# ---- 11. pure helpers
tmpl = json.loads((KIT / "templates" / "hooks.claude.example.json").read_text(encoding="utf-8"))
merged = inst._merge_hooks({}, tmpl)
ok(inst._merge_hooks(json.loads(json.dumps(merged)), tmpl) == merged, "_merge_hooks twice equals once (idempotent)")
exact = merged["hooks"]["PreToolUse"][0]
echo = {"type": "command", "command": "echo session-master-kit/master.py hook", "timeout": 77}
settings = {"hooks": {"PreToolUse": [dict(exact, hooks=[deepcopy(echo)])]}}
ok(inst._merge_hooks(settings, tmpl)["hooks"]["PreToolUse"][0] == dict(exact, hooks=[echo] + exact["hooks"]),
   "an exact matcher keeps an echo mentioning a kit hook and adds the real hooks")
wide = deepcopy(merged)
group = wide["hooks"]["PreToolUse"][0]
group["matcher"] += "|Extra"
ok(inst._merge_hooks(deepcopy(wide), tmpl) == wide, "a wider matcher keeps one copy of each command")
gate = group["hooks"].pop()
group["hooks"][0]["timeout"] = 77
group["hooks"].insert(0, {"type": "command", "command": "echo session-master-kit/master.py hook"})
partial = deepcopy(wide)
partial["hooks"]["PreToolUse"][0]["hooks"][1]["command"] = "python session-master-kit/master.py hook"
wide["hooks"]["PreToolUse"].append(dict(merged["hooks"]["PreToolUse"][0], hooks=[gate]))
ok(inst._merge_hooks(partial, tmpl) == wide, "keep user hooks and options, refresh the wider command and add the missing gate at template scope")
for matcher in ("Edit|Write", group["matcher"] + ".*"):
	narrow = dict(group, matcher=matcher)
	pre = inst._merge_hooks({"hooks": {"PreToolUse": [deepcopy(narrow)]}}, tmpl)["hooks"]["PreToolUse"]
	ok(pre == [narrow] + merged["hooks"]["PreToolUse"], "keep a narrower or regex matcher separate: " + matcher)
for host, matchers in (("claude", (None, "", ".*", "*", "Edit|Write|MultiEdit|Read")),
                       ("codex", (None, ".*", "^(apply_patch|exec_command)$", "apply_patch|exec_command"))):
	template = json.loads((KIT / "templates" / ("hooks.%s.example.json" % host)).read_text(encoding="utf-8"))
	post = [h for g in template["hooks"]["PostToolUse"] for h in g["hooks"] if h["command"].endswith("post-hook")]
	for matcher in matchers:
		own = dict({} if matcher is None else {"matcher": matcher}, hooks=deepcopy(post))
		twice = inst._merge_hooks(inst._merge_hooks({"hooks": {"PostToolUse": [own]}}, template), template)
		count = sum(h["command"].endswith("post-hook") for g in twice["hooks"]["PostToolUse"] for h in g["hooks"])
		ok(count == 1, "%s: no second post-hook beside the matcher %r" % (host, matcher), count)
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

# Antigravity sync leaves the settings file of the retired program alone.
root = project("gemini upgrade")
inst.bind(SimpleNamespace(KIT_DIR=str(KIT)))
old = root / ".gemini/settings.json"
old.parent.mkdir()
old.write_bytes(b'{"hooks": {}}')
inst._sync_upgrade_hooks(str(root))
ok(old.read_bytes() == b'{"hooks": {}}' and not backups(old), "sync leaves .gemini/settings.json alone")

# Antigravity setup and upgrade both install the two PreInvocation hooks.
ag = root / ".agents/hooks.json"
ag.parent.mkdir()
tmpl = json.loads((KIT / "templates/hooks.antigravity.example.json").read_text(encoding="utf-8"))
fresh = inst._merge_hooks({}, tmpl)["session-master"]["PreInvocation"]
ok({inst._kit_hook_id(h["command"]) for h in fresh} == {("master.py", "prompt-hook"), ("main-context-hook.py", "")},
   "Antigravity setup includes both PreInvocation hooks")
original = {"session-master": {"PreInvocation": [dict(fresh[0], timeout=123), {"command": "custom"}]}, "other": 1}
raw = json.dumps(original).encode()
ag.write_bytes(raw)
cop = root / ".github/hooks/session-master.json"
cop.parent.mkdir(parents=True)
guard = {"type": "command", "bash": "sh session-master-kit/hook.sh hook", "timeoutSec": 77}
cop.write_bytes(json.dumps({"version": 1, "hooks": {"preToolUse": [guard, dict(guard, bash="custom", powershell="mine")]}}).encode())
inst._sync_upgrade_hooks(str(root), True)
ok(ag.read_bytes() == raw and not backups(ag), "Antigravity sync dry run is read-only")
inst._sync_upgrade_hooks(str(root))
guards = json.loads(cop.read_bytes())["hooks"]["preToolUse"]
template = json.loads((KIT / "templates/hooks.copilot.example.json").read_bytes())
with mock.patch.object(inst.PC, "is_windows", return_value=True):
	mixed = inst._merge_hooks({"hooks": {"preToolUse": [dict(guard, powershell="local")]}}, template)
	ok(mixed["hooks"]["preToolUse"][1] == {"type": "command", "powershell": "local", "timeoutSec": 77} and
	   mixed == inst._merge_hooks(deepcopy(mixed), template), "preserve the Windows half of a mixed hook once")
	win = inst._merge_hooks(json.loads(cop.read_bytes()), template)
	ok(win == inst._merge_hooks(deepcopy(win), template) and win["hooks"]["preToolUse"][:2] == [
	   {"type": "command", "exec": "cmd.exe", "args": ["/d", "/c", r"session-master-kit\hook.cmd", "hook"], "timeoutSec": 77},
	   dict(guard, bash="custom", powershell="mine")], "native Windows command, no duplicates, local options kept")
merged = json.loads(ag.read_bytes())
ok(merged["session-master"]["PreInvocation"] == original["session-master"]["PreInvocation"] + [fresh[1]] and merged["other"] == 1,
   "Antigravity sync adds the context hook alongside the prompt and custom hooks")
ok([inst._kit_hook_id(h["command"]) for h in merged["session-master"].get("SessionStart", [])] == [("master.py", "session-hook")],
   "Antigravity sync adds the SessionStart hook")
installed = ag.read_bytes()
inst._sync_upgrade_hooks(str(root))
ok(ag.read_bytes() == installed and [b.read_bytes() for b in backups(ag)] == [raw],
   "Antigravity sync backs up the original once and is idempotent")
stop = tmpl["session-master"]["Stop"]
ok(merged["session-master"].get("Stop") == stop, "Antigravity sync adds the Stop hook once")
ag.write_bytes(json.dumps({"session-master": {"Stop": [{"type": "command", "command": "my-stop"}]}}).encode())
for _ in range(2):
	inst._sync_upgrade_hooks(str(root))
ok([h["command"] for h in json.loads(ag.read_bytes())["session-master"]["Stop"]] == ["my-stop", stop[0]["command"]],
   "Antigravity sync keeps a Stop hook of the user and adds the kit's once")

# ---- 12. migrate: repath, invalid old config, --update-settings
P12 = project("migrate me")
tkit.copy_kit(P12 / "session-master-kit", KIT, skip=("__pycache__", ".state", ))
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
	r = subprocess.run([sys.executable, "-I", str(P12 / "session-master-kit" / "master.py"), "migrate", *args], capture_output=True, env=dict(ENV, CLAUDE_PROJECT_DIR=str(P12), SESSION_MASTER_PROJECT_DIR=str(P12)), cwd=str(P12), timeout=600)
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
tkit.copy_kit(P13 / "session-master-kit", KIT, skip=("__pycache__", ".state", ))
(P13 / "tools" / "session-master").mkdir(parents=True)
(P13 / "tools" / "session-master" / "session-master-config.json").write_text("{not json")
r = subprocess.run([sys.executable, "-I", str(P13 / "session-master-kit" / "master.py"), "migrate"], capture_output=True, env=dict(ENV, CLAUDE_PROJECT_DIR=str(P13), SESSION_MASTER_PROJECT_DIR=str(P13)), cwd=str(P13), timeout=600)
out = (r.stdout + r.stderr).decode("utf-8", "replace")
ok(r.returncode == 0 and "KEPT" in out and (P13 / "tools" / "session-master" / "session-master-config.json").read_text() == "{not json", "migrate keeps an invalid old config and says so: " + out[:160].strip())


def migration_result(dry):
	"""Capture migration actions and diagnostics without starting a command process."""
	with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
		code = inst.migrate(update_settings=True, dry=dry)
	return code, [line for line in out.getvalue().splitlines() if not line.startswith(("migrate --dry-run", "migrate: tools/", "next:"))]


for case, invalid in (("syntax", "{broken"), ("array", "[]")):
	root = project("preflight-" + case)
	kit = root / "session-master-kit"
	kit.mkdir()
	(kit / "master.py").write_text("# current")
	dest = kit / "session-master-config.json"
	dest.write_text(invalid)
	old = root / "tools" / "session-master"
	(old / "plugins").mkdir(parents=True)
	(old / "briefs").mkdir()
	(old / "plugins/p.py").write_text("# plugin")
	(old / "briefs/job.md").write_text("job")
	(old / "master.py").write_text("# old")
	(old / "session-master.json").write_text('{"keep": 1, "old": true}')
	(root / ".claude").mkdir()
	settings = root / ".claude/settings.json"
	settings.write_text('{"command": "tools/session-master/master.py hook"}')
	inst.bind(SimpleNamespace(PROJECT=str(root), STATE=str(root / "state"), KIT_DIR=str(kit),
	                          KIT_FOLDER=kit.name, CONFIG={}, P=inst._PM, _oneline=str))
	before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
	preview = migration_result(True)
	applied = migration_result(False)
	ok(preview == applied and applied[0] != 0 and dest.name in " ".join(applied[1]),
	   "dry run and apply both reject an invalid destination: " + invalid)
	ok(before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} and not (root / "state").exists(),
	   "failed preflight leaves all inputs in place without backups: " + invalid)
	dest.write_text('{keep: 2,}')
	preview = migration_result(True)
	applied = migration_result(False)
	ok(preview == applied and applied[0] == 0
	   and inst._PM.json5_load(dest) == {"keep": 2, "old": True, "schema": 1} and (kit / "briefs/job.md").is_file()
	   and (kit / "plugins/p.py").is_file() and "session-master-kit/master.py" in settings.read_text(),
	   "after repair, apply follows the preview and preserves destination keys: " + case)

legacy = old / "session-master.json"
legacy.write_text("[]")
settings.write_text('{"command": "tools/session-master/master.py hook"')
preview = migration_result(True)
applied = migration_result(False)
ok(preview == applied and applied[0] == 0 and sum(line.startswith("KEPT") for line in applied[1]) == 2
   and legacy.is_file() and legacy.read_text() == "[]" and "tools/session-master" in settings.read_text(),
   "both modes keep a non-object source and invalid hook settings")

# A case-only update must survive both pruning and removal of added files on recovery.
for prune in (False, True):
	root = project("case-" + str(prune))
	src, dest = root / "source", root / "kit"
	src.mkdir()
	dest.mkdir()
	(dest / "module.py").write_bytes(b"old")
	(src / "Module.py").write_bytes(b"new" if prune else b"old")
	insensitive = (dest / "Module.py").exists()
	inst.bind(SimpleNamespace(KIT_DIR=str(src), KIT_FOLDER="kit",
	                          P=SimpleNamespace(state_dir=lambda *args: str(root), load_config=lambda *args: {})))
	def reject_update(folder, payload):
		"""Check the staged spelling, then force automatic recovery."""
		ok("Module.py" in os.listdir(dest) and (dest / "Module.py").read_bytes() == (src / "Module.py").read_bytes()
		   and (not (insensitive or prune) or "module.py" not in os.listdir(dest)), "case-only update with prune=" + str(prune))
		return [("test", "simulate a failed check")]

	inst.M._submod = lambda name: SimpleNamespace(run=reject_update)
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		code = inst._install_checked(str(root), str(dest), prune, True, io.StringIO())
	ok(code == 1 and inst.kit_payload(dest) == ["module.py"] and (dest / "module.py").read_bytes() == b"old",
	   "recovery restores the old spelling and bytes with prune=" + str(prune))
	if prune:
		store = inst._previous_dir(str(root), str(dest))
		legacy = inst._keep_previous(store, str(dest), ["module.py"], ["Module.py"])
		with contextlib.redirect_stdout(io.StringIO()):
			inst._copy_kit(str(dest), retire=["module.py"])
		ok(inst.kit_payload(dest) == ["Module.py"], "retirement leaves the renamed file in place")
		problems = inst._restore_previous(store, str(dest), legacy)
		ok(not problems and inst.kit_payload(dest) == ["module.py"] and (dest / "module.py").read_bytes() == b"old",
		   "an older manifest listing the new spelling as added cannot remove the restored file")

shutil.rmtree(T, ignore_errors=True)
print("FAILS:", tkit.failures())
sys.exit(1 if tkit.failures() else 0)
