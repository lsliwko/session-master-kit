"""Offline queue and lifecycle checks. The clock, ledger and embedding provider are synthetic."""
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger_fixture import legacy
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
from smk import dashboard
from smk.dashboard import embedding_queue as queue


class EmbeddingQueue(unittest.TestCase):
	"""Drive the worker without sockets, wall-clock deadlines or live project data."""

	def setUp(self):
		"""Create isolated ledger and warm-cache stand-ins."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.path = Path(tmp.name) / "ledger.jsonl"
		self.stop = Event()
		self.wake = Event()
		self.sources = Mock()
		self.sources.question_texts.side_effect = lambda ids=None: ["initial"] if ids is None else sorted(map(str, ids))
		self.sources.doc_texts.side_effect = self.docs
		self.calls = []
		self.sources.warm_batch.side_effect = lambda key, batch, modes: self.calls.append((key, batch))
		shared = Mock()
		shared.ledger.ledger_path.return_value = self.path
		for override in (patch.object(queue, "shared", shared),
		                 patch.object(dashboard, "embedding_sources", self.sources, create=True)):
			override.start()
			self.addCleanup(override.stop)
		page = patch.object(queue, "_page", None)
		page.start()
		self.addCleanup(page.stop)
		queue.page_seen()
		self.addCleanup(queue._report, None)
		self.work = queue._Queue("model", self.stop)

	def docs(self, progress):
		"""Report one file per passage, spanning multiple batches."""
		progress(0, 21)
		for i in range(21):
			yield f"doc{i}"
			progress(i + 1, 21)

	def write(self, *keys):
		"""Simulate published ledger revisions from any writer."""
		with self.path.open("a", encoding="utf-8") as f:
			for key in keys:
				f.write(json.dumps({"put": {key: {}}}) + "\n")

	def test_priority_and_sweep(self):
		"""Drain coalesced answers before resuming the scan. Receipts and tasks never enqueue."""
		self.write("Q9")
		self.work.step(0)
		self.assertEqual(len(self.calls[0][1]), 16)
		self.assertEqual(queue.docs_progress(), {"processed": 14, "total": 21})
		queue.docs_progress()["total"] = 99
		self.write("Q1", "Q1/2", "Q1", "T9", "Q7/read", "Q2")
		self.work.step(5)
		self.assertEqual(self.calls[-1], ("model", ["1", "2"]))
		self.assertEqual(queue.docs_progress()["total"], 21)
		self.work.step(6)
		self.assertEqual(self.calls[-1][1], [f"doc{i}" for i in range(15, 21)])
		self.work.step(7)
		self.assertIsNone(queue.docs_progress())
		self.work.step(10)
		self.assertEqual(len(self.calls), 3)
		self.work.step(queue._SWEEP)
		self.assertEqual(self.calls[-1], self.calls[0])

	def test_one_saved_question_is_one_batch(self):
		"""All passages of a saved question go to the cache together."""
		self.work.step(0)
		self.sources.question_texts.side_effect = lambda ids=None: [f"p{i}" for i in range(40)]
		self.write("Q3")
		self.work.step(5)
		self.assertEqual(len(self.calls[-1][1]), 40)
		self.assertEqual(len(self.calls), 2)

	def test_closed_page(self):
		"""Without a page nothing is planned or embedded; a request of a page wakes the worker."""
		queue._page -= queue._PAGE + 1
		self.assertFalse(queue.page_open())
		with patch.object(queue.question_search, "embedding_plan") as plan, \
		     patch.object(self.wake, "wait", side_effect=lambda delay: self.stop.set()):
			queue._run(self.stop, self.wake)
		plan.assert_not_called()
		self.assertEqual(self.calls, [])
		with patch.object(queue, "_wake", self.wake):
			self.wake.clear()
			queue.page_seen()
			self.assertTrue(self.wake.is_set() and queue.page_open())

	def test_seal(self):
		"""A shorter active ledger starts at byte zero."""
		self.write("Q1", "Q2", "Q3")
		self.work.step(0)
		self.path.unlink()
		self.write("Q8")
		self.work.step(5)
		self.assertEqual(self.calls[-1][1], ["8"])
		self.work.step(6)
		self.assertEqual(self.calls[-1], self.calls[0])

	def test_changes(self):
		"""Detect a published answer and archived question without consuming an incomplete line."""
		from smk.ledger import records, revisions
		state = revisions.State()
		add = records.command(state, [dict(kind="q", event="add", id=7, title="Question", text="What?")], staged=True)
		state.apply(add)
		self.path.write_bytes(revisions.encode(add))
		cursor, ids = queue._changes(None)
		self.assertFalse(ids)
		answer = records.command(state, [dict(kind="q", event="answer", id=7, text="Response")], staged=True)
		state.apply(answer)
		archive = legacy(state, by="test", project="home", ts="2026-12-01",
		                          op="archive", put={"archive/Q2": {"project_id": "home"}})
		with self.path.open("ab") as file:
			file.write(revisions.encode(answer) + revisions.encode(archive)[:-5])
		cursor, ids = queue._changes(cursor)
		self.assertEqual(ids, {7})
		with self.path.open("ab") as file:
			file.write(revisions.encode(archive)[-5:])
		cursor, ids = queue._changes(cursor)
		self.assertEqual(ids, {2})
		self.assertEqual(queue._changes(cursor), (cursor, set()))

	def test_last_file(self):
		"""Progress of a single long file stays below 100 percent during its final request."""
		def long_file(progress):
			"""Yield a single document spanning two batches."""
			progress(0, 1)
			yield from ("text" for _ in range(18))
			progress(1, 1)

		self.sources.doc_texts.side_effect = long_file
		self.sources.warm_batch.side_effect = lambda key, batch, modes: self.calls.append(queue.docs_progress())
		for now in range(3):
			self.work.step(now)
		self.assertEqual(self.calls, [{"processed": 0, "total": 1}] * 2)
		self.assertIsNone(queue.docs_progress())

	def test_concurrent_append(self):
		"""A later revision must remain on the far side of the observed end offset."""
		self.write("Q2")
		initial, _ = queue._changes(None)
		self.write("Q3")
		observed = self.path.stat()
		self.write("Q4")
		with patch.object(queue.os, "fstat", return_value=observed):
			cursor, ids = queue._changes(initial)
		self.assertEqual(ids, {3})
		self.assertEqual(queue._changes(cursor)[1], {4})

	def test_disabled_and_change(self):
		"""Old work is discarded when disabled or when a new model takes over."""
		keys = iter([None, "one", "two", None])
		observations = []

		def tick(delay):
			"""Advance one synthetic clock tick."""
			observations.append(queue.docs_progress())
			if len(observations) == 4:
				self.stop.set()

		with patch.object(queue.question_search, "embedding_plan", side_effect=lambda: (next(keys), True, True)), patch.object(self.wake, "wait", tick):
			queue._run(self.stop, self.wake)
		self.assertEqual([key for key, _ in self.calls], ["one", "two"])
		self.assertEqual(self.calls[0][1], self.calls[1][1])
		self.assertEqual([bool(row) for row in observations], [False, True, True, False])

	def test_switch_sources(self):
		"""A switch retires pending passages even if the model stays the same."""
		plans = [("x", False, True), ("x", True, False), (None, False, False)]
		waits = []
		with patch.object(queue.question_search, "embedding_plan", side_effect=plans), \
		     patch.object(self.wake, "wait", side_effect=lambda delay: waits.append(delay) or (self.stop.set() if len(waits) == 3 else None)):
			queue._run(self.stop, self.wake)
		self.assertEqual(self.calls, [("x", [f"doc{i}" for i in range(16)]), ("x", ["initial"])])
		self.assertIsNone(queue.docs_progress())

	def test_error(self):
		"""A provider failure clears progress and delays the next background attempt."""
		self.sources.warm_batch.side_effect = TimeoutError
		with patch.object(queue.question_search, "embedding_plan", return_value=("x", True, True)), \
		     patch.object(self.wake, "wait", side_effect=lambda delay: self.stop.set()) as wait:
			queue._run(self.stop, self.wake)
		wait.assert_called_once_with(60)
		self.assertIsNone(queue.docs_progress())

	def test_model_change_during_backoff(self):
		"""An interrupted retry starts a fresh pass over both sources and drains every batch."""
		model = ["unavailable"]
		delays = []

		def warm(key, texts, modes):
			"""The old model cannot serve any passages."""
			if key == "unavailable":
				raise TimeoutError
			self.calls.extend((key, text) for text in texts)

		def tick(delay):
			"""Simulate a save while the worker waits after a model failure."""
			delays.append(delay)
			self.assertFalse(self.wake.is_set())
			if len(delays) == 1:
				model[0] = "replacement"
				queue.settings_changed()
				self.assertTrue(self.wake.is_set())
			elif delay == queue._POLL or len(delays) >= 5:
				self.stop.set()

		self.sources.warm_batch.side_effect = warm
		with patch.object(queue, "_wake", self.wake), patch.object(queue.question_search, "embedding_plan", side_effect=lambda: (model[0], True, True)), \
		     patch.object(self.wake, "wait", tick):
			queue._run(self.stop, self.wake)
		self.assertEqual(delays, [60, 0.25, 0.25, queue._POLL])
		self.assertEqual(self.calls, [("replacement", s) for s in ["initial"] + [f"doc{i}" for i in range(21)]])

	def test_restart(self):
		"""Leaving the server closes the worker and suppresses its late progress updates."""
		with patch.object(queue, "Thread") as thread:
			with queue.running():
				stop, wake = thread.call_args[1]["args"]
				queue.settings_changed()
				self.assertTrue(wake.is_set())
				wake.clear()
				queue._report(stop, 1, None)
				self.assertEqual(queue.docs_progress(), {"processed": 1, "total": None})
			self.assertTrue(stop.is_set())
			self.assertTrue(wake.is_set())
			self.assertIsNone(queue._wake)
			thread.return_value.join.assert_called_once()
			queue._report(stop, 2, 12)
			self.assertIsNone(queue.docs_progress())


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
