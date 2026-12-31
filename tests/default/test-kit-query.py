#!/usr/bin/env python3
"""`master.py query`: the promised views, their limits, the one-project database and the snapshot; made-up data only."""
import json
import os
import sqlite3
import stat
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
import ledger_fixture  # noqa: E402
sys.path.pop(0)

ledger_fixture.modules()
from smk.ledger import query_views  # noqa: E402

TS = "2026-01-02T10:00:00"
ALPHA_PATH = "/Users/someone/secret/alpha.txt"


def values():
	"""A small ledger of two projects."""
	base = dict(ts=TS, stage="open", after=[], project_id="home")
	return {
		"T1": dict(base, title="Read " + ALPHA_PATH, importance="high", after=["Q1", "Q2", "T2"]),
		"T1/progress": {"state": "in_progress", "updated_by": "master", "updated_at": 1},
		"T1/link/1": {"demo": "d1", "review": "/Users/someone/review.png"},
		"T2": dict(base, title="Other", project_id="beta", stage="closed", completion="T2/stage/1.0"),
		"T2/stage/1.0": {"ts": "2026-01-03T10:00:00", "stage": "done"},
		"Q1": {"title": "Ask", "topic": "a", "turn": "closed", "project_id": "home"},
		"Q1/1": {"side": "master", "turn": "add", "ts": "2026-01-02T10:00:00", "text": "key sk-abcdefghij0123456789abcd"},
		"Q1/2": {"side": "author", "turn": "answer", "ts": "2026-01-02T11:00:00", "text": "see " + ALPHA_PATH},
		"Q2": {"title": "Beta question", "turn": "author", "project_id": "beta"},
		"Q2/1": {"side": "master", "turn": "add", "ts": "2026-01-02T10:00:00", "text": "beta only"},
		"R:one": {"tasks": [1, 2], "agent": "job-a", "model": "m", "run_id": "one", "time": "2026-01-02 12:00:00", "result": "good"},
		"R:one/usage": {"tokens": 101, "seconds": 10, "date": "2026-01-02"},
		"T2/tokens/1": {"tokens": 7, "date": "2026-01-02", "model": "n"},
		"R:two": {"tasks": [], "agent": "job-b", "project_id": "beta", "run_id": "two"},
		"V:1": {"id": 1, "tasks": [2], "claim": "wrong in " + ALPHA_PATH, "kind": "fault", "ts": TS},
		"V:1/1": {"verdict": "accepted"},
		"MN": {"text": "a message nobody exports"},
	}


