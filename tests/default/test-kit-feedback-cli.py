#!/usr/bin/env python3
"""feedback-ledger.py command line: scan, baseline, waive-before, verify (command template, per-target, FAIL lines, exit codes),
installed (+ --superseded), assign, waive/ack, open [--all], report, usage errors, corrupt ledger, target_file_field, stop-hook.
Usage: python3 -I test-kit-feedback-cli.py [KIT_ROOT]"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitfbcli-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
KIT = os.path.join(PROJ, "session-master-kit")
FD = os.path.join(PROJ, ".claude", "feedback")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, SESSION_MASTER_DIR=os.path.join(TMP, "state"), PYTHONIOENCODING="utf-8")
CHECK = os.path.join(TMP, "check.py")
with open(CHECK, "w") as f:
	f.write("import sys\nt = sys.argv[1]\nfor p in sys.argv[2:]:\n\tif 'bad' in p:\n\t\tprint('FAIL ' + p)\nsys.exit(1 if any('bad' in p for p in sys.argv[2:]) else 0)\n")
CFG = {"feedback_ledger": {"target_file_field": "path", "verify": {"alpha": '"%s" "%s" {target} {files}' % (sys.executable, CHECK),
       "beta": "exit 3", "gamma": '"%s" -c pass {file}' % sys.executable}, "verify_timeout": 30}}


def item(name, **kw):
	"""Write the feedback item file NAME.json with the given fields."""
	os.makedirs(FD, exist_ok=True)
	d = {"target": name.rsplit("-", 1)[0], "saved": "2026-01-01 10:00"}
	d.update(kw)
	with open(os.path.join(FD, name + ".json"), "w") as f:
		json.dump(d, f)


def fl(*args, stdin=""):
	"""Run feedback-ledger.py ARGS; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("feedback-ledger", folder=KIT)] + list(args), input=stdin.encode(),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, cwd=PROJ, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def ledger():
	"""The ledger file content."""
	with open(os.path.join(FD, "ledger.json")) as f:
		return json.load(f)


