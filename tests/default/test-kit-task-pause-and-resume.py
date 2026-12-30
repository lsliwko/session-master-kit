#!/usr/bin/env python3
"""PAUSED task state tests (any OS, Python 3.12+, stdlib only): t-pause / t-resume (single and by project label), the tasks view, t-list
ordering and --paused, t-status / t-done on a paused task, t-history, old ledgers without pause events, task loop and t-progress --next
skipping paused tasks, dashboard card rendering. Usage: python3 test-kit-task-pause-and-resume.py KIT_PROJECT_ROOT"""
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

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitpause-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
EMPTY_T = "# Open tasks\n\n## Open\n\n## Done\n\n"


ok = tkit.ok


def project():
	"""Return (project dir, env, tasks view path, ledger path) of a fresh isolated copy of the kit with an empty ledger."""
	p = os.path.join(T, "p")
	P = os.path.join(p, "proj")
	shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
	os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
	d = os.path.join(p, "docs")
	os.makedirs(d)
	q, t, led = os.path.join(d, "q.md"), os.path.join(d, "t.md"), os.path.join(d, "ledger.jsonl")
	open(q, "w").write("# Open questions\n\n## Open\n\n## Answered\n\n")
	open(t, "w").write(EMPTY_T)
	env = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(p, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
	           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=q, MASTER_TASKS_FILE=t, MASTER_LEDGER_FILE=led,
	           SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8")
	env.pop("MASTER_TASK_PROJECT", None)
	return P, env, t, led


P, ENV, TASKS, LEDGER = project()


def run(*args, project=None):
	"""Run master.py with ARGS in the isolated project; return (exit code, stdout, stderr)."""
	env = dict(ENV, MASTER_TASK_PROJECT=project) if project else ENV
	r = subprocess.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "master.py")] + list(args),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def view():
	"""Return the text of the generated tasks view."""
	return open(TASKS, encoding="utf-8").read()


run("ledger-import")
for title, proj in (("Alpha one", "Alpha"), ("Alpha two", "Alpha"), ("Beta one", "Beta"), ("Beta two", "Beta")):
	run("t-add", "--title", title, "Do " + title, project=proj)

# single pause / resume
rc, out, _ = run("t-pause", "2", "waiting", "for", "design")
ok(rc == 0 and "T2 paused: waiting for design" in out, "t-pause N REASON")
ok("- Status: PAUSED: waiting for design (" in view(), "view shows Status PAUSED with the reason")
rc, out, _ = run("t-list", "--flat")
lines = out.strip().splitlines()
ok(len(lines) == 4 and lines[-1].startswith("T2 [PAUSED: waiting for design"), "t-list --flat marks the paused task and lists it after the active ones: " + out)
rc, out, _ = run("t-list")
ok(len(out.strip().splitlines()) == 4 and out.strip().splitlines()[-1].startswith("[PAUSED: waiting for design] 1: T2 "), "t-list groups the paused task under its reason: " + out)
rc, out, _ = run("t-list", "--paused")
ok(out.strip().splitlines() == ["[PAUSED: waiting for design] 1: T2 " + [l for l in lines if l.startswith("T2 ")][0].split("] ", 1)[1].split(" | ")[0]], "t-list --paused lists only T2: " + out)
rc, out, _ = run("t-resume", "2")
ok(rc == 0 and "T2 resumed" in out and "- Status: open (" in view() and "PAUSED" not in view(), "t-resume restores open")
rc, out, err = run("t-resume", "2")
ok(rc != 0 and "not paused" in (out + err), "t-resume of a task that is not paused is refused")
rc, out, _ = run("t-list", "--paused")
ok("no paused tasks" in out, "t-list --paused with none")
rc, out, err = run("t-pause", "99")
ok(rc != 0 and "T99" in (out + err), "t-pause of an unknown task is refused")
rc, out, err = run("t-pause")
ok(rc != 0 and "usage" in (out + err), "t-pause without N prints usage")

