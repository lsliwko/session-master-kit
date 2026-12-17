#!/usr/bin/env python3
"""Recurring task nudges of the task loop (recurring_nudges.py): due, not due, previous task still open, one catch-up after a long sleep,
restart, two loops at once, paused loop, provider list with an exhausted provider, invalid config, no config = no change, window,
the `recurring` command and the preset. A fake clock drives every step; everything runs in a temporary project.
Usage: python3 test-kit-recurring-nudges.py KIT_FOLDER"""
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
import fixture_cli

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitrecur-"))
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
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]",
           MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"), MASTER_TASKS_FILE=os.path.join(D, "t.md"),
           MASTER_LEDGER_FILE=os.path.join(D, "ledger.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", SESSION_MASTER_NO_TASK_LOOP="1",
           PYTHONIOENCODING="utf-8")
M = os.path.join(KIT, "master.py")
NOW = 1_800_000_000.0	# a fixed instant: tests never read the clock
H = 3600
fails = 0


def ok(cond, what, extra=""):
	"""Print a PASS or FAIL line for COND."""
	global fails
	print(("PASS " if cond else "FAIL ") + what + ("" if cond else "\n" + str(extra)))
	fails += 0 if cond else 1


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


ENTRY = {"id": "daily", "title": "Daily round", "text": "Do the round.", "every_hours": 24, "project": "Demo", "priority": "low"}
rc, out = run("claim", "boss")
ok(rc == 0 and "MASTER = boss" in out, "claim", out)

config()
ok(step(NOW) == "None" and not os.path.exists(STATE_FILE) and count() == 0, "no config: nothing added, no state file")
rc, out = run("recurring")
ok(rc == 0 and "no recurring entries" in out, "no config: list says so", out)
rc, out = run("status")
ok("recurring" not in out, "no config: status unchanged", out)

config(ENTRY)
r = step(NOW)
ok(r.startswith("recurring: added T1") and count() == 1, "first run adds one task", r)
txt = tasks()
ok("Daily round (%s)" % time.strftime("%Y-%m-%d", time.localtime(NOW)) in txt and "Demo" in txt, "title is dated, project set", txt)
ok(json.load(open(STATE_FILE))["entries"]["daily"]["last"] == NOW, "last run saved")
ok(step(NOW + 2 * H) == "None" and count() == 1, "not due after 2 hours")
ok(step(NOW + 30 * H) == "None" and count() == 1, "due but the previous task is still open: no second one")
os.remove(STATE_FILE)
ok(step(NOW + 31 * H) == "None" and count() == 1, "state file lost: the open task still stops a duplicate")
json.dump({"entries": {"daily": {"last": NOW, "task": 1}}}, open(STATE_FILE, "w"))
ok(run("t-done", "1", "ok")[0] == 0, "close the task")
ok(step(NOW + 20 * H) == "None" and count() == 0, "closed but not due yet")
r = step(NOW + 10 * 24 * H)
ok(r.startswith("recurring: added T2") and count() == 1, "after ten days of sleep: one catch-up task", r)
ok(step(NOW + 10 * 24 * H + 60) == "None" and count() == 1, "the restart right after adds nothing")
run("t-done", "2", "ok")
ok(step(NOW + 10 * 24 * H + 25 * H).startswith("recurring: added T3"), "next day: one more, not a pile")

# two loops at once: one task
run("t-done", "3", "ok")
os.remove(STATE_FILE)
later = NOW + 40 * 24 * H
results = []


def loop():
	"""Run one step in its own process."""
	cmd = [sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r); import master as m\nprint(m._submod('recurring_nudges').loop_step(now=%r))" % (KIT, later)]
	r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=180)
	results.append(r.stdout.decode().strip())


threads = [threading.Thread(target=loop) for _ in range(2)]
for t in threads:
	t.start()
for t in threads:
	t.join()
ok(count() == 1 and sum(r.startswith("recurring: added") for r in results) == 1, "two loops at once add one task", results)

# paused and disabled loops: tests/default/test-kit-recurring-loop.py runs the real plugin

