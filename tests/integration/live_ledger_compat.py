"""Compare CLI output with reference views and imported, unversioned and legacy ledgers."""
import atexit
import json, os, re, shutil, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import ledger_fixture  # noqa: E402
sys.path.pop(0)

SRC = sys.argv[1]
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit1020-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
VERSION = open(os.path.join(SRC, "VERSION")).read().strip()
TODAY = time.strftime("%Y-%m-%d")


ok = tkit.ok


def project(name, md=False):
	"""Copy the kit into a temp project NAME (markdown task files when MD) and return its path."""
	p = os.path.join(T, name)
	P = os.path.join(p, "proj")
	shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
	os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
	os.makedirs(os.path.join(P, "docs", "agent-status"), exist_ok=True)
	d = os.path.join(p, "docs")
	os.makedirs(d)
	q, t, led = os.path.join(d, "q.md"), os.path.join(d, "t.md"), os.path.join(d, "ledger.jsonl")
	if md:
		open(q, "w").write("# Open questions\n\n## Open\n\n## Answered\n\n")
		open(t, "w").write("# Open tasks\n\n## Open\n\n## Done\n\n")
	env = dict(os.environ, SESSION_MASTER_PROVIDER="claude", CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(p, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
	           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_NOTIFY="1", MASTER_QUESTIONS_FILE=q, MASTER_TASKS_FILE=t,
	           MASTER_LEDGER_FILE=led, PYTHONIOENCODING="utf-8", CLAUDE_TRANSCRIPTS_DIR=os.path.join(p, "transcripts"))
	env.pop("MASTER_NO_PLUGINS", None)
	env.pop("MASTER_MODEL", None)
	return P, env, t, led, os.path.join(p, "state"), q


def run(P, env, *args):
	"""Run master.py ARGS in project P with env; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "master.py")] + list(args),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def events(led, event=None, kind=None):
	"""Return the ledger events, optionally filtered by EVENT and KIND."""
	return [e for e in ledger_fixture.facts(led)
	        if (event is None or e.get("event") == event) and (kind is None or e.get("kind") == kind)]


def block(view, n, letter="T"):
	"""Return the text of the N-th task or question block from VIEW (empty when missing)."""
	m = re.search(r"(?ms)^### %s%d \|.*?(?=^### |^## |\Z)" % (letter, n), view)
	return m.group(0) if m else ""


BASE = [("t-add", "--title", "Build", "--added", "2026-01-03", "Build the thing"),
        ("t-add", "--title", "Test", "--added", "2026-01-04", "Test the thing"),
        ("t-add", "--title", "Docs", "--added", "2026-01-05", "Write the docs"),
        ("t-status", "3", "doing: outline")]

# ---- the same tasks without any 10.2.0 data: reference views
PR, ER, TR, LR, SR, QR = project("ref")
for a in BASE + [("t-done", "2", "tested ok", "--date", "2026-01-07"), ("q-add", "--title", "Plain", "--asked", "2026-01-02", "Is it fine?")]:
	run(PR, ER, *a)
ref, refq = open(TR, newline="").read(), open(QR, newline="").read()
rc, ref_list, _ = run(PR, ER, "t-list", "--all")
rc, ref_stats, _ = run(PR, ER, "ledger-stats")
ok("Tokens" not in ref and "Ledger" not in ref and "Created" not in refq and "tokens" not in ref_list and "tokens" not in ref_stats,
   "no 10.2.0 data: views, t-list, ledger-stats have no new lines")
ev0 = events(LR)
ok(all(re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$", e["ts"]) for e in ev0), "every new event: ts with UTC offset (+HH:MM)")
ok(all(e.get("kit") == VERSION for e in ev0), "every new event: kit version " + VERSION)
adds = [e for e in ev0 if e["event"] == "add"]
ok(adds and all(e.get("batch") for e in adds), "every CLI add has a batch id")

# Test the 20-second cutoff independently of the time taken by the CLI processes.
batch_code = """
import sys
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import master
ledger = master._submod("ledger")
store = ledger.ledger_append.__globals__["store"]	# the module that defines ts_now: ledger_append calls it there
with patch.object(store, "ts_now", return_value="2026-01-01T00:00:00+00:00"):
	ledger.ledger_append([dict(event="add", kind="t", id=1, batch="first", title="Task", added="2026-01-01", source="test")])
	for offset in (20, 21):
		with patch.object(ledger.time, "time", return_value=1767225600 + offset):
			ledger.ledger_append([dict(event="add", kind="q", id=offset, title="Question", text="Ready?")])
"""
batch_file = os.path.join(T, "batch.jsonl")
open(batch_file, "w", encoding="utf-8").close()
subprocess.run([sys.executable, "-I", "-c", batch_code, os.path.join(PR, "session-master-kit")],
               cwd=PR, env=dict(ER, MASTER_LEDGER_FILE=batch_file), check=True, timeout=120)
batch_ids = [e["batch"] for e in events(batch_file)]
ok(batch_ids[:2] == ["first", "first"] and batch_ids[2] != "first", "one session shares a batch through 20 seconds and starts another at 21")

# ---- backward compatibility
P2, E2, T2F, L2, S2, Q2F = project("compat")
for a in BASE + [("q-add", "--title", "Plain", "--asked", "2026-01-02", "Is it fine?")]:
	run(P2, E2, *a)
run(P2, E2, "t-tokens", "1", "100")
run(P2, E2, "t-done", "2", "tested ok", "--date", "2026-01-07")
v2 = open(T2F, newline="").read()
ok(block(v2, 2) == block(ref, 2) and block(v2, 3) == block(ref, 3), "tasks without data: entries byte-identical")
ok(re.sub(r"(?m)^- Tokens: .*\n", "", v2) == ref and open(Q2F, newline="").read() == refq, "whole views = reference plus only the Tokens line")
old_events = events(L2)
with open(L2, "w", encoding="utf-8") as f:
	for e in old_events:
		f.write(json.dumps(e) + "\n")
	f.write(json.dumps({"ts": "2026-01-08T10:00:00", "session": "m", "kind": "t", "id": 3, "event": "status", "text": "doing: more"}) + "\n")
	f.write(json.dumps({"ts": "2026-01-08T10:00:00", "session": "m", "kind": "q", "id": 1, "event": "tokens", "tokens": 5}) + "\n")
tkit.drop_ledger_database(state=S2)	# the rewritten file holds other events than the database: accept it as it is
with open(os.path.join(P2, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as f:
	json.dump({"state_dir": S2, "tooling": {"ledger_file": L2, "questions_file": Q2F, "tasks_file": T2F}}, f)
upgrade = subprocess.run([sys.executable, "-I", os.path.join(SRC, "session-master-kit", "master.py"), "install", P2],
                         cwd=SRC, env=E2, capture_output=True, text=True, timeout=120)
ok(upgrade.returncode == 0 and "Converted" in upgrade.stdout, "automatic upgrade of unversioned ledger lines: " + upgrade.stderr)
rc, out, err = run(P2, E2, "t-list")
ok(rc == 0 and "T3 [doing: more (2026-01-08)]" in out and "tokens" not in out.split("T3 ")[1] and "WARNING" not in err, "old ledger lines (no offset, no kit) load after upgrade")
P3, E3, T3F, L3, S3, Q3F = project("import", md=True)
legacy = ("# Open tasks\n\n## Open\n\n### T1 | Old\n- Added: 2026-01-01\n- Source: user\n- Task: old thing\n  - sub bullet\n- Status: open (2026-01-01)\n\n"
          "### T2 | Other\n- Added: 2026-01-02\n- Source: user\n- Task: other\n- Status: open (2026-01-02)\n\n## Done\n\n")
open(T3F, "w", newline="").write(legacy)
rc, out, err = run(P3, E3, "ledger-import")
ok(rc == 0 and open(T3F, newline="").read() == legacy, "ledger-import: view identical to the old file")
run(P3, E3, "t-tokens", "1", "2500", "--agent", "a1")
v3 = open(T3F, newline="").read()
ok("- Status: open (2026-01-01)\n- Tokens: 3k (1 agent), open since 2026-01-01\n" in v3 and re.sub(r"(?m)^- Tokens: .*\n", "", v3) == legacy,
   "verbatim imported entry: only the Tokens line added (open since the imported date)")
P4, E4, T4F, L4, S4, Q4F = project("legacy", md=True)
run(P4, E4, "t-add", "--title", "L", "legacy task")
rc, out, err = run(P4, E4, "t-tokens", "1", "100")
ok(rc != 0 and "Run the installer" in (out + err) and not os.path.exists(L4), "unconverted project: t-tokens refused")
rc, out, err = run(P4, E4, "t-spend", "1", "--usd", "1")
ok(rc != 0 and "Run the installer" in (out + err) and not os.path.exists(L4), "unconverted project: field commands refused")
rc, out, err = run(P4, E4, "agent-done", "x", "--tokens", "100", "--task", "1")
ok(rc != 0 and "Run the installer" in (out + err) and not os.path.exists(L4), "unconverted project: agent-done cannot write to a missing ledger")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
