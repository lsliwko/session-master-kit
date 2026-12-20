"""Verify the background and live Questions paths share a local cache without any network."""
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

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
		from smk.search import doc_hybrid
		texts = [f"passage {i}" for i in range(16)]
		with patch.object(self.sources.time, "monotonic", return_value=100):
			self.sources.warm_batch(self.key, texts)
			self.assertEqual(self.api.transport.call_args.args[1], 115)
			self.assertEqual(self.api.sent, texts)
			self.api.search()
			self.assertEqual(self.api.transport.call_args.args[1], 102)
		self.assertEqual(doc_hybrid._BUDGET, 2)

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

	def test_disabled(self):
		"""A queued batch cannot use a stale configuration."""
		self.api.save(semantic_questions=False)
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
