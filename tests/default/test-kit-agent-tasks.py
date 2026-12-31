#!/usr/bin/env python3
"""Agents belong to tasks (any OS, Python 3.12+, stdlib only): the link from the job name / the description, unassigned markers and share,
default kind, late link with agent-done, one measurement per run (repeat, parallel appends), orphaned agent that resumes and finishes.
Usage: python3 test-kit-agent-tasks.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitagt-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
fails = 0


def ok(cond, what, extra=""):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what + ("" if cond else "\n" + str(extra)[:3000]))
	if not cond:
		fails += 1


HOME, STATE, P, D = (os.path.join(T, x) for x in ("home", "state", "proj", "docs"))
for d in (HOME, STATE, D):
	os.makedirs(d)
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
QF, TF, LEDGER = os.path.join(D, "q.md"), os.path.join(D, "t.md"), os.path.join(D, "ledger.jsonl")
open(QF, "w").write("# Open questions\n\n## Open\n\n## Answered\n\n")
open(TF, "w").write("# Open tasks\n\n## Open\n\n## Done\n\n")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE,
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1", MASTER_TEST_LOAD="1",
           MASTER_NO_BUILD_CHECK="1", MASTER_QUESTIONS_FILE=QF, MASTER_TASKS_FILE=TF, MASTER_LEDGER_FILE=LEDGER, SESSION_MASTER_KIT_LEDGER_OK="1",
           SESSION_MASTER_PROVIDER="claude", AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8",
           HOME=HOME, USERPROFILE=HOME, CODEX_HOME=os.path.join(HOME, ".codex"))
for _k in ("MASTER_TASK_PROJECT", "CLAUDE_RAG_DIR"):
	ENV.pop(_k, None)
M = os.path.join(P, "session-master-kit", "master.py")
TL = LEDGER


def run(*args, timeout=600):
	"""Run master.py with ARGS in the isolated project; return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=timeout)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def procs():
	"""The registry entries."""
	d = json.load(open(os.path.join(STATE, "procs.json")))
	return d if isinstance(d, list) else d.get("procs", [])


def entry(job):
	"""Registry entry of JOB."""
	return next((e for e in procs() if e.get("agent") == job), None)


def rows(job=None):
	"""Token-ledger rows (of agent JOB)."""
	try:
		values = {}
		for line in open(TL):
			values.update(json.loads(line)["put"])
		out = [dict(row, kind=row.get("agent_kind", "?"), **values.get(key + "/usage", {}))
		       for key, row in values.items() if key.startswith("R:") and "/" not in key and "time" in row]
	except OSError:
		out = []
	return [r for r in out if job is None or r.get("agent") == job]


def status_file(job, final=False):
	"""Create the status file of JOB; return its path."""
	p = os.path.join(P, job + ".md")
	open(p, "w").write("Hard rules read\n- step\n" + ("STATUS: DONE\n" if final else ""))
	return p


def add(job, what="work", *extra):
	"""agent-add JOB with a status file."""
	return run("agent-add", "--from", "me", job, what, "--status", status_file(job), *extra, "--no-work-dir")


run("ledger-import")
run("t-add", "--title", "One", "--category", "code", "First task")
run("t-add", "--title", "Two", "Second task")

# link from the job name / the description / nothing
run("brief", "t2-named", "--no-work-dir")
e = entry("t2-named") or {}
ok(e.get("tasks") == [2], "brief links the agent from the t<N>- job name", e)
add("t1-t2-both")
ok((entry("t1-t2-both") or {}).get("tasks") == [1, 2], "two numbers in the job name link both tasks")
add("described", "fix T2 in the report")
e = entry("described") or {}
ok(e.get("tasks") == [2] and e.get("tasks_from") == "description", "description T<n> links the agent", e)
add("t9-unknown", "no such task")
ok("tasks" not in (entry("t9-unknown") or {"tasks": 1}), "a number without a task in the ledger is not linked")
add("explicit-job", "see T2", "--task", "1")
ok((entry("explicit-job") or {}).get("tasks") == [1], "--task wins over the description")
add("lonely")
ok("tasks" not in (entry("lonely") or {"tasks": 1}), "a job without any number stays unlinked")

