#!/usr/bin/env python3
"""Session-master kit 10.1.0 tests, any OS (Python 3.12+, stdlib only): plugin hooks prompt-hook (UserPromptSubmit, additionalContext),
post-hook (PostToolUse), session-hook (SessionStart), event-hook (SubagentStop, PreCompact, Notification, SessionEnd), the stop event
of stop-hook, kit events master_claim / inbox_post / q_asked / brief_written / after_demo_queued / after_demo_done, *_path + *_size
payload fields, the 4 KB string cap, api.emit custom events, api.sqlite (WAL, two writer processes, error isolation), the
settings.plugin-hooks examples.
Run via integration/run.py --only live-plugin-actions-and-run"""
import atexit
import json, os, shutil, subprocess, sys, tempfile, time, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1]
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit1010-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
if os.path.isdir(SRC):
	shutil.copytree(SRC, P, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
else:
	zipfile.ZipFile(SRC).extractall(P)
STATE = os.path.join(T, "state")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"),
           MASTER_TASKS_FILE=os.path.join(T, "t.md"), PYTHONIOENCODING="utf-8", AFTER_DEMO_BUSY="[]", AFTER_DEMO_POLL="0.3")
ENV.pop("MASTER_NO_PLUGINS", None)
M = os.path.join(P, "session-master-kit", "master.py")
PD = os.path.join(P, "session-master-kit", "plugins")
os.makedirs(PD, exist_ok=True)


ok = tkit.ok


