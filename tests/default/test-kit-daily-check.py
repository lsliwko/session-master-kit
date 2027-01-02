#!/usr/bin/env python3
"""The daily check (smk/cli/daily_check.py) on planted records: every kind of loss is found, small ones are not, at most three
suggestions are asked, the answers do it / later / no, the measurement a week after the task, the off switch, the read-only command,
and the queue's record of the jobs it drops. Everything runs in a temporary project.
Usage: python3 test-kit-daily-check.py KIT_FOLDER"""
import atexit
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import fixture_cli
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitdaily-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
ST, HOME, TR, ROOT = (os.path.join(T, n) for n in ("state", "home", "transcripts", "agents"))
QUEUE = os.path.join(ST, "machine", "queue")
KIT = os.path.join(P, "session-master-kit")
D = os.path.join(P, "docs")
for d in (os.path.join(P, ".claude"), D, ST, HOME, TR, ROOT, QUEUE):
	os.makedirs(d, mode=0o700, exist_ok=True)
CONF = os.path.join(P, ".claude", "session-master-config.json")
LEDGER = os.path.join(D, "ledger.jsonl")
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "SESSION_MASTER", "CODE_SEARCH", "SMK_"))}
ENV.update(HOME=HOME, USERPROFILE=HOME, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, SESSION_MASTER_DIR=ST, CLAUDE_TRANSCRIPTS_DIR=TR,
           CLAUDE_SESSION_PID=str(os.getppid()), SESSION_MASTER_PROVIDER="claude", SESSION_MASTER_SESSION_ID="11111111-2222-3333-4444-555555555555",
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", SESSION_MASTER_NO_TASK_LOOP="1",
           MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"), MASTER_TASKS_FILE=os.path.join(D, "t.md"), MASTER_LEDGER_FILE=LEDGER,
           SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8", SMK_QUEUE_DIR=QUEUE,
           SMK_METRICS_DB=os.path.join(ST, "machine", "metrics.sqlite"))
M = tkit.kit_path("master", folder=KIT)
NOW = time.time()
DAY = 86400
ok = tkit.ok


def run(*args, py=None):
	cmd = [sys.executable, "-I", M] + list(args)
	if py:
		cmd = [sys.executable, "-I", "-c", "import sys, json; sys.path.insert(0, %r); import master as m\n%s" % (KIT, py)]
	r = fixture_cli.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=900)
	return r.returncode, r.stdout.decode("utf-8", "replace").strip()


def check(body):
	"""Run BODY with D (the daily check) and print its JSON `out`."""
	rc, out = run(py="D = m._submod('daily_check')\n%s\nprint('@@' + json.dumps(out))" % body)
	ok(rc == 0 and "@@" in out, "snippet runs", out)
	return json.loads(out.rsplit("@@", 1)[1].splitlines()[0])


def config(**block):
	with open(CONF, "w") as f:
		json.dump({"tooling": {"agent_cache_dir": ROOT}, "daily_check": block, "maintenance": {"enabled": False}}, f)


def write(path, text):
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w") as f:
		f.write(text)
	os.utime(path, (NOW - 60, NOW - 60))	# never after the time the check is asked for


def iso(ago):
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - ago))


def job(n, title, started, seconds, blocked=None, digest=None, after=(), attempt=1, state="done"):
	return {"id": n, "run": "r%d" % n, "title": title, "state": state, "added_ts": NOW - started - 100 - sum((blocked or {}).values()),
	        "argv": ["run", title.split(" #")[0]], "started_ts": NOW - started,
	        "ended_ts": NOW - started + seconds, "after": list(after), "attempt": attempt, "tree_digest": digest,
	        "blocked": {"kind": None, "since": NOW, "sum": blocked or {}}}