class ViewTests(unittest.TestCase):
	def rows(self, project=None):
		return query_views.rows(values(), 9, project, now=time.mktime((2026, 1, 10, 0, 0, 0, 0, 0, -1)))

	def test_states_priority_times_and_owner(self):
		tasks = {row[0]: row for row in self.rows()["v_tasks"]}
		self.assertEqual(tasks[1][1:6], ("home", "Read …/alpha.txt", "in_progress", "high", "master"))
		self.assertEqual((tasks[2][3], tasks[2][4], tasks[2][10]), ("closed", "medium", "2026-01-03 10:00:00"))

	def test_question_state_and_waiting(self):
		questions = {row[0]: row for row in self.rows()["v_questions"]}
		self.assertEqual(questions[1][4:6], ("closed", None))
		self.assertEqual(questions[1][10], 3600)
		self.assertEqual(questions[2][4:6], ("open", "author"))
		self.assertEqual(questions[2][10], 7 * 86400 + 14 * 3600)

	def test_a_met_dependency_does_not_block(self):
		found = query_views.rows(values(), 9, waits={}, now=0)
		self.assertEqual(found["v_task_links"], [(1, "home", "demo", "d1")])
		ledger = dict(values(), **{"T1/progress": {"state": "idle"}})
		self.assertEqual(query_views.rows(ledger, 9, waits={}, now=0)["v_tasks"][0][3], "open")
		self.assertEqual(query_views.rows(ledger, 9, waits={1: ["Q2"]}, now=0)["v_tasks"][0][3], "blocked")

	def test_shares_of_a_run_and_tokens(self):
		found = self.rows()
		self.assertEqual(sorted((r[1], r[7]) for r in found["v_runs"] if r[0] == "job-a"), [(1, 51), (2, 50)])
		self.assertIn(("job-b", None, "beta"), [r[:3] for r in found["v_runs"]])
		self.assertEqual(sorted((r[1], r[2], r[5]) for r in found["v_tokens"]), [("beta", 2, 7), ("beta", 2, 50), ("home", 1, 51)])
		self.assertEqual(found["v_findings"][0][1], "beta")
		self.assertEqual(found["v_findings"][0][8], "accepted")

	def test_for_others_only_records_with_a_proven_owner(self):
		found = values()
		found.update({"T3": {"ts": TS, "title": "unowned task"}, "Q3": {"title": "unowned question", "turn": "author"},
		              "Q3/1": {"side": "master", "turn": "add", "ts": TS, "text": "unowned text"}, "R:three": {"tasks": [], "agent": "unowned-run"},
		              "R:four": {"tasks": [3, 9], "agent": "unowned-shares"}, "R:four/usage": {"tokens": 9, "date": "2026-01-02"},
		              "T9/tokens/1": {"tokens": 5, "date": "2026-01-02"}, "V:2": {"id": 2, "claim": "unowned finding", "ts": TS},
		              "V:3": {"id": 3, "tasks": [9], "claim": "finding of no task", "ts": TS},
		              "V:4": {"id": 4, "claim": "own finding", "project_id": "home", "ts": TS}})
		for project in ("home", "beta"):
			for since in (None, ""):
				text = json.dumps(query_views.rows(found, 9, project, now=0, since=since))
				for word in ("unowned", "finding of no task"):
					self.assertNotIn(word, text, (project, since))
				self.assertEqual("own finding" in text, project == "home")
		local = json.dumps(query_views.rows(found, 9, now=0))	# the whole database of this computer keeps them as records of the home
		self.assertIn("unowned finding", local)

	def test_no_path_no_key_no_message(self):
		text = json.dumps(self.rows(), ensure_ascii=False)
		for word in ("/Users", "someone", "sk-abcdefghij", "review.png", "nobody exports"):
			self.assertNotIn(word, text)
		self.assertIn("[key]", text)

	def test_no_email_address(self):
		found = values()
		address = "some.one+x@mail.example.org"
		for key, field in (("T1", "title"), ("T1", "category"), ("T1/progress", "updated_by"), ("T1/link/1", "demo"), ("Q1", "topic"),
		                   ("Q1/1", "text"), ("R:one", "agent"), ("V:1", "claim"), ("V:1", "place")):
			found[key] = dict(found[key], **{field: "by %s." % address})
		found["Q1/2"] = dict(found["Q1/2"], text="/tmp/a/%s and mailto:%s and a%%40b.example and zo\u00eb@b\u00fccher.example" % (address, address))
		text = json.dumps(query_views.rows(found, 9, now=0, roots=[]), ensure_ascii=False)
		for word in ("some.one", "example.org", "b.example", "cher.example"):
			self.assertNotIn(word, text)
		self.assertIn("by [email].", text)
		scrub = query_views.scrubber()
		for kept in ("model@sha256:1a2b", "actions/checkout@v4", "pip@24.0", "git@{1}", "@types/node"):
			self.assertEqual(scrub(kept), kept)

	def test_scrubber(self):
		scrub = query_views.scrubber(["/data/project-x"])
		home = os.path.expanduser("~")
		for before, after in ((home, "…"), ("in /data/project-x/a/b.py.", "in …/b.py."), ("~/.cache/x/y", "…/y"),
		                      ("C:\\Users\\me\\f.txt", "…/f.txt"), ("GET /api/v2/queue", "GET /api/v2/queue"),
		                      ("http://h/home/page", "http://h/home/page"), ("file:///tmp/z", "file://…/z"),
		                      ("password=abc12345xyz", "[key]"), ("tokens: many", "tokens: many")):
			self.assertEqual(scrub(before), after, before)

	def test_values_after_a_secret_word_of_any_look(self):
		scrub = query_views.scrubber()
		for before in ("password=alphabetical", "token=abcdefghijk", "api_key=abcdefghijk", "passwd: abc", "API key: hunter",
		               'password = "correct horse"', '{"token": "abcdefgh"}', "'secret': 'a b'", '{\\"password\\": \\"abcdefgh\\"}',
		               "client_secret => abcdefgh", "pwd:=abcdefgh", "--password abcdefgh", 'PASSWORD="unclosed'):
			after = scrub(before)
			self.assertIn("[key]", after, before)
			for word in ("alphabetical", "abcdefg", "abc", "hunter", "correct", "horse", "a b", "unclosed"):
				self.assertNotIn(word, after, before)
		for before, word in (("--token -abcXYZ789", "abcXYZ"), ("--password -mypass", "mypass"), ("password=see docs", "see"),
		                     ("--token --abcXYZ789 --dry-run", "abcXYZ"), ("--token flag.txt", "flag.txt")):
			after = scrub(before)
			self.assertIn("[key]", after, before)
			self.assertNotIn(word, after, before)
		for kept in ("token rules", "password: see the manual", "tokens: many", "Token::new", "API key: rotate credentials",
		             "Document --token flag", "Document --token flag.", "--token --dry-run"):
			self.assertEqual(scrub(kept), kept)

	def test_addresses_of_unusual_forms(self):
		scrub = query_views.scrubber()
		for address in ("o'neil@example.org", "bob@intranet", '"two words"@example.org', "a!b#c$d@example.org", "a/b@example.org",
		                "root@10.1.2.3", "root@[10.1.2.3]", "jo%40mailhost", "amy@main", "joe@lab.xn--p1ai"):
			self.assertEqual(scrub("to %s now" % address), "to [email] now", address)
		for kept in ("model@sha256:1a2b", "actions/checkout@v4", "actions/checkout@main", "pkg@latest", "pip@24.0", "git@{1}", "@types/node"):
			self.assertEqual(scrub(kept), kept)

	def test_one_project_holds_no_other_rows(self):
		found = self.rows("home")
		text = json.dumps(found, ensure_ascii=False)
		for word in ("beta", "Beta", "Other", "job-b", "Q2", '"T2"'):
			self.assertNotIn(word, text)
		self.assertEqual([r[0] for r in found["v_tasks"]], [1])
		self.assertEqual(sorted(r[2:] for r in found["v_task_links"]), [("blocked_by", "Q1"), ("demo", "d1")])
		self.assertEqual([r[5] for r in found["v_tokens"]], [51])
		self.assertEqual([r[1] for r in found["v_runs"]], [1])
		self.assertEqual(found["v_findings"], [])


