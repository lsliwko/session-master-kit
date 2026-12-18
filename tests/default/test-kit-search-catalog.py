"""Deterministic catalog updates and assignment extraction on synthetic inputs."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
from smk import readers
from smk.base.errors import KitError
from smk.search import catalog, queries


class Catalog(unittest.TestCase):
    """Use a private project and in-memory SQLite. Mutations always change file size."""

    def setUp(self):
        """Configure a documentation catalog and one named query."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("create table meta(k text primary key, v text)")
        self.sources = catalog.settings({"catalog": {"ledger": ["docs/log.jsonl"]},
                                         "queries": {"label": ["data/*.jsonl"]}}, True)

    def write(self, path, source):
        """Create one selected input."""
        file = self.root / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(source, encoding="utf-8")

    def refresh(self, paths=None):
        """Return counters in changed/reused/removed order."""
        counts = dict(changed=0, reused=0, removed=0)
        catalog.update(self.db, self.root, "home", self.sources, paths, None, counts)
        return tuple(counts.values())

    def search(self, cmd, text, **kw):
        """Capture the same bounded handler used by the CLI and snapshot worker."""
        args = SimpleNamespace(cmd=cmd, query=text, **dict({"n": 8, "adapter": "label", "since": None}, **kw))
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            count = catalog.search(args, self.db, self.root, "home", self.sources)
        return count, stream.getvalue()

    def test_tools(self):
        """Rank permanent tools, join examples by exact path, remove obsolete matches."""
        self.write("tools/run.py", '#!/usr/bin/python\n"""Validate packages."""\np.add_argument("-f", help="fast mode")\n')
        self.write("tools/20240101/run.sh", "# Validate packages\nexit 1")
        self.write("docs/tools.md", "For portability run tools/run.py -f\nNever run tools/gone.py")
        self.assertEqual(self.refresh(), (3, 0, 0))
        self.assertEqual(self.refresh(), (0, 3, 0))
        count, hits = self.search("tool", "validate packages")
        self.assertEqual(count, 2)
        self.assertIn("tools/run.py:1", hits.splitlines()[0])
        self.assertIn("[job script]", hits)
        self.assertIn("fast mode", hits)
        # An active statement prevents SQLite from replacing a registered function.
        with contextlib.closing(self.db.execute("select 1 union all select 2")):
            self.assertEqual(self.search("tool", "validate", n=1)[0], 1)
        example = self.search("tool", "portability")[1]
        self.assertIn("docs/tools.md:1", example)
        self.assertIn("Validate packages", example)
        self.assertEqual(self.search("tool", "the of and")[0], 0)
        self.assertEqual(self.search("usage", "tools/run.py")[0], 2)
        self.assertEqual(self.search("usage", "tools/gone.py")[0], 0)
        self.write("docs/tools.md", "New example tools/run.py")
        self.assertEqual(self.refresh({"docs/tools.md"}), (1, 0, 0))
        self.assertEqual(self.search("tool", "portability")[0], 0)
        (self.root / "tools/run.py").unlink()
        self.assertEqual(self.refresh(), (0, 2, 1))
        self.assertEqual(self.search("tool", "example")[0], 0)

    def test_decisions(self):
        """Search by question or answer, exclude other projects and ignore malformed lines."""
        self.write("docs/decisions.md", "- 2024-02-03: Prefer compact widgets\n2024-02-03: Prefer compact widgets\nunrelated")
        self.write("docs/log.jsonl", "{bad\n" + "\n".join(json.dumps(dict(kind="q", id=7, **event)) for event in (
            dict(event="add", text="Which widget color?"), dict(event="answer", text="Amber", ts="2025-01-02T00:00:00Z"),
            dict(event="answer", text="Foreign widget", project_id="other"))))
        self.refresh()
        count, hits = self.search("decision", "widget")
        self.assertEqual(count, 2)
        self.assertNotIn("Foreign", hits)
        self.assertIn("docs/decisions.md:1", hits)
        self.assertIn("Q7", hits)
        self.assertEqual(self.search("decision", "widget", since="2025-01-02")[0], 1)
        self.assertIn("docs/log.jsonl:3", self.search("decision", "amber")[1])

    def test_adapter(self):
        """Local queries are allowlisted and scoped to a particular configuration and project."""
        self.write("data/labels.jsonl", json.dumps({"name": "greeting", "text": "welcome " * 500}))
        self.refresh()
        count, text = self.search("local", "greeting")
        self.assertEqual(count, 1)
        self.assertLess(len(text), 500)
        self.assertEqual(self.search("local", "greeting absent")[0], 0)
        self.assertEqual(self.search("local", '"(*)"')[0], 0)
        with self.assertRaises(KitError):
            self.search("local", "greeting", adapter="other")
        self.sources["local:label"] = []
        self.assertEqual(self.search("local", "greeting")[0], 0)
        with self.assertRaises(ValueError):
            self.refresh({"data/labels.jsonl"})
        self.refresh()
        self.assertEqual(self.db.execute("select count(*) from catalog").fetchone()[0], 0)

    def test_validation(self):
        """Reject paths, script configuration, bad dates and invalid bounds."""
        for cfg in ({"queries": {"../file": []}}, {"queries": {"x": ["../file"]}}, {"catalog": {"command": "x"}},
                    {"queries": {"name": "run"}}, {"catalog": {"tools": ["/tmp/file"]}}):
            with self.assertRaises(KitError):
                catalog.settings(cfg, True)
        for check, value in ((queries.date, "2024-02-31"), (queries.text, "x"*513), (queries.limit, 101),
                             (queries.limit, True), (queries.relative, "X:/file")):
            with self.assertRaises(ValueError):
                check(value)

    def test_assignments(self):
        """Distinguish declarations, writes, increments, comparisons and masked strings."""
        source = """class Counter {
          int count = 0;
          void change() {
            int[] values = new int[2]; List<String> names = null;
            count = 4; this.count += 2; count >>>= 1;
            ++this.count; count--; // count = 3
            if (count == 0 || count != 2 || count <= 4 || count >= 5) log("count++");
            /* count = 2 */ values[1] = count; this.other.count = 5;
          }
        }"""
        result = readers.get_reader("java").parse(readers.Source("Counter.java", source))
        refs = [r for r in result.references if r.kind in ("init", "write")]
        self.assertEqual([(r.name, r.line) for r in refs if r.kind == "init"], [("count", 2), ("values", 4), ("names", 4)])
        self.assertEqual([(r.name, r.line, result.definitions[r.caller].name) for r in refs if r.kind == "write"],
                         [("count", n, "change") for n in (5, 5, 5, 6, 6)] +
                         [("values", 8, "change"), ("count", 8, "change")])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
