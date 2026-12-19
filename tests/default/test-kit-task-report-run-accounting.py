#!/usr/bin/env python3
"""Completion reporting across repeated runs (any OS, Python 3.8+, stdlib only, synthetic data): a later run of the same job adds its own
tokens to the linked task while a repeated agent-done of one run adds nothing, task events carry the run ID, and a forced status
publication keeps the replaced report of the earlier run next to the new one.
Usage: python3 test-kit-task-report-run-accounting.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitrpt-"))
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


def run(*args, timeout=120):
	"""Run master.py with ARGS in the isolated project; return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=timeout)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def token_events(task):
	"""The "tokens" events of TASK in the tasks ledger, in file order."""
	try:
		rows = [json.loads(l) for l in open(LEDGER) if l.strip()]
	except OSError:
		rows = []
	return [r for r in rows if r.get("kind") == "t" and r.get("event") == "tokens" and r.get("id") == task]


def status_path(job):
	"""Path of the status file of JOB inside the isolated project."""
	return os.path.join(P, job + ".md")


def add(job, final_text=None):
	"""Write the status file of JOB (a final STATUS line when FINAL_TEXT is given) and register the job linked to task 1."""
	open(status_path(job), "w").write("Hard rules read\n- step\n" + (final_text or ""))
	return run("agent-add", "--from", "me", job, "work", "--status", status_path(job), "--task", "1", "--no-work-dir")


run("ledger-import")
run("t-add", "--title", "One", "First task")

# run 1
add("t1-rerun")
open(status_path("t1-rerun"), "a").write("STATUS: DONE\n")
run("agent-done", "t1-rerun", "--tokens", "100", "--model", "sonnet")
first = token_events(1)
ok(len(first) == 1 and first[0].get("tokens") == 100, "the first run records its tokens on the task", first)
ok(bool(first and first[0].get("run_id")), "the task event names the run that spent the tokens", first)

# the same run again: nothing is added twice
rc, out = run("agent-done", "t1-rerun", "--tokens", "100", "--model", "sonnet")
ok(sum(e.get("tokens", 0) for e in token_events(1)) == 100, "a repeated agent-done of one run adds nothing", out)

# run 2 of the same job (the finished job is registered again): its tokens are added, history stays
add("t1-rerun")
run("agent-done", "t1-rerun", "--tokens", "50", "--model", "sonnet")
events = token_events(1)
ok([e.get("tokens") for e in events] == [100, 50], "a later run of the same job adds its own tokens", events)
ok(len({e.get("run_id") for e in events}) == 2, "the two task events carry different run IDs", events)
run("agent-done", "t1-rerun", "--tokens", "50", "--model", "sonnet")
ok(sum(e.get("tokens", 0) for e in token_events(1)) == 150, "repeating the second run adds nothing either", token_events(1))

# a manual t-tokens record of the agent (no run ID) still blocks a duplicate agent-done of any run
run("t-add", "--title", "Two", "Second task")
open(status_path("t2-manual"), "w").write("Hard rules read\nSTATUS: DONE\n")
run("agent-add", "--from", "me", "t2-manual", "work", "--status", status_path("t2-manual"), "--task", "2", "--no-work-dir")
run("t-tokens", "2", "70", "--agent", "t2-manual")
run("agent-done", "t2-manual", "--tokens", "70", "--model", "sonnet")
ok(sum(e.get("tokens", 0) for e in token_events(2)) == 70, "a manual record without a run still prevents a duplicate", token_events(2))

PROCS = os.path.join(STATE, "procs.json")


def edit_entry(job, **fields):
	"""Set FIELDS on the registry entry of JOB (the file keeps its list or object shape)."""
	data = json.load(open(PROCS))
	rows = data if isinstance(data, list) else data.get("procs", [])
	for e in rows:
		if e.get("agent") == job:
			e.update(fields)
	json.dump(data, open(PROCS, "w"))


def new_task(title):
	"""Add a task and return its number."""
	rc, out = run("t-add", "--title", title, title + " work")
	return int(out.split("added T", 1)[1].split(":", 1)[0])


def register(job, task):
	"""Register JOB linked to TASK with a status file that has no final line."""
	open(status_path(job), "w").write("Hard rules read\n- step\n")
	return run("agent-add", "--from", "me", job, "work", "--status", status_path(job), "--task", str(task), "--no-work-dir")


