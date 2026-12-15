#!/usr/bin/env python3
"""Session-master kit 10.1.0 tests, any OS (Python 3.8+, stdlib only): plugin hooks prompt-hook (UserPromptSubmit, additionalContext),
post-hook (PostToolUse), session-hook (SessionStart), event-hook (SubagentStop, PreCompact, Notification, SessionEnd), the stop event
of stop-hook, kit events master_claim / inbox_post / q_asked / brief_written / after_demo_queued / after_demo_done, *_path + *_size
payload fields, the 4 KB string cap, api.emit custom events, api.sqlite (WAL, two writer processes, error isolation), the
settings.plugin-hooks examples.
Usage: python3 test-kit-1010.py KIT_FOLDER_OR_ZIP"""
import atexit
import json, os, shutil, subprocess, sys, tempfile, time, zipfile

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
fails = 0


def ok(cond, what):
	"""Print a PASS or FAIL line for COND and count the failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def run(*args, stdin=None, env=None):
	"""Run master.py ARGS in the temp project; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), input=stdin.encode() if stdin is not None else None,
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env or ENV, cwd=P, timeout=120)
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
plugin("b_ctx", '''import json
def register(api):
	api.on_prompt(lambda prompt, data: "A:" + prompt if prompt != "none" else None)
	api.on_session_start(lambda source, data: "start " + source)
	def post(tool, ti, data):
		with open(api.state_path("post.jsonl"), "a") as f:
			f.write(json.dumps({"tool": tool, "cmd": ti.get("command"), "id": data.get("tool_use_id"),
			                    "resp": data.get("tool_response")}) + "\\n")
	api.on_post_tool(post)
''')
plugin("c_ctx", '''def register(api):
	api.on_prompt(lambda prompt, data: ["B1", "", "B2"] if prompt != "none" else [])
''')
plugin("d_bad", '''def register(api):
	def boom(*a):
		raise RuntimeError("boom")
	api.on_prompt(boom)
	api.on_post_tool(boom)
	api.on_session_start(boom)
	api.on("pre_compact", boom)
''')
plugin("e_emit", '''def register(api):
	def cmd(args):
		n = api.emit("thing", {"what": args[0]}, data_path="docs/agent-status/emit.md")
		print("emitted to %d" % n)
		try:
			api.emit("Bad Name")
		except ValueError:
			print("bad name refused")
	api.command("emit-it", cmd, min_args=1)
''')
plugin("f_sql", '''import os
def register(api):
	def write(args):
		db = api.sqlite("data.db")
		db.execute("CREATE TABLE IF NOT EXISTS t (who TEXT, n INTEGER)")
		for i in range(int(args[1])):
			db.execute("BEGIN IMMEDIATE")
			db.execute("INSERT INTO t VALUES (?, ?)", (args[0], i))
			db.execute("COMMIT")
	def info(args):
		db = api.sqlite("data.db")
		print("count=%d mode=%s same=%s path=%s" % (db.execute("SELECT COUNT(*) FROM t").fetchone()[0],
		      db.execute("PRAGMA journal_mode").fetchone()[0], db is api.sqlite("data.db"), api.state_path("data.db")))
	api.command("sq-write", write, min_args=2)
	api.command("sq-info", info)
	def bad(prompt, data):
		api.sqlite("data.db").execute("SELECT * FROM no_such_table")
	api.on_prompt(bad)
''')

rc, out, err = run("plugins", "--check")
ok(rc == 0 and "plugins --check: OK" in out, "all test plugins load (plugins --check)")
ok("plugin API 10.2.0" in out, "plugin API version 10.2.0 (10.2.0 adds t_tokens)")
ok("prompt: 1" in out and "post-tool: 1" in out and "session-start: 1" in out, "plugins lists prompt / post-tool / session-start callbacks")

# ---- prompt-hook ----
rc, out, err = run("prompt-hook", stdin=json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "hi", "session_id": "s1"}))
try:
	j = json.loads(out)
except ValueError:
	j = {}
