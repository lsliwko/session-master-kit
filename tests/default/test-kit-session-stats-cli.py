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
from unittest import mock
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

	def test_0_parallel_record(self):
		"""An older session can grow beside a newer one. Only changed transcripts need analysis."""
		folder = Path(TMP, "parallel")
		folder.mkdir()
		older, newer = (folder / name for name in ("older.jsonl", "newer.jsonl"))
		content = Path(TD, "sess1.jsonl").read_bytes()
		for path, stamp in ((older, 1000000000), (newer, 1000000100)):
			path.write_bytes(content)
			os.utime(path, (stamp, stamp))
		with mock.patch.dict(ENV, SESSION_MASTER_DIR=os.path.join(TMP, "parallel-state")):
			ledger = Path(ENV["SESSION_MASTER_DIR"], "session-stats.jsonl")
			rc, out, err = ss("record", transcripts=str(folder))
			self.assertEqual(rc, 0, err)
			self.assertIn("recorded 2 transcript", out)
			older.write_bytes(content.replace(b"22000", b"72000"))
			os.utime(older, (1000000001, 1000000001))
			rc, out, err = ss("record", transcripts=str(folder))
			self.assertEqual(rc, 0, err)
			self.assertIn("recorded 1 transcript", out)
			rows = {r["session"]: r["last_context"] for r in map(json.loads, ledger.read_text().splitlines())}
			self.assertEqual(rows["older"] - rows["newer"], 50000)
			older.write_bytes(content + b"\n")
			os.utime(older, (1000000001, 1000000001))
			self.assertIn("recorded 1 transcript", ss("record", transcripts=str(folder))[1])
			self.assertIn("recorded 0 transcript", ss("record", transcripts=str(folder))[1])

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
		with open(os.path.join(STATE, "session-stats.jsonl"), encoding="utf-8") as f:
			self.assertTrue(all(len(json.loads(line).get("started", "")) == 19 for line in f), "the start with seconds")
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

	def test_4_agent_tokens_of_an_agent_program(self):
		"""T1898: the session of an agent program is found by its job or session id, not by a part of either; the newest wins."""
		os.makedirs(STATE, exist_ok=True)
		ledger = os.path.join(STATE, "session-stats.jsonl")
		row = dict(kind="session", input=1, cache_creation=2, output=3, model="m1", file="abc-1.jsonl", session="abc-1", job="t7-rows",
		           start="2026-01-01T00:00")
		rows = [row, dict(row, session="abc-2", file="abc-2.jsonl", input=10, start="2026-01-02T00:00"),
		        dict(row, session="boss", file="boss.jsonl", job="", input=100, start="2026-01-03T00:00")]
		with open(ledger, "w", encoding="utf-8") as f:
			f.write("".join(json.dumps(r) + "\n" for r in rows))
		for key, out in (("t7-rows", "15 m1"), ("T7-Rows", "15 m1"), ("abc-1", "6 m1"), ("t7", ""), ("rows", ""), ("abc", ""), ("session", "")):
			self.assertEqual(ss("agent-tokens", key)[1].strip(), out, key)

	def test_5_agent_tokens_exact_newest_and_project(self):
		"""T1898: a job name or session id beats a part of another name, of two starts in one minute the later wins, the project of the
		newest registration of the job decides, and the master's session is never an agent."""
		os.makedirs(STATE, exist_ok=True)
		row = dict(kind="session", input=0, cache_creation=0, output=15, model="m1", file="s1.jsonl", session="s1", job="t7-rows",
		           start="2026-01-01T10:00")
		other = dict(row, kind="agent", file="agent-t7-rows-more.jsonl", session="p", job="", output=99, start="2026-01-01T10:01")
		minute = [dict(row, job="m", file="m1.jsonl", session="m1", output=1, started="2026-01-01T10:00:50"),
		          dict(row, job="m", file="m2.jsonl", session="m2", output=2, started="2026-01-01T10:00:10")]
		plain = [dict(row, job="n", file="n1.jsonl", session="n1", output=3), dict(row, job="n", file="n2.jsonl", session="n2", output=4)]
		two = [dict(row, job="build", file="a.jsonl", session="a", output=5, project_id="alpha", start="2026-01-01T09:00"),
		       dict(row, job="build", file="b.jsonl", session="b", output=6, project_id="beta")]
		late = [dict(row, job="p", file="p1.jsonl", session="p1", output=8, start="2026-01-01T11:00"), dict(row, job="p", file="p2.jsonl", session="p2", output=9)]
		bare = [dict(row, job="", file="u.jsonl", session="u", output=7), dict(row, job="", file="boss.jsonl", session="boss", output=8)]
		far = dict(other, job="", file="agent-solo-more.jsonl", project_id="beta")
		codex = dict(row, job="c", file="c.jsonl", session="rollout-1-boss")
		with open(os.path.join(STATE, "session-stats.jsonl"), "w", encoding="utf-8") as f:
			f.write("".join(json.dumps(r) + "\n" for r in [row, other, far, codex, *minute, *plain, *late, *two, *bare]))
		files = {"procs.json": [{"kind": "agent", "agent": "build", "project_id": "beta", "added": "2026-01-01 08:00:00"}, {"kind": "agent", "agent": "build", "project_id": "alpha", "added": "2026-01-01 09:00:00"},
		                        {"kind": "agent", "agent": "solo", "project_id": "alpha", "added": "2026-01-01 09:00:00"}],
		         "master.json": {"name": "x", "session_id": "boss"}}
		for name, data in files.items():
			path = os.path.join(STATE, name)
			with open(path, "w", encoding="utf-8") as f:
				json.dump(data, f)
			self.addCleanup(os.remove, path)
		for key, out in (("t7-rows", "15 m1"), ("s1", "15 m1"), ("m", "1 m1"), ("n", "4 m1"), ("build", "5 m1"), ("u", "7 m1"), ("boss", ""),
		                 ("solo", ""), ("c", ""), ("p", "8 m1")):
			self.assertEqual(ss("agent-tokens", key)[1].strip(), out, key)
		own = os.path.join(PROJ, ".claude", "session-master-config.json")	# the kit folder keeps its own settings
		self.addCleanup(os.remove, own)
		with open(own, "w", encoding="utf-8") as f:
			json.dump({"projects": {key: {"folder": os.path.join(TMP, key)} for key in ("alpha", "beta")}}, f)
		with mock.patch.dict(ENV, SESSION_MASTER_PROJECT_ID="beta"):
			self.assertEqual(ss("agent-tokens", "build")[1].strip(), "6 m1", "the selected project, not the registered one")

	def test_6_agent_tokens_never_the_session_of_a_forked_master(self):
		"""A master with a thread of its own: its session id is not an agent either."""
		os.makedirs(STATE, exist_ok=True)
		row = dict(kind="session", input=0, cache_creation=0, output=8, model="m1", file="boss.jsonl", session="boss", job="forked",
		           start="2026-01-01T10:00")
		with open(os.path.join(STATE, "session-stats.jsonl"), "w", encoding="utf-8") as f:
			f.write(json.dumps(row) + "\n")
		path = os.path.join(STATE, "master.json")
		with open(path, "w", encoding="utf-8") as f:
			json.dump({"name": "x", "thread_id": "fork", "session_id": "boss"}, f)
		self.addCleanup(os.remove, path)
		self.assertEqual(ss("agent-tokens", "forked")[1].strip(), "")


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])