# an unreadable end time leaves the time unknown; a readable one is used
t_bad, t_good = new_task("Bad end"), new_task("Good end")
register("bad-end", t_bad)
edit_entry("bad-end", ended="not a time", done_by="status file")
run("agent-done", "bad-end", "--tokens", "10", "--model", "sonnet")
events = token_events(t_bad)
ok(len(events) == 1 and events[0].get("tokens") == 10 and "seconds" not in events[0], "an unreadable end time records no seconds", events)
register("good-end", t_good)
data = json.load(open(PROCS))
added = next(e for e in (data if isinstance(data, list) else data.get("procs", [])) if e.get("agent") == "good-end")["added"]
edit_entry("good-end", ended=added, done_by="status file")
run("agent-done", "good-end", "--tokens", "10", "--model", "sonnet")
events = token_events(t_good)
ok(len(events) == 1 and "seconds" in events[0], "a readable end time still records the time", events)

# t-done and t-prerelease name linked agents and missing token records without failing
t_run, t_none, t_full, t_free = (new_task(x) for x in ("Running", "No tokens", "With tokens", "No agent"))
register("running-agent", t_run)
rc, out = run("t-done", str(t_run), "finished early")
ok(rc == 0 and "T%d done" % t_run in out and "running-agent" in out and "not marked done" in out, "t-done warns about a linked agent that is not done", out)
register("silent-agent", t_none)
run("agent-done", "silent-agent")
rc, out = run("t-prerelease", str(t_none), "waiting")
ok(rc == 0 and "silent-agent" in out and "no token record" in out and "unknown" in out, "t-prerelease names a finished agent without a token record", out)
ok(all("tokens" not in e for e in token_events(t_none)), "the note does not write a zero token record", token_events(t_none))
register("counted-agent", t_full)
run("agent-done", "counted-agent", "--tokens", "5", "--model", "sonnet")
rc, out = run("t-done", str(t_full), "ok")
ok(rc == 0 and "no token record" not in out and "not marked done" not in out, "a counted agent adds no note", out)
rc, out = run("t-done", str(t_free), "ok")
ok(rc == 0 and "WARNING" not in out and "NOTE" not in out, "a task without linked agents adds no note", out)

# t-trace shows an unknown count as unknown, never as 0
rc, out = run("t-trace", str(t_none))
ok("no token count recorded for agent silent-agent" in out, "t-trace names the finished agent without a token count", out)
t_secs = new_task("Time only")
register("secs-agent", t_secs)
run("agent-done", "secs-agent", "--seconds", "60")
events = token_events(t_secs)
ok(len(events) == 1 and events[0].get("seconds") == 60 and "tokens" not in events[0], "a run with time and no count records only the time", events)
rc, out = run("t-trace", str(t_secs))
ok("tokens=0" not in out and "no token count recorded for agent secs-agent" in out, "a record with time only is not shown as 0 tokens", out)

# forced status publication keeps the earlier report
os.environ.update(ENV)
D_KIT = tkit.load("dashboard", folder=os.path.join(P, "session-master-kit"))
KM = D_KIT.M
from smk.session import home  # noqa: E402
repo, root = os.path.join(T, "repo"), os.path.join(T, "copyroot")
folder = os.path.join("docs", "agent-status")
for base in (repo, root):
	os.makedirs(os.path.join(base, folder))
src, dst = os.path.join(root, folder, "jobx.md"), os.path.join(repo, folder, "jobx.md")


def publish(text, **kw):
	"""Write TEXT as the copy's final report and publish it; return (result, error text)."""
	open(src, "w", newline="").write(text)
	with patch.object(home, "REPO", repo):
		try:
			return KM.collect_status("jobx", root, os.path.join(folder, "jobx.md"), **kw), ""
		except FileExistsError as ex:
			return None, str(ex)


def kept():
	"""The preserved earlier reports of jobx, as {name: text}."""
	return {n: open(os.path.join(repo, folder, n)).read() for n in sorted(os.listdir(os.path.join(repo, folder))) if ".prev-" in n}


one, two, three = "a\nSTATUS: DONE\n", "b\nSTATUS: DONE\n", "c\nSTATUS: DONE\n"
res, err = publish(one)
ok(res is True and open(dst).read() == one and not kept(), "the first final report is published", (res, err))
res, err = publish(two)
ok(res is None and "--force" in err and open(dst).read() == one and not kept(), "a different report is not replaced without force", (res, err))
res, err = publish(two, force=True)
ok(res is True and open(dst).read() == two and list(kept().values()) == [one], "force replaces it and keeps the earlier report", (res, err, kept()))
res, err = publish(two, force=True)
ok(res is False and len(kept()) == 1, "publishing the same report again changes nothing", (res, err, kept()))
res, err = publish(three, force=True)
ok(res is True and open(dst).read() == three and sorted(kept().values()) == [one, two], "every replaced report stays", (res, err, kept()))
res, err = publish(one, force=True, dry=True)
ok(res is True and open(dst).read() == three and len(kept()) == 2, "a dry run writes nothing", (res, err, kept()))

print("FAILED %d" % fails if fails else "ALL PASSED")
sys.exit(1 if fails else 0)