# unassigned markers
rc, out = run("procs")
ok("lonely UNKNOWN [unassigned]" in out and "t2-named REGISTERED [unassigned]" not in out, "procs marks only the unlinked agents", out)
rc, out = run("status-all")
ok("lonely UNKNOWN [unassigned]" in out and "unassigned: 2 of 6" in out, "status-all marks them and counts them", out)

# kind: from the task category; explicit wins
run("agent-done", "described", "--tokens", "100", "--model", "sonnet")
ok((rows("described") or [{}])[0].get("kind") == "?", "no linked category: the kind stays ?", rows("described"))
run("agent-done", "explicit-job", "--tokens", "200", "--model", "sonnet")
ok((rows("explicit-job") or [{}])[0].get("kind") == "code", "kind = category of the linked task", rows("explicit-job"))
run("agent-done", "t1-t2-both", "--tokens", "300", "--model", "sonnet", "--kind", "docs")
ok((rows("t1-t2-both") or [{}])[0].get("kind") == "docs", "an explicit --kind wins", rows("t1-t2-both"))

# repeated agent-done: one ledger row; the second call may add the link
rc, out = run("agent-done", "explicit-job", "--tokens", "200", "--model", "sonnet")
ok(len(rows("explicit-job")) == 1 and "not added again" in out, "a repeated agent-done adds no second ledger row", out)
run("agent-done", "lonely", "--tokens", "500", "--model", "sonnet")
ok(len(rows("lonely")) == 1 and not rows("lonely")[0].get("tasks"), "unlinked ledger row")
rc, out = run("tokens")
ok("unassigned agents: " in out and "% of the agent tokens" in out, "tokens prints the unassigned share", out)
rc, out = run("agent-done", "lonely", "--task", "2")
ok(len(rows("lonely")) == 1 and rows("lonely")[0].get("tasks") == [2], "agent-done --task links the existing row later", (out, rows("lonely")))
rc, out = run("t-show", "2")
ok("500" in out, "the late link gives the tokens to the task", out)
ok(len(rows("lonely")) == 1 and rows("lonely")[0].get("tokens") == 500, "late link keeps one row with the same tokens")

# a task number that does not exist: a warning, not a refusal
rc, out = add("early", "work", "--task", "1,77,78")
ok(rc == 0 and "WARNING: no such task T77, T78: " in out and (entry("early") or {}).get("tasks") == [1, 77, 78], "agent-add warns about unknown tasks and registers", out)
rc, out = add("known", "work", "--task", "1,2")
ok(rc == 0 and "no such task" not in out, "no warning for tasks that exist", out)

# parallel agent-done: every row complete, none lost
names = ["par%d" % i for i in range(8)]
for n in names:
	add(n)
ps = [subprocess.Popen([sys.executable, "-I", M, "agent-done", n, "--tokens", "10", "--model", "sonnet"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, env=ENV, cwd=P) for n in names]
for p in ps:
	p.wait(timeout=600)
got = {r["agent"] for r in rows() if r["agent"].startswith("par")}
ok(got == set(names), "parallel agent-done: all rows written", got)
raw = open(TL).read().splitlines()
ok(all(json.loads(l) for l in raw), "every ledger line is valid JSON")

# orphaned agent that resumes and finishes: new end time, announced by proc-wait
add("revived", "was orphaned")
procs_path = os.path.join(STATE, "procs.json")
data = json.load(open(procs_path))
lst = data if isinstance(data, list) else data["procs"]
for x in lst:
	if x.get("agent") == "revived":
		x.update(orphaned=True, ended="2020-01-01 00:00:00", added=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 3600)))
json.dump(data, open(procs_path, "w"))
status_file("revived", final=True)
rc, out = run("proc-wait", timeout=300)
e = entry("revived") or {}
ok(e.get("done") and not e.get("orphaned") and str(e.get("ended", "")) >= time.strftime("%Y-"), "resumed orphan gets a new end time", e)
ok("AGENT revived DONE" in out, "proc-wait announces the resumed orphan", out)
rc, out = run("agent-done", "revived", "--tokens", "50", "--model", "sonnet")
ok(rows("revived") and 3500 <= rows("revived")[0].get("seconds", 0) <= 7200, "agent-done of the resumed orphan: finite duration", rows("revived"))

print("FAILED %d" % fails if fails else "ALL PASSED")
sys.exit(1 if fails else 0)
