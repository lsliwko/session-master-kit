"""Docs benchmark checks using a temporary SQLite index and offline rankings."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
sys.path.insert(0, str(KIT))
from smk import search
from smk.dashboard import api_panels, doc_benchmark, embedding_queue
from smk.providers.files import sqlite_ro_uri


class DocsBenchmark(unittest.TestCase):
	"""Exercise actual keyword queries. No sockets, real settings, or timing assumptions."""

	def setUp(self):
		"""Set up two questions, only one with a keyword match."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		self.fixture = self.root / "tools/rag/eval/doc-search-cases.json"
		self.fixture.parent.mkdir(parents=True)
		self.rows = [
			dict(query="workshop", expected=[dict(path="docs/x.md", contains="wrong"),
			                                 dict(path="docs/guide.md", contains="REPAIR")]),
			dict(query="maintenance", expected=[dict(path="docs/guide.md", contains="Workshop")]),
		]
		self.fixture.write_text(json.dumps(self.rows), encoding="utf-8")
		self.db = self.root / "data #1.sqlite"
		self.found = [("docs/guide.md", 1, 3, "Workshop", "Use repair tools", 1)]
		with closing(sqlite3.connect(self.db)) as c:
			c.executescript("""
				create table meta(k, v);
				insert into meta values('last_index','1');
				create table files(path, stamp);
				insert into files values('docs/guide.md','1');
				create table chunks(id integer primary key,path,l1,l2,heading,text);
				create virtual table fts using fts5(heading,text);
			""")
			c.execute("insert into meta values('root',?)", (str(self.root),))
			c.execute("insert into chunks values(1,?,?,?,?,?)", self.found[0][:5])
			c.execute("insert into fts(rowid,heading,text) select id,heading,text from chunks")
			c.commit()
		self.key = (str(self.root), "http://127.0.0.1", "local")
		m = SimpleNamespace(PROJECT=str(self.root), STATE=str(self.root), PROJECTS=None,
		                    CONFIG={"doc_search": {"db": self.db.name}})
		providers = Mock(sqlite_ro_uri=sqlite_ro_uri)
		providers.env_rag_dir.return_value = None
		self.provider = providers.get_provider.return_value
		self.provider._local_embedding_tag.return_value = "tag"
		self.ranker = Mock()
		self.ranker.prepare.return_value = (None, "tag", [])
		self.ranker.rank.return_value = ([], self.found)
		self.worker = doc_benchmark.Worker()
		self.addCleanup(self.worker.close)
		for p in (patch.object(doc_benchmark, "shared", SimpleNamespace(M=m, P=providers)),
		          patch.object(search, "doc_hybrid", self.ranker, create=True),
		          patch.object(embedding_queue, "_benchmark", self.worker)):
			p.start()
			self.addCleanup(p.stop)

	def measure(self):
		"""Step through the background jobs without waiting."""
		for _ in range(5):
			if not self.worker.step(self.key, ready=True):
				return self.worker.result
		self.fail("benchmark did not complete")

	def test_panel(self):
		"""The panel exposes only aggregate scores, including measured zero, for the home project."""
		self.worker.step(self.key, ready=False)
		self.assertEqual(self.worker.result["keyword"], {"hits": 1, "pct": 50})
		self.ranker.prepare.assert_not_called()
		self.assertIsNone(self.worker.result["hybrid"])
		self.assertIsNone(self.worker.result["vs_bm25"])
		self.measure()
		self.assertEqual(self.ranker.prepare.call_count, 1)
		self.assertEqual([c.args[1:3] for c in self.ranker.rank.call_args_list],
		                 [("workshop", 3), ("maintenance", 3)])
		result = api_panels._panel_sqlite({}, [])["docs_benchmark"]
		self.assertEqual((result["model"], result["total"]), ("local", 2))
		self.assertEqual(result["semantic"], {"hits": 0, "pct": 0})
		self.assertEqual(result["hybrid"], {"hits": 2, "pct": 100})
		self.assertEqual(result["vs_bm25"], {"wins": 1, "losses": 0, "ties": 1})
		self.assertNotIn("workshop", json.dumps(result))
		self.assertNotIn("guide.md", json.dumps(result))
		self.assertIsNone(api_panels._panel_sqlite({"_project_id": "other"}, [])["docs_benchmark"])
		self.assertEqual(self.ranker.rank.call_count, 2)

	def test_paired_outcomes(self):
		"""Equal overall scores can include a win, a loss and both kinds of tie."""
		self.fixture.write_text(json.dumps(self.rows * 2), encoding="utf-8")
		self.ranker.rank.side_effect = [(self.found, []), ([], self.found), ([], self.found), (self.found, [])]
		result = self.measure()
		self.assertEqual(result["keyword"], result["hybrid"])
		self.assertEqual(result["total"], 4)
		self.assertEqual(result["vs_bm25"], {"wins": 1, "losses": 1, "ties": 2})

	def test_invalidation(self):
		"""Only a new corpus, model or fixture should trigger a new semantic pass."""
		self.measure()
		self.worker.due = 0
		self.measure()
		self.assertEqual(self.ranker.rank.call_count, 2)
		self.provider._local_embedding_tag.return_value = "new"
		self.worker.due = 0
		self.measure()
		self.assertEqual(self.ranker.rank.call_count, 4)
		self.provider._local_embedding_tag.return_value = "tag"
		with closing(sqlite3.connect(self.db)) as c:
			c.execute("update files set stamp='2'")
			c.commit()
		self.worker.due = 0
		self.measure()
		self.assertEqual(self.ranker.rank.call_count, 6)
		self.fixture.write_text(json.dumps(self.rows[:1]), encoding="utf-8")
		self.worker.due = 0
		self.assertEqual(self.measure()["total"], 1)
		self.assertEqual(self.ranker.rank.call_count, 7)

	def test_unavailable(self):
		"""A partial failure must not shrink the denominator or assign a fallback score."""
		self.ranker.rank.side_effect = [(self.found, self.found), (None, [])]
		result = self.measure()
		self.assertIsNone(result["semantic"])
		self.assertIsNone(result["hybrid"])
		self.assertIsNone(result["vs_bm25"])
		self.assertEqual(result["keyword"]["hits"], 1)
		self.worker.step(None, ready=True)
		self.assertIsNone(self.worker.result["model"])
		self.assertIsNone(self.worker.result["semantic"])
		self.assertIsNone(self.worker.result["vs_bm25"])
		self.assertEqual(self.ranker.rank.call_count, 2)

	def test_incomplete_replacement(self):
		"""A changed model with an incomplete hybrid run cannot reuse the previous comparison."""
		self.assertIsNotNone(self.measure()["vs_bm25"])
		self.key = (*self.key[:2], "replacement")
		self.ranker.rank.side_effect = [(self.found, []), (self.found, None)]
		result = self.measure()
		self.assertEqual(result["total"], 2)
		self.assertEqual(result["keyword"]["hits"], 1)
		for field in ("semantic", "hybrid", "vs_bm25"):
			self.assertIsNone(result[field])

	def test_missing(self):
		"""An absent index is never created. Bad cases cannot turn into zero scores."""
		self.db.unlink()
		self.assertIn("index", self.measure()["note"])
		self.assertFalse(self.db.exists())
		self.fixture.write_text('[{}]', encoding="utf-8")
		self.worker.due = 0
		self.assertIn("cases", self.measure()["note"])
		self.fixture.unlink()
		self.worker.due = 0
		self.assertIsNone(self.measure())
		self.ranker.prepare.assert_not_called()

	def test_retry(self):
		"""A failed warm-up must not stall baseline scores or block a successful retry."""
		self.worker.step(self.key, ready=False, backoff=True)
		self.assertIn("unavailable", self.worker.result["note"])
		self.assertEqual(self.worker.result["keyword"]["hits"], 1)
		self.ranker.prepare.assert_not_called()
		self.assertEqual(self.measure()["hybrid"]["hits"], 2)

	def test_changed_during_run(self):
		"""Abort a mixed-corpus comparison and recompute it on the next tick."""
		self.assertTrue(self.worker.step(self.key, ready=True))
		with closing(sqlite3.connect(self.db)) as c:
			c.execute("update files set stamp='changed'")
			c.commit()
		self.assertIsNone(self.measure()["hybrid"])
		self.assertIsNone(self.worker.result["vs_bm25"])
		self.assertEqual(self.measure()["hybrid"]["hits"], 2)

	def test_foreign(self):
		"""Do not benchmark a different project's docs or invoke its model."""
		with closing(sqlite3.connect(self.db)) as c:
			c.execute("update meta set v='other' where k='root'")
			c.commit()
		self.assertIn("index", self.measure()["note"])
		self.ranker.prepare.assert_not_called()

	def test_timestamp_index(self):
		"""Indexes with only file timestamps and sizes remain usable without a migration."""
		with closing(sqlite3.connect(self.db)) as c:
			c.executescript("""
				drop table files;
				create table files(path text primary key, mtime real, size int);
				insert into files values('docs/guide.md', 1, 20);
			""")
			self.assertEqual(self.measure()["keyword"]["hits"], 1)
			self.worker.due = 0
			self.measure()
			self.assertEqual(self.ranker.rank.call_count, 2)
			c.execute("update files set mtime=2")
			c.commit()
			self.worker.due = 0
			self.assertEqual(self.measure()["hybrid"]["hits"], 2)
			self.assertEqual(self.ranker.rank.call_count, 4)
			self.assertEqual([col[1] for col in c.execute("pragma table_info(files)")], ["path", "mtime", "size"])

	def test_display(self):
		"""The matched phrase must appear on the correct path within the first three snippets."""
		hidden = ("docs/guide.md", 1, 10, "Workshop", "workshop\n" + "x" * 2500 + "\nrepair", 1)
		wrong = ("docs/x.md", 1, 2, "Workshop", "Repair", 1)
		self.assertFalse(doc_benchmark._hit(self.rows[0], [hidden, wrong, wrong, *self.found]))
		self.assertTrue(doc_benchmark._hit(self.rows[0], [hidden, wrong, *self.found]))


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