class CommandTests(unittest.TestCase):
	"""The command on a made-up project."""

	@classmethod
	def setUpClass(cls):
		case = tkit.temp_project("query-")
		cls.project, cls.state = case.proj, case.state
		cls.ledger = os.path.join(cls.project, "docs", "ledger.jsonl")
		os.makedirs(os.path.dirname(cls.ledger), exist_ok=True)
		cls.env = dict(case.env, MASTER_LEDGER_FILE=cls.ledger)
		ledger_fixture.put(cls.ledger, {"T1": {"title": "first", "stage": "open", "ts": TS, "project_id": "home"}})

	def query(self, *args):
		code, out, err = tkit.run_script(tkit.kit_path("master"), "query", *args, env=self.env, cwd=self.project)
		return SimpleNamespace(returncode=code, stdout=out, stderr=err)

	def files(self, suffix):
		return [os.path.join(top, n) for top, _, names in os.walk(os.path.join(self.state, "query")) for n in names if n.endswith(suffix)]

	def test_1_select_json_csv_and_views(self):
		got = self.query("SELECT number, title FROM v_tasks", "--json")
		self.assertEqual(json.loads(got.stdout), {"columns": ["number", "title"], "rows": [[1, "first"]]}, got.stderr)
		self.assertEqual(self.query("--csv", "SELECT title FROM v_tasks").stdout, "title\nfirst\n")
		views = json.loads(self.query("--views", "--json").stdout)["views"]
		self.assertEqual(list(views), list(query_views.VIEWS))

	def test_2_files_are_private_and_no_snapshot_stays(self):
		self.query("SELECT 1")
		self.assertEqual(len(self.files(".sqlite")), 1)
		self.assertEqual(self.files(".tmp"), [])
		if os.name != "nt":
			self.assertEqual(stat.S_IMODE(os.stat(self.files(".sqlite")[0]).st_mode), 0o600)

	def test_3_refusals(self):
		for sql in ("DELETE FROM v_tasks", "ATTACH 'x.db' AS x", "PRAGMA table_info(v_tasks)", "VACUUM INTO 'x.db'",
		            "SELECT load_extension('x')", "SELECT 1; SELECT 2", "WITH a AS (SELECT 1) DELETE FROM v_tasks",
		            "SELECT * FROM pragma_table_info('v_tasks')"):
			got = self.query(sql)
			self.assertNotEqual(got.returncode, 0, sql)
			self.assertIn("query:", got.stderr, sql)
		self.assertFalse(os.path.exists(os.path.join(self.project, "x.db")))

	def test_4_broken_database_is_made_again(self):
		self.query("SELECT 1")
		path = self.files(".sqlite")[0]
		with open(path, "r+b") as f:
			f.write(b"broken" * 100)
		self.assertEqual(self.query("--csv", "SELECT title FROM v_tasks").stdout, "title\nfirst\n")

	def test_6_blocked_as_the_task_list_says(self):
		event = {"kind": "t", "ts": TS, "project_id": "home"}
		ledger_fixture.append(self.ledger, dict(event, id=8, event="add", title="done"), dict(event, id=8, event="done"),
		                      dict(event, id=9, event="add", title="free", on=["T8"]), dict(event, id=10, event="add", title="held", on=["T9"]))
		for path in self.files(".sqlite"):
			os.remove(path)
		got = self.query("--csv", "SELECT number, state FROM v_tasks WHERE number IN (9, 10) ORDER BY number")
		self.assertEqual(got.stdout, "number,state\n9,open\n10,blocked\n", got.stderr)

	def test_5_at_most_once_a_minute(self):
		self.query("SELECT 1")
		ledger_fixture.put(self.ledger, {"T2": {"title": "second", "stage": "open", "ts": TS, "project_id": "home"}})
		count = "SELECT count(*) AS n FROM v_tasks"
		self.assertEqual(self.query("--csv", count).stdout, "n\n1\n")
		path = self.files(".sqlite")[0]
		old = time.time() - 61
		os.utime(path, (old, old))
		self.assertEqual(self.query("--csv", count).stdout, "n\n2\n")


