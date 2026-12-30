"""Stop hook and the lines of the loop's last round: fresh lines of this master are used without observing again; old, foreign or
damaged records are not, nor lines whose ledger, registry, settings or pause have changed since. ROOT = argv[1]."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

HERE = Path(__file__).resolve().parent
base = tkit.load_path("loop_check_base", HERE / "test-task-loop-check.py")
base.setUpModule()
tp = base.tp


class SavedLines(unittest.TestCase):
	"""The Stop hook with a task-loop-lines.json; the snapshot is a stub."""
	def setUp(self):
		"""The base fixtures, with the settings file of the master."""
		base.LoopPush.setUp(self)
		self.master.ledger_events = self.master._submod("ledger").ledger_events
		self.master.config_paths = lambda: [str(self.root / "session-master.json")]

	run_in = base.LoopPush.run_in
	run_clock = base.Hardening.run_clock
	inbox = base.Hardening.inbox

	def stamp(self):
		"""The stamp of the files as they are now."""
		return self.run_in(lambda: tp._inputs_stamp(self.master, str(self.root)))[0]

	def record(self, **change):
		"""Write the saved lines of a round of this owner; CHANGE replaces fields."""
		data = {key: self.owner.get(key) for key in ("pid", "lstart", "fence_token")}
		data.update(ts=999, took=1.0, stamp=self.stamp(), lines=[["Start T1 now.", "start", None]])
		data.update(change)
		(self.root / "task-loop-lines.json").write_text(json.dumps(data))

	def stop_lines(self):
		"""(stop hook lines, whether the snapshot ran)."""
		for name in (tp.NOTIFIED_FILE, tp.STOP_CHAIN_FILE):
			if (self.root / name).exists():
				(self.root / name).unlink()
		ran = []
		def slow(*args, **kwargs):
			"""The snapshot, which takes too long for a hook: note that it ran."""
			ran.append(1)
			return None, ["Start T2 computed."]
		with patch.object(tp, "_loop_snapshot", slow), patch.object(tp, "_inbox_line", lambda *a: None):
			return list(self.run_in(self.stop, {})[0] or []), bool(ran)

	def test_fresh_lines_are_used_at_once(self):
		"""Fresh lines of this master: no snapshot, so its duration does not delay the hook; an empty round counts too."""
		self.record()
		self.assertEqual(self.stop_lines(), (["Start T1 now."], False))
		self.record(lines=[])
		self.assertEqual(self.stop_lines(), ([], False))

	def test_old_foreign_and_damaged_records_are_not_used(self):
		"""Each of these makes the hook observe itself."""
		for change in ({"ts": 800}, {"ts": 2000}, {"fence_token": -5}, {"pid": -5}, {"lstart": "other"}, {"lines": 7}, {"ts": "x"}):
			with self.subTest(change=change):
				self.record(**change)
				self.assertEqual(self.stop_lines(), (["Start T2 computed."], True))
		(self.root / "task-loop-lines.json").write_text("{not json")
		self.assertEqual(self.stop_lines(), (["Start T2 computed."], True))

	def test_age_limit_is_two_rounds(self):
		"""Used up to 2 x (interval + round time) after the round began, not later."""
		limit = 2 * (tp._loop_settings(self.master.CONFIG)["interval_seconds"] + 10)
		for age, ran in ((limit - 2, False), (limit + 2, True)):
			with self.subTest(age=age):
				self.record(ts=1000 - age, took=10)
				self.assertEqual(self.stop_lines()[1], ran)

	def test_saved_line_keeps_key_and_job(self):
		"""Watchdog lines are left out, key and job stay, and the time is that of the round's start."""
		path = str(self.root / "task-loop-lines.json")
		lines = [tp._Line("jobx finished, T1 open.", "thekey", "jobx"), "WATCHDOG jobx stalled"]
		stamp = self.stamp()
		self.run_in(lambda: tp._save_lines(path, self.owner, 30, stamp, lines))
		self.assertEqual(json.loads(Path(path).read_text())["ts"], 970)
		saved = self.run_in(lambda: tp._saved_lines(path, self.master, self.owner, str(self.root)))[0]
		self.assertEqual([(str(l), tp._key(l), l.job) for l in saved], [("jobx finished, T1 open.", "thekey", "jobx")])

	def test_round_lines_hold_until_something_changes(self):
		"""The real lines of a round are given as saved; after any change of what they were built from, the hook observes itself."""
		self.run_clock(["run"], until=1010, interval=20)
		self.master.owner_state = Mock(return_value="alive")
		path = self.root / "task-loop-lines.json"
		saved = json.loads(path.read_text())
		self.assertTrue(any(line[0].startswith("Start T") and ", T" in line[0] for line in saved["lines"]), saved["lines"])
		self.assertFalse(self.stop_lines()[1])
		def pause():
			"""Stop the loop during its pause."""
			(self.root / tp.PAUSE_FILE).write_text('{"stopped": true}')
		changes = {
			"task done": lambda: base.lf.append(self.book.path, dict(kind="t", event="done", id=6, text="complete", ts="2026-01-01T00:00:00+00:00")),
			"progress": lambda: self.book.update(1, state="in_progress", now=1000),
			"registry": lambda: (self.root / "procs.json").write_text("[]\n\n"),
			"saved settings": lambda: (self.root / "general-settings.json").write_text("{}"),
			"settings file": lambda: (self.root / "session-master.json").write_text("{}"),
			"pause": pause,
		}
		for name, change in changes.items():
			with self.subTest(change=name):
				saved["stamp"] = self.stamp()
				path.write_text(json.dumps(saved))
				self.assertFalse(self.stop_lines()[1])
				self.run_in(change)
				self.assertTrue(self.run_in(lambda: tp._saved_lines(str(path), self.master, self.owner, str(self.root)))[0] is None)

	def test_a_write_during_the_round_voids_its_lines(self):
		"""The files are recorded before the round: after a ledger write inside its snapshot the hook observes itself."""
		def writing(*args, **kwargs):
			"""A snapshot with a ledger write in the middle of it."""
			base.lf.append(self.book.path, dict(kind="t", event="done", id=6, text="complete", ts="2026-01-01T00:00:00+00:00"))
			return None, ["Start T6 now."]
		with patch.object(tp, "_loop_snapshot", writing):
			self.run_clock(["run"], until=1010, interval=20)
		self.master.owner_state = Mock(return_value="alive")
		self.assertTrue((self.root / "task-loop-lines.json").exists())
		self.assertEqual(self.stop_lines(), (["Start T2 computed."], True))

	def test_skipped_round_drops_the_lines(self):
		"""A paused or disabled round leaves nothing to be used after it."""
		self.record()
		with patch.object(tp, "_loop_snapshot", lambda *a, **k: ("task loop disabled", [])):
			self.run_clock(["run"], until=1010, interval=20)
		self.assertFalse((self.root / "task-loop-lines.json").exists())


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
