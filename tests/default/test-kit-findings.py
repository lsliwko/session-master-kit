#!/usr/bin/env python3
"""`master.py finding add / verdict / list`, the findings of `batch fault`, `fixed` and `drop`, and the upkeep line. Temp folders only.
Usage: python3 -I test-kit-findings.py [KIT_ROOT]"""
import json
import os
import shutil
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch_fixture import BatchCase, ENV, PROJ, STATE, T, run, tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
import subprocess  # noqa: E402
os.environ.clear()	# no ledger or state file named by a variable of the caller, as in the subprocesses
os.environ.update(ENV)
tkit.load_path("kit_master", os.path.join(PROJ, "session-master-kit", "master.py"))	# the kit in this process
from smk.upkeep import batch_run, findings  # noqa: E402
from unittest import mock  # noqa: E402


def ledgers():
	"""The ledger files of the test project."""
	return [os.path.join(root, n) for root, _, names in os.walk(os.path.join(PROJ, "docs")) for n in names if n == "ledger.jsonl"]


def other(*args):
	"""Run master.py as a session that does not hold the master lock: below a process of its own that reads as an agent session, so the result
	is the same when the test itself runs below an agent (there the kit takes the nearest session process, not the variable)."""
	env = dict(ENV, CLAUDE_SESSION_PID=str(os.getppid()))
	argv = [sys.executable, "-I", os.path.join(PROJ, "session-master-kit", "master.py")] + list(args)
	if os.name != "nt":	# an agent session above the test counts first: give this call a nearer session of its own
		shell = os.path.join(T, "claude")
		if not os.path.lexists(shell):
			os.symlink("/bin/bash", shell)
		argv = [shell, "-c", '"$0" "$@"; exit $?'] + argv
	r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=PROJ, timeout=3000)
	return r.returncode, r.stdout.decode("utf-8", "replace")