class LimitTests(unittest.TestCase):
	"""`execute` alone, on an empty database."""

	@classmethod
	def setUpClass(cls):
		case = tkit.temp_project("query-limits-")
		cls.folder = case.tmp
		cls.db = os.path.join(cls.folder, "q.sqlite")
		con = sqlite3.connect(cls.db)
		con.execute("CREATE TABLE v_tasks(number)")
		con.commit()
		con.close()
		with patch.dict(os.environ, case.env, clear=True):
			tkit.load("master")
			from smk.upkeep import query
			cls.q = query

	def refused(self, sql, words):
		with self.assertRaisesRegex(Exception, words):
			self.q.execute(self.db, sql)

	def test_rows(self):
		series = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n LIMIT %d) SELECT i FROM n"
		self.assertEqual(len(self.q.execute(self.db, series % 10000)[1]), 10000)
		self.refused(series % 10001, "more than 10000 rows")

	def test_bytes(self):
		self.refused("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n LIMIT 6) SELECT printf('%.*c', 1000000, 'x') FROM n",
		             "larger than 5 MB")
		self.refused("SELECT length(zeroblob(100000000))", "too big")

	def test_clock(self):
		with patch.object(self.q, "SECONDS", 0.2):
			began = time.monotonic()
			self.refused("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n) SELECT count(*) FROM n", "stopped after")
			self.assertLess(time.monotonic() - began, 60)

	def test_authorizer_alone(self):
		"""Writing is refused by the authorizer too, not only by the first word and the read-only open."""
		self.refused("WITH a AS (SELECT 1) INSERT INTO v_tasks SELECT * FROM a", "can only be read")
		self.refused("/* x */ VACUUM", "only one reading statement")

	def test_one_query_per_person(self):
		files = self.q.PC.state_files()
		held = files.locked(os.path.join(self.folder, "person-" + self.q._digest("ann")), 0, record=False)
		with held, patch.object(self.q, "database", lambda project=None, since=None: self.db):
			with self.assertRaisesRegex(Exception, "another query of ann"):
				self.q.run("SELECT 1", "ann")
			self.assertEqual(self.q.run("SELECT 1", "bob")[1], [(1,)])


if __name__ == "__main__":
	unittest.main()