ctx = (j.get("hookSpecificOutput") or {}).get("additionalContext")
ok(rc == 0 and ctx == "A:hi\nB1\nB2", "prompt-hook: texts of all plugins joined in name order (got %r)" % ctx)
ok((j.get("hookSpecificOutput") or {}).get("hookEventName") == "UserPromptSubmit", "prompt-hook: hookEventName UserPromptSubmit")
ok("plugin d_bad: on_prompt failed: RuntimeError: boom" in err, "prompt-hook: failing callback reported on stderr, others still run")
ok("plugin f_sql: on_prompt failed: OperationalError" in err, "api.sqlite error in a callback is isolated like other callback errors")
rc, out, err = run("prompt-hook", stdin=json.dumps({"prompt": "none"}))
ok(rc == 0 and out.strip() == "", "prompt-hook: no text -> no output")
rc, out, err = run("prompt-hook", stdin="garbage")
ok(rc == 0 and out == "", "prompt-hook: bad JSON -> exit 0, no output")
rc, out, err = run("prompt-hook", stdin=json.dumps({"prompt": "hi"}), env=dict(ENV, MASTER_NO_PLUGINS="1"))
ok(rc == 0 and out == "", "prompt-hook: MASTER_NO_PLUGINS=1 -> no output")

# ---- post-hook ----
rc, out, err = run("post-hook", stdin=json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_use_id": "tu1",
                                                  "tool_input": {"command": "ls"}, "tool_response": {"stdout": "x"}}))
try:
	rows = [json.loads(l) for l in open(os.path.join(STATE, "plugins", "b_ctx", "post.jsonl"))]
except OSError:
	rows = []
ok(rc == 0 and out == "" and rows and rows[-1] == {"tool": "Bash", "cmd": "ls", "id": "tu1", "resp": {"stdout": "x"}},
   "post-hook: on_post_tool gets tool, input, data (tool_response); prints nothing")
ok("plugin d_bad: on_post_tool failed" in err, "post-hook: failing callback isolated")
rc, out, err = run("post-hook", stdin="[1]")
ok(rc == 0 and out == "", "post-hook: non-object JSON -> exit 0")

# ---- session-hook / event-hook / stop ----
tr = os.path.join(T, "tr.jsonl")
with open(tr, "w") as f:
	f.write('{"type":"user"}\n')
rc, out, err = run("session-hook", stdin=json.dumps({"hook_event_name": "SessionStart", "source": "startup", "transcript_path": tr}))
try:
	j = json.loads(out)
except ValueError:
	j = {}
ok(rc == 0 and j.get("hookSpecificOutput") == {"hookEventName": "SessionStart", "additionalContext": "start startup"},
   "session-hook: on_session_start text as SessionStart additionalContext")
e = events("session_start")
ok(e and e[-1].get("source") == "startup" and e[-1].get("transcript_path") == os.path.normpath(tr) and e[-1].get("transcript_size") == 16,
   "session-hook: session_start event with transcript_path + transcript_size")
for hev, pev, extra in (("PreCompact", "pre_compact", {"trigger": "auto"}), ("Notification", "notification", {"message": "waiting"}),
                        ("SubagentStop", "subagent_stop", {"stop_hook_active": False}), ("SessionEnd", "session_end", {"reason": "exit"})):
	d = dict({"hook_event_name": hev, "session_id": "s1", "transcript_path": tr}, **extra)
	rc, out, err = run("event-hook", stdin=json.dumps(d))
	e = events(pev)
	ok(rc == 0 and out == "" and e and all(e[-1].get(k) == v for k, v in extra.items()) and e[-1].get("hook_event_name") == hev,
	   "event-hook: %s -> event %s with the hook fields" % (hev, pev))
ok("plugin d_bad: event pre_compact failed" in run("event-hook", stdin=json.dumps({"hook_event_name": "PreCompact"}))[2],
   "event-hook: failing event callback isolated")
n0 = len(events())
rc, out, err = run("event-hook", stdin=json.dumps({"hook_event_name": "NoSuchEvent"}))
ok(rc == 0 and out == "" and len(events()) == n0, "event-hook: unknown hook event -> nothing")
rc, out, err = run("stop-hook", stdin=json.dumps({"hook_event_name": "Stop", "transcript_path": tr, "stop_hook_active": False}))
ok(rc == 0 and events("stop"), "stop-hook fires the stop event")

# ---- kit events + path fields ----
rc, out, err = run("claim", "m1")
e = events("master_claim")
ok(rc == 0 and e and e[-1]["name"] == "m1" and e[-1]["lock_path"] == os.path.join(STATE, "master.json") and e[-1].get("lock_size"),
   "master_claim event with lock_path + lock_size")
rc, out, err = run("post", "--from", "w1", "hello master")
e = events("inbox_post")
ok(e and e[-1]["sender"] == "w1" and e[-1]["text"] == "hello master" and e[-1]["n"] == 1 and e[-1]["inbox_path"].endswith("master-inbox.jsonl"),
   "inbox_post event with inbox_path")
run("q-add", "--title", "long", "x" * 10000 + "?")
e = events("q_add")
ok(e and len(e[-1]["text"]) < 4300 and "truncated 59" in e[-1]["text"] and e[-1]["questions_path"] == os.path.join(T, "q.md"),
   "q_add: string field > 4 KB cut with a marker; questions_path given")