def plant():
	jobs = [job(1, "build #1", 5000, 4 * 3600, {"place": 5 * 3600, "faster": 99 * 3600}),
	        job(2, "after build", 4000, 60, {"after": 3 * 3600}, after=[1]),
	        job(3, "pack #2", 30000, 3 * 3600, digest="aa"), job(4, "pack #3", 20000, 3 * 3600, digest="aa"),
	        job(5, "lost", 10000, 3 * 3600, attempt=3)]
	write(os.path.join(QUEUE, "queue.json"), json.dumps({"id": "x", "next": 9, "paused": False, "paused_machines": [], "jobs": []}))
	write(os.path.join(QUEUE, "ended.jsonl"), "".join(json.dumps(j) + "\n" for j in jobs) + "{broken\n")
	write(os.path.join(QUEUE, "history.json"), json.dumps({"p|title:long suite #4, 3 files|box": [[3000, 0, NOW - i * 100] for i in range(5)],
	                                                       "p|title:old|box": [[9000, 0, NOW - 30 * DAY]] * 5}))
	db = sqlite3.connect(ENV["SMK_METRICS_DB"])
	db.execute("CREATE TABLE IF NOT EXISTS five(machine TEXT, t REAL, data TEXT, PRIMARY KEY(machine, t))")
	db.execute("INSERT OR REPLACE INTO five VALUES('box', ?, ?)", (NOW - 3600, json.dumps({"cpus": 2, "idle_waiting_s": 2 * 3600 * 6})))
	db.commit()
	db.close()
	runs = [{"job": "bad%d" % i, "status": "FAILED", "exit": 1, "provider": "gpt", "tokens": 2000000, "ended": iso(100 + i)} for i in range(3)]
	runs += [{"job": "stopped", "status": "FAILED", "exit": 143, "provider": "claude", "tokens": 9000000, "ended": iso(50)}] * 4
	runs += [{"job": "rev%d" % i, "status": "SUCCESS", "kind": "review", "tasks": [i], "tokens": 1000000, "ended": iso(500 + i)} for i in range(60)]
	write(os.path.join(ST, "agent-runs.jsonl"), "".join(json.dumps(r) + "\n" for r in runs))
	write(os.path.join(ST, "session-stats.jsonl"), json.dumps({"kind": "agent:x", "base_context": 1000000}) + "\n")
	procs = []
	for i in range(3):
		status = os.path.join(T, "hand%d.md" % i)
		write(status, "work\nSTATUS: HANDOFF\n")
		procs.append({"kind": "agent", "agent": "hand%d" % i, "status": status, "done": True})
	write(os.path.join(ST, "procs.json"), json.dumps(procs))
	for i in range(3):
		write(os.path.join(ROOT, "rev%d" % i, "faults.md"), "F1 | src/core.py:%d | breaks | proven\n" % i)
	write(os.path.join(ST, "tests.json"), json.dumps({"tests": {"t/slow.py": [[NOW - i * 60, "green"] for i in range(20)]}}))
	write(os.path.join(ST, "times.json"), json.dumps({"t/slow.py": 600}))


config(test_history="tests.json", test_times="times.json")
lf.append(LEDGER, {"kind": "t", "id": 1, "event": "add", "ts": "2026-01-01T00:00:00", "title": "x", "text": "x"})
plant()
rc, out = run("claim", "boss")
ok(rc == 0, "claim", out)

# every kind of loss
rows = check("rows, notes = D.measure(%r)\nout = [[r['key'], r['cost'], notes] for r in rows]" % NOW)
keys = {r[0]: r[1] for r in rows}
ok(not rows[0][2], "every source reads", rows[0][2])
for key in ("wait:place", "blocked:build", "idle:box", "repeat:runs", "slow-run:long suite", "slow-test:t/slow.py", "failed-runs:gpt",
            "restarts:queued jobs", "handoff:agents", "faults:src/core.py", "unused:batch review"):
	ok(key in keys, "found: " + key, sorted(keys))
ok("wait:faster" not in keys and "failed-runs:claude" not in keys and "slow-run:old" not in keys,
   "chosen waits, stopped runs and old records are no loss", sorted(keys))
ok(abs(keys["wait:place"] - 5) < 0.01 and abs(keys["repeat:runs"] - 3) < 0.01, "costs are the planted ones", keys)

