"""Shared fixture for the dashboard data-correctness tests (any OS, Python 3.12+, stdlib only).

Builds an isolated project in a temporary folder: a copy of the kit (without plugins and without the project config, which is
replaced by a fixed one), a state folder of its own and KNOWN inputs: tasks in every state with token and spend events,
questions of two projects, session-stats rows, a token ledger, a process registry, a SQLite database with query metrics.
`snapshot()` is `dashboard.py --json`, `api(path)` is a GET of `/api/v2` + path through the handler in memory. Imported by tests/default/test-kit-dash-data-*.py."""
import atexit
from contextlib import nullcontext
import datetime
import json
import os
import shutil
import io
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error

import fixture_cli

os.environ.setdefault("SESSION_MASTER_SERVER", "off")	# writes run in-process; the server checks turn it on for their own copy

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="kitdashdata-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "fixproj")
KIT = os.path.join(PROJ, "session-master-kit")
STATE = os.path.join(TMP, "state")
DOCS = os.path.join(TMP, "docs")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, SESSION_MASTER_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE,
           CLAUDE_SESSION_PID=str(os.getppid()), SESSION_MASTER_PROVIDER="claude", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1",
           MASTER_QUESTIONS_FILE=os.path.join(DOCS, "q.md"), MASTER_TASKS_FILE=os.path.join(DOCS, "t.md"),
           MASTER_LEDGER_FILE=os.path.join(DOCS, "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
           SMK_QUOTA_CACHE_ONLY="1", SMK_NO_TOOL_HINTS="1", SESSION_MASTER_NO_TASK_LOOP="1", PYTHONIOENCODING="utf-8")
# No detached task loop: the claim of the fixture would start one, and every 60 s it writes state and ledger files under a running test.
ENV.update(HOME=os.path.join(TMP, "home"), USERPROFILE=os.path.join(TMP, "home"), CODEX_HOME=os.path.join(TMP, "home", ".codex"),
           SESSION_MASTER_STATE_ROOT="", SESSION_MASTER_RAG_DIR="")	# no machine state
for _k in ("MASTER_TASK_PROJECT", "CLAUDE_RAG_DIR"):
	ENV.pop(_k, None)
MASTER = os.path.join(KIT, "master.py")
DASH = os.path.join(KIT, "dashboard.py")
NOW = time.time()
CONFIG = {"project_name": None, "provider_quotas": {"budgets": {"claude": {"weekly_token_budget": 10000000}}},
          "context_tuning": {"enabled": True}}
TUNED = {"computed": "2026-12-14 10:00:00", "models": {"claude-opus-5-5": {"provider": "claude", "hard": 180000, "soft": 120000, "previous": 200000}}}


def utc(offset_s):
	"""Naive UTC ISO minute-precision timestamp of NOW + OFFSET_S (the format of session-stats rows)."""
	return datetime.datetime.utcfromtimestamp(NOW + offset_s).strftime("%Y-%m-%dT%H:%M")


def cli(*args, check=False):
	"""Run master.py ARGS in the fixture project; return (exit code, stdout + stderr)."""
	# The fixture uses the caller's process identity for the dashboard's simulated live worker.
	# A master estimate must run outside that worker's process ancestry.
	scope = nullcontext()
	path = os.path.join(STATE, "procs.json")
	if args and args[0] == "t-est" and os.path.isfile(path):
		with open(path, encoding="utf-8") as f:
			entries = json.load(f)
		for entry in entries:
			if entry.get("agent") == "t9-running-job":
				entry.pop("worker_pid", None)
				entry.pop("worker_lstart", None)
		scope = changed_files({path: json.dumps(entries)})
	with scope:
		if args and args[0] in ("q-reply", "q-write", "q-reopen", "q-handled", "q-done"):	# a master reads a question before it writes
			for number in str(args[1]).split(","):
				fixture_cli.run([sys.executable, "-I", MASTER, "q-show", number], capture_output=True, env=ENV, cwd=PROJ, timeout=600)
		r = fixture_cli.run([sys.executable, "-I", MASTER] + [str(a) for a in args], capture_output=True, env=ENV, cwd=PROJ, timeout=600)
	out = (r.stdout + r.stderr).decode("utf-8", "replace").replace("\r\n", "\n")	# Windows consoles end lines with CR LF
	if check and r.returncode:
		raise RuntimeError("master.py %s failed: %s" % (" ".join(map(str, args)), out))
	return r.returncode, out


_ASK = ("import sys; sys.path.insert(0, sys.argv[1]); import master; "
        "print('Q%s saved' % master._submod('ledger').chat_write('ask', None, sys.argv[2], sys.argv[3] or None, topic=sys.argv[4] or None))")