# invalid config: skipped with one warning
config({"id": "bad id", "text": "x"}, ENTRY, dict(ENTRY, id="short", every_hours=0.5), dict(ENTRY, id="daily"))
r = step(later + 100 * 24 * H)
ok(r.count("WARNING") == 3 and "id is missing or invalid" in r and "every_hours" in r and "used twice" in r, "invalid entries warn", r)
ok(step(later + 100 * 24 * H + 60) == "None", "the warning shows once")
config({"id": "x", "text": "t", "preset": "nope"})
ok("unknown preset" in step(later + 200 * 24 * H), "unknown preset warns")
with open(CONF, "w") as f:
	json.dump({"task_loop": {"recurring": "yes"}}, f)
ok("must be a list" in step(later + 300 * 24 * H), "recurring that is no list warns")

# window: one run a day inside the window, one catch-up after it
day = time.mktime(time.strptime("2030-05-06 00:00", "%Y-%m-%d %H:%M"))
config(dict(ENTRY, id="win", window="09:00-11:00"))
ok(step(day + 8 * H) == "None", "window: before it nothing")
ok(step(day + 10 * H).startswith("recurring: added"), "window: inside it one task")
first = json.load(open(STATE_FILE))["entries"]["win"]["task"]
run("t-done", str(first), "ok")
ok(step(day + 10.5 * H) == "None", "window: not twice a day")
ok(step(day + 13 * H) == "None", "window: after it nothing the same day")
ok(step(day + 24 * H + 9.5 * H).startswith("recurring: added"), "window: next day inside it adds one")

# providers: top model of each usable provider, the exhausted one left out with its reason
config(dict(ENTRY, id="ask", ask_providers=["claude", "gpt"], kind="kit"))
json.dump({"follow_master_only": False, "enabled_providers": ["claude", "gpt"]}, open(os.path.join(ST, "general-settings.json"), "w"))
json.dump({"claude": {"remaining_pct": 60, "updated_epoch": time.time()},
           "gpt": {"remaining_pct": 0, "status": "exhausted", "updated_epoch": time.time()}}, open(os.path.join(ST, "provider-quotas.json"), "w"))
rc, out = run("recurring", "dry-run", "ask")
ok(rc == 0 and "claude:" in out and "Left out: gpt" in out and "used up" in out, "dry run: exhausted provider left out with the reason", out)
ok(count("recurring:ask") == 0, "dry run adds nothing")
json.dump({"follow_master_only": True}, open(os.path.join(ST, "general-settings.json"), "w"))
rc, out = run("recurring", "dry-run", "ask")
ok("Left out: gpt" in out and "follow the master provider" in out, "provider outside the master's follow list is left out", out)

# CLI and preset
config({"preset": "kit-enhancements"})
rc, out = run("recurring", "list")
ok(rc == 0 and "kit-enhancements" in out and "never" in out, "list shows the preset", out)
rc, out = run("recurring", "dry-run")
ok("would add a task now" in out and "Session Master Kit" in out and "NOT part of this task" in out and "ranked, small, testable" in out
   and "duplicates" in out, "dry run of the preset", out)
rc, out = run("status")
ok("recurring kit-enhancements: on, last never" in out, "status shows configured entries", out)
rc, out = run("recurring", "run", "kit-enhancements")
ok(rc == 0 and "added T" in out, "run adds the task", out)
rc, out = run("recurring", "run", "kit-enhancements")
ok("nothing added" in out, "run again: the previous task is still open", out)
rc, out = run("recurring", "list")
ok("open" in out, "list shows the open task", out)
rc, out = run("recurring", "run", "nope")
ok(rc == 1, "run of an unknown entry fails", out)
rc, out = run("recurring", "bogus")
ok(rc == 2, "bad usage exits 2", out)
config(dict(ENTRY, id="off", enabled=False))
rc, out = run("recurring", "list")
ok(" off " in out, "disabled entry shows off", out)
ok(step(later + 500 * 24 * H) == "None" and count("recurring:off") == 0, "disabled entry adds nothing")

print("fails=%d" % fails)
sys.exit(1 if fails else 0)
