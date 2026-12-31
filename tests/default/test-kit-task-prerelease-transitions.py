#!/usr/bin/env python3
"""DONE, PRE-RELEASE task state tests (any OS, Python 3.12+, stdlib only): t-prerelease, the Status text in the tasks view and
t-list, the shared held-task helper, task loop and t-progress --next skipping, scoped and dry-run t-release, t-resume /
t-status / t-done on a pre-release task, a legacy ledger without the event, dashboard card.
Usage: python3 test-kit-task-prerelease-transitions.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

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
	r = fixture_cli.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "master.py")] + list(args),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=P, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def view():
	"""Return the text of the generated tasks view."""
	return open(TASKS, encoding="utf-8").read()


def snapshot():
	"""Capture files and directories so read-only commands can be checked even with a cold cache."""
	return {p: (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None for p in Path(T).rglob("*")}


before = snapshot()
rc, out, _ = run("t-release", "--dry-run")
ok(rc == 0 and "would close 0 task(s)" in out and "would reopen 0" in out and snapshot() == before,
   "dry run on a fresh project previews both actions without creating state or cache files: " + out)
run("ledger-import")
for title, proj in (("Alpha one", "Alpha"), ("Alpha two", "Alpha"), ("Beta one", "Beta"), ("Beta two", "Beta")):
	run("t-add", "--title", title, "Do " + title, project=proj)

# t-prerelease: Status line, listing, ordering
rc, out, _ = run("t-prerelease", "1", "merged", "in", "the", "clone")
ok(rc == 0 and "T1 DONE, PRE-RELEASE: merged in the clone" in out, "t-prerelease N NOTE prints the state: " + out)
ok("- Status: DONE, PRE-RELEASE: merged in the clone (" in view().partition("## Done")[0], "the tasks view shows the Status line and the task stays open")
rc, out, _ = run("t-list", "--flat")
lines = [l for l in out.splitlines() if l.startswith("T")]
ok(lines[-1].startswith("T1 [DONE, PRE-RELEASE: merged in the clone") and lines[0].startswith("T2 "), "t-list --flat shows the state and sorts it after the active tasks: " + out)
rc, out, _ = run("t-list")
ok(out.splitlines()[0].startswith("T2 ") and out.splitlines()[-1].startswith("[DONE, PRE-RELEASE: merged in the clone] 1: T1 "), "t-list groups the pre-release task under its reason after the active ones: " + out)
for mode in ("--active", "--no-prerelease"):
	rc, out, _ = run("t-list", "--state", "open", mode)
	ok(rc == 0 and "T2 " in out and "T1 " not in out and "PRE-RELEASE" not in out, "t-list " + mode + " skips prerelease tasks")
rc, out, err = run("t-prerelease", "99")
ok(rc != 0 and "T99" in (out + err), "unknown task is refused")
rc, out, err = run("t-prerelease")
ok(rc != 0 and "usage" in (out + err), "no N prints usage")

# pause/resume interplay
rc, out, _ = run("t-pause", "--project", "Alpha", "x")
ok("paused 1 task(s) of project Alpha: T2" in out, "t-pause --project leaves the pre-release task alone: " + out)
run("t-resume", "--project", "Alpha")
ok("DONE, PRE-RELEASE" in view(), "t-resume --project does not touch the pre-release task")

# resume / status reopen
rc, out, _ = run("t-resume", "1")
ok(rc == 0 and "T1 resumed" in out and "DONE, PRE-RELEASE" not in view(), "t-resume reopens a pre-release task")
run("t-prerelease", "1", "again")
run("t-status", "1", "doing: more work")
ok("- Status: doing: more work (" in view() and "PRE-RELEASE" not in view(), "t-status reopens a pre-release task")
rc, out, _ = run("t-resume", "2")
ok(rc != 0, "t-resume of an active task is still refused")

# t-release: explicit and default projects, then all projects
run("t-prerelease", "1", "n1")
run("t-prerelease", "3", "n3")
run("t-prerelease", "4", "n4")
run("push-record", "abc1234")
run("push-record", "def5678")
before = Path(LEDGER).read_bytes()
write = os.write


def fail_release(fd, data):
	"""Fail the ledger append that would persist the first release event after half of its bytes (the append is cut back)."""
	if b"/release/" in bytes(data):
		write(fd, bytes(data)[:len(data) // 2])
		raise OSError("simulated release write failure")
	return write(fd, data)


with patch.object(os, "write", fail_release):
	try:
		rc, out, err = run("t-release", "--project", "Beta")
	except OSError as exc:
		rc, out, err = 1, "", str(exc)
ok(rc != 0 and "simulated release write failure" in out + err and Path(LEDGER).read_bytes() == before,
   "a failed release write leaves pre-release tasks open for retry")
rc, out, _ = run("t-release", "--project", "Beta", "shipped", "10.10.0")
ok(rc == 0 and "released 2 task(s) of project Beta: T3, T4" in out and "T1 DONE, PRE" not in out, "t-release --project closes only that project: " + out)
saved_rows = Path(LEDGER).read_bytes()[len(before):].splitlines()
ok(len(saved_rows) == 1, f"one release command produces one revision (got {len(saved_rows)})")
saved = [e for e in lf.facts(LEDGER) if e["id"] in (3, 4) and e["event"] in ("done", "release")]
ok([(e["id"], e["event"]) for e in saved] == [(3, "done"), (3, "release"), (4, "done"), (4, "release")]
   and all(e["push"] == "def5678" and e["version"] == e["kit"] and e["note"] == "shipped 10.10.0" for e in saved[1::2]),
   "retry records each closure with its release note, kit version and latest shared push")
done_part = view().partition("## Done")[2]
ok("### T3" in done_part and "### T4" in done_part and "shipped 10.10.0" in done_part, "released tasks are done with the note as result")
ok("DONE, PRE-RELEASE: n1" in view().partition("## Done")[0], "the other project's pre-release task stays open")
run("t-add", "--title", "Default project task", "Finish it")
run("t-prerelease", "5")
run("t-postrelease", "2", "after Alpha ships")
rc, out, _ = run("t-release", "11.2.1")
ok(rc == 0 and f"released 1 task(s) of project {os.path.basename(P)}: T5" in out and "- Result: 11.2.1" in view().partition("## Done")[2],
   "t-release uses the same project fallback as t-add and keeps a dotted version as the note: " + out)
ok("DONE, PRE-RELEASE: n1" in view() and "PAUSED (POST-RELEASE): after Alpha ships" in view(), "default project leaves other projects' tasks alone")
rc, out, _ = run("t-release", "--all-projects")
ok(rc == 0 and "released 1 task(s): T1" in out and "reopened 1 PAUSED (POST-RELEASE) task(s): T2" in out,
   "t-release --all-projects closes and reopens across projects: " + out)
rc, out, _ = run("t-release")
ok(rc == 0 and "released 0 task(s)" in out, "t-release with nothing to close is a no-op")
run("t-prerelease", "2")
rc, out, _ = run("t-done", "2", "single")
ok(rc == 0 and "### T2" in view().partition("## Done")[2], "t-done on a pre-release task works")

run("t-add", "--title", "Batch one", "text")
run("t-add", "--title", "Batch two", "text")
run("t-add", "--title", "Batch dependent", "text", "--on", "T6,T7")
before = Path(LEDGER).read_bytes()
rc, out, err = run("t-done", "6,99", "batch")
ok(rc != 0 and "T99" in err + out and Path(LEDGER).read_bytes() == before, "t-done refuses an invalid batch without closing any task")
rc, out, err = run("t-done", "T6,7,6", "batch result", "--date", "2026-01-01", "--outcome", "done")
batch = Path(LEDGER).read_bytes()[len(before):].splitlines()
ok(len(batch) == 1, f"one batch completion produces one revision (got {len(batch)})")
closed = [e for e in lf.facts(LEDGER) if e["event"] == "done" and e["id"] in (6, 7)]
ok(rc == 0 and [e["id"] for e in closed] == [6, 7] and all(e["text"] == "batch result" and e["date"] == "2026-01-01" and e["outcome"] == "done" for e in closed), "t-done closes each selected task once with the shared fields")
ok("no longer blocked: T8" in out and "### T6" in view().partition("## Done")[2] and "### T7" in view().partition("## Done")[2], "batch closure refreshes the view and releases the dependent task")

# legacy ledger without the event still reads
events = [json.loads(l) for l in open(LEDGER, encoding="utf-8") if l.strip()]
old = [e for e in lf.legacy_tasks(events) if e.get("op") != "prerelease"]
open(LEDGER, "w", encoding="utf-8").write("".join(json.dumps(dict(e, n=i)) + "\n" for i, e in enumerate(old, 1)))
tkit.drop_ledger_database(state=os.path.join(T, "p", "state"))	# accept the rewritten file
rc, out, _ = run("t-list", "--all")
ok(rc == 0 and "PRE-RELEASE" not in out, "ledger without prerelease events replays and lists normally")
open(LEDGER, "a", encoding="utf-8").write("not json\n")
rc, out, err = run("t-list")
ok(rc == 0 or "ledger" in (out + err).lower(), "a corrupt ledger line gives a clear result, no traceback: " + (out + err)[-120:])

# the shared helper and the task loop
sys.path.insert(0, os.path.join(SRC, "session-master-kit"))
import master as _master  # noqa: E402
lg = _master._submod("ledger")
blk = lambda status: "### T9 | x\n- Status: %s (2026-12-14)\n" % status
ok(lg.is_held(blk("DONE, PRE-RELEASE: n")) and lg.is_held(blk("PAUSED: r")) and not lg.is_held(blk("open")), "is_held covers both states and nothing else")
ok(lg.is_prerelease(blk("done, pre-release")) and not lg.is_prerelease(blk("PAUSED")), "is_prerelease is case-insensitive")
tp = tkit.load_path("task_progress_prerelease_test", os.path.join(SRC, "examples", "plugins", "task_progress.py"), register=True)
titles = {1: {"title": "a", "open": True, "ledger_status": "DONE, PRE-RELEASE: n (2026-12-14)"}, 2: {"title": "b", "open": True, "ledger_status": "open (2026-12-14)"}}
loop = tp._loop_tasks(titles, [], 0)
ok(loop["pending"] == [2] and 1 not in loop["stalled"] and 1 not in loop["unclosed"], "task loop skips the pre-release task: %s" % loop)

# dashboard task view (/api/v2)
import types  # noqa: E402
import dashboard_render as dr  # noqa: E402
import dashboard_api_v2 as api  # noqa: E402
api.D = types.SimpleNamespace(_view=dr)
c = api._task_view({"id": 7, "title": "t", "state": "prerelease", "importance": "medium", "project": "X"})
ok(c["progress"]["color"] == "success" and "Done (pre-release)" in c["parts"], "pre-release task view: success colour, label")

ok(lg.is_postrelease(blk("PAUSED (POST-RELEASE): n")) and lg.is_postrelease(blk("paused (post-release)")) and not lg.is_paused(blk("PAUSED (POST-RELEASE): n")) and not lg.is_postrelease(blk("PAUSED: n")) and lg.is_held(blk("PAUSED (POST-RELEASE)")) and not lg.is_postrelease(blk("open")), "is_postrelease is case-insensitive and held")
titles = {1: {"title": "a", "open": True, "ledger_status": "PAUSED (POST-RELEASE): n (2026-12-15)"}, 2: {"title": "b", "open": True, "ledger_status": "open (2026-12-15)"}}
loop = tp._loop_tasks(titles, [], 0)
ok(loop["pending"] == [2] and 1 not in loop["stalled"] and 1 not in loop["unclosed"], "task loop skips the PAUSED (POST-RELEASE) task: %s" % loop)
# dashboard task view
c = api._task_view({"id": 8, "title": "t", "state": "postrelease", "importance": "medium", "project": "X"})
ok(c["progress"]["color"] == "warning" and "Paused (post-release)" in c["parts"], "dashboard API task view: warning colour, label Paused (post-release)")
appjs = open(os.path.join(SRC, "session-master-kit", "assets", "v2", "app.js"), encoding="utf-8").read()
ok("return this.can(t, 'resume')" in appjs and "'postrelease']" in appjs and "'Paused (post-release)'" in appjs, "dashboard page: resumable, part of the Paused filter, label")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
