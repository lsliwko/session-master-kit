#!/usr/bin/env python3
"""Lasting facts in the ledger (smk.upkeep.facts) and `state-rebuild`: every kind is collected once, secrets are masked, messages stay
out, a killed or second run and a lost or rotated source add nothing twice and lose nothing, the task and question lists stay, and
the files that state-rebuild writes hold the recorded fields again. Everything runs in temporary projects with invented values.
Usage: python3 test-kit-ledger-facts.py KIT_FOLDER"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import fixture_cli
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitfacts-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
def ok(cond, *args):
	"""tkit.ok; the first failed check ends the file."""
	tkit.ok(cond, *args)
	if not cond:
		sys.exit(1)
# invented values, put together here so that no scanner takes the test for a leak
KEY = "sk-" + "Zq7x" * 7
MAIL = "someone" + "@" + "example.org"
PASSWORD = "hunter" + "2secret"
GH = "gh" + "p_" + "a1B2" * 7
# the value of a variable with a secret name, of a form that no pattern catches, with characters that URL and JSON encoding change
ENV = "Qx!7/plain+value \"9\" \u00fc"
FORMS = (ENV, urllib.parse.quote(ENV, safe=""), urllib.parse.quote(ENV), urllib.parse.quote_plus(ENV), json.dumps(ENV)[1:-1],
         json.dumps(ENV, ensure_ascii=False)[1:-1])
SECRETS = (KEY, MAIL, PASSWORD, GH, "plainvalue") + FORMS
CLEAN = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "SYSTEMROOT") if k in os.environ}
OLD = 1767355200	# 2026-01-02 12:00 UTC: an ended day


class Project:
	"""A temporary project with the kit, its own state folder and a claimed master (the parent of this test process)."""

	def __init__(self, name):
		"""Copy the source tree into a new test project with its own state folder, ledger and environment."""
		self.root = os.path.join(T, name)
		self.P = os.path.join(self.root, "proj")
		tkit.copy_kit(os.path.join(self.P, "session-master-kit"), os.path.join(SRC, "session-master-kit"), skip=(".git", ".tmp", ".smk", "__pycache__", ".DS_Store"))
		shutil.copy(os.path.join(SRC, "VERSION"), self.P)
		self.state = os.path.join(self.root, "state")
		self.docs = os.path.join(self.P, "docs")
		os.makedirs(self.docs, exist_ok=True)
		os.makedirs(os.path.join(self.P, ".claude"), exist_ok=True)
		self.ledger = os.path.join(self.docs, "ledger.jsonl")
		self.kit = os.path.join(self.P, "session-master-kit")
		self.env = dict(CLEAN, SESSION_MASTER_WORK_ZONE="off", INVENTED_API_KEY=ENV, CLAUDE_PROJECT_DIR=self.P, CLAUDE_MASTER_DIR=self.state,
		                SESSION_MASTER_DIR=self.state, CLAUDE_SESSION_PID=str(os.getppid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		                MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]", SESSION_MASTER_NO_SERVICES="1", SESSION_MASTER_SERVER="off",
		                MASTER_QUESTIONS_FILE=os.path.join(self.docs, "q.md"), MASTER_TASKS_FILE=os.path.join(self.docs, "t.md"),
		                MASTER_LEDGER_FILE=self.ledger, SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8")

	def code(self, py):
		"""Return Python code that loads the project's kit and ledger modules before running the given code."""
		return ("import sys, os, json, time; sys.path.insert(0, %r); import master as m\nm._submod('ledger')\n"
		        "from smk.upkeep import facts\nfrom smk.ledger import revisions, places\nST = %r\nowner = m.read_lock()\n" % (self.kit, self.state)) + py

	def run(self, *args, py=None, env=None):
		"""Run master.py with ARGS, or the python snippet PY with the kit importable and the facts module ready."""
		options = dict(stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(self.env, **(env or {})), cwd=self.P, timeout=180)
		if not py:
			r = fixture_cli.run([sys.executable, "-I", os.path.join(self.kit, "master.py")] + list(args), **options)
		elif "os._exit" in py:	# a killed run needs a process of its own
			r = subprocess.run([sys.executable, "-I", "-c", self.code(py)], **options)
		else:
			r = fixture_cli.code(self.code(py), [], **options)
		return r.returncode, r.stdout.decode("utf-8", "replace")

	def path(self, *names):
		"""Return a path inside the state folder."""
		return os.path.join(self.state, *names)

	def write(self, name, *rows, mode="w"):
		"""Write or append rows to a state file, as JSON lines unless a row is already text."""
		os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
		if name.startswith("compactions."):
			rows = [dict(dict(session_id="s", event="pre"), **r) if isinstance(r, dict) else r for r in rows]
		if "session-stats" in name:
			seed = dict(provider="local", session="test", start="", model="model", duration_s=0, active_basis="elapsed",
			            active_s=None, requests=0, input=0, cache_read=0, cache_creation=0, output=0, peak_context=0,
			            last_context=0, base_context=0, brief_chars=0, fresh=0, cold_cache_spikes=0, cold_cache_tokens=0)
			rows = [dict(seed, **r) if isinstance(r, dict) else r for r in rows]
		with open(self.path(name), mode, encoding="utf-8") as f:
			f.write("".join((r if isinstance(r, str) else json.dumps(r) + "\n") for r in rows))

	def put(self, name, value, age=3600):
		"""Write a JSON state file and set its modification time back."""
		self.write(name, json.dumps(value))
		os.utime(self.path(name), (time.time() - age,) * 2)

	def rows(self, name, folder=None):
		"""Return the rows of a JSON lines file, or none if it is missing."""
		try:
			with open(os.path.join(folder or self.state, name), encoding="utf-8") as f:
				return [json.loads(line) for line in f if line.strip()]
		except FileNotFoundError:
			return []

	def doc(self, name, folder=None):
		"""Return the content of a JSON file."""
		with open(os.path.join(folder or self.state, name), encoding="utf-8") as f:
			return json.load(f)

	def lines(self):
		"""All ledger lines, sealed parts first."""
		out = []
		history = self.ledger + ".history"
		for name in sorted(os.listdir(history)) if os.path.isdir(history) else []:
			if name.endswith(".jsonl"):
				with open(os.path.join(history, name), "rb") as f:
					out += f.read().splitlines()
		with open(self.ledger, "rb") as f:
			return out + f.read().splitlines()

	def facts(self, kind=None):
		"""The recorded facts, in ledger order."""
		out = []
		for line in self.lines():
			row = json.loads(line)
			if row["op"] == "fact":
				for k, v in row["put"].items():
					if kind in (None, k[2:]):
						assert v.pop("schema") == 1
						item = v.get("row", {})
						if "epoch_seconds" in item:
							item["ts"] = item.pop("epoch_seconds")
						out.append(v)
		return out

	def collect(self, setup="", now="None"):
		"""One collect run; -> (written, left)."""
		rc, out = self.run(py="%s\nprint('RESULT', *facts.collect(ST, owner, %s))" % (setup, now))
		last = [l for l in out.splitlines() if l.startswith("RESULT")]
		ok(rc == 0 and bool(last), "collect runs", out)
		return (int(last[0].split()[1]), last[0].split()[2] == "True") if last else (-1, False)

	def forget(self):
		"""Lose the record of what was read."""
		if os.path.exists(self.path("facts-seen.json")):
			os.remove(self.path("facts-seen.json"))

	def lists(self):
		"""Return the full task and question lists."""
		return self.run("t-list", "--all")[1], self.run("q-list", "--all")[1]


def start(name):
	"""Create a project with a master, one task and one question."""
	p = Project(name)
	rc, out = p.run("claim", "m1")
	ok(rc == 0, "%s: claim" % name, out)
	p.run("t-add", "--title", "one", "first task")
	p.run("q-add", "--title", "a question", "which way?")
	return p


