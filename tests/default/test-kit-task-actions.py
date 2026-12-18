#!/usr/bin/env python3
"""Task button visibility, paused progress and editing rules. The HTTP action matrix runs in live-task-actions.
Usage: python3 test-kit-task-actions.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kittaskact-")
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
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                   env=dict(ENV, **(env or {})), cwd=P, timeout=120)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


os.makedirs(os.path.join(KIT, "plugins"), exist_ok=True)
shutil.copy(os.path.join(SRC, "examples", "plugins", "task_progress.py"), tkit.kit_path("plugins/task_progress.py", folder=KIT))
with open(os.path.join(STATE, "general-settings.json"), "w") as f:
	json.dump({"follow_master_only": False, "enabled_providers": ["claude", "gpt"]}, f)

run("ledger-import")
MIDWAY = 1
run("t-add", "--title", "midway", "text")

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

# A master progress command handles only its own task's nudges, even behind other unread posts.
inbox_path = os.path.join(STATE, "master-inbox.jsonl")
def nudge(sender, text):
	with open(inbox_path, "a", encoding="utf-8") as f:
		f.write(json.dumps(dict(ts="2026-12-01 00:00", **{"from": sender}, text=text)) + "\n")

nudge("dashboard", "Keep me unread")
for state in ("review", "in_progress", "blocked"):
	message = f"task loop: task T{MIDWAY} needs {state}"
	nudge("task-loop", message)
	code, out = run("t-est", str(MIDWAY), "--state", state)
	ok(code == 0 and message not in run("inbox")[1], "t-est " + state + " acknowledges matching task nudge")
nudge("task-loop", "task loop: start T1, T2 now")
nudge("task-loop", "task loop: task T10 stalled")
nudge("task-loop", "task loop: T1 still open")
code, out = run("t-done", str(MIDWAY), "complete")
unread = run("inbox")[1]
ok(code == 0 and "T1 still open" not in unread and "start T1, T2" in unread and "T10 stalled" in unread and "Keep me unread" in unread,
   "t-done acknowledges the matching task and leaves other notices unread")

# The ledger remains authoritative even when the progress database contains an older active row.
code, out = run("t-est", str(MIDWAY), "--state", "in_progress", "--pct", "100")
ok(code == 1 and "not open for progress updates" in out, "late progress is rejected: " + out)
db = sqlite3.connect(os.path.join(STATE, "plugins", "task_progress", "task_progress.db"))
ok(db.execute("SELECT state, progress_pct FROM task_progress WHERE task_id=?", (MIDWAY,)).fetchone() == ("done", 100), "closed SQL row stays done")
db.execute("UPDATE task_progress SET state='in_progress' WHERE task_id=?", (MIDWAY,))
db.commit()
code, out = run("t-progress", "--repair")
ok(code == 0 and f"T{MIDWAY}" in out, "repair closed task progress: " + out)
ok(db.execute("SELECT state, progress_pct FROM task_progress WHERE task_id=?", (MIDWAY,)).fetchone() == ("done", 100), "repair restores SQL closure")
db.close()
code, out = run("t-reopen", str(MIDWAY))
ok(code == 0, "reopen the task through the ledger: " + out)
code, out = run("t-est", str(MIDWAY), "--state", "in_progress", "--pct", "20")
ok(code == 0 and "20%" in out, "progress accepted after reopening: " + out)

# Without the progress plugin a pre-release task is not editable either.
os.remove(tkit.kit_path("plugins/task_progress.py", folder=KIT))
shutil.rmtree(os.path.join(STATE, "plugins", "task_progress"), ignore_errors=True)
run("t-add", "--title", "fresh", "text")
run("t-add", "--title", "finished", "text")
nudge("task-loop", "task loop: T3 still open")
run("t-prerelease", str(MIDWAY + 2), "ready")
ok("T3 still open" not in run("inbox")[1], "t-prerelease acknowledges the matching task without the progress plugin")
r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import master; print(sorted(master._submod('ledger').editable_task_ids()))", KIT],
                   env=ENV, cwd=P, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
ids = json.loads(r.stdout.decode() or "[]")
ok(MIDWAY + 1 in ids and MIDWAY + 2 not in ids, "without the progress plugin: a new task is editable, a pre-release task is not")

print("ALL PASS" if not tkit.failures() else "%d FAIL" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
