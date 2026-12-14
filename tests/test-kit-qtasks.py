#!/usr/bin/env python3
"""Question task links and unlabelled entries (any OS, Python 3.8+, stdlib only): q-add --task N[,N] stored and shown as `- Tasks:`
(q-list, q-show, view, t-show open questions, report counts, dashboard chips), old single-task events, --unassigned for t-list / q-list /
t-pause / t-resume, t-project / q-project (listed numbers and bulk). Usage: python3 test-kit-qtasks.py KIT_PROJECT_ROOT"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="kitqtasks-")
fails = 0
OLD_Q = ("# Open questions\n\n## Open\n\n### Q1 | Old question\n- Asked: 2026-01-01 (last: 2026-01-01)\n- Board: -\n- Where: -\n"
         "- Question: Keep it? (a) yes (b) no\n- Status: open\n\n## Answered\n\n")
OLD_T = ("# Open tasks\n\n## Open\n\n### T1 | Old task one\n- Added: 2026-01-01\n- Source: user\n- Task: first\n- Status: open (2026-01-01)\n\n"
         "### T2 | Old task two\n- Added: 2026-01-01\n- Source: user\n- Task: second\n- Status: open (2026-01-01)\n\n## Done\n\n")


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def project():
	"""Return (project dir, env, questions view, tasks view, ledger path) of an isolated kit copy seeded with unlabelled entries."""
	p = os.path.join(T, "p")
	P = os.path.join(p, "proj")
	shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
	os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
	d = os.path.join(p, "docs")
	os.makedirs(d)
	q, t, led = os.path.join(d, "q.md"), os.path.join(d, "t.md"), os.path.join(d, "ledger.jsonl")
	open(q, "w").write(OLD_Q)
	open(t, "w").write(OLD_T)
	env = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(p, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
	           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=q, MASTER_TASKS_FILE=t, MASTER_LEDGER_FILE=led,
	           SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8")
	env.pop("MASTER_TASK_PROJECT", None)
	return P, env, q, t, led


P, ENV, QV, TV, LEDGER = project()


def run(*args, project=None):
	"""Run master.py with ARGS in the isolated project; return (exit code, stdout, stderr)."""
	env = dict(ENV, MASTER_TASK_PROJECT=project) if project else ENV
	r = subprocess.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "master.py")] + list(args),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def text(path):
	"""Return the text of a generated view."""
	return open(path, encoding="utf-8").read()


run("ledger-import")
run("t-add", "--title", "Labelled", "Has a label", project="Alpha")	# T3
run("t-add", "--title", "Labelled two", "Has a label too", project="Alpha")	# T4

# --- T105: questions carry task ids
rc, out, err = run("q-add", "--title", "From two", "--task", "3,T4", "--default", "a", "Ship? (a) yes (b) no", project="Alpha")
ok(rc == 0 and "added Q2" in out, "q-add --task 3,T4 accepted: " + out + err)
rc, out, _ = run("q-add", "--title", "From one", "--task", "3", "--default", "a", "Go? (a) yes (b) no", project="Alpha")
ok(rc == 0 and "added Q3" in out, "q-add --task 3 (single) accepted")
rc, out, _ = run("q-add", "--title", "No task", "--default", "a", "Plain? (a) yes (b) no", project="Alpha")
ok(rc == 0, "q-add without --task unchanged")
view = text(QV)
ok("### Q2 | From two" in view and "- Tasks: T3, T4" in view, "questions view shows `- Tasks: T3, T4`")
ok("- Tasks: T3\n" in view, "single task shown as `- Tasks: T3`")
q4 = view.split("### Q4 |")[1] if "### Q4 |" in view else ""
ok(q4 and "- Tasks:" not in q4, "question without --task has no Tasks line")
rc, out, _ = run("q-list")
line = [l for l in out.splitlines() if l.startswith("Q2 ")]
ok(line and "tasks T3, T4" in line[0], "q-list line shows the tasks: " + str(line))
rc, out, _ = run("q-show", "2")
ok("- Tasks: T3, T4" in out, "q-show shows the Tasks line")
rc, out, _ = run("t-show", "3")
ok("Open questions: Q2, Q3" in out, "t-show T3 lists its open questions: " + out)
rc, out, _ = run("t-show", "4")
ok("Open questions: Q2" in out and "Q3" not in out.split("Open questions:")[1].splitlines()[0], "t-show T4 lists only Q2")
rc, out, _ = run("t-show", "1")
ok("Open questions" not in out, "t-show without linked questions prints no question line")
rc, out, err = run("q-add", "--title", "Bad", "--task", "x", "Why? (a) a (b) b")
ok(rc == 2, "q-add --task with a bad id exits 2")
rc, out, _ = run("report", "--by", "questions", "--days", "3")
ok(rc == 0 and "task T3" in out and "task T4" in out, "report counts questions per task id: " + out[:300])
rc, out, _ = run("q-answer", "2", "a")
ok(rc == 0 and "Tasks: T3, T4" not in text(QV).split("## Answered")[0], "answered question leaves the open view")
rc, out, _ = run("t-show", "4")
ok("Open questions" not in out, "t-show no longer lists an answered question")

# old single-task event (task as one number) replays like before
events = [json.loads(l) for l in open(LEDGER, encoding="utf-8") if l.strip()]
q3 = [e for e in events if e.get("kind") == "q" and e.get("id") == 3 and e.get("event") == "add"][0]
ok(q3.get("task") == 3, "single --task is stored as a number (old format): %r" % (q3.get("task"),))
q2 = [e for e in events if e.get("kind") == "q" and e.get("id") == 2 and e.get("event") == "add"][0]
ok(q2.get("task") == [3, 4], "several tasks stored as a list: %r" % (q2.get("task"),))

# --- T111: unlabelled entries
rc, out, _ = run("t-list", "--unassigned")
ok(out.strip().splitlines()[:2] == [l for l in out.strip().splitlines() if l.startswith(("T1 ", "T2 "))] and "T3 " not in out and "T4 " not in out and "T1 " in out and "T2 " in out,
   "t-list --unassigned lists only unlabelled T1, T2: " + out)
rc, out, _ = run("q-list", "--unassigned")
ok("Q1 " in out and "Q3 " not in out, "q-list --unassigned lists only the unlabelled question: " + out)
rc, out, _ = run("t-list", "--unassigned", "--project", "Alpha")
ok(rc != 0, "--unassigned with --project is refused")
rc, out, _ = run("t-pause", "--unassigned", "later")
ok(rc == 0 and "paused 2 task(s) of project (unassigned): T1, T2" in out, "t-pause --unassigned pauses T1, T2: " + out)
rc, out, _ = run("t-list")
ok(out.count("PAUSED") == 2 and "T3 [open" in out, "labelled tasks stay active")
rc, out, _ = run("t-resume", "--unassigned")
ok(rc == 0 and "resumed 2 task(s)" in out, "t-resume --unassigned resumes them")
rc, out, _ = run("t-pause", "--unassigned", "T1")
ok(rc != 0, "--unassigned with N is refused")

rc, out, _ = run("t-project", "1", "Beta")
ok(rc == 0 and "T1" in out and "- Project: Beta" in text(TV).split("### T2")[0], "t-project N NAME labels one task")
rc, out, _ = run("t-list", "--unassigned")
ok("T1 " not in out and "T2 " in out, "labelled task leaves the unassigned list")
rc, out, _ = run("t-project", "--unassigned", "Gamma")
ok(rc == 0 and "T2" in out and "T1" not in out, "t-project --unassigned NAME labels the rest: " + out)
ok(text(TV).count("- Project: Gamma") == 1, "tasks view shows the new label")
rc, out, _ = run("t-list", "--unassigned")
ok("no open tasks" in out, "nothing unassigned is left")
rc, out, _ = run("q-project", "--unassigned", "Gamma")
ok(rc == 0 and "Q1" in out and "- Project: Gamma" in text(QV).split("### Q1")[1].split("###")[0], "q-project --unassigned labels the old question")
rc, out, _ = run("q-list", "--unassigned")
ok("no open questions" in out, "no unassigned questions left")
rc, out, _ = run("t-project", "1")
ok(rc != 0, "t-project without NAME prints usage")
rc, out, _ = run("t-project", "99", "Beta")
ok(rc != 0, "t-project with an unknown task exits non-zero")
rc, out, _ = run("t-history", "1")
ok("set" in out and "Beta" in out, "t-history shows the label event")

# --- dashboard chips
sys.path.insert(0, os.path.join(SRC, "session-master-kit"))
import dashboard_render as dr  # noqa: E402
import html as _html  # noqa: E402
cards = dr._render_question_cards([{"id": 9, "title": "q", "project": "X", "tasks": [3, 4]}], [], _html.escape)
ok("data-kind='task' data-id='3'" in cards and "data-kind='task' data-id='4'" in cards and cards.count("task-chip") == 2, "question card shows task chips")
plain = dr._render_question_cards([{"id": 9, "title": "q", "project": "X"}], [], _html.escape)
ok("task-chip" not in plain, "question card without tasks has no chips")
js = open(os.path.join(SRC, "session-master-kit", "assets", "dashboard.js"), encoding="utf-8").read()
ok("q.tasks" in js and "data-kind=\"task\"" in js, "question dialog renders task chips")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
