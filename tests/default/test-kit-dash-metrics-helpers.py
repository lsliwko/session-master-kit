#!/usr/bin/env python3
"""dashboard_metrics helpers that need no dashboard state: incremental Claude usage-row cache (appends, partial lines, truncation,
replacement, eviction, the saved copy in the state folder), parsed-event cache, ISO timestamp parsing, percentile.
Usage: python3 -I test-kit-dash-metrics-helpers.py [KIT_ROOT]"""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
DM = tkit.load_path("dm_helpers_under_test", Path(tkit.kit_path("dashboard_metrics", root=ROOT)))


def line(mid, ts="2026-12-14T10:00:00Z", inp=1, cc=2, out=3, cr=4, typ="assistant"):
	"""One transcript JSONL line (with a trailing newline)."""
	return json.dumps({"type": typ, "timestamp": ts, "message": {"id": mid, "usage": {
		"input_tokens": inp, "cache_creation_input_tokens": cc, "output_tokens": out, "cache_read_input_tokens": cr}}}) + "\n"


class Helpers(unittest.TestCase):
	"""Pure helpers of dashboard_metrics."""

	def setUp(self):
		"""Temp transcript path, clean caches."""
		self.tmp = tempfile.TemporaryDirectory()
		self.path = os.path.join(self.tmp.name, "t.jsonl")
		DM._USAGE_ROWS_CACHE.clear()
		DM._PARSED_EVENTS_CACHE.clear()

	def tearDown(self):
		"""Remove the temp folder and unbind the module."""
		vars(DM).pop("M", None)
		DM._USAGE_DISK.update(path=None, saved_at=0.0, dirty=False)
		self.tmp.cleanup()

	def write(self, text, mode="w"):
		"""Write TEXT to the transcript."""
		with open(self.path, mode, encoding="utf-8") as f:
			f.write(text)

	def test_usage_rows_incremental(self):
		"""First row per message id, unusable lines skipped, partial last line waits, truncation re-reads."""
		self.write(line("m1") + "not json with \"usage\"\n" + line("m2", typ="user") + '{"x": 1, "usage": 2}\n' + line("m1", inp=99))
		rows = DM._claude_usage_rows(self.path)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0][1:], (1, 2, 3, 4, None))
		self.write(line("m3")[:40], "a")	# partial line
		self.assertEqual(len(DM._claude_usage_rows(self.path)), 1)
		self.write(line("m3")[40:], "a")	# completed
		self.assertEqual(len(DM._claude_usage_rows(self.path)), 2)
		self.write(line("n1"))	# shorter than the cached offset: read again from the start
		self.assertEqual([r[1] for r in DM._claude_usage_rows(self.path)], [1])
		self.assertEqual(len(DM._USAGE_ROWS_CACHE), 1)

	def test_evict(self):
		"""Cached transcripts that are not discovered any more are dropped."""
		self.write(line("m1"))
		DM._claude_usage_rows(self.path)
		DM._PARSED_EVENTS_CACHE["gone"] = (1, [])
		DM._evict_usage_rows({self.path})
		self.assertIn(self.path, DM._USAGE_ROWS_CACHE)
		self.assertNotIn("gone", DM._PARSED_EVENTS_CACHE)
		DM._evict_usage_rows(set())
		self.assertEqual(DM._USAGE_ROWS_CACHE, {})

	def restart(self, state):
		"""Put the module in the state of a new process that uses the state folder STATE."""
		DM.M = types.SimpleNamespace(STATE=state)
		DM._USAGE_ROWS_CACHE.clear()
		DM._USAGE_DISK.update(path=None, saved_at=0.0, dirty=False)

	def test_usage_rows_survive_a_restart(self):
		"""Saved rows are loaded by a new process, which reads only the appended bytes; a replaced transcript is read again."""
		state = os.path.join(self.tmp.name, "state")
		self.restart(state)
		self.write(line("m1") + line("m2"))
		DM._load_usage_rows()
		before = DM._claude_usage_rows(self.path)
		DM._save_usage_rows()
		saved = os.path.join(state, "dashboard-usage-rows.json")
		self.assertTrue(os.path.isfile(saved))
		self.restart(state)
		DM._load_usage_rows()
		self.assertEqual(DM._USAGE_ROWS_CACHE[self.path]["offset"], os.path.getsize(self.path))
		self.assertEqual(DM._claude_usage_rows(self.path), before)
		self.write(line("m2", inp=99) + line("m3", inp=7), "a")	# m2 is already known from the saved rows
		self.assertEqual([r[1] for r in DM._claude_usage_rows(self.path)], [1, 1, 7])
		self.write(line("n1", inp=5))
		self.assertEqual([r[1] for r in DM._claude_usage_rows(self.path)], [5])

	def test_saved_usage_rows_write_interval(self):
		"""Nothing is written without new rows or within the write interval; changed rows are written after it."""
		state = os.path.join(self.tmp.name, "state")
		saved = os.path.join(state, "dashboard-usage-rows.json")
		self.restart(state)
		DM._load_usage_rows()
		DM._save_usage_rows()
		self.assertFalse(os.path.exists(saved))
		self.write(line("m1"))
		DM._claude_usage_rows(self.path)
		DM._save_usage_rows()
		size = os.path.getsize(saved)
		self.write(line("m2"), "a")
		DM._claude_usage_rows(self.path)
		DM._save_usage_rows()
		self.assertEqual(os.path.getsize(saved), size)
		DM._USAGE_DISK["saved_at"] -= DM._USAGE_SAVE_S
		DM._save_usage_rows()
		self.assertGreater(os.path.getsize(saved), size)

	def test_damaged_saved_usage_rows(self):
		"""A damaged, foreign or older-format file is ignored and the transcript is read from the start."""
		state = os.path.join(self.tmp.name, "state")
		os.makedirs(state)
		self.write(line("m1"))
		good_head = '{"version": 1, "files": {%s: ' % json.dumps(self.path)
		for text in ("", "{", "[]", '{"version": 0, "files": {}}', '{"version": 1, "files": []}', good_head + "[1, 2]}}", good_head + '[1, 2, {"m": [1]}]}}'):
			with open(os.path.join(state, "dashboard-usage-rows.json"), "w", encoding="utf-8") as f:
				f.write(text)
			self.restart(state)
			DM._load_usage_rows()
			self.assertEqual(DM._USAGE_ROWS_CACHE, {}, text)
			self.assertEqual(len(DM._claude_usage_rows(self.path)), 1)

	def test_parsed_events_cache(self):
		"""The parser runs once per unchanged file; a changed file or a missing file parses again."""
		self.write("a")
		calls = []

		def parser(p):
			"""Count calls."""
			calls.append(p)
			return [len(calls)]
		self.assertEqual(DM._parsed_events(self.path, "codex", parser), [1])
		self.assertEqual(DM._parsed_events(self.path, "codex", parser), [1])
		self.write("abc")
		self.assertEqual(DM._parsed_events(self.path, "codex", parser), [2])
		self.assertEqual(DM._parsed_events(self.path + ".missing", "codex", parser), [3])

	def test_iso_epoch(self):
		"""Z, offsets, naive, space separated, minute precision, garbage."""
		z = DM._iso_to_utc_epoch("2026-12-14T10:00:00Z")
		self.assertEqual(DM._iso_to_utc_epoch("2026-12-14T10:00:00"), z)
		self.assertEqual(DM._iso_to_utc_epoch("2026-12-14T12:00:00+02:00"), z)
		self.assertEqual(DM._iso_to_utc_epoch("2026-12-14 10:00:00"), z)
		self.assertEqual(DM._iso_to_utc_epoch("2026-12-14 10:00"), z)
		self.assertEqual(DM._iso_to_utc_epoch("2026-12-14T10:00:00z"), z)
		self.assertEqual(DM._iso_to_utc_epoch("2026-12-14T10:00 trailing"), z)
		for bad in ("", None, "garbage", "2026-13-45T99:99"):
			self.assertIsNone(DM._iso_to_utc_epoch(bad))

	def test_percentile(self):
		"""Nearest rank, empty list, single value."""
		self.assertIsNone(DM._percentile([], 50))
		self.assertEqual(DM._percentile([5], 95), 5.0)
		self.assertEqual(DM._percentile([1, 2, 3, 4, 5], 50), 3.0)
		self.assertEqual(DM._percentile([1, 2, 3, 4, 5], 100), 5.0)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])
