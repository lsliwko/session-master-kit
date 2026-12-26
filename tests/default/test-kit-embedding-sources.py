"""Verify the background and live Questions paths share a local cache without any network."""
import json
import math
from pathlib import Path
import runpy
import sqlite3
import sys
import unittest
from unittest.mock import patch
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

fixture = runpy.run_path(str(Path(__file__).with_name("test-kit-question-embeddings.py")))


class EmbeddingSources(unittest.TestCase):
	"""Use the interactive search fixture, including its archived reply and local transport stub."""

	@classmethod
	def setUpClass(cls):
		"""Create a private ledger and cache."""
		fixture["LocalQuestions"].setUpClass()

	def setUp(self):
		"""Give each test its own model digest."""
		self.api = fixture["LocalQuestions"]()
		self.addCleanup(self.api.doCleanups)
		self.api.setUp()
		self.api.tags[0]["digest"] = self.id()
		from smk.dashboard import embedding_sources, question_search
		self.sources = embedding_sources
		self.key = question_search.configured()

	def test_batch_deadline(self):
		"""A slow 16-passage batch has a separate deadline from interactive searches."""
		texts = [f"passage {i}" for i in range(16)]
		with patch.object(self.sources.time, "monotonic", return_value=100):
			self.sources.warm_batch(self.key, texts)
			self.assertEqual(self.api.transport.call_args.args[1], 115)
			self.assertEqual(self.api.sent, texts)
			self.api.search()
			self.assertEqual(self.api.transport.call_args.args[1], 105)

	def test_answers(self):
		"""One targeted job covers the whole conversation, including its archived answer."""
		replies = list(self.sources.question_texts({2}))
		self.assertEqual(len(replies), 2)
		self.assertIn("mechanic", replies[1])
		self.assertEqual(list(self.sources.question_texts(set())), [])
		self.sources.warm_batch(self.key, replies + replies)
		self.assertEqual(self.api.sent, replies)
		self.api.sent.clear()
		self.sources.warm_batch(self.key, self.sources.question_texts())
		self.assertFalse(set(replies).intersection(self.api.sent))
		self.api.sent.clear()
		self.assertTrue(self.api.search())
		self.assertEqual(self.api.sent, ["car repair"])
		self.api.tags[0]["digest"] = "replacement"
		self.api.sent.clear()
		self.sources.warm_batch(self.key, replies)
		self.assertEqual(self.api.sent, replies)

	def test_docs(self):
		"""Read fresh nested Markdown, honour exclusions and reuse unchanged passages without an index."""
		docs = Path(fixture["F"].PROJ, "docs")
		(docs / "guide").mkdir(parents=True)
		(docs / "agent-status").mkdir()
		(docs / "agent-status" / "job.md").write_text("skipped", encoding="utf-8")
		(docs / "open-questions.md").write_text("skipped", encoding="utf-8")
		(docs / "empty.md").touch()
		page = docs / "guide" / "manual.md"
		page.write_text("# Guide\nIntro\n## Next\nExample", encoding="utf-8")
		expected = ["Guide\n# Guide\nIntro", "Guide > Next\n## Next\nExample"]
		counts = []
		stream = self.sources.doc_texts(lambda n, total: counts.append((n, total)))
		first = next(stream)
		self.assertNotIn((2, 2), counts)
		self.sources.warm_batch(self.key, [first, *stream])
		self.assertEqual(counts, [(0, 2), (1, 2), (2, 2)])
		self.assertEqual(self.api.sent, expected)
		self.api.sent.clear()
		page.write_text("# Guide\nIntro\n## Next\nUpdated", encoding="utf-8")
		self.sources.warm_batch(self.key, self.sources.doc_texts())
		self.assertEqual(self.api.sent, ["Guide > Next\n## Next\nUpdated"])

	def test_background_docs_switch(self):
		"""The worker embeds docs only when the switch is on. Off or absent it reads no doc and keeps the old vectors."""
		from smk.dashboard import api_panels, embedding_queue as queue
		page = Path(fixture["F"].PROJ, "docs", "background.md")
		page.parent.mkdir(exist_ok=True)
		page.write_text("# Old\nExample", encoding="utf-8")
		self.addCleanup(page.unlink)
		questions, old = list(self.sources.question_texts()), list(self.sources.doc_texts())
		self.sources.warm_batch(self.key, old)
		page.write_text("# Old\nExample\n# New\nExample", encoding="utf-8")
		new = [text for text in self.sources.doc_texts() if text not in old]
		self.assertEqual(len(new), 1)
		cache = sqlite3.connect(Path(fixture["F"].PROJ, "test-vectors.sqlite"))
		self.addCleanup(cache.close)

		def vectors():
			"""Return the saved vectors of this test's model."""
			return set(cache.execute("select key, vec from emb where model like ?", ("%@" + self.id(),)))

		before = vectors()
		self.assertEqual(len(before), len(old))
		for saved, expected in (({}, questions), ({"semantic_docs": False}, []), ({"semantic_questions": False}, []),
		                        ({"semantic_docs": True}, new)):
			with self.subTest(saved), patch.object(queue, "page_open", return_value=True), patch.object(queue, "Thread") as thread, \
			     queue.running():
				self.api.save(**saved)
				self.api.sent.clear()
				self.api.transport.reset_mock()
				stop, wake = thread.call_args.kwargs["args"]
				with patch.object(self.sources, "doc_texts", wraps=self.sources.doc_texts) as reads, \
				     patch.object(wake, "wait", side_effect=lambda delay: stop.set() if delay >= queue._POLL else None):
					queue._run(stop, wake)
				self.assertCountEqual(self.api.sent, expected)
				self.assertEqual(reads.called, "semantic_docs" in saved and saved["semantic_docs"])
				self.assertEqual(self.api.transport.called, "semantic_questions" not in saved)
				self.assertIsNone(api_panels._panel_sqlite({"general_settings": self.api.settings}, [])["docs_scan"])
				self.assertLessEqual(before, vectors())

	def test_force_rebuild(self):
		"""Drive the protected action and worker against an already warm cache, without timers or a socket."""
		from smk.dashboard import api_panels, embedding_queue as queue, question_search
		page = Path(fixture["F"].PROJ, "docs", "rebuild.md")
		page.parent.mkdir(exist_ok=True)
		page.write_text("\n".join(f"# Section {i}\nExample" for i in range(18)), encoding="utf-8")
		self.addCleanup(page.unlink)
		texts = [*self.sources.question_texts(), *self.sources.doc_texts()]
		self.assertTrue(any("mechanic" in text for text in texts))
		self.assertTrue(any("Section 17" in text for text in texts))
		self.sources.warm_batch(self.key, texts)
		self.api.sent.clear()
		self.sources.warm_batch(self.key, texts)
		self.assertEqual(self.api.sent, [])

		def scans():
			"""Read the same source counts that the dashboard polls during inference."""
			panel = api_panels._panel_sqlite({"general_settings": self.api.settings}, [])
			return panel.get("question_scan"), panel["docs_scan"]

		ledger = self.sources.shared.ledger
		snapshot = ledger.question_snapshot
		discovery, progress = [], []

		def discover(**kwargs):
			"""Observe the panel before the ledger has supplied a total."""
			discovery.append(scans())
			return snapshot(**kwargs)

		def answer(_text):
			"""Record the counts while each passage is still in flight."""
			progress.append(scans())
			return [3, 4]

		self.api.answer = answer
		client = self.api.client
		route = "/api/v2/sqlite/embeddings/rebuild"
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		server = json.loads(client.request("GET", "/api/v2/meta")[2])["data"]["server_id"]
		body = json.dumps({"server_id": server}).encode()
		with patch.object(queue, "Thread") as thread, queue.running():
			stop, wake = thread.call_args.kwargs["args"]
			self.assertEqual(client.request("POST", route, {"Content-Type": "application/json"}, body)[0], 403)
			self.assertEqual(client.request("POST", route, headers, b"{}")[0], 409)
			extra = json.dumps({"server_id": server, "model": "other"}).encode()
			self.assertEqual(client.request("POST", route, headers, extra)[0], 400)
			self.api.save(ollama_embed_model="")
			self.assertEqual(client.request("POST", route, headers, body)[0], 503)
			self.api.save(semantic_docs=False, semantic_questions=False)
			self.assertEqual(client.request("POST", route, headers, body)[0], 202)
			self.assertTrue(wake.is_set())
			self.assertTrue(queue.rebuild_status()["running"])
			self.assertEqual(client.request("POST", route, headers, body)[0], 409)
			self.assertEqual([row["id"] for row in self.api.search()], [1, 3])
			self.assertEqual(self.api.sent, [])
			with patch.object(queue, "_BATCH", 2), patch.object(ledger, "question_snapshot", side_effect=discover):
				with patch.object(wake, "wait", side_effect=lambda delay: stop.set() if delay >= queue._POLL else None):
					queue._run(stop, wake)
			self.assertCountEqual(self.api.sent, texts)
			self.assertIn((dict(processed=0, total=None), None), discovery)
			# The two messages of archived Q2 straddle batches. It counts only after the reply finishes.
			self.assertEqual(progress[:5], [(dict(processed=n, total=4), None) for n in (0, 0, 2, 2, 3)])
			for questions, docs in progress[5:]:
				self.assertIsNone(questions)
				self.assertIsNotNone(docs)
			self.assertEqual(scans(), (None, None))
			self.assertIsNone(queue.question_progress())
			panel = api_panels._panel_sqlite({"general_settings": self.api.settings}, [])
			self.assertFalse(panel["embedding_rebuild"]["running"])
			self.assertIn("Rebuilt", panel["embedding_rebuild"]["message"])
			self.assertEqual(question_search.embedding_plan(), (None, False, False))
			self.api.sent.clear()
			_, cached = question_search.local_vectors(self.key, texts, float("inf"))
			self.assertEqual(len(cached), len(texts))
			for vector in cached:
				self.assertAlmostEqual(math.hypot(*vector), 1.0)
				self.assertAlmostEqual(vector[0], 0.6)
			self.assertEqual(self.api.sent, [])

	def test_rebuild_failure(self):
		"""A model failure unlocks the action without losing working vectors or retrying a forced pass."""
		from smk.dashboard import embedding_queue as queue
		self.sources.warm_batch(self.key, self.sources.question_texts())
		self.api.save(semantic_questions=False, semantic_docs=False)
		progress = []

		def invalid(_text):
			"""Fail a batch while Questions progress is visible."""
			progress.append(queue.question_progress())
			return []

		self.api.answer = invalid
		with patch.object(queue, "Thread") as thread, queue.running():
			stop, wake = thread.call_args.kwargs["args"]
			self.assertTrue(queue.request_rebuild(self.key))
			queue._rebuild_all(self.key, stop, wake)
			self.assertIn("failed", queue.rebuild_status()["message"])
			self.assertIn(dict(processed=0, total=4), progress)
			self.assertIsNone(queue.question_progress())
			self.assertIsNone(queue.docs_progress())
			self.api.save()
			self.api.sent.clear()
			self.sources.warm_batch(self.key, self.sources.question_texts())
			self.assertEqual(self.api.sent, [])
			self.assertTrue(queue.request_rebuild(self.key))

	def test_disabled(self):
		"""A queued batch cannot use a stale configuration."""
		self.api.save(semantic_questions=False, semantic_docs=True)
		with self.assertRaises(ValueError):
			self.sources.warm_batch(self.key, ["text"], (True, True))
		self.api.transport.assert_not_called()
		self.sources.warm_batch(self.key, ["docs"], (False, True))
		self.assertEqual(self.api.sent, ["docs"])
		self.api.transport.reset_mock()
		self.api.save(ollama_embed_model="")
		with self.assertRaises(ValueError):
			self.sources.warm_batch(self.key, ["text"])
		self.api.transport.assert_not_called()

	def test_failures(self):
		"""Missing models and invalid output propagate to the queue for retry."""
		self.api.tags[0]["remote_host"] = "elsewhere"
		with self.assertRaises(ValueError):
			self.sources.warm_batch(self.key, ["text"])
		self.assertFalse(self.api.sent)
		del self.api.tags[0]["remote_host"]
		self.api.answer = lambda text: []
		with self.assertRaises(ValueError):
			self.sources.warm_batch(self.key, ["text"])
		self.api.answer = lambda text: [1, 0] if text == "text" else [1]
		with self.assertRaises(ValueError):
			self.sources.warm_batch(self.key, ["text", "other"])
		self.api.answer = lambda text: [1, 0]
		self.sources.warm_batch(self.key, ["text"])
		self.assertEqual(self.api.sent, ["text", "text", "other", "text"])


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