def fill(p):
	"""A state folder with every kind of source; every kind has a secret in a text field."""
	p.run("post", "--from", "agent1", "a message that stays out of the ledger")
	p.write("session-stats.jsonl",
	        {"file": "a.jsonl", "kind": "session", "model": "x", "job": "fix " + ENV, "start": "2026-01-02T10:00", "duration_s": 60,
	         "total_in": 5, "tools": {"Bash": 1}, "biggest": [{"what": "secret text"}]},
	        {"file": "live.jsonl", "kind": "session", "start": time.strftime("%Y-%m-%dT%H:%M", time.gmtime()), "duration_s": 0, "total_in": 1},
	        {"kind": "archive_rollup", "file": "roll", "total_in": 9})
	p.write("compactions.jsonl", {"event": "pre", "ts": OLD, "trigger": GH, "via": MAIL, "kind": KEY,
	                              "provider": "password: " + PASSWORD})
	p.put("general-settings.json", {"semantic_docs": True, "api_key": "plainvalue", "contact": MAIL, "url": FORMS[1], "env": list(FORMS)})
	p.put("command-refusals.json", [{"time": "2026-01-02T10:00:00+00:00", "project_id": "home", "tool": "git", "gate": "write"}] * 2 +
	      [{"time": "2026-01-02T10:00:00+00:00", "project_id": "home", "tool": ENV, "gate": "x"}])
	p.write("guard-savings.jsonl", {"ts": OLD, "guard": "reread", "tokens_saved": 3, "potential_tokens": 7, "event_id": "e1"},
	        {"ts": OLD, "guard": "reread", "tokens_saved": 3, "potential_tokens": 7, "event_id": "e1"},
	        {"ts": OLD + 1, "guard": "reread", "tokens_saved": 4, "potential_usd": 0.5},
	        {"ts": time.time(), "guard": "reread", "tokens_saved": 100}, {"ts": OLD, "guard": ENV})


def texts_of(value):
	"""All texts of a JSON value, keys included."""
	if isinstance(value, str):
		return [value]
	if isinstance(value, dict):
		value = list(value) + list(value.values())
	return [t for v in value for t in texts_of(v)] if isinstance(value, list) else []


def kinds(p):
	"""Count the fact records in the ledger by their key."""
	out = {}
	for line in p.lines():
		row = json.loads(line)
		if row["op"] == "fact":
			for key in row["put"]:
				out[key] = out.get(key, 0) + 1
	return out


# ---- collect: every kind once, masked, lists unchanged ----
p = start("main")
fill(p)
before, count = p.lists(), len(p.lines())
written, left = p.collect()
ok(written > 0 and not left, "the first run takes over what is on disk", (written, left))
got = kinds(p)
ok(set(got) == {"F:" + k for k in ("session", "compaction", "restart", "setting", "refusals", "savings")}, "every kind has its fixed key", got)
ok(all(len(json.loads(l)["put"]) == 1 for l in p.lines() if json.loads(l)["op"] == "fact"), "one fact per line")
ok(len(p.lines()) == count + written, "one revision per fact")
again = p.collect()
ok(again == (0, False) and len(p.lines()) == count + written, "a second run records nothing twice", again)
ok(p.lists() == before, "task and question lists are unchanged", p.lists())


def leaks():
	"""Return which secrets appear in the ledger text or in its facts."""
	text = b"\n".join(p.lines()).decode()
	values = texts_of(p.facts())
	return [i for i, s in enumerate(SECRETS) if s in text or any(s in v for v in values)]


ok(not leaks(), "no secret reaches the ledger", leaks())
ok("stays out of the ledger" not in b"\n".join(p.lines()).decode() and "F:post" not in b"\n".join(p.lines()).decode(), "messages are no facts")
sessions = p.facts("session")
ok([(f["day"], f["row"]["file"]) for f in sessions] == [("2026-01-02", "a.jsonl")], "a session still changing and the roll-up are not recorded", sessions)
ok("tools" not in sessions[0]["row"] and "biggest" not in sessions[0]["row"] and sessions[0]["row"]["total_in"] == 5, "totals only", sessions[0])
refusal = p.facts("refusals")
ok(refusal == [{"day": "2026-01-02", "projects": {"home": {"git|write": 2, "***|x": 1}}}], "a day's refusals, one fact", refusal)
saving = p.facts("savings")
ok(len(saving) == 1 and saving[0]["day"] == "2026-01-02" and set(saving[0]["guards"]) == {"reread", "***"}, "a day's savings, one fact", saving)
one = saving[0]["guards"]["reread"]
ok(one["events"] == 2 and one["tokens_saved"] == 7 and one["potential_tokens"] == 7 and one["potential_usd"] == 0.5,
   "a repeated event once, today not yet", one)
ok([f["row"]["what"] for f in p.facts("restart")] == ["master"], "the claim is a restart", p.facts("restart"))
ok(p.facts("restart")[0]["row"]["fence"] == p.doc("master.json")["fence_token"], "with the fence of that claim", p.facts("restart"))
setting = p.facts("setting")
ok(len(setting) == 1 and setting[0]["row"]["who"] == "unknown" and setting[0]["row"]["value"]["api_key"] == "***" and setting[0]["row"]["value"]["env"] == ["***"] * len(FORMS), "settings by hand", setting)
ok(setting[0]["row"]["ts"] == os.path.getmtime(p.path("general-settings.json")), "with the time of the file", setting)
row = json.loads(p.lines()[-1])
ok(row["by"] == "task-loop" and row["project"] == "home" and row["op"] == "fact", "revision metadata", row)
ok(not any("id" in f for f in p.facts()) and "ids" in p.doc("facts-seen.json") and
   not any(s in json.dumps(p.doc("facts-seen.json")) for s in SECRETS), "no digest or value identifies a fact")

# ---- a source row is recorded once, whatever the environment holds ----
for label, env in (("unset", {"INVENTED_API_KEY": ""}), ("rotated", {"INVENTED_API_KEY": "another-value-123456"})):
	p.forget()
	rc, out = p.run(py="print('RESULT', *facts.collect(ST, owner))", env=env)
	ok("RESULT 0 False" in out and not leaks(), "a variable %s between two runs: nothing written again" % label, (out, leaks()))

# ---- a lost record, a restored or replaced ledger ----
p.forget()
ok(p.collect() == (0, False), "without facts-seen.json the ledger itself is read: nothing twice")
record = p.doc("facts-seen.json")
record["ledger"] = "/elsewhere"
record["ids"]["restart|''|1.0"] = 1
p.put("facts-seen.json", record)
p.collect()
ok("restart|''|1.0" not in p.doc("facts-seen.json")["ids"], "the record of another ledger is not used")
with open(p.ledger, "rb") as f:
	raw = f.read().splitlines(keepends=True)
last_fact = json.loads(raw[-1])["put"]
with open(p.ledger, "wb") as f:
	f.write(b"".join(raw[:-1]))
rc, out = p.run(py="from smk.ledger import database\ndb = revisions.database_for(places.ledger_path())\nprint(db)\ndb and os.path.exists(db) and os.remove(db)")
ok(p.collect() == (1, False) and json.loads(p.lines()[-1])["put"] == last_fact, "a ledger restored to an older one gets the fact again", out)
other = p.doc("facts-seen.json")
other["line"] = "0" * 64
other["ids"]["restart-that-never-was"] = 1
p.put("facts-seen.json", other)
p.write("compactions.jsonl", {"ts": OLD + 1}, mode="a")
ok(p.collect() == (1, False) and "restart-that-never-was" not in p.doc("facts-seen.json")["ids"],
   "another line at the remembered number: the record is made anew from the ledger")

