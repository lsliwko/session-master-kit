"""Exercise the optional Questions search with a temporary kit, synthetic ledger and no network."""
import array
from contextlib import closing
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger_fixture import legacy
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashfix as F
from dash_request import Client


class LocalQuestions(unittest.TestCase):
	"""Exercise the production route, provider policy, SQLite status and cache."""

	@classmethod
	def setUpClass(cls):
		"""Install a disposable multi-project ledger with an archived reply."""
		shutil.copytree(Path(F.SRC) / "session-master-kit", F.KIT,
		                ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
		Path(F.ENV["HOME"]).mkdir()
		Path(F.TMP, "other").mkdir()
		Path(F.KIT, "session-master-config.json").write_text(json.dumps({
			"projects": {"other": {"folder": "../other"}},
			"helper_llm": {"embed_db": "test-vectors.sqlite"},
		}), encoding="utf-8")
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		os.environ.update(F.ENV, SESSION_MASTER_OLLAMA_HOST="http://127.0.0.1:11434")
		cls.client = Client(F.KIT)
		from smk.ledger import records, revisions
		from smk.dashboard import shared
		cls.provider = shared.P.get_provider("ollama")
		state, rows = revisions.State(), []
		for n, event, title, msg, project in [
			(1, "add", "Parking", "Car repair", "home"),
			(2, "add", "Maintenance", "Who services vehicles?", "home"),
			(2, "answer", "", "Our mechanic fixes broken automobiles.", "home"),
			(3, "add", "Repairs", "Repair the bridge.", "home"),
			(4, "add", "Automobiles", "Our private mechanic.", "other"),
		]:
			fields = dict(kind="q", id=n, event=event, text=msg, date="2020-01-01", project_id=project)
			if title:
				fields.update(title=title)
			row = records.command(state, [fields], staged=True)
			state.apply(row)
			rows.append(row)
		rows.append(legacy(state, by="fixture", project="home", ts="2020-01-02",
		                            op="archive", put={"archive/Q2": {"project_id": "home"}}))
		Path(F.ENV["MASTER_LEDGER_FILE"]).write_bytes(b"".join(revisions.encode(row) for row in rows))

	def setUp(self):
		"""Reset local settings and replace the provider transport, keeping real model selection and vector handling."""
		from smk.dashboard import question_search
		question_search._last = None, "", False
		self.save()
		self.sent = []
		self.tags = [{"name": "qwen3-embedding:4b-q8_0", "digest": "one"}]
		self.answer = lambda text: [1, 0] if "mechanic" in text or text == "car repair" else [0, 1]

		def request(method, path, payload=None):
			"""Return model metadata and deterministic embeddings."""
			if method == "GET":
				return {"models": self.tags}
			self.sent.extend(payload["input"])
			return {"embeddings": [self.answer(text) for text in payload["input"]]}

		mock = patch.object(self.provider, "_local_embedding_request", return_value=request)
		self.transport = mock.start()
		self.addCleanup(mock.stop)

	def save(self, **changes):
		"""Write the same local override read by the dashboard."""
		self.settings = dict(enabled_providers=["ollama"], follow_master_only=False)
		self.settings.update(changes)
		Path(F.STATE).mkdir(exist_ok=True)
		Path(F.STATE, "general-settings.json").write_text(json.dumps(self.settings), encoding="utf-8")

	def status(self):
		"""Read the SQLite panel summary without collecting unrelated panels."""
		from smk.dashboard import api_panels
		return api_panels._panel_sqlite({"general_settings": self.settings}, [])["question_search"]

	def search(self, query="car repair"):
		"""Search the home project via the API."""
		path = "/api/v2/questions/search?" + urlencode({"q": query, "project": "home"})
		code, _, result = self.client.request("GET", path)
		self.assertEqual(code, 200, result)
		return json.loads(result)["data"]["items"]

	def test_keyword_preview(self):
		"""Preview skips embeddings, then a missing model keeps the same keyword hits."""
		self.tags = []
		code, _, result = self.client.request("GET", "/api/v2/questions/search?q=car+repair&project=home&keywords=1")
		self.assertEqual(code, 200, result)
		data = json.loads(result)["data"]
		self.assertTrue(data["semantic"])
		self.assertEqual([row["id"] for row in data["items"]], [1, 3])
		self.transport.assert_not_called()
		self.assertEqual(self.search(), data["items"])
		self.assertFalse(self.sent)

	def test_keep_alive(self):
		"""Every embedding request carries the setting; a server that refuses the field is asked without it."""
		seen = []

		def request(method, path, payload=None, refuse=()):
			seen.append(payload.get("keep_alive"))
			if refuse and "keep_alive" in payload:
				raise ValueError("400")
			return {"embeddings": [[1, 0]] * len(payload["input"])}
		self.provider.helper_embed(request, ["a"], "m", keep_alive="30s")
		old = self.provider.helper_embed(lambda *a: request(*a, refuse=True), ["a"], "m", keep_alive="30s")
		self.assertEqual((seen, old), (["30s", "30s", None], [[1, 0]]))
		with patch.object(self.provider, "helper_embed", wraps=self.provider.helper_embed) as embed:
			self.search()
			self.save(ollama_embed_keep_alive="2m")
			self.search("another car")
		self.assertEqual({embed.call_args_list[0].kwargs["keep_alive"], embed.call_args_list[-1].kwargs["keep_alive"]}, {"30s", "2m"})

	def test_switches(self):
		"""Questions always retain keyword matches, while setup follows whichever source is enabled."""
		from smk.dashboard import api_panels, question_search
		panel = api_panels._panel_sqlite({}, [])
		self.assertEqual((panel["semantic_docs"], panel["semantic_questions"]), (False, True))
		self.assertEqual(question_search.embedding_plan()[1:], (True, False))
		self.save(semantic_questions=False)
		self.assertEqual([r["id"] for r in self.search()], [1, 3])
		self.assertIsNone(question_search.embedding_plan()[0])
		self.transport.assert_not_called()
		self.assertEqual(self.status()["mode"], "keyword")
		self.save(semantic_docs=False)
		self.assertEqual([r["id"] for r in self.search()], [1, 2, 3])
		panel = api_panels._panel_sqlite({"general_settings": self.settings}, [])
		self.assertFalse(panel["semantic_docs"])
		self.assertTrue(panel["semantic_questions"])
		self.save(semantic_questions=False, semantic_docs=True, ollama_embed_model="")
		self.assertTrue(self.status()["needs_setup"])
		self.save(semantic_questions=False, ollama_embed_model="")
		self.assertFalse(self.status()["needs_setup"])
		self.save(semantic_questions=False, semantic_docs=False, ollama_embed_model="")
		self.assertFalse(self.status()["needs_setup"])

	def test_switch_values(self):
		"""Only an absent switch takes its default. A saved or configured true or false stays, anything else is off."""
		from smk.search import semantic_switches
		for docs, questions in ((True, True), (True, False), (False, True), (False, False)):
			flags = dict(semantic_docs=docs, semantic_questions=questions)
			self.assertEqual(semantic_switches(flags), flags)
		self.assertEqual(semantic_switches({}), dict(semantic_docs=False, semantic_questions=True))
		for bad in (None, 1, "true"):
			self.assertEqual(semantic_switches(dict(semantic_docs=bad, semantic_questions=bad)),
			                 dict(semantic_docs=False, semantic_questions=False))

	def test_semantic_and_cache(self):
		"""No word overlap, archived answer, project filter, exact match, priority and cache reuse."""
		self.assertNotIn("ollama_embed_model", self.settings)
		self.assertEqual(self.status()["mode"], "keyword")
		self.assertFalse(self.status()["needs_setup"])
		rows = self.search()
		# The first rank in each list ties. The lexical hit wins the tie, then the paraphrase, then the partial.
		self.assertEqual([r["id"] for r in rows], [1, 2, 3])
		self.assertIn("mechanic", rows[1]["snippet"])
		self.assertEqual(rows[1]["turn"], "closed")
		self.assertFalse(any("private" in text for text in self.sent))
		self.assertTrue(Path(F.PROJ, "test-vectors.sqlite").is_file())
		self.assertEqual(self.status()["mode"], "hybrid")
		self.assertFalse(self.status()["needs_setup"])
		self.assertEqual(self.status()["model"], "qwen3-embedding:4b-q8_0")
		self.sent.clear()
		self.assertEqual(self.search(), rows)
		self.assertEqual(self.sent, ["car repair"])
		self.tags[0]["digest"] = "updated"
		self.sent.clear()
		self.assertEqual(self.search(), rows)
		self.assertGreater(len(self.sent), 1)

	def test_vector_scores(self):
		"""Compare non-unit, signed vectors with scalar cosine for fresh and cached passages."""
		from smk.dashboard import question_search as search
		from smk.search import helper_llm
		self.tags[0]["digest"] = "scores"
		query = [2.0, -1.0, 0.0]
		vectors = [[10, -5, 0], [3, -1, 1], [1, -1, 0], [1, 0, 2], [-2, 1, 0]]
		self.answer = lambda text: query if text == "probe" else vectors[int(text)]
		candidates = [(dict(id=i, title="", topic="", snippet=""), [str(i)]) for i in range(len(vectors))]
		scores = [sum(a * b for a, b in zip(query, v)) / (math.hypot(*query) * math.hypot(*v)) for v in vectors]
		expected = sorted((i for i, score in enumerate(scores) if score >= max(0.45, max(scores) - 0.15)),
		                  key=scores.__getitem__, reverse=True)
		key = search.configured()
		rows, reason = search._matches(key, "probe", candidates)
		self.assertEqual(reason, "")
		self.assertEqual([row["id"] for row in rows], expected)
		with patch.object(math, "hypot", wraps=math.hypot) as length:
			reference, cached = search.local_vectors(key, ["0"], math.inf, "probe")
			self.assertEqual(length.call_count, 1)
		self.assertIsInstance(cached[0], array.array)
		self.assertAlmostEqual(math.hypot(*reference), 1.0)
		self.assertAlmostEqual(math.hypot(*cached[0]), 1.0)
		cfg = dict(embed_model=self.tags[0]["name"] + "@scores", embed_db=str(Path(F.PROJ, "test-vectors.sqlite")))
		self.assertIsInstance(helper_llm.cached_embeddings(cfg, F.STATE, ["0"], 0)[0], list)

	def test_cache_upgrade(self):
		"""Upgrade a legacy hit once, preserve other models and tolerate older positional inserts."""
		from smk.search import helper_llm
		cfg = dict(embed_model="legacy", embed_db=str(Path(F.PROJ, "legacy.sqlite")))
		key = helper_llm._key("legacy", "text")
		blob = array.array("f", [3, -4]).tobytes()
		with closing(sqlite3.connect(cfg["embed_db"])) as db:
			db.execute("create table emb(key text primary key, model text, dim int, vec blob, ts real)")
			db.execute("insert into emb values(?, 'legacy', 2, ?, 42)", (key, blob))
			db.execute("insert into emb values('other', 'alt', 2, ?, 1)", (blob,))
			db.commit()
			with patch.object(helper_llm, "embed", side_effect=AssertionError):
				first = helper_llm.cached_embeddings(cfg, F.STATE, ["text"], 0)
				model, dim, raw, stamp = db.execute("select model,dim,vec,ts from emb where key=?", (key,)).fetchone()
				self.assertEqual((model, dim, stamp), ("legacy", 2, 42))
				self.assertEqual(raw, array.array("f", [0.6, -0.8]).tobytes())
				self.assertEqual(db.execute("select vec from emb where model='alt'").fetchone()[0], blob)
				version = db.execute("pragma data_version").fetchone()
				self.assertEqual(helper_llm.cached_embeddings(cfg, F.STATE, ["text"], 0), first)
				self.assertEqual(db.execute("pragma data_version").fetchone(), version)
				db.execute("insert or replace into emb values(?, 'legacy', 2, ?, 7)", (key, array.array("f", [0, 5]).tobytes()))
				db.commit()
				self.assertEqual(helper_llm.cached_embeddings(cfg, F.STATE, ["text"], 0), [[0, 1]])
			db.execute("delete from emb")
			self.assertEqual(db.execute("select count(*) from emb_unit").fetchone()[0], 0)

	def test_bad_cache(self):
		"""Corrupt or incompatible cached passages must fall back to the entire keyword result."""
		self.tags[0]["digest"] = "corrupt"
		self.assertEqual([r["id"] for r in self.search()], [1, 2, 3])
		with closing(sqlite3.connect(Path(F.PROJ, "test-vectors.sqlite"))) as db:
			for bad in ([], [1], [0, 0], [1, math.inf], [math.nan, 1]):
				with self.subTest(bad=bad):
					db.execute("update emb set vec=? where model=?", (array.array("f", bad).tobytes(), self.tags[0]["name"] + "@corrupt"))
					db.commit()
					self.assertEqual([r["id"] for r in self.search()], [1, 3])
					self.assertIn("cache", self.status()["note"])

	def test_explicit_model(self):
		"""A saved model keeps working with its installed latest tag."""
		self.save(ollama_embed_model="all-minilm")
		self.tags = [{"name": "all-minilm:latest", "digest": "explicit"}]
		self.assertEqual([row["id"] for row in self.search()], [1, 2, 3])
		self.assertEqual(self.status()["model"], "all-minilm")

	def test_overlap_and_duplicates(self):
		"""The same partial match can move up, retaining its snippet and appearing only once."""
		self.save(ollama_embed_model="")
		keywords = self.search()
		self.assertEqual([r["id"] for r in keywords], [1, 3])
		self.save()
		self.tags[0]["digest"] = "overlap"
		self.answer = lambda text: [1, 0]
		rows = self.search()
		self.assertEqual([r["id"] for r in rows], [3, 1, 2])
		self.assertEqual(rows[:2], keywords[::-1])
		self.assertEqual(self.search(), rows)

	def test_bm25_order_and_empty_semantic_fallback(self):
		"""BM25 prefers the shorter of two threads with one hit. With no semantic hits restore keyword order."""
		from smk.dashboard import question_search
		self.save(ollama_embed_model="")
		keywords = self.search("repair")
		self.assertEqual([r["id"] for r in keywords], [3, 1])
		self.save()
		self.tags[0]["digest"] = "length"
		self.answer = lambda text: [1, 0] if "mechanic" in text or text == "repair" else [0, 1]
		with patch.object(question_search, "_bm25", wraps=question_search._bm25) as bm25:
			rows = self.search("repair")
			corpus = bm25.call_args[0][1]
			self.assertEqual(set(corpus), {1, 2, 3})  # include archived non-match, exclude the other project
			self.assertEqual(corpus[2][1], {})
		self.assertEqual([r["id"] for r in rows], [1, 2, 3])
		self.tags[0]["digest"] = "unrelated"
		self.answer = lambda text: [1, 0] if text == "repair" else [0, 1]
		self.assertEqual(self.search("repair"), keywords)

	def test_bm25_statistics(self):
		"""Rare terms beat common terms and repeated terms saturate. Equal scores follow keyword order."""
		from smk.dashboard import question_search
		corpus = {1: (10, {"common": 2}), 2: (10, {"rare": 1}), 3: (10, {"common": 1}),
		          4: (10, {"common": 1}), 5: (10, {})}
		ranked = question_search._bm25([{"id": n} for n in (4, 3, 1, 2)], corpus)
		self.assertEqual([r["id"] for r in ranked], [2, 1, 4, 3])

	def test_rrf_weights_and_rank_offset(self):
		"""These two rank pairs switch order at k=61 and k=60 respectively, testing one-based ranks and k=60."""
		from smk.dashboard import question_search
		lexical = [{"id": n} for n in range(1, 21)]
		for first, fifth, expected in ((13, 8, [13, 8]), (20, 14, [14, 20])):
			semantic = [{"id": n} for n in (first, 21, 22, 23, fifth)]
			rows = question_search._fuse(lexical, semantic)
			self.assertEqual([r["id"] for r in rows[:2]], expected)
			self.assertCountEqual([r["id"] for r in rows], range(1, 24))

	def test_semantic_only(self):
		"""A query without keyword matches can still find a paraphrase."""
		self.save(ollama_embed_model="")
		self.assertEqual(self.search("fixing cars"), [])
		self.save()
		self.answer = lambda text: [1, 0] if "mechanic" in text or text == "fixing cars" else [0, 1]
		self.assertEqual([r["id"] for r in self.search("fixing cars")], [2])

	def test_exact_id_after_hybrid(self):
		"""The SQLite note distinguishes an exact ID lookup from a previous hybrid search."""
		self.search()
		self.assertEqual(self.status()["mode"], "hybrid")
		self.sent.clear()
		self.assertEqual(self.search("Q2")[0]["id"], 2)
		self.assertFalse(self.sent)
		self.assertIn("Exact question IDs use keywords only", self.status()["note"])

	def test_keywords_only(self):
		"""Explicit opt-out, disabled provider, follow-master and exact ids must not contact the provider."""
		self.assertEqual(self.search("Q2")[0]["id"], 2)
		for policy in ({"ollama_embed_model": ""}, {"enabled_providers": ["claude"]}, {"follow_master_only": True}):
			self.save(**policy)
			self.assertEqual([row["id"] for row in self.search()], [1, 3])
		self.transport.assert_not_called()

	def test_unavailable(self):
		"""Check full keyword fallback with cloud tags, missing model, malformed vectors and connection errors."""
		self.save(ollama_embed_model="")
		expected = self.search()
		self.save()
		for tags in ([], [{"name": "qwen3-embedding:4b-q8_0", "remote_host": "elsewhere"}]):
			self.tags = tags
			self.assertEqual(self.search(), expected)
			self.assertEqual(self.status()["mode"], "keyword")
			self.assertIn("unavailable", self.status()["note"])
			self.assertTrue(self.status()["needs_setup"])
		self.assertFalse(self.sent)
		self.tags = [{"name": "qwen3-embedding:4b-q8_0"}]
		for bad in (None, [], [0, 0], [float("nan")]):
			self.answer = lambda text: bad
			self.assertEqual(self.search(), expected)
			self.assertIn("failed", self.status()["note"])
		for error in (ConnectionRefusedError(), TimeoutError()):
			self.transport.return_value = unittest.mock.Mock(side_effect=error)
			self.assertEqual(self.search(), expected)
			self.assertEqual(self.status()["mode"], "keyword")

	def test_nonlocal(self):
		"""Reject redirects to non-loopback hosts and userinfo before a request can send text."""
		for url in ("http://127.example.invalid", "http://localhost@server", "http://192.0.2.1", "https://a@localhost"):
			with self.assertRaises(ValueError):
				type(self.provider)._local_embedding_request(self.provider, url, 0)

	def test_contention(self):
		"""A concurrent search or a busy SQLite writer must not queue a dashboard request."""
		from smk.dashboard import question_search
		with question_search._busy:
			code, _, result = self.client.request("GET", "/api/v2/questions/search?q=car+repair&project=home")
			self.assertEqual(code, 200, result)
			data = json.loads(result)["data"]
			self.assertEqual([row["id"] for row in data["items"]], [1, 3])
			self.assertTrue(data.get("busy"))	# the page asks again
			status = self.status()
			self.assertIn("busy", status["note"])
			self.assertFalse(status["needs_setup"])
		self.transport.assert_called_once()  # panel transport validation only
		self.assertFalse(self.sent)
		conn = sqlite3.connect(Path(F.PROJ, "test-vectors.sqlite"))
		try:
			conn.execute("BEGIN IMMEDIATE")
			self.tags[0]["digest"] = "needs-write"
			self.assertEqual([row["id"] for row in self.search()], [1, 3])
			self.assertIn("cache", self.status()["note"])
			self.assertFalse(self.status()["needs_setup"])
		finally:
			conn.close()

	def test_discovery(self):
		"""A stale successful search cannot mask a stopped daemon or a removed model."""
		self.search()
		self.assertEqual(self.status()["mode"], "hybrid")
		provider = {"id": "ollama", "model_discovery": "unavailable"}
		self.settings["providers_catalog"] = [provider]
		self.assertEqual(self.status()["mode"], "keyword")
		self.assertIn("Start", self.status()["note"])
		self.assertTrue(self.status()["needs_setup"])
		provider.update(model_discovery="available", installed_models=["different-model"])
		self.assertEqual(self.status()["mode"], "keyword")
		self.assertIn("Install", self.status()["note"])
		self.assertTrue(self.status()["needs_setup"])

	def test_discovery_timeout(self):
		"""A slow model list cannot confirm a stopped server, even after a successful search."""
		from urllib.error import URLError
		from smk.dashboard import settings, shared
		self.search()
		with patch.dict(os.environ), patch.object(shared.P, "iter_providers", return_value=[self.provider]), \
				patch.object(shared, "PQ", None), patch.object(shared, "MQ", None):
			os.environ.pop("SESSION_MASTER_OLLAMA_MODELS", None)
			for search_only, error, refused in ((True, TimeoutError(), False), (False, URLError(TimeoutError()), False),
			                                     (True, URLError(ConnectionRefusedError()), True)):
				with patch("urllib.request.urlopen", side_effect=error) as probe:
					self.settings = settings._read_general_settings(search_only=search_only)
					self.assertEqual(self.settings["providers_catalog"][0]["model_discovery"], "unavailable")
					status = self.status()
					probe.assert_called_once()
				self.assertEqual(status["mode"], "keyword")
				self.assertEqual(status["needs_setup"], refused, status)
				self.assertIn("Start" if refused else "timed out", status["note"])
			os.environ["SESSION_MASTER_OLLAMA_MODELS"] = self.tags[0]["name"]
			self.settings = settings._read_general_settings(search_only=True)
			self.assertEqual(self.status()["mode"], "hybrid")

	def test_missing_setup(self):
		"""Disabled provider or unset model offers setup without probing the provider."""
		for policy in ({"ollama_embed_model": ""}, {"enabled_providers": []}):
			self.save(**policy)
			self.assertTrue(self.status()["needs_setup"])
		self.transport.assert_not_called()


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
