#!/usr/bin/env python3
"""Session-master kit 9.10.0 plugin end-to-end tests, any OS (Python 3.12+, stdlib only). Follows the documented adoption steps in a
temp project with a temp HOME and real `python3 -I session-master-kit/master.py ...` calls (no mocks):
1 install + example plugins, 2 plugin commands / state files / claim and status-all lines, 3 hook mode deny -> toggle -> allow,
4 a custom plugin on events + brief pitfalls, 5 broken / incompatible / disabled plugins, 6 a forked command moved into a plugin,
7 kit upgrade keeps the plugins folder.
Usage: python3 test-kit-plugins-e2e.py KIT_FOLDER_OR_ZIP"""
import atexit
import hashlib, json, os, shutil, subprocess, sys, tempfile, time, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitplug-e2e-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
KIT = os.path.join(T, "kit")
if os.path.isdir(SRC):
	shutil.copytree(SRC, KIT, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
else:
	zipfile.ZipFile(SRC).extractall(KIT)
HOME = os.path.join(T, "home")
R = os.path.join(T, "repo")	# the project
os.makedirs(HOME)
os.makedirs(os.path.join(R, ".git"))
os.makedirs(os.path.join(R, ".claude"))
os.makedirs(os.path.join(R, "docs", "agent-status"))
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "MASTER_"))}
ENV.update(HOME=HOME, USERPROFILE=HOME, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
           PYTHONIOENCODING="utf-8")
M = os.path.join(R, "session-master-kit", "master.py")
PD = os.path.join(R, "session-master-kit", "plugins")
STATE = os.path.join(HOME, ".cache", "claude-master", "repo")	# documented default: ~/.cache/claude-master/<project folder name>/
CFG = os.path.join(R, ".claude", "session-master-config.json")


ok = tkit.ok


