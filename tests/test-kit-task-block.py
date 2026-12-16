#!/usr/bin/env python3
"""Tasks that wait for questions and other tasks (any OS, Python 3.8+, stdlib only): t-block, the derived BLOCKED state in the tasks view
and t-list, free by an answer, a closed and a pre-release task, blocked again by a reopen, refusals (syntax, unknown, itself, circle),
pause / resume / status on a waiting task, archived numbers, an older ledger, the task loop and t-progress --next, dashboard and API v2.
Usage: python3 test-kit-task-block.py KIT_PROJECT_ROOT"""
import atexit
from concurrent.futures import ThreadPoolExecutor
import importlib.util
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

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kittaskblk-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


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
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, "master.py")] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                   env=dict(ENV, **(env or {})), cwd=P, timeout=120)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


os.makedirs(os.path.join(KIT, "plugins"), exist_ok=True)
shutil.copy(os.path.join(SRC, "examples", "plugins", "task_progress.py"), os.path.join(KIT, "plugins", "task_progress.py"))
with open(os.path.join(STATE, "general-settings.json"), "w") as f:
	json.dump({"follow_master_only": False, "enabled_providers": ["claude", "gpt"]}, f)
with socket.socket() as s_:
	s_.bind(("127.0.0.1", 0))
	PORT = s_.getsockname()[1]
BASE = "http://127.0.0.1:%d" % PORT


def call(method, path, body=None, origin=BASE):
	"""Send one API v2 request with the page's origin; return (status, data or error object)."""
	req = urllib.request.Request(BASE + "/api/v2" + path, method=method, data=json.dumps(body or {}).encode() if method == "POST" else None,
	                             headers={"Content-Type": "application/json", "Origin": origin})
	try:
		with urllib.request.urlopen(req, timeout=60) as r:
			return r.status, json.loads(r.read().decode("utf-8"))["data"]
	except urllib.error.HTTPError as ex:
		return ex.code, json.loads(ex.read().decode("utf-8"))["error"]


def status(n):
	"""Return the Status line value of task N in the generated tasks view (without the date)."""
	block = open(TF, encoding="utf-8").read().split("### T%d |" % n)[1].split("\n### ")[0]
	return re.sub(r" \(\d{4}-\d\d-\d\d\)$", "", re.search(r"(?m)^- Status: (.*)$", block).group(1))


def events():
	"""Return the ledger events."""
	return [json.loads(l) for l in open(LEDGER, encoding="utf-8") if l.strip()]


tp_spec = importlib.util.spec_from_file_location("task_progress_block_test", os.path.join(SRC, "examples", "plugins", "task_progress.py"))
tp = importlib.util.module_from_spec(tp_spec)
sys.modules[tp_spec.name] = tp
tp_spec.loader.exec_module(tp)
os.environ.update(MASTER_TASKS_FILE=TF, MASTER_LEDGER_FILE=LEDGER)


def offered(rows=()):
	"""Return the task numbers the task loop offers from the current tasks view."""
	return tp._loop_tasks(tp._load_ledger_titles(P), list(rows), 0)["pending"]


def release_posts(n):
	"""Return the inbox lines that announce release of task N."""
	return [line for line in run("inbox", "--full")[1].splitlines() if f"T{n} is free:" in line]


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
ok(lines[-1].startswith("T1 [BLOCKED (question Q1): waits for Q1, T2: needs the colour"), "t-list shows the question wait after active tasks: " + lines[-1])
for args in (("t-list", "--full"), ("t-show", "1"), ("status-all",)):
	ok("BLOCKED (question Q1)" in run(*args)[1], " ".join(args) + " identifies the open question")
ok(1 not in offered() and 2 in offered(), "the loop does not offer the blocked task")
rc, out = run("q-answer", "1", "blue")
ok(rc == 0 and "no longer blocked" not in out and status(1) == "BLOCKED: waits for T2: needs the colour", "one of two is closed: still blocked, only the open one is named: " + status(1))
ok("BLOCKED (question" not in run("t-show", "1")[1], "t-show falls back to the task wait after the question is answered")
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
ok("no longer blocked: T4, T6" in out and status(6) == "open", "a superseded question counts as closed: " + out)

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

