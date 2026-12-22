"""The code index writer refuses a database that another program wrote, and replaces it only with --force-root."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
from smk.search import code_search as code
from smk.base.errors import KitError

FOREIGN = (
    {"schema": "4", "parser_sig": "a" * 40, "config": '{"extensions":[".py"]}', "root": "", "last_index": "1"},
    {"config": '{"extensions":[".py"]}|99', "root": "", "last_index": "1"},
    {"parser_sig": "b" * 40, "root": "", "last_index": "1"},
)


class ForeignIndex(unittest.TestCase):
    """A fork of the code search tool may share the database file; the kit must never wipe its rows by accident."""

    def setUp(self):
        """Give each test its own temporary folder and settings."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "proj"
        self.root.mkdir()
        (self.root / "demo.py").write_text("def amber(): pass\n")
        self.db = str(self.base / "code.sqlite")
        for override in (patch.multiple(code, PROJECTS=None, project_config=lambda root: {"code_search": {"extensions": [".py"]}}),
                         patch.object(code, "db_path", return_value=self.db)):
            override.start()
            self.addCleanup(override.stop)

    def plant(self, meta):
        """Write a database with the fork's row and META (root = this project)."""
        with closing(code.connect()) as c:
            c.execute("delete from meta")
            c.execute("delete from sym")
            c.execute("insert into sym(path, name) values('fork.py', 'forkrow')")
            c.executemany("insert into meta values(?, ?)", [(k, v or str(self.root)) if k == "root" else (k, v) for k, v in meta.items()])
            c.commit()

    def index(self, *extra):
        """Run the index command on the test root."""
        code.cmd_index(code.parse_args(["index", "--root", str(self.root), *extra]), quiet=True)

    def names(self):
        """Return the sorted symbol names in the index."""
        with closing(sqlite3.connect(self.db)) as c:
            return sorted(r[0] for r in c.execute("select name from sym"))

    def test_foreign_index_refused(self):
        """An index of another tool is refused and stays unchanged."""
        for meta in FOREIGN:
            with self.subTest(meta=meta):
                self.plant(meta)
                self.assertIsNotNone(code.foreign_index(meta))
                with self.assertRaises(KitError) as e:
                    self.index()
                self.assertIn("not this kit's index", str(e.exception))
                self.assertEqual(self.names(), ["forkrow"])

    def test_force_root_replaces(self):
        """--force-root replaces an index of another tool."""
        self.plant(FOREIGN[0])
        self.index("--force-root")
        self.assertNotIn("forkrow", self.names())
        self.assertIn("amber", self.names())
        with closing(sqlite3.connect(self.db)) as c:
            meta = dict(c.execute("select k, v from meta"))
        self.assertIsNone(code.foreign_index(meta))
        self.index()  # the kit's own index updates without the flag
        self.assertIn("amber", self.names())

    def test_own_and_older_index_accepted(self):
        """Own indexes, also of an older schema, are not foreign."""
        self.assertIsNone(code.foreign_index({}))
        self.assertIsNone(code.foreign_index({"config": '{}|%d' % (code.SCHEMA - 1), "parser_sig": "c" * 64}))
        self.index()
        self.assertEqual(self.names(), ["amber"])


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1])
