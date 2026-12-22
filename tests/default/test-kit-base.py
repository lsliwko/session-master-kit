#!/usr/bin/env python3
"""Local and UTC timestamps, library errors, command diagnostics and bounded hook logging."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
import kit_loader  # noqa: E402

kit_loader.install()
from smk import project  # noqa: E402
from smk.base import timefmt  # noqa: E402
from smk.base.errors import KitError  # noqa: E402
from smk.cli import command_errors  # noqa: E402
from smk.hooks import entry  # noqa: E402


class Boundaries(unittest.TestCase):
	"""Check behavior independently of the host project and the system time zone."""

	def test_timestamps(self):
		"""Time zones, missing offsets, malformed records and short ages."""
		stamp = 1700000000
		self.assertEqual(timefmt.format_utc(stamp), "2023-11-14T22:13:20Z")
		self.assertEqual(timefmt.parse_utc("2023-11-14 22:13:20"), stamp)
		self.assertEqual(timefmt.parse_local(timefmt.format_local(stamp)), stamp)
		self.assertEqual(timefmt.parse_local(timefmt.format_local(stamp, offset=True)), stamp)
		for parse in (timefmt.parse_local, timefmt.parse_utc):
			self.assertEqual(parse("2023-11-15T00:13:20.500+02:00"), stamp + 0.5)
			self.assertEqual(parse("2023-11-14T22:13:20Z"), stamp)
			for text in ("2023-11-14", "2023-11-14 22:13", "2023-11-14 22:13:20"):
				self.assertEqual(parse(text + " (backfill)"), parse(text))
			self.assertIsNone(parse("2023-02-29"))
			self.assertIsNone(parse(None))
		with patch.object(timefmt.time, "time", return_value=7200):
			self.assertEqual((timefmt.ago(60), timefmt.ago(0)), ("119 min", "2 h"))

	def test_standalone_entries(self):
		"""Legacy imports work before the master starts and share the package module."""
		code = ("import importlib, sys\n"
		        "sys.path.insert(0, sys.argv[1])\n"
		        "entry = importlib.import_module(sys.argv[2])\n"
		        "assert entry is importlib.import_module(sys.argv[3])")
		for target in ("search.data_index", "upkeep.archiver", "upkeep.recurring_nudges", "upkeep.maintenance_indexes"):
			with self.subTest(target=target):
				subprocess.run([sys.executable, "-I", "-c", code, str(ROOT / "session-master-kit"),
				                target.split(".")[1], "smk." + target], check=True)

	def test_command_error(self):
		"""A library error carries its diagnostic until a CLI renders it once."""
		self.assertTrue(issubclass(KitError, Exception))
		err = io.StringIO()
		with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stopped:
			with command_errors():
				raise KitError("usage: example\n  missing number", code=2)
		self.assertEqual(stopped.exception.code, 2)
		self.assertEqual(err.getvalue(), "usage: example\n  missing number\n")

	def test_hook_errors(self):
		"""A hook can fail without disclosing input, printing diagnostics or depending on a writable log."""
		def broken():
			"""Simulate an unexpected hook error with sensitive details."""
			raise ValueError("payload\nmore")

		out = io.StringIO()
		with tempfile.TemporaryDirectory() as root, patch.object(project, "current", SimpleNamespace(state=root)), \
		     contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
			log = Path(root, "hook-errors.log")
			self.assertEqual(entry.run(lambda: 2), 2)
			self.assertFalse(log.exists())
			log.write_bytes(b"x" * entry.LOG_LIMIT)
			for _ in range(2):
				self.assertEqual(entry.run(broken), 0)
			data = log.read_text(encoding="utf-8")
			self.assertEqual(len(data.splitlines()), 2)
			self.assertEqual(data.count("broken ValueError"), 2)
			self.assertNotIn("payload", data)
			self.assertLessEqual(os.path.getsize(log), entry.LOG_LIMIT)
			with patch.object(project.current, "state", str(log)):
				self.assertEqual(entry.run(broken), 0)
		self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
	unittest.main()