# ---- a cut-off last line that only the database holds ----
with open(p.ledger, "rb") as f:
	raw = f.read()
with open(p.ledger, "wb") as f:
	f.write(raw[:-20])
p.forget()
ok(p.collect() == (0, False), "a line cut off on disk is completed from the database before the search")
with open(p.ledger, "rb") as f:
	ok(f.read() == raw, "the ledger is whole again")

# ---- append-only sources are read on from the last place ----
COUNT = """seen = []
real = facts._new_rows
def read(path, place):
	got = real(path, place)
	seen.append((os.path.basename(path), len(got[0])))
	return got
facts._new_rows = read"""


def read_rows(name):
	"""(rows of source NAME that one collect run read, facts written)."""
	rc, out = p.run(py=COUNT + "\nw = facts.collect(ST, owner)[0]\nprint('READ', dict(seen)[%r], w)" % name)
	last = [l for l in out.splitlines() if l.startswith("READ")]
	ok(rc == 0 and bool(last), "rows read", out)
	return (int(last[0].split()[1]), int(last[0].split()[2])) if last else None


ok(read_rows("compactions.jsonl") == (0, 0), "nothing new: no row read")
whole = json.dumps({"event": "post", "ts": OLD + 5, "session_id": "s"}) + "\n"
p.write("compactions.jsonl", whole[:12], mode="a")
ok(read_rows("compactions.jsonl") == (0, 0), "a half-written line is left")
p.write("compactions.jsonl", whole[12:], mode="a")
ok(read_rows("compactions.jsonl") == (1, 1), "and recorded once it is whole, read alone")
p.write("compactions.jsonl", "\xfe broken\n", "[1]\n", {"event": "no time"}, {"event": "post", "ts": OLD + 6}, {"event": "post", "ts": OLD + 6},
        mode="a")
ok(read_rows("compactions.jsonl") == (3, 1), "broken rows and rows without a time are skipped; one source row once")
p.write("compactions.jsonl", {"event": "post", "ts": OLD + 7})
ok(read_rows("compactions.jsonl") == (1, 1), "a shortened file is read from the start")
p.write("compactions.new", *[{"event": "post", "ts": OLD + 8 + i} for i in range(20)])
os.replace(p.path("compactions.new"), p.path("compactions.jsonl"))
ok(read_rows("compactions.jsonl") == (20, 20), "another file in its place is read from the start")
os.remove(p.path("compactions.jsonl"))
ok(p.collect() == (0, False), "a removed source writes nothing")

