#!/usr/bin/env python3
"""The log search inside one process: one test for each promise of the exclusions, of reading logs again and of single commands.
Planted data only, in temporary folders."""
import atexit
import contextlib
import io
import json
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

KIT = tkit.kit_dir()
sys.path.insert(0, KIT)
import kit_loader  # noqa: E402

kit_loader.install()
from smk.base.errors import KitError  # noqa: E402
from smk.project import config as project_config  # noqa: E402
from smk.search import ledger_turns, log_config, log_index, log_readers, log_search, log_words  # noqa: E402

BASE = os.path.realpath(tempfile.mkdtemp(prefix="kit-log-exclusions-"))
atexit.register(shutil.rmtree, BASE, True)
TIME = "2026-12-20T10:00:00Z"


def user(text, cwd, ts=TIME, **more):
	return dict({"type": "user", "message": {"role": "user", "content": text}, "timestamp": ts, "cwd": cwd, "entrypoint": "claude-vscode",
	             "origin": {"kind": "human"}}, **more)


def scripted(content, cwd, kind="assistant"):
	return {"type": kind, "message": {"role": kind, "content": content}, "timestamp": TIME, "cwd": cwd, "entrypoint": "sdk-cli"}


def call(ident, command, cwd):
	return scripted([{"type": "tool_use", "id": ident, "name": "Bash", "input": {"command": command}}], cwd)


def answer(ident, text, cwd):
	return scripted([{"type": "tool_result", "tool_use_id": ident, "content": text, "is_error": True}], cwd, "user")


class Logs(unittest.TestCase):
	def setUp(self):
		self.d = tempfile.mkdtemp(dir=BASE)
		self.home, self.state, self.main, self.beta = (os.path.join(self.d, n) for n in ("user", "state", "main", "beta"))
		self.logs = os.path.join(self.home, "logs")
		for folder in (self.state, os.path.join(self.main, "docs"), self.beta, self.logs):
			os.makedirs(folder)
		env = mock.patch.dict(os.environ, {
			"SESSION_MASTER_PROJECT_DIR": self.main, "SESSION_MASTER_DIR": self.state,
			"HOME": self.home, "USERPROFILE": self.home, "CLAUDE_TRANSCRIPTS_DIR": self.logs, "CODEX_TRANSCRIPTS_DIR": self.home + "/codex",
			"LOG_SEARCH_LOAD_NOW": "0", "LOG_SEARCH_NO_KICK": "1", "SMK_SEARCH_NO_METRICS": "1"})
		env.start()
		self.addCleanup(env.stop)
		self.addCleanup(log_config._CURRENT.clear)
		# for the whole test: the settings are read again when they changed, and must never be those of the machine
		self.config = {}
		providers, projects = log_config.registry(), types.SimpleNamespace(state=self.state, folder=lambda key: self.main)
		for name, value in (("load_config", lambda *_: self.config), ("project_registry", lambda *_: projects)):
			patch = mock.patch.object(providers, name, value)
			patch.start()
			self.addCleanup(patch.stop)
		self.use()

	def use(self, projects=None, topics=(), **block):
		"""Settings as a new process reads them; TOPICS are those of the project beta."""
		self.configure(projects, topics, **block)
		settings = log_config.reload()
		if not settings.db.startswith(BASE + os.sep):
			raise SystemExit("not in the sandbox: " + settings.db)
		return settings

	def configure(self, projects=None, topics=(), **block):
		"""The settings on the disk; a process which runs keeps the ones it has read."""
		self.config = {"projects": projects or {"beta": {"folder": self.beta, "log_search": {"exclude_topics": list(topics)}}}, "log_search": block}

	def conversation(self, name, uris, *rows, title="", mode="w"):
		"""An Antigravity conversation with its row in the summary database; URIS None: no row."""
		app = self.home + "/.gemini/antigravity"
		self.write(app + "/brain/%s/.system_generated/logs/transcript_full.jsonl" % name, *rows, mode=mode)
		with contextlib.closing(sqlite3.connect(app + "/conversation_summaries.db")) as c, c:
			c.execute("create table if not exists conversation_summaries(conversation_id primary key, workspace_uris, title, parent_conversation_id)")
			c.execute("insert or replace into conversation_summaries values(?,?,?,'')", (name, uris if uris is None or isinstance(uris, (str, bytes)) else json.dumps(uris), title))

	def write(self, path, *rows, raw="", mode="w"):
		os.makedirs(os.path.dirname(path), exist_ok=True)
		with open(path, mode, encoding="utf-8") as f:
			f.write("".join(json.dumps(r) + "\n" for r in rows) + raw)
		return path

	def session(self, name, *rows, **more):
		return self.write(os.path.join(self.logs, name + ".jsonl"), *rows, **more)

	def ledger(self, *rows, **more):
		return self.write(log_config.current().ledger, *rows, **more)

	def report(self, job, text, folder=None):
		return self.write(os.path.join(folder or self.state + "/agents", job, "report.md"), raw=text)

	def index(self):
		c = log_index.connect()
		try:
			log_index.apply_exclusions(c)
			return log_index.run_index(c)
		finally:
			c.close()

	def rows(self, sql="select text from entry order by text"):
		c = sqlite3.connect(log_config.current().db)
		try:
			return [r[0] if len(r) == 1 else r for r in c.execute(sql)]
		finally:
			c.close()

	def tool(self, *args):
		"""(output, exit code) of one command."""
		out, code = io.StringIO(), 0
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), mock.patch.object(sys, "argv", ["log-search.py", *args]):
			try:
				log_search.main()
			except KitError as e:
				code = e.code
				out.write(str(e))
		return out.getvalue(), code

	def stored(self):
		data = b""
		for name in os.listdir(os.path.dirname(log_config.current().db)):
			with open(os.path.join(os.path.dirname(log_config.current().db), name), "rb") as f:
				data += f.read()
		return data


