#!/usr/bin/env python3
"""t-trace answers and merge batches (any OS, Python 3.12+, stdlib only): a question linked later with t-link shows its deciding answer and
handling receipt once (also with a second answer and after an archive replay); merge-copies records one check event per attempt with
scope, outcome and batch id on every task of the batch, and the trace never blames one job for a failed batch.
Usage: python3 test-kit-trace-batches.py KIT_PROJECT_ROOT"""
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
T = tempfile.mkdtemp(prefix="kittracebatch-")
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
	                   env=ENV, cwd=P, timeout=600)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def ledger(*events):
	"""Append one revision per command."""
	lf.append(LEDGER, *events)


trace = tkit.load("task_trace", folder=KIT).trace
for ts in ("2026-01-01T12:00:00", ""):
	failed = dict(kind="t", id=1, event="check", scope="default", outcome="failed", batch="a", ts=ts)
	passed = dict(failed, batch="b", outcome="passed")
	targeted = dict(passed, scope="targeted")
	for first, second, expected in ((passed, failed, "no rerun recorded"), (failed, passed, None),
	                                (targeted, failed, "no rerun recorded"), (failed, targeted, "only targeted checks rerun")):
		notes = trace(1, events=[first, second], procs=[])["batch_notes"]
		ok(not notes if expected is None else len(notes) == 1 and expected in notes[0],
		   "%s pass %s failure with timestamp %r" % (second["scope"] if first is failed else first["scope"],
		                                           "after" if first is failed else "before", ts), notes)


run("ledger-import")
run("t-add", "--title", "Linked later", "Wait for a decision")
run("q-add", "--title", "Which colour?", "Red or blue?")	# not tied to the task at creation
run("t-link", "1", "--q", "1")
code, out = run("t-trace", "1", "--json")
j = json.loads(out)
ok([q["id"] for q in j["questions"]] == [1], "question linked later with t-link is part of the trace")
ledger({"kind": "q", "id": 1, "event": "answer", "text": "red", "answer_id": "a1", "answer_title": "Which colour?", "answer_tasks": [1], "ts": "2999-02-01T10:00:00Z"},
       {"kind": "q", "id": 1, "event": "reopen", "text": "Confirm?", "ts": "2999-02-01T10:30:00Z"},
       {"kind": "q", "id": 1, "event": "answer", "text": "blue", "answer_id": "a2", "answer_title": "Which colour?", "answer_tasks": [1], "ts": "2999-02-01T11:00:00Z"},
       {"kind": "q", "id": 1, "event": "handled", "answer_id": "a2", "by": "master-x", "ts": "2999-02-01T12:00:00Z"})
code, out = run("t-trace", "1")
ok("blue" in out and ": red" not in out, "only the deciding (last) answer is shown")
ok(out.count("handled by master-x") == 2, "handling receipt shown once in the timeline and once in the question list")
ok(out.count("(deciding)") == 1, "deciding answer appears once in the timeline")
j = json.loads(run("t-trace", "1", "--json")[1])
ok(j["questions"][0]["handled_by"] == "master-x", "--json holds the receipt")
# a receipt for the first answer is not the receipt of the deciding one
ledger({"kind": "q", "id": 1, "event": "handled", "answer_id": "a1", "by": "stale-session", "ts": "2999-02-01T13:00:00Z"})
code, out = run("t-trace", "1")
ok("stale-session" not in out, "a receipt of an older answer is ignored")
# archive and replay: the same events in an archive file and in the live ledger
arch = os.path.join(D, "archive")
os.makedirs(arch)
shutil.copy(LEDGER, os.path.join(arch, "ledger-2999-02.jsonl"))
code, out = run("t-trace", "1")
ok(out.count("(deciding)") == 1 and out.count("handled by master-x") == 2, "archive replayed into the live ledger shows each row once")
ok("task link" in out and out.count("task link") == 1, "the link event is listed once")

