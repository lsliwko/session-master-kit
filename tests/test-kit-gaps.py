#!/usr/bin/env python3
"""Session-master kit 9.3.0 tests, any OS (Python 3.8+, stdlib only): unregistered/quiet agent status files (claim, status-all),
`brief` registers the agent, flag-like text refused (after-demo, post, q-add, t-add), detached after-demo watcher, load/agent WARNINGs.
Usage: python3 test-kit-gaps.py KIT_FOLDER_OR_ZIP
Testing a project's own copy of master.py (same code, other project config): KIT_TEST_MASTER=<its master.py> (copied over the kit's),
KIT_TEST_STATE=<the state dir that copy uses> (point $HOME at a temp folder first), KIT_TEST_COPY="SRC=DEST_IN_PROJECT;..." (extra files)."""
import atexit
import json, os, shutil, subprocess, sys, tempfile, time, zipfile

SRC = sys.argv[1]
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit93-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
if os.path.isdir(SRC):
	shutil.copytree(SRC, P, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
else:
	zipfile.ZipFile(SRC).extractall(P)
if os.environ.get("KIT_TEST_MASTER"):
	shutil.copy(os.environ["KIT_TEST_MASTER"], os.path.join(P, "session-master-kit", "master.py"))
for pair in filter(None, os.environ.get("KIT_TEST_COPY", "").split(";")):
	s, d = pair.split("=", 1)
	os.makedirs(os.path.dirname(os.path.join(P, d)), exist_ok=True)
	shutil.copy(s, os.path.join(P, d))
ST = os.environ.get("KIT_TEST_STATE") or os.path.join(T, "state")
BASE = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
            MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"), MASTER_TASKS_FILE=os.path.join(T, "t.md"),
            PYTHONIOENCODING="utf-8", MASTER_TEST_LOAD="1", AFTER_DEMO_POLL="0.3", AFTER_DEMO_BUSY="[]")
M = os.path.join(P, "session-master-kit", "master.py")
SD = os.path.join(P, "docs", "agent-status")
fails = 0


def ok(cond, what):
	"""Print a PASS or FAIL line for COND and count the failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def run(*args, env=None, split=False):
	"""Run master.py ARGS; return (exit code, output) or (exit code, stdout, stderr) when SPLIT."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env or BASE, cwd=P, timeout=120)
	o, e = r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
	return (r.returncode, o, e) if split else (r.returncode, o + e)


def status_file(name, text, age_s=0):
	"""Write the status file NAME with TEXT, AGE_S seconds old; return its path."""
	p = os.path.join(SD, name + ".md")
	with open(p, "w", encoding="utf-8") as f:
		f.write(text)
	if age_s:
		t = time.time() - age_s
		os.utime(p, (t, t))
	return p


def procs():
	"""Return the process registry (empty when missing)."""
	try:
		return json.load(open(os.path.join(ST, "procs.json"), encoding="utf-8"))
	except Exception:
		return []


# ---- gap 1+2: unregistered status files, QUIET > 1 h ----
status_file("ghost-live", "Hard rules read: docs/hard-rules.md\n- step one\n")
status_file("ghost-dead", "Hard rules read: docs/hard-rules.md\n- started\n", age_s=2 * 3600)
status_file("ghost-done", "- x\nSTATUS: DONE\n")
status_file("ghost-old", "- x\n", age_s=30 * 3600)
status_file("reg-job", "- step\n")
run("agent-add", "--from", "me", "reg-job", "registered", "--status", "docs/agent-status/reg-job.md")
status_file("inline-done", "- installed, tests OK; STATUS: DONE\nTOKENS: 1,000 (m, k, 2026-12-07 10:00)\n")
status_file("died-job", "Hard rules read: docs/hard-rules.md\n- started\n")
run("agent-add", "--from", "me", "died-job", "died", "--status", "docs/agent-status/died-job.md")
run("agent-done", "died-job")
t0 = time.time() - 2 * 3600
os.utime(os.path.join(SD, "died-job.md"), (t0, t0))
rc, out = run("status-all")
ok("inline-done" not in out, "status-all: `...; STATUS: DONE` + trailing TOKENS line counts as finished")
ok("died-job QUIET > 1 h NO STATUS LINE" in out, "status-all: agent marked done without a STATUS line, quiet 2 h -> QUIET > 1 h NO STATUS LINE")
rc, out = run("status-all")
ok(rc == 0 and "ghost-live UNREGISTERED" in out and "step one" in out, "status-all lists an unregistered status file")
ok("ghost-dead QUIET > 1 h UNREGISTERED" in out, "status-all: unregistered + not updated for 2 h -> QUIET > 1 h")
ok("ghost-done" not in out and "ghost-old UNREGISTERED" not in out and "ghost-old QUIET" not in out,
   "status-all skips STATUS: DONE files and files older than 24 h (9.6.0: an old one only gets a close-status hint)")
ok("reg-job RUNNING" in out and "reg-job UNREGISTERED" not in out, "registered agent is not UNREGISTERED")
ok("no running agents" not in out, "status-all with unregistered files does not say 'no running agents'")
rc, out = run("claim", "tester")
q = out.split("QUIET > 1 h: ", 1)[1].split(" -> ")[0] if "QUIET > 1 h: " in out else ""
ok(rc == 0 and "UNREGISTERED: 2 agent status file(s)" in out and "ghost-dead" in q and "NO STATUS LINE: died-job" in out,
   "claim prints the UNREGISTERED line (+ NO STATUS LINE, QUIET > 1 h)")

