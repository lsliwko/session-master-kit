#!/usr/bin/env python3
"""Tests for the dashboard savings panel note when guard advisories are missing."""
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "session-master-kit")
sys.path.insert(0, KIT)
sys.dont_write_bytecode = True
R = tkit.load_path("dashboard_render_t", tkit.kit_path("dashboard_render", folder=KIT))


class SavingsNote(unittest.TestCase):
	"""The savings panel explains missing guard advisories."""

	def test_missing_ledger(self):
		"""No ledger file: the note names the file and the writer hooks."""
		note = R._savings_note({"reread": 0, "tip": 0, "context": 0, "ledger_present": False})
		self.assertIn("does not exist", note)
		self.assertIn("reread-guard-hook.py", note)

	def test_empty_ledger(self):
		"""An empty ledger is explained without reporting verified savings."""
		note = R._savings_note({"reread": 0, "tip": 0, "context": 0, "ledger_present": True})
		self.assertIn("no reread, tip or context events", note)
		self.assertNotIn("Verified savings", note)

	def test_events(self):
		"""Guard events recorded: no note."""
		self.assertEqual(R._savings_note({"reread": 2, "tip": 0, "context": 0, "ledger_present": True}), "")


if __name__ == "__main__":
	unittest.main()
