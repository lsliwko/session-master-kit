#!/usr/bin/env python3
"""platform_optimise.py with faked commands and a faked Win32 layer: tmutil calls and failures, attribute flag set / clear / errors, disk_free.
No system setting is ever changed. Usage: python3 test-kit-platform-optimise.py KIT_FOLDER"""
import os
import subprocess
import sys
import tempfile
import types
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

KIT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(KIT, "session-master-kit") if os.path.isdir(os.path.join(KIT, "session-master-kit")) else KIT
sys.path.insert(0, KIT)
sys.argv = sys.argv[:1]
import platform_optimise as PO  # noqa: E402


def runner(returncode=0, stdout="", stderr="", raises=None):
	"""Fake subprocess.run recording its calls in .calls."""
	calls = []

	def run(argv, **kw):
		"""Record the invocation and simulate the configured outcome."""
		calls.append((argv, kw))
		if raises:
			raise raises
		return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
	run.calls = calls
	return run


class Tm(unittest.TestCase):
	"""The tmutil wrappers."""

	def test_support_flags(self):
		"""Backup only on darwin, index only on Windows."""
		self.assertTrue(PO.Backend("darwin").backup_supported())
		self.assertFalse(PO.Backend("linux").backup_supported())
		self.assertTrue(PO.Backend("win32").index_supported())
		self.assertFalse(PO.Backend("darwin").index_supported())
		self.assertEqual(PO.Backend().platform, sys.platform)

	def test_excluded_answers(self):
		"""isexcluded maps both answers and refuses an unknown one."""
		self.assertTrue(PO.Backend("darwin", runner(stdout="[Excluded]   /x\n")).backup_excluded("/x"))
		self.assertFalse(PO.Backend("darwin", runner(stdout="[Included]   /x\n")).backup_excluded("/x"))
		with self.assertRaises(OSError):
			PO.Backend("darwin", runner(stdout="what")).backup_excluded("/x")

	def test_exclude_include_commands(self):
		"""addexclusion / removeexclusion go to tmutil with the path and a timeout."""
		run = runner()
		b = PO.Backend("darwin", run)
		b.backup_exclude("/p")
		b.backup_include("/p")
		self.assertEqual([c[0] for c in run.calls], [["tmutil", "addexclusion", "/p"], ["tmutil", "removeexclusion", "/p"]])
		self.assertEqual(run.calls[0][1]["timeout"], PO.COMMAND_TIMEOUT)

	def test_failures_become_oserror(self):
		"""A failing exit code, a timeout and a missing command all raise OSError."""
		with self.assertRaises(OSError) as c:
			PO.Backend("darwin", runner(returncode=1, stderr="denied")).backup_exclude("/p")
		self.assertIn("denied", str(c.exception))
		with self.assertRaises(OSError) as c:
			PO.Backend("darwin", runner(returncode=3)).backup_exclude("/p")
		self.assertIn("exit 3", str(c.exception))
		with self.assertRaises(OSError):
			PO.Backend("darwin", runner(raises=subprocess.TimeoutExpired("tmutil", 30))).backup_exclude("/p")
		with self.assertRaises(OSError):
			PO.Backend("darwin", runner(raises=ValueError())).backup_exclude("/p")


class Win(unittest.TestCase):
	"""The attribute flag with a fake attribute table instead of kernel32."""

	def backend(self, attrs, put_ok=True):
		"""A Backend whose Win32 layer reads and writes the dict ATTRS (path -> value)."""
		b = PO.Backend("win32")
		b._win = lambda: (lambda p: attrs.get(p, PO.INVALID_ATTRIBUTES), lambda p, v: (attrs.__setitem__(p, v) or True) if put_ok else False)
		return b

	def test_flag_roundtrip(self):
		"""Exclude sets bit 0x2000 and keeps the others, include clears only it."""
		attrs = {"C:\\d": 0x10}
		b = self.backend(attrs)
		self.assertFalse(b.index_excluded("C:\\d"))
		b.index_exclude("C:\\d")
		self.assertEqual(attrs["C:\\d"], 0x10 | PO.NOT_CONTENT_INDEXED)
		self.assertTrue(b.index_excluded("C:\\d"))
		b.index_include("C:\\d")
		self.assertEqual(attrs["C:\\d"], 0x10)

	def test_errors(self):
		"""An unreadable folder or a refused write raises OSError."""
		b = self.backend({})
		for call in (b.index_excluded, b.index_exclude, b.index_include):
			with self.assertRaises(OSError):
				call("C:\\none")
		with self.assertRaises(OSError):
			self.backend({"C:\\d": 0}, put_ok=False).index_exclude("C:\\d")

	def test_win_binding_types(self):
		"""_win declares argument and result types on the two kernel32 calls (faked library, nothing is called)."""
		import ctypes

		class Fn:
			"""A function object that accepts the type declarations."""
			argtypes = restype = None

		lib = types.SimpleNamespace(GetFileAttributesW=Fn(), SetFileAttributesW=Fn())
		real = getattr(ctypes, "WinDLL", None)
		ctypes.WinDLL = lambda name, use_last_error=False: lib
		try:
			get, put = PO.Backend("win32")._win()
		finally:
			if real is None:
				del ctypes.WinDLL
			else:
				ctypes.WinDLL = real
		self.assertIs(get, lib.GetFileAttributesW)
		self.assertIs(put, lib.SetFileAttributesW)
		self.assertEqual(len(put.argtypes), 2)


class Disk(unittest.TestCase):
	"""disk_free walks up to an existing parent."""

	def test_missing_folder(self):
		"""A path that does not exist answers for its nearest existing parent."""
		with tempfile.TemporaryDirectory() as d:
			free, total = PO.disk_free(os.path.join(d, "a", "b"))
		self.assertTrue(0 < free <= total)


if __name__ == "__main__":
	unittest.main(verbosity=2)
