#!/usr/bin/env python3
"""Tasks that wait for questions and other tasks (any OS, Python 3.12+, stdlib only): t-block, the derived BLOCKED state in the tasks view
and t-list, free by an answer, a closed and a pre-release task, blocked again by a reopen, refusals (syntax, unknown, itself, circle),
pause / resume / status on a waiting task, archived numbers, an older ledger, the task loop and t-progress --next, dashboard links. Live API checks run in live-task-block.
Usage: python3 test-kit-task-block.py KIT_PROJECT_ROOT"""
import atexit
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kittaskblk-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run


ok = tkit.ok


HOME = os.path.join(T, "home")
STATE = os.path.join(T, "state")
P = os.path.join(T, "proj")
os.makedirs(HOME)
os.makedirs(STATE)
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
D = os.path.join(T, "docs")
os.makedirs(D)
QF, TF, LEDGER = os.path.join(D, "q.md"), os.path.join(D, "t.md"), os.path.join(D, "ledger.jsonl")
open(QF, "w").write("# Open questions\n\n## Open\n\n## Answered\n\n")
open(TF, "w").write("# Open tasks\n\n## Open\n\n## Done\n\n")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE,
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1",
           MASTER_QUESTIONS_FILE=QF, MASTER_TASKS_FILE=TF, MASTER_LEDGER_FILE=LEDGER, SESSION_MASTER_KIT_LEDGER_OK="1",
           SESSION_MASTER_PROVIDER="claude", AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8",
           HOME=HOME, USERPROFILE=HOME, CODEX_HOME=os.path.join(HOME, ".codex"))
for _k in ("MASTER_TASK_PROJECT", "CLAUDE_RAG_DIR"):
	ENV.pop(_k, None)
KIT = os.path.join(P, "session-master-kit")


def run(*args, env=None):
	"""Run master.py with ARGS in the isolated project (ENV plus the optional EXTRA environment); return (exit code, stdout + stderr)."""
	r = fixture_cli.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                   env=dict(ENV, **(env or {})), cwd=P, timeout=600)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


os.makedirs(os.path.join(KIT, "plugins"), exist_ok=True)
shutil.copy(os.path.join(SRC, "examples", "plugins", "task_progress.py"), tkit.kit_path("plugins/task_progress.py", folder=KIT))
with open(os.path.join(STATE, "general-settings.json"), "w") as f:
	json.dump({"follow_master_only": False, "enabled_providers": ["claude", "gpt"]}, f)
def status(n):
	"""Return the Status line value of task N in the generated tasks view (without the date)."""
	block = open(TF, encoding="utf-8").read().split("### T%d |" % n)[1].split("\n### ")[0]
	return re.sub(r" \(\d{4}-\d\d-\d\d\)$", "", re.search(r"(?m)^- Status: (.*)$", block).group(1))


def events():
	"""Return the ledger events."""
	return lf.facts(LEDGER)


tp = tkit.load_path("task_progress_block_test", os.path.join(SRC, "examples", "plugins", "task_progress.py"), register=True)
os.environ.update(MASTER_TASKS_FILE=TF, MASTER_LEDGER_FILE=LEDGER)
master = tkit.load("master")


def offered(rows=()):
	"""Return the task numbers the task loop offers from the current tasks view."""
	return tp._loop_tasks(tp._load_ledger_titles(P, master), list(rows), 0)["pending"]


run("ledger-import")
for i in range(1, 7):
	run("t-add", "--title", "Task %d" % i, "text")
for i in range(1, 4):
	run("q-add", "--title", "Question %d" % i, "text?")
before_text = open(TF, encoding="utf-8").read()
ok(offered() == [1, 2, 3, 4, 5, 6], "the loop offers every open task: %s" % offered())

# refusals change nothing
count = len(events())
for args, text in ((("1", "--on", "Q99"), "no such question or task: Q99"), (("1", "--on", "Q1,T77"), "no such question or task: T77"),
                   (("1", "--on", "T1"), "cannot wait for itself"), (("1", "--on", "416"), "not: 416"), (("1", "--on", ","), "--on needs"),
                   (("99", "--on", "Q1"), "T99"), (("1",), "usage: master.py t-block"), (("--on", "Q1"), "usage: master.py t-block")):
	rc, out = run("t-block", *args)
	ok(rc != 0 and text in out and "Traceback" not in out, "t-block %s is refused: %s" % (" ".join(args), out.strip()))
ok(len(events()) == count and open(TF, encoding="utf-8").read() == before_text, "a refused t-block changes neither the ledger nor the view")

