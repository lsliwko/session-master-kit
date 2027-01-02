#!/usr/bin/env python3
"""Recurring task nudges of the task loop (recurring_nudges.py): due, not due, previous task still open, one catch-up after a long sleep,
restart, two loops at once, paused loop, provider list with an exhausted provider, invalid config, no config = no change, window,
the `recurring` command and the presets (context-files: file sizes and their change). A fake clock drives every step; everything runs in a temporary project.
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
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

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
	r = fixture_cli.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=900)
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
with open(os.path.join(ST, "general-settings.json"), "w") as f:
	json.dump({"task_loop_nudges": {"task:daily": {"enabled": False}}}, f)
ok(step(NOW) == "None" and count() == 0, "a disabled dashboard schedule does not create a task")
os.remove(os.path.join(ST, "general-settings.json"))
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
	r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=900)
	results.append(r.stdout.decode().strip())


threads = [threading.Thread(target=loop) for _ in range(2)]
for t in threads:
	t.start()
for t in threads:
	t.join()
ok(count() == 1 and sum(r.startswith("recurring: added") for r in results) == 1, "two loops at once add one task", results)

# paused and disabled loops: tests/default/test-kit-recurring-loop.py runs the real plugin

# invalid config: skipped with one warning
config({"id": "bad id", "text": "x"}, ENTRY, dict(ENTRY, id="short", every_hours=0.08), dict(ENTRY, id="daily"))
r = step(later + 100 * 24 * H)
ok(r.count("WARNING") == 3 and "id is missing or invalid" in r and "recurring short: every_hours must be a number from 0.0833 (5 minutes) to" in r and "used twice" in r, "invalid entries warn", r)
ok(step(later + 100 * 24 * H + 60) == "None", "the warning shows once")
config({"id": "x", "text": "t", "preset": "nope"})
ok("unknown preset" in step(later + 200 * 24 * H), "unknown preset warns")
with open(CONF, "w") as f:
	json.dump({"task_loop": {"recurring": "yes"}}, f)
ok("must be a list" in step(later + 300 * 24 * H), "recurring that is no list warns")

# the lower limit is 5 minutes, counted in whole seconds; whole hours stay what they were
rc, out = run(py='''
r = m._submod("recurring_nudges")
def hours(value):
    entries, warnings = r.settings({"task_loop": {"recurring": [{"id": "a", "text": "t", "every_hours": value}]}})
    return entries[0]["every_hours"] if entries and not warnings else None
assert [hours(v) for v in (1, 24, 168, 0.5, 1 / 6, 5 / 60, 0.0833, 299.5 / 3600)] == [1, 24, 168, 0.5, 1 / 6, 5 / 60, 0.0833, 299.5 / 3600]
assert [hours(v) for v in (299.45 / 3600, 0.0831, 0, -1, True, None, "1", float("nan"), float("inf"))] == [None] * 9
from smk.cli.helptext import HELP
limits = "every_hours (at least %.4f = %d minutes, default %g) or window" % (r.MIN_SECONDS / 3600, r.MIN_SECONDS // 60, r.DEFAULT_HOURS)
assert limits in " ".join(HELP["recurring"].replace("#", " ").split()), limits
print("limits passed")
''')
ok(rc == 0 and "limits passed" in out, "every_hours: 5 minutes or more, also in the help text", out)

# every 10 minutes: due after 600 seconds, never a second open task, one catch-up
config(dict(ENTRY, id="often", every_hours=1 / 6))
often = later + 400 * 24 * H
ok(step(often).startswith("recurring: added") and count("recurring:often") == 1, "every 10 minutes: the first run adds one task")
ok(step(often + 600) == step(often + 1200) == "None" and count("recurring:often") == 1, "every 10 minutes: nothing while the task is open")
rc, out = run("recurring", "dry-run", "often")
ok(rc == 0 and "would add nothing: T%d is still open" % json.load(open(STATE_FILE))["entries"]["often"]["task"] in out, "every 10 minutes: the dry run names the open task", out)
run("t-done", str(json.load(open(STATE_FILE))["entries"]["often"]["task"]), "ok")
json.dump({"entries": {"often": {"last": often, "task": 1}}}, open(STATE_FILE, "w"))
ok(step(often + 599) == "None", "every 10 minutes: not after 599 seconds")
ok(step(often + 600).startswith("recurring: added") and count("recurring:often") == 1, "every 10 minutes: the next task after 600 seconds")
run("t-done", str(json.load(open(STATE_FILE))["entries"]["often"]["task"]), "ok")
ok(step(often + 7200).startswith("recurring: added") and step(often + 7230) == "None" and count("recurring:often") == 1, "every 10 minutes: one catch-up task")
run("t-done", str(json.load(open(STATE_FILE))["entries"]["often"]["task"]), "ok")

# the interval of the dashboard counts for the commands too
config(dict(ENTRY, id="often"))
json.dump({"task_loop_nudges": {"task:often": {"seconds": 600}}}, open(os.path.join(ST, "general-settings.json"), "w"))
for age, want in ((660, "would add a task now"), (540, "would add nothing: not due")):
	json.dump({"entries": {"often": {"last": time.time() - age, "task": 1}}}, open(STATE_FILE, "w"))
	rc, out = run("recurring", "dry-run", "often")
	ok(rc == 0 and want in out, "dashboard interval of 10 minutes, last run %d seconds ago: %s" % (age, want), out)
os.remove(os.path.join(ST, "general-settings.json"))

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

# Simulate the local clock changing at 02:00, including on systems without tzset.
rc, out = run(py='''
import calendar, time
from unittest.mock import patch
r = m._submod("recurring_nudges")
def window(change, shift, minutes, last, now):
    def localtime(epoch):
        return time.gmtime(epoch + (shift if epoch >= change else 0))
    def mktime(parts):
        stamp = calendar.timegm(parts)
        return stamp - (shift if stamp >= change else 0)
    with patch.object(r.time, "localtime", localtime), patch.object(r.time, "mktime", mktime):
        return r.decide({"enabled": True, "window": minutes}, last, None, now)
h = 3600
# 00:30 on a 25-hour day, then 23:30 on the eve of a 23-hour day.
repeat = window(2*h, -h, (0, None), 0, h/2)
expired = window(26*h, h, (540, 660), None, 23.5*h)
assert (repeat, expired) == ((False, "not due", 25*h), (False, "not due", 32*h)), (repeat, expired)
''')
ok(rc == 0, "window: next local day across both daylight saving changes", out)

# providers: top model of each usable provider, the exhausted one left out with its reason
config(dict(ENTRY, id="ask", ask_providers=["claude", "gpt"], kind="kit"))
json.dump({"follow_master_only": False, "enabled_providers": ["claude", "gpt"]}, open(os.path.join(ST, "general-settings.json"), "w"))
json.dump({"claude": {"remaining_pct": 60, "updated_epoch": time.time()},
           "gpt": {"remaining_pct": 0, "status": "exhausted", "updated_epoch": time.time()}}, open(os.path.join(ST, "provider-quotas.json"), "w"))
rc, out = run("recurring", "dry-run", "ask")
ok(rc == 0 and "claude:" in out and "Left out: gpt" in out and "used up" in out, "dry run: exhausted provider left out with the reason", out)
ok(count("recurring:ask") == 0, "dry run adds nothing")
os.makedirs(os.path.join(HOME, ".ollama"), exist_ok=True)
json.dump({"follow_master_only": False, "enabled_providers": ["ollama"], "model_tiers": {"ollama": {"top": "demo"}}},
          open(os.path.join(ST, "general-settings.json"), "w"))
rc, out = run(py="""
report = m._submod("recurring_nudges").provider_report
def catalog(pid, timeout):
	assert pid == "ollama" and 0 < timeout <= 1
	if status == "error":
		raise TimeoutError()
	return status, models
