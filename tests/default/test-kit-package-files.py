#!/usr/bin/env python3
"""The installed package holds every file of the kit: each file under session-master-kit/ matches a package-data pattern of pyproject.toml.
Usage: python3 test-kit-package-files.py"""
import glob
import os
import sys
import tomllib
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
sys.path.pop(0)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")


class PackageData(unittest.TestCase):
	def test_every_kit_file_is_packaged(self):
		with open(os.path.join(ROOT, "pyproject.toml"), "rb") as f:
			patterns = tomllib.load(f)["tool"]["setuptools"]["package-data"]["session_master_kit"]
		packaged = {os.path.normpath(p) for pattern in patterns for p in glob.glob(pattern, root_dir=KIT, recursive=True, include_hidden=True)}
		kept = {os.path.relpath(os.path.join(d, name), KIT) for d, subs, names in os.walk(KIT) for name in names
		        if "__pycache__" not in d and ".state" not in d.split(os.sep) and name != ".DS_Store" and not name.endswith(".pyc")}
		if os.path.isdir(os.path.join(KIT, "plugins")):	# an installed copy has local plugins
			kept = {p for p in kept if p.split(os.sep)[0] != "plugins"}
		self.assertEqual(sorted(kept - packaged), [], "not in the wheel")


if __name__ == "__main__":
	unittest.main()