# question and task; the line names what is still open; free without another command
rc, out = run("t-block", "1", "--on", "q1,T2", "needs", "the", "colour")
ok(rc == 0 and "T1 BLOCKED: waits for Q1, T2: needs the colour" in out, "t-block prints the state: " + out)
ok(status(1) == "BLOCKED: waits for Q1, T2: needs the colour", "the tasks view shows it: " + status(1))
ev = events()[-1]
ok((ev["event"], ev["id"], ev["on"], ev["reason"]) == ("block", 1, ["Q1", "T2"], "needs the colour"), "the ledger holds one block event: %s" % ev)
lines = [l for l in run("t-list")[1].splitlines() if l.startswith("T")]
ok(lines[-1].startswith("T1 [Blocked by: Q1, T2: needs the colour"), "t-list shows both dependencies after active tasks: " + lines[-1])
for args in (("t-list", "--full"), ("t-show", "1"), ("status-all",)):
	ok("Blocked by: Q1, T2" in run(*args)[1], " ".join(args) + " identifies both blockers")
ok(1 not in offered() and 2 in offered(), "the loop does not offer the blocked task")
rc, out = run("q-answer", "1", "blue")
ok(rc == 0 and "no longer blocked" not in out and status(1) == "BLOCKED: waits for T2: needs the colour", "one of two is closed: still blocked, only the open one is named: " + status(1))
ok("Blocked by: T2" in run("t-show", "1")[1], "t-show names only the task wait after the question is answered")
rc, out = run("t-done", "2", "made")
ok(rc == 0 and "no longer blocked: T1" in out and status(1) == "open" and 1 in offered(), "t-done of the last one frees the task, the loop offers it at once: " + out)
run("t-reopen", "2")
ok(status(1) == "BLOCKED: waits for T2: needs the colour" and 1 not in offered(), "a reopened task blocks again")
rc, out = run("t-prerelease", "2", "merged")
ok("no longer blocked: T1" in out and status(1) == "open", "DONE, PRE-RELEASE frees it too: " + out)
run("t-resume", "2")
ok(status(1).startswith("BLOCKED: waits for T2"), "a pre-release task that is resumed blocks again")
run("t-prerelease", "2")
run("q-reopen", "1")
ok(status(1).startswith("BLOCKED: waits for Q1"), "a reopened question blocks again: " + status(1))
rc, out = run("q-answer", "1", "green")
ok("no longer blocked: T1" in out and status(1) == "open", "q-answer prints the freed task: " + out)

# an old record of a reopen has no text: the answer before it counts no longer, a merge passes the wait on
OLD = """import sys, json
sys.path.insert(0, sys.argv[1])
import master
master._submod('ledger')
from smk.ledger import replay
def row(k, n, event, **more):
    return dict(kind=k, id=n, event=event, date='2026-01-01', **more)
deps = {}
replay.ledger_replay('t', [row('t', 1, 'add', title='t', text='x'), row('q', 1, 'add', title='one', text='?'), row('q', 2, 'add', title='two', text='?'),
    row('t', 1, 'block', on=['Q1']), row('q', 1, 'answer', text='yes'), row('q', 1, 'reopen'), row('q', 1, 'merge', into=2)], dependencies=deps)
print(json.dumps(deps[1]['remaining']))"""
import kit as old_kit  # noqa: E402
done = subprocess.run([sys.executable, "-I", "-c", OLD, os.path.dirname(old_kit.kit_path("master.py"))], cwd=P, env=ENV, capture_output=True, text=True, timeout=300)
ok(done.stdout.strip() == '["Q2"]', "reopened without a text, then merged: waits for the merged question", done.stdout + done.stderr)

# circles, also over a third task
run("t-block", "3", "--on", "T4")
run("t-block", "4", "--on", "T5")
rc, out = run("t-block", "5", "--on", "Q2,T3")
ok(rc != 0 and "T5 cannot wait in a circle: T5 -> T3 -> T4 -> T5" in out and status(5) == "open", "a circle over two other tasks is refused: " + out)
rc, out = run("t-resume", "3")
ok(rc == 0 and "T3 resumed" in out and "BLOCKED" not in out and status(3) == "open" and 3 in offered(), "t-resume ends the wait by hand")
ok(run("t-block", "5", "--on", "T3")[0] == 0, "without the third wait there is no circle")
rc, out = run("t-done", "3", "ok")
ok("no longer blocked: T5" in out and status(4).startswith("BLOCKED: waits for T5"), "a chain is freed one step at a time: " + out)
run("t-block", "4", "--on", "Q2")
ok(status(4) == "BLOCKED: waits for Q2", "a new t-block replaces the list")
rc, out = run("t-block", "6", "--on", "Q1")
ok(rc == 0 and "not blocked" in out and status(6) == "open", "a wait for a closed number does not block: " + out)