# at most three, largest first; thresholds
asked = check("out = D.run(%r)" % NOW)
state = check("out = D._load()")
ok(len(state["asked"]) == 3 and len([x for x in asked if x.startswith("Q")]) == 3, "three suggestions", asked)
first = sorted(state["asked"], key=lambda k: state["asked"][k]["q"])
ok(check("out = [r['key'] for r in D.measure(%r)[0][:3]]" % NOW) == first, "largest expected gain first", first)
rc, out = run("q-list")
ok("(a) do it" in out or "Suggestion:" in out, "the questions are open", out)
again = check("out = D.run(%r)" % NOW)
ok(sorted(check("out = list(D._load()['asked'])")) == sorted(first) and not [x for x in again if x.startswith("Q")],
   "nothing more the same day", again)

# the three answers
state = check("out = D._load()")
q = {k: state["asked"][k]["q"] for k in first}
a, b, c = first
for key, text in ((a, "a"), (b, "(b)"), (c, "c")):
	rc, out = run(py="m._submod('ledger').q_answer(%d, %r)" % (q[key], text))
	ok(rc == 0, "answered", out)
lines = check("s = D._load()\nout = D.answers(%r, s)" % NOW)
state = check("out = D._load()")
ok(len(state["tasks"]) == 1 and b in state["later"] and c in state["never"] and not set(first) & set(state["asked"]), "a, b, c are acted on", [lines, state])
number = int(next(iter(state["tasks"])))
rc, out = run("t-list")
ok("Suggestion:" in out, "do it makes a task", out)
pick = "rows = D.measure(%r)[0]\nout = [r['key'] for r in D.pick(rows, D._load(), %r, dict(D.settings(), max=99))]"
ok(c not in check(pick % (NOW, NOW)) and b not in check(pick % (NOW, NOW)), "rejected and postponed stay away")
ok(b in check("s = D._load()\nrows = D.measure(%r)[0]\nout = [r['key'] for r in D.pick(rows, s, %r + 15 * 86400, dict(D.settings(), max=99))]" % (NOW, NOW)),
   "later comes back after 14 days")
ok(c not in check("s = D._load()\nrows = D.measure(%r)[0]\nout = [r['key'] for r in D.pick(rows, s, %r + 900 * 86400, dict(D.settings(), max=99))]" % (NOW, NOW)),
   "no is for ever")

# an accepted suggestion is not asked again while its task is open
ok(a not in check(pick % (NOW + 2 * DAY, NOW + 2 * DAY)), "open task keeps its suggestion away")

# only a button counts
got = check("out = [D._choice(x) for x in ['A different fix please', 'a: but not that way', 'yes', 'do it', 'a)', '(a)', 'A.', '(a) do it: make a task', 'OK', '(c) no: never suggest this again']]")
ok(got == [None, None, None, None, "a", "a", "a", "a", "b", "c"], "only the choice of a button counts", got)


def made():
	return run("t-list")[1].count("Suggestion:")


def probe(name, more):
	"""Ask a suggestion NAME by hand, answer it with the button a, run MORE; out = [tasks, later]."""
	return check("\n".join((
		"s = D._load()",
		"q = m._submod('ledger').q_add('(a) x (b) y %s', title='probe %s', default='b', project='home')" % (name, name),
		"s['asked']['probe:%s'] = dict(q=q, what='w %s', change='c', numbers='n', unit='hours', cost=5, at=0)" % (name, name),
		"D._save(s)",
		"l = m._submod('ledger')",
		"l.q_answer(q, 'a')",
		more,
		"s = D._load()",
		"out = [sorted(s['tasks']), sorted(s['later'])]")))


# a reopened or already handled answer makes no task
before_tasks = made()
probe("reopened", "from smk.ledger import append\nappend.ledger_append([dict(kind='q', id=q, event='reply', ask=True, text='not yet')])\nD.answers(1000.0, D._load())")
ok(made() == before_tasks, "a reopened answer makes no task")
got = probe("handled", "l.q_handled([q], 'done by hand')\nD.answers(1000.0, D._load())")
ok(made() == before_tasks and "probe:handled" in got[1], "a handled answer makes no task", got)

