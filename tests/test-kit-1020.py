#!/usr/bin/env python3
"""Session-master kit 10.2.0 tests, any OS (Python 3.8+, stdlib only): ledger fields and the report.
Tasks: tokens/time/model per task (brief/agent-add --task, agent-done events with even split, t-tokens), category, outcome, rework,
spend, waits (manual and from blocking questions), links, change size, checks. Questions: provenance, asked_at/answered_at, answer
type, blocks, prep cost, rule doc, re-ask reason. Both: ts with UTC offset, kit version, batch id. Views (`- Tokens:`, `- Ledger:`,
`- Created:` lines only when present; entries without data byte-identical), t-list, t-history, q-history, ledger-stats, tokens --days,
master-only refusals, plugin events, session-stats activities/targets/seconds, `report` sections, metrics, trend, --md.
Usage: python3 test-kit-1020.py KIT_FOLDER"""
import atexit
import json, os, re, shutil, subprocess, sys, tempfile, time

SRC = sys.argv[1]
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit1020-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
fails = 0
VERSION = open(os.path.join(SRC, "VERSION")).read().strip()
TODAY = time.strftime("%Y-%m-%d")


def ok(cond, what):
	"""Print a PASS or FAIL line for COND and count the failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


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
	env = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(p, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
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
	return [e for e in (json.loads(l) for l in open(led, encoding="utf-8") if l.strip())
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
ok(adds and all(e.get("batch") == adds[0]["batch"] for e in adds), "adds of one session within 20 s share one batch id")

# ---- main project with a recording plugin
P, E, TF, LED, ST, QF = project("main")
pd = os.path.join(P, "session-master-kit", "plugins")
os.makedirs(pd, exist_ok=True)
with open(os.path.join(pd, "rec.py"), "w", encoding="utf-8") as f:
	f.write('''import json
requires = ">=10.2"
def register(api):
	path = api.state_path("ev.jsonl")
	def rec(p):
		with open(path, "a", encoding="utf-8") as f:
			f.write(json.dumps(dict(p), default=str) + "\\n")
	for e in ("t_tokens", "agent_add", "agent_done", "ledger_event"):
		api.on(e, rec)
''')
for a in BASE:
	run(P, E, *a)
rc, out, err = run(P, E, "plugins", "--check")
ok(rc == 0, "plugin with requires >=10.2 loads (plugin API 10.2.0)")

# ---- link agents to tasks
rc, out, err = run(P, E, "brief", "job1-20260110", "--model", "sonnet", "--task", "T1")
procs = json.load(open(os.path.join(ST, "procs.json")))
ok(rc == 0 and [e.get("tasks") for e in procs if e.get("agent") == "job1-20260110"] == [[1]] and "tasks T1" in err, "brief --task T1: registry tasks [1]")
rc, out, err = run(P, E, "agent-add", "--from", "me", "job2", "work", "--status", "docs/agent-status/job2.md", "--task", "1,2")
procs = json.load(open(os.path.join(ST, "procs.json")))
ok(rc == 0 and [e.get("tasks") for e in procs if e.get("agent") == "job2"] == [[1, 2]] and "(tasks T1,T2)" in out, "agent-add --task 1,2")
run(P, E, "agent-add", "--from", "me", "job2", "work again", "--status", "docs/agent-status/job2.md")
procs = json.load(open(os.path.join(ST, "procs.json")))
ok([e.get("tasks") for e in procs if e.get("agent") == "job2"] == [[1, 2]], "re-registration without --task keeps the link")
for bad, why in ((["--task"], "--task"), (["--task", "x1"], "x1"), (["extra"], "too many arguments")):
	rc, out, err = run(P, E, *(["agent-add", "--from", "me", "job9", "x", "--status", "docs/agent-status/job9.md"] + bad))
	ok(rc == 2 and why in err, "agent-add usage error: " + " ".join(bad))
run(P, E, "agent-add", "--from", "me", "jobreg", "timed", "--status", "docs/agent-status/jobreg.md", "--task", "3")

# ---- agent-done: tokens, time, model id
rc, out, err = run(P, E, "agent-done", "job1-20260110", "--tokens", "1000", "--model", "claude-sonnet-5-5", "--kind", "board-fix", "--seconds", "60")
tk = events(LED, "tokens")
ok(rc == 0 and len(tk) == 1 and tk[0]["id"] == 1 and tk[0]["tokens"] == 1000 and tk[0]["seconds"] == 60 and tk[0]["agent"] == "job1-20260110"
   and tk[0]["model"] == "claude-sonnet-5-5" and tk[0]["agent_kind"] == "board-fix" and tk[0]["kind"] == "t", "agent-done (registry link): tokens + seconds event")
ok("T1: +1,000 tokens, +1m agent time" in out, "agent-done prints the task share")
rc, out, err = run(P, E, "agent-done", "job2", "--tokens", "1001", "--model", "top", "--duration-ms", "120000")
tk = events(LED, "tokens")[1:]
ok([(e["id"], e["tokens"], e["seconds"], e.get("total"), e.get("total_seconds"), e.get("split")) for e in tk] == [(1, 501, 60, 1001, 120, 2), (2, 500, 60, 1001, 120, 2)],
   "two linked tasks: even split of tokens and time (remainder to the first), totals + split recorded")
ok(all(e["model"] == "top" and "model_id" not in e for e in tk), "model alias without a stats ledger: kept as given, no model_id")
rc, out, err = run(P, E, "agent-done", "job3", "--tokens", "50", "--task", "T2")
ok([(e["id"], e["tokens"], "seconds" in e) for e in events(LED, "tokens")[3:]] == [(2, 50, False)], "agent-done --task (unregistered agent): no time")
rc, out, err = run(P, E, "agent-done", "jobreg", "--tokens", "10", "--files", "3", "--plus", "40", "--minus", "5", "--assets", "1")
e = events(LED, "tokens")[-1]
ok(e["id"] == 3 and isinstance(e.get("seconds"), int) and e["seconds"] >= 0, "registered agent without --seconds: time = registration -> done")
ok(events(LED, "size")[-1]["files"] == 3 and events(LED, "size")[-1]["id"] == 3, "agent-done --files/--plus/--minus/--assets: size event on the linked task")
rc, out, err = run(P, E, "agent-done", "job4", "--tokens", "77", "--kind", "review")
n_tok = len(events(LED, "tokens"))
ok(n_tok == 5, "agent-done without a task link: no tokens event")
rows = [json.loads(l) for l in open(os.path.join(ST, "token-ledger.jsonl")) if l.strip()]
ok([r.get("tasks") for r in rows] == [[1], [1, 2], [2], [3], None] and rows[0].get("seconds") == 60, "token ledger rows: tasks + seconds")
rc, out, err = run(P, E, "agent-done", "job5", "--task", "1")
ok(rc == 0 and "no token count known" in out and len(events(LED, "tokens")) == n_tok, "linked agent without tokens or time: hint, nothing written")
rc, out, err = run(P, E, "agent-done", "job6", "--tokens", "5", "--task", "1,99")
ok(rc == 0 and "no such task T99" in err and [(e["id"], e["tokens"]) for e in events(LED, "tokens")[n_tok:]] == [(1, 5)],
   "unknown task: warning, the known tasks get the whole count")

# ---- t-tokens
rc, out, err = run(P, E, "t-tokens", "1", "1.2M", "--seconds", "1h", "--note", "master session", "--model", "claude-opus-5-5")
e = events(LED, "tokens")[-1]
ok(rc == 0 and e["id"] == 1 and e["tokens"] == 1200000 and e["seconds"] == 3600 and e["note"] == "master session" and "agent" not in e,
   "t-tokens N 1.2M --seconds 1h --model --note")
rc, out, err = run(P, E, "t-tokens", "T3", "340k", "--agent", "helper", "--seconds", "2h10m")
ok(rc == 0 and events(LED, "tokens")[-1]["tokens"] == 340000 and events(LED, "tokens")[-1]["seconds"] == 7800, "t-tokens T3 340k --seconds 2h10m")
n = len(events(LED))
for a, code in ((("99", "5"), 1), (("1", "lots"), 2), (("1",), 2), (("1", "5", "--seconds", "soon"), 2)):
	rc, out, err = run(P, E, "t-tokens", *a)
	ok(rc == code and len(events(LED)) == n, "t-tokens refused: " + " ".join(a))

# ---- task fields
rc, out, err = run(P, E, "t-add", "--title", "Paint", "--category", "art", "Paint the map")
ok(rc == 0 and events(LED, "add", "t")[-1]["category"] == "art", "t-add --category")
rc, out, err = run(P, E, "t-add", "--title", "Bad", "--category", "nonsense", "x")
ok(rc == 2 and "--category" in err, "t-add --category outside the list: usage error")
ok(run(P, E, "t-set", "1", "--category", "code")[0] == 0, "t-set N --category")
ok(run(P, E, "t-spend", "4", "--usd", "1.20", "--provider", "openai", "--requests", "3", "--redos", "1")[0] == 0, "t-spend")
run(P, E, "t-spend", "4", "--usd", "$0.30", "--provider", "elevenlabs")
ok(run(P, E, "t-spend", "4", "--usd", "abc")[0] == 2, "t-spend bad usd: usage error")
ok(run(P, E, "t-wait", "4", "start", "--reason", "demo")[0] == 0 and run(P, E, "t-wait", "4", "end", "--reason", "demo")[0] == 0, "t-wait start/end")
ok(run(P, E, "t-wait", "4", "later")[0] == 2, "t-wait with a bad action: usage error")
ok(run(P, E, "t-link", "4", "--demo", "204", "--review", "reviews/paint")[0] == 0, "t-link")
ok(run(P, E, "t-size", "4", "--files", "2", "--plus", "10", "--minus", "1")[0] == 0, "t-size")
ok(run(P, E, "t-check", "4", "--run", "19", "--passed", "19", "--failed", "0", "--recheck", "yes")[0] == 0, "t-check")
ok(run(P, E, "t-check", "4", "--recheck", "maybe")[0] == 2, "t-check --recheck must be yes|no")
ok(run(P, E, "t-redo", "4", "--reason", "taste", "--note", "warmer colours")[0] == 0, "t-redo --reason")
ok(run(P, E, "t-redo", "4", "--reason", "whim")[0] == 2, "t-redo with a reason outside the list: usage error")
ok(run(P, E, "t-spend", "99", "--usd", "1")[0] != 0, "field command on an unknown task: refused")
run(P, E, "t-done", "4", "painted", "--outcome", "failed", "--date", "2026-01-08")
run(P, E, "t-reopen", "4", "--reason", "markup", "--note", "red marks")
ok(run(P, E, "t-reopen", "4", "--reason", "whim")[0] != 0, "t-reopen --reason outside the list: refused")
run(P, E, "t-done", "4", "painted again", "--date", "2026-01-09")
view = open(TF, newline="").read()
b4 = block(view, 4)
ok(re.search(r"- Ledger: category art; rework 2 \(taste, markup\); spend \$1\.50 \(elevenlabs \$0\.30; openai \$1\.20, 3 req, 1 redo\); "
             r"wait (\d)s \(demo \1s\); links demo 204, review reviews/paint; size 2 files \+10/-1; checks 19 run, 19 passed, 0 failed, "
             r"recheck yes\n", b4) is not None,  # t-wait start/end may fall in different seconds: wait 0s or 1s
   "view: '- Ledger:' line with category, rework, spend, wait, links, size, checks")
ok(b4.index("- Status: done 2026-01-09") < b4.index("- Ledger:") < b4.index("- Result: painted again"), "Ledger line after Status, before Result")
run(P, E, "t-add", "--title", "Old", "Old way")
run(P, E, "t-add", "--title", "Dup", "Same again")
run(P, E, "t-done", "5", "replaced", "--superseded-by", "4")
run(P, E, "t-done", "6", "dup", "--duplicate-of", "1")
view = open(TF, newline="").read()
ok("- Ledger: outcome superseded by T4\n" in block(view, 5) and "- Ledger: outcome duplicate of T1\n" in block(view, 6), "outcome superseded-by / duplicate-of")

# ---- questions
rc, out, err = run(P, E, "q-add", "--title", "Colour", "--default", "a", "--source", "agent-report", "--agent", "job1", "--task", "1",
                   "--model", "claude-opus-5-5", "--category", "taste", "--blocks", "T3", "Warm or cold? (a) warm (b) cold")
qa = events(LED, "add", "q")[-1]
ok(rc == 0 and qa["source"] == "agent-report" and qa["agent"] == "job1" and qa["task"] == 1 and qa["blocks"] == [3] and qa["category"] == "taste"
   and qa.get("prov_flags") and re.match(r"^\d{4}-.*[+-]\d\d:\d\d$", qa.get("asked_at", "")), "q-add provenance fields + asked_at")
ok(events(LED, "wait", "t")[-1] == {**events(LED, "wait", "t")[-1], "id": 3, "action": "start", "reason": "question", "q": 1}, "--blocks T3: T3 starts waiting")
rc, out, err = run(P, E, "q-add", "--title", "Bad", "--blocks", "T42", "x")
ok(rc != 0 and "no such task" in (out + err), "q-add --blocks an unknown task: refused")
ok(run(P, E, "q-add", "--title", "Bad", "--source", "mail", "x")[0] == 2, "q-add --source outside the list: usage error")
qv = open(QF, newline="").read()
ok("- Created: source agent-report; agent job1; model claude-opus-5-5; task T1; category taste; blocks T3\n" in block(qv, 1, "Q"), "view: '- Created:' line")
ok("waiting: question" in block(open(TF, newline="").read(), 3) and "links Q1" in block(open(TF, newline="").read(), 3), "blocked task: waiting + link to the question")
run(P, E, "q-add", "--title", "Plain", "Is it fine?")
ok("Created" not in block(open(QF, newline="").read(), 2, "Q") and "Ledger" not in block(open(QF, newline="").read(), 2, "Q"), "question without flags: no Created/Ledger line")
rc, out, err = run(P, E, "q-asked", "1", "--reason", "author busy")
ok(rc == 0 and events(LED, "asked")[-1]["reason"] == "author busy" and events(LED, "asked")[-1].get("asked_at"), "q-asked --reason + asked_at")
ok(run(P, E, "q-cost", "1", "--tokens", "120k", "--usd", "0.40")[0] == 0 and run(P, E, "q-rule", "1", "--doc", "docs/rules.md")[0] == 0, "q-cost, q-rule")
ok(run(P, E, "q-rule", "1")[0] == 2, "q-rule without --doc: usage error")
ok("- Ledger: re-asked 1 (author busy); prep 120k tokens, $0.40; rule docs/rules.md\n" in block(open(QF, newline="").read(), 1, "Q"), "question '- Ledger:' line")
run(P, E, "q-answer", "1", "OK")
ans = events(LED, "answer")[-1]
ok(ans["answer_type"] == "default-ok" and ans.get("answered_at"), "q-answer OK with a default: answer_type default-ok + answered_at")
ok(events(LED, "wait", "t")[-1]["action"] == "end" and "waiting" not in block(open(TF, newline="").read(), 3), "answer ends the wait of the blocked task")
run(P, E, "q-add", "--title", "Pick", "Which? (a) x (b) y")
run(P, E, "q-answer", "3", "b")
run(P, E, "q-answer", "2", "fine, but smaller", "--type", "free-text")
ok([e["answer_type"] for e in events(LED, "answer")] == ["default-ok", "option", "free-text"], "answer types: default-ok, option, free-text")
ok(run(P, E, "q-answer", "9", "x", "--type", "guess")[0] == 2, "q-answer --type outside the list: usage error")
rc, out, err = run(P, E, "q-history", "1")
ok("Q1 created: source agent-report" in out and "answer_type default-ok" in out and "kit " + VERSION in out, "q-history: provenance line")
run(P, E, "q-add", "--title", "B1", "--batch", "B-test", "one")
ok(events(LED, "add", "q")[-1]["batch"] == "B-test", "q-add --batch ID")

# ---- views of tokens
view = open(TF, newline="").read()
ok(re.search(r"- Status: open \(2026-01-03\)\n- Tokens: 1\.2M, agent time: 1h2m \(3 agents, 1 manual\), open since %s; models: claude-opus-5-5 1\.2M, "
             r"claude-sonnet-5-5 1k, top 501, \? 5\n- Ledger: category code; links Q1\n" % TODAY, block(view, 1)), "view: Tokens line (time, open since, models) + Ledger line")
rc, out, err = run(P, E, "t-list")
ok(re.search(r"T1 \[open \(2026-01-03\)\] Build \| Build the thing \| tokens: 1\.2M, agent time: 1h2m \(3 agents, 1 manual\), open \d+s", out), "t-list: tokens + open time so far")
rc, out, err = run(P, E, "t-list", "--full")
ok("- Tokens: 1.2M" in out and "- Ledger: category code" in out, "t-list --full shows Tokens + Ledger lines")
run(P, E, "t-done", "2", "tested ok", "--date", "2026-01-07")
b2 = block(open(TF, newline="").read(), 2)
ok(re.search(r"- Status: done 2026-01-07\n- Tokens: 550, agent time: 1m \(2 agents\), open \d+s; models: top 500, \? 50\n- Result: tested ok\n", b2), "t-done entry keeps Tokens with open -> done time")
rc, out, err = run(P, E, "t-list", "--all")
ok("T2 DONE Test -> tested ok | tokens: 550" in out, "t-list --all: done line shows tokens")
rc, out, err = run(P, E, "t-history", "1")
ok(rc == 0 and out.count(" tokens ") >= 4 and "T1 tokens: 1.2M, agent time: 1h2m" in out, "t-history: tokens events + total")
rc, out, err = run(P, E, "t-history", "6")
ok("T6 open" in out and "tokens:" not in out, "t-history of a task without tokens: open time only")
rc, out, err = run(P, E, "ledger-stats")
ok(rc == 0 and "tokens per task (top 10):" in out and "unlinked agents in the token ledger: 1 (77 tokens)" in out, "ledger-stats: tokens per task + unlinked")
rc, out, err = run(P, E, "tokens", "--days", "1")
ok(rc == 0 and "by task:" in out and "unlinked agents: 1 (77 tokens)" in out and "by kind:" in out, "tokens --days 1: per-task section")
rc, out, err = run(P, E, "t-reopen", "2")
ok("- Tokens: 550" in block(open(TF, newline="").read(), 2), "t-reopen keeps the Tokens line")

# ---- backward compatibility
P2, E2, T2F, L2, S2, Q2F = project("compat")
for a in BASE + [("q-add", "--title", "Plain", "--asked", "2026-01-02", "Is it fine?")]:
	run(P2, E2, *a)
run(P2, E2, "t-tokens", "1", "100")
run(P2, E2, "t-done", "2", "tested ok", "--date", "2026-01-07")
v2 = open(T2F, newline="").read()
ok(block(v2, 2) == block(ref, 2) and block(v2, 3) == block(ref, 3), "tasks without data: entries byte-identical")
ok(re.sub(r"(?m)^- Tokens: .*\n", "", v2) == ref and open(Q2F, newline="").read() == refq, "whole views = reference plus only the Tokens line")
with open(L2, "a", encoding="utf-8") as f:
	f.write(json.dumps({"ts": "2026-01-08T10:00:00", "session": "m", "kind": "t", "id": 3, "event": "status", "text": "doing: more"}) + "\n")
	f.write(json.dumps({"ts": "2026-01-08T10:00:00", "session": "m", "kind": "q", "id": 1, "event": "tokens", "tokens": 5}) + "\n")
rc, out, err = run(P2, E2, "t-list")
ok(rc == 0 and "T3 [doing: more (2026-01-08)]" in out and "tokens" not in out.split("T3 ")[1] and "WARNING" not in err, "old ledger lines (no offset, no kit) read fine")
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
ok(rc != 0 and "ledger-import" in (out + err) and not os.path.exists(L4), "legacy mode: t-tokens refused")
rc, out, err = run(P4, E4, "t-spend", "1", "--usd", "1")
ok(rc != 0 and "ledger-import" in (out + err) and not os.path.exists(L4), "legacy mode: field commands refused")
rc, out, err = run(P4, E4, "agent-done", "x", "--tokens", "100", "--task", "1")
ok(rc == 0 and "ledger-import" in err and not os.path.exists(L4), "legacy mode: agent-done marks done, warns, writes no ledger")

# ---- session-stats: activities, targets, seconds
TRD = E["CLAUDE_TRANSCRIPTS_DIR"]
os.makedirs(TRD, exist_ok=True)
def tl(ts, typ, content, mid=None, usage=None):
	"""Build one transcript line of type TYP at TS with CONTENT (and a model and usage when MID is given)."""
	m = {"content": content}
	if mid:
		m.update(id=mid, model="claude-opus-5-5", usage=usage)
	return json.dumps({"type": typ, "timestamp": ts, "message": m})
U = {"input_tokens": 10, "cache_read_input_tokens": 5000, "cache_creation_input_tokens": 100, "output_tokens": 50}
now_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
lines = [
	tl(now_iso + ".000Z", "assistant", [{"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": "docs/guide.md"}}], "m1", U),
	tl(now_iso + ".500Z", "user", [{"type": "tool_result", "tool_use_id": "a", "content": "x" * 4000}]),
	tl(now_iso + ".600Z", "assistant", [{"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "tools/compile.sh --gdx"}}], "m2", U),
	tl(now_iso + ".900Z", "user", [{"type": "tool_result", "tool_use_id": "b", "content": "y" * 400}]),
	tl(now_iso + ".950Z", "assistant", [{"type": "tool_use", "id": "c", "name": "Read", "input": {"file_path": "src/Main.java"}}], "m3", U),
	tl(now_iso + ".990Z", "user", [{"type": "tool_result", "tool_use_id": "c", "content": "z" * 800}]),
	tl(now_iso + ".999Z", "assistant", [{"type": "text", "text": "done"}], "m4", U),
]
open(os.path.join(TRD, "sess1.jsonl"), "w").write("\n".join(lines) + "\n")
r = subprocess.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "session-stats.py"), "record", "sess1"], env=E, cwd=P,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
srow = [json.loads(l) for l in open(os.path.join(ST, "session-stats.jsonl")) if l.strip()][-1]
acts = srow.get("activities") or {}
ok(r.returncode == 0 and set(acts) == {"reading docs", "compile/test runs", "reading code"}, "session-stats: tool calls classified into activities")
ok(acts["reading docs"]["cost_weight"] == 1000 * 3 and acts["reading docs"]["seconds"] == 0.5, "activity cost weight = result tokens x later requests; seconds tool_use -> result")
ok(srow["targets"][0]["what"] == "docs/guide.md" and srow["fresh"] == 4 * 160, "targets (biggest first) + fresh tokens")
old_row = dict(srow, file="old.jsonl", start=srow["start"])
for k in ("activities", "targets", "fresh"):
	old_row.pop(k)
with open(os.path.join(ST, "session-stats.jsonl"), "a") as f:	# a row recorded before 10.2.0
	f.write(json.dumps(old_row) + "\n")
with open(os.path.join(P, "session-master-kit", "session-master-config.json"), "w") as f:
	json.dump({"report": {"activities_add": [{"name": "guide reading", "tools": ["Read"], "match": "guide"}, {"name": "broken", "match": "("}]}}, f)
r = subprocess.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "session-stats.py"), "record", "sess1"], env=E, cwd=P,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
srow = [json.loads(l) for l in open(os.path.join(ST, "session-stats.jsonl")) if l.strip() and '"sess1.jsonl"' in l][-1]
ok("guide reading" in srow["activities"] and "reading docs" not in srow["activities"], "config report.activities_add rules go first; a bad regex rule is skipped")

# ---- report
rc, out, err = run(P, E, "report")
for s in ("tasks by tokens", "task categories by tokens", "agent kinds by tokens", "models by tokens", "kit versions by tokens",
          "activities (tool calls) by tokens (cost weight", "tools by tokens", "files and commands by tokens", "questions by count"):
	ok(rc == 0 and ("## " + s) in out, "report section: " + s)
ok(re.search(r"T1 Build\s+1\.2M\s+\d+%", out) is not None, "report: task row with value and share")
ok(re.search(r"\n  code\s", out) and re.search(r"\n  board-fix\s", out) and re.search(r"\n  claude-opus-5-5\s", out), "report: category, kind, model rows")
ok("rates: rework 1/" in out and "answers default-OK" in out and "% waiting" in out, "report: rework rate, default-OK rate, wait share")
ok("source agent-report" in out and "blocks T3" in out and "category taste" in out, "report: questions per source / blocked task / category")
ok("overview: 2 transcripts" in out and "base context avg" in out, "report: overview from the stats ledger (old rows too)")
rc, out, err = run(P, E, "report", "--by", "activity", "--metric", "time")
ok(rc == 0 and "## activities (tool calls) by time" in out and "overview" not in out, "report --by activity --metric time")
rc, out, err = run(P, E, "report", "--by", "task", "--metric", "usd")
ok(rc == 0 and re.search(r"T1 Build\s+\$[\d.]+\s+\d+%\s*\n\s*T4 Paint\s+\$1\.50\s+\d+%", out), "report --metric usd ranks spend (t-spend + estimated token cost)")
rc, out, err = run(P, E, "report", "--by", "task", "--metric", "time")
ok(rc == 0 and re.search(r"T3 Docs\s+2h1\dm", out), "report --metric time ranks agent time")
rc, out, err = run(P, E, "report", "--days", "1", "--by", "kind")
ok(rc == 0 and "trend vs the 1 day(s) before" in out and re.search(r"board-fix\s+1k\s+\d+%\s+new", out), "report --days 1: trend column (new)")
rc, out, err = run(P, E, "report", "--md", "--top", "3")
m = re.search(r"report written: (.+\.md)", out)
ok(rc == 0 and m and os.path.exists(m.group(1).strip()) and "| item | value | share | trend |" in open(m.group(1).strip(), encoding="utf-8").read(),
   "report --md writes a markdown file into the state dir")
ok(run(P, E, "report", "--by", "nothing")[0] == 2 and run(P, E, "report", "--metric", "fun")[0] == 2, "report: bad --by / --metric: usage error")

# ---- master-only
sl = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open(os.path.join(ST, "master.json"), "w") as f:
	json.dump({"name": "other-master", "pid": sl.pid, "since": "2026-12-10 10:00:00"}, f)
n = len(events(LED))
rc, out, err = run(P, E, "t-tokens", "1", "100")
ok(rc != 0 and "BLOCKED (master lock)" in (out + err), "non-master: t-tokens refused")
rc, out, err = run(P, E, "t-spend", "1", "--usd", "1")
ok(rc != 0 and "BLOCKED (master lock)" in (out + err) and len(events(LED)) == n, "non-master: field commands refused, nothing written")
rc, out, err = run(P, E, "agent-done", "job7", "--tokens", "100", "--task", "1", "--seconds", "5")
ok(rc == 0 and "agent job7 marked done" in out and "t-tokens 1 100 --seconds 5 --agent job7" in err and len(events(LED)) == n,
   "non-master: agent-done marks done, prints the t-tokens line for the master")
sl.kill()
sl.wait()
os.remove(os.path.join(ST, "master.json"))
run(P, E, "claim", "m-test")
run(P, E, "q-add", "--title", "Auto", "auto session")
qa = events(LED, "add", "q")[-1]
ok(qa.get("session_name") == "m-test" and "prov_flags" not in qa and "Created" not in block(open(QF, newline="").read(), qa["id"], "Q"),
   "q-add: session name auto-filled from the lock, not shown in the view")

# ---- plugin events
evp = [json.loads(l) for l in open(os.path.join(ST, "plugins", "rec", "ev.jsonl"), encoding="utf-8") if l.strip()]
tt = [e for e in evp if e["event"] == "t_tokens"]
ok(tt and tt[0]["id"] == 1 and tt[0]["tokens"] == 1000 and tt[0]["seconds"] == 60 and tt[0]["total"] == 1000 and tt[0]["model_id"] == "claude-sonnet-5-5"
   and tt[0].get("tasks_path") and tt[0].get("ledger_path"), "t_tokens event: id, tokens, seconds, total, model_id, paths")
ok(len([e for e in tt if e.get("split") == 2]) == 2, "t_tokens fired once per task of a split count")
le = [e for e in evp if e["event"] == "ledger_event"]
ok(any(e["event"] == "ledger_event" and e["id"] == 4 and '"usd": 1.2' in e["fields"] for e in le), "ledger_event fired by the field commands")
aa = [e for e in evp if e["event"] == "agent_add" and e.get("agent") == "job2"]
ok(aa and aa[0].get("tasks") == [1, 2], "agent_add payload has tasks when linked")
ad = [e for e in evp if e["event"] == "agent_done" and e.get("agent") == "job4"]
ok(ad and "tasks" not in ad[0], "agent_done payload of an unlinked agent: no tasks field")

# ---- docs
txt = lambda n: open(os.path.join(SRC, n), encoding="utf-8").read()
ok("## 10.2.0" in txt("CHANGELOG.md") and "t-tokens" in txt("INSTRUCTIONS.md") and "master.py report" in txt("README.md") and "`t_tokens`" in txt("PLUGINS.md")
   and "`ledger_event`" in txt("PLUGINS.md"), "CHANGELOG/INSTRUCTIONS/README/PLUGINS document 10.2.0")
shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
