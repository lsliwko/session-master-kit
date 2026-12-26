"""Topics given on the command line are reused: an unknown label of a project is refused; --new-topic creates one."""
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F
from dash_request import Client
sys.path.pop(0)


class TopicReuse(unittest.TestCase):
	"""Real ledger files, the master CLI and the in-memory dashboard handler; every test uses projects of its own."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture project and an in-memory dashboard client for it."""
		F.build()
		isolated_env = patch.dict(os.environ, F.ENV)
		isolated_env.start()
		cls.addClassCleanup(isolated_env.stop)
		cls.client = Client(F.KIT)
		cls.ledger = cls.client.api.D.M._submod("ledger")

	def ledger_bytes(self):
		return Path(F.ENV["MASTER_LEDGER_FILE"]).read_bytes()

	def ask(self, project, topic=None, *flags, rc=0):
		"""q-add; (question number or None, output)."""
		args = ["q-add", "--title", "Reuse", "--project", project] + (["--topic", topic] if topic is not None else []) + list(flags)
		code, out = F.cli(*args, "Which?")
		self.assertEqual(code == 0, rc == 0, out)
		found = re.search(r"added Q(\d+)", out)
		return (int(found[1]) if found else None), out

	def task(self, project):
		out = F.cli("t-add", "--title", "Reuse task", "--project", project, "text", check=True)[1]
		return max(int(x) for x in re.findall(r"\bT(\d+)\b", out))

	def topic(self, n, kind="questions"):
		return json.loads(self.client.request("GET", f"/api/v2/{kind}/{n}")[2])["data"]["topic"]

	def page(self, **body):
		"""Ask on the dashboard page; the new question number."""
		code, _, raw = self.client.request("POST", "/api/v2/questions",
			{"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}, json.dumps(body).encode())
		self.assertEqual(code, 201, raw)
		return json.loads(raw)["data"]["question_id"]

	def refused(self, *args):
		"""A command which must stop without writing."""
		before = self.ledger_bytes()
		code, out = F.cli(*args)
		self.assertNotEqual(code, 0, out)
		self.assertEqual(self.ledger_bytes(), before, out)
		self.assertIn("--new-topic", out)
		self.assertIn("REUSE", out)
		return out

	def test_merge_scope(self):
		"""Move only the selected project's questions, refusing unknown and empty destinations."""
		a = self.ask("Scope", "Former")[0]
		b = self.ask("Scope", "Current", "--new-topic")[0]
		c = self.ask("Outside", "Former")[0]
		before = self.ledger_bytes()
		for target in ("", "Former", "Typo"):
			self.assertNotEqual(F.cli("q-topic", "--merge", "Former", target, "--project", "Scope")[0], 0)
			self.assertEqual(self.ledger_bytes(), before)
		F.cli("q-topic", "--merge", "Former", "Current", "--project", "Scope", check=True)
		self.assertEqual([self.topic(n) for n in (a, b, c)], ["Current", "Current", "Former"])

	def test_merge_batch(self):
		"""Only one ledger append, regardless of question count."""
		ids = [self.ask("Batch", "First")[0] for _ in range(2)]
		self.ask("Batch", "Last", "--new-topic")
		topics = self.client.api.D.M._submod("question_topics")
		with patch.object(self.ledger, "ledger_append") as append, patch.object(self.ledger, "write_view") as write:
			topics.merge("First", "Last", "Batch")
		append.assert_called_once()
		self.assertEqual([ev["id"] for ev in append.call_args.args[0]], ids)
		self.assertEqual(sorted(call.args[0] for call in write.call_args_list), ["q", "t"])

	def test_similar_warning(self):
		"""An explicit new spelling close to a known topic earns a reminder."""
		self.ask("Near", "Keyboard")
		n, out = self.ask("Near", "Keyboards", "--new-topic")
		self.assertIn("WARNING", out)
		self.assertIn("Keyboard (", out)
		self.assertNotIn("WARNING", self.ask("Near", "Weather", "--new-topic")[1])
		self.assertNotIn("WARNING", self.ask("Near", "Keyboards", "--new-topic")[1])
		self.assertEqual(self.topic(n), "Keyboards")

	def test_old_block(self):
		"""An imported block with no project line shows the topic after a set, even with just a heading."""
		event = {"kind": "q", "event": "add", "id": 14, "raw": "### Q14 | Choice", "imported": True}
		change = {"kind": "q", "event": "set", "id": 14, "topic": "Shown"}
		block = self.ledger.ledger_replay("q", [event, change])[0][0]
		self.assertEqual(block, "### Q14 | Choice\n- Topic: Shown\n")
		event["raw"] += "\n- Question: Choose?\n- Topic: Previous"
		block = self.ledger.ledger_replay("q", [event, change])[0][0]
		self.assertEqual(block, "### Q14 | Choice\n- Topic: Shown\n- Question: Choose?\n")
		event["raw"] = "### Q14 | Choice\n- Question: Choose?\n- Status: open\n"
		block = self.ledger.ledger_replay("q", [dict(event, topic="Shown")])[0][0]
		self.assertEqual(self.ledger.q_field(block, "Topic"), "Shown")

	def test_imported_decision(self):
		"""A closed import gained a project, moved to its folder and only then received its topic."""
		raw = "### Q14 | Choice\n- Question: Choose?\n- Status: answered\n- Answer: Yes\n"
		rows = [{"event": "add", "raw": raw, "raw_closed": True, "imported": True, "project_id": "home", "title": "Choice"},
		        {"event": "answer", "imported": True, "text": "Yes"},
		        {"event": "set", "project": "Group", "project_id": "home"},
		        {"event": "rekey", "project_id": "group"},
		        {"event": "set", "project_id": "group", "topic": "Shown"}]
		events = [dict(row, kind="q", id=14) for row in rows]
		block = self.ledger.ledger_replay("q", events)[1][0]
		self.assertEqual(self.ledger.q_field(block, "Topic"), "Shown")
		self.assertEqual(self.ledger.q_field(block, "Project"), "Group")
		self.assertEqual(self.ledger.q_field(block, "Answer"), "Yes")

	def test_first_topic_needs_no_flag(self):
		self.assertEqual(self.topic(self.ask("FirstQ", "Sound")[0]), "Sound")
		n = self.ask("FirstSet")[0]
		F.cli("q-topic", n, "Paint", check=True)
		self.assertEqual(self.topic(n), "Paint")
		t = self.task("FirstTask")
		F.cli("t-topic", t, "Engines", check=True)
		self.assertEqual(self.topic(t, "tasks"), "Engines")

	def test_unknown_label_is_refused_by_all_three_commands(self):
		p = "Refuse"
		self.ask(p, "Battle boards")
		self.ask(p, "Battle boards")
		self.ask(p, "Voices", "--new-topic")
		bare, t = self.ask(p)[0], self.task(p)
		for args in (("q-add", "--title", "No", "--project", p, "--topic", "Battle board", "Which?"),
		             ("q-topic", bare, "Battle board"), ("t-topic", t, "Battle board")):
			with self.subTest(args[0]):
				out = self.refused(*args)
				self.assertLess(out.index("Battle boards (2)"), out.index("Voices (1)"), out)
		self.assertEqual((self.topic(bare), self.topic(t, "tasks")), ("", ""))

	def test_closest_topic_comes_first(self):
		p = "Closest"
		self.ask(p, "Alpha")
		self.ask(p, "Alpha")
		self.ask(p, "Multiplayer", "--new-topic")
		out = self.refused("q-add", "--title", "No", "--project", p, "--topic", "Multi player game", "Which?")
		self.assertLess(out.index("Multiplayer (1)"), out.index("Alpha (2)"), out)

	def test_new_topic_flag_creates(self):
		p = "Flag"
		self.ask(p, "One")
		self.assertEqual(self.topic(self.ask(p, "Two", "--new-topic")[0]), "Two")
		n, t = self.ask(p)[0], self.task(p)
		F.cli("q-topic", n, "Three", "--new-topic", check=True)
		F.cli("t-topic", "--new-topic", t, "Four", check=True)
		self.assertEqual((self.topic(n), self.topic(t, "tasks")), ("Three", "Four"))

	def test_case_and_spaces_are_the_existing_topic(self):
		p = "Fold"
		self.ask(p, "Battle boards")
		self.assertEqual(self.topic(self.ask(p, "  battle  BOARDS ")[0]), "Battle boards")
		self.assertEqual(self.topic(self.ask(p, "BattleBoards", "--new-topic")[0]), "Battle boards")
		n, t = self.ask(p)[0], self.task(p)
		F.cli("q-topic", n, "BATTLE BOARDS", check=True)
		F.cli("t-topic", t, "battle boards", check=True)
		self.assertEqual((self.topic(n), self.topic(t, "tasks")), ("Battle boards", "Battle boards"))

	def test_letters_that_fold_to_two_are_the_existing_topic(self):
		p = "Sharp"
		self.ask(p, "Stra\u00dfe")
		self.assertEqual(self.topic(self.ask(p, "STRASSE")[0]), "Stra\u00dfe")

	def test_hint_never_cuts_a_name(self):
		p = "Long"
		long, edge = "Z" * 61, "Y" * 60
		for _ in range(2):
			self.ask(p, long, "--new-topic")
		bare = {"revision": 1, "project": p, "topic": ""}
		threads = self.ledger.question_threads(self.ledger.ledger_events(False))
		line = self.ledger.reply_hint(7, bare, threads)
		self.assertNotIn("ZZZ", line)
		self.assertIn("master.py q-topic lists them", line)
		self.ask(p, edge, "--new-topic")
		threads = self.ledger.question_threads(self.ledger.ledger_events(False))
		line = self.ledger.reply_hint(7, bare, threads)
		self.assertIn('"%s" (+1 more' % edge, line)
		self.assertNotIn("ZZZ", line)

	def test_topics_count_per_project(self):
		self.ask("Mine", "Sound")
		self.ask("Theirs", "Paint")
		out = self.refused("q-add", "--title", "No", "--project", "Mine", "--topic", "Paint", "Which?")
		self.assertIn("Sound (1)", out)
		self.assertNotIn("Paint (1)", out)
		t = self.task("Theirs")
		out = self.refused("t-topic", t, "Sound")
		self.assertIn("Paint (1)", out)

	def test_a_topic_of_tasks_only_exists(self):
		p = "TasksOnly"
		F.cli("t-topic", self.task(p), "Engines", check=True)
		self.assertIn("Engines (0)", self.refused("q-add", "--title", "No", "--project", p, "--topic", "Wheels", "Which?"))
		self.assertEqual(self.topic(self.ask(p, "engines")[0]), "Engines")

	def test_clearing_needs_no_flag(self):
		p = "Clear"
		n, t = self.ask(p, "One")[0], self.task(p)
		F.cli("t-topic", t, "One", check=True)
		F.cli("q-topic", n, "", check=True)
		F.cli("t-topic", t, "", check=True)
		self.assertEqual((self.topic(n), self.topic(t, "tasks")), ("", ""))

	def test_the_page_and_the_kit_itself_are_not_refused(self):
		p = "Page"
		self.ask(p, "One")
		n = self.page(text="From the page?", project=p, topic="Page only")
		self.assertEqual(self.topic(n), "Page only")
		self.assertEqual(self.topic(self.ledger.q_add("Inner?", title="Inner", project=p, topic="Inner topic")), "Inner topic")

	def test_hint_names_the_topics_of_the_project(self):
		p = "Hint"
		for name, count in (("Often", 3), ("Rare", 1), ("Third", 2)):
			for _ in range(count):
				self.ask(p, name, "--new-topic")
		threads = self.ledger.question_threads(self.ledger.ledger_events(False))
		bare = {"revision": 1, "project": p, "topic": ""}
		line = self.ledger.reply_hint(7, bare, threads)
		self.assertIn('REUSE one of "Often", "Third", "Rare".', line)
		self.assertIn("q-topic 7", line)
		self.assertNotIn("\n", line)
		self.assertNotIn("Often", self.ledger.reply_hint(7, dict(bare, topic="Rare"), threads))
		self.assertIn("master.py q-topic lists them", self.ledger.reply_hint(7, dict(bare, project="Empty"), threads))
		for i in range(12):
			self.ask(p, "Topic number %02d with a long label" % i, "--new-topic")
		threads = self.ledger.question_threads(self.ledger.ledger_events(False))
		line = self.ledger.reply_hint(7, bare, threads)
		self.assertLess(len(line), 420, line)
		self.assertIn("more: master.py q-topic", line)

	def test_the_inbox_line_of_a_page_question_names_them(self):
		p = "Inbox"
		self.ask(p, "Lighting")
		self.page(text="No topic here?", project=p)
		text = "".join(f.read_text(encoding="utf-8", errors="replace") for f in Path(F.STATE).rglob("*inbox*") if f.is_file())
		self.assertIn("REUSE one of", text)
		self.assertIn("Lighting", text)


if __name__ == "__main__":
	unittest.main()
