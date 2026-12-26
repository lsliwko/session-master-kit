"""A task started from a question carries its topic; later topic changes follow; the pages' dates and marks."""
import importlib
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


class TaskTopics(unittest.TestCase):
	"""Real ledger files, the master CLI and the in-memory dashboard handler."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture project and an in-memory dashboard client for it."""
		F.build()
		isolated_env = patch.dict(os.environ, F.ENV)
		isolated_env.start()
		cls.addClassCleanup(isolated_env.stop)
		cls.client = Client(F.KIT)
		cls.ledger = cls.client.api.D.M._submod("ledger")

	def question(self, title, topic):
		"""A master question of the first project with TOPIC."""
		n = self.ledger.q_add(title + "?", title=title)
		if topic:
			F.cli("q-topic", n, topic, "--new-topic", check=True)
		return n

	def task(self, text, *options):
		"""Add a task and return its number."""
		out = F.cli("t-add", "--title", "Topic task", *options, text, check=True)[1]
		return max(int(x) for x in re.findall(r"\bT(\d+)\b", out))

	def topic(self, tid):
		"""The topic the dashboard shows for task TID."""
		return json.loads(self.client.request("GET", f"/api/v2/tasks/{tid}")[2])["data"]["topic"]

	def test_option_and_text_link_the_question(self):
		"""--question and a text naming exactly one question copy its topic; several, none or an unknown one do not."""
		a, b = self.question("Alpha", "Engines"), self.question("Beta", "Paint")
		by_option = self.task("do the work", "--question", a)
		by_text = self.task(f"as decided in Q{b}")
		both = self.task(f"compare Q{a} with Q{b}")
		none = self.task("see Q999999 and nothing else")
		self.assertEqual([self.topic(t) for t in (by_option, by_text, both, none)], ["Engines", "Paint", "", ""])
		self.assertIn("Engines", F.cli("t-show", by_option, check=True)[1])
		line = next(x for x in F.cli("t-list", check=True)[1].splitlines() if x.startswith(f"T{by_option} "))
		self.assertIn("Engines", line)
		rc, out = F.cli("t-add", "--title", "No such", "--question", "999999", "text")
		self.assertNotEqual(rc, 0, out)

	def test_later_change_follows_unless_the_task_has_its_own(self):
		"""A new question topic goes to the linked tasks which still carry the old one, also the first topic."""
		n = self.question("Gamma", "")
		follows, own = self.task("first", "--question", n), self.task("second", "--question", n)
		F.cli("t-topic", own, "Mine", "--new-topic", check=True)
		F.cli("q-topic", n, "Sound", "--new-topic", check=True)
		self.assertEqual((self.topic(follows), self.topic(own)), ("Sound", "Mine"))
		with open(F.ENV["MASTER_TASKS_FILE"], encoding="utf-8") as f:
			self.assertIn("Sound", f.read())
		F.cli("q-topic", n, "Music", "--new-topic", check=True)
		self.assertEqual((self.topic(follows), self.topic(own)), ("Music", "Mine"))
		F.cli("t-topic", own, "", check=True)
		self.assertEqual(self.topic(own), "")

	def test_what_is_refused_or_not_linked(self):
		"""Another project's question, a bad number, a bad topic; t-topic goes through the server."""
		n = self.ledger.ledger_append([{"kind": "q", "id": None, "event": "add", "title": "Delta", "text": "Delta?", "topic": "Wheels",
			"project_id": "another"}], new_kind="q")
		other = self.task(f"as in Q{n}")
		self.assertEqual(self.topic(other), "")
		count = F.cli("t-list", check=True)[1].count("Never added")
		rc, out = F.cli("t-add", "--title", "Never added", "--question", "abc", "text")
		self.assertNotEqual(rc, 0, out)
		self.assertEqual(F.cli("t-list", check=True)[1].count("Never added"), count)
		for label in ("two\nlines", "x" * 500):
			rc, out = F.cli("t-topic", other, label)
			self.assertNotEqual(rc, 0, out)
		self.assertEqual(self.topic(other), "")
		self.assertIn("t-topic", importlib.import_module("smk.session.server_client").WRITES)

	def test_dates_and_special_conditions(self):
		"""The heat map labels days year-month-day; the dynamic notices are marked as special conditions."""
		root = Path(F.SRC) / "session-master-kit"
		source = (root / "smk/dashboard/api_panels.py").read_text(encoding="utf-8")
		heatmap = source[source.index("def _heatmap("):]
		self.assertEqual(re.findall(r'strftime\("([^"]+)", time\.localtime', heatmap), ["%Y-%m-%d"])
		page = (root / "assets/v2/index.html").read_text(encoding="utf-8")
		start = page.index('data-nudges="special"')
		self.assertIn("special conditions", page[start:page.index("</section>", start)].lower())


if __name__ == "__main__":
	unittest.main()
