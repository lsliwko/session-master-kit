#!/usr/bin/env python3
"""Recurring tasks through the real task_progress plugin: one loop pass (`task-loop run` with a master that dies after the first round)
in a temporary project with a fixed clock. A paused or disabled loop adds nothing and writes no state; un-paused it adds exactly one
task of the preset `kit-enhancements` with its project label and nudge text; the next pass adds nothing.
Usage: python3 test-kit-recurring-loop.py KIT_FOLDER"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitrecurloop-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
ST, HOME = os.path.join(T, "state"), os.path.join(T, "home")
KIT = os.path.join(P, "session-master-kit")
D = os.path.join(P, "docs")
PLUG = os.path.join(ST, "plugins", "task_progress")
for d in (os.path.join(P, ".claude"), os.path.join(HOME, ".claude"), D, ST, PLUG):
	os.makedirs(d, exist_ok=True)
CONF = os.path.join(P, ".claude", "session-master-config.json")
STATE_FILE = os.path.join(ST, "recurring-nudges.json")
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "SESSION_MASTER", "CODE_SEARCH"))}
ENV.update(HOME=HOME, USERPROFILE=HOME, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, SESSION_MASTER_DIR=ST,
           CLAUDE_SESSION_PID=str(os.getppid()), SESSION_MASTER_PROVIDER="claude", SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
           MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]", MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"),
           MASTER_TASKS_FILE=os.path.join(D, "t.md"), MASTER_LEDGER_FILE=os.path.join(D, "ledger.jsonl"),
           SESSION_MASTER_KIT_LEDGER_OK="1", SESSION_MASTER_NO_TASK_LOOP="1", PYTHONIOENCODING="utf-8")
M = tkit.kit_path("master", folder=KIT)
NOW = 1_800_000_000.0

PASS_SNIPPET = r'''
import contextlib, importlib.util, os, sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
sys.path.insert(0, %(kit)r)
import master as m
sys.argv = [m.__file__, "task-loop", "run"]
spec = importlib.util.spec_from_file_location("tp_under_test", %(plugin)r)
tp = importlib.util.module_from_spec(spec)
sys.modules["tp_under_test"] = tp
spec.loader.exec_module(tp)
plug = %(plug)r
api = Mock(project_dir=%(proj)r, state_dir=%(state)r, state_path=lambda name: os.path.join(plug, name))
tp.register(api)
cmd = next(a[1] for a, _ in api.command.call_args_list if a[0] == "task-loop")
real_state, ended = m.owner_state, []
def one_round(lock):
	return "dead" if ended else real_state(lock)
m.owner_state = one_round
for name in ("SESSION_MASTER_PID", "CLAUDE_SESSION_PID"):
	os.environ.pop(name, None)
m.session_pid = lambda *args: m.P.env_session_pid()  # detached task loop has no master session ancestor
m.proc_start_time = lambda pid: (m.read_lock() or {}).get("lstart")
if %(legacy)r:
	rules = m._submod("recurring_nudges")
	step = rules.loop_step
	def legacy_step(now, owner=None):
		# An installed plugin may still use the original loop_step(now) API.
		assert m.session_pid() is None and owner["provider"] == "gemini" and real_state(owner) == "alive"
		for lock in (dict(owner, fence_token=owner["fence_token"] + 1), None):
			with patch.object(m, "read_lock", return_value=lock):
				result = step(now)
			assert "BLOCKED (master lock)" in result, result
			assert not os.path.exists(os.path.join(m.STATE, "recurring-nudges.json"))
		return step(now)
	rules.loop_step = legacy_step
# Only the loop's sleep ends the round. Subprocess waits must keep the real clock.
clock = SimpleNamespace(**vars(tp.time))
clock.sleep = lambda _: ended.append(True)
clock.time = lambda: %(now)r
with patch.dict(sys.modules, {"__main__": m}), patch.object(tp, "time", clock):
	rc = cmd(["run"])
print("RC", rc, [a[0] for a, _ in api.log.call_args_list if "recurring" in str(a[0]) or "daily check" in str(a[0])])
'''


ok = tkit.ok


def run(*args, snippet=None):
	"""Run master.py with ARGS (or the SNIPPET python source); return (exit code, stdout + stderr)."""
	cmd = [sys.executable, "-I", M] + list(args)
	if snippet:
		cmd = [sys.executable, "-I", "-c", snippet]
	r = fixture_cli.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=1200)
	return r.returncode, r.stdout.decode("utf-8", "replace").strip()


def loop_pass(at=NOW, legacy=False):
	"""One round of the real task loop at the fixed clock; return its output."""
	return run(snippet=PASS_SNIPPET % {"kit": KIT, "plugin": os.path.join(P, "examples", "plugins", "task_progress.py"), "plug": PLUG,
	                                   "proj": P, "state": ST, "now": at, "legacy": legacy})[1]


def tasks():
	"""Open tasks as text."""
	return run("t-list", "--full")[1]


json.dump({"task_loop": {"recurring": [{"preset": "kit-enhancements"}], "task_review_nudges": False}}, open(CONF, "w"))
ok(run("claim", "boss")[0] == 0, "claim")
lock = json.load(open(os.path.join(ST, "master.lock"))) if os.path.exists(os.path.join(ST, "master.lock")) else {}

# the daily check has something to ask in every round
with open(os.path.join(ST, "agent-runs.jsonl"), "w", encoding="utf-8") as f:
	for i in range(3):
		f.write(json.dumps({"job": "lost%d" % i, "status": "FAILED", "exit": 1, "provider": "claude", "tokens": 90_000_000, "ended": NOW - 9000 + i}) + "\n")
DAILY = os.path.join(ST, "daily-check.json")

# paused: a session pause of exactly this master session
rc, out = run(snippet="import sys; sys.path.insert(0, %r); import master as m, json; l = m.read_lock(); print(json.dumps({k: l.get(k) for k in ('pid', 'lstart', 'fence_token')}))" % KIT)
pause = json.loads(out.splitlines()[-1])
json.dump(pause, open(os.path.join(PLUG, "task-loop-pause.json"), "w"))
out = loop_pass()
ok("RC 0" in out, "paused: the loop round ran", out)
ok("recurring" not in tasks() and not os.path.exists(STATE_FILE), "paused: no task, no state file", tasks())
ok(not os.path.exists(DAILY), "paused: no daily check")

# disabled in the provider settings
os.remove(os.path.join(PLUG, "task-loop-pause.json"))
json.dump({"provider_rules": {"claude": {"task_loop_enabled": False}}}, open(os.path.join(ST, "general-settings.json"), "w"))
out = loop_pass()
ok("RC 0" in out and "recurring:kit-enhancements" not in tasks() and not os.path.exists(STATE_FILE), "disabled: no task, no state file", out + tasks())
ok(not os.path.exists(DAILY), "disabled: no daily check")

# running: exactly one task with project label and the nudge text
os.remove(os.path.join(ST, "general-settings.json"))
out = loop_pass()
txt = tasks()
ok("RC 0" in out and "added T1" in out, "running: the loop adds a task", out)
ok("task loop: daily check: Q1: Agent runs of claude ended without a result" in out and "Suggestion: Agent runs of claude" in run("q-list", "--full")[1],
   "running: the detached loop asks the suggestion of the daily check as the master, and logs it", out)
ok(txt.count("recurring:kit-enhancements") == 1 and "Session Master Kit" in txt and "Session Master Kit enhancements (" in txt, "one task with the project label", txt)
ok("ranked, small, testable" in txt and "NOT part of this task" in txt and "[priority: low]" in txt, "task text carries the nudge", txt)
ok(json.load(open(STATE_FILE))["entries"]["kit-enhancements"]["last"] == NOW, "last run recorded with the fixed clock")
out = loop_pass()
ok("RC 0" in out and "added" not in out and tasks().count("recurring:kit-enhancements") == 1, "the next pass adds nothing", out + tasks())
# the dashboard sets the same schedule to every 10 minutes; the running loop follows it
json.dump({"task_loop_nudges": {"task:kit-enhancements": {"seconds": 600}}}, open(os.path.join(ST, "general-settings.json"), "w"))
ok("added" not in loop_pass(NOW + 600) and tasks().count("recurring:kit-enhancements") == 1, "every 10 minutes: no second open task")
ok(run("t-done", "1", "ok")[0] == 0, "close the task")
ok("added" not in loop_pass(NOW + 599), "every 10 minutes: not after 599 seconds")
out = loop_pass(NOW + 600)
ok("added T2" in out and tasks().count("recurring:kit-enhancements") == 1, "every 10 minutes: the next task after 600 seconds", out)
os.remove(os.path.join(ST, "general-settings.json"))
REVIEW_STATE = os.path.join(PLUG, "task-loop-review.json")
ok(not os.path.exists(REVIEW_STATE), "configured off: no task review despite an open task")

# the question-review nudge goes through the same gates
json.dump({"task_loop": {"recurring": [{"preset": "question-review"}]}}, open(CONF, "w"))
os.remove(STATE_FILE)
run("q-add", "--title", "Old one", "Is this still wanted?")
INBOX = os.path.join(ST, "master-inbox.jsonl")
nudges = lambda: sum("Question review:" in l for l in open(INBOX)) if os.path.exists(INBOX) else 0
reviews = lambda: sum("Review active tasks, close released ones." in l for l in open(INBOX)) if os.path.exists(INBOX) else 0
json.dump(pause, open(os.path.join(PLUG, "task-loop-pause.json"), "w"))
loop_pass()
ok(nudges() == 0 and not os.path.exists(STATE_FILE), "question review, paused: nothing posted, no state file")
ok(reviews() == 0 and not os.path.exists(REVIEW_STATE), "task review, paused: nothing posted, no state file")
os.remove(os.path.join(PLUG, "task-loop-pause.json"))
json.dump({"provider_rules": {"claude": {"task_loop_enabled": False}}}, open(os.path.join(ST, "general-settings.json"), "w"))
loop_pass()
ok(reviews() == 0 and not os.path.exists(REVIEW_STATE), "task review, disabled loop: nothing posted, no state file")
os.remove(os.path.join(ST, "general-settings.json"))
out = loop_pass()
ok("posted #" in out and nudges() == 1, "question review, running: one nudge in the inbox", out)
ok(reviews() == 1 and json.load(open(REVIEW_STATE))["last"] == NOW, "task review, running: one prompt in the inbox", out)
loop_pass()
ok(nudges() == 1, "question review: the next pass adds nothing")
ok(reviews() == 1, "task review: the next pass adds nothing")
json.dump({}, open(CONF, "w"))
loop_pass(NOW + 3600)
ok(reviews() == 2, "task review: repeats hourly without recurring configuration")

# A preserved older plugin calls loop_step without the owner argument, even after a kit update.
ok(run("t-done", "2", "ok")[0] == 0, "close the last task")
ENV["SESSION_MASTER_PROVIDER"] = "gemini"
ENV["SESSION_MASTER_PID"] = ENV.pop("CLAUDE_SESSION_PID")
ok(run("claim", "boss")[0] == 0, "Gemini master claim")
json.dump({"task_loop": {"recurring": [{"preset": "kit-enhancements"}, {"id": "status-sync", "text": "Review status."}]}}, open(CONF, "w"))
os.remove(STATE_FILE)
out = loop_pass(legacy=True)
ok("RC 0" in out and "added T3" in out and "added T4" in out and "BLOCKED (master lock)" not in out, "detached legacy loop creates both tasks", out)
txt = tasks()
ok(txt.count("recurring:kit-enhancements") == 1 and txt.count("recurring:status-sync") == 1, "both recurring tasks are open", txt)
state = json.load(open(STATE_FILE))["entries"] if os.path.exists(STATE_FILE) else {}
ok(len(state) == 2 and all(r.get("last") == NOW and not r.get("error") and not r.get("failure_count") for r in state.values()),
   "detached Gemini loop records zero recurring failures", state)

print("fails=%d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
