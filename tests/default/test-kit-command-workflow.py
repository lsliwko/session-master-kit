"""Check that task and question commands agree with the dashboard throughout one workflow."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashfix as F
from dash_request import Client
import kit as tkit
sys.path.pop(0)


class CommandWorkflow(unittest.TestCase):
	"""Use the real CLI and socket-free dashboard against the same temporary ledger."""

	def setUp(self):
		"""Start with an empty ledger and one master."""
		tkit.copy_kit(F.KIT)
		Path(F.ENV["HOME"]).mkdir(exist_ok=True)
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		env = patch.dict(os.environ, F.ENV)
		env.start()
		self.addCleanup(env.stop)
		self.cli("claim", "workflow")
		self.client = Client(F.KIT)

	def cli(self, *args):
		"""Fail on command errors and return the command output."""
		return F.cli(*args, check=True)[1]

	def get(self, path):
		"""Read a live API view without starting a server."""
		status, _, raw = self.client.request("GET", "/api/v2/" + path)
		self.assertEqual(status, 200, raw[:500])
		return json.loads(raw)["data"]

	def check_link(self, state, question_open):
		"""The task dependency and question detail must reflect the same decision."""
		task = self.get("tasks/1")
		self.assertEqual(task["state"], state)
		self.assertEqual([(q["id"], q["state"]) for q in task["linked_questions"]],
		                 [(1, "open" if question_open else "answered")])
		question = self.get("questions/1")
		self.assertEqual(question["open"], question_open)
		return question

	def test_decision_through_release_and_reopen(self):
		"""Reopening restores a dependency, closing releases it, and task lists follow the final state."""
		self.assertIn("T1", self.cli("t-add", "--title", "Export", "Build an export"))
		self.assertIn("Q1", self.cli("q-add", "--title", "Format", "--task", 1, "--blocks", 1,
		                            "--default", "a", "Which format?\n(a) CSV\n(b) JSON"))
		self.cli("t-block", 1, "--on", "Q1")
		first = self.check_link("blocked", True)
		self.cli("q-answer", 1, "CSV")
		self.assertFalse(self.check_link("idle", False)["answer_handled"])
		self.cli("q-handled", 1, "Implemented CSV")
		self.assertTrue(self.get("questions/1")["answer_handled"])
		self.cli("q-reopen", 1, "--default", "a", "Include JSON too?\n(a) Yes\n(b) No")
		self.assertGreater(self.check_link("blocked", True)["revision"], first["revision"])

		ledger = Path(F.ENV["MASTER_LEDGER_FILE"])
		before = ledger.read_bytes()
		code, output = F.cli("q-handled", 1, "Stale receipt")
		self.assertNotEqual(code, 0, output)
		self.assertIn("Q1", output)
		self.assertEqual(ledger.read_bytes(), before)

		self.cli("q-done", 1, "Additional format withdrawn")
		self.assertEqual(self.check_link("idle", False)["closure"], "master")
		rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
		answers = [e for e in rows if e["kind"] == "q" and e["event"] == "answer"]
		self.assertEqual([e["answer_id"] for e in rows if e["event"] == "handled"], [answers[0]["answer_id"]])
		self.assertEqual(answers[-1]["closure"], "master")
		self.assertIsNone(answers[-1].get("answer_id"))

		self.cli("t-prerelease", 1, "Export ready")
		self.assertEqual(self.get("tasks/1")["state"], "prerelease")
		self.cli("t-done", 1, "Released")
		self.assertFalse(self.get("tasks/1")["open"])
		tasks = self.get("tasks")
		self.assertEqual(tasks["open"], [])
		self.assertEqual([(t["id"], t["state"]) for t in tasks["recent_done"]], [(1, "done")])
		self.cli("t-reopen", 1)
		self.assertTrue(self.get("tasks/1")["open"])
		tasks = self.get("tasks")
		self.assertEqual([t["id"] for t in tasks["open"]], [1])
		self.assertEqual(tasks["recent_done"], [])


if __name__ == "__main__":
	unittest.main()
