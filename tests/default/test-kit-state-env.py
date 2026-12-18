#!/usr/bin/env python3
"""The entry file master.py puts its state into the folder named by SESSION_MASTER_DIR or by the variable of any supported provider (MASTER_DIR_ENVS),
never into the default folder below the home directory, and builds its project record after the providers registered those names.
Usage: python3 -I tests/default/test-kit-state-env.py [KIT_ROOT]"""
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
KIT = tkit.kit_dir(root=ROOT)
master = tkit.kit_path("master", ROOT)

# the variable names come from the provider modules, so a new provider is covered without a change here
names = ["SESSION_MASTER_DIR"]
for fn in sorted(os.listdir(os.path.join(KIT, "providers"))):
	if fn.endswith(".py"):
		for group in re.findall(r"^\s*MASTER_DIR_ENVS = \(([^)]*)\)", tkit.read(os.path.join(KIT, "providers", fn)), re.M):
			names += re.findall(r'"([A-Z_]+)"', group)
ok(len(names) >= 4 and "CLAUDE_MASTER_DIR" in names, "the provider modules name their state folder variables", names)

for name in names:
	proj = tkit.temp_project("kit-stateenv-")
	state = os.path.join(proj.tmp, "state-" + name.lower())
	home = os.path.join(proj.tmp, "home")
	os.makedirs(home)
	env = tkit.clean_env(HOME=home, USERPROFILE=home, CLAUDE_PROJECT_DIR=proj.proj, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
	                     SESSION_MASTER_PID=str(os.getpid()), **{name: state})
	code, out, err = proj.run(master, "claim", "alpha", env=env)
	ok(code == 0 and out.startswith("MASTER = alpha"), "%s: claim runs" % name, out + err)
	ok(os.path.isdir(state) and os.listdir(state), "%s: the state is written into the named folder" % name, os.listdir(proj.tmp))
	default = os.path.join(home, ".cache", "claude-master")
	ok(not os.path.exists(default), "%s: nothing is written to the default state folder" % name, os.listdir(default) if os.path.isdir(default) else "")

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
