#!/usr/bin/env python3
"""The entry file master.py puts its state into the folder named by SESSION_MASTER_DIR or by the variable of any supported provider (MASTER_DIR_ENVS),
never into the default folder below the home directory (only the side files of project files go there), and builds its project record after the providers registered those names.
Usage: python3 -I tests/default/test-kit-state-env.py [KIT_ROOT]"""
import os
import re
import sys
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
KIT = tkit.kit_dir(root=ROOT)
master = tkit.kit_path("master", ROOT)

# the variable names come from the provider modules, so a new provider is covered without a change here
names = ["SESSION_MASTER_DIR"]
for fn in sorted(os.listdir(os.path.join(KIT, "smk", "providers"))):
	if fn.endswith(".py"):
		for group in re.findall(r"^\s*MASTER_DIR_ENVS = \(([^)]*)\)", tkit.read(os.path.join(KIT, "smk", "providers", fn)), re.M):
			names += re.findall(r'"([A-Z_]+)"', group)
ok(len(names) >= 4 and "CLAUDE_MASTER_DIR" in names, "the provider modules name their state folder variables", names)

for name in names:
	proj = tkit.temp_project("kit-stateenv-")
	state = os.path.join(proj.tmp, "state-" + name.lower())
	home = proj.env["HOME"]
	env = tkit.clean_env(HOME=home, USERPROFILE=home, CLAUDE_PROJECT_DIR=proj.proj, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
	                     SESSION_MASTER_PID=str(os.getpid()), **{name: state})
	code, out, err = proj.run(master, "claim", "alpha", env=env)
	ok(code == 0 and out.startswith("MASTER = alpha"), "%s: claim runs" % name, out + err)
	ok(os.path.isdir(state) and os.listdir(state), "%s: the state is written into the named folder" % name, os.listdir(proj.tmp))
	default = os.path.join(home, ".cache", "claude-master")
	found = [os.path.relpath(os.path.join(b, f), default) for b, _, fs in os.walk(default) for f in fs]	# side files of project files have one place for all
	ok(all(f.startswith(os.path.join("machine", "files", "")) for f in found), "%s: no state is written to the default state folder" % name, found)

outside = tkit.temp_dir("kit-state-parent-")
with patch.dict(os.environ, HOME=outside, USERPROFILE=outside, SESSION_MASTER_STATE_ROOT=outside,
                SESSION_MASTER_DIR=outside, GEMINI_MASTER_DIR=outside, CODEX_MASTER_DIR=outside):
	proj = tkit.temp_project("kit-state-fallback-")
	env = dict(proj.env)
	env.pop("CLAUDE_MASTER_DIR")
	kit = tkit.copy_kit(os.path.join(proj.proj, "session-master-kit"), src=KIT)
	code, out, err = proj.run(os.path.join(kit, "master.py"), "claim", "alpha", env=env)
	default = os.path.join(env["HOME"], ".cache", "claude-master", "proj")
	ok(code == 0 and os.path.isfile(os.path.join(default, "project.json")), "fallback state stays inside the temporary project", out + err)
	ok(env["HOME"] == env["USERPROFILE"] and not os.listdir(outside), "the inherited home and state overrides are untouched")

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
