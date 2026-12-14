#!/usr/bin/env python3
"""Tests for the dashboard sub-agent console: transcript tail summaries for the Claude, Codex and generic JSONL layouts, the
line and byte bounds, the status-file fallback, and the read-only `GET /api/agent-output` endpoint (known agent, unknown agent,
path-injection attempts). Usage: python3 test-kit-agent-output.py [KIT_PROJECT_ROOT]"""
import importlib.util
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

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")


def load_metrics():
	"""Import dashboard_metrics.py as a standalone module."""
	spec = importlib.util.spec_from_file_location("kit_agent_out_metrics", os.path.join(KIT, "dashboard_metrics.py"))
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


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


def free_port():
	"""Return an unused TCP port on 127.0.0.1."""
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


class EndpointTests(unittest.TestCase):
	"""GET /api/agent-output of a dashboard server started on a fixture project with one registered running agent."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture project (claimed master, registered agent, transcript, status file) and start the dashboard."""
		cls.T = tempfile.mkdtemp(prefix="kit-agent-ep-")
		cls.P = os.path.join(cls.T, "proj")
		os.makedirs(os.path.join(cls.P, "docs", "agent-status"))
		with open(os.path.join(cls.P, "docs", "hard-rules.md"), "w") as f:
			f.write("rules\n")
		shutil.copytree(KIT, os.path.join(cls.P, "session-master-kit"), ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "briefs", "plugins", ".state", "session-master-config.json"))
		state = os.path.join(cls.T, "state")
		os.makedirs(state)
		env = dict(os.environ, CLAUDE_PROJECT_DIR=cls.P, SESSION_MASTER_PROJECT_DIR=cls.P, CLAUDE_MASTER_DIR=state, CLAUDE_RAG_DIR=state,
		           SESSION_MASTER_DIR=state, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_STATS_REFRESH="1",
		           PYTHONIOENCODING="utf-8")
		for k in ("MASTER_NO_PLUGINS", "SESSION_MASTER_PROVIDER", "MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "MASTER_QUESTIONS_FILE"):
			env.pop(k, None)
		cls.env = env
		master = os.path.join(cls.P, "session-master-kit", "master.py")

		def run(*args):
			"""Run master.py with ARGS in the fixture project, ignoring its output."""
			subprocess.run([sys.executable, "-I", master, *args], capture_output=True, text=True, cwd=cls.P, env=env, timeout=60, check=False)

		status = os.path.join(cls.P, "docs", "agent-status", "demo-agent.md")
		with open(status, "w", encoding="utf-8") as f:
			f.write("Hard rules read: docs/hard-rules.md\nstep one done\n")
		run("claim", "m1")
		run("agent-add", "--from", "m1", "demo-agent", "fixture agent", "--status", "docs/agent-status/demo-agent.md")
		cls.transcript = os.path.join(cls.T, "agent-demo.jsonl")
		jsonl(cls.transcript, [
			{"type": "assistant", "message": {"content": [{"type": "text", "text": "hello from <script>alert(1)</script>"}]}},
			{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "echo hi"}}]}},
		])
		row = {"kind": "agent:demo-agent", "file": cls.transcript, "start": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "last_context": 1000, "peak_context": 1000}
		with open(os.path.join(state, "session-stats.jsonl"), "w", encoding="utf-8") as f:
			f.write(json.dumps(row) + "\n")
		cls.port = free_port()
		cls.srv = subprocess.Popen([sys.executable, "-I", os.path.join(cls.P, "session-master-kit", "dashboard.py"), "--port", str(cls.port)],
		                           cwd=cls.P, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		for _ in range(100):
			try:
				urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/api/server-id", timeout=2).read()
				break
			except (OSError, urllib.error.URLError):
				time.sleep(0.2)

	@classmethod
	def tearDownClass(cls):
		"""Stop the dashboard server and remove the fixture project."""
		cls.srv.terminate()
		try:
			cls.srv.wait(timeout=10)
		except subprocess.TimeoutExpired:
			cls.srv.kill()
		shutil.rmtree(cls.T, ignore_errors=True)

	def get(self, query):
		"""Return (status, parsed JSON) of GET /api/agent-output with the raw `query` string."""
		try:
			with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/agent-output{query}", timeout=60) as r:
				return r.status, json.loads(r.read())
		except urllib.error.HTTPError as err:
			return err.code, json.loads(err.read())

	def test_known_agent(self):
		"""The registered agent returns its transcript summary; the page row is keyboard focusable and carries the agent name."""
		code, body = self.get("?name=demo-agent")
		self.assertEqual(code, 200, body)
		self.assertEqual(body["source"], "transcript")
		self.assertEqual(body["lines"], ["[assistant] hello from <script>alert(1)</script>", "[tool] Bash echo hi"])
		with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=60) as r:
			page = r.read().decode("utf-8")
		self.assertIn("data-kind='agent' data-id='demo-agent'", page)
		self.assertIn("role='button' tabindex='0'", page)

	def test_unknown_and_malicious_names(self):
		"""Unlisted names, paths and over-long names are answered with 404 and no file content."""
		for q in ("", "?name=", "?name=nobody", "?name=../../etc/passwd", "?name=" + "a" * 100, "?name=%2Fetc%2Fpasswd"):
			code, body = self.get(q)
			self.assertEqual(code, 404, q)
			self.assertFalse(body["ok"])
			self.assertNotIn("lines", body)

	def test_get_only(self):
		"""The endpoint rejects POST."""
		req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/agent-output?name=demo-agent", data=b"{}", method="POST",
		                             headers={"Content-Type": "application/json"})
		with self.assertRaises(urllib.error.HTTPError) as ctx:
			urllib.request.urlopen(req, timeout=30)
		self.assertEqual(ctx.exception.code, 404)


if __name__ == "__main__":
	unittest.main(verbosity=1)
