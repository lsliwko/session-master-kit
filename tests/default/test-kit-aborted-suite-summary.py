#!/usr/bin/env python3
"""Tests that `test-kit.sh --summary` reports an aborted run (non-zero exit without a FAIL line) instead of ALL PASS."""
import os
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class SummaryAbort(unittest.TestCase):
	"""An early stop of the inner run must surface in the --summary output and the exit status."""

	def test_aborted_run_is_not_all_pass(self):
		"""Check: a run that exits early (unreadable kit archive) prints ABORTED, no ALL PASS, and a non-zero exit."""
		with tempfile.TemporaryDirectory() as tmp:
			r = subprocess.run(["bash", os.path.join(HERE, "test-kit.sh"), "--summary", os.path.join(tmp, "missing.zip")],
			                   capture_output=True, text=True, timeout=300,
			                   env={k: v for k, v in os.environ.items() if k != "TEST_KIT_INNER"})	# run inside test-kit.sh the marker would skip the summary wrapper
		out = r.stdout + r.stderr
		self.assertNotEqual(r.returncode, 0, out)
		self.assertIn("ABORTED", out)
		self.assertNotIn("ALL PASS", out)


if __name__ == "__main__":
	unittest.main()
