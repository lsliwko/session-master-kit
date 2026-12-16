"""Run selected live methods using the matching unit module's fixtures."""
import importlib
import os
import sys
import unittest


def fixture(name):
	"""Import a test file from the sandbox with its normal kit root argument."""
	sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "default"))
	return importlib.import_module(name)


def run(*classes):
	"""Select only methods declared here. Inherited tests stay in the unit suite."""
	tests = [cls(name) for cls in classes for name in vars(cls) if name.startswith("test_")]
	if not tests:
		raise RuntimeError("no integration cases")
	result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(tests))
	sys.exit(0 if result.wasSuccessful() else 1)
