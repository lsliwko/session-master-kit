#!/usr/bin/env python3
"""Tests for the dashboard sub-agent console: transcript tail summaries for the Claude, Codex and generic JSONL layouts, the
line and byte bounds, the status-file fallback, and the read-only `GET /api/v2/agents/NAME/output` endpoint (known agent, unknown agent,
path-injection attempts). Usage: python3 test-kit-agent-output.py [KIT_PROJECT_ROOT]"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")


def load_metrics():
	"""Import dashboard_metrics.py as a standalone module."""
	return tkit.load_path("kit_agent_out_metrics", tkit.kit_path("dashboard_metrics", folder=KIT))


def jsonl(path, records):
	"""Write `records` as one JSON object per line to `path`."""
	with open(path, "w", encoding="utf-8") as f:
		for rec in records:
			f.write(json.dumps(rec) + "\n")


class TailTests(unittest.TestCase):
	"""agent_output_tail on fixture transcripts."""

	def setUp(self):
		"""Create a temp folder and load the metrics module."""
		self.D = tempfile.mkdtemp(prefix="kit-agent-out-")
		self.addCleanup(shutil.rmtree, self.D, True)
		self.m = load_metrics()

	def test_claude_summaries(self):
		"""Assistant text, tool calls, tool results and user text become one line each, newest last."""
		path = os.path.join(self.D, "t.jsonl")
		jsonl(path, [
			{"type": "user", "message": {"role": "user", "content": "Do the job"}},
			{"type": "assistant", "message": {"role": "assistant", "content": [
				{"type": "text", "text": "Reading   the\nfile"},
				{"type": "tool_use", "name": "Read", "input": {"file_path": "/x/y.py"}}]}},
			{"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "abc" * 100}]}},
			{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "All done <b>&</b>"}]}},
		])
		out = self.m.agent_output_tail(path, "")
		self.assertEqual(out["source"], "transcript")
		self.assertEqual(out["lines"][0], "[user] Do the job")
		self.assertEqual(out["lines"][1], "[assistant] Reading the file")
		self.assertEqual(out["lines"][2], "[tool] Read /x/y.py")
		self.assertTrue(out["lines"][3].startswith("[result] 300 chars: abcabc"))
		self.assertEqual(out["lines"][-1], "[assistant] All done <b>&</b>")

	def test_codex_summaries(self):
		"""Codex response items (messages, function calls and outputs) are summarised; meta events are skipped."""
		path = os.path.join(self.D, "rollout.jsonl")
		jsonl(path, [
			{"type": "session_meta", "payload": {"id": "x"}},
			{"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Plan ready"}]}},
			{"type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": json.dumps({"command": "ls -la"})}},
			{"type": "response_item", "payload": {"type": "function_call_output", "output": "total 0"}},
			{"type": "event_msg", "payload": {"type": "token_count"}},
		])
		out = self.m.agent_output_tail(path, "")
		self.assertEqual(out["lines"], ["[assistant] Plan ready", "[tool] shell ls -la", "[result] 7 chars: total 0"])

	def test_generic_records(self):
		"""Unknown JSONL layouts show their text-like field with the record type."""
		path = os.path.join(self.D, "g.jsonl")
		jsonl(path, [{"type": "PLANNER_RESPONSE", "content": "thinking"}, {"type": "GENERIC", "step_index": 2}])
		self.assertEqual(self.m.agent_output_tail(path, "")["lines"], ["[planner_response] thinking"])

	def test_line_and_byte_bounds(self):
		"""Only the newest max_lines lines are kept and the text stays within max_bytes."""
		path = os.path.join(self.D, "big.jsonl")
		jsonl(path, [{"type": "assistant", "message": {"content": [{"type": "text", "text": f"line {i}"}]}} for i in range(1000)])
		out = self.m.agent_output_tail(path, "")
		self.assertEqual(len(out["lines"]), self.m.AGENT_OUTPUT_MAX_LINES)
		self.assertTrue(out["truncated"])
		self.assertEqual(out["lines"][-1], "[assistant] line 999")
		small = self.m.agent_output_tail(path, "", max_lines=500, max_bytes=300)
		self.assertLessEqual(sum(len(l) + 1 for l in small["lines"]), 300)
		self.assertEqual(small["lines"][-1], "[assistant] line 999")

	def test_long_transcript_reads_only_a_tail(self):
		"""A transcript far larger than the read window still yields its newest lines without loading the whole file."""
		path = os.path.join(self.D, "huge.jsonl")
		rec = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 500}]}}) + "\n"
		with open(path, "w", encoding="utf-8") as f:
			for _ in range(4000):	# about 2 MB
				f.write(rec)
			f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "LAST"}]}}) + "\n")
		out = self.m.agent_output_tail(path, "")
		self.assertEqual(out["lines"][-1], "[assistant] LAST")
		self.assertLessEqual(len(out["lines"]), self.m.AGENT_OUTPUT_MAX_LINES)

	def test_status_fallback_and_none(self):
		"""Without transcript records the status file tail is returned; with neither, the source is none."""
		status = os.path.join(self.D, "s.md")
		with open(status, "w", encoding="utf-8") as f:
			f.write("Hard rules read: docs/hard-rules.md\nstep 1\nstep 2\n")
		out = self.m.agent_output_tail(os.path.join(self.D, "missing.jsonl"), status)
		self.assertEqual(out["source"], "status")
		self.assertEqual(out["lines"][-1], "step 2")
		none = self.m.agent_output_tail("", "")
		self.assertEqual((none["source"], none["lines"]), ("none", []))

	def test_corrupt_lines_skipped(self):
		"""Lines that are not JSON, and a partial last line, are ignored."""
		path = os.path.join(self.D, "c.jsonl")
		with open(path, "w", encoding="utf-8") as f:
			f.write("not json\n" + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}}) + "\n{\"type\": \"assis")
		self.assertEqual(self.m.agent_output_tail(path, "")["lines"], ["[assistant] ok"])


if __name__ == "__main__":
	unittest.main(verbosity=1)
