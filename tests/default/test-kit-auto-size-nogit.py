#!/usr/bin/env python3
"""`t-done --auto-size` without git: the PreToolUse hook writes {ts, file, plus, minus} records to <state>/write-log.jsonl (Edit, Write,
MultiEdit, apply_patch), the log is cut to its newest half past 1 MB, and `--auto-size` sums the records since the task started.
Usage: python3 -I test-kit-auto-size-nogit.py [KIT_ROOT]"""
import atexit
import shutil
import json, os, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitautosize-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ, STATE = os.path.join(TMP, "proj"), os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
os.makedirs(STATE)
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))}
ENV["PATH"] = "/nonexistent"	# no git (or any tool) on PATH: the auto-size path must not need it
ENV.update(CLAUDE_SESSION_PID=str(os.getpid()), CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
           MASTER_LEDGER_FILE=os.path.join(PROJ, "l.jsonl"), MASTER_TASKS_FILE=os.path.join(PROJ, "t.md"))
MASTER = tkit.kit_path("master", folder=tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), str(ROOT / "session-master-kit")))	# a copy: the kit takes its own checkout for the project, which would be written
LOG = os.path.join(STATE, "write-log.jsonl")


ok = tkit.ok


def run(*args, inp=None):
	"""Run master.py with ARGS in the isolated project; return (exit code, output)."""
	p = subprocess.run([sys.executable, "-I", MASTER] + list(args), env=ENV, cwd=PROJ, input=inp, capture_output=True, text=True, timeout=300)
	return p.returncode, p.stdout + p.stderr


def hook(tool, **inp):
	"""Feed one PreToolUse payload to `master.py hook`."""
	return run("hook", inp=json.dumps({"tool_name": tool, "tool_input": inp}))[0]


def records():
	"""Parsed lines of the write log (empty when it does not exist)."""
	if not os.path.isfile(LOG):
		return []
	with open(LOG, encoding="utf-8") as f:
		return [json.loads(l) for l in f if l.strip()]


def sizes():
	"""Size events of the ledger."""
	return [e for e in lf.facts(ENV["MASTER_LEDGER_FILE"]) if e["event"] == "size"]


a, b, c = (os.path.join(PROJ, n) for n in ("a.txt", "b.txt", "c.txt"))
with open(b, "w", encoding="utf-8") as f:
	f.write("x\ny\nz\n")
ok(run("t-add", "--title", "Size", "measure the size")[0] == 0, "task added")
ok(hook("Edit", file_path=a, old_string="one\n", new_string="1\n2\n3\n") == 0, "Edit hook allows")
ok(hook("Write", file_path=b, content="p\nq\n") == 0, "Write hook allows")
ok(hook("MultiEdit", file_path=c, edits=[{"old_string": "a\nb\n", "new_string": "c\n"}, {"old_string": "d\n", "new_string": "e\nf\n"}]) == 0, "MultiEdit hook allows")
patch = "*** Begin Patch\n*** Update File: a.txt\n@@\n-old\n+new1\n+new2\n*** Add File: d.txt\n+hello\n*** End Patch"
ok(hook("Edit", file_path=os.path.join(PROJ, "d.txt"), command=patch) == 0, "apply_patch-style hook allows")
r = records()
ok(len(r) == 4, "4 records written (%d)" % len(r))
ok([(x["plus"], x["minus"]) for x in r] == [(3, 1), (2, 3), (3, 3), (1, 0)], "line counts per tool: %s" % [(x["plus"], x["minus"]) for x in r])
ok(run("t-done", "1", "measured", "--auto-size")[0] == 0, "t-done --auto-size runs without git on PATH")
s = sizes()
ok(len(s) == 1 and (s[0]["files"], s[0]["plus"], s[0]["minus"]) == (4, 9, 7), "size event sums the records: %s" % s)
os.remove(LOG)
ok(run("t-add", "--title", "None", "no writes")[0] == 0 and run("t-done", "2", "nothing", "--auto-size")[0] == 0, "t-done --auto-size without records runs")
ok(len(sizes()) == 1, "no records -> no second size event")
ok(hook("apply_patch", command=patch) == 0, "apply_patch tool name (no file_path) allows")
r = records()
ok(len(r) == 1 and r[0]["file"] == "a.txt" and (r[0]["plus"], r[0]["minus"]) == (2, 1), "apply_patch tool recorded from the patch header: %s" % r)
os.remove(LOG)
with open(LOG, "w", encoding="utf-8") as f:
	for i in range(22000):
		f.write(json.dumps({"ts": 1.0, "file": "f%d" % i, "plus": 1, "minus": 0}) + "\n")
before = os.path.getsize(LOG)
hook("Edit", file_path=a, old_string="", new_string="last\n")
after = os.path.getsize(LOG)
rr = records()
ok(before > 1000000 and after < before * 0.6 and rr[-1]["file"] == a, "log over 1 MB is cut to its newest half (%d -> %d bytes, newest kept)" % (before, after))
print("auto-size-nogit: %s" % ("PASS" if not tkit.failures() else "FAIL %d" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)
