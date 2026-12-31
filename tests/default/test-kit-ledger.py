#!/usr/bin/env python3
"""Session-master kit 9.9.0 ledger tests, any OS (Python 3.12+, stdlib only): append-only JSONL ledger for questions and tasks,
markdown views identical to the pre-ledger layout, history, stats, reopen, ledger-import (idempotent, backups), hand-edit warning,
corrupt last line, concurrent appends.
Usage: python3 test-kit-ledger.py KIT_FOLDER"""
import atexit
import json, os, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import ledger_fixture as lf  # noqa: E402
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit99l-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
EMPTY_Q = "# Open questions\n\n## Open\n\n## Answered\n\n"
EMPTY_T = "# Open tasks\n\n## Open\n\n## Done\n\n"


ok = tkit.ok


def project(name, md=True):
	"""Return a fresh project, optionally with Markdown templates awaiting migration."""
	p = os.path.join(T, name)
	shutil.copytree(SRC, os.path.join(p, "proj"), ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
	P = os.path.join(p, "proj")
	os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
	d = os.path.join(p, "docs")
	os.makedirs(d)
	q, t, led = os.path.join(d, "q.md"), os.path.join(d, "t.md"), os.path.join(d, "ledger.jsonl")
	if md:
		open(q, "w").write(EMPTY_Q)
		open(t, "w").write(EMPTY_T)
	env = dict(os.environ, MASTER_TASK_PROJECT="", CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(p, "state"), CLAUDE_SESSION_PID=str(os.getppid()),
	           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=q, MASTER_TASKS_FILE=t, MASTER_LEDGER_FILE=led,
	           PYTHONIOENCODING="utf-8")
	return P, env, q, t, led


def run(P, env, *args):
	"""Run master.py ARGS in project P with env; return (exit code, stdout, stderr)."""
	r = fixture_cli.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "master.py")] + list(args),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=P, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


SEQ = [
	("q-add", "--title", "Rocks", "--asked", "2026-01-01", "--default", "a", "Keep the rocks? (a) keep (b) remove"),
	("q-add", "--title", "Plain", "--asked", "2026-01-02", "--board", "B1", "--where", "10,20", "Is it fine?"),
	("q-asked", "1"),
	("q-answer", "2", "yes, fine", "--date", "2026-01-05"),
	("q-add", "--title", "Rocks v2", "--asked", "2026-01-06", "--supersedes", "1", "Keep? (a) keep (b) remove", "--default", "b"),
	("t-add", "--title", "Build", "--added", "2026-01-03", "--source", "user", "Build the thing"),
	("t-add", "--title", "Test", "--added", "2026-01-04", "Test the thing"),
	("t-status", "1", "doing: compile"),
	("t-done", "2", "tested ok", "--date", "2026-01-07"),
]


def play(P, env):
	"""Run the command sequence SEQ in project P and return the outputs."""
	for a in SEQ:
		rc, out, err = run(P, env, *a)
		if rc != 0:
			print("command failed:", a, out, err)


# ---- A converted project and a fresh ledger produce the same views.
PL, EL, QL, TL, LL = project("legacy")
rc, out, err = run(PL, EL, *SEQ[0])
ok(rc != 0 and "installer" in err and not os.path.exists(LL), "writes require migration of Markdown templates")
ok(run(PL, EL, "ledger-import")[0] == 0, "import the empty templates")
play(PL, EL)
PN, EN, QN, TN, LN = project("ledger", md=False)
play(PN, EN)
ok(os.path.exists(LN), "fresh project: commands write the ledger")
ql, qn = open(QL, newline="").read(), open(QN, newline="").read()
ok(ql.split("## Open")[1] == qn.split("## Open")[1], "questions view: same entries and layout after migration")
ok(open(TL, newline="").read().split("## Open")[1] == open(TN, newline="").read().split("## Open")[1], "tasks view: same entries and layout after migration")
ok("Answer: superseded by Q3" in qn and "Answer: yes, fine" in qn, "--supersedes and q-answer end up in Answered")
lines = [json.loads(l) for l in open(LN, encoding="utf-8") if l.strip()]
ok(len(lines) == len(SEQ) and all({"ts", "by", "op", "project", "put"} <= set(e) and e["v"] == 3 and e["n"] == i
                                 for i, e in enumerate(lines, 1)), "one ordered revision per command")