# a stop after the task was written repeats nothing
before_tasks = made()
probe("crash", "\n".join((
	"real = D._save",
	"def die(x):",
	"\traise RuntimeError('stop')",
	"D._save = die",
	"try:",
	"\tD.answers(1000.0, D._load())",
	"except RuntimeError:",
	"\tpass",
	"D._save = real",
	"D.answers(1001.0, D._load())")))
ok(made() == before_tasks + 1, "one task after a stop", made() - before_tasks)

# a stop after a question was written: it is taken over, and the day stays at three
os.rename(os.path.join(ST, "daily-check.json"), os.path.join(T, "kept.json"))
got = check("\n".join((
	"count = lambda: len(m._submod('ledger').q_load()[1])",
	"n = count()",
	"real = D.ask",
	"def die(row, conf):",
	"\treal(row, conf)",
	"\traise RuntimeError('stop')",
	"D.ask = die",
	"try:",
	"\tD.run(%r)" % NOW,
	"except RuntimeError:",
	"\tpass",
	"D.ask = real",
	"D.loop_step(%r)" % NOW,
	"D.run(%r)" % NOW,
	"s = D._load()",
	"out = [count() - n, len(s['asked']), len(s.get('asking', {}))]")))
ok(got == [3, 3, 0], "a question written before a stop is taken over, three in the day", got)
os.remove(os.path.join(ST, "daily-check.json"))
# the last question of the round was not written: only its own place in the day is free again
got = check("\n".join((
	"s = D._load()",
	"s.update(recent=[5.0] * 3, asking={'k:x': {'at': 5.0, 'text': 'never written', 'after': 0}})",
	"D._settle(s)",
	"out = [s['recent'], s['asking']]")))
ok(got == [[5.0, 5.0], {}], "a question which was not written frees one place", got)
os.replace(os.path.join(T, "kept.json"), os.path.join(ST, "daily-check.json"))

# one round at a time
other = "import sys; sys.path.insert(0, %r); import master as m; print('@', m._submod('daily_check').loop_step(%r))" % (KIT, NOW + 9 * DAY)
got = check("\n".join((
	"import subprocess",
	"with D._round(0):",
	"\tc = subprocess.run([sys.executable, '-I', '-c', %r], capture_output=True, text=True, timeout=120)" % other,
	"out = c.stdout + c.stderr")))
ok("@ None" in got, "a second round waits its turn", got)

# --run is the master's, wherever it stands
got = check("from smk.session import agent_commands as A\nout = [A.allowed('daily-check', ['--all', '--run']), A.allowed('daily-check', ['--all']), A.allowed('finding', ['add', 'x', 'verdict'])]")
ok(got == [False, True, True], "an agent cannot pass --run behind --all", got)

# the same title with another command is no repeat; a long wait counts inside the window only
jobs = [job(1, "t", 3000, 3600, digest="d"), dict(job(2, "t", 2000, 3600, digest="d"), argv=["run", "other"]),
        job(3, "w", 3000, 60, {"place": 240 * 3600}), job(4, "suite part1", 4000, 60),
        job(5, "suite B12", 3000, 60, {"after": 3600}, after=[4]),
        dict(job(6, "setup", 4000, 60), agent="finished"),
        dict(job(7, "teardown", 3000, 60, {"after": 3600}, after=[6]), agent="finished"),
        job(8, "consumer", 2000, 60, {"after": 3600}, after=[4, 5, 6]),
        dict(job(9, "cleanup", 1000, 60, {"after": 3600}, after=[5]), agent="suite"),
        dict(job(10, "setup again", 3000, 60), agent="suite"),
        job(11, "suite A01", 2000, 60, {"after": 3600}, after=[10]),
        job(12, "suite", 2000, 60), job(13, "other consumer", 600, 60, {"after": 7200}, after=[5, 12])]