class Exclusions(Logs):
	def test_a_folder_entry_excludes_the_project_everywhere(self):
		for entry in (self.beta, self.d + "/be*", self.d):
			with self.subTest(entry):
				self.use(exclude_projects=[entry.replace("be*", "beta/")])
				self.assertTrue(log_config.current().excluded_project("beta"))
				self.ledger({"op": "answer", "ts": TIME, "put": {"Q1/1": {"text": "answer about beta", "project_id": "beta"}}})
				self.index()
				self.assertEqual(self.rows(), [])

	def test_ledger_answers(self):
		self.ledger(*({"op": "answer", "ts": TIME, "put": {"Q%d/1" % n: dict(text=text, **more)}} for n, text, more in (
			(1, "of the home", {}), (2, "of beta", {"project_id": "beta"}), (3, "of a removed one", {"project_id": "gone"}))))
		self.index()
		self.assertEqual(self.rows("select project, text from entry order by id"),
		                 [("home", "Q1 answer: of the home"), ("beta", "Q2 answer: of beta"), ("gone", "Q3 answer: of a removed one")])
		self.use(exclude_projects=["beta"])
		self.tool("stats")
		self.assertEqual(self.rows("select project from entry order by id"), ["home", "gone"])
		self.index()
		self.assertEqual(self.rows("select project from entry order by project"), ["gone", "home"])
		# the window: a question or task is out as a whole for its project, an earlier one, a title, an earlier one, any turn or a merged question
		settings = self.use(projects={"beta": {"folder": self.beta}, "vault": {"name": "Locked"}, "open": {"name": "Open", "log_search": {"exclude_topics": ["orchid"]}}},
		                    exclude_projects=["beta", "vault"], exclude_topics=["red folder"])
		heads = {"Q1": {}, "Q2": {"project_id": "beta"}, "Q3": {"project": "Locked"}, "Q4": {"title": "Red folder"}, "Q5": {}, "Q6": {"project": "Open"}, "Q7": {}, "Q9": {}}
		turn, line = dict(side="author", turn="ask", text="the marker, no", ts=TIME), dict(v=2, by="user", project="home", op="ask", ts=TIME)
		self.ledger(dict(line, n=1, put={**heads, **{q + "/1": turn for q in heads}, "T7": {"text": "The marker now", "dependency": {"reason": "no"}}, "T8": {"text": "The markers: no"}, "T9": {"text": "No marker", "dependency": {"reason": "the marker, no", "ts": "2026-12-21T10:00:00Z"}}, "T10": {"topic": "red folder"},
		                 "T11": {"text": "orchid"}}),
		            dict(line, n=2, put={"Q2": {}, "Q4": {"title": "Blue"}, "Q5/2": dict(turn, text="red\nfolder"), "Q7/merge/1.0": {"into": 2}, "Q1/notice/N": turn, "Q1/2": dict(turn, text="The nominal\nmarker", proposed_answers=[{"id": "a", "text": "nominal marker"}, {"id": "b", "text": "no"}]), "Q9/notice/T": dict(turn, task=10),
		                 "Q6/notice/T": dict(turn, task=11, text="done"), "T9/stage/2.0": {"stage": "done", "text": "the marker, no"}, "T9/release/3.0": {"note": "the marker, no", "ts": TIME},
		                 "T9/progress": {"note": "the marker, no", "updated_at": 1798000000}, "T13": {"text": "the marker, no"}, "T13/progress": {"note": "red folder"},
		                 "T7/stage/2.1": {"stage": "prerelease", "reason": "the marker, no"}, "T12": {"text": "the marker, no"}, "T12/stage/2.2": {"stage": "pause", "reason": "red folder"}}))
		hits = ledger_turns.search(settings.ledger, "the no marker")["items"]
		self.assertEqual([hit["ref"] for hit in hits], ["T9", "Q1", "Q1", "Q6", "Q1", "T8", "T9", "T7"])
		self.assertEqual(hits[1]["text"].split(), "The nominal marker no".split())	# a choice which the text holds already is not said twice

	def test_topics_of_a_project_cover_jobs_and_folders(self):
		self.use(topics=["quiet"])
		self.report("quiet-job", "independent words", self.beta + "/.smk/agents")
		self.ledger({"op": "answer", "ts": TIME, "put": {"Q1": {"title": "one", "project_id": "beta"}, "Q1/1": {"text": "a quiet answer", "project_id": "beta"}}})
		self.write(self.home + "/codex/a.jsonl", {"type": "session_meta", "payload": {"cwd": self.beta + "/quiet"}})
		self.session("s", user("unrelated", self.beta + "/quiet"), user("You run as agent job quiet-two, go", self.beta), user("later words", self.beta),
		             user("in the home", self.main + "/quiet"))
		self.index()
		self.assertEqual(self.rows(), [])	# the session of an excluded job is out as a whole
		self.assertNotIn(b"quiet", self.stored())

	def test_stats_apply_a_new_exclusion(self):
		self.session("s", user("foreign marker", self.main), user("plain", self.main))
		self.index()
		self.assertIn("author: 2", self.tool("stats")[0])
		self.use(exclude_topics=["foreign"])
		self.assertIn("author: 1", self.tool("stats")[0])

	def test_an_index_of_an_earlier_version_is_rebuilt(self):
		self.session("s", user("still there", self.main))
		self.index()
		with contextlib.closing(sqlite3.connect(log_config.current().db)) as c, c:
			c.execute("update meta set v='2' where k='schema'")
			c.execute("update entry set text='as it was stored before'")
		self.index()
		self.assertEqual(self.rows(), ["still there"])

	def test_word_groups(self):
		groups = self.write(log_config.current().groups, {"words": ["stone", "zebradeal", "rock"], "project": "all"},
		                    {"words": ["amber", "resin"], "project": "beta"}, {"words": ["quiet", "calm"], "project": "beta"})
		self.session("s", user("resin and rock", self.main))
		self.index()
		self.assertEqual(self.tool("words", "amber")[0].count("resin"), 1)
		self.use(exclude_projects=["beta"], exclude_topics=["zebradeal"])
		self.tool("stats")
		self.assertEqual(self.rows("select w from kw where w in ('resin', 'zebradeal')"), [])
		self.assertNotIn("resin", self.tool("words", "amber")[0])
		self.assertEqual(self.rows("select w from kw"), ["stone", "rock"])
		self.use(topics=["quiet"])
		self.tool("words", "amber")
		self.assertNotIn("quiet", self.rows("select w from kw"))
		with open(groups, "rb") as f:
			before = f.read()
		for add in (("--add", "quiet = still", "--project", "beta"), ("--add", "one = zebradeal", "--project", "beta")):
			self.use(topics=["quiet"], exclude_projects=["beta"] if "one" in add[1] else [])
			self.assertIn("refused", self.tool("words", *add)[0])
		with open(groups, "rb") as f:
			self.assertEqual(f.read(), before)


