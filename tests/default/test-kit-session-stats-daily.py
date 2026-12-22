#!/usr/bin/env python3
"""session-stats.py job fields and `daily`: record copies "job" / "job_kind" from the live and archived registry (matched on agent_id,
"kind" unchanged); `daily` prints one line per UTC day with fresh tokens by job kind and provider, Opus share and agents over the peak.
Usage: python3 -I test-kit-session-stats-daily.py [KIT_ROOT]"""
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
TMP = tempfile.mkdtemp(prefix="kitstatsdaily-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
KIT = os.path.join(PROJ, "session-master-kit")
TD = os.path.join(TMP, "transcripts")
subprocess.run([sys.executable, "-I", str(ROOT / "tests" / "transcript_fixture.py"), TD, "90000"], check=True)
HOME = os.path.join(TMP, "home")
os.makedirs(HOME)
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_TRANSCRIPTS_DIR=TD, PYTHONIOENCODING="utf-8",
           HOME=HOME, USERPROFILE=HOME, CLAUDE_CONFIG_DIR=os.path.join(HOME, ".claude"), CODEX_HOME=os.path.join(HOME, ".codex"))
for k in list(ENV):
	if k.startswith(("SESSION_MASTER_", "CLAUDE_MASTER_", "MASTER_", "SMK_")):
		del ENV[k]


def ss(state, *args):
	"""Run session-stats.py ARGS with state dir STATE; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("session-stats", folder=KIT)] + list(args), stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=dict(ENV, SESSION_MASTER_DIR=state), cwd=PROJ, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def rows(state):
	"""Ledger rows of STATE."""
	with open(os.path.join(state, "session-stats.jsonl"), encoding="utf-8") as f:
		return [json.loads(line) for line in f if line.strip()]


class StatsDaily(unittest.TestCase):
	"""Job fields and the daily cost line."""

	def test_1_job_fields_from_live_and_archived_registry(self):
		"""The main transcript matches procs.json, the sub-agent matches archive/procs-*.jsonl; kind stays the transcript kind."""
		state = os.path.join(TMP, "state1")
		os.makedirs(os.path.join(state, "archive"))
		with open(os.path.join(state, "procs.json"), "w", encoding="utf-8") as f:
			json.dump([{"kind": "agent", "agent": "job-main", "agent_id": "sess1", "job_kind": "kit"}], f)
		with open(os.path.join(state, "archive", "procs-2026-12.jsonl"), "w", encoding="utf-8") as f:
			f.write(json.dumps({"kind": "agent", "agent": "job-sub", "agent_id": "abc123", "job_kind": "review"}) + "\n")
		rc, o, e = ss(state, "record", "--all")
		self.assertEqual(rc, 0, e)
		got = {r["job"]: r for r in rows(state) if r.get("job")}
		self.assertEqual(set(got), {"job-main", "job-sub"}, rows(state))
		self.assertEqual(got["job-main"]["job_kind"], "kit")
		self.assertEqual(got["job-main"]["kind"], "session")
		self.assertEqual(got["job-sub"]["job_kind"], "review")
		self.assertNotEqual(got["job-sub"]["kind"], "session")
		rc, o, e = ss(state, "daily", "--days", "3650")
		self.assertEqual(rc, 0, e)
		self.assertIn("2026-12-07 fresh", o)
		self.assertIn("kit ", o)
		self.assertIn("review ", o)

	def test_2_daily_numbers(self):
		"""Groups, Opus share and the over-peak count of a hand-made ledger; a separate agent process without job_kind counts as agent."""
		state = os.path.join(TMP, "state2")
		os.makedirs(state)
		day = "2026-12-08T10:00"
		base = {"start": day, "provider": "claude", "input": 0, "cache_creation": 0, "tools": {}, "biggest": [], "total_in": 0}
		ledger = [
			dict(base, file="a", kind="session", model="claude-opus-x", output=600, peak_context=90000),
			dict(base, file="b", kind="session", job="j1", job_kind="board", model="claude-sonnet-x", output=300, peak_context=160000),
			dict(base, file="c", kind="session", job="j2", model="claude-sonnet-x", output=100, peak_context=10000),
			dict(base, file="d", kind="agent:x", provider="gpt", model="gpt-x", output=0, input=0, peak_context=0),
		]
		with open(os.path.join(state, "session-stats.jsonl"), "w", encoding="utf-8") as f:
			f.writelines(json.dumps(r) + "\n" for r in ledger)
		rc, o, e = ss(state, "daily", "--days", "3650")
		self.assertEqual(rc, 0, e)
		line = [l for l in o.splitlines() if l.startswith("2026-12-08")]
		self.assertEqual(len(line), 1, o)
		self.assertIn("fresh 1k", line[0])
		self.assertIn("session 600", line[0])
		self.assertIn("board 300", line[0])
		self.assertIn("agent 100", line[0])
		self.assertIn("opus 60 %", line[0])
		self.assertIn("agents over 150k peak 1/3", line[0])
		rc, o, e = ss(state, "daily", "--days", "3650", "--peak", "5000")
		self.assertIn("agents over 5k peak 2/3", o)
		rc, o, e = ss(os.path.join(TMP, "nostate"), "daily")
		self.assertEqual(rc, 0, e)
		self.assertIn("daily: no ledger rows", o)


if __name__ == "__main__":
	unittest.main(verbosity=2)
