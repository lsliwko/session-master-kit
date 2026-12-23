#!/usr/bin/env python3
"""Check document overlap, cache identity and review-only output without an embedding server."""
import array
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
from smk.search import doc_consolidate as mod, doc_hybrid, helper_llm


GUIDANCE = ("Always store separate copies before installing changes. Verify each output against "
            "the source archive and compare the complete document contents again after extraction.")


def row(name, angle=0, body=GUIDANCE, line=10):
    """Supply unit vectors with a controllable angular distance."""
    x = math.radians(angle)
    return f"docs/{name}.md", line, "Guidance\n" + body, (math.cos(x), math.sin(x)), 1


def suggest(*rows):
    """Compute all group suggestions for a small fixture."""
    return mod._suggestions(rows, math.inf)


class Suggestions(unittest.TestCase):
    """Groups must contain direct evidence for every pair."""

    def test_triangle(self):
        """Prefer a triangle to an isolated pair, with a stable ID and the lowest score."""
        a, b, c = row("a"), row("b", 15), row("c", 30)
        first, second = suggest(row("d", 180), c, a, row("e", 180), b)
        self.assertEqual(first["summary"].count(".md:"), 3)
        self.assertEqual(second["summary"].count(".md:"), 2)
        self.assertIn("minimum cosine 0.87", first["summary"])
        self.assertIn("shared four-word phrases per pair", first["summary"])
        self.assertEqual(first["id"], suggest(b, row("a", line=55), c)[0]["id"])
        self.assertNotEqual(first["id"], suggest(b, row("a", body=GUIDANCE+" Check carefully."), c)[0]["id"])
        for words in ("only verified duplicates", "unique guidance", "examples", "caveats", "exceptions", "conflicts"):
            self.assertIn(words, first["text"])
        self.assertNotIn(GUIDANCE, first["text"])

    def test_excluded_pair(self):
        """Filtering an edge breaks the triangle without blocking either remaining pair."""
        a, b, c = row("a", line=77), row("b", body=GUIDANCE + " More detail."), row("c")
        excluded = {(a[0], b[0])}
        with patch.object(mod.operator, "mul", side_effect=AssertionError("scored excluded pair")):
            self.assertEqual(mod._suggestions([row("a"), row("b")], math.inf, excluded), [])
            self.assertEqual(mod._suggestions([b, a, row("a")], math.inf, excluded), [])
        result, = mod._suggestions([c, b, a], math.inf, excluded)
        self.assertEqual(result["summary"].count(".md:"), 2)
        self.assertIn(c[0], result["summary"])
        for other in (a, b):
            self.assertEqual(mod._suggestions([other, c], math.inf, excluded), suggest(other, c))

    def test_chain_is_not_a_group(self):
        """A-B and B-C cannot stand in for the missing A-C match."""
        result, = suggest(row("a"), row("b", 30), row("c", 60))
        self.assertEqual(result["summary"].count(".md:"), 2)
        self.assertIn("docs/b.md:10", result["summary"])

    def test_same_sections_and_limit(self):
        """Distinct passages in the middle file must not support an artificial triangle."""
        result, = suggest(row("a"), row("b", 20), row("c", 50), row("a", 70, line=90))
        self.assertEqual(result["summary"].count(".md:"), 2)
        many = suggest(*(row(str(i)) for i in range(7)))
        self.assertEqual(many[0]["summary"].count(".md:"), 5)
        self.assertEqual(suggest(row("a"), row("a", line=40)), [])

    def test_more_than_three_for_scheduler(self):
        """A previously sent top three must not hide other pairs in the JSON result."""
        rows = [row(f"{i}-{j}", i*80) for i in range(4) for j in range(2)]
        self.assertEqual(len(suggest(*rows)), 4)

    def test_precision(self):
        """Topic, header, links and repeated command tables alone are insufficient."""
        for body in ("# " + GUIDANCE, "| " + GUIDANCE, "See docs/a.md. " + GUIDANCE,
                     "The documents describe a package upgrade.", " ".join(reversed(GUIDANCE.split()))):
            self.assertEqual([], suggest(row("a"), row("b", body=body)))
        self.assertFalse(suggest(row("a"), row("b", 90)))
        with self.assertRaises(TimeoutError):
            mod._suggestions([row("a")], -1)

    def test_paths(self):
        """Memory, history and generated data stay outside the scan."""
        self.assertTrue(mod._guide("docs/guide/installation.md"))
        self.assertTrue(mod._guide("docs/guía.md"))
        for path in ("docs/../a.md", "docs/agent-status/task.md", "docs/open-tasks.md", "docs/index.md",
                     "docs/history/a.md", "docs/archive/guide.md", "docs/memory/a.md", "docs/templates/a.md"):
            self.assertFalse(mod._guide(path))


