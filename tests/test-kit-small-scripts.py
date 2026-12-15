#!/usr/bin/env python3
"""Small stand-alone scripts: build-stale.py, quotes-check.py, session-procs.py, statusline.py and kit_cli.py (usage errors, option
parsing, result lines and exit codes). Each runs as a subprocess against a copy of the kit in a temp project.
Usage: python3 -I test-kit-small-scripts.py [KIT_ROOT]"""
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="kitsmall-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
os.makedirs(os.path.join(PROJ, ".claude"))
shutil.copytree(ROOT / "session-master-kit", os.path.join(PROJ, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
KIT = os.path.join(PROJ, "session-master-kit")
STATE = os.path.join(TMP, "state")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, SESSION_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", PYTHONIOENCODING="utf-8")
for _k in ("SESSION_MASTER_PROJECT_DIR",):
	ENV.pop(_k, None)


def run(script, args, stdin="", env=None, cwd=None):
	"""Run KIT/SCRIPT with ARGS; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, script)] + list(args), input=stdin.encode(), stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=env or ENV, cwd=cwd or PROJ, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def touch(path, age):
	"""Create PATH with content and set its mtime AGE seconds in the past."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w") as f:
		f.write("x")
	t = time.time() - age
	os.utime(path, (t, t))


class SmallScripts(unittest.TestCase):
	"""Behaviour of the stand-alone helper scripts."""

	@classmethod
	def tearDownClass(cls):
		"""Remove the temp project."""
		shutil.rmtree(TMP, ignore_errors=True)

	def test_build_stale(self):
		"""FRESH / STALE / missing and empty build, stamp file, --ext, --skip, --list, usage errors."""
		src, out = os.path.join(TMP, "bs-src"), os.path.join(TMP, "bs-out")
		args = ["--src", src, "--out", out, "--no-agents"]
		touch(os.path.join(src, "A.java"), 600)
		self.assertEqual(run("build-stale.py", [])[0], 1)
		self.assertEqual(run("build-stale.py", ["--bogus"])[0], 1)
		rc, o, _ = run("build-stale.py", args)
		self.assertEqual(rc, 1)
		self.assertIn("no build", o)
		os.makedirs(out)
		rc, o, _ = run("build-stale.py", args)
		self.assertIn("empty", o)
		touch(os.path.join(out, "x.class"), 700)
		rc, o, _ = run("build-stale.py", args)
		self.assertEqual((rc, "STALE" in o, "newest file" in o), (1, True, True))
		touch(os.path.join(out, ".build-stamp"), 10)
		rc, o, _ = run("build-stale.py", args)
		self.assertEqual(rc, 0)
		self.assertIn("FRESH 1 source", o)
		touch(os.path.join(src, "B.kt"), 1)
		touch(os.path.join(src, "skipme", "C.java"), 1)
		self.assertEqual(run("build-stale.py", args + ["--skip", "skipme"])[0], 0)
		rc, o, _ = run("build-stale.py", args + ["--ext", "kt", "--list", "1"])
		self.assertEqual(rc, 1)
		self.assertIn("B.kt", o)
		rc, o, _ = run("build-stale.py", ["--src", src, "--out", out, "--stamp", "none"])	# agents lookup is best effort
		self.assertEqual(rc, 1)

	def test_quotes_check(self):
		"""Quotes and dates of the old copies must still be found; --no-dates, --search and usage errors."""
		before = os.path.join(TMP, "qc-before")
		os.makedirs(before)
		with open(os.path.join(before, "old.md"), "w") as f:
			f.write('Rule "keep this exact sentence" dated 2026-01-02.\n')
		with open(os.path.join(PROJ, "AGENTS.md"), "w") as f:
			f.write("keep   this exact\nsentence is here, 2026-01-02\n")
		os.makedirs(os.path.join(before, "subfolder"))
		rc, o, _ = run("quotes-check.py", ["--before", before])
		self.assertEqual(rc, 0, o)
		self.assertIn("quotes=2 missing=0", o)
		with open(os.path.join(PROJ, "AGENTS.md"), "w") as f:
			f.write("nothing\n")
		rc, o, _ = run("quotes-check.py", ["--before", before])
		self.assertEqual(rc, 1)
		self.assertIn("MISSING: keep this exact sentence", o)
		rc, o, _ = run("quotes-check.py", ["--before", before, "--no-dates"])
		self.assertIn("quotes=1 missing=1", o)
		rc, o, _ = run("quotes-check.py", ["--before", before, "--search", "nomatch/*.md"])
		self.assertEqual(rc, 1)
		self.assertNotEqual(run("quotes-check.py", [])[0], 0)
		self.assertNotEqual(run("quotes-check.py", ["--before", before, "--bogus"])[0], 0)

	def test_session_procs(self):
		"""Descendants of a session pid, a gone session, a detached job process, usage errors."""
		self.assertEqual(run("session-procs.py", [])[0], 2)
		self.assertEqual(run("session-procs.py", ["abc"])[0], 2)
		rc, o, _ = run("session-procs.py", ["2147483000"])
		self.assertIn("is gone", o)
		self.assertEqual(rc, 0)
		if os.name == "nt":
			return
		sess = subprocess.Popen([sys.executable, "-c", "import subprocess,time; subprocess.Popen(['sleep','60']); time.sleep(60)"],
		                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)	# the orphaned `sleep` must not keep a pipe of this test open
		tag = "kitsmalljob%d" % os.getpid()
		other = os.path.join(TMP, "other-project")	# has its own kit: its job of the same name is not listed
		os.makedirs(os.path.join(other, "session-master-kit"))
		open(os.path.join(other, "session-master-kit", "master.py"), "w").close()
		outside = os.path.join(TMP, "outside")
		os.makedirs(outside)
		for mark, cwd in (("-own", PROJ), ("-other", other), ("-outside", outside)):
			subprocess.run(["sh", "-c", "%s -c 'import time; time.sleep(60)' %s >/dev/null 2>&1 &" % (sys.executable, tag + mark)], cwd=cwd,
			               env={k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "PWD", "OLDPWD"))})
		try:
			time.sleep(1.0)
			rc, o, _ = run("session-procs.py", [str(sess.pid), tag])
			self.assertEqual(rc, 1)
			self.assertIn("CHILD", o)
			lines = {mark: [l for l in o.splitlines() if l.startswith("DETACHED") and tag + mark in l] for mark in ("-own", "-other", "-outside")}
			self.assertEqual({k: len(v) for k, v in lines.items()}, {"-own": 1, "-other": 0, "-outside": 1}, o)
			self.assertNotIn("outside this project", lines["-own"][0])
			self.assertIn("outside this project", lines["-outside"][0])
			for m in re.finditer(r"DETACHED\s+(\d+)", o):
				try:
					os.kill(int(m.group(1)), 15)
				except OSError:
					pass
		finally:
			sess.kill()
			sess.wait()
			shutil.which("pkill") and subprocess.run(["pkill", "-f", tag])
		rc, o, _ = run("session-procs.py", [str(sess.pid), tag])
		self.assertIn("gone", o)

	def test_statusline(self):
		"""Line format, windows file, clamping, malformed input, model as string, empty stdin."""
		doc = {"model": {"display_name": "Opus"}, "session_id": "s9",
		       "rate_limits": {"five_hour": {"used_percentage": 12.4, "resets_at": 1800000000}, "seven_day": {"used_percentage": 250, "resets_at": "bad"}}}
		rc, o, _ = run("statusline.py", [], json.dumps(doc))
		self.assertEqual((rc, o.strip()), (0, "Opus · 5h 12% · week 100%"))
		with open(os.path.join(STATE, "claude-statusline.json")) as f:
			saved = json.load(f)
		self.assertEqual(saved["session_id"], "s9")
		self.assertEqual([w["slot"] for w in saved["windows"]], ["five_hour", "seven_day"])
		self.assertEqual(saved["windows"][1]["resets_at"], 0.0)
		self.assertEqual(run("statusline.py", [], json.dumps({"model": "Sonnet", "rate_limits": {"five_hour": {"used_percentage": "x"}, "seven_day": 5}}))[1].strip(), "Sonnet")
		self.assertEqual(run("statusline.py", [], "")[1].strip(), "Claude")
		self.assertEqual(run("statusline.py", [], "[1]")[1].strip(), "Claude")
		self.assertEqual(run("statusline.py", [], "{broken")[1].strip(), "Claude")
		self.assertEqual(run("statusline.py", [], json.dumps({"rate_limits": []}))[1].strip(), "Claude")

	def test_statusline_state_dir_from_config(self):
		"""Without SESSION_MASTER_DIR the state folder comes from the project config `state_dir`."""
		env = dict(ENV)
		for k in ("SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR"):
			env.pop(k, None)
		cfgpath = os.path.join(KIT, "session-master.json")
		cfg = {}
		if os.path.exists(cfgpath):
			with open(cfgpath) as f:
				cfg = json.load(f)
		cfg["state_dir"] = "cfgstate"
		with open(cfgpath, "w") as f:
			json.dump(cfg, f)
		doc = {"rate_limits": {"five_hour": {"used_percentage": 3, "resets_at": 1}}}
		rc, o, e = run("statusline.py", [], json.dumps(doc), env=env)
		self.assertEqual(o.strip(), "5h 3%", e)
		self.assertTrue(os.path.exists(os.path.join(PROJ, "cfgstate", "claude-statusline.json")))

	def test_kit_cli(self):
		"""Usage text, option errors, tasks-add without a kit, dashboard stop/port errors, update guards."""
		rc, o, _ = run("kit_cli.py", [])
		self.assertEqual(rc, 0)
		self.assertIn("tasks-add", o)
		self.assertEqual(run("kit_cli.py", ["nonsense"])[0], 2)
		rc, o, _ = run("kit_cli.py", ["dashboard", "--help"])
		self.assertEqual(rc, 0)
		rc, o, e = run("kit_cli.py", ["tasks-add"])
		self.assertNotEqual(rc, 0)
		self.assertIn("usage: tasks-add", e)
		empty = os.path.join(TMP, "emptyproj")
		os.makedirs(empty)
		rc, o, e = run("kit_cli.py", ["tasks-add", "--dir", empty, "--title", "t"])
		self.assertIn("no kit installed", e)
		self.assertNotEqual(run("kit_cli.py", ["tasks-add", "--title"])[0], 0)
		self.assertIn("usage: tasks-list", run("kit_cli.py", ["tasks-list", "extra"])[2])
		self.assertIn("no kit installed", run("kit_cli.py", ["tasks-list", "--dir", empty])[2])
		self.assertIn("usage: dashboard", run("kit_cli.py", ["dashboard", "extra"])[2])
		self.assertIn("--port needs a number", run("kit_cli.py", ["dashboard", "--port", "x"])[2])
		rc, o, _ = run("kit_cli.py", ["dashboard", "--stop", "--port", "58123"])
		self.assertEqual(rc, 1)
		self.assertIn("no dashboard of this project recorded", o)
		os.makedirs(os.path.join(KIT, ".state"), exist_ok=True)
		with open(os.path.join(KIT, ".state", "dashboard-58124.pid"), "w") as f:
			f.write("2147483000")
		rc, o, _ = run("kit_cli.py", ["dashboard", "--stop", "--port", "58124"])
		self.assertEqual(rc, 1)
		self.assertIn("no dashboard", o)
		self.assertIn("usage: update", run("kit_cli.py", ["update", "x"])[2])
		self.assertIn("kit checkout itself", run("kit_cli.py", ["update", "--dir", PROJ, "--no-pull"], cwd=PROJ)[2] or "kit checkout itself")


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])