def run(*args, stdin=None):
	"""Run master.py ARGS (stdin STDIN); return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), input=stdin.encode() if stdin else None, stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=ENV, cwd=R, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace").replace("\r\n", "\n"), r.stderr.decode("utf-8", "replace")


def config(c):
	"""Write the config C."""
	with open(CFG, "w", encoding="utf-8") as f:
		json.dump(c, f, indent=1)


def sha(p):
	"""Return the SHA-256 of the file P."""
	with open(p, "rb") as f:
		return hashlib.sha256(f.read()).hexdigest()


def hook(tool, inp):	# the PreToolUse JSON Claude Code pipes into `master.py hook`
	"""Pipe a PreToolUse payload for TOOL and INP into `master.py hook`; return the result."""
	return run("hook", stdin=json.dumps({"session_id": "s1", "hook_event_name": "PreToolUse", "cwd": R, "tool_name": tool, "tool_input": inp}))


# ---- 1. fresh install (INSTRUCTIONS "Install into a project" + "Plugins"), add two fixture plugins, enable them
_r = subprocess.run([sys.executable, "-I", os.path.join(KIT, "session-master-kit", "master.py"), "install", R], stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, env=ENV, cwd=T, timeout=600)
ok(_r.returncode == 0 and os.path.isfile(M) and os.path.isfile(os.path.join(R, "session-master-kit", "templates", "brief-template.md")),
   "1 `master.py install PROJECT` (10.0.0) puts the kit into PROJECT/session-master-kit/ with templates/")
ok(sorted(os.listdir(PD)) == ["master_orchestrate.py", "project_checks.py"], "fresh install switches on master_orchestrate and project_checks")
os.remove(os.path.join(PD, "master_orchestrate.py"))	# the fixtures below are the plugins of this test
os.remove(os.path.join(PD, "project_checks.py"))
shutil.copy(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "plugins", "deploy_gate.py"), PD)
with open(os.path.join(PD, "probe.py"), "w", encoding="utf-8") as f:
	f.write('''"""Fixture plugin: one command with a state file, a claim line and a status line."""
import json
import os
version = "1.0.0"
requires = ">=9.10"
def register(api):
	path = api.state_path("probe.json")
	def line():
		return "probe: " + ("on" if os.path.exists(path) else "off")
	def command(args):
		if args == ["stop"]:
			if os.path.exists(path):
				os.remove(path)
			print("probe: stopped")
			return
		with open(path, "w") as fh:
			json.dump({"minutes": int(args[0]) if args else 60}, fh)
		print(line())
	api.command("probe", command, help="fixture command", args="[MINUTES|stop]")
	api.on_claim(line)
	api.on_status(line)
''')
os.remove(os.path.join(R, "session-master-kit", "session-master-config.json"))	# the settings of a new install would hide those below
BASE = {"plugins": {"enabled": ["probe", "deploy_gate"], "deploy_gate": {"folders": ["dist"]}}}
config(BASE)
rc, out, err = run("plugins")
ok(rc == 0 and "LOADED   probe 1.0.0" in out and "LOADED   deploy_gate 1.0.0" in out, "1 `plugins` lists both plugins as loaded with versions")
ok("folders: session-master-kit/plugins" in out, "1 default plugins folder is session-master-kit/plugins")
rc, out, err = run("plugins", "--check")
ok(rc == 0 and "plugins --check: OK" in out, "1 `plugins --check` exit 0")
# ---- 2. commands, state files, claim and status-all lines
rc, out, err = run("probe", "1")
probe_state = os.path.join(STATE, "plugins", "probe", "probe.json")
ok(rc == 0 and out.startswith("probe: on") and os.path.exists(probe_state), "2 plugin command runs; state file under <state>/plugins/probe/")
rc, out, err = run("claim", "e2e")
ok(rc == 0 and "[probe] probe: on" in out, "2 claim prints the plugin's claim line")
rc, out, err = run("status-all")
ok("[probe] probe: on" in out, "2 status-all prints the plugin's status line")
rc, out, err = run("probe", "stop")
ok(rc == 0 and "stopped" in out and not os.path.exists(probe_state), "2 probe stop clears the state")
rc, out, err = run("deploy-gate", "status")
ok(rc == 0 and "deploy gate closed (folders: dist)" in out, "2 deploy-gate status")
rc, out, err = run("deploy-gate", "open")
ok(rc == 0 and os.path.exists(os.path.join(STATE, "plugins", "deploy_gate", "open")), "2 deploy-gate open writes its flag under <state>/plugins/deploy_gate/")
rc, out, err = run("claim", "e2e")
ok("[deploy_gate] deploy gate is OPEN" in out, "2 claim prints the deploy_gate line while open")
rc, out, err = run("status-all")
ok("[deploy_gate] deploy gate is OPEN" in out, "2 status-all prints the deploy_gate line while open")
run("deploy-gate", "close")
# ---- 3. hook mode
target = os.path.join(R, "dist", "bundle.js")
rc, out, err = hook("Write", {"file_path": target, "content": "x"})
ok(rc == 2 and "BLOCKED (plugin): deploy_gate: deploy gate closed" in err, "3 hook: Write into the gated folder denied with the plugin's reason")
rc, out, err = hook("Bash", {"command": "rm -rf dist/old"})
ok(rc == 2, "3 hook: Bash write into the gated folder denied")
run("deploy-gate", "open")
rc, out, err = hook("Write", {"file_path": target, "content": "x"})
ok(rc == 0 and "BLOCKED" not in err, "3 hook: allowed after `deploy-gate open`")
run("deploy-gate", "close")
rc, out, err = hook("Write", {"file_path": target, "content": "x"})
ok(rc == 2, "3 hook: denied again after `deploy-gate close`")
# ---- 4. a custom plugin written by the user: events + brief pitfalls
with open(os.path.join(PD, "my_events.py"), "w", encoding="utf-8") as f:
	f.write('''"""Records selected lifecycle events."""
import json
version = "0.1.0"
requires = ">=9.10"
def register(api):
	path = api.state_path("events.jsonl")
	def rec(p):
		with open(path, "a") as fh:
			fh.write(json.dumps(dict(p)) + "\\n")
	for e in ("q_add", "q_answer", "t_add", "t_done", "agent_add", "agent_done"):
		api.on(e, rec)
	api.brief_pitfalls(lambda job, model, board: "Run the smoke test before reporting " + job + ".")
''')
config(dict(BASE, plugins=dict(BASE["plugins"], enabled=["probe", "deploy_gate", "my_events"])))
rc, out, err = run("plugins", "--check")
ok(rc == 0 and "LOADED   my_events 0.1.0" in out, "4 custom plugin loads after adding it to the enabled list")
run("q-add", "--title", "Colour", "--default", "a", "Which colour? (a) blue (b) red")
run("q-answer", "1", "blue")
run("t-add", "--title", "Ship", "ship the build")
run("t-done", "1", "shipped")
run("agent-add", "--from", "e2e", "job-e", "e2e job", "--status", "docs/agent-status/job-e.md")
run("agent-done", "job-e", "--tokens", "500", "--model", "haiku", "--kind", "sweep")
evp = os.path.join(STATE, "plugins", "my_events", "events.jsonl")
evs = [json.loads(l) for l in open(evp)] if os.path.exists(evp) else []
ok([e["event"] for e in evs] == ["q_add", "q_answer", "t_add", "t_done", "agent_add", "agent_done"], "4 events recorded in order (%s)" % [e.get("event") for e in evs])
ok(len(evs) == 6 and evs[0]["id"] == 1 and evs[0]["title"] == "Colour" and evs[1]["text"] == "blue" and evs[2]["title"] == "Ship"
   and evs[3]["text"] == "shipped" and evs[4]["agent"] == "job-e" and evs[5]["tokens"] == 500 and evs[5]["model"] == "haiku",
   "4 payloads carry the expected fields")
ok(all(e.get("time") for e in evs), "4 every payload has a time")
rc, out, err = run("brief", "e2ejob", "--no-register")
bt = open(os.path.join(R, "session-master-kit", "briefs", "e2ejob.md"), encoding="utf-8").read()
ok("- Run the smoke test before reporting e2ejob." in bt, "4 brief JOB contains the plugin's pitfall line")
# ---- 5. robustness
with open(os.path.join(PD, "broken_syntax.py"), "w") as f:
	f.write("def register(api)\n\tpass\n")
with open(os.path.join(PD, "future_only.py"), "w") as f:
	f.write('requires = ">=99"\ndef register(api):\n\tpass\n')
config(dict(BASE, plugins=dict({k: v for k, v in BASE["plugins"].items() if k != "enabled"}, disabled=["probe"])))
for args in (["version"], ["status"], ["status-all"], ["q-list"], ["t-list"], ["procs"], ["claim", "e2e"], ["deploy-gate", "status"]):
	rc, out, err = run(*args)
	ok(rc == 0, "5 `%s` still runs with a broken plugin in the folder" % " ".join(args))
rc, out, err = run("version")
ok(len([l for l in err.splitlines() if "broken_syntax" in l]) == 1 and "plugin broken_syntax: failed: SyntaxError" in err, "5 broken plugin: one stderr line with name + error")
rc, out, err = run("plugins")
ok("FAILED   broken_syntax" in out and "SyntaxError" in out, "5 plugins shows the syntax error as failed")
ok("SKIPPED  future_only" in out and "requires >=99" in out, "5 plugins shows the requires mismatch as skipped")
ok("DISABLED probe" in out and "LOADED   deploy_gate" in out and "LOADED   my_events" in out, "5 disabled plugin not loaded, the others keep working")
rc, out, err = run("probe", "1")
ok(rc != 0 and "probe: " not in out, "5 a disabled plugin's command is not available")
rc, out, err = hook("Write", {"file_path": target, "content": "x"})
ok(rc == 2, "5 deploy_gate hook still works next to broken plugins")
rc, out, err = run("plugins", "--check")
ok(rc == 1, "5 plugins --check exit 1 while a plugin is broken")
os.remove(os.path.join(PD, "broken_syntax.py"))
os.remove(os.path.join(PD, "future_only.py"))
# ---- 6. migration: a command of a forked master.py moves into a plugin
MC = tkit.master_source("\tif c is None:\n\t\tloader.plugin_report()", folder=os.path.dirname(M))	# the dispatch lives in the command table module
kit_master = open(MC, encoding="utf-8").read()
fork = kit_master.replace('\tif c is None:\n\t\tloader.plugin_report()', '\tif cmd == "release-note" and len(args) >= 2:\t# local fork command\n'
                          '\t\tprint("RELEASE NOTE: " + " ".join(args[1:]))\n\t\treturn\n\tif c is None:\n\t\tloader.plugin_report()', 1)
ok(fork != kit_master, "6 forked master.py prepared")
with open(MC, "w", encoding="utf-8") as f:
	f.write(fork)
rc_f, out_f, err_f = run("release-note", "fixed", "the", "build")
with open(MC, "w", encoding="utf-8") as f:	# back to the unmodified kit master_commands.py
	f.write(kit_master)
with open(os.path.join(PD, "release_note.py"), "w", encoding="utf-8") as f:
	f.write('version = "1.0.0"\nrequires = ">=9.10"\ndef register(api):\n\tdef cmd(args):\n'
	        '\t\tprint("RELEASE NOTE: " + " ".join(args))\n'
	        '\tapi.command("release-note", cmd, help="print a release note", args="TEXT", min_args=1)\n')
rc_p, out_p, err_p = run("release-note", "fixed", "the", "build")
ok(rc_f == 0 and out_f == "RELEASE NOTE: fixed the build\n", "6 fork command works in the forked master.py")
ok(rc_p == rc_f and out_p == out_f, "6 the plugin command gives the same output and exit code from the unmodified master.py")
ok(open(M, encoding="utf-8").read() == open(os.path.join(KIT, "session-master-kit", "master.py"), encoding="utf-8").read(), "6 master.py equals the kit copy")
# ---- 7. kit upgrade: copy a newer kit session-master-kit/ over the installed one
before = {n: sha(os.path.join(PD, n)) for n in os.listdir(PD) if n.endswith(".py")}
newer = os.path.join(T, "kit-newer")
shutil.copytree(KIT, newer)
with open(os.path.join(newer, "session-master-kit", "master.py"), "a", encoding="utf-8") as f:
	f.write("\n# newer kit build\n")
for p in (os.path.join(newer, "VERSION"), os.path.join(newer, "session-master-kit", "VERSION")):
	with open(p) as f:
		v = f.read().strip().split(".")
	with open(p, "w") as f:
		f.write("%s.%s.%d\n" % (v[0], v[1], int(v[2]) + 1))
_r = subprocess.run([sys.executable, "-I", os.path.join(newer, "session-master-kit", "master.py"), "install", R], stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, env=ENV, cwd=T, timeout=600)
ok(_r.returncode == 0 and b"plugins/, briefs/, configuration file kept" in _r.stdout, "7 `install` from the newer kit = upgrade (10.0.0)")
after = {n: sha(os.path.join(PD, n)) for n in os.listdir(PD) if n.endswith(".py")}
ok(before == after and "# newer kit build" in open(M, encoding="utf-8").read(), "7 kit upgrade replaced master.py and left the plugins folder untouched")
rc, out, err = run("plugins", "--check")
ok(rc == 0 and "LOADED   deploy_gate" in out and "LOADED   my_events" in out and "LOADED   release_note" in out, "7 plugins still load after the upgrade")
rc, out, err = run("release-note", "after", "upgrade")
ok(rc == 0 and "RELEASE NOTE: after upgrade" in out, "7 plugin command works after the upgrade")
shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
