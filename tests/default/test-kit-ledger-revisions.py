#!/usr/bin/env python3
"""Synthetic ledger replay and publication tests."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
from smk.ledger import revisions as ledger
from smk.base.errors import KitError


class Revisions(unittest.TestCase):
	"""Exercise revision replay, history snapshots and atomic persistence."""
	def setUp(self):
		"""Allocate a temporary ledger and fixed revision metadata."""
		scratch = tempfile.TemporaryDirectory()
		self.addCleanup(scratch.cleanup)
		self.path = Path(scratch.name) / "ledger.jsonl"
		self.meta = dict(by="master", project="home", ts="2026-01-02T01:00:00Z", kit="1", fence=12)

	def write(self, op, put):
		"""Append a revision with the fixture's metadata."""
		return ledger.append(self.path, op=op, put=put, **self.meta)

	def test_complete_replacements_and_history(self):
		"""Verify revision replay replaces records and preserves turn history and ID counters."""
		self.write("create", {"T8": {"title": "Export totals", "stage": "open"}, "next/Q": 4})
		self.write("ask", {"Q4": {"turn": "author", "last": 1}, "Q4/1": {"text": "Include totals?\n(a) Yes"},
		                   "T8": {"title": "Export totals", "after": ["Q4"]}})
		self.write("answer", {"Q4": {"turn": "closed", "last": 2}, "Q4/2": {"prompt": "Q4/1@2", "choice": 1}})
		self.write("handle", {"Q4/2/handled": True})
		self.write("reopen", {"Q4": {"turn": "author", "last": 3}, "Q4/3": {"text": "Include tax?"}})
		self.write("answer", {"Q4": {"turn": "closed", "last": 4}, "Q4/4": {"prompt": "Q4/3@5", "choice": 2}})
		lines = self.path.read_bytes().splitlines()
		self.assertEqual(len(lines), 6)
		self.assertEqual(ledger.replay(lines[:5]).values["Q4"]["turn"], "author")
		state = ledger.load(self.path)
		self.assertEqual(state.values["T8"], {"title": "Export totals", "after": ["Q4"]})
		self.assertEqual(state.versions["Q4/3"], 5)
		self.assertTrue(state.values["Q4/2/handled"])
		self.assertNotIn("Q4/4/handled", state.values)
		self.assertEqual(state.next_ids, {"T": 9, "Q": 5, "M": 1})

	def test_measurement(self):
		"""Verify a later measurement replaces a run's missing duration."""
		self.write("finish", {"R7/usage": {"tokens": 101, "seconds": None}})
		self.write("measure", {"R7/usage": {"tokens": 101, "seconds": 8}})
		self.assertEqual(ledger.load(self.path).values["R7/usage"], {"tokens": 101, "seconds": 8})

	def test_stale_or_corrupt_write(self):
		"""Verify stale revisions and corrupt ledger tails reject writes without truncation."""
		row = self.write("add", {"M12": {"text": "check"}})
		before = self.path.read_bytes()
		with self.assertRaises(KitError):
			ledger.publish(self.path, row)
		self.assertEqual(self.path.read_bytes(), before)
		for bad in [b"{", b"{}\n", ledger.encode(dict(row, n=3)), ledger.encode(dict(row, n=2, v=3))]:
			self.path.write_bytes(before + bad)
			with self.assertRaises(KitError):
				self.write("receipt", {"M12/receipt": True})
			self.assertEqual(self.path.read_bytes(), before + bad)

	def test_verified_startup_and_recovery(self):
		"""Verify snapshot-based startup and recovery from stale, damaged or missing snapshots."""
		with patch.object(ledger, "SEGMENT_BYTES", 1):
			self.write("ask", {"T8": {"after": ["Q4"]}, "Q4": {"turn": "author"}, "Q4/1": {"text": "First?"}})
			self.write("edit", {"Q4/1": {"text": "Second?"}})
			self.write("answer", {"Q4": {"turn": "closed"}, "Q4/2": {"prompt": "Q4/1@2"}})
		snaps = sorted(self.path.parent.glob("*.history/*.snapshot"))
		self.assertEqual(len(snaps), 2)
		with patch.object(ledger, "_verified", side_effect=AssertionError("read a sealed segment")):
			expected = ledger.load(self.path)
		self.assertEqual(expected.n, 3)
		self.assertEqual(expected.values["T8"]["after"], ["Q4"])
		self.assertEqual([r["n"] for r in ledger.history(self.path)], [1, 2, 3])
		self.assertEqual(next(ledger.history(self.path, "Q4/1", at=1))["put"]["Q4/1"]["text"], "First?")
		for bad in (snaps[0].read_bytes(), b"truncated"):
			snaps[1].write_bytes(bad)
			self.assertEqual(vars(ledger.load(self.path)), vars(expected))
		for snap in snaps:
			snap.unlink()
		self.assertEqual(vars(ledger.load(self.path)), vars(expected))

	def test_past_turns_are_loaded_on_demand(self):
		"""Verify sealed historical question turns are fetched on demand."""
		for i in range(1, 5):
			self.write("turn", {"Q1": {"last": i}, f"Q1/{i}": {"text": f"turn {i}"}})
		with patch.object(ledger, "SEGMENT_BYTES", 1):
			self.write("read", {"Q1/read": True})
		with patch.object(ledger, "_verified", side_effect=AssertionError("eager history read")):
			state = ledger.load(self.path)
			self.assertEqual(state.values["Q1/4"]["text"], "turn 4")
		self.assertEqual(state.values["Q1/1"]["text"], "turn 1")
		self.assertEqual(state.values["Q1/2"]["text"], "turn 2")

	def test_repeated_read_rechecks_bytes_and_lazy_history(self):
		"""Equal sequence numbers and lengths cannot hide replacements or damaged inputs."""
		read = ledger._Read()
		self.write("turn", {"Q1": {"last": 3}, "Q1/1": {"text": "old"}})
		with patch.object(ledger, "SEGMENT_BYTES", 1):
			self.write("read", {"Q1/read": {"text": "one"}})
		self.assertEqual(read.load(self.path).values["Q1/1"]["text"], "old")
		self.path.write_bytes(self.path.read_bytes().replace(b"one", b"two"))
		current = read.load(self.path)
		self.assertEqual(current.values["Q1/read"]["text"], "two")
		self.assertEqual(current.values["Q1/1"]["text"], "old")
		part, = self.path.parent.glob("*.history/*.jsonl")
		good = part.read_bytes()
		part.write_bytes(good.replace(b"old", b"bad"))
		with self.assertRaisesRegex(KitError, "Damaged ledger history"):
			read.load(self.path)
		part.write_bytes(good)
		part.with_suffix(".snapshot").write_bytes(b"broken")
		self.assertIsNot(read.load(self.path), current)

	def test_crash_during_seal(self):
		"""Verify an interrupted history seal preserves the prior state and allows retry."""
		self.write("add", {"Q4": {"turn": "author"}})
		write = ledger.state_files.write_file
		def fail(path, data):
			"""Interrupt snapshot writes while allowing other files to be written."""
			if path.endswith(".snapshot"):
				raise OSError("interrupted")
			write(path, data)
		with patch.object(ledger, "SEGMENT_BYTES", 1), patch.object(ledger.state_files, "write_file", side_effect=fail):
			with self.assertRaises(OSError):
				self.write("close", {"Q4": {"turn": "closed"}})
		self.assertEqual(ledger.load(self.path).values["Q4"]["turn"], "author")
		self.write("close", {"Q4": {"turn": "closed"}})
		self.assertEqual([r["n"] for r in ledger.history(self.path)], [1, 2])

	def test_atomic_failure(self):
		"""Verify a failed atomic replacement preserves the ledger and removes temporary files."""
		self.write("start", {"T8": {"stage": "open"}})
		before = self.path.read_bytes()
		with patch.object(ledger.state_files.PC, "replace_atomic", side_effect=OSError("interrupted")):
			with self.assertRaises(OSError):
				self.write("close", {"T8": {"stage": "closed"}, "T8/progress": {"pct": 100}})
		self.assertEqual(self.path.read_bytes(), before)
		self.assertEqual(list(self.path.parent.iterdir()), [self.path])


if __name__ == "__main__":
	unittest.main()
