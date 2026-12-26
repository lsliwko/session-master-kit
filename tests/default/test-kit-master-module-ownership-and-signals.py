#!/usr/bin/env python3
"""The five cuts that prepared master.py for its split, checked in the modules of smk/: plugin signals without a host, take_lock apart from the claim hints,
the registered list of built-in commands, registry file and module-level values in their owner modules, no `__file__` in the service modules.
Usage: python3 -I tests/default/test-kit-master-module-ownership-and-signals.py [KIT_ROOT]"""
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
KIT = tkit.kit_dir(root=ROOT)

# cut 1: signals do nothing without a host, and call the registered functions with their arguments
sig = tkit.load_path("kit_signals", os.path.join(KIT, "smk", "base", "signals.py"))
seen = []
ok(sig.emit("x", a=1) is None and sig.show("claim") is None and sig.lines("claim") == [], "signals without a host do nothing")
sig.register(event=lambda e, **f: seen.append((e, f)), show=lambda k: seen.append(("show", k)), lines=lambda k, *a, **o: [k, a, o])
sig.emit("x", a=1)
sig.show("status")
ok(seen == [("x", {"a": 1}), ("show", "status")], "emit and show reach the registered host", seen)
ok(sig.lines("pitfalls", "job", prefix=False) == ["pitfalls", ("job",), {"prefix": False}], "lines passes arguments and options")

SERVICE = ("session", "agents", "pluginhost", "hooks", "cli")


def module_text(rel):
	"""Source text of the module smk/REL.py of the kit folder."""
	return tkit.kit_text("smk/" + rel + ".py", ROOT)


def service_modules():
	"""Relative names (package/module) of every module of the service packages."""
	return sorted("%s/%s" % (pkg, n[:-3]) for pkg in SERVICE for n in os.listdir(os.path.join(KIT, "smk", pkg)) if n.endswith(".py") and n != "__init__.py")


# the service modules name the signals, not the plugin host, and never __file__ (the kit folder comes from the entry file)
for rel in service_modules():
	text = module_text(rel)
	if rel.split("/")[0] in ("session", "agents"):
		ok(not re.search(r"\bplugin_(event|print|lines)\(", text), "%s calls the plugin host only through signals" % rel)
	uses = [l for l in text.splitlines() if "__file__" in l]
	if rel not in ("session/shared_queue", "agents/mailbox"):	# one sends its own source to the remote machine, one runs itself as a hook
		ok(not uses, "%s does not use __file__" % rel, uses)

# cut 2: take_lock writes the lock without the hints; claim prints them
proj = tkit.temp_project("kit-cuts61-")
master = os.path.join(tkit.copy_kit(os.path.join(proj.proj, "session-master-kit"), KIT), "master.py")	# a claim writes the host settings beside the kit
code, out, err = proj.run(master, "claim", "alpha")
ok(code == 0 and out.startswith("MASTER = alpha"), "claim prints the MASTER line", out + err)
ok("def take_lock(" in module_text("session/master_lock"), "session.master_lock has take_lock")
ok(not re.search(r"def claim\([^)]*session_id", module_text("cli/claim")), "claim has no session_id branch")

# cut 3: the plugin host asks the registered function for the built-in commands (a plugin may not take their names)
text = module_text("pluginhost/loader")
ok(not re.search(r"\bBUILTIN_COMMANDS\b", text), "pluginhost.loader does not read BUILTIN_COMMANDS")
code, out, err = proj.run(master, "plugins")
ok(code == 0, "plugins runs", out + err)

# cut 4 + 5: registry file and module-level values live in their owner modules, nowhere else
OWNERS = {"session/running": ("PROCS = ", "def read_procs(", "def write_procs(", "def agent_project("),
          "session/home": ("STATE_DIR = STATE", "TOOLING = {"), "session/processes": ("def command_rows(",)}
for rel, defs in OWNERS.items():
	for name in defs:
		ok(name in module_text(rel), "%s defines %s" % (rel, name.strip(" =({")))
pattern = re.compile(r"^(PROCS|STATE_DIR|TOOLING) = |^def (read_procs|write_procs|agent_project|command_rows)\(", re.M)
for rel in service_modules():
	if rel not in OWNERS:
		ok(not pattern.search(module_text(rel)), rel + " does not define them")
code, out, err = proj.run(master, "procs")
ok(code == 0, "procs reads the registry", out + err)
print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