# ---- a source that cannot be read, a broken record ----
p.put("refusal-counts.json", {"2026-01-05": 5})
p.write("compactions.jsonl", {"ts": OLD + 40})
rc, out = p.run(py="print('RESULT', *facts.collect(ST, owner))")
ok("RESULT 1 False" in out and "a source was left out (AttributeError" in out, "a broken source leaves the others", out)
os.remove(p.path("refusal-counts.json"))
p.write("guard-savings.jsonl", {"ts": "x"}, {"ts": OLD, "guard": "late", "tokens_saved": 1})
ok(p.collect() == (0, False), "a day once recorded is not written again")
p.put("refusal-counts.json", {"2026-01-02": {"home|git|write": 50}, "2026-01-03": {"other|Bash|size": 1}})
p.put("command-refusals.json", [{"time": "2026-01-03T10:00:00+00:00", "project_id": "other", "tool": "Bash", "gate": "size"},
                                {"time": "2026-01-04T10:00:00+00:00", "project_id": "far", "tool": "git", "gate": "g"},
                                {"time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), "tool": "git", "gate": "g"}])
ok(p.collect() == (2, False) and p.facts("refusals")[-2:] == [{"day": "2026-01-03", "projects": {"other": {"Bash|size": 1}}},
   {"day": "2026-01-04", "projects": {"far": {"git|g": 1}}}], "ended days only, the project of each row", p.facts("refusals"))

# ---- clock set back ----
p.forget()
ok(p.collect(now="time.time() - 10 * 365 * 86400") == (0, False), "a clock set back: nothing twice")
ok(p.collect() == (0, False), "and nothing after it")

# ---- a killed run, two runs at once ----
p.write("compactions.jsonl", *[{"event": "pre", "ts": OLD + 100 + i} for i in range(30)], mode="a")
base = len(p.facts("compaction"))
rc, out = p.run(py="""real = revisions.publish
count = []
def publish(*a, **k):
	real(*a, **k)
	count.append(1)
	if len(count) == 7:
		os._exit(9)
revisions.publish = publish
facts.collect(ST, owner)""")
ok(rc == 9, "a run killed after a write", out)
ok(p.collect() == (23, False), "the next run writes the rest only")


def stamps():
	"""Return the time stamps of the compaction facts."""
	return [f["row"]["ts"] for f in p.facts("compaction")]


ok(len(stamps()) == len(set(stamps())) == base + 30, "no lost and no double fact", (len(stamps()), len(set(stamps()))))
p.write("compactions.jsonl", *[{"event": "pre", "ts": OLD + 200 + i} for i in range(60)], mode="a")
snippet = p.code("facts.CHUNK = 3\nfacts.collect(ST, owner)")
both = [subprocess.Popen([sys.executable, "-I", "-c", snippet], env=p.env, cwd=p.P, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(2)]
outs = [b.communicate(timeout=900)[0].decode() for b in both]
ok(all(b.returncode == 0 for b in both) and len(stamps()) == len(set(stamps())) == base + 90, "two runs at once",
   (len(stamps()), len(set(stamps())), outs))

# ---- both locks are held while a fact is written ----
PROBE = r"""import sys
sys.path.insert(0, sys.argv[1])
import master as m
m._submod('ledger')
from smk.base import platform_compat as PC, side_files
from smk.ledger import places
with open(m.GUARD, "a+") as f:
	print("GUARD", PC.lock_try(f))
try:
	with side_files.lock(places.ledger_path(), 0.2, ".flock"):
		print("LEDGER True")
except Exception:
	print("LEDGER False")
"""
p.write("compactions.jsonl", {"ts": OLD + 290}, mode="a")
rc, out = p.run(py="""import subprocess
real = revisions.publish
def publish(*a, **k):
	print(subprocess.run([sys.executable, '-I', '-c', %r, %r], capture_output=True, text=True).stdout)
	real(*a, **k)
revisions.publish = publish
facts.collect(ST, owner)""" % (PROBE, p.kit))
ok(rc == 0 and "GUARD False" in out and "LEDGER False" in out, "a write holds the guard lock and the ledger lock", out)

# ---- portions, time budget ----
p.write("compactions.jsonl", *[{"event": "pre", "ts": OLD + 300 + i} for i in range(10)], mode="a")
ok(p.collect("facts.CHUNK = 4; facts.BUDGET = 0") == (4, True), "one portion when the time is up, the rest is left")
ok(p.collect("facts.CHUNK = 4") == (6, False), "portions until all are written")
p.write("compactions.jsonl", *[{"event": "pre", "ts": OLD + 350 + i} for i in range(10)], mode="a")
rc, out = p.run(py="""naps = []
facts.time.sleep = naps.append
facts.CHUNK = 4
written = facts.collect(ST, owner)
print('NAPS', written, naps.count(facts.YIELD))""")
ok("NAPS (10, False) 2" in out, "a pause between two portions, none after the last", out)

p.write("compactions.jsonl", *[{"event": "pre", "ts": OLD + 370 + i} for i in range(23)], mode="a")
rc, out = p.run(py="""holds, names = [], []
locked, publish, ident, real = facts._locked, revisions.publish, facts._ident, facts._round
def hold(fn):
	holds.append(0)
	return locked(fn)
def write(*a, **k):
	holds[-1] += 1
	return publish(*a, **k)
def named(kind, fact):
	names.append(kind)
	return ident(kind, fact)
def round_(*a):
	facts._ident = named
	try:
		return real(*a)
	finally:
		facts._ident = ident
facts._locked, revisions.publish, facts._round = hold, write, round_
print('HOLDS', facts.collect(ST, owner), holds, len(names))""")
ok("HOLDS (23, False) [0, 10, 10, 3] " in out, "at most ten facts under one hold of the lock", out)
ok(int(out.split()[-1]) < 60, "a chunk does not look at the facts of the ones before it again", out)

# ---- the loop: interval, news ----
p.write("compactions.jsonl", *[{"event": "pre", "ts": OLD + 400 + i} for i in range(3)], mode="a")
rc, out = p.run(py="""facts.CHUNK, facts.BUDGET = 1, 0
def n():
	return sum(1 for f in open(places.ledger_path(), 'rb').read().splitlines() if b'"op":"fact"' in f)
def add(ts):
	open(os.path.join(ST, 'compactions.jsonl'), 'a').write(json.dumps({"ts": ts, "event": "post", "session_id": "s"}) + '\\n')
base = n()
facts.loop_step(ST, owner, 1000.0); a = n() - base
facts.loop_step(ST, owner, 1001.0); b = n() - base
facts.BUDGET = 60
facts.loop_step(ST, owner, 1002.0); c = n() - base
add(1)
facts.loop_step(ST, owner, 1002.0 + facts.INTERVAL - 1); d = n() - base
facts.loop_step(ST, owner, 1002.0 + facts.INTERVAL); e = n() - base
add(2)
facts.loop_step(ST, owner, 5.0); f = n() - base
print('STEPS', a, b, c, d, e, f)
calls = []
real = facts.collect
facts.collect = lambda *a: calls.append(a) or real(*a)
def step(now):
	del calls[:]
	facts.loop_step(ST, owner, now)
	return len(calls)
T = 5.0
quiet = [step(T + 400), step(T + 401), step(T + 800)]
last = json.load(open(os.path.join(ST, 'facts-time.json')))['time']
add(3)
news = [step(T + 800 + facts.INTERVAL - 1), step(T + 1200), step(T + 1600)]
day = step(T + 90000)
rec = json.load(open(os.path.join(ST, 'facts-time.json')))
json.dump(dict(rec, due=T + 91000), open(os.path.join(ST, 'facts-time.json'), 'w'))
due = [step(T + 90500), step(T + 91000)]
print('QUIET', quiet, last == T + 800, news, day, due)""")
ok("STEPS 1 2 3 3 4 5" in out, "left facts follow at once, else every INTERVAL; a clock set back does not stop it", out)
ok("QUIET [0, 0, 0] True [0, 1, 0] 1 [0, 1]" in out, "a round without news reads nothing; a new source row, day or due time is news", out)

# ---- a secret in a name of a source: still one row ----
p.write("compactions.jsonl", {"ts": 8001, "session_id": "s-hidden-value"})
for expected in (1, 0):
	rc, out = p.run(py="print('RESULT', *facts.collect(ST, owner))", env={"INVENTED_API_KEY": "hidden-value"})
	ok("RESULT %d False" % expected in out, "a session id that holds a variable's value: recorded once (%d)" % expected, out)
p.forget()
rc, out = p.run(py="""calls = []
real = facts._masked
facts._masked = lambda fact: calls.append(1) or real(fact)
print('MASKED', facts.collect(ST, owner), len(calls))""")
ok("MASKED (0, False) 0" in out, "what the ledger holds is not built again", out)

# ---- sessions: one row per session and day ----
s = start("sessions")
NOW = OLD + 10 * 86400	# 2026-01-12 12:00 UTC


def sess(file, start_at, duration, total=1, **more):
	"""Return a session statistics row."""
	return dict({"file": file, "kind": "session", "start": time.strftime("%Y-%m-%dT%H:%M", time.gmtime(start_at)),
	             "duration_s": duration, "total_in": total}, **more)


def days():
	"""Return file, day and input tokens of each session fact."""
	return [(f["row"]["file"], f["day"], f["row"]["total_in"]) for f in s.facts("session")]


rows = [sess("over", NOW - 3 * 86400, 60), sess("active", NOW - 600, 60), sess("ended", NOW - 7 * 3600, 60), sess("later", NOW - 300, 60),
        {"file": "none", "kind": "session", "total_in": 1}]
s.write("session-stats.jsonl", *rows)
s.collect(now=NOW)
ok(sorted(days()) == [("ended", "2026-01-12", 1), ("none", "", 1), ("over", "2026-01-09", 1)], "a day that is over, a session that ended", days())
due = NOW - 540 + 6 * 3600
ok(s.doc("facts-time.json")["due"] == due, "the time the active one ends is kept", s.doc("facts-time.json"))
ok(s.collect(now=NOW + 10) == (0, False) and s.doc("facts-time.json")["due"] == due, "nothing before it")
ok(s.collect(now=due) == (1, False) and days()[-1] == ("active", "2026-01-12", 1), "then it is recorded, the file unchanged", days())
ok(s.collect(now=NOW + 300 - 540 + 6 * 3600 + 60) == (1, False) and days()[-1][0] == "later", "the next one at its own time", days())
s.write("session-stats.jsonl", sess("active", NOW - 600, 30000, total=2))
ok(s.collect(now=NOW - 600 + 30000 + 6 * 3600) == (0, False), "one row per session and day")
# over midnight: 23:00 to 01:00
D = NOW + 86400
s.write("session-stats.jsonl", sess("night", D + 11 * 3600, 7200, total=3))
s.collect(now=D + 13 * 3600 + 300)
ok(days()[-1] == ("night", "2026-01-13", 3), "a session over midnight: the day before is written", days())
count = len(days())
ok(s.collect(now=D + 13 * 3600 + 600) == (0, False), "once")
ok(s.collect(now=D + 86400 + 3600) == (1, False) and days()[-1] == ("night", "2026-01-14", 3), "and its last day when that is over", days())
s.write("session-stats.jsonl", sess("long", NOW, 5 * 86400, total=4))
s.collect(now=NOW + 5 * 86400)
ok([d for d in days() if d[0] == "long"] == [("long", "2026-01-16", 4)], "a session running for days: the day before", days())
# ended yesterday, a few minutes ago: the day is over
s.write("session-stats.jsonl", sess("eve", NOW + 6 * 86400 - 12 * 3600 - 600, 60))
s.collect(now=NOW + 6 * 86400 - 12 * 3600 + 600)
ok(days()[-1] == ("eve", "2026-01-17", 1), "a day that is over, the session still young", days())
# a source that fails half way is read again as a whole
s.write("archive/session-stats-2025-11.jsonl", sess("kept", NOW - 40 * 86400, 60))
s.write("session-stats.jsonl", sess("bad", NOW, "x"))
s.collect(now=NOW + 6 * 86400)
s.write("session-stats.jsonl", sess("mended", NOW, 60))
s.collect(now=NOW + 6 * 86400)
ok(sorted(d[0] for d in days()[-2:]) == ["kept", "mended"], "the archive read before the failure is not lost", days())
os.remove(s.path("archive/session-stats-2025-11.jsonl"))
# unchanged archives are not read again
os.makedirs(s.path("archive"), exist_ok=True)
s.write("archive/session-stats-2025-12.jsonl", sess("arch", NOW - 30 * 86400, 60))
s.write("session-stats.jsonl", sess("arch", NOW - 30 * 86400, 60, total=9), sess("over", NOW - 3 * 86400, 60))
PATHS = """seen = []
real = facts._rows
facts._rows = lambda path: seen.append(os.path.basename(path)) or real(path)
facts.collect(ST, owner, %r)
print('PATHS', seen)"""
rc, out = s.run(py=PATHS % (NOW + 6 * 86400))
ok("PATHS ['session-stats-2025-12.jsonl', 'session-stats.jsonl']" in out and days()[-1] == ("arch", "2025-12-13", 9),
   "an archive is read once; the live file wins", (out, days()))
rc, out = s.run(py=PATHS % (NOW + 6 * 86400 + 1))
ok("PATHS []" in out, "unchanged files are not read", out)
with open(s.path("archive/session-stats-2025-12.jsonl"), "r+") as f:
	text = f.read()
	f.seek(0)
	f.write(text.replace('"total_in": 1', '"total_in": 2'))
os.utime(s.path("archive/session-stats-2025-12.jsonl"), (time.time() + 5,) * 2)
rc, out = s.run(py=PATHS % (NOW + 6 * 86400 + 2))
ok("PATHS ['session-stats-2025-12.jsonl']" in out, "a file changed in place, same size, is read", out)
rc, out = s.run(py=PATHS % (NOW + 7 * 86400))
ok("PATHS ['session-stats.jsonl']" in out, "on a new day only the live one", out)

# the same file name in two projects: two sessions; a row without project_id is one of home
s.write("session-stats.jsonl", sess("same", NOW - 86400, 60, total=1), sess("same", NOW - 86400, 60, total=2, project_id="other"))
ok(s.collect(now=NOW + 7 * 86400) == (2, False) and sorted(days()[-2:]) == [("same", "2026-01-11", 1), ("same", "2026-01-11", 2)],
   "two projects with one file name: both recorded", days())
s.write("session-stats.jsonl", sess("same", NOW - 86400, 60, total=3, project_id="home"))
ok(s.collect(now=NOW + 7 * 86400 + 1) == (0, False), "no project_id counts as home")
s.write("session-stats.jsonl", sess("same", NOW, 60, total=3, project_id="home"))
ok(s.collect(now=NOW + 7 * 86400 + 1) == (1, False), "its next day")
out_dir = os.path.join(s.root, "out")
rc, out = s.run("state-rebuild", "--to", out_dir)
got = sorted(r["total_in"] for r in s.rows("session-stats.jsonl", out_dir) if r["file"] == "same")
ok(rc == 0 and got == [2, 3], "both are rebuilt, the last day of home wins", (out, got))
# file names and project keys that hold variables' values: masked alike in the ledger, still two sessions each
two = {"INVENTED_API_KEY": "hidden-value", "INVENTED_TOKEN": "other-hidden"}
for label, pair in (("file names", [sess(v + ".jsonl", NOW - 86400, 60) for v in two.values()]),
                    ("project keys", [sess("keyed", NOW - 86400, 60, project_id=v) for v in two.values()])):
	s.write("session-stats.jsonl", *pair)
	s.forget()
	rc, out = s.run(py="print('RESULT', *facts.collect(ST, owner, %r))" % (NOW + 7 * 86400 + 2), env=two)
	ok("RESULT 2 False" in out, label + " that hold a variable's value: both recorded", out)

# ---- rows of two sessions at the same time ----
for name, kind in (("compactions.jsonl", "compaction"), ("restarts.jsonl", "restart")):
	field = "name" if kind == "restart" else "session_id"
	other = dict(what="master", pid=2) if kind == "restart" else {}
	s.write(name, {"ts": 77, field: "s-one", **other}, {"ts": 77, field: "s-two", **other}, mode="a")
	s.collect(now=NOW + 7 * 86400 + 10)
	got = sorted(f["row"][field] for f in s.facts(kind) if f["row"]["ts"] == 77)
	ok(got == ["s-one", "s-two"], kind + ": two sessions at one time, both recorded", got)

# ---- the value of a URL with a password, whatever the variable's name ----
url = "db://user:" + "pw9xyz12" + "@host/x"
s.write("compactions.jsonl", {"ts": 78, "trigger": urllib.parse.quote(url, safe="")}, mode="a")
s.run(py="facts.collect(ST, owner, %r)" % (NOW + 7 * 86400 + 20), env={"INVENTED_PLACE": url})
got = [f["row"]["trigger"] for f in s.facts("compaction") if f["row"]["ts"] == 78]
ok(got == ["***"], "the variable's value is masked, also URL-encoded", got)

# ---- savings: the rows of today are read again ----
s.write("guard-savings.jsonl", {"ts": NOW - 86400, "guard": "a", "tokens_saved": 1}, {"ts": NOW, "guard": "a", "tokens_saved": 2},
        {"ts": NOW - 86400, "guard": "a", "tokens_saved": 4})
s.forget()
s.collect(now=NOW + 1)
s.write("guard-savings.jsonl", {"ts": NOW + 2, "guard": "a", "tokens_saved": 8}, mode="a")
s.collect(now=NOW + 3)
s.collect(now=NOW + 86400)
got = [(f["day"], f["guards"]["a"]["events"], f["guards"]["a"]["tokens_saved"]) for f in s.facts("savings")]
ok(got == [("2026-01-11", 2, 5), ("2026-01-12", 2, 10)], "each day's sums once, when it is over", got)
s.write("guard-savings.jsonl", {"ts": NOW + 86400, "guard": "a"}, mode="a")
s.collect(now=NOW + 86400 + 1)
rc, out = s.run(py="""real = facts._new_rows
def read(path, place):
	got = real(path, place)
	if path.endswith('guard-savings.jsonl'):
		print('SAVINGS', len(got[0]))
	return got
facts._new_rows = read
facts.collect(ST, owner, %r)""" % (NOW + 86400 + 2))
ok("SAVINGS 1" in out, "the rows of ended days are not read again", out)

# ---- only the master, never a new ledger, the checks of a ledger write ----
p.write("compactions.jsonl", {"ts": 33}, mode="a")
count = len(p.lines())
rc, out = p.run(py="facts.collect(ST, dict(owner, fence_token=owner['fence_token'] + 1))")
ok(rc != 0 and "BLOCKED" in out and len(p.lines()) == count, "a former master writes nothing", (rc, out, len(p.lines()) - count))
rc, out = p.run(py="print(facts.collect(ST, owner))", env={"MASTER_LEDGER_FILE": os.path.join(p.docs, "none.jsonl")})
ok("(0, False)" in out and not os.path.exists(os.path.join(p.docs, "none.jsonl")), "facts never start a ledger", out)
rc, out = p.run(py="places.ledger_mode = lambda: (_ for _ in ()).throw(RuntimeError('upgrade first'))\nfacts.collect(ST, owner)")
ok("upgrade first" in out and len(p.lines()) == count, "the checks of a ledger write apply", out)
os.makedirs(os.path.join(p.P, "tests"), exist_ok=True)
open(os.path.join(p.P, "tests", "test-kit.sh"), "a").close()
kit_env = {"MASTER_LEDGER_FILE": "", "SESSION_MASTER_KIT_LEDGER_OK": ""}
rc, out = p.run(py="os.makedirs(os.path.dirname(places.ledger_path()), exist_ok=True)\nopen(places.ledger_path(), 'a').close()\nfacts.collect(ST, owner)",
                env=kit_env)
ok(rc != 0 and "source checkout" in out, "no facts into the ledger of a kit checkout", out)

# ---- the task loop ----
rc, out = p.run(py="""m._submod('maintenance').loop_step(now=1000010000.0)
open(os.path.join(ST, 'compactions.jsonl'), 'a').write(json.dumps({"ts": 4, "event": "post", "session_id": "s"}) + '\\n')
m._submod('maintenance').loop_step(now=1000020000.0)""")
loops = [f["row"] for f in p.facts("restart") if f["row"]["what"] == "task-loop"]
noted = [r for r in p.rows("restarts.jsonl") if r["what"] == "task-loop"]
ok(rc == 0 and len(noted) == 1 and noted[0]["fence"] == p.doc("master.json")["fence_token"] and len(loops) == 1,
   "the task loop notes its start once and collects", (out, noted, loops))
ok(p.facts("compaction")[-1]["row"]["ts"] == 4, "its later rounds collect")
for raised in ("ValueError('boom')", "SystemExit(3)"):
	rc, out = p.run(py="""def fail(*a):
	raise %s
facts.loop_step = fail
m._submod('maintenance').loop_step(now=1000030000.0)
print('ROUND DONE')""" % raised)
	ok(rc == 0 and "facts: not collected" in out and "ROUND DONE" in out, "%s never stops the loop's round" % raised, out)

# ---- the daily refusal counter ----
rc, out = p.run(py="""import run_history as h
for i in range(h.HISTORY_LIMIT + 5):
	h.record_refusal(m.P, ST, {"tool_name": "Write", "project_id": "home"}, "size")""")
today = time.strftime("%Y-%m-%d", time.gmtime())
counts = p.doc("refusal-counts.json")
ok(rc == 0 and counts.get(today, {}).get("home|Write|size") == 255 and len(p.doc("command-refusals.json")) == 250,
   "the counter holds every refusal of the day", (out, counts))
p.put("refusal-counts.json", {"2000-01-%02d" % i: {"a|b|c": 1} for i in range(1, 32)})
p.run(py="""import run_history as h
h.record_refusal(m.P, ST, {"tool_name": "Write", "project_id": "home"}, "size")""")
kept = sorted(p.doc("refusal-counts.json"))
ok(len(kept) == 31 and kept[0] == "2000-01-02" and kept[-1] == today, "the counter keeps a month", kept)

# ---- the small source files ----
rc, out = p.run(py="""facts.note(os.path.join(ST, 'master.json'), 'note.jsonl', {'a': 1})
facts.note(ST, 'note.jsonl', {'a': object()})
facts.note(ST, 'note.jsonl', {'a': 10 ** 5000})
facts.note(ST, 'note.jsonl', {'what': %r})
open(os.path.join(ST, 'by-hand.json'), 'w').write('{"a": 1}')
facts.note_setting(ST, 'by-hand.json')
facts.note_setting(ST, 'absent.json')
print('NOTED')""" % ("x " + ENV))
ok(rc == 0 and "NOTED" in out, "a note never fails the caller", out)
ok(p.rows("note.jsonl")[0]["what"] == "x ***", "and is masked", p.rows("note.jsonl"))
ok([(r["file"], r["who"]) for r in p.rows("setting-changes.jsonl")] == [("by-hand.json", "unknown")], "a change without a name", p.rows("setting-changes.jsonl"))
p.collect()

# ---- settings ----
os.remove(p.path("setting-changes.jsonl"))
rc, out = p.run(py="""import dashboard as d
d._save_general_settings(semantic_docs=False)
from smk.dashboard import api_views
api_views.patch_view_settings(None, {"theme": "dark"})
from smk.pluginhost import loader
from smk.upkeep import nudges
assert d._save_general_settings(nudge_rows=nudges.editor_rows(m.CONFIG, {}, loader.loop_intervals()))[0]
assert d._save_role_limits("claude", {"master": 200000})[0]
""")
changes = p.rows("setting-changes.jsonl")
ok([(r["file"], r["who"]) for r in changes] == [("general-settings.json", "dashboard"), ("dashboard-view-settings.json", "dashboard"),
   ("general-settings.json", "dashboard"), ("general-settings.json", "dashboard")], "every dashboard save is noted with who", (out, changes))
rc, out = p.run(py="""from smk.cli import context_tune
class T:
	ROLE_LABELS = {"master": "master"}
	TUNED_ROLES = ("master",)
	def apply_role_limits(*a):
		return None
context_tune._context_tune_apply(T, {"providers": {"claude": {"master": {"recommended": 190000}}}}, "claude:master", False)""")
changes = p.rows("setting-changes.jsonl")
ok(len(changes) == 5 and changes[-1]["who"] == "m1" and changes[-1]["epoch_seconds"] > OLD, "a change on the command line names the master", changes)
p.write("setting-changes.jsonl", {"file": "master.json", "who": "x", "value": {}, "ts": 5.0}, {"file": "general-settings.json", "ts": 6.0},
        {"file": "general-settings.json", "who": "x", "value": {"api_key": "plainvalue"}, "ts": 7.0}, mode="a")
count = len(p.facts("setting"))
p.collect(now="time.time() + 100")
new = p.facts("setting")[count:]
ok([f["row"]["who"] for f in new] == ["dashboard"] * 4 + ["m1", "x"], "the noted changes and nothing else: the notes cover the files", new)
ok(new[-1]["row"]["value"] == {"api_key": "***"}, "a change row is masked again", new[-1])
p.forget()
ok(p.collect(now="time.time() + 100") == (0, False), "settings as recorded: nothing more, also without the record")
p.put("general-settings.json", {"by": "hand"}, age=0)
ok(p.collect() == (0, False), "a file just written waits for its note")
changed = os.path.getmtime(p.path("general-settings.json"))
first = min(changed, os.path.getmtime(p.path("dashboard-view-settings.json")))
ok(p.doc("facts-time.json")["due"] == first + 60, "and is looked at again then", p.doc("facts-time.json"))
got = p.collect(now="%r" % (changed + 60))
ok(got == (1, False) and p.facts("setting")[-1]["row"]["value"] == {"by": "hand"}, "then the change by hand is recorded", (got, p.facts("setting")[-3:]))
stamp = p.facts("setting")[-1]["row"]["ts"]
os.utime(p.path("general-settings.json"), (stamp - 0.5,) * 2)
ok(p.collect(now="time.time() + 100") == (0, False), "a note just after the file's time covers it")
os.utime(p.path("general-settings.json"), (stamp + 0.5,) * 2)
ok(p.collect(now="time.time() + 100") == (1, False), "a change just after a record is a new one")
os.utime(p.path("general-settings.json"), (stamp - 100,) * 2)
ok(p.collect(now="time.time() + 100") == (1, False), "a file time well before the last record: not covered by it")
os.utime(p.path("general-settings.json"), (time.time() + 1000,) * 2)
ok(p.collect() == (1, False), "a file time in the future does not wait")

# ---- server: restart row ----
rc, out = p.run(py="""import contextlib
import dashboard as d
from smk.dashboard import embedding_queue, server
class Server:
	server_port = 18999
	serve_forever = server_close = drain = lambda self, timeout=5: None
server._bind_server = lambda *a, **k: Server()	# no listener: tests/integration/live_server_restart_row.py has the real one
embedding_queue.running = contextlib.nullcontext
server.serve(18999)
print('PID', os.getpid())""", env={"SESSION_MASTER_DASHBOARD_AUTO_RESTART": "0"})
pid = [int(l.split()[1]) for l in out.splitlines() if l.startswith("PID ")]
noted = [r for r in p.rows("restarts.jsonl") if r["what"] == "server"]
ok(rc == 0 and len(noted) == 1 and noted[0]["port"] == 18999 and [noted[0]["pid"]] == pid, "the server start is a restart", (out, noted))


# ---- rebuild: across a part boundary, row by row ----
def stats(q, folder, *args):
	"""Run the session statistics script against a state folder and return exit code and output."""
	r = subprocess.run([sys.executable, "-I", os.path.join(q.kit, "session-stats.py")] + list(args), capture_output=True, text=True,
	                   env=dict(q.env, CLAUDE_MASTER_DIR=folder, SESSION_MASTER_DIR=folder), cwd=q.P, timeout=900)
	return r.returncode, r.stdout + r.stderr


def rebuild_check(name, segment):
	"""Collected facts are not doubled and survive rebuilding, with or without several ledger parts."""
	q = start(name)
	fill(q)
	q.write("session-stats.jsonl", sess("sub.jsonl", OLD, 60, total=7, kind="agent t9", model="y", requests=2, input=1, cache_read=1,
	        cache_creation=1, output=1, peak_context=5, last_context=5, base_context=2), mode="a")
	seg = "revisions.SEGMENT_BYTES = %d" % segment if segment else ""
	q.collect(seg)
	q.write("session-stats.jsonl", sess("a.jsonl", OLD + 86400, 60, total=8, job="fix " + ENV, started="2026-01-01T10:00:05", model="x", requests=3, input=1, cache_read=1,
	        cache_creation=1, output=1, peak_context=5, last_context=5, base_context=2))
	q.put("general-settings.json", {"semantic_docs": False, "api_key": "plainvalue"})
	q.put("dashboard-view-settings.json", {"theme": "dark"})
	q.collect(seg)
	if segment:
		ok(len([n for n in os.listdir(q.ledger + ".history") if n.endswith(".jsonl")]) >= 2, name + ": the facts cross part boundaries", os.listdir(q.ledger + ".history"))
		ok(q.collect(seg) == (0, False), name + ": nothing twice across parts")
		q.forget()
		ok(q.collect(seg) == (0, False), name + ": nothing twice after the record is lost")
		snap = sorted(n for n in os.listdir(q.ledger + ".history") if n.endswith(".snapshot"))[-1]
		with open(os.path.join(q.ledger + ".history", snap), "rb") as f:
			held = [k for k in json.loads(f.read().split(b"\n", 1)[1])["values"] if k.startswith("F:")]
		ok(len(held) == len(set(held)) <= 6 and held, name + ": a snapshot holds one fact per kind", held)
	lists = q.lists()
	copy = os.path.join(q.root, "copy")
	shutil.copytree(q.state, copy)
	out_dir = os.path.join(q.root, "out")
	rc, out = q.run("state-rebuild", "--to", out_dir)
	ok(rc == 0 and "state-rebuild: wrote" in out and "inbox is not rebuilt" in out, name + ": rebuild while the master runs", out)
	ok(not any(os.path.exists(os.path.join(out_dir, n)) for n in ("master.json", "procs.json", "master-inbox.jsonl")),
	   name + ": lock, process list and inbox start empty", os.listdir(out_dir))
	got = q.rows("session-stats.jsonl", out_dir)
	ok(sorted((r["file"], r["total_in"]) for r in got) == [("a.jsonl", 8), ("sub.jsonl", 7)], name + ": one row per session, the last day wins", got)
	ok([r["job"] for r in got if r["file"] == "a.jsonl"] == ["fix ***"], name + ": a job name is masked", got)
	ok([r.get("started") for r in got if r["file"] == "a.jsonl"] == ["2026-01-01T10:00:05"], name + ": the start keeps its seconds", got)
	ok(q.rows("compactions.jsonl", out_dir) == [dict(schema=1, epoch_seconds=OLD, session_id="s", event="pre", trigger="***", via="***",
	   kind="***", provider="password: ***")], name + ": compactions", q.rows("compactions.jsonl", out_dir))
	ok(q.rows("restarts.jsonl", out_dir) == q.rows("restarts.jsonl", copy), name + ": restarts")
	ok(q.doc("general-settings.json", out_dir) == {"schema": 1, "semantic_docs": False, "api_key": "***"} and
	   q.doc("dashboard-view-settings.json", out_dir) == {"schema": 1, "theme": "dark"}, name + ": the last settings")
	ok([r["file"] for r in q.rows("setting-changes.jsonl", out_dir)].count("general-settings.json") == 2, name + ": the setting history")
	ok(q.doc("refusal-counts.json", out_dir) == {"2026-01-02": {"home|git|write": 2, "home|***|x": 1}}, name + ": daily refusals")
	daily = q.rows("savings-daily.jsonl", out_dir)
	ok([(d["day"], g) for d in daily for g in d["guards"]] == [("2026-01-02", "reread"), ("2026-01-02", "***")] and daily[0]["guards"]["reread"]["events"] == 2
	   and daily[0]["guards"]["reread"]["tokens_saved"] == 7, name + ": daily savings", daily)
	for args, want in ((("summary",), "transcripts 2:"), (("daily", "--days", "100000"), "2026-01-02 fresh"), (("agent-tokens", "t9"), " y"),
	                   (("brief",), "no transcript found"), (("record",), "no transcript found"), (("backfill",), "no transcript found")):
		rc, out = stats(q, out_dir, *args)
		ok(rc == 0 and want in out, name + ": session-stats %s on the rebuilt rows" % args[0], out)
	ok(q.lists() == lists, name + ": task and question lists", q.lists())
	# the rebuilt folder as the state folder: its files are recorded already
	shutil.copytree(out_dir, q.state, dirs_exist_ok=True)
	q.forget()
	count = len(q.facts())
	q.collect(seg)
	ok(q.facts()[count:] == [], name + ": rebuilt files record nothing again", q.facts()[count:])
	rc, out = q.run("state-rebuild", "--to", out_dir)
	ok(rc != 0 and "is not empty. Nothing written" in out, name + ": a folder with files is kept as it is", out)


rebuild_check("rebuild", 0)
rebuild_check("parts", 1500)

# ---- commands ----
q = start("cli")
empty = os.path.join(q.root, "empty")
rc, out = q.run("state-rebuild", "--to", empty)
ok(rc == 0 and "holds no facts; nothing written" in out and not os.path.exists(empty), "a ledger without facts", out)
q.write("compactions.jsonl", {"ts": OLD})
q.collect()
for bad in ([], ["--to"], ["--to", ""], ["elsewhere"], ["--to", "a", "b"], ["--anything", empty], ["--force"], ["--to", empty, "--force"]):
	rc, out = q.run("state-rebuild", *bad)
	ok(rc != 0 and "missing or wrong arguments. Try: master.py help state-rebuild" in out, "usage of state-rebuild %s" % bad, out)
os.makedirs(empty)
rc, out = q.run("state-rebuild", "--to", empty)
ok(rc == 0 and os.path.exists(os.path.join(empty, "compactions.jsonl")), "an empty folder", out)
link = os.path.join(q.root, "link")
os.symlink(q.state, link)
before = sorted(os.listdir(q.state))
for target in (q.state, link):
	rc, out = q.run("state-rebuild", "--to", target)
	ok(rc != 0 and "is the live state folder" in out and sorted(os.listdir(q.state)) == before, "never the state folder: %s" % target, out)
os.rename(q.state, q.state + ".away")
rc, out = q.run("state-rebuild", "--to", q.state)
ok(rc != 0 and "is the live state folder" in out, "also while it does not exist", out)
os.rename(q.state + ".away", q.state)
if os.path.exists(q.state.upper()):	# a file system that ignores letter case
	rc, out = q.run("state-rebuild", "--to", q.state.upper())
	ok(rc != 0 and "is the live state folder" in out, "the state folder written in another case", out)
plain = os.path.join(q.root, "plain")
open(plain, "w").close()
for target in (plain, os.path.join(plain, "below")):
	rc, out = q.run("state-rebuild", "--to", target)
	ok(rc != 0 and "cannot be used as the folder" in out and "Traceback" not in out, "a file is no folder: %s" % target, out)
rc, out = q.run("help", "state-rebuild")
ok(rc == 0 and "masked by pattern" in out, "help", out)

# ---- the values of variables with secret names ----
rc, out = q.run(py=r"""names = ["KEY", "my_token", "A_SECRET_B", "DB_PASSWORD", "PASSWD_2", "DB_PASS", "CREDENTIAL", "GCP_CREDENTIALS", "GH_PAT",
         "APIKEY", "AWS_ACCESS_KEY_ID"]
names += ["CREDENTIALS", "AWS_SECRETKEY", "APITOKEN", "AUTHTOKEN", "MY_ACCESSKEY", "PRIVATEKEY", "PGPASSWORD", "DB_PWD", "MYSQL_PWD",
          "PASSPHRASE", "SSHPASS", "DB_PW", "API_KEYS", "TOKENS", "APP_SECRETS", "OLD_PASSWORDS", "MAX_KEY"]
others = ["MAX_TOKENS", "PWDX", "PATH_X", "KEYBOARD_LAYOUT", "SSH_AUTH_SOCK", "MY_KEYBINDINGS", "MONKEY", "PASSAGE", "PATTERN"]
os.environ.pop("INVENTED_API_KEY")
for i, n in enumerate(names + others):
	os.environ[n] = "value-%02d-zz" % i
os.environ["SHORT_KEY"] = "abc1234"
os.environ["EIGHT_KEY"] = "abc12345"
os.environ["LONG_KEY"] = "abc12345-longer"
os.environ["ODD_KEY"] = "odd value \udcff"
hit = [facts.mask("a value-%02d-zz b" % i) == "a *** b" for i in range(len(names + others))]
print(json.dumps([hit, len(names), facts.mask("abc1234 abc12345 abc12345-longer"), facts.mask("x odd value ? y"),
                  facts.mask({"odd value ?": ["value-00-zz"]})]))""")
ok(rc == 0, "the values of the environment are read", out)
hit, named, short, odd, nested = json.loads(out.strip().splitlines()[-1])
ok(hit == [True] * named + [False] * (len(hit) - named), "secret names by whole words", hit)
ok(short == "abc1234 *** ***", "from 8 characters on, the longest first", short)
ok(odd == "x *** y" and nested == {"***": ["***"]}, "odd values, keys and nested texts", (odd, nested))

# ---- the mask ----
rc, out = q.run(py=r"""A = "A1b2C3d4" * 5
cases = ["sk-" + "ant-api03-" + A, "gh" + "p_" + A, "github" + "_pat_" + A, "gl" + "pat-" + A, "AI" + "za" + A, "ya29." + A, "AK" + "IA" + "ABCDEFGH12345678",
         "xox" + "b-12345678-" + A, "h" + "f_" + A, "np" + "m_" + A, "sk" + "_live_" + A, "ey" + "J" + A + "." + A + "." + A]
out = {"token %d" % i: facts.mask("a " + c + " b") for i, c in enumerate(cases)}
texts = {"bearer": "Authorization: Bearer abc.def-123456789012", "url": "see https://bob:pw12345@host.example/x", "assign": "PASSWORD=abc123 and x",
         "quoted": '"client_secret": "a b c"', "env": "MY_API_KEY = k9k9k9", "prose": "the password is swordfish now", "flag": "run --token abc123 now",
         "block": "-----BEGIN RSA PRIVATE " + "KEY-----\nMIIabc\n-----END RSA PRIVATE " + "KEY-----\nafter", "cut": "-----BEGIN PRIVATE " + "KEY-----\nMIIabc",
         "mail": "write a.b+c@mail.example.co.uk please", "plain": "tokens: 105k, a basic understanding of the token count, T12 done"}
texts.update({"semi": "password=ab;pwZz81kd next", "comma": "password: ab,pwZz81kd next", "paren": "secret=ab)pwZz81kd next",
              "brace": "token=ab}pwZz81kd] next", "half": "password=***;pwZz81kd next", "open": 'password="pwZz 81kd',
              "after": "secret='a b'pwZz81kd next", "escaped": r'title {\"password\":\"pw Zz81kd\"} end', "twice": r'{\\\"token\\\": \\\"pwZz81kd\\\"}',
              "open escaped": r'{\"token\": \"pw Zz81kd', "flagged": "x --token=ab;cd y", "flag semi": "run --password ab;cd now",
              "flag flag": "run --token --verbose", "glued": "MYTOKEN=abc123 and PGPASSWORD=xyz", "key2": "secretkey=abc SECRET_KEY: abc"})
out.update({k: facts.mask(v) for k, v in texts.items()})
again = {k: facts.mask(v) == v for k, v in out.items()}
out["value"] = facts.mask({"password": "x y", "tokens": "many", MAIL: [float("inf"), float("nan"), 1.5, "\udcff"], "secret": "", "token": 5})
print(json.dumps([out, again]))""".replace("MAIL:", repr(MAIL) + ":"))
ok(rc == 0, "the mask runs", out)
out, again = json.loads(out.strip().splitlines()[-1])
ok(all(v == "a *** b" for k, v in out.items() if k.startswith("token ")), "keys and tokens of the usual forms", out)
want = {"bearer": "Authorization: Bearer ***", "url": "see https://***@host.example/x", "assign": "PASSWORD=*** and x", "quoted": '"client_secret": ***',
        "env": "MY_API_KEY = ***", "prose": "the password is *** now", "flag": "run --token *** now", "block": "***\nafter", "cut": "***",
        "mail": "write *** please",
        "semi": "password=*** next", "comma": "password: *** next", "paren": "secret=*** next", "brace": "token=*** next", "half": "password=*** next",
        "open": "password=***", "after": "secret=*** next", "escaped": 'title {\\"password\\":*** end', "flagged": "x --token=*** y",
        "flag semi": "run --password *** now", "flag flag": "run --token --verbose", "glued": "MYTOKEN=*** and PGPASSWORD=***",
        "key2": "secretkey=*** SECRET_KEY: ***", "plain": "tokens: 105k, a basic understanding of the token count, T12 done"}
for k, v in want.items():
	ok(out[k] == v, "mask: %s" % k, out[k])
ok("Zz81kd" not in out["twice"] + out["open escaped"], "escaped quotes", (out["twice"], out["open escaped"]))
ok(all(again.values()), "masking twice changes nothing", again)
ok(out["value"] == {"password": "***", "tokens": "many", "***": [None, None, 1.5, "?"], "secret": "", "token": 5}, "secret names, odd values", out["value"])

# ---- the sources are read while no lock is held ----
u = start("unlocked")
u.write("compactions.jsonl", {"session_id": "s1", "ts": OLD})
WRAP = """from smk.base import platform_compat as PC
from smk.ledger import store
sf, real, calls = PC.state_files(), facts.gather, []
def gather(state, now, seen):
	calls.append(1)
	print('HELD', sf.lock_info(m.GUARD) is not None, sf.lock_info(store._ledger_flock_path()) is not None)
	if len(calls) == 1 and OTHER:	# another run reads the sources on in between
		moved = dict(places={'another': 1}) if OTHER == 'cursor' else dict(day='1999-01-01')	# 'cursor': only a source moved on
		sf.write_json(os.path.join(state, facts.SEEN), dict(facts._empty(places.ledger_path()), **moved))
	return real(state, now, seen)
facts.gather = gather
done = facts.collect(ST, owner)
print('CALLS', len(calls))"""
for other in (False, True, "cursor"):
	u.forget()
	rc, out = u.run(py="OTHER = %r\n%s" % (other, WRAP))
	held = [l for l in out.splitlines() if l.startswith("HELD")]
	ok(rc == 0 and bool(held) and set(held) == {"HELD False False"}, "the guard and the ledger lock are free while the sources are read", out)
	ok("CALLS %d" % (2 if other else 1) in out.splitlines(), "sources that another run has read on are read again", out)

print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