ok({"Q1/2", "Q3/1"} <= lines[4]["put"].keys(), "the question and supersession share one revision")
facts = lf.facts(LN)
ok([e["event"] for e in facts if e["kind"] == "q" and e["id"] == 1] == ["add", "asked", "superseded"], "Q1 events: add, asked, superseded")
# ---- project labels on new tasks and reassignment without editing history
ok([e.get("project") for e in facts if e["kind"] == "t" and e["event"] == "add"] == ["proj", "proj"],
   "new tasks record their checkout name")
rc, out, err = run(PN, EN, "t-set", "2", "--project", "Session Master Kit")
ok(rc == 0 and "- Project: Session Master Kit" in open(TN).read(), "t-set changes the project of a completed task")
rc, out, err = run(PN, EN, "t-set", "1", "--project", "bad\n- Status: done")
ok(rc == 2 and "single line" in err, "multiline project label refused")
# ---- history, stats, note
rc, out, err = run(PN, EN, "q-history", "1")
ok(rc == 0 and out.index(" add ") < out.index(" asked") < out.index("turn=superseded"), "q-history lists changes oldest first")
rc, out, err = run(PN, EN, "t-history", "2")
ok(rc == 0 and " add " in out and " done " in out, "t-history shows add and done")
rc, out, err = run(PN, EN, "q-note", "3")
ok(rc == 0 and "Q3" in out and "note" in run(PN, EN, "q-history", "3")[1], "q-note records a note event")
rc, out, err = run(PN, EN, "ledger-stats")
ok(rc == 0 and "questions: 1 open, 2 answered" in out and "tasks: 1 open, 1 done" in out and "most re-asked: Q1 (1x)" in out and "events: " in out,
   "ledger-stats: counts, re-asked, events")
# ---- reopen
rc, out, err = run(PN, EN, "q-reopen", "2")
ok(rc == 0 and "Q2 [" in run(PN, EN, "q-list")[1], "q-reopen puts the question back into Open")
ok("Answer: yes, fine" not in open(QN, newline="").read(), "reopened entry has no Answer line in the view")
# ---- hand edit of a view
with open(QN, "a", newline="") as f:
	f.write("\nhand written line\n")
rc, out, err = run(PN, EN, "q-list")
ok("edited by hand" in err, "q-list warns about a hand-edited view")
rc, out, err = run(PN, EN, "q-asked", "2")
ok("hand written line" not in open(QN, newline="").read() and len(tkit.kept(QN, env=EN)) == 1 and "hand written line" in tkit.read(tkit.kept(QN, env=EN)[0]),
   "next write regenerates the view and keeps the hand edit outside the project")
rc, out, err = run(PN, EN, "q-list")
ok("edited by hand" not in err, "no warning after the regeneration")
# ---- corrupt / partial last line
with open(LN, "ab") as f:
	f.write(b'{"ts": "2026-01-09T10:00:00", "kind": "q", "id": 9, "ev')
damaged = open(LN, "rb").read()
rc, out, err = run(PN, EN, "q-list")
ok(rc == 0 and err.count("is left out") == 1 and "Q3 [" in out, "a cut-off last line is left out of reads with one notice: " + err[-200:])
ok(open(LN, "rb").read() == damaged, "a read leaves the cut-off line in place")
rc, out, err = run(PN, EN, "q-add", "--title", "After", "Next question")
data = open(LN, "rb").read()
ok(rc == 0 and "never saved; kept as" in err and data.startswith(damaged[:damaged.rindex(b"\n") + 1]) and b'"ev\n' not in data
   and data.endswith(b"\n"), "the next write moves the cut-off line aside and appends after the last whole line")
with open(LN, "ab") as f:
	f.write(b'{"ts": "2026-01-09T10:00:00", "kind": "q", "id": 9, "ev\n')
rc, out, err = run(PN, EN, "q-list")
ok(rc != 0 and "Unreadable ledger revision" in err, "a damaged line that ends with a line end still fails closed")
damaged = open(LN, "rb").read()
rc, out, err = run(PN, EN, "q-add", "--title", "After", "Next question")
ok(rc != 0 and "Unreadable ledger revision" in err, "a damaged revision blocks the append")
ok(open(LN, "rb").read() == damaged, "a refused write preserves every byte")
# ---- concurrent appends get unique ids
PC, EC, QC, TC, LC = project("conc", md=False)
procs = [subprocess.Popen([sys.executable, "-I", os.path.join(PC, "session-master-kit", "master.py"), "q-add", "--title", "c%d" % i, "q%d" % i],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=EC, cwd=PC) for i in range(8)]
for pr in procs:
	pr.communicate(timeout=600)
