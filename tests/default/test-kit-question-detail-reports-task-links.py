"""Offline checks that a question reports the tasks linked to it (provenance, later t-link) apart from wait-only dependencies."""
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


class QuestionDetailReportsTaskLinks(unittest.TestCase):
	"""Check `linked_tasks` on /api/v2/questions/N and on the answered list rows."""

	@classmethod
	def setUpClass(cls):
		"""Load the dashboard client from a temporary kit copy."""
		tkit.copy_kit(F.KIT, tkit.kit_dir(root=ROOT), skip=(".state", "__pycache__", "plugins", ))
		Path(F.ENV["HOME"]).mkdir(exist_ok=True)
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.ledger = importlib.import_module("smk.dashboard.questions").shared.ledger

	def setUp(self):
		"""Start from an empty ledger and a claimed master."""
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		F.cli("claim", "linker", check=True)

	def cli(self, *args):
		"""Run a fixture CLI command and return its output after checking success."""
		return F.cli(*args, check=True)[1]

	def request(self, path=""):
		"""GET a question API path and return its data."""
		code, _, data = self.client.request("GET", "/api/v2/questions" + path, {"Content-Type": "application/json"}, b"")
		self.assertEqual(code, 200, data)
		return json.loads(data).get("data")

	def add(self, title, *flags):
		"""Add a question and return its number."""
		return int(re.search(r"added Q(\d+)", self.cli("q-add", "--title", title, *flags, "Choose an option"))[1])

	def test_later_t_link_provenance_and_wait_only_dependencies_are_told_apart(self):
		"""A t-link after the question was added shows up as source link; provenance keeps `tasks`; a wait-only block is not a link."""
		self.cli("t-add", "--title", "One", "Work")
		self.cli("t-add", "--title", "Two", "Work")
		self.cli("t-add", "--title", "Three", "Work")
		later, original, waiting = self.add("Linked later"), self.add("Original", "--task", "T2"), self.add("Wait only")
		self.assertEqual(self.request(f"/{later}")["linked_tasks"], [])
		self.cli("t-link", 1, "--q", later)
		self.cli("t-link", 2, "--q", original)	# already provenance: still reported once, as provenance
		self.cli("t-block", 3, "--on", f"Q{waiting}")
		detail = self.request(f"/{later}")
		self.assertEqual((detail["tasks"], detail["linked_tasks"]), ([], [{"id": 1, "source": "link"}]))
		detail = self.request(f"/{original}")
		self.assertEqual((detail["tasks"], detail["linked_tasks"]), ([2], [{"id": 2, "source": "provenance"}]))
		detail = self.request(f"/{waiting}")
		self.assertEqual((detail["tasks"], detail["linked_tasks"]), ([], []))
		self.assertEqual(detail["blocking_tasks"], [3])

	def test_answered_questions_keep_reporting_their_links(self):
		"""After the answer, the detail and the answered list rows still report the link; repeated reads agree."""
		self.cli("t-add", "--title", "One", "Work")
		n = self.add("Answered link")
		self.cli("t-link", 1, "--q", n)
		self.cli("q-answer", n, "Yes")
		expected = [{"id": 1, "source": "link"}]
		self.assertEqual(self.request(f"/{n}")["linked_tasks"], expected)
		row = next(q for q in self.request()["other"] if q["id"] == n)
		self.assertEqual((row["tasks"], row["linked_tasks"]), ([], expected))
		self.assertEqual(self.request(f"/{n}")["linked_tasks"], expected)

	def test_unavailable_links_are_null_not_empty_and_looked_up_once(self):
		"""A failing index gives linked_tasks null (known absence stays []), one lookup for a whole list, and no cache poisoning."""
		first, second = self.add("First"), self.add("Second")	# no task yet: the task-side glue never calls task_facts
		self.cli("q-answer", second, "Yes")
		with patch.object(self.ledger, "task_facts", side_effect=RuntimeError("index broken")) as facts:
			self.assertIsNone(self.request(f"/{first}")["linked_tasks"])
			self.assertEqual(facts.call_count, 1)
			facts.reset_mock()
			row = next(q for q in self.request()["other"] if q["id"] == second)
			self.assertIsNone(row["linked_tasks"])
			self.assertEqual(facts.call_count, 1)	# one lookup for the whole list, not one per question
		self.assertEqual(self.request(f"/{first}")["linked_tasks"], [])	# the failure was not remembered: known absence again
		self.cli("t-add", "--title", "One", "Work")
		self.cli("t-link", 1, "--q", first)
		self.assertEqual(self.request(f"/{first}")["linked_tasks"], [{"id": 1, "source": "link"}])
		self.assertEqual(self.request(f"/{second}")["linked_tasks"], [])

	def test_no_ledger_mode_is_unavailable_and_rows_are_fresh_copies(self):
		"""Without the ledger the index is None and nothing is looked up; returned indexes and rows are never shared."""
		self.cli("t-add", "--title", "One", "Work")
		n = self.add("Copies")
		self.cli("t-link", 1, "--q", n)
		D = self.client.api.D
		with patch.object(self.ledger, "ledger_mode", return_value=False), patch.object(self.ledger, "task_facts") as facts:
			self.assertIsNone(D._question_task_links())
			self.assertEqual(facts.call_count, 0)
		one, two = D._question_task_links(), D._question_task_links()
		self.assertEqual(one[n], [{"id": 1, "source": "link"}])
		one[n][0]["id"] = 99
		one[n].append({"id": 5, "source": "link"})
		self.assertEqual(two[n], [{"id": 1, "source": "link"}])
		self.assertEqual(D._question_task_links()[n], [{"id": 1, "source": "link"}])
		rows = [D._question_detail("### Q%d | x\n- Question: q\n" % n, (), one)["linked_tasks"] for _ in range(2)]
		self.assertIsNot(rows[0], rows[1])
		rows[0][0]["source"] = "changed"
		self.assertEqual(one[n][0]["id"], 99)
		self.assertEqual(rows[1][0]["source"], "link")


if __name__ == "__main__":
	unittest.main()