class Reading(Logs):
	def test_an_appended_file_is_not_read_again(self):
		self.session("s", user("one", self.main))
		self.index()
		self.session("s", user("two", self.main), mode="a")
		seen = []
		with mock.patch.object(log_readers, "load", side_effect=lambda raw: seen.append(raw) or json.loads(raw)):
			self.index()
		self.assertEqual((len(seen), self.rows()), (1, ["one", "two"]))

	def test_a_sealed_ledger_counts(self):
		self.use(exclude_projects=["beta"])
		ledger = self.ledger({"op": "answer", "ts": TIME, "put": {"Q7/1": {"text": "cinnamons", "project_id": "home"}}})
		self.index()
		self.ledger({"op": "set", "put": {"Q7": {"project_id": "beta"}}}, mode="a")
		os.makedirs(ledger + ".history")
		os.replace(ledger, ledger + ".history/1.jsonl")
		self.ledger({"op": "answer", "ts": TIME, "put": {"Q8/1": {"text": "vanillas", "project_id": "home"}}})
		self.index()
		self.assertEqual(self.rows(), ["Q8 answer: vanillas"])

	def test_a_damaged_line_stops_nothing(self):
		self.session("s", user("one", self.main), user("two", self.main, ts={"a": 1}), user("three", self.main + "/\ud800"), raw="[" * 9000 + "\n" + json.dumps(user("four", self.main)) + "\n")
		self.assertEqual(self.index()[1], "")
		self.assertEqual(self.rows(), ["four", "one", "two"])

	def test_an_unreadable_configuration_file_indexes_nothing(self):
		path = self.write(os.path.join(self.main, "session-master-kit", "session-master-config.json"), raw='{"log_search": {"exclude_projects": ["be')
		self.session("s", user("of beta", self.beta))
		db = log_config.current().db
		self.addCleanup(project_config._CONFIG_WARNED.difference_update, {path})
		with mock.patch.object(log_config.registry(), "load_config", project_config.load_config):
			log_config._CURRENT.clear()	# a new process
			with self.assertRaisesRegex(KitError, "cannot be read"):
				self.index()
		self.assertFalse(os.path.exists(db))


