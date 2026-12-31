#!/usr/bin/env python3
"""t-amend and the similar-task hint of t-add (any OS, Python 3.12+, stdlib only): the appended text in the views, the kept original,
the ledger event, refusals (started, closed, unknown, agent linked), the dashboard fields and the legacy tasks file.
Usage: python3 test-kit-task-amend.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = tempfile.mkdtemp(prefix="kittaskamend-")
atexit.register(shutil.rmtree, T, ignore_errors=True)


ok = tkit.ok


HOME, STATE, P = os.path.join(T, "home"), os.path.join(T, "state"), os.path.join(T, "proj")
os.makedirs(HOME)
os.makedirs(STATE)
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
TF, QF, LEDGER = os.path.join(T, "t.md"), os.path.join(T, "q.md"), os.path.join(T, "ledger.jsonl")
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


def run(*args, env=ENV):
	"""Run master.py with ARGS in the isolated project; return (exit code, stdout + stderr)."""
	r = fixture_cli.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT)] + list(args), stdout=subprocess.PIPE,
	                    stderr=subprocess.PIPE, env=env, cwd=P, timeout=600)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def view():
	"""Text of the tasks view."""
	return open(TF, encoding="utf-8").read()


# Produce a Markdown fixture with real commands before importing it into a fresh ledger.
ENV["MASTER_LEDGER_FILE"] = os.path.join(T, "source.jsonl")
run("ledger-import")
run("t-add", "--title", "Legacy login page", "Build the login page")
rc, out = run("t-amend", "1", "Add a reset link")
ok(rc == 0 and "- Task: Build the login page\n" in view() and "Add a reset link" in view(), "legacy tasks file: amended, original kept: " + out)
rc, out = run("t-add", "--title", "Login page colours", "Change the login page")
ok("similar task not started: T1" in out and "added T2" in out, "legacy: t-add names the similar task and still adds: " + out)

# a task that the tasks file already showed as PAUSED
with open(TF, encoding="utf-8") as f:
	text = f.read()
head, sep, tail = text.partition("### T2 ")
with open(TF, "w", encoding="utf-8", newline="") as f:
	f.write(head + sep + tail.replace("- Status: open", "- Status: PAUSED: later", 1))
ENV["MASTER_LEDGER_FILE"] = LEDGER
run("ledger-import")
rc, out = run("t-amend", "2", "imported paused")
ok(rc == 0, "an imported paused task that never started can be amended: " + out)
run("t-status", "2", "PAUSED: by hand")
rc, out = run("t-amend", "2", "no")
ok(rc == 1 and "T2 has already started" in out, "a later status report still counts as started: " + out)
run("t-add", "--title", "Export report as CSV", "Add CSV export to the report view")
rc, out = run("t-add", "--title", "CSV export of the report", "Users want the report as CSV")
ok("added T4" in out and "similar task not started: T3" in out and "t-amend 3" in out, "t-add: hint with the t-amend command: " + out)
ok("similar" not in run("t-add", "--title", "Fix printer driver", "Printing fails")[1], "no hint for an unrelated task")

rc, out = run("t-amend", "T3", "Use", "semicolons\nand a header")
ok(rc == 0 and "T3 amended" in out, "t-amend succeeds: " + out)
run("t-amend", "3", "Second addition")
show = run("t-show", "3")[1]
ok("- Task: Add CSV export to the report view" in show and "Use semicolons\n  and a header" in show and "Second addition" in show,
   "t-show: original text and both additions: " + show)
ok("+2 extra instructions" in run("t-list")[1], "t-list marks the amended task")
ok(any(e.get("event") == "amend" for e in lf.facts(LEDGER)) and " amend " in run("t-history", "3")[1],
   "the history records the amend event")
probe = ("import importlib.util, json, sys\n"
         "def load(n, p):\n"
         " s = importlib.util.spec_from_file_location(n, p); m = importlib.util.module_from_spec(s); sys.modules[n] = m; s.loader.exec_module(m); return m\n"
         "d = load('dashboard', sys.argv[1])\n"
         "print(json.dumps(d._parse_md_fields(sys.stdin.read())[0]))\n")
r = subprocess.run([sys.executable, "-I", "-c", probe, tkit.kit_path("dashboard", folder=KIT)], input=show.encode(), stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=300)
fields = json.loads(r.stdout or b"{}")
ok("Second addition" in fields.get("Extra instructions", "") and fields.get("Task") == "Add CSV export to the report view",
   "dashboard fields keep the additions apart from the description: %s %s" % (fields, r.stderr.decode()[-300:]))

# paused and not started is fine; started, closed and unknown are refused
run("t-pause", "4", "later")
ok(run("t-amend", "4", "while paused")[0] == 0, "a paused task that is not started can be amended")
ok("(+1 extra)" in run("t-list")[1], "the paused group marks it")
run("t-status", "4", "doing: work")
before = view()
rc, out = run("t-amend", "4", "too late")
ok(rc == 1 and "already started" in out and "t-add" in out, "a started task is refused: " + out)
run("t-pause", "4")
rc, out = run("t-amend", "4", "still late")
ok(rc == 1 and "T4 has already started" in out, "a paused task that was started is refused: " + out)
run("agent-add", "--from", "master", "worker", "does it", "--status", "docs/agent-status/worker.md", "--task", "5")
rc, out = run("t-amend", "5", "x")
ok(rc == 1 and "already started" in out, "a task with an agent is refused: " + out)
# "--", "--help" and "-h" are never stored
for args in (("--help",), ("-h",), ("--",), ("text", "--help")):
	facts, before = lf.facts(LEDGER), view()
	rc, out = run("t-amend", "1", *args)
	ok(rc == 1 and out.startswith("usage: master.py t-amend") and lf.facts(LEDGER) == facts and view() == before, "t-amend 1 %s writes no text: %s" % (" ".join(args), out.strip()[:80]))
rc, out = run("t-amend", "1", "--", "--verbose", "output")
shown = run("t-show", "1")[1]
ok(rc == 0 and ") --verbose output" in shown and ") --help" not in shown and ") -h" not in shown and ") --\n" not in shown,
   "text after -- is literal, the marker is not stored: " + shown)

# one-word titles
run("t-add", "--title", "Changelog", "one")
ok("similar task not started" in run("t-add", "--title", "changelog", "two")[1], "identical one-word titles get the hint")

# an agent that is only in the archived registry
run("t-add", "--title", "Archived agent job", "x")
last = max(int(e["id"]) for e in lf.facts(LEDGER) if e.get("kind") == "t")
os.makedirs(os.path.join(STATE, "archive"), exist_ok=True)
with open(os.path.join(STATE, "archive", "procs-202601.jsonl"), "w", encoding="utf-8") as f:
	f.write(json.dumps({"kind": "agent", "agent": "old", "tasks": [last]}) + "\n")
rc, out = run("t-amend", str(last), "x")
ok(rc == 1 and "already started" in out, "a task of an archived agent is refused: " + out)

# Started only according to the progress record
run("t-add", "--title", "Progress job", "x")
lf.put(LEDGER, {f"T{last + 1}/progress": dict(state="in_progress", progress_pct=10, accumulated_seconds=5)})
os.makedirs(os.path.join(KIT, "plugins"), exist_ok=True)
shutil.copy(os.path.join(SRC, "examples", "plugins", "task_progress.py"), os.path.join(KIT, "plugins"))
rc, out = run("t-amend", str(last + 1), "x")
ok(rc == 1 and "already started" in out, "a task with stored progress is refused: " + out)

# master lock: another live session is master
other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
try:
	with open(os.path.join(STATE, "master.json"), "w") as f:
		json.dump({"name": "boss", "pid": other.pid, "since": "2026-01-01 10:00:00"}, f)
	before = view()
	rc, out = run("t-amend", "1", "not the master")
	ok(rc == 1 and "BLOCKED (master lock)" in out and view() == before, "a session without the master lock is refused: " + out)
finally:
	other.kill()
	other.wait()

rc, out = run("t-amend", "1", "x" * 4000)
ok(rc == 0 and "x" * 4000 in run("t-show", "1")[1], "4000 characters are accepted: " + out[:200])
facts, before = lf.facts(LEDGER), view()
rc, out = run("t-amend", "1", "y" * 4001)
ok(rc == 1 and "1 to 4000 characters" in out and lf.facts(LEDGER) == facts and view() == before,
   "4001 characters are refused and nothing is written: %s %s" % (rc, out[:200]))

run("t-done", "3", "shipped")
rc, out = run("t-amend", "3", "x")
ok(rc == 1 and "T3 is closed" in out, "a closed task is refused: " + out)
rc, out = run("t-amend", "99", "x")
ok(rc == 1 and "T99 is not open" in out, "an unknown task is refused: " + out)
ok(run("t-amend", "1")[0] == 2 and "too late" not in view() and "still late" not in view(), "usage error; refusals write nothing")

print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