# dashboard and API v2
run("t-block", "1", "--on", "Q4", "pick one")
run("t-add", "--title", "Mixed wait", "text")
run("t-block", "7", "--on", "Q4,T6", "reference Q4")
run("t-add", "--title", "Paused wait", "text")
run("t-block", "8", "--on", "Q4")
run("t-pause", "8")
run("t-add", "--title", "Provider wait", "--only-provider", "gemini", "text")
run("t-add", "--title", "Manual status", "text")
run("t-status", "10", "BLOCKED: waits for Q4")
ok("BLOCKED (question" not in run("t-show", "10")[1], "manual status text cannot create a question wait")
log = open(os.path.join(T, "dashboard.log"), "wb")
srv = subprocess.Popen([sys.executable, "-I", os.path.join(KIT, "dashboard.py"), "--port", str(PORT)], env=ENV, cwd=P, stdout=log, stderr=log)
try:
	for _ in range(120):
		try:
			call("GET", "/tasks/1")
			break
		except OSError:
			time.sleep(0.5)
	t = call("GET", "/tasks/1")[1]
	ok(t.get("block_kind") == "question" and t.get("blocking_questions") == [4], "task detail identifies its open question")
	listed = {t["id"]: t for t in call("GET", "/panels/tasks")[1]["open"]}
	ok(listed[7].get("block_kind") == "question" and listed[7].get("blocking_questions") == [4], "tasks panel classifies a mixed wait as a question wait")
	ok(listed[8]["state"] == "paused" and listed[8].get("block_kind") == "", "paused task keeps the paused state and has no active block")
	ok(listed[9]["state"] == "blocked" and listed[9].get("block_kind") == "provider", "provider block has its own kind")
	ok(listed[10]["state"] == "blocked" and listed[10].get("block_kind") == "", "manual block belongs to Waiting without a dependency kind")
	ok(t["state"] == "blocked" and t["waits_for"] == "waits for Q4: pick one" and sorted(t["actions"]) == ["block-on-question", "close", "prioritize", "resume"], "task data: state, reason, actions %s" % t["actions"])
	free = call("GET", "/tasks/6")[1]
	ok(free["state"] == "idle" and free["waits_for"] == "" and "start" in free["actions"], "a free task has no reason and can start")
	for action in ("start", "pause"):
		code, res = call("POST", "/tasks/1/" + action)
		ok(code == 409 and "waits for Q4" in res["message"], "%s answers 409 with the reason: %s" % (action, res))
	code, res = call("POST", "/tasks/1/resume")
	ok(code == 200 and call("GET", "/tasks/1")[1]["state"] == "idle" and status(1) == "open", "resume ends the wait")
	ok(call("POST", "/questions/4/answer", {"answer": "yes"})[0] == 200 and call("GET", "/tasks/7")[1].get("block_kind") == "task",
	   "answering the question leaves only the task dependency on the next read")
	run("q-add", "--title", "Another question", "text?")
	path = "/tasks/6/block-on-question"
	new = {"title": "New question", "text": "Which option?\nWhat constraints apply?"}
	count = len(events())
	ok(call("POST", path, new, "http://example.invalid")[0] == 403 and len(events()) == count, "foreign origin cannot create a question or a block")
	ok(call("POST", path, {"question_id": 4})[0] == 409 and len(events()) == count, "a closed question cannot be selected")
	ok(call("POST", path, {"title": "Incomplete question"})[0] == 400 and len(events()) == count, "new question requires title and text")
	ok("block-on-question" in call("GET", "/tasks/6")[1]["actions"], "open task offers Block on question")
	ok(call("POST", path, {"question_id": 5})[0] == 200 and call("GET", "/tasks/6")[1].get("blocking_questions") == [5]
	   and events()[-1].get("on") == ["Q5"], "block an open task on an existing question using a block event")
	ok(call("POST", "/questions/5/close")[0] == 200 and call("GET", "/tasks/6")[1].get("block_kind") == "" and status(6) == "open",
	   "closing the question without an answer frees the task on the next read")
	before = len(events())
	ok(call("POST", path, new)[0] == 200 and call("GET", "/tasks/6")[1].get("blocking_questions") == [6]
	   and call("GET", "/questions/6")[1].get("question") == new["text"]
	   and [(e["kind"], e["event"], e["id"]) for e in events()[before:]] == [("q", "add", 6), ("t", "block", 6)]
	   and events()[-1].get("on") == ["Q6"],
	   "create a question and block the task on it")

	for n in range(7, 11):
		run("q-add", "--title", f"Decision {n}", "Select a value")
	for n in range(11, 17):
		run("t-add", "--title", f"Dependent task {n}", "text")
	for n, refs in ((11, "Q7,Q8"), (12, "Q7"), (14, "Q7"), (15, "Q7,T13"), (16, "Q9,Q10")):
		run("t-block", str(n), "--on", refs)
	for n in (11, 13, 14, 15):
		run("t-est", str(n), "--state", "blocked", "--pct", "30", "--importance", "high" if n == 11 else "medium")
	run("t-pause", "14")
	question = call("GET", "/questions/7")[1]
	ok(question.get("blocking_tasks") == [11, 12, 14, 15], "question detail links all dependent open tasks")
	ok(question.get("answer_impact") == [{"task_id": 11, "remaining": ["Q8"], "paused": False},
	    {"task_id": 12, "remaining": [], "paused": False}, {"task_id": 14, "remaining": [], "paused": True},
	    {"task_id": 15, "remaining": ["T13"], "paused": False}], "question detail predicts the remaining waits and paused release")
	questions = call("GET", "/questions")[1]["open"]
	ok(next((q.get("blocking_tasks") for q in questions if q["id"] == 7), None) == [11, 12, 14, 15],
	   "questions list links all dependent open tasks")
	ok(call("POST", "/questions/7/answer", {"answer": "b"})[0] == 200, "answer first question")
	task = call("GET", "/tasks/11")[1]
	ok(task.get("blocking_questions") == [8] and task.get("answered_questions") == [7] and not release_posts(11),
	   "partly answered wait shows the open and answered questions separately and does not announce release")
	ok(len(release_posts(12)) == 1 and "Q7 -> b; start it" in release_posts(12)[0], "a one-question task is announced immediately")
	ok(call("GET", "/tasks/14")[1]["state"] == "paused" and len(release_posts(14)) == 1 and "paused" in release_posts(14)[0],
	   "a paused task stays paused and its inbox post says so")
	ok(call("GET", "/tasks/15")[1]["block_kind"] == "task" and not release_posts(15),
	   "an outstanding task dependency prevents release")
	ok(call("POST", "/questions/8/answer", {"answer": "a"})[0] == 200, "answer the last question")
	t = call("GET", "/tasks/11")[1]
	ok(t["state"] == "idle" and t["progress_pct"] == 30 and call("GET", "/tasks/13")[1]["state"] == "blocked",
	   "only progress blocks with a fulfilled wait become idle and keep their progress")
	next_tasks = run("t-progress", "--next")[1]
	ok("T11" in next_tasks and "T13" not in next_tasks and "T14" not in next_tasks and
	   "T11 [open" in run("t-list")[1], "released task is pending in CLI lists; unrelated and paused tasks are held")
	ok(len(release_posts(11)) == 1 and "Q7 -> b, Q8 -> a; start it" in release_posts(11)[0],
	   "one release posts every answer in dependency order")
	ok(call("POST", "/questions/8/answer", {"answer": "a"})[0] != 200 and len(release_posts(11)) == 1,
	   "answering a closed question again does not post a new release")
	run("q-reopen", "8")
	run("q-answer", "8", "changed")
	ok(len(release_posts(11)) == 1, "changing an answer does not announce the same wait again")
	run("t-done", "13", "finished")
	pending = offered(tp._read_progress_rows(os.path.join(STATE, "plugins", "task_progress", "task_progress.db")))
	ok(len(release_posts(15)) == 1 and "Q7 -> b; start it" in release_posts(15)[0] and 15 in pending,
	   "a task dependency that clears last releases the progress block and posts the earlier answer")
	ok(run("q-done", "10")[0] == 0 and not release_posts(16), "closing the second question first keeps the task waiting")
	ok(run("q-answer", "9", "first")[0] == 0 and len(release_posts(16)) == 1
	   and "Q9 -> first, Q10 -> closed; start it" in release_posts(16)[0], "the reverse order releases on the last answer and records the closure")
	for n in range(11, 15):
		run("q-add", "--title", f"Decision {n}", "Select a value")
	run("t-add", "--title", "Concurrent answers", "text")
	run("t-block", "17", "--on", "Q11,Q12")
	with ThreadPoolExecutor(max_workers=2) as pool:
		results = list(pool.map(lambda q: run("q-answer", str(q), "agreed"), (11, 12)))
	ok(all(rc == 0 for rc, _ in results) and len(release_posts(17)) == 1 and
	   "Q11 -> agreed, Q12 -> agreed; start it" in release_posts(17)[0], "concurrent answers release the wait once with both answers")
	run("t-add", "--title", "Archived answer", "text")
	run("t-block", "18", "--on", "Q13,Q14")
	run("q-answer", "13", "--date", "2026-01-01", "retained")
	run("archive-state", "--older-than", "30", "--only", "ledger")
	ok(not any(e["kind"] == "q" and e["id"] == 13 for e in events()) and call("GET", "/questions/13")[1].get("open") is False,
	   "an archived answered question remains accessible from the task")
	run("q-answer", "14", "done")
	ok(len(release_posts(18)) == 1 and "Q13 -> retained, Q14 -> done; start it" in release_posts(18)[0],
	   "release notice includes the archived answer")
	run("q-add", "--title", "Decision 15", "Confirm completion")
	run("t-add", "--title", "Completed progress", "text")
	run("t-block", "19", "--on", "Q15")
	run("t-est", "19", "--state", "done")
	run("q-done", "15")
	ok(len(release_posts(19)) == 1 and "progress is done" in release_posts(19)[0],
	   "closing the final question reports an existing completed state without suggesting a start")
finally:
	srv.terminate()
	srv.wait(30)
	log.close()
r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r)\nimport dashboard as D, master\nmaster._submod('ledger').t_block(1, 'Q6')\nprint(D._start_task(1))" % KIT],
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=120)
ok(b"T1 is BLOCKED: waits for Q6" in r.stdout, "the start function refuses a blocked task: " + r.stdout.decode("utf-8", "replace")[-200:])
with open(os.path.join(KIT, "assets", "v2", "index.html"), encoding="utf-8") as f:
	page = f.read()
ok("'Blocked: ' + t.waits_for" in page and "'Blocked: ' + modal.task.waits_for" in page, "page: reason in the line and in the tooltip")
ok(all(part in page for part in ("q.blocking_tasks", "modal.question.blocking_tasks", "openTask(n)",
                                "modal.task.waiting_questions", "modal.task.answered_questions", "openQuestion(n)",
                                "modal.question.answer_impact", "' still waits for '", "'Frees T'")),
   "page: links in both directions, separate answered questions and release preview")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