class Commands(Logs):
	def test_show_gives_the_whole_text(self):
		self.ledger({"op": "answer", "ts": TIME, "put": {"Q1/1": {"text": "begin " + "word " * 1200 + "the very end"}}})
		lines = ["Error: number %d %s" % (i, "y" * 150) for i in range(6)]
		self.session("s", call("t1", "make alpha", self.main), call("t2", "make beta", self.main), scripted([
			{"type": "tool_result", "tool_use_id": "t1", "content": "Exit code 1\nError: of alpha", "is_error": True},
			{"type": "tool_result", "tool_use_id": "t2", "content": "\n".join(["Exit code 1"] + lines), "is_error": True}], self.main, "user"))
		self.index()
		ids = dict(self.rows("select substr(text, 1, 8), id from entry"))
		self.assertIn("the very end", self.tool("show", str(ids["Q1 answe"]))[0])
		out = self.tool("show", str(ids["$ make b"]))[0]
		self.assertIn("number 5", out)
		self.assertNotIn("of alpha", out)
		self.assertNotIn("stored text", self.tool("show", str(ids["$ make a"]))[0])

	def test_related_jobs(self):
		self.write(log_config.current().groups, {"words": ["repair", "mend"]})
		self.report("t1-mend-queue", "report words")
		self.index()
		out = self.tool("job", "repair")[0]
		self.assertIn("== t1-mend-queue", out)
		self.assertIn("added words: mend (for repair)", out)
		self.assertEqual(self.tool("job", "repair", "--exact")[1], 1)

	def test_lists(self):
		self.session("s", *(user("goblin lantern %s" % w, self.main) for w in "alpha bravo carol delta echo".split()),
		             *(user("filler %s" % chr(97 + i % 26) * 5, self.main) for i in range(80)))
		self.index()
		out = self.tool("lists", "--no-embed")[0]
		self.assertRegex(out, r"counted lists for [1-9]\d* words")
		self.use(embedding={"enabled": True})
		with mock.patch.object(log_search, "paused", return_value=False), mock.patch.object(log_search, "free_memory", return_value=80), \
		     mock.patch.object(log_search, "build_embedded", return_value=(3, 0.0)) as build:
			self.assertIn("embedded 3 words", self.tool("lists")[0])
			build.side_effect = OSError("no model")
			self.assertIn("embedding failed: OSError", self.tool("lists")[0])
		with mock.patch.object(log_search, "paused", return_value=False), mock.patch.object(log_search, "free_memory", return_value=20):
			self.assertIn("less than 25 %", self.tool("lists")[0])

	def test_one_background_step_for_queries_at_once(self):
		self.session("s", user("a line", self.main))
		self.index()
		del os.environ["LOG_SEARCH_NO_KICK"]
		stamp = log_config.current().db + ".step"
		with mock.patch.object(log_search.subprocess, "Popen") as start:
			real, inner = os.path.getmtime, []

			def between(path):	# a second query comes while the first one has looked but not started yet
				if path == stamp and not inner:
					inner.append(0)
					with contextlib.suppress(OSError):
						real(path)
					inner.append(log_search.kick())
					raise OSError
				return real(path)
			with mock.patch.object(log_search.os.path, "getmtime", between):
				self.assertFalse(log_search.kick())
			self.assertEqual((inner, start.call_count), ([0, True], 1))
			self.assertEqual(start.call_args.args[0][-2:], ["index", "--step"])
			self.assertFalse(log_search.kick())
			os.utime(stamp, (1, 1))
			self.assertIn("a line", self.tool("said", "line")[0])
			self.assertEqual(start.call_count, 2)


if __name__ == "__main__":
	unittest.main()
