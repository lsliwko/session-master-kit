#!/usr/bin/env python3
"""Tests of the planned-against-actual estimate statistics in reporting.py: size bands, groups with the "too few data" limit,
`report --by estimates` lines and the derived expectation (same category and size, else same category, else all tasks).
Usage: python3 -I tests/default/test-kit-estimates.py [KIT_ROOT]"""
import os
import shutil
import sqlite3
import sys
import tempfile
import types
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.dont_write_bytecode = True
ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")
BASE = os.path.realpath(tempfile.mkdtemp(prefix="smk-estimates-"))


def load_reporting(state, cats):
	"""Load reporting.py with a stub master module: STATE folder, CATS {task id: category}, durations as seconds text."""
	m = types.ModuleType("stub_master")
	m.STATE = state
	m.P = types.SimpleNamespace(sqlite_ro_uri=lambda p: "file:" + p + "?mode=ro")
	m.ledger_events = lambda _a: []
	m.ledger_path = lambda: os.path.join(state, "none.jsonl")
	m.task_facts = lambda _e: {t: {"category": c} for t, c in cats.items() if c}
	m.fmt_dur = lambda s: "%ds" % int(s)
	mod = tkit.load_path("smk_reporting_est", tkit.kit_path("reporting", folder=KIT), attrs={'M': m})
	m.ledger_path = lambda: os.path.join(state, "ledger.jsonl")
	open(m.ledger_path(), "w").close()
	return mod


def make_db(state, tasks):
	"""Create the progress database with TASKS [(id, state, first estimate s, active s)]."""
	d = os.path.join(state, "plugins", "task_progress")
	os.makedirs(d, exist_ok=True)
	conn = sqlite3.connect(os.path.join(d, "task_progress.db"))
	conn.execute("CREATE TABLE task_progress (task_id INTEGER PRIMARY KEY, state TEXT, initial_est_seconds INTEGER, "
	             "accumulated_seconds REAL, completed_at REAL, updated_at REAL)")
	conn.executemany("INSERT INTO task_progress VALUES (?, ?, ?, ?, 1000, 1000)", tasks)
	conn.commit()
	conn.close()


class Estimates(unittest.TestCase):
	"""Statistics, report lines and hints of the estimate accuracy."""

	def setUp(self):
		"""Fresh state folder per test."""
		self.state = tempfile.mkdtemp(dir=BASE)

	def test_size_band(self):
		"""Planned seconds map to the four bands."""
		R = load_reporting(self.state, {})
		self.assertEqual([R.size_band(s) for s in (60, 1800, 7199, 7200, 30000)], ["S <30m", "M 30m-2h", "M 30m-2h", "L 2h-8h", "XL >8h"])

	def test_too_few_and_ratio(self):
		"""Five tasks give a median ratio; four are "too few data"; open tasks and tasks without a first estimate are left out."""
		tasks = [(i, "done", 600, 1200) for i in range(1, 6)] + [(10 + i, "done", 600, 600) for i in range(4)] + [(30, "in_progress", 600, 5), (31, "done", 0, 5)]
		make_db(self.state, tasks)
		cats = {i: "code" for i in range(1, 6)}
		cats.update({10 + i: "docs" for i in range(4)})
		R = load_reporting(self.state, cats)
		groups = R.estimate_groups(R.estimate_rows())
		self.assertEqual(groups[("code", "S <30m")][0], 5)
		self.assertAlmostEqual(groups[("code", "S <30m")][3], 2.0)
		text = "\n".join(R.estimate_report())
		self.assertIn("2.00x", text)
		self.assertIn("docs / S <30m", text)
		self.assertIn("too few data", text)

	def test_hint_scopes(self):
		"""The hint uses the finest scope with at least five tasks and says how many; none without enough data."""
		make_db(self.state, [(i, "done", 600, 1200) for i in range(1, 6)] + [(i, "done", 6000, 6000) for i in range(6, 9)])
		R = load_reporting(self.state, {**{i: "code" for i in range(1, 6)}, **{i: "code" for i in range(6, 9)}})
		sec, text = R.estimate_hint("code", 900)
		self.assertEqual(sec, 1800)
		self.assertIn("5 similar tasks", text)
		self.assertIn("category code, size S", text)
		sec, text = R.estimate_hint("code", 6000)	# only three tasks of this size: the category has 8
		self.assertIn("category code)", text)
		self.assertIn("8 similar tasks", text)
		sec, text = R.estimate_hint("other", 900)
		self.assertIn("all categories", text)
		self.assertIsNone(R.estimate_hint("code", 0))

	def test_no_data(self):
		"""No database or too few finished tasks: no hint and a clear report line."""
		R = load_reporting(self.state, {})
		self.assertIsNone(R.estimate_hint("code", 900))
		self.assertIn("no finished task", "\n".join(R.estimate_report()))
		make_db(self.state, [(1, "done", 600, 600)])
		R = load_reporting(self.state, {1: "code"})
		self.assertIsNone(R.estimate_hint("code", 900))


if __name__ == "__main__":
	try:
		res = unittest.main(exit=False, verbosity=1)
	finally:
		shutil.rmtree(BASE, ignore_errors=True)
	sys.exit(0 if res.result.wasSuccessful() else 1)
