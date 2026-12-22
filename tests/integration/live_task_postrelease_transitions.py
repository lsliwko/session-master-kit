"""Post-release CLI transitions, project selection, ledger replay and rebuilding the view."""
import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitprerel-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
EMPTY_T = "# Open tasks\n\n## Open\n\n## Done\n\n"


ok = tkit.ok


def project():
	"""Return (project dir, env, tasks view path, ledger path) of a fresh isolated copy of the kit with an empty ledger."""
	p = os.path.join(T, "p")
	P = os.path.join(p, "proj")
	shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", ".state", "__pycache__", ".DS_Store"))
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


def snapshot():
	"""Capture files and directories so read-only commands can be checked even with a cold cache."""
	return {p: (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None for p in Path(T).rglob("*")}


# PAUSED (POST-RELEASE): paused until the next release is completed
open(LEDGER, "w", encoding="utf-8").write("")
open(TASKS, "w", encoding="utf-8").write(EMPTY_T)
run("ledger-import")
for title, proj in (("Alpha post", "Alpha"), ("Alpha pre", "Alpha"), ("Beta post", "Beta"), ("Alpha active", "Alpha")):
	run("t-add", "--title", title, "Do " + title, project=proj)
before_postrelease = Path(LEDGER).read_bytes()
rc, out, _ = run("t-postrelease", "1", "wait", "for", "next", "release")
ok(rc == 0 and "T1 PAUSED (POST-RELEASE): wait for next release" in out, "t-postrelease N NOTE prints the state: " + out)
ok("- Status: PAUSED (POST-RELEASE): wait for next release (" in view().partition("## Done")[0], "the tasks view shows the Status line and the task stays open")
rc, out, _ = run("t-list", "--flat")
lines = [l for l in out.splitlines() if l.startswith("T")]
ok(lines[-1].startswith("T1 [PAUSED (POST-RELEASE): wait for next release") and lines[0].startswith("T2 "), "t-list --flat shows the state after the active tasks: " + out)
rc, out, _ = run("t-list")
ok(out.splitlines()[-1].startswith("[PAUSED (POST-RELEASE): wait for next release] 1: T1 "), "t-list groups the post-release task under its reason: " + out)
rc, out, err = run("t-postrelease", "99")
ok(rc != 0 and "T99" in (out + err), "t-postrelease of an unknown task is refused")
rc, out, err = run("t-postrelease")
ok(rc != 0 and "usage" in (out + err), "t-postrelease without N prints usage")
# resume by hand
rc, out, _ = run("t-resume", "1")
ok(rc == 0 and "T1 resumed" in out and "PAUSED (POST-RELEASE)" not in view(), "t-resume reopens a PAUSED (POST-RELEASE) task by hand")
# t-pause --project leaves it alone, t-resume --project keeps its meaning for PAUSED
run("t-postrelease", "1", "again")
rc, out, _ = run("t-pause", "--project", "Alpha", "x")
ok("paused 2 task(s) of project Alpha: T2, T4" in out, "t-pause --project leaves the PAUSED (POST-RELEASE) task alone: " + out)
run("t-resume", "--project", "Alpha")
ok("PAUSED (POST-RELEASE): again" in view(), "t-resume --project does not touch the PAUSED (POST-RELEASE) task")
# t-release: selected task numbers and project-scoped reopening
run("t-postrelease", "3", "beta waits")
run("t-prerelease", "2", "alpha done")
for title, proj in (("Alpha later one", "Alpha"), ("Beta later", "Beta"), ("Alpha later two", "Alpha")):
	run("t-add", "--title", title, "Do " + title, project=proj)
for n in ("5", "6", "7"):
	run("t-prerelease", n)
before = snapshot()
rc, out, _ = run("t-release", "2", "--dry-run", project="Alpha")
ok(rc == 0 and out.splitlines() == ["would close 1 task(s) of project Alpha: T2",
                                     "would reopen 1 PAUSED (POST-RELEASE) task(s) of project Alpha: T1"] and snapshot() == before,
   "dry run previews selected closes and project-scoped reopens without writing: " + out)
for numbers, bad in (("2,4", "T4"), ("2,6", "T6"), ("2,99", "T99")):
	rc, out, err = run("t-release", numbers, project="Alpha")
	ok(rc != 0 and bad in err and snapshot() == before, "invalid selection leaves all tasks untouched: " + numbers + " " + out + err)
rc, out, err = run("t-release", "--project", "Alpha", "--all-projects")
ok(rc != 0 and "--all-projects" in err and snapshot() == before, "conflicting project options leave all tasks untouched: " + out + err)
rc, out, _ = run("t-release", "2", "shipped", project="Alpha")
ok(rc == 0 and "released 1 task(s) of project Alpha: T2" in out and "reopened 1 PAUSED (POST-RELEASE) task(s) of project Alpha: T1" in out,
   "t-release N NOTE uses MASTER_TASK_PROJECT for closes and reopens: " + out)
open_part, _, done_part = view().partition("## Done")
ok(all(f"### T{n} " in open_part for n in (5, 6, 7)) and "- Result: shipped" in done_part, "selected release defers other tasks and preserves the note")
ok("PAUSED (POST-RELEASE): beta waits" in view().partition("## Done")[0] and "PAUSED (POST-RELEASE): again" not in view(), "the other project's PAUSED (POST-RELEASE) task stays paused")
rc, out, _ = run("t-release", "7,5", "--project", "Alpha")
ok(rc == 0 and "released 2 task(s) of project Alpha: T5, T7" in out, "t-release accepts a comma-separated task selection: " + out)
run("t-release", "6", "--project", "Beta")
run("t-postrelease", "3", "beta waits again")
rc, out, _ = run("t-release", "--project", "Beta")
ok(rc == 0 and "released 0 task(s) of project Beta" in out and "reopened 1 PAUSED (POST-RELEASE) task(s) of project Beta: T3" in out and "PAUSED (POST-RELEASE)" not in view(), "t-release reopens PAUSED (POST-RELEASE) tasks also without any pre-release task: " + out)
rc, out, _ = run("t-release")
ok(rc == 0 and "reopened" not in out, "t-release with nothing held is a no-op")
# rebuild of the views from the ledger keeps the state
run("t-postrelease", "4", "rebuild")
open(TASKS, "w", encoding="utf-8").write(EMPTY_T)
run("t-add", "--title", "Rebuild trigger", "Do it", project="Alpha")  # a ledger write regenerates the view
ok("- Status: PAUSED (POST-RELEASE): rebuild (" in view().partition("## Done")[0], "the view rebuilt from the ledger keeps the PAUSED (POST-RELEASE) state")
# a ledger without the event loads as before
Path(LEDGER).write_bytes(before_postrelease)
tkit.drop_ledger_database(state=os.path.join(T, "p", "state"))	# the older file lacks saved events: accept it as it is
open(TASKS, "w", encoding="utf-8").write(EMPTY_T)
rc, out, _ = run("t-list")
ok(rc == 0 and "Alpha post" in out and "PAUSED (POST-RELEASE)" not in out, "a ledger without postrelease events replays and lists normally")
shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
