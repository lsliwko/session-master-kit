#!/usr/bin/env python3
"""Tasks that wait for questions and other tasks (any OS, Python 3.12+, stdlib only): t-block, the derived BLOCKED state in the tasks view
and t-list, free by an answer, a closed and a pre-release task, blocked again by a reopen, refusals (syntax, unknown, itself, circle),
pause / resume / status on a waiting task, archived numbers, an older ledger, the task loop and t-progress --next, dashboard and API v2.
Run via integration/run.py --only live-task-block"""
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
import kit as tkit  # noqa: E402  (shared test helper)
import ledger_fixture  # noqa: E402
sys.path.pop(0)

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
           HOME=HOME, USERPROFILE=HOME, CODEX_HOME=os.path.join(HOME, ".codex"),
           SESSION_MASTER_NO_SERVICES="1")	# claim would restart the dashboard this test runs as its own child (live-master-services tests that)
for _k in ("MASTER_TASK_PROJECT", "CLAUDE_RAG_DIR"):
	ENV.pop(_k, None)
KIT = os.path.join(P, "session-master-kit")


def run(*args, env=None):
	"""Run master.py with ARGS in the isolated project (ENV plus the optional EXTRA environment); return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                   env=dict(ENV, **(env or {})), cwd=P, timeout=600)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


os.makedirs(os.path.join(KIT, "plugins"), exist_ok=True)
shutil.copy(os.path.join(SRC, "examples", "plugins", "task_progress.py"), tkit.kit_path("plugins/task_progress.py", folder=KIT))
with open(os.path.join(STATE, "general-settings.json"), "w") as f:
	json.dump({"follow_master_only": False, "enabled_providers": ["claude", "gpt"]}, f)
with socket.socket() as s_:
	s_.bind(("127.0.0.1", 0))
	PORT = s_.getsockname()[1]
BASE = "http://127.0.0.1:%d" % PORT


def call(method, path, body=None, origin=BASE):
	"""Send one API v2 request with the page's origin; return (status, data or error object)."""
	if method == "POST" and path.endswith("/answer"):
		q = call("GET", path.removesuffix("/answer"))[1]
		body = dict(body, revision=q["revision"], prompt=q.get("prompt"))
	req = urllib.request.Request(BASE + "/api/v2" + path, method=method, data=json.dumps(body or {}).encode() if method in ("POST", "PATCH") else None,
	                             headers={"Content-Type": "application/json", "Origin": origin})
	try:
		with urllib.request.urlopen(req, timeout=300) as r:
			return r.status, json.loads(r.read().decode("utf-8"))["data"]
	except urllib.error.HTTPError as ex:
		return ex.code, json.loads(ex.read().decode("utf-8"))["error"]


def status(n):
	"""Return the Status line value of task N in the generated tasks view (without the date)."""
	block = open(TF, encoding="utf-8").read().split("### T%d |" % n)[1].split("\n### ")[0]
	return re.sub(r" \(\d{4}-\d\d-\d\d\)$", "", re.search(r"(?m)^- Status: (.*)$", block).group(1))


records, revisions = ledger_fixture.modules()


def events():
	"""Return active facts, excluding archived questions."""
	return records.active(revisions.load(LEDGER))


