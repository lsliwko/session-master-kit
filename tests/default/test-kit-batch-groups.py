#!/usr/bin/env python3
"""Joint reviews in groups of at most `batch.review_group` changes, and the counts `batch review --done` needs. Temp folders only.
Usage: python3 -I test-kit-batch-groups.py [KIT_ROOT]"""
import json
import os
import re
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch_fixture import BatchCase, ENV, PROJ, STATE, tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
os.environ.update(ENV)
tkit.load_path("kit_master", os.path.join(PROJ, "session-master-kit", "master.py"))	# the kit in this process
from smk.upkeep import batch_review  # noqa: E402
from unittest import mock  # noqa: E402

JOBS = ["c1", "c2", "c3", "c4", "c5"]


class Groups(BatchCase):
	"""One review order per group."""
	def joined(self, jobs=JOBS, **batch):
		"""Join a batch of one new file per job."""
		self.config(review=True, **batch)
		for job in jobs:
			self.change(job, job + ".py", None, "X = 1\n")
			self.addCleanup(lambda path=os.path.join(PROJ, job + ".py"): os.path.exists(path) and os.remove(path))
		self.ok("batch", "start", "--now")
		self.ok("batch", "run", "1")

	def orders(self):
		"""The review orders that `batch review` writes."""
		out = self.ok("batch", "review", "1")
		return [tkit.read(path) for path in re.findall(r"^\S.*review(?:-\d+)?\.md$", out, re.M)]

	def done(self, *counts):
		"""`batch review --done`."""
		return self.ok("batch", "review", "1", "--done", *counts)

	def test_five_changes_make_two_orders(self):
		"""Four and one, each with its own rows, the strict text and its own `--done`."""
		self.joined()
		orders = self.orders()
		self.assertEqual(len(orders), 2)
		rows = [re.findall(r"^\| (c\d) \|  \| (c\d)\.py \| (.*) \|$", text, re.M) for text in orders]
		self.assertEqual([[r[0] for r in part] for part in rows], [JOBS[:4], JOBS[4:]])
		self.assertTrue(all(r[0] == r[1] and "test_calc.py" in r[2] for part in rows for r in part), rows)
		strict = tkit.read(os.path.join(PROJ, "session-master-kit", "templates", "review-strict.md")).strip()
		for text in orders:
			self.assertIn(strict, text)
			self.assertIn("Plant your own faults in every change", text)
		self.assertIn("--done c1=PLANTED/CAUGHT c2=", orders[0])
		self.assertIn("--done c5=PLANTED/CAUGHT`", orders[1])

	def test_group_size_setting(self):
		"""The number is a setting."""
		self.joined(review_group=2)
		self.assertEqual(len(self.orders()), 3)

	def test_one_group_keeps_the_name(self):
		"""Four changes are one order, `review.md`."""
		self.joined(JOBS[:4])
		out = self.ok("batch", "review", "1")
		self.assertIn("review.md", out)
		self.assertNotIn("review-1.md", out)

	def test_done_needs_every_change(self):
		"""Missing changes are named; a batch passes only when every change has counts."""
		self.joined()
		refuse = lambda *counts: self.fail_with("batch", "review", "1", "--done", *counts)
		out = refuse()
		self.assertTrue(all(job in out for job in JOBS), out)
		out = refuse("c1=3/3", "c3=2/1")
		self.assertIn("missing for: c2, c4 (", out)
		self.assertIn("not JOB=", refuse("c5=1/2"))
		self.assertIn("not JOB=", refuse("c5=1"))
		self.assertIn("no change of batch 1: zz", refuse("c5=1/1", "zz=1/1"))
		self.assertIn("for c1, c2, c3, c4, c5", self.fail_with("batch", "passed", "1"))
		out = self.done("c5=0/0")
		self.assertIn("no fault planted in c5", out)
		self.assertIn("still to review: c1, c2, c3, c4", out)
		self.assertIn("for c1, c2, c3, c4", self.fail_with("batch", "passed", "1"))
		self.assertNotIn("still to review", self.done("c1=1/1", "c2=1/0", "c3=2/2", "c4=1/1"))
		self.assertEqual(self.batches()["1"]["counts"]["c2"], [1, 0])
		self.done("c1=4/4", "c2=1/1", "c3=1/1", "c4=1/1")
		self.assertEqual(self.batches()["1"]["counts"]["c1"], [4, 4])
		self.ok("batch", "passed", "1")

	def test_reviews_side_by_side_keep_all_counts(self):
		"""Two `--done` that read the record at the same time both stay."""
		record = {"project": "home", "changes": [{"job": "a", "applied": True}, {"job": "b", "applied": True}]}
		kept = {}
		def change(_number, fn):
			fresh = dict(record, **kept)
			out = fn(fresh)
			kept.update(fresh)
			return out
		with mock.patch.object(batch_review.batch, "setting", return_value=1), mock.patch.object(batch_review.batch_run, "_change", change):
			batch_review.done("1", dict(record), ["a=2/2"])
			batch_review.done("1", dict(record), ["b=3/3"])
		self.assertEqual(kept["counts"], {"a": [2, 2], "b": [3, 3]})

	def test_a_change_taken_out_needs_no_counts(self):
		"""Only changes in the joint copy are asked for."""
		changes = [{"job": "a", "applied": True}, {"job": "b", "applied": False}]
		self.assertEqual(batch_review.unreviewed({"changes": changes, "counts": {}}), ["a"])

	def test_the_order_asks_the_reviewer_for_no_master_command(self):
		"""The reviewer gives findings and counts to the master."""
		self.joined(JOBS[:1])
		text = self.orders()[0]
		self.assertIn("give the master the file and the counts", text)
		self.assertIn("The master records them with `master.py batch fault 1 --file FILE`", text)

	def test_record_of_an_earlier_kit(self):
		"""A review recorded without counts still counts."""
		self.joined(JOBS[:1])
		path = os.path.join(STATE, "batches.json")
		data = json.loads(tkit.read(path))
		del data["batches"]["1"]["counts"]
		tkit.write(path, json.dumps(data))
		self.assertIn("no review recorded", self.fail_with("batch", "passed", "1"))
		data["batches"]["1"]["reviewed"] = True
		tkit.write(path, json.dumps(data))
		self.ok("batch", "passed", "1")


if __name__ == "__main__":
	unittest.main()
