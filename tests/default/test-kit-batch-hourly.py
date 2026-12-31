#!/usr/bin/env python3
"""Joint reviews at fixed times: batch.review_every_minutes, early starts, pre-release changes, joined CHANGELOG lines, stacked
patches in `batch check`, names in `batch fit` and finished coding jobs that go on the list by themselves. Temp folders only.
Usage: python3 -I test-kit-batch-hourly.py [KIT_ROOT]"""
import json
import os
import subprocess
import sys
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import batch_fixture as fx  # noqa: E402  (shared fixture; reads KIT_ROOT)
import kit as tkit  # noqa: E402
sys.path.pop(0)

LOG = "# Changelog\n\n## 1.0.0\n\n- first\n"


def future(hour, minute):
	"""Local time HOUR:MINUTE of a day far ahead: (seconds, date)."""
	stamp = time.mktime((2095, 6, 10, hour, minute, 0, 0, 0, -1))
	return stamp, "2095-06-10"


class Hourly(fx.BatchCase):
	"""The start time of a waiting batch with joint reviews on."""
	def patch(self, name, text="+x\n", rel="x_%s.py"):
		"""Write a patch that adds a new file and return its path."""
		path = os.path.join(fx.T, name + ".patch")
		lines = text.count("\n")
		tkit.write(path, "--- /dev/null\n+++ b/%s\n@@ -0,0 +1,%d @@\n%s" % (rel % name, lines, text))
		return path

	def add(self, name, *more, **kw):
		"""Add the change NAME to the batch and return the output."""
		return self.ok("batch", "add", name, "--patch", self.patch(name, **kw), *more)

	def at(self, stamp):
		"""Set the time every listed change was added to STAMP."""
		path = os.path.join(fx.STATE, "batches.json")
		data = json.loads(tkit.read(path))
		for batch in data["batches"].values():
			for change in batch["changes"]:
				change["added"] = stamp
		tkit.write(path, json.dumps(data))

	def test_start_at_the_next_boundary(self):
		"""The batch starts at the next multiple of the setting since midnight; 0 is at once; a wrong value is told and 60 used."""
		stamp, day = future(10, 10)
		self.config(review=True, review_every_minutes=0)
		self.assertIn("batch 1 started", self.add("z"))
		self.config(review=True)
		self.add("a")
		self.at(stamp)
		for value, clock in ((None, "11:00"), (30, "10:30"), (60, "11:00"), (120, "12:00"), (7, "11:00"), ("often", "11:00")):
			self.config(review=True, **({} if value is None else {"review_every_minutes": value}))
			out = self.ok("batch")
			self.assertIn("starts %s %s" % (day, clock), out, value)
			self.assertEqual("batch.review_every_minutes" in out, value in (7, "often"), out)
		self.at(future(11, 0)[0])
		self.config(review=True)
		self.assertIn("starts %s 11:00" % day, self.ok("batch"))

	def test_four_changes_and_size_start_early(self):
		"""The fourth change, or the change that reaches the size limit, starts the batch before the hour."""
		self.config(review=True, review_every_minutes=1440)
		for n in range(3):
			self.assertNotIn("started", self.add("c%d" % n))
		self.assertIn("batch 1 started", self.add("c3"))
		self.assertNotIn("started", self.add("small"))
		self.assertIn("batch 2 started", self.add("big", text="+%s\n" % ("y" * 320000)))

	def test_urgent_and_release(self):
		"""Urgent and pre-release changes start at once; several pre-release changes make one batch and need no reason."""
		self.config(review=True, review_every_minutes=1440)
		self.assertIn("batch 1 started", self.add("u", "--urgent"))
		for name in ("r1", "r2"):
			self.patch(name)
		tkit.write(os.path.join(fx.STATE, "copies.json"), "{}")
		out = self.ok("batch", "add", "r1", "--patch", self.patch("r1"), "--release", "2.3.4")
		self.assertIn("batch 2 started", out)
		self.assertIn("pre-release 2.3.4", self.ok("batch"))
		self.assertNotEqual(fx.run("batch", "add", "r2", "--patch", self.patch("r2"), "--release", "soon")[0], 0)

	def in_kit(self, code, **env):
		"""Run CODE with the kit of the test project loaded and return the ended process."""
		return subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r); import master\nfrom smk.upkeep import batch\n%s"
		                       % (os.path.join(fx.PROJ, "session-master-kit"), code)], cwd=fx.PROJ, env=dict(fx.ENV, **env), capture_output=True, text=True, timeout=600)

	def test_several_release_changes_are_one_batch(self):
		"""`batch add JOB JOB --release X.Y.Z` lists all of them in one write, or none: a listener cannot start a part of them."""
		self.config(review=True, review_every_minutes=1440)
		for name in ("r1", "r2"):
			folder = os.path.join(fx.T, "source-" + name)
			tkit.write(os.path.join(folder, "a.txt"), "x\n")
			self.ok("copy", name, "--source", folder)
			copy = json.loads(tkit.read(os.path.join(fx.STATE, "copies.json")))[name]["path"]
			tkit.write(os.path.join(copy, name + ".txt"), "new\n")
		self.assertIn("r3 has no registered copy", self.fail_with("batch", "add", "r1", "r3", "--release", "2.3.4"))
		self.assertIn("no batch", self.ok("batch"))
		# a listener looks at the list after each write of it
		r = self.in_kit("seen, update = [], batch._update\nbatch._on_add = lambda key, number, job: None\n"
		                "def look(change):\n\tresult = update(change)\n\tif change.__name__ == 'put':\n\t\tseen.append(batch.pending())\n\treturn result\n"
		                "batch._update = look\nbatch._add_command(['r1', 'r2', '--release', '2.3.4'])\nprint(seen)")
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertIn("[[1]]", r.stdout)
		self.assertEqual([[c["job"] for c in b["changes"]] for b in self.batches().values()], [["r1", "r2"]])

	def test_the_boundary_follows_the_clock_on_the_wall(self):
		"""On the days on which the clocks change a batch still starts at a multiple of the setting since local midnight."""
		if not hasattr(time, "tzset"):
			self.skipTest("the time zone of a process cannot be chosen here")
		r = self.in_kit("print([batch._boundary(s, m) - s for s, m in ((1774744200, 1440), (1774744200, 60), (1792890600, 30), (1792848600, 1440), (1792848600.5, 60))])",
		                TZ="GMT0BST,M3.5.0/1,M10.5.0")
		# 29 March 00:30 GMT: midnight is 22.5 h away; 25 October 01:10 GMT, the second one: 20 minutes; 24 October 14:30 BST: 9.5 h, half an hour
		self.assertEqual(json.loads(r.stdout), [81000, 1800, 1200, 34200, 1799.5], r.stderr)

	def test_review_off_keeps_the_quiet_time(self):
		"""Without joint reviews the quiet time decides as before."""
		self.add("a")
		self.assertIn("10 minutes without a new change", self.ok("batch"))

	def job(self, name, *lines):
		"""A patch that adds LINES under a new CHANGELOG heading 1.1.0."""
		path = os.path.join(fx.T, name + ".patch")
		added = ["## 1.1.0", ""] + list(lines) + [""]
		tkit.write(path, "--- a/CHANGELOG.md\n+++ b/CHANGELOG.md\n@@ -1,3 +1,%d @@\n # Changelog\n \n%s ## 1.0.0\n"
		           % (3 + len(added), "".join("+%s\n" % x for x in added)))
		return path

	def test_changelog_lines_join(self):
		"""Two patches that add CHANGELOG lines under the same heading join, the heading once."""
		tkit.write(os.path.join(fx.PROJ, "CHANGELOG.md"), LOG)
		self.addCleanup(os.remove, os.path.join(fx.PROJ, "CHANGELOG.md"))
		a, b = self.job("one", "- one"), self.job("two", "- two")
		out = self.ok("batch", "fit", a, b)
		self.assertNotIn("conflict", out)
		self.ok("batch", "add", "one", "--patch", a)
		self.ok("batch", "add", "two", "--patch", b)
		self.ok("batch", "start", "--now")
		out = self.ok("batch", "run", "1")
		self.assertIn("0 fault(s)", out)
		with open(os.path.join(out.split("joined in ")[1].split(":")[0] if os.name != "nt" else out.split("joined in ")[1].rsplit(":", 1)[0], "CHANGELOG.md")) as f:
			self.assertEqual(f.read(), "# Changelog\n\n## 1.1.0\n\n- one\n- two\n\n## 1.0.0\n\n- first\n")

	def diff(self, name, rel, before, after):
		"""A patch from the text BEFORE to AFTER of the file REL."""
		import difflib
		path = os.path.join(fx.T, name + ".patch")
		old = "a/" + rel if before else "/dev/null"
		tkit.write(path, "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), old, "b/" + rel)))
		return path

	def test_stacked_patch_in_batch_check(self):
		"""`batch check` of a patch made on top of an earlier one of the batch checks it after that one."""
		calc = tkit.read(os.path.join(fx.PROJ, "calc.py"))
		one = calc + "\n\ndef sub(a, b):\n\treturn a - b\n"
		two = one.replace("return a - b", "return a - b if a > b else 0")
		self.ok("batch", "add", "one", "--patch", self.diff("one", "calc.py", calc, one))
		self.ok("batch", "add", "two", "--patch", self.diff("two", "calc.py", one, two))
		code, out = fx.run("batch", "check", "two")
		self.assertEqual(code, 0, out)
		self.assertRegex(out, r"batch check two: [1-9]\d* break\(s\) tried")

	def test_fit_names_used_in_other_files(self):
		"""A removed name that is only an equal word of another file, or defined again, gives no warning; a real use does."""
		for name, text in (("lib.py", "def add_row(a):\n\treturn a\n"), ("table.py", "x = 1\n"), ("user.py", "import lib\n")):
			tkit.write(os.path.join(fx.PROJ, name), text)
			self.addCleanup(os.remove, os.path.join(fx.PROJ, name))
		rename = self.diff("rename", "lib.py", "def add_row(a):\n\treturn a\n", "def new_row(a):\n\treturn a\n")
		other = self.diff("other", "table.py", "x = 1\n", "x = add_row\n")
		own = self.diff("own", "table.py", "x = 1\n", "def add_row(b):\n\treturn b\n\n\nx = add_row(1)\n")
		use = self.diff("use", "user.py", "import lib\n", "import lib\nlib.add_row(1)\n")
		self.assertNotIn("warning", self.ok("batch", "fit", rename, other))
		self.assertNotIn("warning", self.ok("batch", "fit", rename, own))
		self.assertIn("warning", self.ok("batch", "fit", rename, use))

	def ended(self, job, status="SUCCESS", kind="code", text="STATUS: DONE\n", project="home", refused=""):
		"""Run what the kit does when the agent JOB ends; REFUSED: what its error says."""
		path = os.path.join(fx.T, job + ".md")
		tkit.write(path, text)
		r = self.in_kit("batch.job_ended(dict(job=%r, status=%r, exit=0, kind=%r, project_id=%r, tasks=[4]), %r)" % (job, status, kind, project, path))
		self.assertEqual(r.returncode, 1 if refused else 0, r.stdout + r.stderr)
		self.assertIn(refused, r.stderr)
		record = os.path.join(fx.STATE, "batches.json")
		batches = json.loads(tkit.read(record))["batches"] if os.path.exists(record) else {}
		return [c["job"] for b in batches.values() for c in b["changes"]]

	def test_finished_coding_jobs_go_on_the_list(self):
		"""A coding job that ends well with a patch of `job-patch make` is listed once; others are not."""
		for job in ("done", "review", "failed", "handoff", "nothing"):
			if job != "nothing":
				self.ok("job-patch", "base", job, fx.PROJ)
				work = os.path.join(fx.PROJ, ".smk", "agents", job)
				tkit.write(os.path.join(work, "tree", job + ".py"), "x = 1\n")
				self.ok("job-patch", "make", job)
		self.assertEqual(self.ended("done"), [])	# joint reviews off
		self.config(review=True, review_every_minutes=1440)
		self.assertEqual(self.ended("review", kind="review"), [])
		self.assertEqual(self.ended("failed", status="FAILED"), [])
		self.assertEqual(self.ended("handoff", text="STATUS: HANDOFF\n"), [])
		self.assertEqual(self.ended("nothing"), [])
		self.assertEqual(self.ended("done"), ["done"])
		self.ok("batch", "start", "--now")
		self.assertEqual(self.ended("done"), ["done"])	# the same patch is on a started batch
		record = os.path.join(fx.STATE, "batches.json")
		tkit.write(record, tkit.read(record).replace('"project": "home"', '"project": "elsewhere"'))
		self.assertEqual(self.ended("done"), ["done", "done"])	# that batch was one of another project

	def handover(self, job, text):
		"""The patch file of JOB after `job-patch make`, which adds a file with TEXT."""
		work = os.path.join(fx.PROJ, ".smk", "agents", job)
		if not os.path.isdir(work):
			self.ok("job-patch", "base", job, fx.PROJ)
		tkit.write(os.path.join(work, "tree", job + ".py"), text)
		self.ok("job-patch", "make", job)
		return os.path.join(work, job + ".patch")

	def test_only_the_checked_patch_goes_on_the_list(self):
		"""A patch edited after `job-patch make` is not listed, and one edited while it waits does not join."""
		self.config(review=True, review_every_minutes=1440)
		patch = self.handover("one", "x = 2\n")
		made = tkit.read(patch)
		tkit.write(patch, made.replace("+x = 2", "+x = 3"))
		self.assertEqual(self.ended("one", refused="job-patch make one"), [])
		tkit.write(patch, made)
		self.assertEqual(self.ended("one"), ["one"])
		tkit.write(patch, made.replace("+x = 2", "+x = 3"))
		self.ok("batch", "start", "--now")
		self.assertIn("changed after it was put on the list", self.ok("batch", "run", "1"))
		self.assertFalse(os.path.exists(os.path.join(self.joint(), "one.py")))
		self.assertEqual([f["source"] for f in self.open_faults()], ["merge"])

	def test_the_bytes_that_were_checked_are_the_ones_applied(self):
		"""A patch replaced right after its checksum was taken does not get into the joint copy."""
		patch, target = os.path.join(fx.T, "swap.patch"), os.path.join(fx.T, "swap")
		tkit.write(patch, "--- /dev/null\n+++ b/s.py\n@@ -0,0 +1 @@\n+x = 2\n")
		os.makedirs(target, exist_ok=True)
		r = self.in_kit("import hashlib\nfrom pathlib import Path\nfrom smk.upkeep import batch_run\npath, real = Path(%r), hashlib.sha256\n"
		                "digest = real(path.read_bytes()).hexdigest()\n"
		                "def then_replaced(data=b''):\n"
		                "\tfound = real(data)\n"
		                "\tif b'x = 2' in data:\n\t\tpath.write_bytes(data.replace(b'x = 2', b'x = 3'))\n"
		                "\treturn found\n"
		                "hashlib.sha256 = then_replaced\n"
		                "print(batch_run.apply(%r, dict(job='swap', patch=str(path), checked=True, digest=digest)))" % (patch, target))
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertIn("[]", r.stdout)
		self.assertEqual(tkit.read(os.path.join(target, "s.py")), "x = 2\n")
		self.assertIn("x = 3", tkit.read(patch))

	def test_what_was_given_by_hand_stays_when_the_job_ends_again(self):
		"""The test command and the tasks of a waiting change survive the change the kit adds by itself."""
		self.config(review=True, review_every_minutes=1440)
		self.ok("batch", "add", "one", "--patch", self.handover("one", "x = 2\n"), "--test", self.test, "--task", "7")
		self.handover("one", "x = 4\n")
		self.assertEqual(self.ended("one"), ["one"])
		change = self.batches()["1"]["changes"][0]
		self.assertEqual((change["test"], change["tasks"]), (self.test, [4, 7]))


	def test_daily_check_shows_the_joint_share(self):
		"""Single and joint reviews per week without follow-ups; a joint review made by hand counts as use of the batch review."""
		now = time.time()
		rows = [{"kind": "review", "ended": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - age * 86400)), "tasks": [n], **more}
		        for n, (age, more) in enumerate(((1, {}), (1, {"changes": 3}), (1, {"follow_up": True}), (2, {}), (2, {}), (9, {"changes": 1})))]
		tkit.write(os.path.join(fx.STATE, "agent-runs.jsonl"), "".join(json.dumps(r) + "\n" for r in rows))
		out = self.ok("daily-check")
		self.assertIn("reviews, last 7 days: 3 individual, 1 joint (3 changes), joint share 25 %", out)
		self.assertIn("reviews, the 7 days before: 1 individual, 0 joint (0 changes), joint share 0 %", out)
		self.assertNotIn("never used", out)

if __name__ == "__main__":
	unittest.main()