# bulk by project
rc, out, _ = run("t-pause", "--project", "Beta", "on", "hold")
ok(rc == 0 and "T3" in out and "T4" in out and "paused 2 task(s) of project Beta" in out, "t-pause --project prints the tasks it paused: " + out)
rc, out, _ = run("t-list", "--flat")
ls = out.strip().splitlines()
ok([l.split()[0] for l in ls] == ["T1", "T2", "T3", "T4"] and ls[2].startswith("T3 [PAUSED: on hold") and ls[0].startswith("T1 [open"), "other project untouched, paused after active")
rc, out, _ = run("t-pause", "--project", "Beta")
ok(rc == 0 and "paused 0 task(s)" in out, "bulk pause skips tasks that are already paused")
rc, out, _ = run("t-resume", "--project", "Beta")
ok(rc == 0 and "resumed 2 task(s) of project Beta: T3, T4" in out, "t-resume --project: " + out)
rc, out, _ = run("t-list", "--paused")
ok("no paused tasks" in out, "everything resumed")

# t-status resumes, t-done on a paused task, history
run("t-pause", "1", "later")
rc, out, _ = run("t-status", "1", "doing: back at it")
ok("- Status: doing: back at it (" in view() and "PAUSED" not in view(), "t-status on a paused task resumes it")
run("t-pause", "3", "later")
rc, out, _ = run("t-done", "3", "not needed")
ok(rc == 0 and "T3 done" in out and "### T3" in view().partition("## Done")[2], "t-done is allowed on a paused task")
rc, out, _ = run("t-history", "1")
ok(" pause " in out and " status " in out, "t-history shows the pause event")
rc, out, _ = run("t-history", "2")
ok(" pause " in out and " resume " in out, "t-history shows pause and resume")

# an old ledger (no pause/resume events) replays unchanged
events = [json.loads(l) for l in open(LEDGER, encoding="utf-8") if l.strip()]
old = [e for e in lf.legacy_tasks(events) if e.get("op") not in ("pause", "resume")]
before = view()
open(LEDGER, "w", encoding="utf-8").write("".join(json.dumps(dict(e, n=i)) + "\n" for i, e in enumerate(old, 1)))
tkit.drop_ledger_database(state=os.path.join(T, "p", "state"))	# accept the rewritten file
run("t-status", "4", "doing: x")
rc, out, _ = run("t-list")
ok(rc == 0 and "PAUSED" not in out and "T4 [doing: x" in out, "ledger without pause events replays and lists normally")

# task loop and t-progress --next skip paused tasks
tp = tkit.load_path("task_progress_pause_test", os.path.join(SRC, "examples", "plugins", "task_progress.py"), register=True)
titles = {1: {"title": "a", "open": True, "ledger_status": "PAUSED: later (2026-12-14)"}, 2: {"title": "b", "open": True, "ledger_status": "open (2026-12-14)"}}
loop = tp._loop_tasks(titles, [], 0)
ok(loop["pending"] == [2], "task loop pending list skips the paused task: %s" % loop)

# dashboard task view (/api/v2): paused state shows its colour and label, an idle task not
sys.path.insert(0, os.path.join(SRC, "session-master-kit"))
import types  # noqa: E402
import dashboard_render as dr  # noqa: E402
import dashboard_api_v2 as api  # noqa: E402
api.D = types.SimpleNamespace(_view=dr)
view = lambda **kw: api._task_view(dict({"id": 7, "title": "t", "state": "paused", "importance": "medium", "project": "X"}, **kw))
paused = view()
ok(paused["progress"]["color"] == "warning" and "Paused" in paused["parts"], "paused task view: warning colour, Paused label")
active = view(state="idle")
ok(active["progress"]["color"] == "secondary" and "Paused" not in active["parts"] and "Not started" in active["parts"], "idle task view: no Paused label")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