class FeedbackCli(unittest.TestCase):
	"""Walk one ledger through its commands (tests are numbered to run in order)."""

	@classmethod
	def setUpClass(cls):
		"""Install the configuration."""
		with open(os.path.join(KIT, "session-master.json"), "w") as f:
			json.dump(CFG, f)

	@classmethod
	def tearDownClass(cls):
		"""Remove the temp project."""
		shutil.rmtree(TMP, ignore_errors=True)

	def test_1_scan_and_open(self):
		"""Items become OPEN / QUESTION / EMPTY; non-dict and broken files are ignored; open --all lists everything."""
		item("alpha-1", issues=["a"], path="alpha.txt")
		item("alpha-2bad", issues=["b"])
		item("beta-1", issues=["c"])
		item("gamma-1", issues=["d"])
		item("delta-1", questions=["q?"])
		item("eps-1")
		with open(os.path.join(FD, "list.json"), "w") as f:
			f.write("[1]")
		with open(os.path.join(FD, "broken.json"), "w") as f:
			f.write("{")
		rc, o, _ = fl("scan")
		self.assertEqual(rc, 0)
		self.assertIn("NEW OPEN alpha-1.json", o)
		self.assertIn("NEW QUESTION delta-1.json", o)
		self.assertIn("NEW EMPTY eps-1.json", o)
		led = ledger()
		self.assertEqual(led["alpha-1.json"]["file"], "alpha.txt")
		rc, o, _ = fl("open")
		self.assertEqual(rc, 1)
		self.assertNotIn("eps-1", o)
		self.assertIn("eps-1", fl("open", "--all")[1])
		rc, o, _ = fl("report")
		self.assertIn("FEEDBACK alpha: 2 item(s) OPEN; job NO JOB", o)

	def test_2_verify(self):
		"""Per-target verify: FAIL lines mark single items, exit code fails the target, missing template, unknown target."""
		rc, o, _ = fl("verify", "alpha")
		self.assertEqual(rc, 1)
		self.assertIn("PASS   alpha-1.json ok", o)
		self.assertIn("FAIL   alpha-2bad.json fail", o)
		rc, o, _ = fl("verify", "beta")
		self.assertEqual(rc, 1)
		self.assertIn("exit 3", o)
		rc, o, _ = fl("verify", "gamma")
		self.assertEqual(rc, 0)
		rc, o, _ = fl("verify", "delta")
		self.assertIn("no items to verify", o)
		item("zeta-1", issues=["z"])
		rc, o, _ = fl("verify", "zeta")
		self.assertEqual(rc, 1)
		self.assertIn("no verify command configured", o)
		rc, o, _ = fl("verify", "--open")
		self.assertEqual(rc, 1)

	def test_2_verify_reads_the_first_name_of_a_line(self):
		"""Any white space stands behind FAIL; an item which a line only mentions has not failed, and a line of an unknown one fails all."""
		tool = tkit.load_path("feedback_ledger_lines", tkit.kit_path("feedback-ledger", folder=KIT))
		names = ["a b.json", "b.json", "c.json"]
		for line, failed in (("FAIL\tb.json", "b.json"), ("  FAIL  \t c.json: broken", "c.json"), ("FAIL /some dir/a b.json: details", "a b.json"),
		                     ("FAIL b.json differs from c.json", "b.json"), ("FAIL x.json compared to c.json", None), ("FAIL x.json", None),
		                     ("FAIL c.json/b.json error", "b.json"), ("FAIL /in,x.json,old/c.json error", "c.json"),
		                     ("FAIL " + os.path.join(tool.FDIR, "a b.json") + " after c.json", "a b.json"), ("FAIL " + " " * 200000 + "b.json", "b.json"),
		                     ("FAIL" + " " * 200000 + "x", None), ("FAILED b.json", None), ("FAIL", None)):
			with self.subTest(line=line):
				self.assertEqual(tool._failed_files(line, names), {failed} - {None})
		for folder in ("p.json dir", "p.json,old", "p.json: x"):
			with mock.patch.object(tool, "FDIR", os.path.join(TMP, folder)):
				self.assertEqual(tool._failed_files("FAIL %s after b.json" % os.path.join(TMP, folder, "c.json"), names), {"c.json"}, folder)

	def test_3_installed_assign_waive_ack(self):
		"""installed (with --superseded), assign by target and by file, waive, ack, baseline, waive-before."""
		rc, o, _ = fl("installed", "alpha", "job-a", "--superseded=alpha-2bad")
		self.assertIn("alpha items updated", o)
		led = ledger()
		self.assertEqual((led["alpha-1.json"]["status"], led["alpha-2bad.json"]["status"]), ("PASS", "WAIVED"))
		self.assertIn("beta-1.json", fl("assign", "beta", "job-b")[1])
		self.assertIn("gamma-1.json", fl("assign", "gamma-1", "job-g")[1])
		self.assertIn("WAIVED", fl("waive", "gamma-1", "not needed")[1])
		self.assertIn("PASS", fl("ack", "delta-1.json", "answered")[1])
		rc, o, e = fl("waive", "nosuch-item", "x")
		self.assertNotEqual(rc, 0)
		self.assertIn("no such item", e)
		item("old-1", issues=["o"], saved="2020-01-01 00:00")
		item("old-2", issues=["o"], saved="2020-01-01 00:00")
		item("new-1", issues=["o"], saved="2099-01-01 00:00")
		fl("scan")
		self.assertIn("2 item(s) -> LEGACY", fl("baseline", "2020-06-01 00:00")[1])
		self.assertIn("waived", fl("waive-before", "2030-01-01 00:00", "stale")[1])

	def test_4_usage_and_hook(self):
		"""Usage errors exit 2; help; stop-hook blocks once per new item then summarises; corrupt ledger is set aside."""
		self.assertEqual(fl("baseline")[0], 2)
		self.assertEqual(fl("assign", "x")[0], 2)
		self.assertEqual(fl("nonsense")[0], 2)
		self.assertEqual(fl()[0], 0)
		item("hook-1", issues=["h"])
		rc, o, _ = fl("stop-hook", stdin="{}")
		self.assertEqual(json.loads(o)["decision"], "block")
		rc, o, _ = fl("stop-hook", stdin="not json")
		self.assertIn("FEEDBACK not yet respected", json.loads(o)["systemMessage"])
		with open(os.path.join(FD, "ledger.json"), "w") as f:
			f.write("{corrupt")
		rc, o, e = fl("scan")
		self.assertEqual(rc, 0)
		self.assertIn("corrupt", e)
		self.assertTrue([n for n in os.listdir(FD) if n.startswith("ledger.json.corrupt-")])
		fl("waive-before", "2999-01-01 00:00", "all")
		rc, o, _ = fl("report")
		self.assertEqual(rc, 0)
		self.assertIn("all feedback items resolved", o)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])
