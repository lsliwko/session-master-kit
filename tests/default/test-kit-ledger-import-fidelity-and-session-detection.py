#!/usr/bin/env python3
"""Session-master kit 9.10.1 regression tests, any OS (Python 3.8+, stdlib only):
1. ledger-import keeps multi-line entries (extra sub-bullet lines, trailing blank lines) word for word; views after the import and after
   later writes are byte-identical to the source markdown; closed verbatim entries can be reopened.
2. Imported close events do not count as "closed today" in ledger-stats.
3. Session detection: node processes running scripts of an MCP server folder named `.claude-code-*` are not Claude sessions.
Usage: python3 test-kit-ledger-import-fidelity-and-session-detection.py KIT_FOLDER"""
import atexit
import json, os, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit9101-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run

Q_MD = (
	"# Open questions\n\n## Open\n\n"
	"### Q1 | Rocks\n- Asked: 2026-01-01 (last: 2026-01-02)\n- Board: B1\n- Where: 10,20\n- Question: Keep the rocks? (a) keep (b) remove\n"
	"- Status: open\n  - extra sub-bullet line\n  - another one\n\n"
	"### Q2 | Plain\n- Asked: 2026-01-03 (last: 2026-01-03)\n- Board: -\n- Where: -\n- Question: Is it fine?\n- Status: open\n"
	"\n## Answered\n\n"
	"### Q3 | Old\n- Asked: 2026-01-01 (last: 2026-01-01)\n- Board: -\n- Where: -\n- Question: Old one?\n- Status: answered 2026-01-04\n"
	"- Answer: yes\n  - answer detail line\n\n"
	"### Q4 | Old two\n- Asked: 2026-01-01 (last: 2026-01-01)\n- Board: -\n- Where: -\n- Question: Old two?\n- Status: answered 2026-01-05\n- Answer: no\n"
)
T_MD = (
	"# Open tasks\n\n## Open\n\n"
	"### T1 | Build\n- Added: 2026-01-03\n- Source: user\n- Task: Build the thing\n- Status: open (2026-01-03)\n  - note line under the status\n\n"
	"### T2 | Test\n- Added: 2026-01-04\n- Source: user\n- Task: Test the thing\n- Status: open (2026-01-04)\n"
	"\n## Done\n\n"
	"### T3 | Ship\n- Added: 2026-01-01\n- Source: user\n- Task: Ship it\n- Status: done 2026-01-06\n- Result: shipped\n  - result detail line\n\n"
	"### T4 | Ship two\n- Added: 2026-01-01\n- Source: user\n- Task: Ship two\n- Status: done 2026-01-07\n- Result: shipped too\n"
)


ok = tkit.ok


def project(name):
	"""Copy the kit into a temp project NAME and return its path."""
	p = os.path.join(T, name)
	P = os.path.join(p, "proj")
	shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
	os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
	d = os.path.join(p, "docs")
	os.makedirs(d)
	q, t, led = os.path.join(d, "q.md"), os.path.join(d, "t.md"), os.path.join(d, "ledger.jsonl")
	with open(q, "w", newline="") as f:
		f.write(Q_MD)
	with open(t, "w", newline="") as f:
		f.write(T_MD)
	env = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(p, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
	           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=q, MASTER_TASKS_FILE=t, MASTER_LEDGER_FILE=led,
	           PYTHONIOENCODING="utf-8")
	return P, env, q, t, led


