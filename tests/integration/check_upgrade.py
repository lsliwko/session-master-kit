#!/usr/bin/env python3
"""Upgrades from released versions: each one is taken from the kit's git tags, installed into a project with tasks, questions, a plugin
and a configuration, then upgraded with this checkout, used, and rolled back. Temporary folders only; SKIP without git or the tags."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import itlib
from itlib import Skip, TMP, KIT, ROOT, run, wrap

GIT_REPO = os.environ.get("SMK_GIT_REPO") or ROOT	# a checkout with the release tags, when ROOT is a copy without .git
RELEASES = ("9.10.2", "10.0.0", "10.8.1", "10.10.0")	# old folder layout, first root layout, releases with other state and settings
PLUGIN = '"""Project plugin."""\nPLUGIN = {"name": "mine", "version": "1.0", "requires": 1}\n\n\ndef register(api):\n\t"""Register nothing."""\n'
USER_SKILL = "project-authored instructions\n"


def _key(version):
	"""Sort key of a version text."""
	return tuple(int(n) for n in version.split("."))


def _tags():
	"""Released versions below the one of this checkout, oldest first."""
	if not shutil.which("git"):
		raise Skip("git not installed")
	rc, out = run(["git", "-C", GIT_REPO, "tag", "--list", "v*"])
	with open(os.path.join(KIT, "VERSION"), encoding="utf-8") as f:
		own = f.read().strip()
	found = [t[1:] for t in out.split() if re.match(r"v\d+\.\d+\.\d+$", t)] if rc == 0 else []
	found = sorted((v for v in found if _key(v) < _key(own)), key=_key)
	if not found:
		raise Skip("no release tags in %s (SMK_GIT_REPO names another checkout)" % GIT_REPO)
	return found, own


def _checkout(version, folder):
	"""Unpack the release VERSION into FOLDER -> its folder with master.py."""
	data = subprocess.run(["git", "-C", GIT_REPO, "archive", "--format=tar", "v" + version], stdout=subprocess.PIPE, check=True, timeout=60).stdout
	with tarfile.open(fileobj=io.BytesIO(data)) as tar:
		tar.extractall(folder)
	return os.path.join(folder, "tools" if version.startswith("9.") else "", "session-master" if version.startswith("9.") else "session-master-kit")


def _read(*parts):
	"""Text of a file, "" without one."""
	try:
		with open(os.path.join(*parts), encoding="utf-8") as f:
			return f.read()
	except OSError:
		return ""


def _write(text, *parts):
	"""Write TEXT to the file PARTS, creating its folder."""
	os.makedirs(os.path.dirname(os.path.join(*parts)), exist_ok=True)
	with open(os.path.join(*parts), "w", encoding="utf-8") as f:
		f.write(text)


def _upgrade(version):
	"""Install VERSION, use it, upgrade to this checkout, use that and roll back; return the detail text."""
	tags, own = _tags()
	version = version or tags[-1]
	if version not in tags:
		raise Skip("no tag v%s" % version)
	base = os.path.join(TMP, "upgrade-" + version)
	proj, old_layout = os.path.join(base, "project"), version.startswith("9.")
	source = _checkout(version, os.path.join(base, "src"))
	os.makedirs(os.path.join(proj, "docs"))
	os.makedirs(os.path.join(base, "home"))
	env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "SESSION_MASTER", "MASTER_"))}
	state = os.path.join(base, "machine-root", "project")
	env.update(HOME=os.path.join(base, "home"), USERPROFILE=os.path.join(base, "home"), SESSION_MASTER_DIR=state,
	           CLAUDE_MASTER_DIR=state, SESSION_MASTER_PROJECT_DIR=proj, CLAUDE_PROJECT_DIR=proj,
	           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")

	def master(kit, *args):
		"""Run `master.py ARGS` of the folder KIT in the project; the exit code must be 0."""
		rc, out = run([sys.executable, "-I", os.path.join(kit, "master.py")] + list(args), env=env, cwd=proj, timeout=120, stdin=b"")
		assert rc == 0 and "Traceback" not in out, "%s: master.py %s: exit %d %s" % (version, " ".join(args), rc, out[-500:])
		return out

	kit = os.path.join(proj, "session-master-kit")
	if old_layout:
		first = os.path.join(proj, "tools", "session-master")
		shutil.copytree(source, first)
	else:
		first = kit
		master(source, "install", proj)
	config = json.dumps({"push_limit_per_day": 7})
	config_name = "session-master.json" if old_layout else "session-master-config.json"
	_write(config, first, config_name)
	_write(PLUGIN, first, "plugins", "mine.py")
	master(first, "t-add", "--title", "First old task", "First old task: text")
	master(first, "t-add", "--title", "Second old task", "Second old task: text")
	master(first, "t-done", "2", "finished before the upgrade")
	master(first, "q-add", "--title", "An old question?", "An old question?")
	skills = [r for r in (os.path.join(".claude", "skills", "session-master-handover", "SKILL.md"),
	                      os.path.join(".gemini", "skills", "session-master-handover", "SKILL.md")) if os.path.isfile(os.path.join(proj, r))]
	before = {r: _read(proj, r) for r in skills}
	if len(skills) == 2:
		_write(USER_SKILL, proj, skills[1])
	hooks = os.path.join(proj, ".codex", "hooks.json")
	local = {"type": "command", "command": "project-stop"}
	stale = {"type": "command", "command": "python session-master-kit/master.py stop-hook", "timeout": 37}
	original = json.dumps({"hooks": {"Stop": [{"hooks": [local, stale]}]}})
	_write(original, hooks)

	# Use a private machine root for the new installer and its rollback, with no caller state override.
	env.pop("SESSION_MASTER_DIR")
	env.pop("CLAUDE_MASTER_DIR")
	env["SESSION_MASTER_STATE_ROOT"] = os.path.dirname(state)
	out = master(os.path.join(itlib.temp_project("source"), "session-master-kit"), "install", proj)
	assert "self-test: the installed kit works" in out, "%s: no self-test line: %s" % (version, out[-400:])
	registered = json.loads(_read(env["SESSION_MASTER_STATE_ROOT"], "machine", "projects.json"))
	assert [r["project"] for r in registered.values()] == [os.path.realpath(proj)], "Upgrade did not register the project"
	if old_layout:
		assert "OLDER INSTALL found" in out, "%s: the older install is not reported: %s" % (version, out[-400:])
		master(kit, "migrate")
	assert _read(kit, "VERSION").strip() == own, "%s: installed version is %r" % (version, _read(kit, "VERSION"))
	assert _read(kit, "plugins", "mine.py") == PLUGIN, "%s: the project plugin changed" % version
	settings = [_read(kit, n) for n in ("session-master-config.json", "session-master.json")]
	assert any('"push_limit_per_day": 7' in s for s in settings), "%s: the configuration is lost" % version
	mark = "Generated by session-master-kit %s;" % own
	canonical = os.path.join(".claude", "skills", "handover-session-master", "SKILL.md")
	assert mark in _read(proj, canonical), "%s: the takeover skill was not upgraded" % version
	if skills:
		assert not os.path.exists(os.path.join(proj, skills[0])), "%s: obsolete generated skill remains" % version
	if len(skills) == 2:
		assert _read(proj, skills[1]) == USER_SKILL, "%s: a user-authored skill was replaced" % version

	out = master(kit, "t-list")
	assert "First old task" in out and "Second old task" not in out, "%s: open tasks after the upgrade: %s" % (version, out[-400:])
	assert "An old question?" in master(kit, "q-list"), "%s: the open question is gone" % version
	out = master(kit, "t-add", "--title", "Task after the upgrade", "Task after the upgrade: text")
	assert "T3" in out, "%s: the task numbers do not continue: %s" % (version, out[-200:])
	master(kit, "t-done", "1", "finished after the upgrade")
	master(kit, "plugins", "--check")

	env.update(SESSION_MASTER_PROVIDER="gpt", SESSION_MASTER_PID=str(os.getpid()), SESSION_MASTER_NO_TASK_LOOP="1",
	           CODEX_HOME=os.path.join(env["HOME"], ".codex"), SMK_QUOTA_CACHE_ONLY="1", MASTER_NO_BUILD_CHECK="1")
	template = json.loads(_read(kit, "templates", "hooks.codex.example.json"))["hooks"]
	master(kit, "claim", "upgrade")
	refreshed = _read(hooks)
	events = json.loads(refreshed)["hooks"]
	expected = dict(template["Stop"][0]["hooks"][0], timeout=37)
	assert events["Stop"] == [{"hooks": [local, expected]}], "%s: stale command or lost project hook or timeout" % version
	assert events["PreToolUse"] == template["PreToolUse"], "%s: missing hooks after upgrade" % version
	assert _read(hooks + ".bak") == original, "%s: missing original hook settings" % version
	master(kit, "claim", "recheck")
	assert _read(hooks) == refreshed, "%s: repeat claim changed hooks" % version
	for owner, result in (("upgrade", "refreshed"), ("recheck", "unchanged")):
		report = master(kit, "inbox", "--full", "--for", owner)
		assert "master-hooks" in report and "hooks.json: " + result in report, "%s: missing %s hook report" % (version, result)
	if old_layout:
		return "%s -> %s: install, migrate, state, plugin, configuration, skills, hooks" % (version, own)

	out = master(kit, "install", proj, "--rollback")
	assert _read(kit, "VERSION").strip() == version, "%s: not back after --rollback: %s" % (version, out[-300:])
	if skills:
		assert _read(proj, skills[0]) == before[skills[0]], "%s: --rollback left the newer takeover skill" % version
		assert not os.path.exists(os.path.join(proj, canonical)), "%s: --rollback left both skills" % version
	out = master(kit, "t-list")
	assert "Task after the upgrade" in out and "First old task" not in out, "%s: the older version does not read the state: %s" % (version, out[-400:])
	return "%s -> %s: install, state, plugin, configuration, skills, hooks, rollback" % (version, own)


CHECKS = [("upgrade_from_previous", wrap(lambda: _upgrade("")))]
CHECKS += [("upgrade_from_" + v.replace(".", "_"), wrap(lambda v=v: _upgrade(v))) for v in RELEASES]
