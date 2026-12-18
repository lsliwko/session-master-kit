#!/usr/bin/env python3
"""session-stats.py command line on a fake Claude transcript folder (CLAUDE_TRANSCRIPTS_DIR): show (latest, by id prefix, by file,
--all), record, backfill, summary [--days], brief, agent-tokens, --provider, unknown command, no transcript found.
Usage: python3 -I test-kit-session-stats-cli.py [KIT_ROOT]"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitstatscli-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
KIT = os.path.join(PROJ, "session-master-kit")
TD = os.path.join(TMP, "transcripts")
STATE = os.path.join(TMP, "state")
EMPTY = os.path.join(TMP, "empty")
os.makedirs(EMPTY)
subprocess.run([sys.executable, "-I", str(ROOT / "tests" / "transcript_fixture.py"), TD, "90000"], check=True)
HOME = os.path.join(TMP, "home")
os.makedirs(HOME)
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, SESSION_MASTER_DIR=STATE, CLAUDE_TRANSCRIPTS_DIR=TD, PYTHONIOENCODING="utf-8",
           HOME=HOME, USERPROFILE=HOME, CLAUDE_CONFIG_DIR=os.path.join(HOME, ".claude"), CODEX_HOME=os.path.join(HOME, ".codex"))


def ss(*args, transcripts=TD):
	"""Run session-stats.py ARGS; return (exit code, stdout, stderr)."""
	env = dict(ENV, CLAUDE_TRANSCRIPTS_DIR=transcripts)
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("session-stats", folder=KIT)] + list(args), stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=env, cwd=PROJ, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


class StatsCli(unittest.TestCase):
	"""Command line of session-stats.py."""

	@classmethod
	def tearDownClass(cls):
		"""Remove the temp project."""
		shutil.rmtree(TMP, ignore_errors=True)

	def test_1_show(self):
		"""show prints rows for the latest, a prefix, a file path and --all; unknown ids and folders print the not-found line."""
		for args in ([], ["show"], ["show", "sess"], ["show", os.path.join(TD, "sess1.jsonl")], ["show", "--all"], ["--provider", "claude", "show"]):
			rc, o, e = ss(*args)
			self.assertEqual(rc, 0, e)
			self.assertTrue(o.strip(), args)
		rc, o, _ = ss("show", "nosuchsession")
		self.assertIn("no transcript found", o)
		rc, o, _ = ss("show", transcripts=EMPTY)
		self.assertIn("no transcript found", o)
		rc, o, _ = ss("show", "--provider", "all")
		self.assertEqual(rc, 0)

	def test_2_record_backfill_summary(self):
		"""record and backfill write the ledger; summary / brief / agent-tokens read it."""
		rc, o, e = ss("record", "--all")
		self.assertEqual(rc, 0, e)
		self.assertIn("recorded", o)
		self.assertTrue(os.path.exists(os.path.join(STATE, "session-stats.jsonl")))
		rc, o, _ = ss("backfill")
		self.assertIn("backfilled", o)
		rc, o, _ = ss("backfill", transcripts=EMPTY)
		self.assertIn("no transcript found", o)
		self.assertEqual(ss("summary")[0], 0)
		self.assertEqual(ss("summary", "--days", "30")[0], 0)
		self.assertEqual(ss("brief")[0], 0)
		self.assertEqual(ss("agent-tokens", "abc123")[0], 0)
		self.assertEqual(ss("agent-tokens", "zzzz")[0], 0)

	def test_3_unknown_command(self):
		"""An unknown command prints the usage text and exits 1."""
		rc, o, e = ss("frobnicate")
		self.assertEqual(rc, 1)
		self.assertIn("session-stats", o + e)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])
