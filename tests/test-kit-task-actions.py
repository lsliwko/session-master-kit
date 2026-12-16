#!/usr/bin/env python3
"""Task buttons of the dashboard (any OS, Python 3.8+, stdlib only): every action (start, pause, resume, prioritize) in every task state
over API v2 = allowed as listed in `actions` or refused with 409 and nothing changed; provider-blocked tasks have no start; the page takes
its buttons from `actions`; pause and resume reach the inbox; a pause stops the clock; which tasks can be edited.
Usage: python3 test-kit-task-actions.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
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
T = tempfile.mkdtemp(prefix="kittaskact-")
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


def call(method, path):
	"""Send one API v2 request with the page's origin; return (status, data or error object)."""
	req = urllib.request.Request(BASE + "/api/v2" + path, method=method, data=b"{}" if method == "POST" else None,
	                             headers={"Content-Type": "application/json", "Origin": BASE})
	try:
		with urllib.request.urlopen(req, timeout=60) as r:
			return r.status, json.loads(r.read().decode("utf-8"))["data"]
	except urllib.error.HTTPError as ex:
		return ex.code, json.loads(ex.read().decode("utf-8"))["error"]


PROGRESS = lambda state, pct: ("t-est", "N", "--state", state, "--pct", pct)
# state: (commands that make it, allowed actions besides close)
CASES = {
	"idle": ([], ("start", "pause", "prioritize")),
	"in_progress": ([PROGRESS("in_progress", "40")], ("pause", "prioritize")),
	"blocked": ([("t-status", "N", "blocked: waits for a review")], ("start", "pause", "prioritize")),
	"review": ([PROGRESS("review", "90")], ("pause", "prioritize")),
	"done": ([PROGRESS("done", "100")], ()),
	"paused": ([("t-pause", "N", "later")], ("start", "resume", "prioritize")),
	"postrelease": ([("t-postrelease", "N")], ("resume", "prioritize")),
	"prerelease": ([("t-prerelease", "N", "finished")], ("resume",)),
}
ACTIONS = ("start", "pause", "resume", "prioritize")
AFTER = {"start": "in_progress", "pause": "paused", "resume": "idle"}
run("ledger-import")
jobs = []
for state, (steps, allowed) in CASES.items():
	for action in ACTIONS:
		n = len(jobs) + 1
		run("t-add", "--title", "%s %s" % (state, action), "text")
		for step in steps:
			run(*[str(n) if a == "N" else a for a in step])
		jobs.append((n, state, action, allowed))
BOUND, MIDWAY = len(jobs) + 1, len(jobs) + 2
run("t-add", "--title", "bound", "--only-provider", "gemini", "text")
run("t-add", "--title", "midway", "text")
run("t-est", str(MIDWAY), "--state", "in_progress", "--pct", "40")

log = open(os.path.join(T, "dashboard.log"), "wb")
srv = subprocess.Popen([sys.executable, "-I", os.path.join(KIT, "dashboard.py"), "--port", str(PORT)], env=ENV, cwd=P, stdout=log, stderr=log)
try:
	for _ in range(120):
		try:
			call("GET", "/tasks/1")
			break
		except OSError:
			time.sleep(0.5)
	listed = {t["id"]: t for t in call("GET", "/tasks")[1]["open"]}
	for n, state, action, allowed in jobs:
		before = call("GET", "/tasks/%d" % n)[1]
		expected = set(allowed) | {"close"}
		if state != "prerelease":
			expected.add("block-on-question")
		ok(before["state"] == state and set(before["actions"]) == expected and listed[n]["actions"] == before["actions"],
		   "%s: allowed actions %s (list and dialog)" % (state, ", ".join(before["actions"]))) if action == "start" else None
		code, res = call("POST", "/tasks/%d/%s" % (n, action))
		after = call("GET", "/tasks/%d" % n)[1]
		if action in allowed:
			ok(code == 200 and after["state"] == AFTER.get(action, state), "%s + %s: accepted, state %s" % (state, action, after["state"]))
		else:
			ok(code == 409 and "not possible" in res["message"] and after["edit_version"] == before["edit_version"] and after["state"] == state,
			   "%s + %s: refused with 409, nothing changed" % (state, action))

	b = call("GET", "/tasks/%d" % BOUND)[1]
	code, res = call("POST", "/tasks/%d/start" % BOUND)
	ok(b["only_provider_blocked"] and "start" not in b["actions"] and code == 409 and "BLOCKED" in res["message"], "task of an unusable provider: no start, 409 names the block")

	ok(call("POST", "/tasks/%d/pause" % MIDWAY)[0] == 200, "pause a running task")
	first = call("GET", "/tasks/%d" % MIDWAY)[1]
	time.sleep(2.2)
	second = call("GET", "/tasks/%d" % MIDWAY)[1]
	ok(first["elapsed_seconds"] == second["elapsed_seconds"] and second["progress_pct"] == 40, "a pause stops the clock and keeps the progress")
	call("POST", "/tasks/%d/resume" % MIDWAY)
	inbox = run("inbox", "--full")[1]
	ok("Task T%d paused from dashboard" % MIDWAY in inbox and "Task T%d resumed from dashboard" % MIDWAY in inbox, "pause and resume are posted to the inbox")

	call("POST", "/tasks/%d/close" % MIDWAY)
	ok(call("GET", "/tasks/%d" % MIDWAY)[1]["actions"] == ["reopen"], "a closed task offers reopen only")
	ok(call("POST", "/tasks/%d/start" % MIDWAY)[0] == 409 and call("POST", "/tasks/%d/reopen" % MIDWAY)[0] == 200, "closed task: start 409, reopen 200")
	ok(call("POST", "/tasks/1/reopen")[0] == 409, "reopen of an open task is 409")
finally:
	srv.terminate()
	srv.wait(30)
	log.close()

with open(os.path.join(KIT, "assets", "v2", "index.html"), encoding="utf-8") as f:
	page = f.read()
for who in ("t", "modal.task"):
	for action in ("start", "prioritize"):
		call_js = "taskAction(%s.id,'%s')" % (who, action)
		button = page[page.rindex("<button", 0, page.index(call_js)):page.index(call_js)]
		ok("""x-show="can(%s,'%s')\"""" % (who, action) in button, "page: %s button of %s is shown only when allowed" % (action, who))
	ok("""x-show="can(%s,'pause') || can(%s,'resume')\"""" % (who, who) in page, "page: pause/resume button of %s is shown only when allowed" % who)

# `t-est --state paused` is the progress state "blocked"; it says so and names t-pause.
code, out = run("t-est", str(MIDWAY), "--state", "paused")
ok(code == 0 and "stored as 'blocked'" in out and "t-pause %d" % MIDWAY in out and "BLOCKED" in out, "t-est --state paused: stored as blocked, the note names t-pause")

# Without the progress plugin a pre-release task is not editable either.
os.remove(os.path.join(KIT, "plugins", "task_progress.py"))
shutil.rmtree(os.path.join(STATE, "plugins", "task_progress"), ignore_errors=True)
run("t-add", "--title", "fresh", "text")
run("t-add", "--title", "finished", "text")
run("t-prerelease", str(MIDWAY + 2), "ready")
r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import master; print(sorted(master._submod('ledger').editable_task_ids()))", KIT],
                   env=ENV, cwd=P, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
ids = json.loads(r.stdout.decode() or "[]")
ok(MIDWAY + 1 in ids and MIDWAY + 2 not in ids, "without the progress plugin: a new task is editable, a pre-release task is not")

print("ALL PASS" if not fails else "%d FAIL" % fails)
sys.exit(1 if fails else 0)
