"""Exercise the Context advice routes with an isolated inbox and no listener or master claim."""
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit
sys.path[0] = kit.KIT
from smk.dashboard import api_core, api_routes, shared
from smk.session import inbox, master_lock, processes
sys.path.pop(0)


class ContextAdvice(unittest.TestCase):
	"""Context panel advice and the guarded Ask Master request."""
	def setUp(self):
		"""Verified Codex master, isolated inbox and a dashboard that may not start commands."""
		stack = ExitStack()
		self.addCleanup(stack.close)
		root = Path(kit.temp_dir())
		self.inbox = root / "inbox.jsonl"
		self.lock = dict(provider="gpt", name="lead", pid=42, lstart="start", fence_token=7)
		self.snapshot = dict(master=dict(self.lock, alive=True))
		self.body = dict(server_id="local", fence_token=7)
		stack.enter_context(patch.dict(os.environ, CODEX_HOME=str(root), CODEX_TRANSCRIPTS_DIR=str(root)))
		stack.enter_context(patch.multiple(master_lock, INBOX=str(self.inbox), GUARD=str(root / "guard"),
		                                   read_lock=Mock(side_effect=lambda: dict(self.lock))))
		self.state = stack.enter_context(patch.object(processes, "owner_state", return_value="alive"))
		stack.enter_context(patch.object(processes, "session_pid", return_value=100))
		stack.enter_context(patch.object(inbox.signals, "emit"))
		stack.enter_context(patch.multiple(shared.M, PROJECT=str(root), read_lock=master_lock.read_lock,
		                                   owner_state=self.state, post=inbox.post))
		stack.enter_context(patch.object(api_core, "_live_snapshot", return_value=self.snapshot))
		stack.enter_context(patch("subprocess.Popen", side_effect=AssertionError("unexpected command")))

	def request(self, status, body=None, origin="http://127.0.0.1:8000"):
		"""Send a panel read, or a POST of BODY, through the real router and check the status."""
		data = json.dumps(body).encode() if body is not None else b""
		h = Mock(rfile=io.BytesIO(data), wfile=io.BytesIO())
		h.path = "/api/v2" + ("/context/ask-master" if body is not None else "/panels/context")
		h.server.server_port = 8000
		h.headers = {"Host": "127.0.0.1:8000", "Origin": origin, "Content-Type": "application/json", "Content-Length": str(len(data))}
		api_routes.handle(h, "POST" if body is not None else "GET",
		                  dict(server_id="local", restarting=threading.Event(), write_lock=threading.Lock()))
		reply = json.loads(h.wfile.getvalue())
		self.assertEqual(h.send_response.call_args[0][0], status, reply)
		return reply.get("data")

	def test_message_only(self):
		"""The panel exposes only the warning. A click delivers the provider's explanation request once."""
		advice = self.request(200)["context"]["session_optimization"]
		self.assertEqual(set(advice), {"warning", "fence_token"})
		self.assertEqual(advice["fence_token"], 7)
		self.assertIn("8", advice["warning"])
		self.assertIn("never", advice["warning"])
		self.assertFalse(self.inbox.exists())
		reply = self.request(201, self.body)
		self.assertEqual(reply["inbox_post"], 1)
		self.assertIn("inbox", reply["message"])
		post = json.loads(self.inbox.read_text(encoding="utf-8"))
		self.assertEqual((post["from"], post["to"], post["fence"]), ("dashboard", "lead", 7))
		for word in ("explain", "console", "8", "never", "no approval"):
			self.assertIn(word, post["text"].lower())
		self.assertEqual(set(self.inbox.parent.iterdir()), {self.inbox, self.inbox.with_name(self.inbox.name + ".top"), self.inbox.parent / "guard"})

	def test_local_server_and_body(self):
		"""A caller cannot supply an inbox message or reuse another dashboard's request."""
		self.request(403, self.body, origin="")
		self.request(403, self.body, origin="http://localhost:8000")
		self.request(409, dict(self.body, server_id="old"))
		self.request(400, dict(self.body, message="arbitrary"))
		self.request(400, {"server_id": "local"})
		for fence in (True, 7.0, "7", 0):
			self.request(400, dict(self.body, fence_token=fence))
		self.assertFalse(self.inbox.exists())

	def test_stale_or_unverified(self):
		"""Reject stale snapshots, old claims and masters that cannot be verified."""
		for key, value in (("pid", 99), ("provider", "claude"), ("alive", False), ("fence_token", 6)):
			with patch.dict(self.snapshot["master"], {key: value}):
				self.assertIsNone(self.request(200)["context"]["session_optimization"])
		self.request(409, dict(self.body, fence_token=6))
		for state in ("dead", "unknown"):
			self.state.return_value = state
			self.assertIsNone(self.request(200)["context"]["session_optimization"])
			self.request(409, self.body)
		self.assertFalse(self.inbox.exists())

	def test_no_advice(self):
		"""Recheck the current provider and settings on click."""
		for provider in ("claude", "unknown"):
			with patch.dict(self.lock, provider=provider), patch.dict(self.snapshot["master"], provider=provider), \
			        patch.object(shared.P.get_provider("claude"), "output_style_change", return_value=None), \
			        patch.object(shared.P.get_provider("claude"), "builtin_mcp_changes", return_value=[]):
				self.assertIsNone(self.request(200)["context"]["session_optimization"])
				self.request(409, self.body)
		with patch.object(shared.P.get_provider("gpt"), "_optimization_config", return_value=dict(policy="never", workers=8)):
			self.assertIsNone(self.request(200)["context"]["session_optimization"])
			self.request(409, self.body)
		self.assertFalse(self.inbox.exists())

	def test_delivery_race_and_io_failure(self):
		"""A takeover just before the guarded append must leave the inbox empty."""
		post = inbox.post

		def takeover(*args, **kwargs):
			"""Change the master just before the inbox append."""
			self.lock.update(name="next", fence_token=8)
			return post(*args, **kwargs)

		with patch.object(shared.M, "post", side_effect=OSError):
			self.request(503, self.body)
		with patch.object(shared.M, "post", side_effect=takeover):
			self.request(409, self.body)
		self.assertFalse(self.inbox.exists())


if __name__ == "__main__":
	unittest.main()
