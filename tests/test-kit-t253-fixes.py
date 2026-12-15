#!/usr/bin/env python3
"""Regression checks for the core audit fixes (any OS, Python 3.8+, stdlib only), one check per finding, temporary project only:
tolerant JSONL reading (ledger, token ledger), damaged ledger lines kept by archive-state, question/answer marker lines, view hash
next to the ledger, thread lock, non-numeric ids, merge-copies after a reverted target and quoted markers, dashboard --stop on a
foreign pid, feedback ledger merge on save and verify without a shell, write gate on Windows paths / cd / mentioned install
command, installer replacing the kit's own changed hook only, context tuning with one model under two providers, hook env values,
unread inbox notice with a bad byte, process list script names, UTF-8 stdout of the small scripts, unused export entry and help.
Usage: python3 -I test-kit-t253-fixes.py KIT_PROJECT_ROOT"""
import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
sys.stdout.reconfigure(errors="replace")	# messages quote program output with any character
T = tempfile.mkdtemp(prefix="kit253-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
PY = sys.executable
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def check(what, fn):
	"""Run FN (returns a bool); an exception counts as a failed check."""
	try:
		ok(bool(fn()), what)
	except Exception as ex:
		ok(False, "%s (%s: %s)" % (what, type(ex).__name__, ex))


PR = os.path.join(T, "proj")
shutil.copytree(SRC, PR, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", ".state"))
KIT = os.path.join(PR, "session-master-kit")
D = os.path.join(T, "docs")
os.makedirs(D)
STATE = os.path.join(T, "state")
STATE2 = os.path.join(T, "state2")
os.makedirs(STATE)
os.makedirs(STATE2)
LEDGER = os.path.join(D, "ledger.jsonl")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PR, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"),
           MASTER_TASKS_FILE=os.path.join(D, "t.md"), MASTER_LEDGER_FILE=LEDGER, SESSION_MASTER_KIT_LEDGER_OK="1",
           PYTHONIOENCODING="utf-8", SESSION_MASTER_PROVIDER="claude")
for k in ("MASTER_TASK_PROJECT", "FEEDBACK_DIR", "MAIN_CONTEXT_SOFT", "MAIN_CONTEXT_HARD"):
	ENV.pop(k, None)


def run_script(script, *args, env=None, stdin=None, cwd=None):
	"""Run SCRIPT with ARGS in the temp project; return (exit code, stdout, stderr)."""
	r = subprocess.run([PY, "-I", script] + list(args), input=(stdin.encode("utf-8") if isinstance(stdin, str) else stdin),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env or ENV, cwd=cwd or PR, timeout=180)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def run(*args, **kw):
	"""Run master.py ARGS; return (exit code, stdout, stderr)."""
	return run_script(os.path.join(KIT, "master.py"), *args, **kw)


def append(path, data):
	"""Append DATA (bytes) to PATH."""
	with open(path, "ab") as f:
		f.write(data)


def read(path):
	"""Return the bytes of PATH (empty when it does not exist)."""
	try:
		with open(path, "rb") as f:
			return f.read()
	except FileNotFoundError:
		return b""


def write(path, data):
	"""Write DATA (str or bytes) to PATH, creating folders."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "wb") as f:
		f.write(data if isinstance(data, bytes) else data.encode("utf-8"))


def load(name, path, master=None):
	"""Load the module at PATH under NAME; MASTER is set as its `M` before it runs."""
	prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
	try:
		spec = importlib.util.spec_from_file_location(name, path)
		mod = importlib.util.module_from_spec(spec)
		if master is not None:
			mod.M = master
		spec.loader.exec_module(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


rc, out, err = run("claim", "t253")
ok(rc == 0, "claim in the temp project: " + (out + err)[-120:])

# ---- L5: an event with a non-numeric id does not stop t-add
run("t-add", "--title", "First", "first task")
append(LEDGER, b'{"kind": "t", "id": "abc", "event": "add"}\n')
rc, out, err = run("t-add", "--title", "Second", "second task")
ok(rc == 0 and "Traceback" not in err, "L5: t-add after an event with a non-numeric id works: " + err[-120:])

# ---- H5: one invalid UTF-8 byte stops nothing; only that line is skipped
append(LEDGER, b"\xff\xfe broken line\n")
rc, out, err = run("t-list")
ok(rc == 0 and "Traceback" not in err and "First" in out, "H5: t-list with an invalid UTF-8 byte in the ledger lists the tasks: " + err[-120:])
rc, out, err = run("t-add", "--title", "Third", "third task")
ok(rc == 0 and "Traceback" not in err, "H5: t-add with an invalid UTF-8 byte in the ledger works: " + err[-120:])
rc, out, err = run("report")
ok(rc == 0 and "Traceback" not in err, "H5: report with an invalid UTF-8 byte in the ledger works: " + err[-120:])

# ---- H4: archive-state keeps the damaged ledger lines
run("t-done", "1", "done")
append(LEDGER, b'{"kind": "t", "id": 9, "ev\n')
rc, out, err = run("archive-state", "--older-than", "0", "--only", "ledger")
data = read(LEDGER)
ok(rc == 0 and b'{"kind": "t", "id": 9, "ev\n' in data and b"\xff\xfe broken line\n" in data,
   "H4: archive-state rewrites the ledger and keeps damaged lines: " + (out + err)[-160:])

# ---- M15: one damaged line in the token ledger does not stop `tokens`
run("agent-done", "someagent", "--tokens", "1234")
tl = [os.path.join(dp, n) for dp, _, fn in os.walk(STATE) for n in fn if n == "token-ledger.jsonl"]
ok(bool(tl), "M15: agent-done wrote a token ledger")
if tl:
	append(tl[0], b"{broken json\n\xff\xfe\n")
rc, out, err = run("tokens")
ok(rc == 0 and "Traceback" not in err, "M15: tokens with damaged token-ledger lines works: " + err[-160:])

for n in os.listdir(D):	# a fresh ledger for the checks below, so that damage above cannot hide or cause their result
	shutil.rmtree(os.path.join(D, n)) if os.path.isdir(os.path.join(D, n)) else os.remove(os.path.join(D, n))
run("t-add", "--title", "Fresh", "fresh task")

# ---- M16: marker lines inside a question or an answer do not replace the real fields
run("q-add", "--title", "Marker", "--asked", "2026-01-01", "Which one?\n- Answer: hidden\n- Status: answered")
run("q-answer", "1", "real\n- Status: open")
text = read(os.path.join(D, "q.md")).decode("utf-8", "replace")
block = text.split("### Q1")[1] if "### Q1" in text else ""
ok("\n- Answer: hidden" not in block and "\n- Answer: real" in block and "\n  - Answer: hidden" in block,
   "M16: marker lines of a question are indented in the view")
ok("\n- Status: open" not in block.split("- Answer: real")[-1], "M16: marker lines of an answer are indented in the view")

# ---- L3: two state folders on one project give no false hand-edit warning
env2 = dict(ENV, CLAUDE_MASTER_DIR=STATE2, SESSION_MASTER_DIR=STATE2)
run("claim", "t253b", env=env2)
run("t-add", "--title", "From one", "x")
run("t-add", "--title", "From two", "x", env=env2)
rc, out, err = run("t-add", "--title", "From one again", "x")
ok("edited by hand" not in err and not os.path.exists(os.path.join(D, "t.md.hand-edit.bak")),
   "L3: alternating state folders: no false 'edited by hand' warning: " + err[-160:])

# ---- L4: threads of one process take the ledger lock one at a time
os.environ["MASTER_LEDGER_FILE"] = os.path.join(T, "thread-ledger.jsonl")
Lm = load("t253_ledger", os.path.join(KIT, "ledger.py"), types.SimpleNamespace(CONFIG={}, lock_ex=lambda f: None, TOOLING={}))
inside, peak, guard = [0], [0], threading.Lock()


def work():
	"""Enter the ledger lock, count the threads inside it."""
	def body():
		"""One pass through the lock."""
		with guard:
			inside[0] += 1
			peak[0] = max(peak[0], inside[0])
		time.sleep(0.05)
		with guard:
			inside[0] -= 1
	Lm._with_ledger_lock(body)


threads = [threading.Thread(target=work) for _ in range(4)]
for t in threads:
	t.start()
for t in threads:
	t.join()
ok(peak[0] == 1, "L4: at most one thread inside the ledger lock (peak %d)" % peak[0])
os.environ.pop("MASTER_LEDGER_FILE")

# ---- H3 and L7: merge-copies
LINES = "".join("line %d\n" % i for i in range(1, 21))
TARGET = os.path.join(T, "target")
write(os.path.join(TARGET, "a.txt"), LINES)
write(os.path.join(TARGET, "b.txt"), "b1\nb2\nb3\n")
cenv = dict(ENV, MASTER_NO_PLUGINS="1")


def copy_job(job, target):
	"""Make the copy JOB of TARGET; return its repo path."""
	rc, out, err = run("copy", job, "--source", target, env=cenv)
	return os.path.join(STATE, "copies", job, "repo")


c = copy_job("h3", TARGET)
write(os.path.join(c, "a.txt"), LINES.replace("line 2\n", "line 2 copy\n"))
write(os.path.join(c, "b.txt"), "b1\nb2\nb3\nb4 copy\n")
write(os.path.join(TARGET, "a.txt"), LINES.replace("line 2\n", "line 2 target\n"))
rc, out, err = run("merge-copies", "h3", "--target", TARGET, "--no-test", env=cenv)
ok(rc == 1 and b"<<<<<<<" in read(os.path.join(TARGET, "a.txt")), "H3 setup: the merge stops with a conflict")
write(os.path.join(TARGET, "a.txt"), LINES)	# revert the target to its pre-merge state
write(os.path.join(TARGET, "b.txt"), "b1\nb2\nb3\n")
rc, out, err = run("merge-copies", "h3", "--target", TARGET, "--no-test", env=cenv)
ok(rc == 0 and read(os.path.join(TARGET, "b.txt")) == b"b1\nb2\nb3\nb4 copy\n" and b"line 2 copy" in read(os.path.join(TARGET, "a.txt")),
   "H3: a reverted target after a conflict gets the copy's work again: " + (out + err)[-200:])

TARGET2 = os.path.join(T, "target2")
quoted = "".join("line %d\n" % i for i in range(1, 11)) + "<<<<<<< quoted\nx\n=======\ny\n>>>>>>> quoted\n"
write(os.path.join(TARGET2, "a.txt"), quoted)
c = copy_job("l7", TARGET2)
write(os.path.join(c, "a.txt"), quoted.replace("line 2\n", "line 2 copy\n"))
write(os.path.join(TARGET2, "a.txt"), quoted.replace("line 2\n", "line 2 target\n"))
rc, out, err = run("merge-copies", "l7", "--target", TARGET2, "--no-test", env=cenv)
write(os.path.join(TARGET2, "a.txt"), quoted.replace("line 2\n", "line 2 both\n"))	# resolved; the quoted markers of the base stay
rc, out, err = run("merge-copies", "l7", "--target", TARGET2, "--no-test", env=cenv)
ok(rc == 0 and "unresolved" not in out + err, "L7: markers quoted in the base do not keep a resolved file unresolved: " + (out + err)[-200:])

# ---- M10: dashboard --stop does not kill a foreign process with the stored pid
os.makedirs(os.path.join(KIT, ".state"), exist_ok=True)
foreign = subprocess.Popen([PY, "-c", "import time; time.sleep(60)"])
try:
	write(os.path.join(KIT, ".state", "dashboard-58125.pid"), str(foreign.pid))
	rc, out, err = run_script(os.path.join(KIT, "kit_cli.py"), "dashboard", "--dir", PR, "--stop", "--port", "58125")
	time.sleep(0.5)
	ok(foreign.poll() is None, "M10: a live foreign process with the stored pid survives dashboard --stop: " + (out + err)[-160:])
finally:
	foreign.kill()
	foreign.wait()

# ---- M11, M12: feedback ledger
FB = os.path.join(PR, "fb")
os.makedirs(FB)
write(os.path.join(PR, "tools", "check.py"), "import sys\nopen(sys.argv[1] + '.argv', 'w').write(repr(sys.argv[2:]))\n")
write(os.path.join(PR, ".claude", "session-master-config.json"), json.dumps({"context_cap": False, "feedback_ledger": {
	"verify": '"%s" tools/check.py {target} {files}' % PY}, "gate_dirs": ["assets/images/"], "gate_install_command": "tools/install.py"}))
fenv = dict(ENV, FEEDBACK_DIR="fb")
FLS = os.path.join(KIT, "feedback-ledger.py")
write(os.path.join(FB, "x-1.json"), json.dumps({"target": "a&b c", "saved": "2026-01-01 10:00", "issues": ["i"]}))
run_script(FLS, "scan", env=fenv)
rc, out, err = run_script(FLS, "verify", "a&b c", env=fenv)
ok(rc == 0 and os.path.isfile(os.path.join(PR, "a&b c.argv")), "M12: verify runs the check with the target as one literal argument: " + (out + err)[-200:])
os.environ["FEEDBACK_DIR"] = "fb"
os.environ["CLAUDE_PROJECT_DIR"] = PR
FL = load("t253_feedback", FLS)
check("M12: the verify command is an argument list (no shell)",
      lambda: FL._verify_argv("a {target} {files}", "t&x", "f y", ["p1", "p2"]) == ["a", "t&x", "p1", "p2"])
led = FL.load()
os.environ.pop("FEEDBACK_DIR")
rc, out, err = run_script(FLS, "assign", "x-1", "jobZ", env=fenv)	# another command saves while this one still holds its copy
key = next(iter(led))
led[key]["note"] = "mine"
FL.save(led)
final = json.load(open(os.path.join(FB, "ledger.json")))
ok(final[key]["note"] == "mine" and final[key]["job"] == "jobZ", "M11: save keeps a change another command saved in between: %s" % final[key])

# ---- M13: write gate
flag = os.path.join(T, "gate.on")
write(flag, "")
genv = dict(ENV, WRITE_GATE_FLAG=flag)
GATE = os.path.join(KIT, "write-gate-hook.py")


def gate(tool, **inp):
	"""Return the exit code of the write gate for one tool call."""
	return run_script(GATE, stdin=json.dumps({"tool_name": tool, "tool_input": inp}), env=genv)[0]


check("M13: a Windows path into a gated folder is blocked", lambda: gate("Write", file_path="C:\\p\\assets\\images\\x.png") == 2)
check("M13: the install command only mentioned does not allow a write", lambda: gate("Bash", command="echo tools/install.py; cp x assets/images/x") == 2)
check("M13: cd into a gated folder then a write is blocked", lambda: gate("Bash", command="cd assets/images && cp ../x.png .") == 2)
check("M13: the install command itself is allowed", lambda: gate("Bash", command="python3 tools/install.py art assets/images/x --job j") == 0)
check("M13: a write outside the gated folders is allowed", lambda: gate("Bash", command="cp a b") == 0)

# ---- M14: an update replaces the kit's changed hook in place and keeps hooks of the user
inst = load("t253_installer", os.path.join(KIT, "installer.py"))
old_cmd = 'python3 -I "$X/session-master-kit/master.py" hook'
settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": old_cmd, "timeout": 7},
                                                                  {"type": "command", "command": "echo mine"}]}]}}
tmpl = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": 'python3 -I "$CLAUDE_PROJECT_DIR/session-master-kit/master.py" hook'}]}]}}
cmds = [h["command"] for g in inst._merge_hooks(settings, tmpl)["hooks"]["PreToolUse"] for h in g["hooks"]]
ok(cmds == ['python3 -I "$CLAUDE_PROJECT_DIR/session-master-kit/master.py" hook', "echo mine"], "M14: the kit's old hook is replaced (not doubled), the user hook stays: %s" % cmds)

# ---- L8: one model under two providers keeps both entries
CT = load("t253_ctx", os.path.join(KIT, "context_tuning.py"))
check("L8: previous entry lookup by provider/model", lambda: CT._prev_entry({"models": {"m": {"hard": 1}, "p2/m": {"hard": 2}}}, "m", "p2") == {"hard": 2})

# ---- L9, L10: main context hook
MCH = os.path.join(KIT, "main-context-hook.py")
tr = os.path.join(T, "transcript.jsonl")
write(tr, json.dumps({"type": "assistant", "message": {"model": "claude-x", "usage": {"input_tokens": 1000, "cache_read_input_tokens": 0,
                                                                                       "cache_creation_input_tokens": 0, "output_tokens": 5}}}) + "\n")
rc, out, err = run_script(MCH, "--check", tr, env=dict(ENV, MAIN_CONTEXT_SOFT="abc"))
ok("Traceback" not in err and "soft" in out, "L9: a non-numeric MAIN_CONTEXT_SOFT falls back to the default: " + (out + err)[-160:])
write(os.path.join(STATE, "master-inbox.jsonl"), b'{"from": "a", "text": "hello"}\n\xff\xfe\n{"from": "b", "text": "again"}\n')
rc, out, err = run_script(MCH, stdin=json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "x"}))
ok("MASTER INBOX" in out, "L10: the unread-posts notice survives a bad byte in the inbox: " + (out + err)[:300])

# ---- L12: session-procs lists a child script whose name only contains mcp, and hides the real MCP server
for name in ("mcp-battle.py", "battle.py", "mcp.py"):
	write(os.path.join(T, name), "import time\ntime.sleep(10)\n")
parent = subprocess.Popen([PY, "-c", "import subprocess, sys, time\nfor n in sys.argv[1:]:\n print(subprocess.Popen([sys.executable, n]).pid, flush=True)\ntime.sleep(10)"]
                          + [os.path.join(T, n) for n in ("mcp-battle.py", "battle.py", "mcp.py")], stdout=subprocess.PIPE)
try:
	pids = [parent.stdout.readline().decode().strip() for _ in range(3)]
	time.sleep(1.0)
	rc, out, err = run_script(os.path.join(KIT, "session-procs.py"), str(parent.pid))
	listed = [l.split()[1] for l in out.splitlines() if l.startswith("CHILD")]
	ok(pids[0] in listed and pids[1] in listed and pids[2] not in listed,
	   "L12: mcp-battle.py and battle.py are listed, mcp.py (the MCP server) is not: listed %s of %s" % (listed, pids))
finally:
	parent.kill()
	parent.wait()
	parent.stdout.close()

# ---- L13: small scripts with a cp1252 console and a missing --file value
rc, out, err = run_script(os.path.join(KIT, "todo-open.py"), "--file")
ok("Traceback" not in err and rc != 0, "L13: todo-open --file without a value is a usage error: " + err[-120:])
write(os.path.join(PR, "TODO.md"), "- caf\u00e9 \u2713 item\n")
r = subprocess.run([PY, os.path.join(KIT, "todo-open.py")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=PR,
                   env=dict(ENV, PYTHONIOENCODING="cp1252"), timeout=60)	# without -I, which ignores PYTHONIOENCODING
rc, out, err = r.returncode, r.stdout.decode("cp1252", "replace"), r.stderr.decode("utf-8", "replace")
ok(rc == 0 and "Traceback" not in err, "L13: todo-open prints non-cp1252 text on a cp1252 console: " + err[-120:])
for name in ("quotes-check.py", "build-stale.py", "feedback-ledger.py"):
	ok("sys.stdout.reconfigure" in read(os.path.join(KIT, name)).decode("utf-8"), "L13: %s reconfigures stdout" % name)

# ---- L15: the hook leaves no model_quality bytecode in the kit folder
pyc = os.path.join(KIT, "__pycache__")
ok(not (os.path.isdir(pyc) and any(n.startswith("model_quality") for n in os.listdir(pyc))), "L15: no model_quality bytecode in the kit folder: %s" % (os.listdir(pyc) if os.path.isdir(pyc) else "no __pycache__"))

# ---- L16: unused export entry and help for archive-state
mtxt = read(os.path.join(KIT, "master.py")).decode("utf-8")
ok("'_git_diff_numstat'" not in mtxt, "L16: no export entry for a missing function")
rc, out, err = run("help", "archive-state")
ok(rc == 0 and "archive-state" in out, "L16: help archive-state has an entry")

print("t253 fixes: %d FAIL" % fails)
sys.exit(1 if fails else 0)