class Cache(unittest.TestCase):
    """Run the real read-only content join against disposable configured files."""

    def setUp(self):
        """Two guides share the same section. Only their current contents count."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.config = {"doc_search": {"db": "index.sqlite"}, "helper_llm": {"embed_db": "cache.sqlite"}}
        (self.root / "docs").mkdir()
        with closing(sqlite3.connect(self.root / "index.sqlite")) as db:
            db.execute("create table meta(k,v)")
            db.execute("insert into meta values ('root',?)", (str(self.root),))
            db.execute("create table files(path,mtime,size)")
            db.execute("create table chunks(id integer primary key,path,l1,l2,heading,text)")
            for name in ("a", "b"):
                path = "docs/" + name + ".md"
                file = self.root / path
                file.write_text(GUIDANCE, encoding="utf-8")
                st = file.stat()
                db.execute("insert into files values (?,?,?)", (path, st.st_mtime, st.st_size))
                db.execute("insert into chunks values (null,?,1,1,'Guide',?)", (path, GUIDANCE))
            db.commit()
        with closing(sqlite3.connect(self.root / "cache.sqlite")) as db:
            db.execute("create table emb(key,model,dim,vec)")
            tag = "local@1234"
            key = helper_llm._key(tag, helper_llm.doc_chunk_text("Guide", GUIDANCE))
            db.execute("insert into emb values (?,?,2,?)", (key, tag, array.array("f", [1, 0]).tobytes()))
            db.commit()

    def scan(self, digest="local@1234"):
        """Stub only the provider identity, without generating vectors."""
        with patch.object(doc_hybrid, "_target") as target:
            provider = unittest.mock.Mock()
            provider._local_embedding_tag.return_value = digest
            target.return_value = (provider, "", "local")
            report = mod.scan(self.root, self.config, str(self.root), rag=str(self.root))
            provider.helper_embed.assert_not_called()
            return report

    def test_join(self):
        """The report neither writes SQLite nor edits the guides."""
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        report = self.scan()
        self.assertEqual(report["status"], "ok")
        self.assertEqual((report["files"], report["sections"], report["embedded"]), (2, 2, 2))
        self.assertEqual(len(report["suggestions"]), 1)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_docs_switch(self):
        """Without the docs switch the scan has nothing to compare and asks no model. It never overrides the switch."""
        provider = helper_llm._providers().get_provider("ollama")
        tags = {"models": [{"name": "local", "digest": "1234"}]}
        saved = {"enabled_providers": ["ollama"], "follow_master_only": False, "ollama_embed_model": "local"}
        for changes, status in (({}, "unavailable"), ({"semantic_docs": False}, "unavailable"), ({"semantic_docs": True}, "ok")):
            (self.root / "general-settings.json").write_text(json.dumps({**saved, **changes}), encoding="utf-8")
            with patch.object(provider, "_local_embedding_request", return_value=lambda *_: tags) as transport:
                report = mod.scan(self.root, self.config, str(self.root), rag=str(self.root))
            self.assertEqual((report["status"], transport.called), (status, status == "ok"))
            self.assertEqual("semantic search for docs" in report.get("reason", ""), status != "ok")

    def test_pair_exclusion_file(self):
        """The next scan honors pair changes and leaves the exclusion file untouched."""
        path = self.root / "doc-exclusions.json"
        data = '{"pairs":[["docs/b.md","docs/a.md"]]}'
        path.write_text(data, encoding="utf-8")
        report = self.scan()
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["suggestions"], [])
        self.assertEqual(path.read_text(encoding="utf-8"), data)
        path.write_text('{"pairs":[]}', encoding="utf-8")
        self.assertEqual(len(self.scan()["suggestions"]), 1)

    def test_invalid_exclusion_file(self):
        """Malformed or unreadable decisions must never silently re-enable pairs."""
        path = self.root / "doc-exclusions.json"
        for data in ("{", "{}", '{"pairs":[["docs/a.md"]]}'):
            path.write_text(data, encoding="utf-8")
            report = self.scan()
            self.assertEqual(report["status"], "unavailable")
            self.assertEqual(report["suggestions"], [])
        path.unlink()
        path.mkdir()
        self.assertEqual(self.scan()["status"], "unavailable")

    def test_stale_or_missing(self):
        """Skip replaced models, stale content and missing databases."""
        self.assertEqual(self.scan("local@changed")["status"], "unavailable")
        (self.root / "docs/a.md").write_text("Changed.", encoding="utf-8")
        self.assertEqual(self.scan()["suggestions"], [])
        (self.root / "index.sqlite").unlink()
        self.assertEqual(self.scan()["status"], "unavailable")
        self.assertFalse((self.root / "index.sqlite").exists())


if __name__ == "__main__":
    unittest.main()
