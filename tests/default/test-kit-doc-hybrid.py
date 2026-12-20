"""Exercise agent docs ranking with a temporary project and a local model stub."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

fixture = runpy.run_path(str(Path(__file__).with_name("test-kit-question-embeddings.py")))


class HybridDocs(unittest.TestCase):
	"""Use the production warmer, search index, provider settings and command handler."""

	@classmethod
	def setUpClass(cls):
		"""Build a tiny documentation index in the local model fixture."""
		fixture["LocalQuestions"].setUpClass()
		from smk.search import doc_hybrid, doc_search
		cls.hybrid, cls.cli = doc_hybrid, doc_search
		cls.db = doc_search.connect()
		cls.addClassCleanup(cls.db.close)
		cls.options = dict(project=fixture["F"].PROJ, config=doc_search._CONF, state=fixture["F"].STATE)
		cls.entries = [("Parking", "Car park"), ("Transport", "A mechanic services automobiles"),
		               ("Repairs", "Car repair guide"), ("Draft", "Uncached mechanic")]
		for i, (heading, text) in enumerate(cls.entries, 1):
			cls.db.execute("insert into chunks values(?,?,1,2,?,?)", (i, "docs/%d.md" % i, heading, text))
			cls.db.execute("insert into fts(rowid,heading,text) values(?,?,?)", (i, heading, text))
		cls.db.commit()

	def setUp(self):
		"""Warm three passages for a unique digest, keeping the fourth uncached."""
		from smk.dashboard import embedding_sources, question_search
		from smk.search import helper_llm
		self.api = fixture["LocalQuestions"]()
		self.addCleanup(self.api.doCleanups)
		self.api.setUp()
		self.api.tags[0]["digest"] = self.id()
		embedding_sources.warm_batch(question_search.configured(),
		                             [helper_llm.doc_chunk_text(*entry) for entry in self.entries[:3]])
		self.api.sent.clear()
		self.api.transport.reset_mock()
		self.query = "car repair"
		self.keyword = self.cli.search(self.db, self.query, 3)

	def rank(self, **options):
		"""Run a query using the same options as the docs CLI."""
		return self.hybrid.rank(self.db, self.query, 3, self.keyword, **{**self.options, **options})

	def test_rank(self):
		"""Semantic-only rows are discoverable. Equal-weight reciprocal ranks favor an overlap."""
		prepared = self.hybrid.prepare(self.db, **self.options)
		self.assertEqual(len(prepared[2]), 3)
		semantic, hybrid = self.rank(prepared=prepared)
		self.assertEqual(semantic[0][3], "Transport")
		self.assertEqual([row[3] for row in hybrid], ["Repairs", "Parking", "Transport"])
		self.assertAlmostEqual(hybrid[0][5], 1 / 61 + 1 / 63)
		self.assertEqual(self.api.sent, [self.query])
		self.api.tags[0]["digest"] = "replacement"
		self.assertEqual(self.rank(prepared=prepared), (None, self.keyword))
		self.assertEqual(self.rank(), (None, self.keyword))
		self.assertEqual(self.api.sent, [self.query])

	def test_cmd_q(self):
		"""Ordinary queries blend both rankings. Both keyword-only spellings skip model calls."""
		for flags in (["--no-helper"], ["--no-hybrid"], [], ["--hybrid"]):
			args = self.cli.parse_args(["q", self.query] + flags)
			with redirect_stdout(io.StringIO()) as output:
				args.f(args, c=self.db)
			self.assertEqual("Transport" in output.getvalue(), not flags or "--hybrid" in flags)
		self.assertEqual(self.api.sent, [self.query, self.query])
		for other in ("--helper", "--no-helper", "--no-hybrid"):
			with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
				self.cli.parse_args(["q", self.query, "--hybrid", other])

	def test_semantic_switch(self):
		"""A docs opt-out wins over explicit hybrid requests, independently of Questions."""
		self.api.save(semantic_docs=False, semantic_questions=True)
		for flags in ([], ["--hybrid"], ["--helper"]):
			args = self.cli.parse_args(["q", self.query] + flags)
			with redirect_stdout(io.StringIO()) as output, patch.object(self.cli, "_helper_module") as helper:
				self.assertEqual(args.f(args, c=self.db), len(self.keyword))
				helper.assert_not_called()
			self.assertIn("Repairs", output.getvalue())
			self.assertNotIn("Transport", output.getvalue())
		self.api.transport.assert_not_called()
		self.api.save(semantic_docs=True, semantic_questions=False)
		self.assertEqual(self.rank()[0][0][3], "Transport")

	def test_semantic_only(self):
		"""Match a synonym even when the keyword list is empty, and ignore the passage after an edit."""
		self.query = "garage"
		self.api.answer = lambda _: [1, 0]
		self.keyword = self.cli.search(self.db, self.query, 3)
		self.assertEqual(self.keyword, [])
		semantic, hybrid = self.rank()
		self.assertEqual(semantic[0][3], "Transport")
		self.assertEqual(hybrid[0][3], "Transport")
		self.db.execute("update chunks set text='Edited' where heading='Transport'")
		self.addCleanup(self.db.rollback)
		self.assertNotIn("Transport", [row[3] for row in self.rank()[1]])
		self.assertEqual(self.api.sent, [self.query, self.query])

	def test_shared_query(self):
		"""The dashboard and MCP worker use a guarded row factory and the same CLI entry point."""
		from smk.dashboard import index
		self.addCleanup(setattr, self.db, "row_factory", self.db.row_factory)
		for http in (True, False):
			for option in (None, False, True):
				params = {"q" if http else "query": self.query}
				if option is not None:
					params["hybrid"] = str(option).lower() if http else option
				op, options = index.query_options("docs", params, http=http)
				result = index._query(self.cli, self.db, "docs", op, lambda path: path.startswith("docs/"), **options)
				self.assertEqual("Transport" in result["text"], option is not False)
				self.assertEqual("doc-search.py useful " in result["text"], option is not False)
				self.assertEqual(result["count"], 3 if option is not False else 2)
		self.assertEqual(self.api.sent, [self.query] * 4)

	def test_report(self):
		"""Use the printed command once. Unanswered, failed and keyword-only searches cannot create a rating."""
		from smk.base.errors import KitError
		from smk.dashboard import api_panels
		from smk.search import doc_feedback
		state = Path(self.cli.STATE, "docs-usefulness.json")
		state.unlink(missing_ok=True)
		self.addCleanup(state.unlink, missing_ok=True)

		def query(*flags):
			"""Return the actual CLI output from the stub provider."""
			args = self.cli.parse_args(["q", self.query, *flags])
			with redirect_stdout(io.StringIO()) as output:
				args.f(args, c=self.db)
			return output.getvalue()

		self.assertNotIn(" useful ", query("--no-hybrid"))
		self.assertNotIn(" useful ", query("-k", "2"))
		with patch.object(self.hybrid, "_BUDGET", 0):
			self.assertNotIn(" useful ", query())
		with patch.dict(os.environ, SMK_SEARCH_NO_METRICS="1"):
			self.assertNotIn(" useful ", query())
		with patch.object(doc_feedback.PC.state_files(), "update_json", side_effect=OSError):
			self.assertIn("Transport", query())
		self.assertFalse(state.exists())
		self.api.sent.clear()
		token = query().split()[-2]
		query()
		self.assertEqual(doc_feedback.summary(self.cli.STATE)["reports"], 0)
		for code, rank in [(token, 0), (token, 4), (token + "a", 1), ("invalid", 1)]:
			with self.assertRaises(KitError):
				doc_feedback.report(self.cli.STATE, "home", code, rank)
		with patch.object(sys, "argv", ["doc-search.py", "useful", token, "3"]), redirect_stdout(io.StringIO()), \
		     patch.object(self.cli, "ready", side_effect=AssertionError):
			self.cli.main()
		with self.assertRaisesRegex(KitError, "already"):
			doc_feedback.report(self.cli.STATE, "home", token, 1)
		self.assertEqual(self.api.sent, [self.query] * 2)
		result = api_panels._panel_sqlite({"_project_id": "home"}, [])["docs_usefulness"]
		self.assertEqual(result, dict(eligible=2, reports=1, coverage_pct=50, wins=1, ties=0, losses=0))
		self.assertIsNone(doc_feedback.summary(self.cli.STATE, "other"))
		saved = state.read_text(encoding="utf-8")
		self.assertEqual(set(json.loads(saved)["home"]), {"eligible", "wins", "losses", "ties", "used", "key"})
		for text in (self.query, "docs/", "Transport", token):
			self.assertNotIn(text, saved)

	def test_six_results(self):
		"""A keyword hit at hybrid rank five can be reported from either the CLI or MCP worker."""
		from smk.dashboard import index
		from smk.search import doc_feedback
		state = Path(self.cli.STATE, "docs-usefulness.json")
		state.unlink(missing_ok=True)
		self.addCleanup(state.unlink, missing_ok=True)
		self.addCleanup(self.db.rollback)
		self.addCleanup(setattr, self.db, "row_factory", self.db.row_factory)
		for i in range(5, 8):
			self.db.execute("insert into chunks values(?,?,1,2,'Garage','Workshop')", (i, "docs/%d.md" % i))
			self.db.execute("insert into fts(rowid,heading,text) values(?,'Garage','Workshop')", (i,))
		third = self.cli.search(self.db, "garage", 6)[2][0]
		args = self.cli.parse_args(["q", "garage", "-k", "6"])
		with redirect_stdout(io.StringIO()) as output:
			self.assertEqual(args.f(args, c=self.db), 6)
		op, options = index.query_options("docs", {"query": "garage", "limit": 6})
		mcp = index._query(self.cli, self.db, "docs", op, lambda path: path.startswith("docs/"), **options)
		self.assertEqual(mcp["count"], 6)
		for text in (output.getvalue(), mcp["text"]):
			self.assertIn(third, text.split("## ")[5])
			doc_feedback.report(self.cli.STATE, "home", text.split()[-2], 5)
		self.assertEqual(doc_feedback.summary(self.cli.STATE)["losses"], 2)

	def test_paired_documents(self):
		"""Handle duplicate sections, both kinds of tie, loss, reordered reports and expiration."""
		from smk.base.errors import KitError
		from smk.search import doc_feedback as feedback
		state = Path(fixture["F"].TMP, "feedback")
		state.mkdir()
		bm = [("a", 1), ("b", 2), ("c", 1)]
		mixed = [("b", 3), ("d", 1), ("e", 1), ("a", 1), ("d", 2), ("f", 1)]
		with patch.object(feedback, "_WINDOW", 4):
			tokens = [feedback.offer(state, "other", bm, mixed, 6).split()[-2] for _ in range(5)]
			with self.assertRaisesRegex(KitError, "expired"):
				feedback.report(state, "other", tokens[0], 1)
			for i, result in [(3, 1), (4, 4), (2, 5), (1, 6)]:
				feedback.report(state, "other", tokens[i], result)
		self.assertEqual(feedback.summary(state, "all"), dict(eligible=5, reports=4, coverage_pct=80, wins=1, ties=2, losses=1))

	def test_transport_validation(self):
		"""Accept only a boolean for docs q and advertise it only on search_docs."""
		from smk.dashboard import index
		from smk.search import search_mcp
		self.assertEqual(search_mcp.schema("docs")["properties"]["hybrid"]["type"], "boolean")
		self.assertGreaterEqual(search_mcp.schema("docs")["properties"]["limit"]["maximum"], 6)
		self.assertNotIn("hybrid", search_mcp.schema("code")["properties"])
		for kind, op, value in (("docs", "q", "true"), ("docs", "q", 1), ("docs", "toc", True), ("code", "q", True)):
			with self.assertRaises(ValueError):
				index.query_options(kind, {"op": op, "query": self.query, "hybrid": value})
		with self.assertRaises(ValueError):
			index.query_options("docs", {"q": self.query, "hybrid": "yes"}, http=True)

	def test_disabled(self):
		"""No model, missing cache and disabled providers result in ordinary keyword output."""
		self.assertEqual(self.rank(config={}), (None, self.keyword))
		self.assertEqual(self.rank(state=Path(fixture["F"].TMP, "unused")), (None, self.keyword))
		for changes in ({"enabled_providers": ["claude"]}, {"ollama_embed_model": ""}, {"follow_master_only": True}):
			self.api.save(**changes)
			self.assertEqual(self.rank(), (None, self.keyword))
		self.api.transport.assert_not_called()

	def test_errors(self):
		"""No incomplete ranking is returned on timeout, invalid dimensions or unusable model output."""
		with patch.object(self.hybrid, "_BUDGET", 0):
			self.assertEqual(self.rank(), (None, self.keyword))
		for vector in ([], [0, 0], [float("nan"), 0], [1]):
			self.api.answer = lambda _: vector
			self.assertEqual(self.rank(), (None, self.keyword))
		self.api.transport.side_effect = TimeoutError()
		self.assertEqual(self.rank(), (None, self.keyword))


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