# merge batches
TARGET = os.path.join(T, "target")
os.makedirs(os.path.join(TARGET, "tests"))
open(os.path.join(TARGET, "f.txt"), "w").write("one\n")
open(os.path.join(TARGET, "g.txt"), "w").write("one\n")
open(os.path.join(TARGET, "tests", "test-kit.sh"), "w").write("echo 1 PASS 1 FAIL\nexit 1\n")
run("t-add", "--title", "Batch one", "First")
run("t-add", "--title", "Batch two", "Second")
for name, task, fname in (("agent-a", "2", "f.txt"), ("agent-b", "3", "g.txt")):
	run("copy", name, "--source", TARGET)
	open(os.path.join(STATE, "copies", name, "repo", fname), "w").write("two\n")
	status = os.path.join(P, name + ".md")
	open(status, "w").write("STATUS: DONE\n")
	run("agent-add", "--from", "me", name, "work", "--status", status, "--task", task, "--no-work-dir")
if shutil.which("bash"):
	rc, out = run("merge-copies", "agent-a", "agent-b", "--target", TARGET)
	ok(rc != 0 and "STOPPED" in out, "default pack fails: " + out.strip()[-80:])
	j2, j3 = (json.loads(run("t-trace", n, "--json")[1]) for n in ("2", "3"))
	c2, c3 = j2["checks"], j3["checks"]
	ok(len(c2) == 1 and len(c3) == 1 and c2[0]["batch"] == c3[0]["batch"], "one check event per task, same batch id")
	ok(c2[0]["scope"] == "default" and c2[0]["outcome"] == "failed" and sorted(c2[0]["jobs"]) == ["agent-a", "agent-b"],
	   "scope, outcome and every job of the batch recorded")
	code, out = run("t-trace", "2")
	ok("failed" in out and "not blamed on one job" in out and "agent-a, agent-b" in out, "failed batch is shared, no single job blamed")
	ok("only targeted checks rerun" not in out, "no rerun recorded yet")
	ledger({"kind": "t", "id": 2, "event": "check", "batch": "later-1", "scope": "targeted", "outcome": "passed", "jobs": ["agent-a"],
	        "ts": "2999-03-01T00:00:00Z"})
	code, out = run("t-trace", "2")
	ok("batch %s failed, only targeted checks rerun" % c2[0]["batch"] in out, "batch failed, only targeted checks rerun")
else:
	print("SKIP default pack batch (no bash)")
# a targeted run through --test records scope targeted and passed
run("t-add", "--title", "Batch three", "Third")
run("copy", "agent-c", "--source", TARGET)
open(os.path.join(STATE, "copies", "agent-c", "repo", "h.txt"), "w").write("new\n")
status = os.path.join(P, "agent-c.md")
open(status, "w").write("STATUS: DONE\n")
run("agent-add", "--from", "me", "agent-c", "work", "--status", status, "--task", "4", "--no-work-dir")
registry = os.path.join(STATE, "procs.json")
with open(registry, encoding="utf-8") as f:
	entries = json.load(f)
next(e for e in entries if e.get("agent") == "agent-c")["tasks"] = ["t4", "T4"]
with open(registry, "w", encoding="utf-8") as f:
	json.dump(entries, f)
rc, out = run("merge-copies", "agent-c", "--target", TARGET, "--test", sys.executable + " -c pass")
recorded = [e["event"] for e in lf.facts(LEDGER) if e["kind"] == "t" and e["id"] == 4]
ok(recorded.count("check") == recorded.count("merge") == 1, "prefixed task links record both events once", recorded)
archive = os.path.join(STATE, "archive")
os.makedirs(archive, exist_ok=True)
with open(os.path.join(archive, "procs-2026-01.jsonl"), "w", encoding="utf-8") as f:
	for i, task in enumerate((4, "4", "T4", "t4", "T5", "bad")):
		f.write(json.dumps(dict(kind="agent", agent="archived-%d" % i, tasks=[task])) + "\n")
j4 = json.loads(run("t-trace", "4", "--json")[1])
ok(sorted(row["agent"] for row in j4["agents"]) == ["agent-c", "archived-0", "archived-1", "archived-2", "archived-3"],
   "trace matches numeric and prefixed task IDs in both registries", j4["agents"])
ok(rc == 0 and j4["checks"] and j4["checks"][0]["scope"] == "targeted" and j4["checks"][0]["outcome"] == "passed", "targeted pass recorded: " + out.strip()[-80:])
ok(not j4["missing"] or "no checks recorded" not in j4["missing"], "checks no longer reported missing")
sys.exit(1 if tkit.failures() else 0)