got = check("from smk.jobqueue import store\nfrom smk.session import running\nstore.load = lambda: {'jobs': []}\nD._lines = lambda path: %r\n"
            "running.read_procs = lambda: [dict(kind='agent', agent='finished', done=True)]\n"
            "rows = D.waits(%r, {})\nblocked = [r for r in rows if r['kind'] == 'blocked']\n"
            "def picked(state): return [[r['key'], r['numbers']] for r in D.pick(blocked, state, %r, {'hours': .1, 'max': 8})]\n"
            "key = 'blocked:suite B12'\n"
            "out = [D.repeats(%r, {}), [[r['key'], r['cost']] for r in rows], picked({}), "
            "[picked(state) for state in ({'never': [key]}, {'later': {key: %r + 1}}, {'tasks': {'1': {'key': key}}})]]"
            % (jobs, NOW, NOW, NOW, NOW))
ok(got[0] == [] and abs(got[1][0][1] - 7 * 24) < 1.5, "command identity and window", got)
ok(dict(got[1][1:]) == {"blocked:suite part1": 1 / 3, "blocked:suite B12": 4 / 3, "blocked:suite": 1},
   "only external waits count, with each part's original name and cost", got)
ok(got[2] == [["blocked:suite B12", "1.3 job-hours in 2 waiting jobs (1.7 job-hours across the chain)"],
              ["blocked:suite", "1.0 job-hours in 1 waiting jobs"]],
   "only the largest chain part is suggested and a standalone job stays separate", got)
ok(got[3] == [[got[2][1]]] * 3, "existing decisions for the largest part still suppress the chain suggestion", got)

# findings files: the path of both formats; a finding of the ledger is not counted again
for i in range(3):
	write(os.path.join(ROOT, "fmt%d" % i, "faults.md"), "JOB%d | fault | fmt.py:1 | claim\n" % i)
got = check("out = [p for r, p in D._fault_rows(%r) if r.startswith('fmt')]" % NOW)
ok(got == ["fmt.py:1"] * 3, "the place of a findings line", got)
got = check("from smk.upkeep import findings\nfindings.read = lambda: {1: dict(review='fmt0', place='fmt.py:1', state='rejected', ts=0)}\n"
            "out = [r for r, p in D._fault_rows(%r) if r.startswith('fmt')]" % NOW)
ok(sorted(got) == ["fmt1", "fmt2"], "a rejected finding stays away", got)

# a work folder outside tooling.agent_cache_dir, and the line form the review brief asks for
for i in range(3):
	write(os.path.join(P, ".smk", "agents", "brief%d" % i, "faults.md"), "brief.py:7 | wrong value | serious | proven\n")
got = check("out = [p for r, p in D._fault_rows(%r) if r.startswith('brief')]" % NOW)
ok(got == ["brief.py:7"] * 3, "a review in a project's own folder, the place in the first cell", got)

# both roots come in one call; a root which cannot be read costs neither the others' rows nor its note
BOTH = "sorted({r[:-1] for r, p in D._fault_rows(%r) if r.startswith(('fmt', 'brief'))})" % NOW
got = check("out = " + BOTH)
ok(got == ["brief", "fmt"], "the rows of two roots in one call", got)
got = check("real = D.os.scandir\ndef scan(p):\n\tif p == %r: raise PermissionError('denied root')\n\treturn real(p)\n"
            "D.os.scandir = scan\nD.SOURCES = (D.faults,)\nunknown = set()\nrows, notes = D.measure(%r, unknown=unknown)\n"
            "out = [[r['key'] for r in rows], notes, sorted(unknown)]" % (ROOT, NOW))
ok("faults:brief.py" in got[0] and "denied root" in str(got[1]) and got[2] == ["faults"], "one unreadable root: the others are read, with a note", got)

# measured again a week after the task is done
lf.append(LEDGER, {"kind": "t", "id": number, "event": "done", "text": "Done", "ts": "2026-01-02T00:00:00Z", "date": "2026-01-02"})
step = "s = D._load()\nout = D.measured_again(%r, s, D.settings())"
ok(check(step % NOW) == [], "not before a week")
said = check(step % (NOW + 7 * DAY + 60))
ok(len(said) == 1 and "T%d" % number in said[0] and "brought" in said[0], "says what it brought", said)
ok(check(step % (NOW + 8 * DAY)) == [], "said once")

