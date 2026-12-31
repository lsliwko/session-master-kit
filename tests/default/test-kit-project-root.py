#!/usr/bin/env python3
"""Project discovery and index root safety with an isolated home and state folder."""
import ntpath
import os
from contextlib import closing
from pathlib import Path
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


ROOT = Path(__file__).resolve().parents[2]
SEARCH_TOOLS = {"code-search.py": "code.sqlite", "doc-search.py": "docs.sqlite"}


class ProjectRootTests(unittest.TestCase):
    """Exercise project selection and root refusals without consulting the user's home."""

    def setUp(self):
        """Create a start directory below a home with a global provider folder."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / "users" / "home"
        self.start = self.home / "project" / "src"
        self.start.mkdir(parents=True)
        (self.home / ".claude").mkdir()
        self.state = self.base / "state"
        self.env = {key: val for key, val in os.environ.items()
                    if not key.startswith(("SESSION_MASTER_", "CLAUDE_", "CODEX_", "GEMINI_", "MASTER_"))}
        self.env.pop("CODE_SEARCH_DB", None)
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), SESSION_MASTER_DIR=str(self.state),
                        SMK_SEARCH_NO_METRICS="1", SESSION_MASTER_RAG_DIR=str(self.state / "rag"))	# one index for all roots

    def run_python(self, *args, cwd=None, **overrides):
        """Run a kit entry point with the test's temporary HOME, USERPROFILE, and state."""
        return subprocess.run([sys.executable, "-I", "-X", "utf8", *map(str, args)], cwd=cwd or self.start,
                              env={**self.env, **overrides}, capture_output=True, encoding="utf-8", timeout=150)

    def index_root(self, db):
        """Read the indexed root from a database in the test state folder."""
        path = self.state / "rag" / db
        self.assertTrue(path.is_file(), path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            return Path(conn.execute("SELECT v FROM meta WHERE k = 'root'").fetchone()[0])

    def test_search_falls_back_to_start(self):
        """Provider folders in home and above home do not select a search root."""
        (self.home.parent / ".codex").mkdir()
        for script, db in SEARCH_TOOLS.items():
            with self.subTest(tool=script):
                result = self.run_python(ROOT / "session-master-kit" / script, "index")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.index_root(db), self.start)

    def test_refusal_and_force_root(self):
        """Both home and its parent require force even when the database is new."""
        for script, db in SEARCH_TOOLS.items():
            args = [ROOT / "session-master-kit" / script, "index"]
            for root in (self.home, self.home.parent):
                with self.subTest(tool=script, root=root.name):
                    result = self.run_python(*args, "--root", root)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("--force-root", result.stderr)
                    self.assertFalse((self.state / "rag" / db).exists())
            for root in (self.home, self.home.parent):
                with self.subTest(tool=script, forced_root=root.name):
                    result = self.run_python(*args, "--root", root, "--force-root")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(self.index_root(db), root)

    def test_case_alias_on_case_insensitive_filesystem(self):
        """Detect the same home directory when the filesystem accepts another spelling."""
        alternate = self.home.with_name(self.home.name.upper())
        if not alternate.exists():
            self.skipTest("case-sensitive test filesystem")
        for script, db in SEARCH_TOOLS.items():
            command = ROOT / "session-master-kit" / script
            with self.subTest(tool=script):
                result = self.run_python(command, "index", "--root", alternate)
                self.assertEqual(result.returncode, 2, result.stderr)
                result = self.run_python(command, "index", HOME=str(alternate), USERPROFILE=str(alternate))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.index_root(db), self.start)

    def test_query_skips_refresh_of_forced_root(self):
        """A stale home index stays searchable without granting another scan."""
        (self.home / "sample.py").write_text("class SearchMarker:\n    pass\n", encoding="utf-8")
        (self.home / "README.md").write_text("# Searchmarker\nExample text\n", encoding="utf-8")
        for script, db in SEARCH_TOOLS.items():
            with self.subTest(tool=script):
                command = ROOT / "session-master-kit" / script
                args = dict(SESSION_MASTER_PROJECT_DIR=str(self.home))
                result = self.run_python(command, "index", "--force-root", **args)
                self.assertEqual(result.returncode, 0, result.stderr)
                db_path = self.state / "rag" / db
                with closing(sqlite3.connect(db_path)) as conn, conn:
                    conn.execute("UPDATE meta SET v = '0' WHERE k = 'last_index'")
                result = self.run_python(command, "q", "Searchmarker", **args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                with closing(sqlite3.connect(db_path)) as conn:
                    self.assertEqual(conn.execute("SELECT v FROM meta WHERE k = 'last_index'").fetchone()[0], "0")

    def test_installed_and_relocated_callers(self):
        """Master, statistics and hooks share the fallback in a relocated kit."""
        kit = self.base / "relocated"
        tkit.copy_kit(kit, tkit.kit_dir(root=ROOT), skip=(".state", "__pycache__", ))
        probe = "import runpy, sys\nns = runpy.run_path(sys.argv[1])\nprint(ns[sys.argv[2]] if sys.argv[2] in ns else ns['__getattr__'](sys.argv[2]))"  # master.py answers its names through __getattr__
        for script, key in (("master.py", "PROJECT"), ("session-stats.py", "CWD"), ("reread-guard-hook.py", "PROJECT")):
            with self.subTest(tool=script):
                result = self.run_python("-c", probe, kit / script, key)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(Path(result.stdout.strip()), self.start)
        installed = kit.rename(kit.parent / "session-master-kit")
        result = self.run_python("-c", probe, installed / "master.py", "PROJECT")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()), kit.parent)

    def test_marker_precedence_and_configured_root(self):
        """Git files remain markers at home and above it, and project-local provider folders still win."""
        probe = "import runpy, sys; print(runpy.run_path(sys.argv[1])['find_project']())"
        args = ["-c", probe, Path(tkit.kit_path("code-search", root=ROOT))]
        marker = self.home.parent / ".git"
        marker.touch()
        project = self.start.parent
        self.assertEqual(Path(self.run_python(*args).stdout.strip()), marker.parent)
        (self.home / ".git").mkdir()
        self.assertEqual(Path(self.run_python(*args).stdout.strip()), self.home)
        (project / ".codex").touch()
        self.assertEqual(Path(self.run_python(*args).stdout.strip()), self.home)
        (project / ".gemini").mkdir()
        self.assertEqual(Path(self.run_python(*args).stdout.strip()), project)
        self.assertEqual(Path(self.run_python(*args, SESSION_MASTER_PROJECT_DIR=str(self.start)).stdout.strip()), self.start)

    def test_windows_home_and_case(self):
        """Windows uses USERPROFILE and compares paths case insensitively across drive boundaries."""
        with mock.patch.dict(os.environ, self.env, clear=True):
            providers = runpy.run_path(tkit.kit_path("providers", root=ROOT))
            guard = providers["is_home_or_parent"]
            windows_path = mock.Mock(wraps=ntpath)
            windows_path.realpath.side_effect = ntpath.normpath
            windows_path.samefile.return_value = False
            with mock.patch.dict(guard.__globals__, os=SimpleNamespace(path=windows_path)), \
                    mock.patch.dict(os.environ, USERPROFILE=r"C:\Users\Profile"):
                self.assertTrue(guard(r"c:\users\PROFILE"))
                self.assertTrue(guard(r"C:\USERS"))
                self.assertTrue(guard("C:\\"))
                self.assertFalse(guard(r"C:\Users\Profile\work"))
                self.assertFalse(guard(r"C:\Users\Profile-other"))
                self.assertFalse(guard(r"D:\Users\Profile"))
                with mock.patch.dict(os.environ, USERPROFILE=r"\\server\share\Users\Profile"):
                    self.assertTrue(guard(r"\\SERVER\SHARE"))
                    self.assertFalse(guard(r"\\SERVER\SHARE-other"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
