#!/usr/bin/env python3
"""Claude Code autoCompactWindow buffer: `context_tuning.compact_buffer` (default 45000) is added to the hard limit by
`claude_windows`, a configured value is honoured, 0 keeps the unbuffered window and a dry run writes nothing.
Usage: python3 test-kit-compact-margin.py [KIT_PROJECT_ROOT] [-v]"""
import json
import os
import shutil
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
MODEL = "claude-opus-5-5"
DOC = {"models": {MODEL: {"provider": "claude", "hard": 200000, "ceiling": 200000}}}


def window(config):
	"""Return the Claude window of the opus model for the kit CONFIG."""
	return T.claude_windows(DOC, config, {}, P)[MODEL]


class CompactBuffer(unittest.TestCase):
	"""The window is the hard limit plus the compaction buffer."""

	def test_default_buffer(self):
		"""No configuration: hard 200000 -> window 245000 (tuning on or off)."""
		self.assertEqual(T.tune_config({})["compact_buffer"], 45000)
		self.assertEqual(window({}), 245000)
		self.assertEqual(window({"context_tuning": {"enabled": True}}), 245000)

	def test_configured_buffer(self):
		"""A configured buffer replaces the default; a wrong type is ignored."""
		self.assertEqual(window({"context_tuning": {"compact_buffer": 50000}}), 250000)
		self.assertEqual(window({"context_tuning": {"compact_buffer": "x"}}), 245000)

	def test_zero_buffer_is_old_behaviour(self):
		"""Buffer 0 gives the unbuffered window (hard limit, never below the sub-agent cap + margin)."""
		self.assertEqual(window({"context_tuning": {"compact_buffer": 0}}), 235000)	# 200000 sub-agent cap + 35000
		self.assertEqual(window({"context_tuning": {"compact_buffer": 0}, "context_cap": {"tokens": 150000}}), 200000)
		self.assertEqual(T.claude_window(200000, 150000), 200000)

	def test_dry_run_writes_nothing(self):
		"""apply_claude_windows with dry_run reports the 245000 change and leaves the file alone; a real run writes it."""
		tmp = tempfile.mkdtemp(prefix="kitmargin-")
		self.addCleanup(shutil.rmtree, tmp, True)
		path = os.path.join(tmp, "settings.local.json")
		before = json.dumps({"other": 1})
		with open(path, "w") as f:
			f.write(before)
		wins = T.claude_windows(DOC, {}, {}, P)
		ch = T.apply_claude_windows(path, wins, P.write_atomic, dry_run=True)
		self.assertEqual(ch, [(MODEL, None, 245000)])
		with open(path) as f:
			self.assertEqual(f.read(), before)
		T.apply_claude_windows(path, wins, P.write_atomic)
		with open(path) as f:
			self.assertEqual(json.load(f)["modelSettings"][MODEL]["autoCompactWindow"], 245000)
		self.assertEqual(T.apply_claude_windows(path, wins, P.write_atomic), [])


if __name__ == "__main__":
	unittest.main()