# ---- gap 1: brief registers the agent ----
rc, out, err = run("brief", "newjob-20261207", split=True)
reg = [e for e in procs() if e.get("agent") == "newjob-20261207"]
ok(rc == 0 and len(reg) == 1 and reg[0]["status"] == "docs/agent-status/newjob-20261207.md", "brief registers the agent with the brief's status file")
ok(reg and reg[0]["owner"] == "tester", "brief: owner = the master's name from the lock")
ok("newjob-20261207-20" not in out and "registered agent newjob-20261207" in err, "brief: dated job -> no doubled date; registration note on stderr")
run("brief", "newjob-20261207")
ok(len([e for e in procs() if e.get("agent") == "newjob-20261207"]) == 1, "brief twice: still one registry entry")
rc, out = run("brief", "plainjob", "--no-register", "--from", "boss")
ok(rc == 0 and not [e for e in procs() if e.get("agent") == "plainjob"], "brief --no-register registers nothing")
rc, out = run("brief", "otherjob", "--from", "boss")
ok([e.get("owner") for e in procs() if e.get("agent") == "otherjob"] == ["boss"], "brief --from sets the owner")
status_file("newjob-20261207", "- started\n")
rc, out = run("status-all")
ok("newjob-20261207 UNREGISTERED" not in out, "a briefed agent's status file is not UNREGISTERED")
rc, out = run("brief", "--model", "x")
ok(rc != 0, "brief with a flag instead of JOB -> usage error")

# ---- gap 3: flag-like text refused, nothing written ----
rc, out = run("after-demo", "--list")
ok(rc != 0 and "after-demo-list" in out and "nothing queued" in out, "after-demo --list -> usage error with the after-demo-list hint")
ok(not os.path.exists(os.path.join(ST, "after-demo-queue.json")) or json.load(open(os.path.join(ST, "after-demo-queue.json"))) == [], "after-demo --list queued nothing")
rc, out = run("post", "--from", "me", "--urgent", "text")
ok(rc != 0 and not os.path.exists(os.path.join(ST, "master-inbox.jsonl")), "post with an unknown flag -> usage error, nothing posted")
rc, out = run("q-add", "--title", "t", "--bogus", "question?")
ok(rc != 0 and not os.path.exists(os.path.join(T, "q.md")), "q-add with an unknown flag -> usage error, nothing written")
rc, out = run("t-add", "--title", "t", "--bogus", "task")
ok(rc != 0 and not os.path.exists(os.path.join(T, "t.md")), "t-add with an unknown flag -> usage error, nothing written")

# ---- gap 4: after-demo watcher runs DETACHED and is registered detached ----
sl = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"])
flag = os.path.join(T, "ran.txt")
rc, out = run("after-demo", "--pid", str(sl.pid), sys.executable + " -c \"open(r'" + flag + "','w').write('x')\"")
ok(rc == 0 and "started DETACHED pid" in out, "after-demo starts the watcher DETACHED")
w = [e for e in procs() if "after-demo queue watcher" in e.get("what", "")]
ok(len(w) == 1 and w[0].get("detached") is True, "watcher registered as detached")
if w and not sys.platform.startswith("win") and shutil.which("ps"):
	pp = subprocess.run(["ps", "-o", "ppid=", "-p", str(w[0]["pid"])], stdout=subprocess.PIPE).stdout.decode().strip()
	ok(pp == "1", "watcher's parent is init (pid 1), not the queuing process (ppid %s)" % pp)
rc, out = run("procs")
ok("after-demo queue watcher" in out and " detached:" in out, "procs shows the watcher as detached")
sl.wait()
for _ in range(60):
	if os.path.exists(flag):
		break
	time.sleep(0.3)
ok(os.path.exists(flag), "detached watcher ran the queued command after the PID ended")
ok(os.path.exists(os.path.join(ST, "after-demo.log")) and "watcher pid" in open(os.path.join(ST, "after-demo.log")).read(), "watcher writes its own log")

# ---- gap 5: load + heavy-agent WARNINGs (never block) ----
rc, out, err = run("brief", "loadjob", env=dict(BASE, MASTER_TEST_LOAD="18"), split=True)
ok(rc == 0 and "WARNING: 1-minute load 18.0 > 12" in err, "brief warns at 1-minute load 18 (> 12)")
rc, out, err = run("agent-add", "--from", "me", "lowjob", "x", "--status", "docs/agent-status/lowjob.md", split=True)
ok(rc == 0 and "WARNING: 1-minute load" not in err, "no load warning at load 1")
for j in ("h1", "h2"):
	run("agent-add", "--from", "me", j, "x", "--status", "docs/agent-status/%s.md" % j)
rc, out, err = run("agent-add", "--from", "me", "h5", "x", "--status", "docs/agent-status/h5.md", split=True)
ok(rc == 0 and "agents registered RUNNING" not in err, "agent-add has no default count warning")
if not os.environ.get("KIT_TEST_MASTER"):	# a project copy keeps its config in its own code
	cfg = os.path.join(P, ".claude", "session-master-config.json")
	json.dump({"tooling": {"max_heavy_agents": 1}}, open(cfg, "w"))
	rc, out, err = run("brief", "countjob", split=True)
	ok(rc == 0 and "agents registered RUNNING (limit 1" in err, "brief warns at an explicitly configured count")
	json.dump({"tooling": {"max_load": 30, "max_heavy_agents": 99}}, open(cfg, "w"))
	rc, out, err = run("brief", "cfgjob", env=dict(BASE, MASTER_TEST_LOAD="18"), split=True)
	ok("WARNING" not in err, "config max_load / max_heavy_agents raise the limits")
	os.remove(cfg)

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
