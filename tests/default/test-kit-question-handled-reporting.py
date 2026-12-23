"""Offline checks that q-handled and the question-review text report each outcome without inventing an acknowledgement."""
import json
import os
from pathlib import Path
import re
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import dashfix as F
from dash_request import Client


class QuestionHandledReporting(unittest.TestCase):
	"""Check q-handled outcomes (new, repeated, reopened, unknown) and the answered-question review text."""

	@classmethod
	def setUpClass(cls):
		"""Load the ledger from a temporary kit copy."""
		tkit.copy_kit(F.KIT, tkit.kit_dir(root=ROOT), skip=(".state", "__pycache__", "plugins", ))
		Path(F.ENV["HOME"]).mkdir(exist_ok=True)
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.master = cls.client.api.D.M
		cls.ledger = cls.master._submod("ledger")
		cls.review = cls.master._submod("question_review")

	def setUp(self):
		"""Start from an empty ledger and a claimed master."""
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		for path in (self.master.INBOX, self.master.INBOX + ".offset", self.master.CURSOR, self.master.LOCK, self.master.FENCE_FILE):
			Path(path).unlink(missing_ok=True)
		F.cli("claim", "reporter", check=True)

	def cli(self, *args):
		"""Run a fixture CLI command; return (exit code, output)."""
		return F.cli(*args)

	def answered(self, title):
		"""Add a question and answer it; return its number."""
		n = int(re.search(r"added Q(\d+)", F.cli("q-add", "--title", title, "Choose", check=True)[1])[1])
		F.cli("q-answer", n, "Yes", check=True)
		return n

	def receipts(self, n):
		"""Handling receipts written for question N."""
		return [e for e in self.ledger.ledger_events() if e["kind"] == "q" and e["event"] == "handled" and e["id"] == n]

	def test_q_handled_reports_new_repeat_reopened_and_unknown_outcomes(self):
		"""A repeat is reported as unchanged, a reopened answer and an unknown question are refused, and no extra receipt appears."""
		n = self.answered("Reporting")
		code, out = self.cli("q-handled", n, "Done once")
		self.assertEqual(code, 0, out)
		self.assertIn(f"Answers handled: Q{n}", out)
		self.assertEqual([e["note"] for e in self.receipts(n)], ["Done once"])
		code, out = self.cli("q-handled", n, "Second note")
		self.assertEqual(code, 0, out)
		self.assertNotIn("Answers handled", out)
		self.assertIn(f"Already handled, unchanged (note not recorded): Q{n}", out)
		self.assertEqual(len(self.receipts(n)), 1)
		code, out = self.cli("q-handled", 99)
		self.assertNotEqual(code, 0)
		self.assertIn("No tracked answer for Q99", out)
		m = self.answered("Reopened later")
		F.cli("q-reopen", m, "Decide again", check=True)
		code, out = self.cli("q-handled", m)
		self.assertNotEqual(code, 0)
		self.assertIn("answer was reopened", out)
		self.assertEqual(self.receipts(m), [])
		self.assertEqual(self.ledger.unhandled_answers(), [])
		F.cli("q-answer", m, "Again", check=True)
		code, out = self.cli("q-handled", f"{m},{n}")
		self.assertEqual(code, 0, out)
		self.assertIn(f"Answers handled: Q{m}", out)
		self.assertIn(f"Already handled, unchanged: Q{n}", out)

	def test_locked_receipts_skip_reopened_answers_and_refuse_invalid_batches(self):
		"""Old reopened + new answers: only the new one is receipted; a batch with an invalid question writes nothing."""
		n = self.answered("Mixed")
		first = self.ledger.unhandled_answers()[0]["answer_id"]
		F.cli("q-reopen", n, "Decide again", check=True)
		F.cli("q-answer", n, "Second", check=True)
		second = self.ledger.unhandled_answers()[0]["answer_id"]
		other = self.answered("Other")
		code, out = self.cli("q-handled", f"{other},99")
		self.assertNotEqual(code, 0)
		self.assertIn("No tracked answer for Q99", out)
		self.assertEqual([self.receipts(other), self.receipts(n)], [[], []])
		code, out = self.cli("q-handled", f"{n},{other}")
		self.assertEqual(code, 0, out)
		self.assertIn(f"Answers handled: Q{n}, Q{other}", out)
		self.assertEqual([e["answer_id"] for e in self.receipts(n)], [second])
		self.assertNotIn(first, [e["answer_id"] for e in self.receipts(n)])
		code, out = self.cli("q-handled", f"{n},{other}")
		self.assertEqual(code, 0, out)
		self.assertNotIn("Answers handled", out)
		self.assertIn(f"Already handled, unchanged: Q{n}, Q{other}", out)
		self.assertEqual(len(self.receipts(n)) + len(self.receipts(other)), 2)

	def test_q_done_writes_explicit_closure_marker_only_for_new_master_closes(self):
		"""q-done stores closure=master; legacy close text and a normal answer carry no marker, and a reopen clears it."""
		legacy = 7
		lf.append(F.ENV["MASTER_LEDGER_FILE"], {"kind": "q", "id": legacy, "event": "add", "title": "Legacy"},
		                                           {"kind": "q", "id": legacy, "event": "answer", "text": "Closed by the master: looks like a closure"})
		closed = int(re.search(r"added Q(\d+)", F.cli("q-add", "--title", "Closing", "Choose", check=True)[1])[1])
		F.cli("q-done", closed, "obsolete", check=True)
		answer = [e for e in self.ledger.ledger_events() if e["kind"] == "q" and e["id"] == closed and e["event"] == "answer"]
		self.assertEqual([(e.get("closure"), e.get("answer_id")) for e in answer], [("master", None)])
		answered = self.answered("Answered")
		events = self.ledger.ledger_events()
		threads = self.ledger.question_threads(events)
		self.assertEqual(threads[closed].get("closure"), "master")
		self.assertEqual(threads[closed]["messages"][-1].get("closure"), "master")
		self.assertNotIn("closure", threads[legacy])
		self.assertNotIn("closure", threads[answered])
		self.assertIn("Closure: master", self.cli("q-show", closed)[1])
		self.assertNotIn("Closure:", self.cli("q-show", legacy)[1])
		F.cli("q-reopen", closed, "Open again", check=True)
		self.assertNotIn("closure", self.ledger.question_threads(self.ledger.ledger_events())[closed])

	def test_review_text_separates_answered_from_open_questions(self):
		"""Answered, not handled questions are counted and explained apart from open ones; q-done advice is not applied to them."""
		rows = [{"n": 1, "title": "Open one", "asked": 90000, "changed": 90000, "hints": [], "answered": False},
		        {"n": 2, "title": "Answered one", "asked": 90000, "changed": 90000, "hints": ["answered but not handled (master.py q-handled 2 once done)"], "answered": True}]
		text = self.review.compose(rows, 2)
		self.assertIn("1 open question not touched for over 24 h (plus 1 answered, not handled).", text)
		self.assertIn("Answered ones (no q-done)", text)
		self.assertIn("Never mark an answer handled that has not been acted on.", text)
		only_open = self.review.compose(rows[:1], 1)
		self.assertIn("1 open question not touched for over 24 h.", only_open)
		self.assertNotIn("Answered ones (no q-done)", only_open)
		self.assertEqual(json.loads(json.dumps(rows[1]))["answered"], True)


if __name__ == "__main__":
	unittest.main()