ids = sorted(e["id"] for e in lf.facts(LC) if e["event"] == "add")
ok(ids == list(range(1, 9)), "8 concurrent q-add: ids 1..8, no duplicates, 8 valid lines")
# ---- import
PI, EI, QI, TI, LI = project("import")
shutil.copy(QL, QI)
shutil.copy(TL, TI)
before_q, before_t = open(QI, newline="").read(), open(TI, newline="").read()
rc, out, err = run(PI, EI, "q-list")
ok("Missing project ledger" in err and "installer" in err, "q-list directs an unconverted project to the installer")
rc, out, err = run(PI, EI, "claim", "tester")
ok(rc == 0 and "installer" in out + err, "claim prints the migration hint")
rc, out, err = run(PI, EI, "ledger-import")
ok(rc == 0 and "imported" in out and tkit.kept(QI, "pre-ledger", EI) and tkit.kept(TI, "pre-ledger", EI), "ledger-import seeds the ledger and keeps backups")
imp = lf.facts(LI)
ok(imp and all(e.get("imported") for e in imp), 'imported events are marked "imported": true')
ok(open(QI, newline="").read() == before_q and open(TI, newline="").read() == before_t, "views after the import are identical to the old files")
if open(QI, newline="").read() != before_q:
	import difflib
	print("".join(difflib.unified_diff(before_q.splitlines(True), open(QI, newline="").read().splitlines(True))))
if open(TI, newline="").read() != before_t:
	import difflib
	print("".join(difflib.unified_diff(before_t.splitlines(True), open(TI, newline="").read().splitlines(True))))
initial = open(LI, "rb").read()
rc, out, err = run(PI, EI, "ledger-import")
ok(rc == 0 and "nothing imported" in out and open(LI, "rb").read() == initial, "second import is a no-op")
rc, out, err = run(PI, EI, "q-add", "--title", "New", "After import")
ok(rc == 0 and "added Q4" in out, "numbering continues after the import")
ok([e.get("project") for e in imp if e["kind"] == "t" and e["event"] == "add"] == ["proj", "proj"],
   "ledger import preserves target projects")
# ---- import of markdown files with CRLF line ends
PW, EW, QW, TW, LW = project("crlf")
for src, dst in ((QL, QW), (TL, TW)):
	with open(src, "rb") as f, open(dst, "wb") as g:
		g.write(f.read().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
rc, out, err = run(PW, EW, "ledger-import")
crlf = lf.facts(LW)
ok(rc == 0 and [(e["kind"], e["id"], e["event"]) for e in crlf] == [(e["kind"], e["id"], e["event"]) for e in imp], "ledger-import reads markdown with CRLF line ends")
ok(open(QW, newline="").read() == before_q and open(TW, newline="").read() == before_t, "views after a CRLF import hold every entry once")
code = ("import importlib.util,sys\nsp=importlib.util.spec_from_file_location('m',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)\n"
        "e=m._submod('ledger')._epoch\nprint(e('2026-12-14T12:00:00+02:00'),e('2026-12-14T05:00:00-05:00'),e('2026-12-14T10:00:00+00:00'))")
r = subprocess.run([sys.executable, "-I", "-B", "-c", code, os.path.join(PW, "session-master-kit", "master.py")], env=EW, cwd=PW, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
ok(r.stdout.decode("utf-8", "replace").split() == ["1797242400.0"] * 3, "ledger times with a UTC offset give the same second")
rc, out, err = run(PI, dict(EI, MASTER_TASK_PROJECT="Kit Tools"), "t-add", "--title", "Task", "details")
ok(rc == 0 and "- Project: Kit Tools" in open(TI).read(), "task target may differ from the checkout")
run(PI, EI, "t-set", "3", "--project", "Other", "--category", "code")
run(PI, EI, "t-done", "3", "done")
run(PI, EI, "t-reopen", "3")
view = open(TI).read()
ok(view.count("- Project: Other") == 1 and "- Project: Kit Tools" not in view and "category code" in view,
   "project and category survive close and reopen")
shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