ok(e and e[-1].get("questions_size", 0) > 10000, "q_add: questions_size = size of the file")
run("q-asked", "1")
e = events("q_asked")
ok(e and e[-1]["id"] == 1 and e[-1]["questions_path"] == os.path.join(T, "q.md"), "q_asked event")
run("t-add", "--title", "task", "do it")
e = events("t_add")
ok(e and e[-1]["tasks_path"] == os.path.join(T, "t.md"), "t_add: tasks_path")
st = os.path.join(P, "docs", "agent-status", "job1.md")
with open(st, "w") as f:
	f.write("Hard rules read\n")
run("agent-add", "--from", "m1", "job1", "work", "--status", "docs/agent-status/job1.md")
e = events("agent_add")
ok(e and e[-1]["status"] == "docs/agent-status/job1.md" and e[-1]["status_path"] == os.path.normpath(st) and e[-1]["status_size"] == 16,
   "agent_add: old relative status kept + absolute status_path + status_size")
rc, out, err = run("brief", "job2", "--no-register")
e = events("brief_written")
ok(e and e[-1]["job"] == "job2" and e[-1]["brief_path"].endswith(os.path.join("briefs", "job2.md")) and e[-1].get("brief_size"),
   "brief_written event with brief_path")
mark = os.path.join(T, "ran.txt")
rc, out, err = run("after-demo", "python3 -c \"open(r'%s','w').write('x')\"" % mark)
e = events("after_demo_queued")
ok(rc == 0 and e and e[-1]["id"] == 1 and e[-1]["log_path"].endswith("after-demo.log"), "after_demo_queued event with log_path")
for _ in range(80):
	if events("after_demo_done"):
		break
	time.sleep(0.25)
e = events("after_demo_done")
ok(e and e[-1]["id"] == 1 and e[-1]["rc"] == 0 and e[-1]["done_path"].endswith("after-demo-done.jsonl"),
   "after_demo_done event from the detached watcher (rc, done_path)")

# ---- emit ----
rc, out, err = run("emit-it", "x1")
e = events("plugin.e_emit.thing")
ok(rc == 0 and "emitted to 1" in out and "bad name refused" in out, "api.emit returns the callback count; bad name refused")
ok(e and e[-1]["what"] == "x1" and e[-1]["data_path"] == os.path.join(P, "docs", "agent-status", "emit.md") and e[-1]["data_size"] is None,
   "custom event payload: relative *_path made absolute, missing file -> *_size None")
plugin("g_badon", 'def register(api):\n\tapi.on("plugin.x", lambda p: None)\n')
rc, out, err = run("plugins")
ok("FAILED   g_badon" in out and "custom events: plugin.<plugin>.<event>" in out,"api.on with a malformed custom event name: plugin FAILED")
os.remove(os.path.join(PD, "g_badon.py"))

# ---- sqlite ----
pr = [subprocess.Popen([sys.executable, "-I", M, "sq-write", w, "150"], env=ENV, cwd=P, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
      for w in ("p1", "p2")]
errs = [p.communicate(timeout=120)[1].decode() for p in pr]
ok(all(p.returncode == 0 for p in pr), "api.sqlite: two processes write concurrently without errors %s" % [x[:200] for x in errs if x])
rc, out, err = run("sq-info")
ok("count=300" in out, "api.sqlite: all 300 rows of both writers present")
ok("mode=wal" in out and "same=True" in out, "api.sqlite: journal_mode WAL, one cached connection per name")
ok("path=" + os.path.join(STATE, "plugins", "f_sql", "data.db") in out, "api.sqlite: DB under <state dir>/plugins/<plugin>/")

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
holder.communicate(timeout=30)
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

# ---- settings examples ----
for name in ("examples/hooks/claude.settings.plugin-hooks.example.json", "examples/hooks/claude.settings.plugin-hooks.windows.example.json"):
	try:
		s = json.load(open(os.path.join(P, name)))
		txt = json.dumps(s)
		good = all(x in txt for x in ("prompt-hook", "post-hook", "session-hook", "event-hook", "UserPromptSubmit", "PostToolUse",
		                                "SessionStart", "PreCompact", "SessionEnd", "Notification", "SubagentStop"))
	except Exception:
		good = False
	ok(good, name + ": valid JSON with all 10.1.0 plugin hook entries")
ok("python -I" in open(os.path.join(P, "examples/hooks/claude.settings.plugin-hooks.windows.example.json")).read(), "windows plugin-hooks example uses python")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
