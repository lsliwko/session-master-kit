#!/usr/bin/env python3
"""Tests of the weekly report additions: one name per model, question wait line, waste lines."""
import os
import sys
import types
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

REPO_ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(REPO_ROOT, "session-master-kit")
sys.path.insert(0, KIT)
import providers as P  # noqa: E402

R = tkit.load_path("smk_reporting_test", tkit.kit_path("reporting", folder=KIT))
R.bind(types.SimpleNamespace(P=P, fmt_tokens=lambda v: "%dk" % (v // 1000), fmt_dur=lambda s: "%ds" % s))


class WeeklyReport(unittest.TestCase):
	"""Pure-function checks of reporting.py."""

	def test_models_one_name(self):
		"""`opus` joins `claude-opus-5-5`, `<synthetic>` is dropped, a bare alias joins the full id seen in sessions."""
		out = R.normalise_models({"opus": 10, "claude-opus-5-5": 90, "<synthetic>": 5, "claude-sonnet-5-5": 7, "claude-sonnet-5-5 (sessions)": 3})
		self.assertEqual(out, {"claude-opus-5-5": 100, "claude-sonnet-5-5": 7, "claude-sonnet-5-5 (sessions)": 3})

	def test_wait_line(self):
		"""Median, longest and open count; the empty case says so."""
		self.assertEqual(R._waiting_line({"q_waits": [10, 90, 20], "q_open": 2}),
		                 "question wait (latest revision only): 3 answered, median 20s, longest 90s, 2 still open")
		self.assertEqual(R._waiting_line({"q_waits": [], "q_open": 1}),
		                 "question wait (latest revision only): no wait times recorded in the window, 1 still open")

	def test_waste_lines(self):
		"""Three waste lines with tokens and a hint; nothing for an empty overview."""
		ov = {"reread_files": {"a.py": 4, "b.py": 0}, "outputs": {"Bash: ls": 50000}, "long_agents": [(200000, "job", 60)]}
		lines = R._waste_lines(ov)
		self.assertEqual(len(lines), 3)
		self.assertIn("a.py x4", lines[0])
		self.assertNotIn("b.py", lines[0])
		self.assertIn("50k", lines[1])
		self.assertIn("200k", lines[2])
		self.assertEqual(R._waste_lines({"reread_files": {}, "outputs": {}, "long_agents": []}), [])


if __name__ == "__main__":
	unittest.main()
