#!/usr/bin/env python3
"""Question-review nudge (recurring_nudges.py mode "questions", question_review.py): off without configuration, none without an old
question, one nudge with the right numbers and hints, no repeat while unread, next day again, disabled entry, closing with a reason
visible in q-show and the dashboard data. The fake clock is an offset from the real start time (events carry real stamps).
Usage: python3 test-kit-question-review.py KIT_FOLDER"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitqrev-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
ST, HOME = os.path.join(T, "state"), os.path.join(T, "home")
KIT = os.path.join(P, "session-master-kit")
D = os.path.join(P, "docs")
for d in (os.path.join(P, ".claude"), os.path.join(HOME, ".claude"), os.path.join(HOME, ".codex"), D, ST):
	os.makedirs(d, exist_ok=True)
open(os.path.join(HOME, ".codex", "config.toml"), "w").write('model = "gpt-test"\n')
CONF = os.path.join(P, ".claude", "session-master-config.json")
STATE_FILE = os.path.join(ST, "recurring-nudges.json")
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "SESSION_MASTER", "CODE_SEARCH"))}
ENV.update(HOME=HOME, USERPROFILE=HOME, CODEX_HOME=os.path.join(HOME, ".codex"), CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST,
           SESSION_MASTER_DIR=ST, CLAUDE_SESSION_PID=str(os.getppid()), SESSION_MASTER_PROVIDER="claude",
           SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]",
           MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"), MASTER_TASKS_FILE=os.path.join(D, "t.md"),
           MASTER_LEDGER_FILE=os.path.join(D, "ledger.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", SESSION_MASTER_NO_TASK_LOOP="1",
           PYTHONIOENCODING="utf-8")
M = tkit.kit_path("master", folder=KIT)
NOW = 1_800_000_000.0	# a fixed instant: tests never read the clock
H = 3600


ok = tkit.ok


def run(*args, py=None):
	"""Run master.py with ARGS (or the python snippet PY with the kit importable as m); return (exit code, stdout + stderr)."""
	cmd = [sys.executable, "-I", M] + list(args)
	if py:
		cmd = [sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r); import master as m\n%s" % (KIT, py)]
	r = fixture_cli.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=180)
	return r.returncode, r.stdout.decode("utf-8", "replace").strip()


def config(*entries, **extra):
	"""Write the project config with the recurring ENTRIES (none given: no `recurring` key at all)."""
	loop = {"recurring": list(entries)} if entries else {}
	with open(CONF, "w") as f:
		json.dump(dict({"task_loop": loop}, **extra) if loop else dict(extra), f)


def step(at):
	"""One loop step at the fake time AT; return the printed result."""
	return run(py="print(m._submod('recurring_nudges').loop_step(now=%r))" % at)[1]


def tasks():
	"""Return the open tasks as text."""
	return run("t-list", "--full")[1]


def count(source="recurring:daily"):
	"""Number of open tasks of the ledger source."""
	return tasks().count(source)



def posts():
	"""Return the inbox posts as text."""
	return run("inbox", "--full")[1]


def count_posts():
	"""Number of question-review posts in the inbox file."""
	path = os.path.join(ST, "master-inbox.jsonl")
	return sum("Question review:" in l for l in open(path)) if os.path.exists(path) else 0


START = time.time()
rc, out = run("claim", "boss")
ok(rc == 0 and "MASTER = boss" in out, "claim", out)
ENTRY = {"preset": "question-review"}

config()
ok(step(START + 100 * H) == "None" and not os.path.exists(STATE_FILE) and count_posts() == 0, "off without configuration: nothing posted")
config(ENTRY)
ok(step(START + 100 * H) == "None" and count_posts() == 0, "no question at all: nothing posted")
os.remove(STATE_FILE)

run("t-add", "--title", "Task one", "work")
run("t-add", "--title", "Task two", "work")
run("q-add", "--title", "Old plain", "Shall we keep the old plain?")
run("q-add", "--title", "Linked", "--task", "1", "Is the linked picture fine?")
run("q-add", "--title", "Topic first", "--topic", "colours", "Pick sprite colour?")
run("q-add", "--title", "Topic second", "--topic", "colours", "Pick sprite colour again?")
run("q-add", "--title", "Open task link", "--task", "2", "Linked to a running task?")
run("t-done", "1", "finished")
ok(step(START + 2 * H) == "None" and count_posts() == 0, "all questions younger than 24 h: nothing posted")
os.remove(STATE_FILE) if os.path.exists(STATE_FILE) else None

at = START + 10 * 24 * H
rc, out = run("recurring", "dry-run", "question-review")
ok(rc == 0 and "would post" in out, "dry-run works", out)
r = step(at)
ok(r.startswith("recurring: posted #"), "one nudge posted", r)
text = posts()
ok(count_posts() == 1, "one post", text)
for want in ("Q1 Old plain", "Q2 Linked", "all linked tasks are finished (T1)", "asked more than 7 days ago",
             "a newer open question on the topic \"colours\": Q4", "Q5 Open task link", "master.py q-done N", "never treat silence as a yes"):
	ok(want in text, "nudge text has: " + want, text)
ok("all linked tasks are finished (T2)" not in text, "a linked task that is still open gives no hint", text)
ok("5 open questions" in text, "count in the first line", text)
ok(text.index("Q1 ") < text.index("Q5 "), "oldest first", text)
ok(step(at + 30 * H) == "None" and count_posts() == 1, "no second nudge while the first one is unread", step(at + 30 * H))
rc, out = run("recurring", "list")
ok("unread" in out, "list shows the unread nudge", out)
rc, out = run("status")
ok("recurring question-review: on" in out and "unread" in out, "status shows the entry", out)
run("ack", "999")
ok(step(at + 5 * H) == "None" and count_posts() == 1, "read, but not due again within a day")
r = step(at + 30 * H)
ok(r.startswith("recurring: posted #") and count_posts() == 2, "read and a day later: nudged again", r)

# closing with a reason is visible
rc, out = run("q-done", "1", "answered in chat, see Q4")
ok(rc == 0 and "Q1 answered" in out, "q-done with a reason", out)
rc, out = run("q-show", "1")
ok("Closed by the master: answered in chat, see Q4" in out, "reason visible in q-show", out)
rc, out = run("q-history", "1")
ok("Closed by the master: answered in chat, see Q4" in out, "reason visible in q-history", out)
rc, out = run("q-list", "--all")
ok("Q1 ANSWERED" in out and "Closed by the master: answered in chat" in out, "reason visible in the closed list", out)
rc, out = run("q-done", "2")
ok(rc == 0, "q-done without a reason keeps working", out)
rc, out = run("q-show", "2")
ok("Answer: closed" in out, "no reason: plain closed", out)

# only the remaining old questions are named after the closing
os.remove(STATE_FILE)
run("ack", "999")
r = step(at + 60 * H)
text = posts()
ok(r.startswith("recurring: posted") and "Q1 Old plain" not in text.split("Question review:")[-1], "closed question not named again", text)

# more than eight: "and N more"
for i in range(10):
	run("q-add", "--title", "Bulk %d" % i, "Bulk question %d?" % i)
os.remove(STATE_FILE)
run("ack", "999")
step(at + 100 * 24 * H)
text = posts().split("Question review:")[-1]
ok("and 5 more (master.py q-list)" in text and "13 open questions" in text, "at most eight named, the rest counted", text)
ok(text.count("\nQ") <= 8, "no more than eight lines", text)

# an answer that nobody handled
run("q-add", "--title", "Answered one", "Shall the answered one stay?")
run(py="m._submod('ledger').q_answer(16, 'yes, keep it', dashboard=True)")
os.remove(STATE_FILE)
run("ack", "999")
step(at + 150 * 24 * H)
rows = run(py="r, t = m._submod('question_review').candidates(%r)\nprint([(x['n'], x['hints']) for x in r if x['n'] == 16])" % (at + 150 * 24 * H))[1]
ok("answered but not handled (master.py q-handled 16 once done)" in rows, "answered, not handled: hint", rows)

# disabled, invalid
config(dict(ENTRY, enabled=False))
os.remove(STATE_FILE)
n = count_posts()
ok(step(at + 200 * 24 * H) == "None" and count_posts() == n, "disabled entry posts nothing")
config(dict(ENTRY, min_age_hours=0))
ok("min_age_hours must be a number above 0" in step(at + 300 * 24 * H), "invalid min_age_hours warns")
config({"id": "x", "text": "t", "stale_days": 3})
ok("belongs to mode" in step(at + 400 * 24 * H), "stale_days outside mode questions warns")
config({"id": "y", "mode": "weekly"})
ok("mode must be" in step(at + 500 * 24 * H), "unknown mode warns")

# configurable min age
config(dict(ENTRY, min_age_hours=1000000))
os.remove(STATE_FILE) if os.path.exists(STATE_FILE) else None
n = count_posts()
ok(step(at + 600 * 24 * H) == "None" and count_posts() == n, "very large min_age_hours: nothing old enough")

# The renamed home project and a registered project can share a display label.
os.mkdir(os.path.join(T, "other"))
projects = {"other": {"folder": "../other"}}
config(project_name="First", projects=projects)
run("q-add", "--title", "Before rename", "--topic", "Plan", "--new-topic", "Keep the plan?")
config(project_name="other", projects=projects)
run("q-add", "--title", "After rename", "--topic", "Plan", "Change the plan?")
rc, out = run("q-add", "--title", "Other project", "--topic", "Plan", "--project", "other", "Which plan?")
ok(rc == 0 and "added Q19" in out, "created a separate project question with the same label", out)
rc, out = run(py="rows, _ = m._submod('question_review').candidates(%r)\nprint([(r['n'], r['hints']) for r in rows if r['n'] in (17, 18)])" % at)
ok(rc == 0 and "Q18" in out and "Q19" not in out, "topic hints follow project IDs across label changes", out)

print("fails=%d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
