#!/usr/bin/env python3
"""Session-master kit 9.8.0 tests, any OS (Python 3.12+, stdlib only): feedback-ledger.py (scan, verify pass/fail, waive-before, Stop hook
block-once then summary, stop_hook_active), short usage errors of master.py, context_cap switched off in the config, model haiku in the token ledger.
Usage: python3 test-kit-feedback.py KIT_FOLDER_OR_ZIP"""
import atexit
import json, os, shutil, subprocess, sys, tempfile, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit98-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
if os.path.isdir(SRC):
	shutil.copytree(SRC, P, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
else:
	zipfile.ZipFile(SRC).extractall(P)
ENV = dict(os.environ, SESSION_MASTER_PROVIDER="claude", CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"),
           MASTER_TASKS_FILE=os.path.join(T, "t.md"), PYTHONIOENCODING="utf-8")
ENV.pop("FEEDBACK_DIR", None)
M = os.path.join(P, "session-master-kit", "master.py")
FL = os.path.join(P, "session-master-kit", "feedback-ledger.py")
FB = os.path.join(P, ".claude", "feedback")
os.makedirs(FB)


ok = tkit.ok


def run(script, *args, stdin=None):
	"""Run SCRIPT with ARGS; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", script] + list(args), input=(stdin or "").encode(), stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def item(name, target, saved, issues=0, questions=0):
	"""Write a feedback item NAME with the given target, saved tokens, issues and questions."""
	json.dump({"target": target, "saved": saved, "issues": ["i"] * issues, "questions": ["q"] * questions}, open(os.path.join(FB, name), "w"))


# fake check: exit 1 and `FAIL <file>` lines for every item file whose name contains "bad"; exit 0 otherwise
check = os.path.join(P, "tools", "check.py")
os.makedirs(os.path.dirname(check), exist_ok=True)
open(check, "w").write("import sys, os\nbad = [os.path.basename(f) for f in sys.argv[2:] if 'bad' in f]\n"
                       "[print('FAIL', b, 'broken') for b in bad]\nsys.exit(1 if bad else 0)\n")
json.dump({"context_cap": False, "feedback_ledger": {"verify": '"%s" tools/check.py {target} {files}' % sys.executable.replace("\\", "/")}},
          open(os.path.join(P, ".claude", "session-master-config.json"), "w"))

item("a-1.json", "A", "2026-01-01 10:00", issues=2)
item("a-bad-2.json", "A", "2026-01-02 10:00", issues=1)
item("b-1.json", "B", "2026-01-03 10:00", questions=1)
item("c-1.json", "C", "2026-01-04 10:00")
rc, out, err = run(FL, "scan")
ok(rc == 0 and out.count("NEW") == 4, "scan adds 4 items")
led = json.load(open(os.path.join(FB, "ledger.json")))
ok([led[k]["status"] for k in ("a-1.json", "a-bad-2.json", "b-1.json", "c-1.json")] == ["OPEN", "OPEN", "QUESTION", "EMPTY"],
   "statuses OPEN OPEN QUESTION EMPTY")
ok(not os.path.exists(os.path.join(FB, "ledger.json.tmp")), "atomic save leaves no temp file")
rc, out, err = run(FL, "verify", "A")
led = json.load(open(os.path.join(FB, "ledger.json")))
ok(rc == 1 and led["a-bad-2.json"]["status"] == "FAIL" and led["a-1.json"]["status"] == "PASS", "verify: per-file FAIL line fails only that item")
os.remove(os.path.join(FB, "a-bad-2.json"))
led.pop("a-bad-2.json")
json.dump(led, open(os.path.join(FB, "ledger.json"), "w"))
rc, out, err = run(FL, "verify", "A")
ok(rc == 0 and "PASS" in out, "verify passes when the check exits 0")
rc, out, err = run(FL, "open")
ok(rc == 1 and "b-1.json" in out, "open lists the QUESTION item, exit 1")
rc, out, err = run(FL, "waive-before", "2026-01-03 12:00", "superseded")
ok(rc == 0 and "waived 1" in out, "waive-before waives unresolved items saved before the time (the PASS item is kept)")
item("d-1.json", "D", "2026-01-05 10:00", issues=1)
rc, out, err = run(FL, "stop-hook", stdin="{}")
j = json.loads(out)
ok(j.get("decision") == "block" and "d-1.json" in j["reason"], "Stop hook blocks once for a new unassigned item")
rc, out, err = run(FL, "stop-hook", stdin="{}")
ok("decision" not in out and "systemMessage" in out and "D" in json.loads(out)["systemMessage"], "second Stop: one-line systemMessage with the target without a job")
item("e-1.json", "E", "2026-01-06 10:00", issues=1)
rc, out, err = run(FL, "stop-hook", stdin='{"stop_hook_active": true}')
ok("decision" not in out and "systemMessage" in out, "stop_hook_active: never blocks")
rc, out, err = run(FL, "stop-hook", stdin="garbage")
ok(rc == 0, "Stop hook fails open on bad input")
rc, out, err = run(FL, "assign", "D", "job-d")
rc, out, err = run(FL, "report")
ok("D: 1 item(s) OPEN; job job-d" in out, "assign shows in report")
rc, out, err = run(FL, "installed", "D", "job-d")
rc, out, err = run(FL, "ack", "b-1", "answered")
ok(rc == 0 and "PASS" in out, "installed/ack resolve items")
# ---- short usage errors
rc, out, err = run(M, "agent-add")
ok(rc == 2 and err.startswith("usage: master.py agent-add") and err.count("\n") <= 2 and "Usage" not in out and not out, "agent-add without arguments: one usage line, exit 2")
rc, out, err = run(M, "agent-add", "--from", "me", "job-x", "what")
ok(rc == 2 and "--status FILE" in err, "agent-add without --status names what is missing")
rc, out, err = run(M, "post", "--from", "me")
ok(rc == 2 and "TEXT" in err, "post without text: usage, exit 2")
rc, out, err = run(M, "claim")
ok(rc == 2 and "NAME" in err, "claim without a name: usage, exit 2")
# ---- context cap switched off on purpose
rc, out, err = run(M, "claim", "tester")
ok("CONTEXT CAP hook NOT installed" not in out + err, 'claim silent about the cap hook with "context_cap": false')
json.dump({}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
rc, out, err = run(M, "claim", "tester")
ok("CONTEXT CAP hook NOT installed" in out + err, "claim warns again when the config does not switch the cap off")
# ---- haiku in the token ledger
run(M, "agent-add", "--from", "me", "hk", "sweep", "--status", "docs/agent-status/hk.md")
rc, out, err = run(M, "agent-done", "hk", "--tokens", "1234", "--model", "haiku", "--kind", "sweep")
rc, out, err = run(M, "tokens")
ok("haiku" in out and "1,234" in out, "token ledger accepts model haiku")
shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
