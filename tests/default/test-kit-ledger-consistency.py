#!/usr/bin/env python3
"""Check routing, history and first writes against isolated project ledgers."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT / "tests")] + sys.path):
	import kit


class Consistency(unittest.TestCase):
	"""Exercise ledger consistency across project changes and legacy views."""
	@classmethod
	def setUpClass(cls):
		"""Install an isolated kit with a second project and load ledger modules."""
		project = kit.temp_project()
		cls.root = Path(project.proj).resolve()
		extra = cls.root.parent / "extra"
		extra.mkdir()
		installed = kit.copy_kit(cls.root / "session-master-kit", ROOT / "session-master-kit")
		config = {"projects": {"extra": {"folder": str(extra)}}}
		(installed / "session-master-config.json").write_text(json.dumps(config), encoding="utf-8")
		env = patch.dict(os.environ, project.env, clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		with patch.object(sys, "path", [str(installed)] + sys.path):
			import master
		assert Path(master.PROJECT).resolve() == cls.root
		cls.ledger = master._submod("ledger")
		from smk.ledger import revisions
		from smk.usage import model_quality
		cls.revisions, cls.quality, cls.error = revisions, model_quality, master.KitError

	def setUp(self):
		"""Create per-test ledger and view paths and capture command output."""
		folder = self.root / self._testMethodName
		folder.mkdir()
		self.path = folder / "ledger.jsonl"
		self.tasks = folder / "tasks.md"
		env = patch.dict(os.environ, MASTER_LEDGER_FILE=str(self.path), MASTER_TASKS_FILE=str(self.tasks),
		                 MASTER_QUESTIONS_FILE=str(folder / "questions.md"))
		env.start()
		self.addCleanup(env.stop)
		output = redirect_stdout(StringIO())
		output.__enter__()
		self.addCleanup(output.__exit__, None, None, None)

	def test_sealed_move_preserves_attribution(self):
		"""Verify project reassignment survives history sealing and subsequent assessment and completion."""
		ledger = self.ledger
		self.assertEqual(ledger.t_load()[1:], ([], []))
		self.assertFalse(self.path.exists())
		ledger.t_add("Count", "Totals")
		ledger.t_status(1, "active")
		ledger.project_cmd("t-project", ["1", "extra"])
		with patch.object(self.revisions, "SEGMENT_BYTES", 1):
			self.quality.record_task_outcome(str(self.root), 1, quality=4)
		ledger.t_done(1, "Complete")
		self.assertEqual(ledger.project_ids(ledger.ledger_events())[("t", "1")], "extra")
		self.assertEqual([(r["op"], r["project"]) for r in self.revisions.history(self.path)],
		                 [("add", "home"), ("status", "home"), ("set", "extra"), ("assessment", "extra"), ("done", "extra")])

	def test_unconverted_tasks_survive_assessment_and_view_refresh(self):
		"""Verify assessment and view refresh reject unconverted tasks without modifying their source."""
		before = b"# Tasks\n\n## Open\n\n### T9 | Totals\n\n## Done\n"
		self.tasks.write_bytes(before)
		with self.assertRaises(self.error):
			self.quality.record_task_outcome(str(self.root), 9, quality=4)
		with self.assertRaises(self.error):
			self.ledger.write_view("t")
		self.assertFalse(self.path.exists())
		self.assertEqual(self.tasks.read_bytes(), before)

	def test_superseding_options_without_default(self):
		"""Verify supersession records the new question and warns when its default is missing."""
		self.ledger.q_add("Include tax?", title="Tax")
		with redirect_stderr(StringIO()) as warnings:
			self.ledger.q_add("Tax?\n(a) Include\n(b) Exclude", title="Tax", supersedes=1)
		self.assertIn("Q2 has options", warnings.getvalue())
		first, second = self.revisions.history(self.path)
		self.assertEqual(first["n"], 1)
		self.assertIn("Q2", second["put"])
		self.assertEqual(second["put"]["Q1/2"]["by"], 2)


if __name__ == "__main__":
	unittest.main()
