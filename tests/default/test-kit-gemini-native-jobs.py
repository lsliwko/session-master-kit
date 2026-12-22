#!/usr/bin/env python3
"""Gemini native jobs from isolated Antigravity transcripts."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
import kit_loader
kit_loader.CACHE_WRITES = False
sys.modules["smk_kit_loader"] = kit_loader
import providers

G = providers.get_provider("gemini")
NOW = 1800000000
PARENT, CHILD = "aaaaaaaa-1111", "bbbbbbbb-2222"
LAUNCH = dict(type="PLANNER_RESPONSE", tool_calls=[dict(name="invoke_subagent", args=dict(Prompt="private"))])
RESULT = dict(type="GENERIC", content=dict(conversationId=CHILD))


def request(epoch=NOW):
	"""A direct tool request with a fixed UTC clock."""
	return dict(type="PLANNER_RESPONSE", created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch)),
	            tool_calls=[dict(name="read_file", args=dict(Path="private"))])


class GeminiNativeJobs(unittest.TestCase):
	"""Every lookup uses a disposable brain."""

	def setUp(self):
		"""Keep all provider reads inside the fixture."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.project = tmp.name
		self.brain = Path(tmp.name) / "brain"
		env = patch.dict(os.environ, ANTIGRAVITY_BRAIN_DIR=str(self.brain))
		env.start()
		self.addCleanup(env.stop)

	def log(self, cid, *events, modified=NOW, header=None):
		"""Write records or damaged bytes and independently set file activity."""
		path = self.brain / cid / ".system_generated" / "logs" / "transcript.jsonl"
		path.parent.mkdir(parents=True, exist_ok=True)
		first = dict(cwd=self.project, conversationId=cid) if header is None else header
		path.write_bytes(b"".join((r if isinstance(r, bytes) else json.dumps(r).encode()) + b"\n" for r in (first, *events)))
		os.utime(path, (modified, modified))
		return path

	def jobs(self):
		"""Query the shared provider interface."""
		return G.native_agent_jobs(self.project, NOW)

	def test_launch_and_privacy(self):
		"""Raw and escaped results identify one child. No prompt, output or path escapes."""
		self.assertIsNone(self.jobs())
		escaped = dict(type="GENERIC", content="Created the following subagent:\n" + json.dumps(RESULT["content"]))
		self.log(CHILD, request())
		for results in ((escaped,), (RESULT,), (RESULT, LAUNCH, escaped)):
			self.log(PARENT, LAUNCH, *results)
			self.assertEqual(self.jobs(), [dict(provider="gemini", parent=PARENT, agent_id=CHILD, state="RUNNING")])

	def test_uncertain_lifecycle(self):
		"""File freshness, text, stale requests and earlier tool calls cannot establish state."""
		self.log(PARENT, LAUNCH, RESULT)
		for events, modified in (((), NOW), ((request(),), NOW-600), ((request(NOW-600),), NOW),
		                         ((dict(request(), conversationId=PARENT),), NOW),
		                         ((dict(request(), cwd=self.project+"2"),), NOW),
		                         ((dict(request(), created_at=request()["created_at"]+"bad"),), NOW),
		                         ((request(), b"{"), NOW), ((request(), dict(type="GENERIC")), NOW),
		                         ((dict(type="PLANNER_RESPONSE", content="DONE"),), NOW)):
			self.log(CHILD, *events, modified=modified)
			self.assertEqual(self.jobs()[0]["state"], "UNKNOWN")

	def test_unrelated_ids(self):
		"""Reject free text, unrelated output, broken pairing, ambiguous calls and missing logs."""
		self.log(PARENT, LAUNCH, RESULT)
		self.assertEqual(self.jobs(), [])
		self.log(CHILD, request())
		for events in ((RESULT,), (request(), RESULT), (LAUNCH, b"{", RESULT),
		               (LAUNCH, dict(type="GENERIC", content="example " + json.dumps(RESULT["content"]))),
		               (dict(LAUNCH, tool_calls=LAUNCH["tool_calls"] + request()["tool_calls"]), RESULT),
		               (dict(type="USER_INPUT", content=json.dumps(RESULT)),)):
			self.log(PARENT, *events)
			self.assertEqual(self.jobs(), [])

	def test_project_and_identity(self):
		"""Both logs must establish the same root and agree with their directory."""
		for cid in (PARENT, CHILD):
			for header in ({}, dict(cwd="."), dict(cwd=self.project+"2", content=self.project),
			               dict(cwd=self.project, conversationId="deadbeef")):
				self.log(PARENT, LAUNCH, RESULT, header=header if cid == PARENT else None)
				self.log(CHILD, request(), header=header if cid == CHILD else None)
				self.assertEqual(self.jobs(), [])

	def test_conflicting_parents(self):
		"""An ambiguous child is omitted."""
		self.log(PARENT, LAUNCH, RESULT)
		self.log("cccccccc", LAUNCH, RESULT)
		self.log(CHILD, request())
		self.assertEqual(self.jobs(), [])

	def test_old_and_linked_logs(self):
		"""A forgotten child or a symlink to a transcript cannot satisfy the join."""
		self.log(PARENT, LAUNCH, RESULT)
		path = self.log(CHILD, request(), modified=NOW-86401)
		self.assertEqual(self.jobs(), [])
		target = self.brain / "other.jsonl"
		path.rename(target)
		os.utime(target, (NOW, NOW))
		try:
			path.symlink_to(target)
		except OSError:
			self.skipTest("file symlinks unavailable")
		self.assertEqual(self.jobs(), [])

	def test_bounded_window(self):
		"""Only a complete launch in the recent window counts, even across a huge line."""
		gap = dict(content="x"*300000)
		self.log(CHILD, gap, request())
		self.log(PARENT, LAUNCH, RESULT, gap)
		self.assertEqual(self.jobs(), [])
		self.log(PARENT, gap, LAUNCH, RESULT)
		with patch.object(G, "_subagent_ids", side_effect=AssertionError), patch.object(G, "discover", side_effect=AssertionError):
			self.assertEqual(self.jobs()[0]["state"], "RUNNING")


if __name__ == "__main__":
	unittest.main()
