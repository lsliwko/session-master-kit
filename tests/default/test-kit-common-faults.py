#!/usr/bin/env python3
"""A brief carries the fixed check list of common review faults before its report format. Temp folders only.
Usage: python3 -I test-kit-common-faults.py [KIT_ROOT]"""
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch_fixture import BatchCase, T, tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


class Brief(BatchCase):
	"""The list in a written brief."""
	def test_the_list_stands_before_the_report_format(self):
		self.ok("t-add", "--title", "change calc", "change calc.py")
		path = os.path.join(T, "made.md")
		self.ok("brief", "t1-calc", "--task", "1", "--no-work-dir", "--no-copy", "--write", path)
		text = tkit.read(path)
		self.assertEqual(text.count("COMMON REVIEW FAULTS (jobs that write code; check each before you report):"), 1)
		self.assertLess(text.index("COMMON REVIEW FAULTS"), text.index("7. REPORT:"))
		block = text[text.index("COMMON REVIEW FAULTS"):].split("\n\n")[0].split("\n")	# the brief may add blocks of its own after it
		self.assertTrue(all(line.startswith("   - ") for line in block[1:]), block)
		self.assertEqual(len(block), 10)
		self.assertLessEqual(len("\n".join(block)), 1200)
		for word in ("Plant a fault", "odd input", "unreadable", "change log", "one lock", "between any two steps", "version before", "the target is yours", "old code"):
			self.assertEqual(sum(word in line for line in block), 1, word)


if __name__ == "__main__":
	unittest.main()
