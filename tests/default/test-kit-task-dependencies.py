"""Deterministic checks of shared task dependencies, terminal links and release eligibility."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
import master

ledger = master._submod("ledger")
progress = tkit.load_path("task_progress", ROOT / "examples/plugins/task_progress.py")


class Dependencies(unittest.TestCase):
	"""Replay the same ledger before and after dependencies are satisfied."""

	def setUp(self):
		"""Build a ledger with one question and two tasks, one waiting on both."""
		self.events = [
			{"kind": "q", "id": 222, "event": "add", "title": "Decision", "date": "2026-12-16"},
			{"kind": "t", "id": 232, "event": "add", "title": "First task", "date": "2026-12-16"},
			{"kind": "t", "id": 233, "event": "add", "title": "Follow-up", "date": "2026-12-16",
			 "on": ["Q222", "T232", "version 11.10.0"]},
		]

	def replay(self, version):
		"""Read the follow-up with its current dependency metadata."""
		active, dependencies = {}, {}
		with patch.object(master, "kit_version", return_value=version):
			blocks, _ = ledger.ledger_replay("t", self.events, active_waits=active, dependencies=dependencies)
		return blocks, active, dependencies

	def test_mixed_wait(self):
		"""Every dependency must clear, with numeric version comparisons."""
		blocks, active, dependencies = self.replay("11.9.19")
		self.assertEqual(ledger.task_block_info(active[233])["blocked_by"], self.events[-1]["on"])
		self.assertIn("Blocked by: Q222, T232, version 11.10.0", ledger._display_task_block(blocks[-1], active[233]))
		self.assertEqual(ledger.question_task_waits(dependencies)[222][0]["remaining"], ["T232", "version 11.10.0"])
		self.events.extend([{"kind": "q", "id": 222, "event": "answer"}, {"kind": "t", "id": 232, "event": "prerelease"}])
		for version in ("unknown", "11.9.20"):
			self.assertEqual(self.replay(version)[1][233]["remaining"], ["version 11.10.0"])
		for version in ("11.10.0", "12.0.0"):
			self.assertFalse(self.replay(version)[1])

	def test_parse_and_cycle(self):
		"""Add, edit and block accept the same syntax and reject invalid dependencies."""
		self.assertEqual(ledger._task_wait_refs("after q222, after T232, after version 11.10.0, T232"),
		                 self.events[-1]["on"])
		with self.assertRaisesRegex(master.KitError, "not: version 11.10"):
			ledger._task_wait_refs("after version 11.10")
		with self.assertRaisesRegex(master.KitError, "no such question or task: T999"):
			ledger._check_task_wait({"kind": "t", "event": "add", "id": None, "on": ["T999"]}, self.events)
		with self.assertRaisesRegex(master.KitError, "T232 -> T233 -> T232"):
			ledger._check_task_wait({"kind": "t", "event": "set", "id": 232, "on": ["T233"]}, self.events)
		self.events.append({"kind": "t", "event": "set", "id": 233, "on": ledger._task_wait_refs("none", allow_clear=True)})
		self.assertFalse(self.replay("11.9.19")[1])

	def test_live_version_in_loop(self):
		"""A version change is visible to the loop even with an older task view on disk."""
		self.events[-1]["on"] = ["version 11.10.0"]
		blocks, _, _ = self.replay("11.9.19")
		with TemporaryDirectory() as folder:
			path = Path(folder) / "tasks.md"
			path.write_text("## Open\n" + "\n".join(blocks), encoding="utf-8")
			live = SimpleNamespace(t_load=lambda: ("", self.replay("11.10.0")[0], []), t_num=ledger.t_num, q_field=ledger.q_field)
			with patch.object(progress, "_tasks_md", return_value=path):
				stale = progress._load_ledger_titles(folder, SimpleNamespace())
				fresh = progress._load_ledger_titles(folder, live)
			self.assertEqual(progress._loop_tasks(stale, (), 0)["pending"], [232])
			self.assertEqual(progress._loop_tasks(fresh, (), 0)["pending"], [232, 233])

	def test_terminal_links(self):
		"""Only numbered entries receive dashboard links, and plain output keeps their labels."""
		blocks, active, _ = self.replay("11.9.19")
		with TemporaryDirectory() as folder:
			(Path(folder) / "dashboard-port").write_text("8766\n", encoding="utf-8")
			with patch.object(master, "STATE", folder), patch.object(sys.stdout, "isatty", return_value=True):
				linked = ledger._display_task_block(blocks[-1], active[233], links=True)
			self.assertIn("/v2/dashboard#Q222\033\\Q222", linked)
			self.assertIn("/v2/dashboard#T232\033\\T232", linked)
			self.assertIn(", version 11.10.0", linked)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