tp = tkit.load_path("task_progress_block_test", os.path.join(SRC, "examples", "plugins", "task_progress.py"), register=True)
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
run("q-add", "--title", "Question 4", "new?")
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
ok("Blocked by:" not in run("t-show", "10")[1], "manual status text cannot create a dependency wait")
log = open(os.path.join(T, "dashboard.log"), "wb")
srv = subprocess.Popen([sys.executable, "-I", tkit.kit_path("dashboard", folder=KIT), "--port", str(PORT)], env=ENV, cwd=P, stdout=log, stderr=log)
try:
	for _ in range(600):
		try:
			call("GET", "/tasks/1")
			break
		except OSError:
			time.sleep(0.5)
	t = call("GET", "/tasks/1")[1]
	ok(t.get("block_kind") == "question" and t.get("blocking_questions") == [4], "task detail identifies its open question")
	listed = {t["id"]: t for t in call("GET", "/panels/tasks")[1]["open"]}
	ok(listed[7].get("block_kind") == "question" and listed[7].get("blocking_questions") == [4], "tasks panel classifies a mixed wait as a question wait")
	ok(listed[7].get("blocked_by") == ["Q4", "T6"], "tasks panel exposes both clickable blockers")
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
	count = revisions.load(LEDGER).n
	ok(call("POST", path, new, "http://example.invalid")[0] == 403 and revisions.load(LEDGER).n == count, "foreign origin cannot create a question or a block")
	ok(call("POST", path, {"question_id": 4})[0] == 409 and revisions.load(LEDGER).n == count, "a closed question cannot be selected")
	ok(call("POST", path, {"title": "Incomplete question"})[0] == 400 and revisions.load(LEDGER).n == count, "new question requires title and text")
	ok("block-on-question" in call("GET", "/tasks/6")[1]["actions"], "open task offers Block on question")
	ok(call("POST", path, {"question_id": 5})[0] == 200 and call("GET", "/tasks/6")[1].get("blocking_questions") == [5]
	   and events()[-1].get("on") == ["Q5"], "block an open task on an existing question using a block event")
	ok(call("POST", "/questions/5/close")[0] == 200 and call("GET", "/tasks/6")[1].get("block_kind") != "" and status(6) != "open",
	   "closing the question without an answer keeps the task blocked on the next read")
	ok(run("t-set", "6", "--after", "none")[0] == 0 and call("GET", "/tasks/6")[1].get("block_kind") == "" and status(6) == "open",
	   "clearing the condition frees the task")
	before = revisions.load(LEDGER).n
	ok(call("POST", path, new)[0] == 200 and call("GET", "/tasks/6")[1].get("blocking_questions") == [6]
	   and call("GET", "/questions/6")[1].get("question") == new["text"]
	   and revisions.load(LEDGER).n == before + 1
	   and [(e["kind"], e["event"], e["id"]) for e in events()[-2:]] == [("q", "add", 6), ("t", "block", 6)]
	   and events()[-1].get("on") == ["Q6"],
	   "create a question and block the task on it")

	for n in range(7, 11):
		run("q-add", "--title", f"Decision {n}", "Select a value")
	for n in range(11, 17):
		run("t-add", "--title", f"Dependent task {n}", "text")
	for n, refs in ((11, "Q7,Q8"), (12, "Q7"), (14, "Q7"), (15, "Q7,T13"), (16, "Q9,Q10")):
		run("t-block", str(n), "--on", refs)
	for n in (11, 13, 14, 15):
		run("t-est", str(n), "--state", "idle" if n == 11 else "blocked", "--pct", "30", "--importance", "high" if n == 11 else "medium")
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
	   "a fulfilled wait preserves progress and leaves independent blocks in place")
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
	pending = offered(tp._read_progress_rows())
	ok(len(release_posts(15)) == 1 and "Q7 -> b; progress is blocked" in release_posts(15)[0] and 15 not in pending,
	   "clearing the last dependency posts the earlier answer and preserves the independent progress block")
	ok(run("q-done", "10")[0] == 0 and not release_posts(16), "closing the second question first keeps the task waiting")
	ok(run("q-answer", "9", "first")[0] == 0 and not release_posts(16) and call("GET", "/tasks/16")[1]["state"] == "blocked",
	   "a question closed without an answer still holds the task")
	ok(run("q-reopen", "10")[0] == 0 and run("q-answer", "10", "second")[0] == 0 and len(release_posts(16)) == 1
	   and "Q9 -> first, Q10 -> second; start it" in release_posts(16)[0], "the reverse order releases on the last answer")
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
	ok(any(e["kind"] == "q" and e["id"] == 13 and e["event"] == "answer" for e in events()),
	   "an unhandled answer stays in the active ledger")
	ok(run("claim", "task-block-test")[0] == 0 and run("q-handled", "13")[0] == 0, "the master records that Q13 was handled")
	ok(run("q-done", "13")[0] == 0, "the master closes Q13: an answered question stays until then")
	ok(run("archive-state", "--older-than", "0", "--only", "ledger")[0] == 0, "archive the closed question")
	task = call("GET", "/tasks/18")[1]
	code, question = call("GET", "/questions/13")
	ok(not any(e["kind"] == "q" and e["id"] == 13 for e in events())
	   and {"id": 13, "state": "answered"} in task.get("linked_questions", [])
	   and code == 200 and question.get("open") is False and question["messages"][-1]["text"] == "retained",
	   "an archived answered question remains accessible from the task")
	run("q-answer", "14", "done")
	ok(len(release_posts(18)) == 1 and "Q13 -> retained, Q14 -> done; start it" in release_posts(18)[0],
	   "release notice includes the archived answer")
	run("q-add", "--title", "Decision 15", "Confirm completion")
	run("t-add", "--title", "Completed progress", "text")
	run("t-block", "19", "--on", "Q15")
	run("t-est", "19", "--state", "done")
	run("q-answer", "15", "confirmed")
	ok(len(release_posts(19)) == 1 and "progress is done" in release_posts(19)[0],
	   "the last answer reports an existing completed state without suggesting a start")

	before = revisions.load(LEDGER).n
	code, _ = call("POST", "/tasks", {"title": "Invalid wait", "after": "T999"})
	ok(code == 422 and revisions.load(LEDGER).n == before, "invalid dependency cannot leave a newly created task behind")
	code, result = call("POST", "/tasks", {"title": "Release follow-up", "after": "after version 99.0.0, after T7", "est": "20m"})
	path = "/tasks/" + str(result.get("task_id", 0))
	task = call("GET", path)[1]
	ok(code == 201 and task.get("blocked_by") == ["version 99.0.0", "T7"] and task.get("editable"),
	   "dashboard add stores both dependencies with the estimate")
	code, _ = call("PATCH", path, {"version": task.get("edit_version"), "title": task.get("title"), "description": "updated", "after": ""})
	ok(code == 200 and call("GET", path)[1].get("blocked_by") == [], "dashboard edit clears the dependencies")
finally:
	srv.terminate()
	srv.wait(150)
	log.close()

sys.exit(1 if tkit.failures() else 0)
