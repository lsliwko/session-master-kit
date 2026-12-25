#!/usr/bin/env python3
"""`master.py batch review / fault / repair / fixed`: a bad change set aside, the second repair and the take-out, faults during
a test run and a run that stopped half-way. Temp folders only. Usage: python3 -I test-kit-batch-repair.py [KIT_ROOT]"""
import json
import os
import shutil
import subprocess
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch_fixture import BatchCase, ENV, PROJ, STATE, T, run, tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


class Repair(BatchCase):
	"""The repair rounds of a batch."""
	def test_two_repairs_then_taken_out(self):
		"""A change that still fails after two repairs is taken out."""
		self.config(review=True)
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.change("b", "other.py", None, "B = 1\n")
		self.joined()
		self.assertIn("review.md", self.ok("batch", "review", "1"))
		for turn in range(3):
			self.ok("batch", "fault", "1", "b", "other.py", "wrong value %d" % turn)
			out = self.ok("batch", "repair", "1")
			if turn == 1:
				self.assertIn("Second failure", tkit.read(os.path.join(STATE, "batch-1", "faults.md")))
			if turn < 2:
				for f in self.batches()["1"]["faults"]:
					if f["open"]:
						self.ok("batch", "fixed", "1", str(f["id"]))
		self.assertIn("taken out: b", out)
		self.assertFalse(os.path.exists(os.path.join(self.joint(), "other.py")))
		self.assertIn("return 'y'", tkit.read(os.path.join(self.joint(), "calc.py")))

	def test_set_aside_keeps_the_newer_change_and_retries_the_others(self):
		"""Setting a change aside keeps its newer version and retries the others."""
		self.change("bad", "calc.py", "a + b", "a - b")
		old = self.batches()["1"]["changes"][0]["patch"]
		self.change("good", "calc.py", "a + b", "b + a")
		self.change("z", "other.py", None, "B = 1\n")
		self.ok("batch", "start", "--now")
		newer = os.path.join(T, "bad-new.patch")
		shutil.copy(old, newer)
		self.ok("batch", "add", "bad", "--patch", newer, "--test", self.test)
		self.assertIn("set aside: bad", self.ok("batch", "run", "1"))
		self.assertEqual([(c["job"], c["patch"]) for c in self.batches()["2"]["changes"]], [("bad", newer)])
		self.assertEqual(self.batches()["1"]["faults"], [])
		self.assertIn("b + a", tkit.read(os.path.join(self.joint(), "calc.py")))

	def test_two_changes_that_only_fail_together(self):
		"""Two changes that fail only together are both reported."""
		tkit.write(os.path.join(PROJ, "other.py"), "B = 0\n")
		tkit.write(os.path.join(PROJ, "calc.py"), "A = 0\n")
		tkit.write(os.path.join(PROJ, "test_calc.py"), "import os, sys\nsys.path.insert(0, os.getcwd())\nimport calc, other\nassert not (calc.A and other.B)\n")
		self.change("a", "calc.py", "A = 0", "A = 1")
		self.change("b", "other.py", "B = 0", "B = 1")
		self.assertNotIn("set aside", self.joined())
		self.assertEqual([f["job"] for f in self.batches()["1"]["faults"]], ["?"])

	def test_markers_after_a_take_out(self):
		"""Conflict markers left after a take out are reported."""
		self.two()
		self.change("c", "calc.py", "return a + b", "return b + a")
		self.joined()
		for turn in range(3):
			self.ok("batch", "fault", "1", "a", "calc.py", "bad %d" % turn)
			self.ok("batch", "fault", "1", "a", "calc.py", "bad %d" % turn)	# said twice, listed once
			self.assertEqual(len(self.open_faults()), 1)
			self.ok("batch", "repair", "1")
			if turn == 1:
				self.edit("calc.py", "'y'", "'repaired'")
			if turn < 2:
				self.ok("batch", "fixed", "1", *[str(f["id"]) for f in self.open_faults()])
		self.assertEqual(self.state(), "repair")
		self.assertIn("conflict markers", self.ok("batch"))
		self.assertIn("in repair", self.fail_with("batch", "passed", "1"))
		tkit.write(os.path.join(self.joint(), "calc.py"), "def add(a, b):\n\treturn b + a\n\n\ndef name():\n\treturn 'x'\n")
		self.ok("batch", "test", "1")
		self.assertEqual(self.state(), "joined")

	def test_take_out_keeps_the_repairs_of_the_others(self):
		"""Taking a change out keeps the repairs of the others."""
		self.change("b", "calc.py", "return 'x'", "return 'b'")
		self.change("c", "calc.py", "return a + b", "return b + a")
		self.joined()
		for turn in range(3):
			self.ok("batch", "fault", "1", "b", "calc.py", "bad %d" % turn)
			self.ok("batch", "repair", "1")
			if turn == 1:
				self.edit("calc.py", "def add", "# repaired\ndef add")
			if turn < 2:
				self.ok("batch", "fixed", "1", str(turn + 1))
		text = tkit.read(os.path.join(self.joint(), "calc.py"))
		self.assertIn("# repaired", text)
		self.assertIn("return b + a", text)
		self.assertIn("return 'x'", text)

	def test_fault_arguments(self):
		"""Bad arguments of `batch fault` are refused."""
		self.two()
		self.joined()
		self.assertIn("not a change", self.fail_with("batch", "fault", "1", "zz", "calc.py", "x"))
		self.ok("batch", "fault", "1", "a", "calc.py", "one")
		self.ok("batch", "fault", "1", "b", "other.py", "two")
		self.assertIn("faults of batch 1", self.fail_with("batch", "fixed", "1", "9"))
		self.ok("batch", "fixed", "1", "1")
		self.assertEqual(self.state(), "repair")

	def test_task_list_names_the_faulty_change_only(self):
		"""The task list names only the change with the fault."""
		self.ok("t-add", "--title", "one", "text")
		self.ok("t-add", "--title", "two", "text")
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.change("b", "other.py", None, "B = 1\n")
		path = os.path.join(STATE, "batches.json")
		data = json.loads(tkit.read(path))
		for number, change in enumerate(data["batches"]["1"]["changes"], 1):
			change["tasks"] = [number]
		tkit.write(path, json.dumps(data))
		self.joined()
		self.ok("batch", "fault", "1", "a", "calc.py", "wrong")
		lines = self.ok("t-list").splitlines()
		self.assertIn("joint review: repair", next(line for line in lines if "T1" in line))
		self.assertIn("joint review: running", next(line for line in lines if "T2" in line))

	def test_review_has_to_be_recorded(self):
		"""A batch cannot pass before its review is recorded."""
		self.config(review=True)
		self.two()
		self.joined()
		self.ok("batch", "review", "1")
		self.assertIn("no review recorded", self.fail_with("batch", "passed", "1"))
		self.ok("batch", "review", "1", "--done", *["%s=1/1" % c["job"] for c in self.batches()["1"]["changes"]])
		self.ok("batch", "passed", "1")

	def test_fault_during_a_test_run_and_a_second_run(self):
		"""A fault recorded during a test run stays, also over a second run."""
		self.two()
		self.joined()
		said = os.path.join(T, "during")
		script = """import subprocess
def run(*args):
	return subprocess.run([%r, "-I", %r] + list(args), env=%r, cwd=%r, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout
out = run("batch", "test", "1") + run("batch", "fault", "1", "a", "calc.py", "REVIEW FAULT")
open(%r, "w").write(out)
""" % (sys.executable, os.path.join(PROJ, "session-master-kit", "master.py"), ENV, PROJ, said)
		tkit.write(os.path.join(self.joint(), "test_calc.py"), script)
		out = self.ok("batch", "test", "1")	# the test itself runs the two commands while this one holds the batch
		self.assertIn("another batch command is running", tkit.read(said), out)
		self.assertEqual(self.state(), "repair")
		self.assertIn("REVIEW FAULT", [f["text"] for f in self.batches()["1"]["faults"]])

	def test_run_after_a_run_that_stopped_half_way(self):
		"""A test run after an interrupted one works."""
		self.two()
		self.joined()
		path = os.path.join(STATE, "batches.json")
		data = json.loads(tkit.read(path))
		data["batches"]["1"].update(state="started", busy={"pid": 2 ** 22 + 1, "lstart": "Mon Jan  1 00:00:00 2001"}, faults=[])
		tkit.write(path, json.dumps(data))
		self.assertNotIn("does not fit", self.ok("batch", "run", "1"))


if __name__ == "__main__":
	unittest.main()
