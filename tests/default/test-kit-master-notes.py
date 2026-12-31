#!/usr/bin/env python3
"""Cross-provider question-request and master-improvement plugin integration tests."""
import atexit
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
KIT = SRC / "session-master-kit" if (Path(tkit.kit_path("master", root=SRC))).is_file() else SRC
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "plugins" / "master_notes.py"
TMP = Path(tempfile.mkdtemp(prefix="kit-master-notes-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJECT = TMP / "project"
STATE = TMP / "state"
MASTER_NAME = "codex-master-notes-test"
fails = 0


def check(condition, label, out="", err=""):
	"""Print a PASS or FAIL line for CONDITION and show OUT and ERR on failure."""
	global fails
	print(("PASS " if condition else "FAIL ") + label)
	if not condition:
		fails += 1
		if out:
			print("  stdout: " + out.strip().replace("\n", " | ")[:600])
		if err:
			print("  stderr: " + err.strip().replace("\n", " | ")[:600])


def run(*args, env=None, data=None):
	"""Run master.py ARGS in the project; return (exit code, stdout, stderr)."""
	p = subprocess.run([sys.executable, "-I", str(PROJECT / "session-master-kit" / "master.py"), *args],
	                   cwd=PROJECT, env=env or ENV, input=data, text=True, capture_output=True, timeout=225)
	return p.returncode, p.stdout, p.stderr


shutil.copytree(KIT, PROJECT / "session-master-kit", ignore=shutil.ignore_patterns(".git", ".state", "__pycache__", "*.pyc"))
(PROJECT / "docs").mkdir(parents=True, exist_ok=True)
plugin_dir = PROJECT / "session-master-kit" / "plugins"
plugin_dir.mkdir(exist_ok=True)
shutil.copy2(EXAMPLE, plugin_dir / "master_notes.py")
STATE.mkdir()
(STATE / "master.json").write_text(json.dumps({"name": MASTER_NAME, "pid": os.getpid(), "fence_token": 37}), encoding="utf-8")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=str(PROJECT), CLAUDE_MASTER_DIR=str(STATE),
           SESSION_MASTER_PID=str(os.getpid()), CLAUDE_SESSION_PID=str(os.getpid()), SESSION_MASTER_PROVIDER="gpt", MASTER_MODEL="gpt-test-model",
           MASTER_QUESTIONS_FILE=str(PROJECT / "docs" / "open-questions.md"),
           MASTER_TASKS_FILE=str(PROJECT / "docs" / "open-tasks.md"),
           MASTER_LEDGER_FILE=str(PROJECT / "docs" / "ledger.jsonl"),
           MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1", PYTHONIOENCODING="utf-8")
NOTES = PROJECT / "docs" / "master-improvement-ledger.jsonl"

rc, out, err = run("plugins", "--check")
check(rc == 0 and "plugins --check: OK" in out and "master_notes" in out, "plugin loads cleanly", out, err)

rc, out, err = run("improvements", "add", "--kind", "bug", "--priority", "high", "--provider", "codex",
                   "--master", MASTER_NAME, "--title", "Codex session detection", "--details",
                   "The Codex host PID is absent and process lookup is denied, so handover-start cannot claim master.",
                   "--observation", "handover-start reports that it cannot find this session's agent process",
                   "--expected", "The host exposes a stable session identity to the kit",
                   "--impact", "A Codex session cannot reliably claim a stalled master in this environment",
                   "--evidence", "SESSION_MASTER_PID is unset and ps returns operation not permitted",
                   "--recommendation", "Add a tested Codex identity path without using a short-lived CLI PID")
check(rc == 0 and "recorded MI-0001" in out, "detailed improvement note is recorded", out, err)
first_rows = [json.loads(line) for line in NOTES.read_text(encoding="utf-8").splitlines()] if NOTES.exists() else []
first = first_rows[0] if first_rows else {}
check(first.get("provider") == "gpt" and first.get("provider_label") == "OpenAI Codex"
      and first.get("master") == MASTER_NAME and first.get("fence_token") == 37
      and first.get("model") == "gpt-test-model" and "expected" in first and "evidence" in first,
      "note stores provider, master, model, fence and detailed evidence")

rc, out, err = run("improvements", "block", "MI-0001", "--reason", "Needs a Codex host integration test",
                   "--provider", "codex", "--master", MASTER_NAME)
check(rc == 0 and "MI-0001 blocked" in out, "master can record a blocker", out, err)
rc, out, err = run("improvements", "add", "--kind", "improvement", "--provider", "codex", "--master", MASTER_NAME,
                   "--title", "Queue ordering", "--details", "An actionable item must remain visible after an older note is blocked.")
check(rc == 0 and "recorded MI-0002" in out, "second note receives the next ledger ID", out, err)
rc, out, err = run("improvements", "next")
check(rc == 0 and "MI-0002" in out and "MI-0001" not in out,
      "next skips blocked notes and returns the oldest actionable item", out, err)
rc, out, err = run("improvements", "start", "MI-0002", "--provider", "codex", "--master", MASTER_NAME)
check(rc == 0 and "MI-0002 doing" in out, "master can start a note", out, err)
rc, out, err = run("improvements", "done", "MI-0002", "--provider", "codex", "--master", MASTER_NAME,
                   "--result", "Queue ordering is covered by the integration test.")
check(rc == 0 and "MI-0002 done" in out, "master can close a note with a result", out, err)
rc, out, err = run("improvements", "next")
check(rc == 0 and "no actionable master improvement notes" in out and "1 blocked" in out,
      "idle queue reports blocked notes without looping on them", out, err)
rc, out, err = run("improvements", "task", "MI-0001", "--provider", "codex", "--master", MASTER_NAME)
check(rc == 0 and "created T1 and linked it to MI-0001" in out, "larger notes can be turned into numbered tasks", out, err)

rc, out, err = run("improvements", "add", "--kind", "workflow", "--provider", "codex", "--master", MASTER_NAME,
                   "--title", "Prompt queue reminder", "--details", "The master prompt should surface actionable notes when the queue is non-empty.")
check(rc == 0 and "recorded MI-0003" in out, "pending note is available to the master prompt hook", out, err)
hook_input = json.dumps({"prompt": "continue the current work"})
rc, out, err = run("prompt-hook", data=hook_input)
check(rc == 0 and "MASTER QUEUE" in out and "MI-0003" in out,
      "master prompt hook reminds the idle master about the next note", out, err)

procs = []
for n in range(4):
	procs.append(subprocess.Popen([sys.executable, "-I", str(PROJECT / "session-master-kit" / "master.py"),
	                              "improvements", "add", "--kind", "improvement", "--provider", "codex",
	                              "--master", MASTER_NAME, "--title", "Concurrent %d" % n,
	                              "--details", "Concurrent append validates cross-process ID allocation."],
	                             cwd=PROJECT, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
results = [p.communicate(timeout=225) for p in procs]
all_rows = [json.loads(line) for line in NOTES.read_text(encoding="utf-8").splitlines()]
add_ids = [row["note_id"] for row in all_rows if row.get("event") == "add"]
check(all(p.returncode == 0 for p in procs) and len(add_ids) == len(set(add_ids)) and len(add_ids) == 7,
      "concurrent writers allocate unique append-only note IDs",
      " | ".join(x[0].strip() for x in results), " | ".join(x[1].strip() for x in results))

rc, out, err = run("q-request", "--title", "Sub-agent decision", "--text", "Which behavior should be selected?",
                   "--provider", "gemini", "--from", "gemini-agent-7", "--model", "flash",
                   "--option", "Keep current", "--option", "Enable new path", "--default", "a")
check(rc == 0 and "QREQ-0001" in out, "sub-agent can durably request a numbered question", out, err)
rc, out, err = run("q-requests")
check(rc == 0 and "gemini/gemini-agent-7" in out and "Which behavior should be selected?" in out,
      "master can inspect request details and requester identity", out, err)
rc, out, err = run("q-promote", "QREQ-0001", "--provider", "codex", "--master", MASTER_NAME)
qnum = out.split("promoted QREQ-0001 to Q", 1)[1].split()[0] if "promoted QREQ-0001 to Q" in out else ""
check(rc == 0 and qnum.isdigit(), "master promotes a request to the protected numbered question ledger", out, err)
qfile = PROJECT / "docs" / "open-questions.md"
qtext = qfile.read_text(encoding="utf-8") if qfile.exists() else ""
check("Which behavior should be selected?" in qtext and "(a) Keep current" in qtext and "(b) Enable new path" in qtext,
      "promoted question preserves its options")
rc, out, err = run("q-requests")
check(rc == 0 and "no pending question requests" in out, "promoted request leaves the pending queue", out, err)

rc, out, err = run("q-request", "--title", "Dismissable", "--text", "Is this duplicate?",
                   "--provider", "cline", "--from", "cline-agent")
check(rc == 0 and "QREQ-0002" in out, "second question request can be submitted", out, err)
rc, out, err = run("q-dismiss", "QREQ-0002", "--reason", "Already answered in the handover",
                   "--provider", "codex", "--master", MASTER_NAME)
check(rc == 0 and "dismissed QREQ-0002" in out, "master can dismiss a request with an audit reason", out, err)

rc, out, err = run("q-request", "--title", "Non-master check", "--text", "Should this be asked?",
                   "--provider", "cline", "--from", "cline-agent")
check(rc == 0 and "QREQ-0003" in out, "request remains available for permission test", out, err)


def refused(label, *args, env=None):
	"""Verify the redacted command error and every protected file after a refusal."""
	files = (NOTES, STATE / "plugins" / "master_notes" / "question-requests.jsonl", qfile)
	before = [path.read_bytes() for path in files]
	rc, out, err = run(*args, env=env)
	expected = "plugin master_notes: command %s failed: ValueError" % args[0]
	check(rc != 0 and not out.strip() and err.strip() == expected and [path.read_bytes() for path in files] == before, label, out, err)


other = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
try:
	other_env = dict(ENV, SESSION_MASTER_PID=str(other.pid), SESSION_MASTER_PROVIDER="cline")
	refused("a different session PID cannot add a master improvement note",
	        "improvements", "add", "--kind", "bug", "--provider", "cline", "--master", "cline-agent",
	        "--title", "Should be refused", "--details", "A non-master must not write the master ledger.", env=other_env)
	check([json.loads(line) for line in NOTES.read_text(encoding="utf-8").splitlines()] == all_rows, "all seven original notes are intact")
	refused("a different session PID cannot promote a question request",
	        "q-promote", "QREQ-0003", "--provider", "cline", "--master", "cline-agent", env=other_env)
finally:
	other.terminate()
	other.wait(timeout=25)

rc, out, err = run("q-requests", "--all")
check(rc == 0 and "QREQ-0001 [promoted]" in out and "QREQ-0002 [dismissed]" in out
      and "QREQ-0003 [pending]" in out, "question request history keeps promotion, dismissal and pending states", out, err)

before = NOTES.read_bytes()
rc, out, err = run("improvements", "comment", "MI-0003", "--text", "stale", env=dict(ENV, SESSION_MASTER_FENCE_TOKEN="36"))
check(rc != 0 and NOTES.read_bytes() == before, "stale master cannot comment", out, err)
rc, out, err = run("improvements", "comment", "MI-0003", "--text", "  ")
check(rc != 0 and NOTES.read_bytes() == before, "empty comments are rejected", out, err)
for text in ("First instruction", "Second <instruction>"):
	rc, out, err = run("improvements", "comment", "MI-0003", "--text", text)
	check(rc == 0, "master appends a comment", out, err)
rc, out, err = run("improvements", "list", "--json")
item = next(x for x in json.loads(out) if x["note_id"] == "MI-0003")
check(item["status"] == "open" and len(item["comments"]) == 2 and item["comments"][1]["actor_fence_token"] == 37,
      "comment replay preserves status, order and fence")
rc, out, err = run("improvements", "queue")
check(rc == 0 and out.count("created T") == 5, "queue creates one task per actionable note", out, err)
rc, out, err = run("improvements", "queue")
check(rc == 0 and not out.strip(), "repeated idle sweep creates no duplicate tasks", out, err)
tasks = (PROJECT / "docs" / "open-tasks.md").read_text(encoding="utf-8")
check("First instruction" in tasks and "Second <instruction>" in tasks, "linked task contains both comments")
# The notes follow the folder table once the file was moved there, and stay protected in the new place.
MOVED = PROJECT / "docs" / "tasks" / NOTES.name
CONFIG_FILE = PROJECT / "session-master-kit" / "session-master-config.json"
config = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
CONFIG_FILE.write_text(json.dumps(dict(config, folders={"tasks": "docs/tasks"})), encoding="utf-8")
rc, out, err = run("improvements", "comment", "MI-0003", "--text", "before the move")
check(rc == 0 and NOTES.exists() and not MOVED.exists(), "notes stay in one file until they are moved", out, err)
MOVED.parent.mkdir()
NOTES.rename(MOVED)
rc, out, err = run("improvements", "comment", "MI-0003", "--text", "after the move")
check(rc == 0 and b"after the move" in MOVED.read_bytes() and not NOTES.exists(), "notes are kept in the folder of the table", out, err)
NOTES = MOVED
lock = (STATE / "master.json").read_text(encoding="utf-8")
with subprocess.Popen([sys.executable, "-I", "-c", "input()"], stdin=subprocess.PIPE) as other:	# another live session is the master
	(STATE / "master.json").write_text(json.dumps(dict(json.loads(lock), pid=other.pid)), encoding="utf-8")
	rc, out, err = run("hook", data=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(MOVED), "content": ""}, "cwd": str(PROJECT), "session_id": "s"}))
	other.communicate(b"\n")
(STATE / "master.json").write_text(lock, encoding="utf-8")
check(rc == 2 and MOVED.name in err, "the moved notes are protected", out, err)
# Explicit labels do not authorize actions with no established owner.
(STATE / "master.json").rename(STATE / "saved-master.json")
for command in [("improvements", "comment", "MI-0003", "--text", "unowned"),
                ("q-promote", "QREQ-0003"), ("q-dismiss", "QREQ-0003", "--reason", "unowned")]:
	refused("unverified labels cannot authorize " + command[0], *command, "--master", MASTER_NAME, "--provider", "codex")

print("SUMMARY fails=%d temp=%s" % (fails, TMP))
sys.exit(1 if fails else 0)