def ask(text, project="", topic=""):
	"""Start an author question in a separate process, as the dashboard does; return (exit code, output)."""
	r = fixture_cli.run([sys.executable, "-I", "-c", _ASK, KIT, text, project, topic], capture_output=True, env=ENV, cwd=PROJ, timeout=600)
	out = (r.stdout + r.stderr).decode("utf-8", "replace")
	if r.returncode:
		raise RuntimeError("author question failed: " + out)
	return r.returncode, out


def write_jsonl(path, rows):
	"""Write ROWS as a JSONL file (creating the folder)."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write("".join(json.dumps(r) + "\n" for r in rows))
	if os.path.abspath(path) == os.path.abspath(ENV["MASTER_LEDGER_FILE"]):
		import kit as tkit
		tkit.drop_ledger_database(state=STATE)	# a rewritten ledger file is accepted as it is: the next command rebuilds the database


def session_row(session, kind, model, start_off, fresh, total_in=None, provider="claude", **extra):
	"""One session-stats.jsonl row started START_OFF seconds from now (negative = past); FRESH output+input tokens, TOTAL_IN input incl. cache."""
	row = {"session": session, "file": session + ".jsonl", "provider": provider, "kind": kind, "model": model, "start": utc(start_off),
	       "duration_s": 600, "requests": 10, "input": 0, "cache_read": 0, "cache_creation": 0, "output": fresh, "fresh": fresh,
	       "total_in": total_in if total_in is not None else fresh, "peak_context": 50000, "last_context": 40000}
	row.update(extra)
	return row


def stats_rows():
	"""The session-stats rows of the fixture: master session (-1 h), agents -30 min and -15 min, a RUNNING agent job (-5 min),
	an agent 3 days ago, one 9 days ago and one 40 days ago (outside the 30-day range)."""
	def act(weight):
		"""Activity map of one row."""
		return {"reading docs": {"calls": 1, "result_tokens": 10, "cost_weight": weight, "seconds": 1.0}}
	return [
		session_row("master-1111", "session", "claude-opus-5-5", -3600, 100000, 400000, output=100000, input=0, cache_read=300000, activities=act(1000)),
		session_row("agent-aaa", "agent:t2-beta-job:opus", "claude-opus-5-5", -1800, 20000, 80000, agent_id="aaa", cache_read=60000),
		session_row("agent-bbb", "agent:t5-eps-job:sonnet", "claude-sonnet-5-5", -900, 10000, 30000, agent_id="bbb", cache_read=20000),
		session_row("agent-run", "agent:t9-running-job:sonnet", "claude-sonnet-5-5", -300, 3000, 9000, agent_id="run", cache_read=6000,
		            last_context=75000, peak_context=80000, requests=12),
		session_row("agent-ccc", "agent", "claude-sonnet-5-5", -3 * 86400, 4000, 8000, agent_id="ccc", cache_read=4000, activities=act(300)),
		session_row("agent-old", "agent", "claude-sonnet-5-5", -9 * 86400, 7000, 9000, agent_id="old", cache_read=2000, activities=act(200)),
		session_row("agent-ancient", "agent", "claude-sonnet-5-5", -40 * 86400, 1000, 2000, agent_id="anc", cache_read=1000, activities=act(500)),
	]


def build(data=True):
	"""Create the isolated project with the known inputs (idempotent per process); without DATA only the project and its claim."""
	if os.path.isdir(PROJ):
		return
	os.makedirs(DOCS)
	os.makedirs(STATE)
	os.makedirs(ENV["HOME"])
	shutil.copytree(os.path.join(SRC, "session-master-kit"), KIT, ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins", "*.pid"))
	for name in os.environ.get("DASHFIX_PLUGINS", "").split():	# plugins wanted by the test file (copied from the kit's example plugins or an installed copy)
		for folder in (os.path.join(SRC, "examples", "plugins"), os.path.join(SRC, "session-master-kit", "plugins")):
			if os.path.isfile(os.path.join(folder, name + ".py")):
				os.makedirs(os.path.join(KIT, "plugins"), exist_ok=True)
				shutil.copy(os.path.join(folder, name + ".py"), os.path.join(KIT, "plugins", name + ".py"))
				break
	for name in ("session-master.json", "session-master-config.json"):
		if os.path.exists(os.path.join(KIT, name)):
			os.remove(os.path.join(KIT, name))
	with open(os.path.join(KIT, "session-master-config.json"), "w", encoding="utf-8") as f:
		json.dump(CONFIG, f)
	cli("ledger-import")
	cli("claim", "datafix", check=True)
	if not data:
		return
	# tasks: T1 open, T2 in progress (board, other project), T3 paused, T4 pre-release, T5 done with tokens, T6 done without, T7 open with tokens
	cli("t-add", "--title", "Alpha open task", "alpha text", check=True)
	cli("t-add", "--title", "Beta doing task", "--category", "board", "--project", "otherproj", "beta text", check=True)
	cli("t-add", "--title", "Gamma paused task", "gamma text", check=True)
	cli("t-add", "--title", "Delta prerelease task", "delta text", check=True)
	cli("t-add", "--title", "Epsilon done task", "--category", "code", "epsilon text", check=True)
	cli("t-add", "--title", "Zeta done task", "zeta text", check=True)
	cli("t-add", "--title", "Eta open task with tokens", "--category", "ui", "eta text", check=True)
	cli("t-status", 2, "doing: t2-beta-job", check=True)
	cli("t-pause", 3, check=True)
	cli("t-prerelease", 4, "waits for release", check=True)
	cli("t-tokens", 2, 1000, "--seconds", 60, "--model", "claude-opus-5-5", "--agent", "t2-beta-job", check=True)
	cli("t-tokens", 5, 5000, "--seconds", 120, "--model", "claude-sonnet-5-5", "--agent", "t5-eps-job", check=True)
	cli("t-tokens", 7, 2000, "--seconds", 30, "--model", "claude-haiku-5-5", "--agent", "t7-eta-job", check=True)
	cli("t-spend", 5, "--usd", "1.25", check=True)
	cli("t-done", 5, "epsilon finished", check=True)
	cli("t-done", 6, "zeta finished", check=True)
	# questions: Q1 default project, Q2 other project linked to tasks 2 and 3, Q3 answered (not open)
	cli("q-add", "--title", "Ship it", "--default", "a", "Ship? (a) yes (b) no", check=True)
	cli("q-add", "--title", "Other project question", "--project", "otherproj", "--task", "2,3", "--default", "b", "Other? (a) yes (b) no", check=True)
	cli("q-add", "--title", "Answered one", "--default", "a", "Answered? (a) yes (b) no", check=True)
	cli("q-answer", 3, "a", check=True)
	with open(os.path.join(STATE, "context-limits.json"), "w", encoding="utf-8") as f:
		json.dump(TUNED, f)
	# a RUNNING sub-agent (owner = this test process) with a status file and a transcript row of the same job
	os.makedirs(os.path.join(PROJ, "docs", "agent-status"))
	with open(os.path.join(PROJ, "docs", "agent-status", "t9-running-job.md"), "w", encoding="utf-8") as f:
		f.write("- started\n")
	cli("agent-add", "--from", "datafix", "t9-running-job", "runs for the test", "--status", "docs/agent-status/t9-running-job.md", "--task", 7, check=True)
	procs = os.path.join(STATE, "procs.json")	# the sub-agent was registered "long ago": any transcript start can belong to it
	with open(procs, encoding="utf-8") as f:
		entries = json.load(f)
	for entry in entries:
		entry["added"] = "2020-01-01 00:00:00"
		entry.update(worker_pid=entry["pid"], worker_lstart=entry["lstart"])
	with open(procs, "w", encoding="utf-8") as f:
		json.dump(entries, f)
	write_jsonl(os.path.join(STATE, "session-stats.jsonl"), stats_rows())
	# SQLite: one database in the state folder + recorded query metrics
	db = os.path.join(STATE, "rag", "code.sqlite")
	os.makedirs(os.path.dirname(db))
	con = sqlite3.connect(db)
	con.execute("create table files(id integer primary key, path text)")
	con.executemany("insert into files(path) values (?)", [("a%d" % i,) for i in range(7)])
	con.execute("create table chunks(id integer primary key, body text)")
	con.executemany("insert into chunks(body) values (?)", [("b%d" % i,) for i in range(3)])
	con.commit()
	con.close()
	write_jsonl(os.path.join(STATE, "sqlite-metrics.jsonl"), [
		{"ts": NOW - 60, "db": "rag/code.sqlite", "tool": "code-search", "op": "query", "ms": 10.0, "ok": True, "result_count": 2,
		 "index": {"reused": 8, "changed": 2, "removed": 0}},
		{"ts": NOW - 50, "db": "rag/code.sqlite", "tool": "code-search", "op": "query", "ms": 30.0, "ok": True, "result_count": 0,
		 "index": {"reused": 10, "changed": 0, "removed": 0}},
		{"ts": NOW - 40, "db": "rag/code.sqlite", "tool": "code-search", "op": "query", "ms": 50.0, "ok": False, "result_count": 0},
		{"ts": NOW - 30, "db": "rag/code.sqlite", "tool": "doc-search", "op": "query", "ms": 20.0, "ok": True, "result_count": 4, "via": "mcp"},
	])


_CACHE = {}


def snapshot():
	"""The dashboard snapshot of the fixture (`dashboard.py --json`), computed once."""
	build()
	if "snap" not in _CACHE:
		r = subprocess.run([sys.executable, "-I", DASH, "--json"], capture_output=True, env=ENV, cwd=PROJ, timeout=600)
		if r.returncode:
			raise RuntimeError("dashboard.py --json failed: " + r.stderr.decode("utf-8", "replace")[-800:])
		_CACHE["snap"] = json.loads(r.stdout.decode("utf-8"))
	return _CACHE["snap"]


def set_server_env(extra):
	"""Extra environment variables for fixture requests. None clears them."""
	_CACHE["server_env"] = dict(extra or {})


def request(path, headers=None):
	"""Dispatch a fixture GET in an isolated interpreter, with no port or background server."""
	build()
	r = subprocess.run([sys.executable, "-I", os.path.join(os.path.dirname(__file__), "dash_request.py"), KIT, path,
	                    json.dumps(headers or {})], env=dict(ENV, **_CACHE.get("server_env", {})), cwd=PROJ,
	                   capture_output=True, check=True, timeout=600)
	meta, data = r.stdout.split(b"\n", 1)
	status, response_headers = json.loads(meta)
	return status, response_headers, data


def api(path, fresh=False):
	"""Return the GET response data. Every request sees a fresh fixture."""
	status, headers, body = request("/api/v2" + path)
	if status >= 400:
		raise urllib.error.HTTPError(path, status, body.decode("utf-8"), headers, io.BytesIO(body))
	return json.loads(body)["data"]


def fresh_snapshot(env=None):
	"""A new `dashboard.py --json` run (the files of the fixture may have been changed by the test); ENV adds environment variables."""
	build()
	r = subprocess.run([sys.executable, "-I", DASH, "--json"], capture_output=True, env=dict(ENV, **(env or {})), cwd=PROJ, timeout=600)
	if r.returncode:
		raise RuntimeError("dashboard.py --json failed: " + r.stderr.decode("utf-8", "replace")[-800:])
	return json.loads(r.stdout.decode("utf-8"))


class changed_files:
	"""Context manager: rewrite files of the fixture (path -> text, None deletes) and restore their old content on exit."""

	def __init__(self, files):
		"""Remember the FILES to change."""
		self.files = files
		self.old = {}

	def __enter__(self):
		"""Write the new contents (remembering the old ones)."""
		build()
		for path, text in self.files.items():
			self.old[path] = open(path, encoding="utf-8").read() if os.path.exists(path) else None
			if text is None:
				if os.path.exists(path):
					os.remove(path)
			else:
				os.makedirs(os.path.dirname(path), exist_ok=True)
				with open(path, "w", encoding="utf-8") as f:
					f.write(text)
		self._accept_ledger()
		return self

	def __exit__(self, *exc):
		"""Restore the old contents."""
		for path, text in self.old.items():
			if text is None:
				if os.path.exists(path):
					os.remove(path)
			else:
				with open(path, "w", encoding="utf-8") as f:
					f.write(text)
		self._accept_ledger()
		return False

	def _accept_ledger(self):
		"""A rewritten ledger file is accepted as it is, as in write_jsonl: the next command rebuilds the database from it."""
		if any(os.path.abspath(path) == os.path.abspath(ENV["MASTER_LEDGER_FILE"]) for path in self.files):
			import kit as tkit
			tkit.drop_ledger_database(state=STATE)


def jsonl_text(rows):
	"""JSONL text of ROWS."""
	return "".join(json.dumps(r) + "\n" for r in rows)


def cleanup():
	"""Release the master lock and delete the fixture."""
	if os.path.isdir(PROJ):
		cli("release")
	shutil.rmtree(TMP, ignore_errors=True)


def run_tests(namespace, expected_failures=()):
	"""Run every test_* function of NAMESPACE; print PASS/FAIL (XFAIL/XPASS for T145 findings named in EXPECTED_FAILURES: a dict
	test name -> finding number); return the exit code. A failing expected failure is fine; a passing one is reported XPASS (counted as OK
	but listed so the marker can be removed)."""
	failed = 0
	xfail = {}
	try:
		for name, fn in sorted(namespace.items()):
			if not (name.startswith("test_") and callable(fn)):
				continue
			finding = dict(expected_failures).get(name)
			try:
				fn()
				print(("XPASS " if finding else "PASS ") + name + ((" (T145 #%s now correct: remove the marker)" % finding) if finding else ""))
			except Exception as exc:
				if finding:
					xfail[name] = finding
					print("XFAIL %s (T145 #%s): %s" % (name, finding, repr(exc)[:300]))
				else:
					failed += 1
					print("FAIL", name, repr(exc)[:900])
	finally:
		cleanup()
	print("T145 expected failures: " + (", ".join("#%s" % v for v in sorted(set(xfail.values()), key=int)) or "none"))
	print("ALL PASS" if not failed else "%d FAILED" % failed)
	return 1 if failed else 0
