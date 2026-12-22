"""Compare incremental search results with clean indexes in private project folders."""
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
from smk.search import catalog, code_search as code, doc_search as docs


class IndexIdentity(unittest.TestCase):
    """Exercise the same update entry points as the CLI and path-restricted requests."""

    def setUp(self):
        """Keep the two roots and all databases separate from the checkout."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "first"
        self.other = self.base / "second"
        for root, word in ((self.root, "amber"), (self.other, "green")):
            root.mkdir()
            self.write(root / "README.md", "# " + word)
            self.write(root / "demo.py", "def " + word + "(): pass")
        for tool in (docs, code):
            settings = dict(PROJECTS=None)
            if tool is docs:
                settings.update(CFG={}, DEFAULT_GLOBS=["*.md"], EXCLUDE=())
            else:
                settings.update(project_config=lambda root: {"code_search": {"extensions": [".py"]}})
            override = patch.multiple(tool, **settings)
            override.start()
            self.addCleanup(override.stop)

    def write(self, path, text):
        """Give every revision exactly the same modification time."""
        path.write_bytes(text.encode())
        os.utime(path, (1000000, 1000000))

    def database(self, tool, name="shared"):
        """Return a fixture database path independent of user settings."""
        return str(self.base / (name + ("-docs" if tool is docs else "-code") + ".sqlite"))

    def update(self, tool, paths=None, root=None, name="shared", extra=()):
        """Run a single update on a new connection, including the normal close on failure."""
        args = tool.parse_args(["index", "--root", str(root or self.root), "--force-root", *extra])
        with patch.object(tool, "db_path", return_value=self.database(tool, name)):
            tool.cmd_index(args, quiet=True, paths=paths)
        return args.index_metrics

    def rows(self, tool, name="shared"):
        """Compare searchable content without depending on SQLite row IDs."""
        with closing(sqlite3.connect(self.database(tool, name))) as db:
            sql = ("select path, heading, text from chunks" if tool is docs else
                   "select path, name, sig from sym")
            return sorted(db.execute(sql)), list(db.execute("select path from files order by path"))

    def test_restored_timestamps_and_deletions(self):
        """Full and partial scans must both notice equal-length edits and remove deleted files."""
        for tool, path, text in ((docs, "README.md", "# green"), (code, "demo.py", "def green(): pass")):
            for partial in (False, True):
                with self.subTest(tool=tool.__name__, partial=partial):
                    gone = "gone" + Path(path).suffix
                    self.write(self.root / gone, text)
                    self.write(self.root / path, text.replace("green", "amber"))
                    self.update(tool)
                    self.write(self.root / path, text)
                    (self.root / gone).unlink()
                    self.update(tool, {path, gone} if partial else None)
                    self.update(tool, name="clean" + str(partial))
                    self.assertEqual(self.rows(tool), self.rows(tool, "clean" + str(partial)))

    def test_partial_replacement_refused(self):
        """Forcing a new root requires a full scan even when both configurations match."""
        for tool in (docs, code):
            with self.subTest(tool=tool.__name__):
                self.update(tool)
                before = self.rows(tool)
                with self.assertRaises(ValueError):
                    self.update(tool, {"demo.py", "README.md"}, root=self.other)
                self.assertEqual(self.rows(tool), before)
                with closing(sqlite3.connect(self.database(tool))) as db:
                    self.assertEqual(dict(db.execute("select * from meta"))["root"], str(self.root))

    def test_replacement_rollback_and_retry(self):
        """A late failure must preserve the previous metadata, chunks and full-text postings."""
        self.write(self.root / "old.md", "# obsolete")
        self.write(self.other / "old.md", "# replacement")
        self.update(docs)
        self.update(docs, extra=("--glob", "README.md"))
        before = self.rows(docs)
        with closing(sqlite3.connect(self.database(docs))) as db:
            meta = dict(db.execute("select * from meta"))
        with patch.object(catalog, "update", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.update(docs, root=self.other)
        self.assertEqual(self.rows(docs), before)
        with closing(sqlite3.connect(self.database(docs))) as db:
            self.assertEqual(dict(db.execute("select * from meta")), meta)
            self.assertTrue(docs.search(db, "amber", 1))
        self.update(docs, root=self.other)
        self.update(docs, root=self.other, name="clean")
        self.assertEqual(self.rows(docs), self.rows(docs, "clean"))
        with closing(sqlite3.connect(self.database(docs))) as db:
            self.assertFalse(docs.search(db, "amber obsolete", 1))
            self.assertTrue(docs.search(db, "green", 1))

    def test_document_identity_under_write_lock(self):
        """The writer must acquire its reservation before reading ownership or saved globs."""
        statements = []
        connect = docs.connect

        def traced(**kwargs):
            """Capture the connection's SQL statements in execution order."""
            db = connect(**kwargs)
            db.set_trace_callback(statements.append)
            return db

        with patch.object(docs, "connect", traced):
            self.update(docs)
        sql = [s.lower() for s in statements]
        self.assertLess(sql.index("begin immediate"), next(i for i, s in enumerate(sql) if "from meta" in s))

    def test_document_parser(self):
        """Old parser metadata requires a complete update."""
        self.update(docs)
        with closing(sqlite3.connect(self.database(docs))) as db:
            db.execute("insert or replace into meta values('parser_sig','old')")
            db.commit()
        with self.assertRaises(ValueError):
            self.update(docs, {"README.md"})
        self.assertEqual(self.update(docs)["changed"], 1)

    def test_document_settings(self):
        """An exclusion change cannot leave unrelated, newly excluded paths searchable."""
        self.update(docs)
        with patch.object(docs, "EXCLUDE", ("README.md",)):
            with self.assertRaises(ValueError):
                self.update(docs, {"other.md"})
            self.update(docs)
            self.assertEqual(self.rows(docs), ([], []))

    def test_legacy_upgrade_rollback(self):
        """An interrupted upgrade leaves a timestamp-only index usable for the next retry."""
        for tool, path, column, value in ((docs, "README.md", "size int", 7), (code, "demo.py", "kind text", "code")):
            with self.subTest(tool=tool.__name__):
                with closing(sqlite3.connect(self.database(tool))) as db:
                    db.execute("create table files(path text primary key, mtime real, " + column + ")")
                    db.execute("create table meta(k text primary key, v text)")
                    db.execute("insert into meta values('root', ?)", (str(self.root),))
                    db.execute("insert into files values(?,1000000,?)", (path, value))
                    db.commit()
                with patch.object(catalog, "update", side_effect=RuntimeError("interrupted")):
                    with self.assertRaises(RuntimeError):
                        self.update(tool)
                with closing(sqlite3.connect(self.database(tool))) as db:
                    self.assertEqual(list(db.execute("select * from files")), [(path, 1000000, value)])
                self.update(tool)
                self.update(tool, name="clean")
                self.assertEqual(self.rows(tool), self.rows(tool, "clean"))
                self.assertEqual(self.update(tool)["reused"], 1)

    def test_refresh_after_last_deletion(self):
        """A completed scan of an empty folder must still pick up later arrivals."""
        (self.root / "README.md").unlink()
        self.update(docs)
        self.write(self.root / "new.md", "# arrival")
        with closing(sqlite3.connect(self.database(docs))) as db:
            db.execute("update meta set v='1' where k='last_index'")
            db.commit()
            with patch.object(docs, "db_path", return_value=self.database(docs)):
                docs.refresh_index(docs.parse_args(["q", "arrival"]), db)
            self.assertTrue(docs.search(db, "arrival", 1))

    def test_catalog_preserved_timestamp(self):
        """A catalog source can change without changing its length or timestamp."""
        with patch.object(docs, "CFG", {"catalog": {"tools": ["demo.py"]}}):
            for partial in (False, True):
                with self.subTest(partial=partial):
                    self.write(self.root / "demo.py", "# amber")
                    self.update(docs)
                    self.write(self.root / "demo.py", "# green")
                    self.update(docs, {"demo.py"} if partial else None)
                    with closing(sqlite3.connect(self.database(docs))) as db:
                        self.assertEqual(list(db.execute("select body from catalog")), [("green",)])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