class Findings(BatchCase):
	"""The findings of reviews."""
	def file(self, text):
		"""Write a findings file."""
		path = os.path.join(T, "found.txt")
		tkit.write(path, text)
		return path

	def two(self):
		"""Add two findings of the review job `gate`."""
		return self.ok("finding", "add", self.file("# found\n\n- | fault | a.py:3 | off by one | at the end\nb-job | missing-test | b.py:1 | no test\n"),
		               "--job", "gate", "--change", "a-job", "--task", "17,18")

	def test_add_verdict_list_and_history(self):
		"""Several findings in one write; a changed verdict is added, the earlier one stays."""
		self.assertIn("recorded 2 finding(s): 1,2", self.two())
		out = self.ok("finding", "list")
		self.assertIn("1 candidate fault | gate a-job | T17 T18 | a.py:3: off by one | at the end\n", out)
		self.assertIn("2 candidate missing-test | gate b-job", out)
		self.assertIn("2 candidate(s): 0 accepted, 0 rejected, 2 without a verdict", out)
		self.ok("finding", "verdict", "1", "accepted", "reproduced")
		self.ok("finding", "verdict", "1", "rejected", "the input cannot occur")
		self.assertIn("on 0 finding(s)", self.ok("finding", "verdict", "1", "rejected", "the input cannot occur"))
		out = self.ok("finding", "list")
		self.assertIn("1 rejected fault", out)
		self.assertIn("| boss, ", out)
		self.assertIn("the input cannot occur", out)
		self.assertIn("2 candidate(s): 0 accepted, 1 rejected, 1 without a verdict", out)
		rows = [json.loads(line) for line in tkit.read(ledgers()[0]).splitlines()]
		self.assertEqual([sorted(r["put"]) for r in rows], [["V:1", "V:2"], ["V:1/1"], ["V:1/2"]])
		self.assertEqual({r["op"] for r in rows}, {"finding"})
		self.assertEqual(rows[1]["put"]["V:1/1"]["reason"], "reproduced")
		self.assertIn("no paused tasks", self.ok("t-list", "--paused"))
		self.assertIn("recorded 2 finding(s): 3,4", self.two())

	def test_filters(self):
		"""The list filters by task and by review job or change."""
		self.two()
		self.ok("finding", "add", self.file("c | fault | c.py | x\n"), "--job", "second")
		self.ok("finding", "verdict", "2", "accepted", "yes")
		self.assertIn("2 candidate(s): 1 accepted", self.ok("finding", "list", "--task", "T17"))
		self.assertIn("1 candidate(s):", self.ok("finding", "list", "--job", "second"))
		self.assertIn("1 candidate(s):", self.ok("finding", "list", "--job", "b-job"))
		self.assertIn("0 candidate(s):", self.ok("finding", "list", "--task", "1"))
		out = self.ok("finding", "list", "--without-verdict", "--job", "gate")
		self.assertIn("\n", out)
		self.assertNotIn("2 accepted", out)
		self.assertIn("1 candidate fault", out)

	def test_refusals(self):
		"""A bad file, an unknown id and a session without the lock are refused and nothing is written."""
		self.assertIn("bad line(s) 2", self.fail_with("finding", "add", self.file("a | fault | p | x\na | bug | p | x\n"), "--job", "gate"))
		self.assertIn("no finding", self.fail_with("finding", "add", self.file("# nothing\n"), "--job", "gate"))
		self.fail_with("finding", "add", self.file("a | fault | p | x\n"))
		self.assertEqual(ledgers(), [])
		self.assertEqual(other("finding", "add", self.file("a | fault | p | x\n"), "--job", "gate")[0], 0)	# a reviewer records
		code, out = other("finding", "verdict", "1", "accepted", "r")
		self.assertNotEqual(code, 0, out)
		self.assertIn("only by the master", out)
		self.assertIn("no finding 9", self.fail_with("finding", "verdict", "1,9", "accepted", "r"))
		self.assertIn("reason", self.fail_with("finding", "verdict", "1", "accepted", " "))
		self.fail_with("finding", "verdict", "1", "maybe", "r")
		self.assertIn("0 accepted", self.ok("finding", "list"))

	def test_a_finding_without_a_task_names_its_project(self):
		"""Only a record with a named project is shown to another person."""
		self.ok("finding", "add", self.file("- | fault | p | x\n"), "--job", "gate")
		with open(ledgers()[0], encoding="utf-8") as stream:
			rows = [json.loads(line)["put"] for line in stream]
		self.assertEqual([put["V:1"].get("project_id") for put in rows if "V:1" in put], ["home"])

	def test_a_kit_source_checkout_takes_no_finding(self):
		"""The ledger inside a checkout of the kit is not written."""
		marker = os.path.join(PROJ, "tests", "test-kit.sh")
		os.makedirs(os.path.dirname(marker), exist_ok=True)
		self.addCleanup(shutil.rmtree, os.path.dirname(marker))
		tkit.write(marker, "")
		out = self.fail_with("finding", "add", self.file("a | fault | p | x\n"), "--job", "gate")
		self.assertIn("source checkout", out)
		self.assertEqual(ledgers(), [])

	def test_task_numbers_are_not_finding_ids_and_several_tasks_filter(self):
		"""A task number typed as a finding id is refused; every task of the filter counts."""
		self.two()
		self.fail_with("finding", "verdict", "T1", "accepted", "r")
		self.assertIn("2 without a verdict", self.ok("finding", "list"))
		self.assertIn("2 candidate(s):", self.ok("finding", "list", "--task", "99,T17"))
		self.ok("finding", "verdict", "V1", "accepted", "r")

	def test_reason_bom_and_inferred_tasks(self):
		"""A new reason is a new event; a file with a byte order mark is read; without --task the job name gives the task."""
		self.two()
		self.ok("finding", "verdict", "1", "accepted", "first")
		self.assertIn("on 1 finding(s)", self.ok("finding", "verdict", "1", "accepted", "second"))
		path = self.file("")
		with open(path, "wb") as f:
			f.write(b"\xef\xbb\xbft7-x | fault | p | x\n")
		self.ok("finding", "add", path, "--job", "gate2")
		self.assertIn("| T7 |", self.ok("finding", "list", "--job", "gate2"))

	def test_batch_fault_once_and_fixed_verdict_first(self):
		"""A run that stopped half way, a repeat and a stale call record one finding."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.joined()
		found = [("a", "fault", "calc.py", "one")]
		stale = batch_run._batch
		with mock.patch.object(batch_run.batch.locking, "_write_state_json", side_effect=OSError("disk")), self.assertRaises(OSError):
			batch_run.fault("1", found)
		before = stale("1", ("joined",))
		batch_run.fault("1", found)
		with mock.patch.object(batch_run, "_batch", return_value=before):
			batch_run.fault("1", found)
		self.assertEqual(len(self.batches()["1"]["faults"]), 1)
		self.assertEqual(sorted(findings.read()), [1])

	def test_batch_fixed_verdict_first_and_no_late_drop(self):
		"""A ledger that refuses leaves the fault open; a repaired fault cannot be dropped."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.joined()
		self.ok("batch", "fault", "1", "a", "calc.py", "one")
		with mock.patch.object(findings, "verdict", side_effect=findings.KitError("busy")), self.assertRaises(findings.KitError):
			batch_run.fixed("1", ["1"])
		self.assertTrue(self.batches()["1"]["faults"][0]["open"])
		self.ok("batch", "fault", "1", "a", "calc.py", "two")	# keeps the batch in repair
		self.ok("batch", "fixed", "1", "1")
		self.assertIn("not an open review fault", self.fail_with("batch", "drop", "1", "1", "late"))
		self.assertIn("1 accepted", self.ok("finding", "list"))

	def test_fixed_keeps_the_verdict_of_a_dropped_fault(self):
		"""`batch fixed` refuses a dropped fault and writes no verdict."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.joined()
		self.ok("batch", "fault", "1", "a", "calc.py", "one")
		self.ok("batch", "fault", "1", "a", "calc.py", "two")
		self.ok("batch", "drop", "1", "2", "not confirmed")
		self.assertIn("2 was dropped", self.fail_with("batch", "fixed", "1", "1", "2"))
		self.assertIn("0 accepted, 1 rejected, 1 without a verdict", self.ok("finding", "list"))
		self.ok("batch", "fixed", "1", "1")

	def test_a_finding_with_a_verdict_is_not_reused(self):
		"""A run that stopped before the batch list, then a verdict, then the fault again: a new finding."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.joined()
		found = [("a", "fault", "calc.py", "one")]
		with mock.patch.object(batch_run.batch.locking, "_write_state_json", side_effect=OSError("disk")), self.assertRaises(OSError):
			batch_run.fault("1", found)
		self.ok("finding", "verdict", "1", "rejected", "not so")
		batch_run.fault("1", found)
		self.assertEqual(sorted(findings.read()), [1, 2])

	def test_an_open_fault_reported_again_after_its_verdict_adds_no_finding(self):
		"""The fault is open, so the same report is not a new candidate, also when its finding has a verdict."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.joined()
		self.ok("batch", "fault", "1", "a", "calc.py", "one")
		self.ok("finding", "verdict", "1", "accepted", "reproduced")
		self.ok("batch", "fault", "1", "a", "calc.py", "one")
		self.assertIn("1 candidate(s):", self.ok("finding", "list"))
		self.assertEqual(len(self.batches()["1"]["faults"]), 1)

	def test_drop_only_review_faults_alone_and_settles(self):
		"""A test fault is not dropped; no drop beside another command; the last drop ends the repair."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.joined()
		self.ok("batch", "fault", "1", "a", "calc.py", "one")
		path = os.path.join(STATE, "batches.json")
		data = json.loads(tkit.read(path))
		record = data["batches"]["1"]
		record["faults"].append(dict(record["faults"][0], id=2, source="test"))
		record["busy"] = {"pid": os.getpid(), "lstart": batch_run.processes.proc_start_time(os.getpid())}
		tkit.write(path, json.dumps(data))
		self.assertIn("another batch command is running", self.fail_with("batch", "drop", "1", "1", "no"))
		del record["busy"]
		tkit.write(path, json.dumps(data))
		self.assertIn("not an open review fault", self.fail_with("batch", "drop", "1", "2", "no"))
		del record["faults"][1]
		tkit.write(path, json.dumps(data))
		self.ok("batch", "drop", "1", "1", "no")
		self.assertEqual(self.state(), "joined")

	def test_verdict_order_closed_agents_and_the_ledger_lock(self):
		"""The eleventh verdict counts over the second; a running review job is open; a write holds the ledger lock."""
		values = {"V:1": {}}
		values.update(("V:1/%d" % n, {"verdict": "accepted" if n == 11 else "rejected"}) for n in (11, 2, 10))
		self.assertEqual(findings._rows(values)[1]["state"], "accepted")
		self.assertFalse(findings._closed("gate", {}, [{"agent": "gate"}]))
		self.assertTrue(findings._closed("gate", {}, [{"agent": "gate", "done": True}]))
		held = []
		places, revisions, store = mock.Mock(), mock.Mock(), mock.Mock()
		places.ledger_path.return_value = os.path.join(T, "lock", "ledger.jsonl")
		revisions.load.return_value.values = {}
		def locked(run):
			held.append(True)
			try:
				return run()
			finally:
				held.pop()
		store._with_ledger_lock.side_effect = locked
		store.ts_now.return_value = "now"
		revisions.publish.side_effect = lambda *a, **k: self.assertTrue(held)
		revisions.load.side_effect = lambda *a, **k: (self.assertTrue(held), mock.DEFAULT)[1]
		with mock.patch.object(findings, "_ledger", return_value=(places, revisions, store)):
			findings.add("gate", [{"tasks": [], "change": "a", "place": "p", "claim": "x"}], "me")
		revisions.publish.assert_called_once()

	def test_batch_faults_are_findings(self):
		"""`batch fault` records findings; fixed accepts, drop rejects with the reason."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.change("b", "other.py", None, "B = 1\n")
		self.joined()
		self.ok("batch", "fault", "1", "a", "calc.py", "one")
		self.ok("batch", "fault", "1", "a", "calc.py", "one")	# the same open fault again: no second record
		self.ok("batch", "fault", "1", "--file", self.file("b | missing-test | other.py | two\nb | missing-test | other.py | two\n"))
		self.assertIn("not a change", self.fail_with("batch", "fault", "1", "--file", self.file("b | fault | p | y\nzz | fault | p | x\n")))
		out = self.ok("finding", "list", "--job", "batch-1")
		self.assertIn("2 candidate(s): 0 accepted, 0 rejected, 2 without a verdict", out)
		self.assertIn("missing-test | batch-1 b", out)
		self.assertIn("not an open review fault", self.fail_with("batch", "drop", "1", "9", "no"))
		self.ok("batch", "fixed", "1", "1")
		self.ok("batch", "drop", "1", "2", "not", "reproduced")
		out = self.ok("finding", "list")
		self.assertIn("1 accepted fault", out)
		self.assertIn("boss", out)
		self.assertIn("repaired in batch 1", out)
		self.assertIn("2 rejected missing-test", out)
		self.assertIn("not reproduced", out)
		self.ok("batch", "fault", "1", "--file", self.file("b | missing-test | other.py | grade=minor | no example\n"))
		self.assertEqual(self.state(), "joined")
		for options, grade in (([], "major"), (["--grade", "critical"], "critical"), (["--grade", "major"], "major")):
			self.ok("batch", "fault", "1", *options, "a", "calc.py", "wrong result")
			minor, blocker = self.open_faults()
			self.assertEqual((minor["grade"], blocker["grade"]), ("minor", grade))
			with self.assertRaisesRegex(findings.KitError, "in repair"):
				batch_run.passed("1")
			if grade == "critical":
				batch_run.repair("1")
				brief = tkit.read(os.path.join(STATE, "batch-1", "faults.md"))
				self.assertIn(grade, brief)
				self.assertNotIn("no example", brief)
			batch_run.fixed("1", [str(blocker["id"])])
		self.ok("batch", "passed", "1")
		self.assertIn("minor", self.ok("batch"))
		self.assertIn("minor", self.ok("finding", "list", "--without-verdict"))

	def test_upkeep_line(self):
		"""A closed review with findings without a verdict is one line of the maintenance output."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.joined()
		self.ok("batch", "fault", "1", "a", "calc.py", "one")
		health = ("maintenance", "--part", "health")
		self.assertNotIn("without a verdict", self.ok(*health))	# the batch is in repair: its review is not over
		self.two()
		self.assertIn("2 finding(s) of closed reviews without a verdict (gate)", self.ok(*health))
		path = os.path.join(STATE, "batches.json")
		data = json.loads(tkit.read(path))
		data["batches"]["1"]["state"] = "passed"
		tkit.write(path, json.dumps(data))
		self.assertIn("3 finding(s) of closed reviews without a verdict (batch-1, gate)", self.ok(*health))
		self.ok("finding", "verdict", "1,2,3", "accepted", "r")
		self.assertNotIn("without a verdict", self.ok(*health))

	def joined(self):
		"""Start and join the waiting batch."""
		self.ok("batch", "start", "--now")
		return self.ok("batch", "run", "1")


if __name__ == "__main__":
	unittest.main()