m.P.local_models = catalog
for status, models in (("available", ["demo:small"]), ("empty", [])):
	used, left = report({"ask_providers": "top"})
	assert not used and left == [("ollama", "top model 'demo' is not installed")], (used, left)
for status in ("unavailable", "error"):
	assert report({"ask_providers": ["ollama"]}) == ([], [("ollama", "local model list unavailable")])
status, models = "available", ["demo:latest"]
assert report({"ask_providers": ["ollama"]}) == ([("ollama", "demo")], [])
""")
ok(rc == 0, "local top model must be installed, including equivalent tags", out)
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

# preset context-files: daily task with the sizes of the start-load files and the change since its last run
def put(rel, size):
	"""Write SIZE bytes into the project file REL."""
	with open(os.path.join(P, rel), "wb") as f:
		f.write(b"x" * size)


for rel, size in (("AGENTS.md", 120), ("CLAUDE.md", 40), (os.path.join("docs", "handover.md"), 60), (".mcp.json", 30)):
	put(rel, size)
config({"preset": "context-files"})
rc, out = run(py="e = m._submod('recurring_nudges').settings()[0][0]\nprint(e['id'], e['every_hours'], e['mode'], e['priority'], e.get('measure_files'), e.get('project'))")
ok(out == "context-files 24.0 tasks low True None", "context-files: preset resolves", out)
rc, out = run("recurring", "dry-run", "context-files")
ok(rc == 0 and "would add a task now" in out and "AGENTS.md: 120" in out and "CLAUDE.md: 40" in out and "docs/handover.md: 60" in out
   and ".mcp.json: 30" in out and "first run" in out and "GEMINI.md:" not in out and out.index("AGENTS.md: 120") < out.index("CLAUDE.md: 40")
   and "Total: 250" in out and "[priority: low]" in out, "context-files: dry run lists the sizes, AGENTS.md first, missing files left out", out)
C0 = later + 600 * 24 * H
r = step(C0)
ok(r.startswith("recurring: added T") and count("recurring:context-files") == 1 and "AGENTS.md: 120" in tasks(), "context-files: first run adds the task with the sizes", r)
ok(json.load(open(STATE_FILE))["entries"]["context-files"]["sizes"] == {"AGENTS.md": 120, "CLAUDE.md": 40, "docs/handover.md": 60, ".mcp.json": 30},
   "context-files: sizes kept in the state file")
ok(step(C0 + 2 * H) == "None" and step(C0 + 30 * H) == "None" and count("recurring:context-files") == 1, "context-files: once a day, no second open task")
first = json.load(open(STATE_FILE))["entries"]["context-files"]["task"]
run("t-done", str(first), "ok")
put("AGENTS.md", 132)
os.remove(os.path.join(P, "CLAUDE.md"))
r = step(C0 + 50 * H)
txt = tasks()
ok(r.startswith("recurring: added T") and "AGENTS.md: 132 (+12, +10.0 %)" in txt and "docs/handover.md: 60 (+0, +0.0 %)" in txt
   and "Gone since the last run: CLAUDE.md" in txt and "Total: 222 (-28, -11.2 %)" in txt, "context-files: change against the last run", txt)
rc, out = run(py='''
from unittest.mock import patch
from smk.session import handover
r = m._submod("recurring_nudges")
e = r.settings()[0][0]
with patch.object(handover, "start_load_paths", side_effect=OSError("unreadable")):
    title, text = r.compose(e, %r)
assert "Sizes: not measured" in text and text.startswith(r.CONTEXT_FILES_TEXT), text
print("measurement failure passed")
''' % C0)
ok(rc == 0 and "measurement failure passed" in out, "context-files: a failed measurement still gives the task", out)
config({"preset": "context-files", "title": "Files", "text": "Own text.", "every_hours": 48, "priority": "high"})
rc, out = run("recurring", "dry-run", "context-files")
ok("title: Files (" in out and "Own text. [priority: high]" in out and "AGENTS.md: 132" in out and "Daily check" not in out,
   "context-files: the entry's own keys replace the preset's, the sizes stay", out)
rc, out = run(py="print(m._submod('recurring_nudges').settings()[0][0]['every_hours'])")
ok(out == "48.0", "context-files: own every_hours", out)
for rel in ("AGENTS.md", os.path.join("docs", "handover.md"), ".mcp.json"):
	os.remove(os.path.join(P, rel))

# A detached caller may only add a recurring task through the captured live owner fence.
config(dict(ENTRY, id="retry"), dict(ENTRY, id="partial"), dict(ENTRY, id="unknown"), dict(ENTRY, id="stopped"))
rc, out = run(py='''
from unittest.mock import patch
from smk.base.errors import KitError
r = m._submod("recurring_nudges")
led = m._submod("ledger")
now = %r
old = m.read_lock()
st = r._read_state()
st["entries"]["retry"] = {"last": now - 48 * 3600, "task": 1}
r._write_state(st)
with patch.object(m, "session_pid", return_value=None):
    lines, _ = r.run_due(now, only="retry")
    assert "BLOCKED (master lock)" in lines[0], lines
    saved = r._read_state()
    rec = saved["entries"]["retry"]
    assert rec["last"] == now - 48 * 3600 and rec["last_attempt"] == now, rec
    assert (rec["failure_count"], rec["next_retry"], rec["error_category"]) == (1, now + 60, "master_lock"), rec
    row = next(e for e in r.describe(now + 1) if e["id"] == "retry")
    assert not row["due"] and row["next"] == now + 60 and row["error"] == rec["error"], row
    assert r.run_due(now + 59, only="retry") == ([], False) and r._read_state() == saved
    r.run_due(now + 60, only="retry")
    rec = r._read_state()["entries"]["retry"]
    assert rec["failure_count"] == 2 and rec["next_retry"] == now + 180, rec
    assert not r.open_task(next(e for e in r.settings()[0] if e["id"] == "retry"))
    owner = dict(old, fence_token=old["fence_token"] + 1)
    m.write_lock(owner)
    lines, _ = r.run_due(now + 180, only="retry", owner=old)
    assert "BLOCKED (master lock)" in lines[0], lines
    assert r._read_state()["entries"]["retry"]["failure_count"] == 3
    # A new live fence can retry immediately, even though the detached caller is not the master.
    lines, _ = r.run_due(now + 180, only="retry", owner=owner)
    assert lines[0].startswith("added T"), lines
    row = next(e for e in r.describe(now + 180) if e["id"] == "retry")
    assert row["last"] == now + 180 and row["last_attempt"] == now + 180 and row["failure_count"] == 0 and not row["error"] and row["next_retry"] is None, row
    assert any(e.get("source") == "recurring:retry" and e.get("fence") == owner["fence_token"] for e in led.ledger_events())
    assert r.run_due(now + 181, only="retry", owner=owner) == ([], False)
    with patch.object(m, "owner_state", return_value="unknown"):
        lines, _ = r.run_due(now, only="unknown", owner=owner)
    assert "BLOCKED (master lock)" in lines[0], lines
    assert not any(e.get("source") == "recurring:unknown" for e in led.ledger_events())
    try:
        led.t_add("ordinary", "ordinary")
    except KitError as ex:
        assert "BLOCKED (master lock)" in str(ex), ex
    else:
        raise AssertionError("ordinary write accepted from a detached caller")
    try:
        led.t_add("ordinary", "ordinary", recurring_owner=owner)
    except ValueError:
        pass
    else:
        raise AssertionError("recurring fence accepted for an ordinary task")
    # A failure after the ledger write must not create another task during retry.
    original, failures = led.t_add, [KeyboardInterrupt(), RuntimeError("view update failed")]
    def commit_then_fail(*args, **kwargs):
        original(*args, **kwargs)
        raise failures.pop()
    with patch.object(led, "t_add", side_effect=commit_then_fail):
        lines, _ = r.run_due(now, only="partial", owner=owner)
    assert "view update failed" in lines[0], lines
    assert r._read_state()["entries"]["partial"]["error_category"] == "execution"
    lines, _ = r.run_due(now + 60, only="partial", owner=owner)
    assert lines[0].startswith("recovered recurring partial"), lines
    assert not next(e for e in r.describe(now + 60) if e["id"] == "partial")["error"]
    attempt = r.time.time()
    with patch.object(led, "t_add", side_effect=commit_then_fail), r.contextlib.suppress(KeyboardInterrupt):	# stopped before the state is saved
        r.run_due(attempt, only="stopped", owner=owner)
    entry = next(e for e in r.settings()[0] if e["id"] == "stopped")
    with patch.object(m, "session_pid", return_value=owner["pid"]):
        led.t_done(r.open_task(entry), "Finished before restart")
    assert "recovered recurring stopped" in str(r.run_due(attempt + 1, only="stopped", owner=owner)[0])
    assert r._read_state()["entries"]["stopped"]["last"] == attempt
    assert sum(e.get("source") == "recurring:stopped" for e in led.ledger_events() if e.get("event") == "add") == 1
print("retry, fencing and replay passed")
''' % NOW)
ok(rc == 0 and "retry, fencing and replay passed" in out, "denied recurring writes persist backoff, recover on new fence and retain ordinary write protection", out)
ok(count("recurring:retry") == count("recurring:partial") == 1 and count("recurring:stopped") == 0, "recovery leaves the already closed task closed")

# Hourly task review uses the loop's ledger/progress snapshot and persistent post receipt.
tp = tkit.load_path("task_progress_review_test", os.path.join(P, "examples", "plugins", "task_progress.py"))
review_file = os.path.join(ST, "task-loop-review.json")
review_text = "Review active tasks, close released ones."
posts = []
activity = {"titles": {}, "rows": {}}

def review(at, seconds=H, accepted=True):
	def post(text):
		if accepted:
			posts.append(text)
		return accepted
	tp._nudge_task_review(review_file, activity, at, seconds, post)


review(NOW)
activity["titles"] = {1: {"open": False, "ledger_status": "done"},
                      2: {"open": True, "ledger_status": "PAUSED: later"},
                      3: {"open": True, "ledger_status": "in progress"}}
activity["rows"] = {3: {"state": "in_progress", "snooze_until": NOW + H}}
review(NOW)
ok(not posts and not os.path.exists(review_file), "task review: empty, closed, paused and snoozed tasks do not trigger it")
activity["titles"][4] = {"open": True, "ledger_status": "DONE, PRE-RELEASE: awaiting release"}
review(NOW, accepted=False)
ok(not posts and not os.path.exists(review_file), "task review: rejected fence does not record a post")
review(NOW)
ok(posts == [review_text] and json.load(open(review_file))["last"] == NOW, "task review: pre-release task triggers exact inbox text")
review(NOW + H - 1)
ok(len(posts) == 1, "task review: no repeat before one hour")
del activity["titles"][4]
review(NOW + H)
ok(posts == [review_text] * 2, "task review: snooze expiry and exact hourly repeat")
review(NOW + 2 * H, seconds=2 * H)
ok(len(posts) == 2, "task review: configured interval applies")
review(NOW + 3 * H, seconds=2 * H)
ok(len(posts) == 3, "task review: configured interval reached")
activity["titles"][3]["open"] = False
review(NOW + 100 * H)
ok(len(posts) == 3, "task review: no eligible tasks after closure")
activity["titles"][5] = {"open": True, "ledger_status": "open"}
review(NOW + 100 * H)
review(NOW + 100 * H)
ok(posts == [review_text] * 4, "task review: one catch-up after restart or long sleep")

# cron lines: words, clock changes, refusals, first sight, catch-up, the plan of the day, the panel's save
os.environ["TZ"] = "Europe/London"
time.tzset()
sys.path.insert(0, KIT)
from smk.upkeep import crontab, nudges  # noqa: E402
def runs(line, *start):
	return [time.strftime("%d.%m %H:%M", time.localtime(t)) for t in crontab.upcoming(crontab.parse(line), time.mktime(start + (12, 0, 0, 0, 0, -1)), 2)]
for line, start, want in (("30 1 * * *", (2027, 3, 27), ["28.03 02:30", "29.03 01:30"]), ("30 1 * * *", (2027, 10, 30), ["31.10 01:30", "01.11 01:30"]),
                          ("0 0 31 * *", (2027, 1, 31), ["31.03 00:00", "31.05 00:00"]), ("@yearly", (2027, 1, 1), ["01.01 00:00", "01.01 00:00"]),
                          ("0 0 29 feb *", (2027, 1, 1), ["29.02 00:00", "29.02 00:00"]), ("0 9 13 * fri", (2027, 1, 9), ["13.01 09:00", "15.01 09:00"]),
                          ("0,30 8-9/1 * jan mon-fri", (2027, 1, 1), ["04.01 08:00", "04.01 08:30"]), ("0 0 * * 7", (2027, 1, 1), ["03.01 00:00", "10.01 00:00"])):
	ok(runs(line, *start) == want, "cron " + line, str(runs(line, *start)))
for line in ("0 0 31 2 *", "61 * * * *", "* * * *", "5-1 * * * *", "*/0 * * * *", "@reboot", "0 0 * * funday"):
	ok(nudges._cron_reason(line) is not None, "cron refused: " + line)
from smk.dashboard import api_loop  # noqa: E402
ok("words" in api_loop.get_cron(None, {"line": ["@daily"]}) and "error" in api_loop.get_cron(None, {}), "the preview route answers with its data alone")
ok(crontab.words(crontab.parse("0 9 * * mon-fri")) == "At 09:00 on Monday to Friday", "cron in words")
CRON = {"id": "cr", "title": "Cron round", "text": "Do it.", "cron": "0 9 * * *"}
config(dict(CRON, every_hours=2))
ok("only one of cron" in step(NOW) and count("recurring:cr") == 0, "two kinds of schedule are refused")
config(CRON)
ten = time.mktime((2027, 3, 1, 10, 0, 0, 0, 0, -1))
ok(step(ten) == "None" and step(ten + 60) == "None" and count("recurring:cr") == 0, "a new cron entry does not run for a time before it")
def plan(at):
	return run(py="from smk.upkeep import recurring_day as d\nprint([(r['time'], r['state']) for r in d.today(m._submod('recurring_nudges'), %r)])" % at)[1]
ok("('09:00', 'waiting')" in plan(ten + 23 * H + 60), "an overdue first run stands at its time of today")
r = step(ten + 23 * H)
ok("added T" in r and step(ten + 9 * 24 * H) == "None" and count("recurring:cr") == 1, "due at 9, never a second open task", r)
run("t-done", r.split("added T")[1].split(":")[0], "ok")
ok("added T" in step(ten + 9 * 24 * H) and count("recurring:cr") == 1, "one catch-up after the sleep")
rc, out = run("recurring", "list")
ok(rc == 0 and "cron: 0 9 * * *" in out, "list shows the line", out)
json.dump([{"kind": "agent", "agent": "gone", "archived": True, "tasks": [json.load(open(STATE_FILE))["entries"]["cr"]["task"]]}], open(os.path.join(ST, "procs.json"), "w"))
rc, out = run("recurring", "today")
ok(rc == 0 and "waiting" in out and "Cron round (T" in out, "today shows the open task", out)
run("t-done", str(json.load(open(STATE_FILE))["entries"]["cr"]["task"]), "ok")
config({"id": "cr", "text": "t", "every_hours": 1})
json.dump({"entries": {"cr": {"last": ten}}}, open(STATE_FILE, "w"))
for at in (ten + 60, ten + 60 + H):
	ok("added T" in step(at), "a cron line cleared before its first run leaves no run behind")
	run("t-done", str(json.load(open(STATE_FILE))["entries"]["cr"]["task"]), "ok")
ok(plan(ten + H + 120).count("'done'") == 2, "both runs of a day stay in the plan", plan(ten + H + 120))
cfg = {"task_loop": {"recurring": [dict(CRON, cron="0 9 * * *"), {"id": "h", "text": "t"}]}}
rows = nudges.editor_rows(cfg, {}, [])
saved = nudges.update(cfg, {}, nudges.patched(cfg, {}, [{"id": "task:h", "cron": "@daily"}], [], []), [])
ok(nudges.effective_config(cfg, saved)["task_loop"]["recurring"][1] == {"id": "h", "text": "t", "cron": "@daily"}, "the panel's line replaces the interval")
over = {"task_loop_nudges": {"task:cr": {"cron": "@daily"}}}
saved = nudges.update(cfg, over, nudges.patched(cfg, over, [{"id": "task:cr", "cron": ""}], [], []), [])
ok(nudges.effective_config(cfg, saved)["task_loop"]["recurring"][0] == CRON, "an empty field returns to the configured line")
try:
	nudges.update(cfg, {}, nudges.patched(cfg, {}, [{"id": "task:h", "cron": "0 0 31 2 *"}], [], []), [])
	ok(False, "the panel refuses a line which never fits")
except ValueError as ex:
	ok("Schedule" in str(ex), "the panel refuses with the reason", str(ex))

print("fails=%d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
