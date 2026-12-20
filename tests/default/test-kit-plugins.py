#!/usr/bin/env python3
"""Session-master kit 9.10.0 plugin tests, any OS (Python 3.8+, stdlib only): discovery and load order, broken / incompatible /
disabled / not-enabled plugins, command registration and name clashes, claim/status lines, lifecycle events with read-only payloads,
brief pitfalls, hook decisions (deny wins), config sections, state paths, `plugins` and `plugins --check`, the example plugins.
Usage: python3 test-kit-plugins.py KIT_FOLDER_OR_ZIP"""
import atexit
import json, os, shutil, subprocess, sys, tempfile, time, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitplug-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
if os.path.isdir(SRC):
	shutil.copytree(SRC, P, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
else:
	zipfile.ZipFile(SRC).extractall(P)
STATE = os.path.join(T, "state")
ENV = tkit.fixture_env(T, SESSION_MASTER_PROVIDER="claude", CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
                       MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"),
                       MASTER_TASKS_FILE=os.path.join(T, "t.md"), SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8")
M = os.path.join(P, "session-master-kit", "master.py")
PD = os.path.join(P, "session-master-kit", "plugins")
os.makedirs(PD, exist_ok=True)
CFG = os.path.join(P, ".claude", "session-master-config.json")


ok = tkit.ok


def run(*args, stdin=None, env=None):
	"""Run master.py ARGS; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), input=stdin.encode() if stdin else None, stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=env or ENV, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def plugin(name, body):
	"""Write a plugin module NAME with the source BODY into the plugin folder."""
	with open(os.path.join(PD, name + ".py"), "w", encoding="utf-8") as f:
		f.write(body)


def config(c):
	"""Write the config C to the project config file."""
	with open(CFG, "w", encoding="utf-8") as f:
		json.dump(c, f)


def events():
	"""Return the events recorded by the first plugin."""
	try:
		with open(os.path.join(STATE, "plugins", "a_first", "events.jsonl"), encoding="utf-8") as f:
			return [json.loads(l) for l in f if l.strip()]
	except OSError:
		return []


def order():
	"""Return the plugin call order recorded in order.txt."""
	try:
		return open(os.path.join(STATE, "order.txt")).read().split()
	except OSError:
		return []


COMMON = ("import json, os, sys\n"
          "def _order(api):\n"
          "\tos.makedirs(api.state_dir, exist_ok=True)\n"
          "\topen(os.path.join(api.state_dir, 'order.txt'), 'a').write(api.name + '\\n')\n")
plugin("a_first", '"""First test plugin."""\n' + COMMON + '''version = "1.2.3"
requires = ">=9.10, <99"
def register(api):
	_order(api)
	ev_path = api.state_path("events.jsonl")
	def rec(p):
		ro = False
		try:
			p["x"] = 1
		except TypeError:
			ro = True
		with open(ev_path, "a") as f:
			f.write(json.dumps(dict(p, readonly=ro), default=str) + "\\n")
	for e in ("agent_add", "agent_done", "proc_add", "proc_end", "q_add", "q_answer", "t_add", "t_done", "handover_check"):
		api.on(e, rec)
	def cmd(args):
		print("first-cmd args=%s config=%s other=%s api=%s" % (",".join(args), json.dumps(api.config()), json.dumps(api.config("shared")), api.version))
		api.log("ran", "first-cmd")
		return 3 if args[:1] == ["fail"] else 0
	api.command("first-cmd", cmd, help="test command", args="[ARGS]")
	api.command("shared-cmd", lambda a: print("shared from a_first"), help="clash test")
	api.command("need-two", lambda a: print("two ok"), args="X Y", min_args=2)
	api.command("boom", lambda a: 1 / 0)
	api.on_claim(lambda: ["first claim line", "second claim line"])
	api.on_status(lambda: "first status line")
	api.brief_pitfalls(lambda job, model, board: "PLUGIN PITFALL for %s (%s)" % (job, model))
	def hook(tool, inp, data):
		if tool in ("Read", "Write"):
			return ("allow", "a_first allows " + tool)
		return None
	api.hook_check(hook)
''')
plugin("b_broken", COMMON + "raise RuntimeError('broken on purpose')\n")
plugin("c_clash", COMMON + '''version = "0.1"
def register(api):
	_order(api)
	api.command("claim", lambda a: print("should never run"))
	api.command("results", lambda a: print("should never run"))
	api.command("c-cmd", lambda a: print("c-cmd ran"))
''')
plugin("d_old", COMMON + '''requires = ">=99.0"
def register(api):
	_order(api)
''')
plugin("e_disabled", COMMON + '''def register(api):
	_order(api)
''')
plugin("f_deny", COMMON + '''def register(api):
	_order(api)
	def hook(tool, inp, data):
		if tool == "Write" and "secret" in (inp.get("file_path") or ""):
			return {"decision": "deny", "reason": "secret folder"}
	api.hook_check(hook)
	api.on_claim(lambda: 1 / 0)
	api.on("q_add", lambda p: 1 / 0)
''')
plugin("g_dupcmd", COMMON + '''def register(api):
	_order(api)
	api.command("shared-cmd", lambda a: print("shared from g_dupcmd"))
''')
plugin("h_badevent", COMMON + '''def register(api):
	_order(api)
	api.command("h-cmd", lambda a: print("must not exist"))
	api.on("no_such_event", lambda p: None)
''')
plugin("i_noregister", COMMON + "x = 1\n")
plugin("_helper", "raise RuntimeError('helper modules are not plugins')\n")
config({"plugins": {"disabled": ["e_disabled"], "a_first": {"k": "v"}, "shared": {"s": 1}}})

# ---- discovery, load order, isolation
rc, out, err = run("version")
ok(rc == 0 and out.strip() == open(os.path.join(P, "VERSION")).read().strip(), "broken plugins never break a built-in command")
ok("plugin b_broken: failed: RuntimeError" in err and "broken on purpose" not in err, "only the plugin and exception type are reported")
ok(len([l for l in err.splitlines() if "b_broken" in l]) == 1, "broken plugin: exactly one line")
ok("plugin d_old: skipped: requires >=99.0" in err, "requires mismatch: skipped with a message")
ok("plugin c_clash: command 'claim' refused: a built-in master.py command has this name" in err, "built-in name clash refused with a clear message")
ok("plugin c_clash: command 'results' refused: a built-in master.py command has this name" in err, "built-in `results` (dispatched in master_tooling) cannot be replaced by a plugin")
ok("plugin g_dupcmd: command 'shared-cmd' refused: already registered by plugin a_first" in err, "clash between plugins: first by name keeps it")
ok("plugin h_badevent: failed: ValueError: unknown event" in err and "no_such_event" not in err, "invalid event omitted from diagnostics")
ok("plugin i_noregister: failed: TypeError: no register(api) function" in err, "plugin without register(): failed")
ok("_helper" not in err, "files starting with _ are not loaded")
ok(order() == ["a_first", "c_clash", "f_deny", "g_dupcmd", "h_badevent"], "load order by name; disabled and incompatible plugins never registered (%s)" % order())
ok(not os.path.exists(os.path.join(PD, "__pycache__")), "no __pycache__ written into the plugin folder")
# ---- commands
rc, out, err = run("first-cmd", "x", "y")
ok(rc == 0 and "first-cmd args=x,y" in out, "plugin command runs with its arguments")
ok('config={"k": "v"}' in out and 'other={"s": 1}' in out, "api.config(): own section and a named section")
ok("api=11.0.0" in out, "api.version is the plugin API version (11.0.0)")
rc, out, err = run("first-cmd", "fail")
ok(rc == 3, "plugin command return value is the exit code")
rc, out, err = run("c-cmd")
ok(rc == 0 and "c-cmd ran" in out, "plugin with a refused command keeps its other commands")
rc, out, err = run("shared-cmd")
ok("shared from a_first" in out, "shared-cmd belongs to the first plugin")
rc, out, err = run("h-cmd")
ok(rc != 0 and "must not exist" not in out, "commands of a plugin that failed in register() are rolled back")
rc, out, err = run("need-two", "x")
ok(rc == 2 and "usage: master.py need-two X Y" in err, "min_args: short usage error, exit 2")
rc, out, err = run("boom")
ok(rc == 1 and "plugin a_first: command boom failed: ZeroDivisionError" in err, "exception in a plugin command: one line, exit 1")
rc, out, err = run("--help")
ok("Plugin commands:" in out + err and "first-cmd [ARGS]   # test command (plugin a_first)" in out + err, "help lists plugin commands")
ok(os.path.exists(os.path.join(STATE, "plugins", "a_first", "plugin.log")) and "ran first-cmd" in open(os.path.join(STATE, "plugins", "a_first", "plugin.log")).read(),
   "api.log writes the plugin log under the state dir")
# ---- claim / status lines
rc, out, err = run("claim", "tester")
ok(rc == 0 and "MASTER = tester" in out, "claim works with plugins")
ok("[a_first] first claim line" in out and "[a_first] second claim line" in out, "on_claim lines printed by claim")
ok("plugin f_deny: on_claim failed: ZeroDivisionError" in err, "exception in on_claim reported, claim continues")
rc, out, err = run("status")
ok("[a_first] first status line" in out, "on_status lines printed by status")
rc, out, err = run("status-all")
ok("[a_first] first status line" in out, "on_status lines printed by status-all")
# ---- events
rc, out, err = run("q-add", "--title", "Plug", "Is it fine? (a) yes (b) no", "--default", "a")
ok(rc == 0 and "plugin f_deny: event q_add failed: ZeroDivisionError" in err, "exception in an event callback reported, command succeeds")
run("q-answer", "1", "yes")
run("t-add", "--title", "Task", "do it")
run("t-done", "1", "done it")
run("agent-add", "--from", "tester", "job-p", "plugin job", "--status", "docs/agent-status/job-p.md")
run("agent-done", "job-p", "--tokens", "1000", "--model", "sonnet", "--kind", "check")
sl = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])	# alive until proc-add has seen it, however slow the machine is
run("proc-add", "--from", "tester", str(sl.pid), "short sleeper")
sl.kill()
sl.wait()
rc, out, err = run("proc-wait", str(sl.pid))
with open(os.path.join(P, "docs", "handover.md"), "w") as f:
	f.write("# Handover\n")
run("handover-age")
ev = {e["event"]: e for e in events()}
ok(ev.get("q_add", {}).get("id") == 1 and ev["q_add"].get("title") == "Plug" and ev["q_add"].get("default") == "(a) yes", "q_add event with id, title, default")
ok(ev.get("q_answer", {}).get("id") == 1 and ev["q_answer"].get("text") == "yes", "q_answer event")
ok(ev.get("t_add", {}).get("title") == "Task" and ev.get("t_done", {}).get("text") == "done it", "t_add + t_done events")
ok(ev.get("agent_add", {}).get("agent") == "job-p" and ev["agent_add"].get("status") == "docs/agent-status/job-p.md", "agent_add event")
ok(ev.get("agent_done", {}).get("tokens") == 1000 and ev["agent_done"].get("model") == "sonnet", "agent_done event with tokens")
ok(ev.get("proc_add", {}).get("pid") == sl.pid, "proc_add event")
ok(ev.get("proc_end", {}).get("pid") == sl.pid and ev["proc_end"].get("kind") == "proc", "proc_end event from proc-wait")
ok(ev.get("handover_check", {}).get("file") == "docs/handover.md" and "stale" in ev["handover_check"], "handover_check event")
ok(all(e.get("readonly") for e in events()) and all(e.get("time") for e in events()), "payloads are read-only and carry a time")
# ---- brief pitfalls
rc, out, err = run("brief", "plugjob", "--model", "sonnet", "--no-register")
bp = os.path.join(P, "session-master-kit", "briefs", "plugjob.md")
bt = open(bp, encoding="utf-8").read() if os.path.exists(bp) else ""
ok("- PLUGIN PITFALL for plugjob (sonnet)" in bt, "brief_pitfalls lines appended to the brief PITFALLS")
ok("Edit tool" in bt, "built-in pitfalls kept")
# ---- hook decisions
def hook(tool, inp):
	"""Pipe a PreToolUse payload for TOOL and INP into `master.py hook`; return the result."""
	return run("hook", stdin=json.dumps({"tool_name": tool, "tool_input": inp}))
rc, out, err = hook("Write", {"file_path": os.path.join(P, "secret", "x.txt")})
ok(rc == 2 and "BLOCKED (plugin): f_deny: secret folder" in err, "plugin deny blocks the call (exit 2, reason shown)")
ok('"allow"' not in out, "deny wins over another plugin's allow")
rc, out, err = hook("Write", {"file_path": os.path.join(P, "src", "x.txt")})
d = json.loads(out) if out.strip().startswith("{") else {}
ok(rc == 0 and d.get("hookSpecificOutput", {}).get("permissionDecision") == "allow" and "a_first allows Write" in out, "plugin allow -> PreToolUse allow JSON with reason")
rc, out, err = hook("Bash", {"command": "ls"})
ok(rc == 0 and not out.strip(), "no plugin decision -> no output, exit 0")
rc, out, err = run("hook", stdin="garbage")
ok(rc == 0, "hook still fails open on bad input")
# ---- plugins listing / --check
rc, out, err = run("plugins")
ok(rc == 0 and "LOADED   a_first 1.2.3" in out and "events: " in out and "First test plugin." in out, "plugins lists a loaded plugin with version, registrations, description")
ok("FAILED   b_broken" in out and "SKIPPED  d_old" in out and "DISABLED e_disabled" in out, "plugins lists failed, skipped and disabled plugins")
ok("WARNING  c_clash: command 'claim' refused" in out, "plugins lists refused registrations")
rc, out, err = run("plugins", "--check")
ok(rc == 1 and "problem(s)" in out, "plugins --check: exit 1 with problems")
for n in ("b_broken", "c_clash", "d_old", "g_dupcmd", "h_badevent", "i_noregister"):
	os.remove(os.path.join(PD, n + ".py"))
os.remove(os.path.join(STATE, "order.txt"))
rc, out, err = run("plugins", "--check")
ok(rc == 0 and "plugins --check: OK" in out, "plugins --check: exit 0 when every plugin loads")
ok(not os.path.exists(os.path.join(STATE, "plugins", "a_first", "plugin.log.check")) and "first-cmd args" not in out, "plugins --check runs no plugin command")
config({"plugins": {"enabled": ["f_deny"]}})
os.remove(os.path.join(STATE, "order.txt"))
rc, out, err = run("plugins")
ok(order() == ["f_deny"] and "DISABLED a_first" in out, "enabled list: only listed plugins load")
rc, out, err = run("plugins", env=dict(ENV, MASTER_NO_PLUGINS="1"))
ok("MASTER_NO_PLUGINS=1" in out and "LOADED" not in out, "MASTER_NO_PLUGINS=1 loads none")
# ---- plugin dirs / files from config
other = os.path.join(P, "myplugins")
os.makedirs(other)
with open(os.path.join(other, "z_extra.py"), "w") as f:
	f.write('version = "2.0"\ndef register(api):\n\tapi.command("z-cmd", lambda a: print("z ran at " + api.state_path("s.txt")))\n')
config({"plugins": {"dirs": ["myplugins"]}})
rc, out, err = run("z-cmd")
ok(rc == 0 and "z ran at " + os.path.join(STATE, "plugins", "z_extra", "s.txt") in out, "config dirs + api.state_path under <state>/plugins/<name>/")
rc, out, err = run("first-cmd")
ok(rc != 0, "config dirs replaces the default folder")
config({"plugins": {"files": ["myplugins/z_extra.py"]}})
rc, out, err = run("plugins")
ok("LOADED   z_extra 2.0" in out and "LOADED   a_first" in out, "config files adds single plugin files to the default folder")
# ---- example plugins
for n in os.listdir(PD):
	if n.endswith(".py"):
		os.remove(os.path.join(PD, n))
for n in ("deploy_gate.py", "activity_log.py"):
	shutil.copy(os.path.join(P, "examples", "plugins", n), PD)
config({"plugins": {"deploy_gate": {"folders": ["dist"]}}})
rc, out, err = run("plugins", "--check")
ok(rc == 0 and "LOADED   activity_log 1.0.0" in out and "LOADED   deploy_gate 1.0.0" in out, "example plugins load cleanly (plugins --check)")
rc, out, err = hook("Write", {"file_path": os.path.join(P, "dist", "app.js")})
ok(rc == 2 and "deploy gate closed" in err, "deploy_gate: Write under dist/ denied while closed")
rc, out, err = hook("Bash", {"command": "cp build/app.js dist/app.js"})
ok(rc == 2, "deploy_gate: Bash write into dist/ denied while closed")
rc, out, err = hook("Bash", {"command": "ls dist"})
ok(rc == 0, "deploy_gate: reading dist/ allowed")
rc, out, err = hook("Write", {"file_path": os.path.join(P, "src", "app.js")})
ok(rc == 0, "deploy_gate: writes elsewhere allowed")
rc, out, err = run("deploy-gate", "open")
ok(rc == 0 and "deploy gate OPEN" in out, "deploy-gate open")
rc, out, err = hook("Write", {"file_path": os.path.join(P, "dist", "app.js")})
ok(rc == 0, "deploy_gate: Write under dist/ allowed while open")
rc, out, err = run("claim", "tester")
ok("[deploy_gate] deploy gate is OPEN" in out, "deploy_gate: claim line while open")
run("deploy-gate", "close")
rc, out, err = run("brief", "gatejob", "--no-register")
ok("blocked while the deploy gate is closed" in open(os.path.join(P, "session-master-kit", "briefs", "gatejob.md"), encoding="utf-8").read(), "deploy_gate: brief pitfall")
run("t-add", "--title", "Logged", "log me")
rc, out, err = run("activity", "5")
ok(rc == 0 and "t_add" in out and "title=Logged" in out, "activity_log: records events, `activity` shows them")
rc, out, err = run("claim", "tester")
ok("[activity_log] activity log:" in out, "activity_log: claim line counts new events")
# ---- docs
ins = open(os.path.join(P, "INSTRUCTIONS.md"), encoding="utf-8").read()
ok("## Plugins" in ins and "register(api)" in ins and "hook_check" in ins and "never downloads" in ins, "INSTRUCTIONS has the Plugins section")
ok(all(e in ins for e in ("agent_add", "agent_done", "proc_add", "proc_end", "q_add", "q_answer", "t_add", "t_done", "handover_check")), "INSTRUCTIONS lists every event")
shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