def run(P, env, *args):
	"""Run master.py ARGS in project P with env; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "master.py")] + list(args),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def rd(p):
	"""Return the text of the file P, newlines unchanged."""
	with open(p, newline="") as f:
		return f.read()


# ---- 1. verbatim import
P, E, Q, Tk, L = project("import")
rc, out, err = run(P, E, "ledger-import")
ok(rc == 0 and "imported" in out, "ledger-import runs on markdown with multi-line entries")
ok(rd(Q) == Q_MD, "questions view after the import is byte-identical to the source (sub-bullets, trailing blank lines)")
ok(rd(Tk) == T_MD, "tasks view after the import is byte-identical to the source")
ok("differs from the old file" not in err, "no 'differs' warning after the import")
ok("extra sub-bullet line" in rd(Q) and "answer detail line" in rd(Q) and "result detail line" in rd(Tk), "extra lines of open and closed entries are kept")
evs = [json.loads(l) for l in open(L, encoding="utf-8") if l.strip()]
raw_ids = [(e["kind"], e["id"]) for e in evs if e.get("raw")]
ok(sorted(raw_ids) == [("q", 1), ("t", 1), ("t", 3)],
   "only entries that events cannot rebuild carry the verbatim text: %s" % raw_ids)
ok(any(e["kind"] == "q" and e["id"] == 3 and e.get("text") == "yes\n- answer detail line" for e in evs),
   "the answer event preserves the continuation line")
rc, out, err = run(P, E, "q-asked", "1")
ok(rc == 0 and "- Asked: 2026-01-01 (last: " in rd(Q) and "  - extra sub-bullet line" in rd(Q), "a later write on a verbatim open entry keeps its extra lines")
rc, out, err = run(P, E, "q-add", "--title", "New", "Next?")
ok(rc == 0 and "added Q5" in out and "  - answer detail line" in rd(Q), "a later q-add keeps the other entries unchanged")
rc, out, err = run(P, E, "q-reopen", "3")
ok(rc == 0 and "Q3 [" in run(P, E, "q-list")[1], "a verbatim closed question can be reopened")
ok("- Status: open\n" in rd(Q).split("### Q3 |")[1].split("###")[0] and "Answer: yes" not in rd(Q).split("### Q3 |")[1].split("###")[0],
   "reopened verbatim entry: status open, answer line dropped")
rc, out, err = run(P, E, "t-reopen", "3")
ok(rc == 0 and "T3 [" in run(P, E, "t-list")[1], "a verbatim closed task can be reopened")
rc, out, err = run(P, E, "t-done", "1", "done now", "--date", "2026-01-09")
ok(rc == 0 and "Result: done now" in rd(Tk), "a verbatim open task can be closed with t-done")
rc, out, err = run(P, E, "ledger-import")
ok("nothing imported" in out, "second import is a no-op")

# ---- 2. imported closes are not "closed today"
rc, out, err = run(P, E, "ledger-stats")
ok(rc == 0 and "questions:" in out and "0 closed today" in out.split("\n")[0], "ledger-stats: imported answers are not counted as closed today (questions)")
ok(rc == 0 and "1 closed today" in out.split("\n")[1], "ledger-stats: only the real t-done counts as closed today (tasks)")

# ---- 3. session detection
code = ("import importlib.util,sys\n"
        "sp=importlib.util.spec_from_file_location('m',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)\n"
        "print(','.join('1' if m.is_claude_cmd(c) else '0' for c in sys.argv[2:]))\n")
cmds = ["node /Users/u/.claude-code-gui/mcp/server.mjs",
        "node /home/u/.claude-code-desktop/mcp/index.js --stdio",
        "node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js",
        "node /opt/claude-code/cli.js",
        "node /home/u/.local/share/claude/versions/1.0/cli.js",
        "claude --resume",
        "node /srv/app/server.js"]
r = subprocess.run([sys.executable, "-I", "-c", code, os.path.join(P, "session-master-kit", "master.py")] + cmds,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=E, cwd=P, timeout=60)
got = r.stdout.decode().strip().split(",")
ok(got[:2] == ["0", "0"], "is_claude_cmd: MCP server scripts under a `.claude-code-*` folder are not sessions")
ok(got[2:] == ["1", "1", "1", "1", "0"], "is_claude_cmd: node running the claude-code package, a claude folder, and the claude executable still match")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
