#!/usr/bin/env python3
"""The newest progress reports per task are read incrementally: equal to a read of the whole history after appends, a rewrite, a
cut, a second writer and a seal, while only new revisions are parsed. The owner of a task costs one ledger check per request.
Usage: python3 test-kit-progress-latest.py KIT_PROJECT_ROOT"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger_fixture import legacy
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
import master  # noqa: E402,F401
from smk.ledger import places, progress, revisions  # noqa: E402


def shape(record):
	return record["note"]


class Latest(unittest.TestCase):
	def setUp(self):
		scratch = tempfile.TemporaryDirectory()
		self.addCleanup(scratch.cleanup)
		self.path = Path(scratch.name) / "ledger.jsonl"
		self.path.write_bytes(b"")
		for scope in (patch.object(places, "ledger_path", return_value=str(self.path)), patch.object(progress, "_LATEST", {})):
			scope.start()
			self.addCleanup(scope.stop)

	def report(self, tid, note):
		revisions.publish(str(self.path), legacy(revisions.load(str(self.path)), op="progress", by="test", project="home", ts="2026-01-01T00:00:00+00:00", put={f"T{tid}/progress": {"note": note}}))

	def whole(self, limit=3):
		out = {}
		for r in progress.history():
			out.setdefault(r["task_id"], []).insert(0, shape(r))
		return {tid: rows[:limit] for tid, rows in out.items()}

	def latest(self):
		return progress.latest(revisions.load(str(self.path)).n, shape, 3)

	def parsed(self):
		"""latest() and the number of revisions it applied."""
		seen, real = [], progress._Latest.apply

		def apply(kept, revision):
			seen.append(revision["n"])
			real(kept, revision)
		with patch.object(progress._Latest, "apply", apply):
			return self.latest(), len(seen)

	def fill(self, count, prefix="n"):
		for i in range(count):
			self.report(1 + i % 2, f"{prefix}{i}")

	def test_only_appended_lines_are_parsed(self):
		self.fill(8)
		self.assertEqual(self.latest(), self.whole())
		self.assertEqual(self.parsed(), (self.whole(), 0))
		self.report(1, "new")
		got, applied = self.parsed()
		self.assertEqual((got, applied), (self.whole(), 1))
		self.assertEqual(got[1][0], "new")

	def test_line_of_a_second_writer(self):
		self.fill(2)
		self.latest()
		last = json.loads(self.path.read_bytes().splitlines()[-1])
		last.update(n=last["n"] + 1, put={"T2/progress": {"note": "other"}})
		with self.path.open("ab") as f:
			f.write(json.dumps(last).encode() + b"\n")
		self.assertEqual(progress.latest(last["n"], shape, 3)[2][0], "other")

	def test_rewritten_and_cut_file(self):
		self.fill(6)
		self.latest()
		lines = self.path.read_bytes().splitlines(keepends=True)
		self.path.write_bytes(b"".join(lines).replace(b'"n0"', b'"changed"'))
		tkit.drop_ledger_database(self.path)
		self.assertEqual(self.latest(), self.whole())
		self.assertIn("changed", self.latest()[1])
		self.path.write_bytes(b"".join(lines[:3]))
		tkit.drop_ledger_database(self.path)
		self.assertEqual(self.latest(), self.whole())
		self.assertEqual(self.latest()[1], ["n2", "n0"])

	def test_seal_between_reads(self):
		self.fill(4)
		self.latest()
		self.report(1, "before seal")
		self.assertTrue(revisions.create_snapshot(str(self.path)))
		self.report(2, "after seal")
		self.assertEqual(self.latest(), self.whole())
		with patch.object(revisions, "rows_of", side_effect=AssertionError("a sealed file is read again")):
			self.report(1, "next")
			self.assertEqual(self.latest()[1][0], "next")
		self.fill(2, "second")
		self.assertTrue(revisions.create_snapshot(str(self.path)))
		self.assertEqual(self.latest(), self.whole())

	def test_earlier_revision(self):
		self.fill(6)
		full = self.latest()
		self.assertEqual(progress.latest(2, shape, 3), {1: ["n0"], 2: ["n1"]})
		self.assertEqual(self.latest(), full)
		revisions.create_snapshot(str(self.path))
		self.assertEqual(progress.latest(2, shape, 3), {1: ["n0"], 2: ["n1"]})


class Owners(unittest.TestCase):
	def test_one_ledger_check_per_request(self):
		from smk.agents import status_files
		from smk.base import once
		calls = []
		with patch.object(status_files, "_owners", lambda: calls.append(1) or {}):
			with once.reads(files=True):
				for n in range(50):
					status_files._task_owner([n])
			self.assertEqual(len(calls), 1)
			status_files._task_owner([1])
			status_files._task_owner([1])
		self.assertEqual(len(calls), 3)


class QueueFollow(unittest.TestCase):
	"""The queue service follows a running job every few seconds: the queue file is rewritten only for news."""

	def updates(self, offset, data, unsure=False):
		from types import SimpleNamespace
		from smk.jobqueue import service, store
		job = {"id": 1, "run": "r", "cancel": False, "offset": 5, "state": "running", "unsure": unsure, "started_ts": 1.0, "outs": []}
		row = {"state": "running", "offset": offset, "data": data, "result": None}
		worker = SimpleNamespace(link=SimpleNamespace(call=lambda *a, **k: {"runs": {"r": row}}))
		with patch.object(store, "update", return_value=None) as update, patch.object(store, "log_file", return_value=os.devnull):
			service.Worker.follow(worker, job)
		return update.call_count

	def test_nothing_new_leaves_the_queue_alone(self):
		self.assertEqual(self.updates(5, ""), 0)

	def test_news_are_written(self):
		self.assertEqual(self.updates(9, "bmV3"), 1)
		self.assertEqual(self.updates(5, "", unsure=True), 1)


if __name__ == "__main__":
	unittest.main()