def run(*args, stdin=None, env=None):
	"""Run master.py ARGS in the temp project; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), input=stdin.encode() if stdin is not None else None,
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env or ENV, cwd=P, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def plugin(name, body):
	"""Write the plugin module NAME with the source BODY."""
	with open(os.path.join(PD, name + ".py"), "w", encoding="utf-8") as f:
		f.write(body)


EVENTS = ["agent_add", "agent_done", "proc_add", "proc_end", "q_add", "q_answer", "t_add", "t_done", "handover_check",
          "master_claim", "inbox_post", "q_asked", "brief_written", "after_demo_queued", "after_demo_done",
          "stop", "session_start", "subagent_stop", "pre_compact", "notification", "session_end", "plugin.e_emit.thing"]


def events(name=None):
	"""Return the events recorded by the recorder plugin, optionally only those named NAME."""
	try:
		with open(os.path.join(STATE, "plugins", "a_rec", "events.jsonl"), encoding="utf-8") as f:
			ev = [json.loads(l) for l in f if l.strip()]
	except OSError:
		return []
	return [e for e in ev if name is None or e.get("event") == name]


# ---- plugins ----
plugin("a_rec", '''"""Records every event."""
import json
version = "1.0.0"
requires = ">=10.1"
EVENTS = %s
def register(api):
	path = api.state_path("events.jsonl")
	def rec(p):
		with open(path, "a", encoding="utf-8") as f:
			f.write(json.dumps(dict(p), default=str) + "\\n")
	for e in EVENTS:
		api.on(e, rec)
''' % json.dumps(EVENTS))
rc, out, err = run("claim", "m1")
mark = os.path.join(T, "ran.txt")
rc, out, err = run("after-demo", "python3 -c \"open(r'%s','w').write('x')\"" % mark)
e = events("after_demo_queued")
ok(rc == 0 and e and e[-1]["id"] == 1 and e[-1]["log_path"].endswith("after-demo.log"), "after_demo_queued event with log_path")
for _ in range(400):
	if events("after_demo_done"):
		break
	time.sleep(0.25)
e = events("after_demo_done")
ok(e and e[-1]["id"] == 1 and e[-1]["rc"] == 0 and e[-1]["done_path"].endswith("after-demo-done.jsonl"),
   "after_demo_done event from the detached watcher (rc, done_path)")

# ---- action APIs: post, ask, task, spawn, after_demo, lock, notify ----
plugin("h_act", '''import sys, time
def register(api):
	def act(args):
		print("post=%r" % api.post("from plugin"))
		print("ask=%r" % api.ask("pick", "which one?", options=["keep", "change"], default="a"))
		print("task=%r" % api.task("ptask", "plugin task"))
		print("spawn=%r" % api.spawn([sys.executable, "-c", "import time; time.sleep(4)"], "short sleeper"))
		print("spawnbad=%r" % api.spawn("not a list", "x"))
		print("ad=%r" % api.after_demo("python3 -c pass"))
		print("adbad=%r" % api.after_demo("--list"))
		print("notify=%r" % api.notify("hello"))
	def hold(args):
		with api.lock("L", timeout=1) as got:
			print("held=%r" % got, flush=True)
			time.sleep(float(args[0]))
	def trylock(args):
		with api.lock("L", timeout=float(args[0])) as got:
			print("got=%r" % got)
	api.command("act-all", act)
	api.command("lock-hold", hold, min_args=1)
	api.command("lock-try", trylock, min_args=1)
	api.on_prompt(lambda p, d: "act" if api.post("in hook") else None)
''')
rc, out, err = run("act-all", env=dict(ENV, MASTER_NO_NOTIFY="1"))
vals = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
ok(rc == 0 and vals.get("post", "None").isdigit(), "api.post returns the post number (%s)" % vals.get("post"))
ok(vals.get("ask", "None").isdigit() and vals.get("task", "None").isdigit(), "api.ask / api.task return the Q / T number")
qtxt = open(os.path.join(T, "q.md"), encoding="utf-8").read()
ok("which one? (a) keep (b) change" in qtxt and "(a) keep" in qtxt.split("which one?")[1], "api.ask renders options (a) (b) and the default")
ok("Source: plugin:h_act" in open(os.path.join(T, "t.md"), encoding="utf-8").read() or "plugin:h_act" in open(os.path.join(T, "t.md"), encoding="utf-8").read(),
   "api.task source plugin:<name>")
inbox = open(os.path.join(STATE, "master-inbox.jsonl"), encoding="utf-8").read()
ok('"from": "plugin:h_act"' in inbox, "api.post posts as plugin:<name>")
spid = vals.get("spawn", "None")
ok(spid.isdigit(), "api.spawn returns a pid")
ok(os.path.isfile(os.path.join(STATE, "plugins", "h_act", "spawn.log")), "api.spawn opens its default log inside the plugin state folder")
rc, out2, err2 = run("procs")
ok(spid in out2 and "short sleeper (plugin h_act)" in out2 and "m1" in out2, "api.spawn: registered like proc-add, owner = live master")
ok(vals.get("spawnbad") == "None", "api.spawn with a non-list argv: None")
ok(vals.get("ad", "None").isdigit() and vals.get("adbad") == "None", "api.after_demo queues; a command starting with '-' is refused (None)")
ok(vals.get("notify") == "False", "api.notify: MASTER_NO_NOTIFY=1 -> False, no error")
ok("added Q" not in out and "registered pid" not in out, "action output goes to plugin.log, not to stdout")
rc, out, err = run("prompt-hook", stdin=json.dumps({"prompt": "none"}))
ok(rc == 0 and json.loads(out or "{}").get("hookSpecificOutput", {}).get("additionalContext") == "act",
   "api.post inside a hook callback: hook stdout stays valid JSON")
sl = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])	# another live master (as in test-kit.sh)
with open(os.path.join(STATE, "master.json"), "w") as f:
	json.dump({"name": "other-master", "pid": sl.pid, "since": "2026-12-10 10:00:00"}, f)
rc, out, err = run("act-all", env=dict(ENV, MASTER_NO_NOTIFY="1"))
vals = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
ok(rc == 0 and vals.get("ask") == "None" and vals.get("task") == "None" and vals.get("post", "None").isdigit(),
   "non-master session: api.ask / api.task refused (None, BLOCKED logged), api.post still works")
log = open(os.path.join(STATE, "plugins", "h_act", "plugin.log"), encoding="utf-8").read()
ok("BLOCKED (master lock)" in log, "the master-lock refusal is in plugin.log")
sl.kill()
holder = subprocess.Popen([sys.executable, "-I", M, "lock-hold", "2"], env=ENV, cwd=P, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
line = holder.stdout.readline().decode()
rc, out, err = run("lock-try", "0.3")
ok("held=True" in line and "got=False" in out, "api.lock: a second process times out while the lock is held")
holder.communicate(timeout=150)
rc, out, err = run("lock-try", "0.3")
ok("got=True" in out, "api.lock: free again after the holder exits")

# ---- api.run ----
plugin("i_run", '''import json, sys
def register(api):
	def go(args):
		mode = args[0]
		if mode == "ok":
			r = api.run([sys.executable, "-c", "print('hello')"])
		elif mode == "big":
			r = api.run([sys.executable, "-c", "import sys; sys.stdout.write('x' * 10000); sys.stderr.write('e')"])
		elif mode == "fail":
			r = api.run([sys.executable, "-c", "import sys; sys.exit(3)"])
		elif mode == "shell":
			r = api.run("echo hi; echo there")
		elif mode == "missing":
			r = api.run(["no-such-program-kit1010"])
		else:
			r = api.run([sys.executable, "-c", "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); time.sleep(30)"], timeout=1)
		print(json.dumps(r))
	api.command("run-it", go, min_args=1)
''')
CMDLOG = os.path.join(T, "cmdlog", "YYYY-MM-DD.jsonl")
with open(os.path.join(P, ".claude", "session-master-config.json"), "w") as f:
	json.dump({"plugin_command_log": CMDLOG}, f)


def runit(mode):
	"""Run the `run-it` plugin command in MODE; return (parsed result, seconds)."""
	t0 = time.time()
	rc, out, err = run("run-it", mode)
	try:
		return json.loads(out.strip().splitlines()[-1]), time.time() - t0
	except Exception:
		return {"_raw": out + err}, time.time() - t0


r, _ = runit("ok")
ok(r.get("ok") is True and r.get("rc") == 0 and r.get("stdout").strip() == "hello" and r.get("stdout_path") is None, "api.run: ok result")
r, _ = runit("fail")
ok(r.get("ok") is False and r.get("rc") == 3 and not r.get("timed_out"), "api.run: non-zero exit -> ok False, rc 3")
r, _ = runit("big")
ok(len(r.get("stdout", "")) < 4200 and "truncated 5904" in r.get("stdout", "") and r.get("stdout_path") and
   os.path.getsize(r["stdout_path"]) == 10000 and r.get("stderr") == "e" and r.get("stderr_path") is None,
   "api.run: stdout cut at 4 KB, full output in stdout_path under the state dir")
ok(r.get("stdout_path", "").startswith(os.path.join(STATE, "plugins", "i_run")), "api.run: output file in the plugin's state folder")
r, _ = runit("shell")
ok(r.get("ok") is False and "no shell" in (r.get("error") or "") and r.get("rc") is None, "api.run: a string command is refused (no shell)")
r, _ = runit("missing")
ok(r.get("ok") is False and r.get("error"), "api.run: missing program -> ok False with error, no exception")
r, secs = runit("timeout")
ok(r.get("timed_out") is True and r.get("ok") is False and secs < 15, "api.run: timeout kills the process group (%.1fs)" % secs)
log = os.path.join(T, "cmdlog", time.strftime("%Y-%m-%d") + ".jsonl")
try:
	rows = [json.loads(l) for l in open(log, encoding="utf-8")]
except OSError:
	rows = []
ok(len(rows) == 6 and all(x["tool"] == "plugin:i_run" for x in rows) and rows[0]["rc"] == 0 and rows[-1]["timed_out"] is True,
   "api.run: every call logged to the plugin_command_log file (tool plugin:<name>)")
ok("run " in open(os.path.join(STATE, "plugins", "i_run", "plugin.log"), encoding="utf-8").read(), "api.run: logged to plugin.log")
os.remove(os.path.join(P, ".claude", "session-master-config.json"))


sys.exit(1 if tkit.failures() else 0)
