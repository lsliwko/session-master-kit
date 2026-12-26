"""Opening one question reads the records of the items which concern it, not the whole ledger, and what it keeps never goes stale."""
import importlib
import json
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import dashfix as F
from dash_request import Client

FILLERS = 6
# where the kit refuses an unknown topic without it, a change of topic says so
NEW_TOPIC = ["--new-topic"] if any("--new-topic" in p.read_text() for p in (ROOT / "session-master-kit" / "smk").rglob("*.py")) else []


class QuestionOpen(unittest.TestCase):
	"""GET /api/v2/questions/N against the whole-ledger answers of the same process."""

	@classmethod
	def setUpClass(cls):
		"""Load the dashboard client from a temporary kit copy."""
		tkit.copy_kit(F.KIT, tkit.kit_dir(root=ROOT), skip=(".state", "__pycache__", "plugins", ))
		Path(F.ENV["HOME"]).mkdir(exist_ok=True)
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.questions = importlib.import_module("smk.dashboard.questions")
		cls.ledger = cls.questions.shared.ledger

	def setUp(self):
		"""Start from an empty ledger with a claimed master, unrelated tasks and two open questions of one topic."""
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		self.cli("claim", "opener")
		self.fillers = [self.task("Filler %d" % i) for i in range(FILLERS)]
		self.low, self.high = self.add("Lower"), self.add("Higher")

	def cli(self, *args):
		"""Run a fixture CLI command and return its output after checking success."""
		return F.cli(*args, check=True)[1]

	def task(self, title):
		"""Add a task and return its number."""
		return int(re.search(r"T(\d+)", self.cli("t-add", "--title", title, "Work"))[1])

	def add(self, title):
		"""Add a question and return its number."""
		return int(re.search(r"added Q(\d+)", self.cli("q-add", "--title", title, "--topic", "Shared topic", "Choose an option"))[1])

	def open(self, n):
		"""GET one question and return its data."""
		code, _, data = self.client.request("GET", "/api/v2/questions/%d" % n, {"Content-Type": "application/json"}, b"")
		self.assertEqual(code, 200, data)
		return json.loads(data)["data"]

	def check(self, *numbers):
		"""What is kept per item gives the same as a replay of the whole ledger."""
		items = importlib.import_module("smk.ledger.items")
		replay = importlib.import_module("smk.ledger.replay")
		records = importlib.import_module("smk.ledger.records")
		revisions = importlib.import_module("smk.ledger.revisions")
		state = revisions.load(self.ledger.ledger_path())
		threads = replay.question_threads(records.facts(state))
		self.assertEqual(items.question_labels(), {n: {k: t[k] for k in ("topic", "project", "project_id") if k in t}
		                                           for n, t in threads.items()})
		waits, links = self.ledger.question_task_waits(), self.questions._question_task_links()
		for n in numbers:
			self.assertEqual(self.ledger.question_task_waits(only=n).get(n), waits.get(n), "waits of Q%d" % n)
			self.assertEqual(self.questions.question_links(n).get(n), links.get(n), "links of Q%d" % n)

	def test_opening_after_an_unrelated_write_reads_no_unrelated_task(self):
		"""The records of tasks which have nothing to do with the question are not projected again."""
		records = importlib.import_module("smk.ledger.records")
		blocked = self.task("Blocked")
		self.cli("t-block", blocked, "--on", "Q%d" % self.high)
		self.open(self.high)
		self.cli("t-status", self.fillers[0], "doing: unrelated")
		seen, real = set(), records.facts

		def counted(state, *args, **kw):
			"""Note which items a replay reads."""
			seen.update(key.partition("/")[0] for key in state.values)
			return real(state, *args, **kw)
		with patch.object(records, "facts", counted):
			data = self.open(self.high)
		self.assertEqual(data["linked_tasks"], [])
		unrelated = {"T%d" % n for n in self.fillers[1:]}
		self.assertEqual(sorted(seen & unrelated), [], "opening a question replayed unrelated tasks")
		self.assertNotIn("Q%d" % self.low, seen, "opening a question replayed another question")
		self.check(self.low, self.high)

	def test_waits_and_links_follow_later_writes(self):
		"""A wait, a link, a dependency, a finished task and an archived one show after the question was opened before."""
		self.check(self.low, self.high)
		first, second = self.task("First"), self.task("Second")
		self.cli("t-link", first, "--q", self.high)
		self.assertEqual(self.open(self.high)["linked_tasks"], [{"id": first, "source": "link"}])
		self.check(self.high)
		self.cli("t-block", second, "--on", "Q%d" % self.high)
		self.check(self.high)
		self.assertTrue(self.ledger.question_task_waits(only=self.high)[self.high])
		dependency = self.task("Dependency")
		self.cli("t-block", second, "--on", "Q%d,T%d" % (self.high, dependency))
		self.check(self.high)
		self.cli("t-done", dependency, "done")
		self.check(self.high)
		self.cli("t-done", first, "done")
		self.cli("archive-state", "--older-than", "0", "--only", "ledger")
		self.assertEqual(self.open(self.high)["linked_tasks"], [])
		self.check(self.low, self.high)

	def test_links_of_even_and_odd_task_numbers_show_after_a_warm_read(self):
		"""Every linked task is found, whatever its number."""
		tasks = [self.task("First"), self.task("Second")]
		self.assertEqual({t % 2 for t in tasks}, {0, 1})
		for task in tasks:
			self.cli("t-link", task, "--q", self.high)
		for _ in range(2):
			self.assertEqual(sorted(row["id"] for row in self.open(self.high)["linked_tasks"]), tasks)

	def test_an_archived_question_keeps_the_task_it_came_from(self):
		"""The add event of an archived question still tells that the task link is where it came from."""
		task = self.task("Origin")
		asked = int(re.search(r"added Q(\d+)", self.cli("q-add", "--task", task, "--title", "From a task", "--topic", "Shared topic", "Choose an option"))[1])
		self.cli("t-link", task, "--q", asked)
		self.check(asked)
		self.cli("q-answer", asked, "yes")
		self.cli("q-handled", asked)
		self.cli("q-done", asked, "settled")
		self.cli("archive-state", "--older-than", "0", "--only", "ledger")
		items = importlib.import_module("smk.ledger.items")
		self.assertIn("archive/Q%d" % asked, items._index()[0].values, "the question was not archived")
		self.check(asked)

	def test_topic_file_follows_a_change_of_the_lower_question(self):
		"""The export name of a topic comes from its lowest question, also when that one changes."""
		before = self.open(self.high)
		self.cli("q-topic", self.low, "Other topic", *NEW_TOPIC)
		after = self.open(self.high)
		self.assertNotEqual(before, after)
		self.check(self.low, self.high)

	def test_labels_follow_the_project_setting(self):
		"""A change of the only setting a thread depends on makes the labels again."""
		host = importlib.import_module("smk.ledger.host")
		items = importlib.import_module("smk.ledger.items")
		real = host.up
		for projects in (object(), None):
			with patch.object(host, "up", lambda name: projects if name == "PROJECTS" else real(name)):
				self.assertEqual("project_id" in items.question_labels()[self.low], bool(projects))


if __name__ == "__main__":
	unittest.main()
