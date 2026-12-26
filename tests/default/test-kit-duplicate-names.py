#!/usr/bin/env python3
"""No kit module defines a top-level function or class twice: the later one would silently replace the earlier one.
Usage: python3 test-kit-duplicate-names.py"""
import ast
import collections
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"


class Names(unittest.TestCase):
	def test_every_top_level_name_is_defined_once(self):
		twice = []
		for path in sorted(KIT.rglob("*.py")):
			if "plugins" in path.relative_to(KIT).parts[:1]:
				continue
			body = ast.parse(path.read_bytes()).body
			count = collections.Counter(n.name for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
			twice += ["%s: %s" % (path.relative_to(KIT), name) for name, n in count.items() if n > 1]
		self.assertEqual(twice, [])


if __name__ == "__main__":
	unittest.main()
