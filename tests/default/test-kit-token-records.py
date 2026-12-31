#!/usr/bin/env python3
"""Token records: a forked Codex rollout, the transcripts of workflow agents, and a report table that cannot be shown.
Usage: python3 test-kit-token-records.py [KIT_PROJECT_ROOT]"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")
sys.path.insert(0, KIT)
import providers  # noqa: E402
sys.path.remove(KIT)


def record(second, kind, **payload):
	return {"timestamp": "2026-12-20T10:00:%06.3fZ" % second, "type": kind, "payload": payload}


def tokens(second, count):
	return record(second, "event_msg", type="token_count", info={"last_token_usage": {"input_tokens": count, "output_tokens": 1}})


class Records(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.dir = Path(tmp.name)

	def parse(self, *rows):
		path = self.dir / "rollout.jsonl"
		path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
		return providers.get_provider("gpt")._parse_codex(str(path))

	def inputs(self, events):
		return [e["input"] for e in events if e["kind"] == "request"]

	def test_forked_rollout_skips_the_parent(self):
		"""The copy of the parent is one burst after the first line, also a long one; the own requests follow a pause."""
		events = self.parse(record(0, "session_meta", id="child", forked_from_id="parent"),
		                    record(0.001, "turn_context", model="gpt-parent"),
		                    tokens(0.002, 100), tokens(0.9, 200), tokens(1.8, 300),
		                    record(5, "response_item", type="message"), tokens(5.001, 7), tokens(9, 8))
		self.assertEqual(self.inputs(events), [7, 8])
		self.assertEqual([e["model"] for e in events if e["kind"] == "request"], ["gpt-parent"] * 2)

	def test_rollout_without_fork_keeps_every_request(self):
		events = self.parse(record(0, "session_meta", id="one"), tokens(0.002, 100), tokens(0.003, 200))
		self.assertEqual(self.inputs(events), [100, 200])

	def test_workflow_agents_are_session_files(self):
		sub = self.dir / "sid" / "subagents"
		run = sub / "workflows" / "wf_1"
		run.mkdir(parents=True)
		for path in (sub / "agent-a.jsonl", run / "agent-b.jsonl", run / "journal.jsonl"):
			path.write_text("{}\n", encoding="utf-8")
		(run / "agent-b.meta.json").write_text(json.dumps({"description": "review", "model": "m"}), encoding="utf-8")
		found = providers.get_provider("claude")._agent_files(str(self.dir), "sid")
		self.assertEqual([(os.path.basename(p), k) for p, k in found], [("agent-a.jsonl", "agent"), ("agent-b.jsonl", "agent:review:m")])

	def report(self, *args):
		env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE"))}
		env.update(CLAUDE_PROJECT_DIR=str(self.dir), SESSION_MASTER_DIR=str(self.dir / "state"), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1",
		           MASTER_LEDGER_FILE=str(self.dir / "ledger.jsonl"), MASTER_TASKS_FILE=str(self.dir / "t.md"), MASTER_QUESTIONS_FILE=str(self.dir / "q.md"))
		done = subprocess.run([sys.executable, "-I", os.path.join(KIT, "master.py"), "report", "--days", "7", *args],
		                      env=env, cwd=self.dir, capture_output=True, text=True, timeout=300)
		self.assertEqual(done.returncode, 0, done.stderr)
		return done.stdout

	def test_report_says_why_there_is_no_table(self):
		for by in ("kind", "model", "activity", "tool"):
			self.assertIn("no table: spend is not recorded by %s" % by, self.report("--by", by, "--metric", "usd"))
		self.assertIn("no table: no tokens recorded by kind", self.report("--by", "kind"))
		self.assertIn("--by provider", self.report("--by", "category", "--metric", "usd"))


if __name__ == "__main__":
	unittest.main()
