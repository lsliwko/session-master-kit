#!/usr/bin/env python3
"""The host's own compaction setting for the master limit: Claude Code gets one top-level window HOST_MARGIN
above the limit; other settings stay and a dry run writes nothing.
Usage: python3 test-kit-compact-margin.py [KIT_PROJECT_ROOT] [-v]"""
import json
import os
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BASE = tkit.load_path("kitcompact_base", os.path.join(ROOT, "tests", "default", "test-kit-compact.py"), register=True)
T = BASE.T
P = BASE.P


class MasterWindow(unittest.TestCase):
	"""Provider.apply_master_window for Claude Code."""

	def apply(self, provider, path, hard, config=None, dry_run=False):
		"""Write the window of PROVIDER for the master limit HARD into PATH; return the [(model, old, new)] changes."""
		return P.get_provider(provider).apply_master_window(path, hard, config or {}, P.write_atomic, dry_run=dry_run)

	def test_claude(self):
		"""The limit plus the host margin, never below the smallest window the host accepts; other keys stay, a file that is no object is refused."""
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, ".claude", "settings.local.json")
			self.assertEqual(self.apply("claude", path, 200000, dry_run=True), [(None, None, 234000)])
			self.assertFalse(os.path.exists(os.path.dirname(path)))
			self.assertEqual(self.apply("claude", path, 200000), [(None, None, 234000)])
			self.assertEqual(self.apply("claude", path, 200000), [])
			P.write_atomic(path, json.dumps({"permissions": {"allow": ["Bash(ls)"]}, "autoCompactWindow": 1}))
			self.assertEqual(self.apply("claude", path, 1000), [(None, 1, 100000)])
			self.assertEqual(BASE.jload(path), {"permissions": {"allow": ["Bash(ls)"]}, "autoCompactWindow": 100000})
			P.write_atomic(path, "[1, 2]")
			with self.assertRaises(ValueError):
				self.apply("claude", path, 200000)
			self.assertEqual(BASE.text(path), "[1, 2]")

if __name__ == "__main__":
	unittest.main()