# pause, resume, status, project pause
run("t-pause", "4", "later")
rc, out = run("q-answer", "2", "yes")
ok("no longer blocked" not in out and status(4) == "PAUSED: later", "a paused task is not reported free")
run("q-reopen", "2")
rc, out = run("t-resume", "4")
ok("T4 resumed, still BLOCKED: waits for Q2" in out and status(4) == "BLOCKED: waits for Q2", "a paused task keeps its wait: " + out)
run("t-status", "4", "doing: by hand")
ok(status(4) == "doing: by hand", "t-status ends the wait")
run("t-status", "4", "blocked: waits for a review")
run("q-answer", "2", "yes")
ok(status(4) == "blocked: waits for a review" and run("t-resume", "4")[0] != 0, "a hand-written blocked status stays plain text")
run("t-block", "4", "--on", "Q3")
run("t-pause", "--project", "proj", "stop")
ok(status(4) == "PAUSED: stop", "t-pause --project includes a blocked task: " + status(4))
run("t-resume", "--project", "proj")
ok(status(4) == "BLOCKED: waits for Q3", "t-resume --project gives the wait back")
ok(run("t-block", "2", "--on", "Q3")[0] != 0, "a DONE, PRE-RELEASE task cannot wait")

# progress row: a running task that is blocked is offered once it is free
run("t-est", "6", "--state", "in_progress", "--pct", "40")
run("t-block", "6", "--on", "Q3")
nxt = run("t-progress", "--next")[1]
ok("T1" in nxt and "T6" not in nxt and "T4" not in nxt, "t-progress --next skips blocked tasks: " + nxt)
ok('"state": "idle"' in json.dumps(json.loads(run("t-progress", "6", "--json")[1])), "t-block makes the progress row idle")
rc, out = run("q-add", "--title", "Question 4", "--supersedes", "3", "new?")
ok("no longer blocked" not in out and status(6).startswith("BLOCKED: waits for Q3"), "a superseded question stays awaited: " + out)
rc, out = run("q-answer", "4", "yes")
ok("no longer blocked: T4, T6" in out and status(6) == "open", "the answer to the replacement frees: " + out)

# archived numbers are closed; an older ledger replays as before
sys.path.insert(0, os.path.join(SRC, "session-master-kit"))
import master as _master  # noqa: E402
lg = _master._submod("ledger")
evs = [{"kind": "q", "event": "watermark", "max_id": 9}, {"kind": "t", "id": 1, "event": "add", "title": "a", "text": "x", "date": "2026-01-01"},
       {"kind": "t", "id": 1, "event": "block", "on": ["Q9"], "date": "2026-01-02"}]
ok("- Status: open (" in lg.ledger_replay("t", evs)[0][0], "a number removed by the archiver counts as closed")
evs[2]["on"] = ["Q10"]
active_waits = {}
unknown = lg.ledger_replay("t", evs, active_waits=active_waits)[0][0]
ok(lg.wait_reason(unknown) == "waits for Q10" and lg.task_block_info(active_waits.get(1))["block_kind"] != "question",
   "a number that never existed keeps its existing wait without an open question")
old = [e for e in events() if e["event"] != "block"]
ok("BLOCKED" not in "".join(lg.ledger_replay("t", old)[0]), "a ledger without block events shows no block")

run("q-add", "--title", "Question 5", "still open?")
r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r)\nimport dashboard as D, master\nmaster._submod('ledger').t_block(1, 'Q5')\nprint(D._start_task(1))" % KIT],
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=600)
ok(b"T1 is BLOCKED: waits for Q5" in r.stdout, "the start function refuses a blocked task: " + r.stdout.decode("utf-8", "replace")[-200:])
with open(os.path.join(KIT, "assets", "v2", "index.html"), encoding="utf-8") as f:
	page = f.read()
ok("t.waits_for || hint(" in page and "modal.task.waits_for || hint(" in page, "page: the dependency label retains its reason tooltip")
ok(all(part in page for part in ("q.blocking_tasks", "modal.question.blocking_tasks", "openTask(n)",
                                "modal.task.blocked_by", "openDependency(ref)", "taskQuestionLinks(modal.task, true)", "openQuestion(n)",
                                "modal.question.answer_impact", "' still waits for '", "'Frees T'")),
   "page: links in both directions, linked questions and release preview")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
