#!/usr/bin/env python3
"""t-trace (any OS, Python 3.12+, stdlib only): the joined history of one task: ledger events, questions with answers, agents of the registry
(live and archived), status-file last line, merge record, release event, named missing links, --md / --json, unknown task.
Usage: python3 test-kit-task-trace.py KIT_PROJECT_ROOT"""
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
T = tempfile.mkdtemp(prefix="kittasktrace-")
atexit.register(shutil.rmtree, T, ignore_errors=True)


ok = tkit.ok


HOME, STATE, P, D = (os.path.join(T, x) for x in ("home", "state", "proj", "docs"))
for d in (HOME, STATE, D):
	os.makedirs(d)
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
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
os.makedirs(os.path.join(P, "session-master-kit"), exist_ok=True)
with open(os.path.join(P, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as _f:	# copies in the state folder
	_f.write('{"copies": {"dir": "%s"}}' % os.path.join(STATE, "copies", "{job}", "repo").replace("\\", "/"))


def run(*args):
	"""Run master.py with ARGS in the isolated project; return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                   env=ENV, cwd=P, timeout=120)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


run("ledger-import")
run("t-add", "--title", "Trace me", "Make the trace work")
run("t-add", "--title", "Plain", "Nothing else")
run("q-add", "--task", "1", "--title", "Which way?", "Left or right?")
run("q-answer", "1", "left")
status = os.path.join(P, "agent-1.md")
open(status, "w").write("Hard rules read\n- step\nSTATUS: DONE\n")
run("agent-add", "--from", "me", "agent-1", "work", "--status", status, "--task", "1", "--no-work-dir")
run("agent-done", "agent-1", "--tokens", "1200", "--model", "sonnet", "--task", "1")
run("q-show", "1")
run("q-handled", "1")
code, result = run("t-done", "1", "built it")
if code:
	raise RuntimeError(result)
lf.append(LEDGER, {"kind": "t", "id": 1, "event": "merge", "agent": "agent-1", "files": 2, "plus": 5, "minus": 1, "paths": ["a.py", "b.py"], "ts": "2999-01-01T00:00:00Z"},
          {"kind": "t", "id": 1, "event": "release", "push": "abc1234", "version": "1.2.3", "note": "released", "ts": "2999-01-02T00:00:00Z"})

code, out = run("t-trace", "1")
ok(code == 0 and "Trace me" in out and "Make the trace work" in out, "request text and title shown")
ok("Q1" in out and "left" in out, "question with its answer")
ok("agent-1" in out and "STATUS: DONE" in out and "1200" in out, "agent with tokens and status-file last line")
ok("a.py" in out and "b.py" in out, "changed files from the merge record")
ok("abc1234" in out and "1.2.3" in out, "release push and version")
ok(out.index("task add") < out.index("task done"), "timeline in time order")
code, out = run("t-trace", "2")
ok("no agent recorded" in out and "no merge record" in out and "not done yet" in out, "missing links are named")
code, out = run("t-trace", "1", "--json")
j = json.loads(out)
ok(j["task"] == 1 and j["agents"][0]["agent"] == "agent-1" and j["release"]["push"] == "abc1234", "--json holds the same data")
trace = tkit.load("task_trace", folder=KIT).trace
pushes = [{"kind": "push", "id": 0, "event": "push", "hash": h} for h in ("abc12340", "abc12341", "def5678", "a" * 40)]
for push, expected in (("", []), ("abc12340", ["abc12340"]), ("abc1234", []), ("def5678", ["def5678"]), ("a" * 40, ["a" * 40])):
	release = {"kind": "t", "id": 1, "event": "release", "push": push}
	result = trace(1, events=pushes + [release], procs=[])
	ok([p["hash"] for p in result["pushes"]] == expected, "trace matches the recorded release hash %r" % push, result["pushes"])
code, out = run("t-trace", "1", "--md")
ok(code == 0 and "## Timeline" in out, "--md headings")
code, out = run("t-trace", "99")
ok(code != 0 and "no events" in out, "unknown task refused")
code, out = run("t-trace")
ok(code != 0 and "usage" in out, "usage without a number")
# merge-copies records the changed paths on the tasks of the agent
SRCDIR = os.path.join(T, "target")
os.makedirs(SRCDIR)
open(os.path.join(SRCDIR, "f.txt"), "w").write("one\n")
run("copy", "agent-2", "--source", SRCDIR)
open(os.path.join(STATE, "copies", "agent-2", "repo", "f.txt"), "w").write("two\n")
status = os.path.join(P, "agent-2.md")
open(status, "w").write("STATUS: DONE\n")
run("agent-add", "--from", "me", "agent-2", "work", "--status", status, "--task", "2", "--no-work-dir")
rc, out = run("merge-copies", "agent-2", "--target", SRCDIR, "--no-test")
ok(rc == 0, "merge-copies runs: " + out.strip()[-80:])
code, out = run("t-trace", "2")
ok("f.txt" in out and "agent-2" in out, "merge-copies recorded the changed file on the task")
sys.exit(1 if tkit.failures() else 0)