# a measurement that failed is unknown, not zero
got = check("\n".join((
	"def fail(name):",
	"\tdef g(now, conf):",
	"\t\traise OSError('unreadable')",
	"\tg.__name__ = name",
	"\treturn g",
	"D.SOURCES = tuple(fail(f.__name__) for f in D.SOURCES)",
	"s = D._load()",
	"for r in s['tasks'].values():",
	"\tr.update(done_at=1, key='idle:box')",
	"\tr.pop('result', None)",
	"said = D.measured_again(%r, s, D.settings())" % NOW,
	"out = [said, [r.get('result') for r in s['tasks'].values()]]")))
ok(got[0] == [] and got[1] and not any(got[1]), "no result from a failed measurement", got)


# the task loop: once a day, off by the setting
os.remove(os.path.join(ST, "daily-check.json"))
config(enabled=False)
ok(check("out = D.loop_step(%r)" % NOW) is None and not os.path.exists(os.path.join(ST, "daily-check.json")), "off by the setting")
config()
rc, out = run(py="print(m._submod('maintenance').loop_step(%r))" % NOW)
ok(rc == 0 and not os.path.exists(os.path.join(ST, "daily-check.json")), "the maintenance step, which a paused loop runs too, asks nothing", out)
ok("daily check: Q" in str(check("out = D.loop_step(%r)" % NOW)), "asks with maintenance off")
ok(check("out = D.loop_step(%r)" % (NOW + 3600)) is None, "once a day")

# the command reads only
before = open(LEDGER, "rb").read(), open(os.path.join(ST, "daily-check.json"), "rb").read()
rc, out = run("daily-check", "--all")
ok(rc == 0 and "wait" in out and "asked Q" in out, "--all shows the table", out)
rc, out = run("daily-check")
ok(rc == 0 and before == (open(LEDGER, "rb").read(), open(os.path.join(ST, "daily-check.json"), "rb").read()), "nothing written", out)
# a review record without a number of changes counts as one, a week ends where the next one starts, a history that cannot be read is a warning
odd = check("rows = [dict(ended=%r - days * 86400, kind='review', changes=n) for days, n in ((0, None), (1, '5'), (2, 3), (3, True), (7, 4))]\n"
            "D._lines = lambda path: rows\nD._epoch = lambda stamp: stamp\nout = D.review_share(%r)" % (NOW, NOW))
ok("3 individual, 1 joint (3 changes)" in odd[0] and "0 individual, 1 joint (4 changes)" in odd[1], "odd records and the edge of a week", odd)
rc, out = run(py="D = m._submod('daily_check')\ndef broken(path):\n\traise OSError('no access')\nD._lines = broken\nprint('code', D.cli(['--all']))")
ok(rc == 0 and "code 0" in out and "WARNING: review_share: not computed (no access)" in out, "an unreadable history is a warning", out)
rc, out = run("daily-check", "--bogus")
ok(rc != 0 and "usage" in out, "unknown option", out)

# the queue records what it drops
dropped = check("from smk.jobqueue import store\nstate = {'jobs': [dict(id=77, run='z', title='gone', state='done', ended_ts=1.0, after=[])]}\n"
                "store.tidy(state, {'keep_days': 1, 'keep_jobs': 9})\nout = [state['jobs'], open(store.path('ended.jsonl')).read()]")
ok(dropped[0] == [] and '"title": "gone"' in dropped[1], "a dropped job is recorded", dropped[0])
# old records leave the file, also a small one
os.remove(os.path.join(QUEUE, "ended.jsonl"))
got = check("from smk.jobqueue import store\nstore.keep_record([dict(id=1, title='gone-old', ended_ts=1.0)], 1.0)\n"
            "store.keep_record([dict(id=2, title='new-row', ended_ts=%r, argv=['x'])], %r)\nout = open(store.path('ended.jsonl')).read()" % (NOW, NOW))
ok('"gone-old"' not in got and '"new-row"' in got and '"command"' in got, "old records are trimmed", got)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
