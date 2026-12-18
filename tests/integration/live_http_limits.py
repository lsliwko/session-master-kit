"""Exercise request and restart boundaries without a listener or child process."""
from email.message import Message
import io
import socket
import threading
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
project = tempfile.TemporaryDirectory()
os.environ.update(SESSION_MASTER_PROJECT_DIR=project.name, SESSION_MASTER_DIR=project.name, MASTER_NO_PLUGINS="1")

from smk.dashboard import api_core, api_routes as routes, server


class HttpLimits(unittest.TestCase):
	"""Use mock connections and in-memory streams."""

	def test_body(self):
		"""Reject conflicting framing, short bodies, timeouts and recursive JSON before dispatch."""
		h = Mock()
		for raw, length, status in [(b"{}", "3", 400), (b"{}", "+2", 400), (b"", "16385", 413),
		                            (b"[" * 2000, "2000", 400), (b"\xff", "1", 400), (None, "1", 408),
		                            (b'{"a":NaN}', "9", 400), (b'{"a":"\\ud800"}', "14", 400)]:
			h.headers = {"Content-Length": length, "Content-Type": "application/json"}
			h.rfile = io.BytesIO(raw) if raw else Mock()
			if raw is None:
				h.rfile.read.side_effect = socket.timeout()
			with self.assertRaises(api_core.ApiError) as err:
				routes._read_body(h)
			self.assertEqual(err.exception.status, status)
			if status == 413:
				h.rfile.read.assert_not_called()
		for name in ("Content-Length", "Transfer-Encoding"):
			h.headers = Message()
			h.headers["Content-Length"] = "0"
			h.headers[name] = "0"
			with self.assertRaises(api_core.ApiError):
				routes._read_body(h)

	def test_json_budget(self):
		"""Reject oversized replies during hashing or encoding, before writing headers."""
		h = Mock()
		with patch.object(api_core, "MAX_JSON", 20):
			with self.assertRaisesRegex(api_core.ApiError, "too large"):
				api_core.version_of({"text": "x" * 20})
			with self.assertRaisesRegex(api_core.ApiError, "too large"):
				routes._send_json(h, 200, {"text": "x" * 20})
		h.send_response.assert_not_called()

	def test_workers(self):
		"""Refuse excess sockets, expire trickling readers and reclaim slots on failed thread starts."""
		with patch.object(server.ThreadingHTTPServer, "__init__", return_value=None):
			srv = server._DashboardServer(None, None)
		with patch.object(server, "MAX_WORKERS", 1), patch.object(server.ThreadingHTTPServer, "process_request") as start:
			a, b = Mock(), Mock()
			srv.process_request(a, None)
			a.settimeout.assert_called_once_with(server.SOCKET_TIMEOUT)
			srv.process_request(b, None)
			b.close.assert_called_once()
			self.assertEqual(start.call_count, 1)
			with patch.object(server.time, "monotonic", return_value=float("inf")):
				srv.service_actions()
			a.shutdown.assert_called_once_with(socket.SHUT_RD)
			srv._finished(a)
			start.side_effect = OSError
			with self.assertRaises(OSError):
				srv.process_request(Mock(), None)
			self.assertFalse(srv._active)

	def test_index(self):
		"""Oversized index output and occupied workers cannot queue more work."""
		def emit(*args, **kw):
			"""Simulate output one byte larger than the configured cap."""
			kw["stdout"].write(b"{} ")

		with patch.object(routes, "_INDEX_BYTES", 2), patch.object(routes.subprocess, "run", side_effect=emit) as run:
			with self.assertRaisesRegex(api_core.ApiError, "too large"):
				routes._index_call("code", "query")
			with patch.object(routes, "_INDEX_WORKERS", threading.Semaphore(0)):
				with self.assertRaisesRegex(api_core.ApiError, "busy"):
					routes._index_call("code", "query")
			self.assertEqual(run.call_count, 1)

	def test_delivery(self):
		"""Responses never hold the mutation lock. A failed flush still completes a reserved transition once."""
		for action in ("restart", "shutdown", None):
			lock = threading.Lock()
			ctx = dict(write_lock=lock, restarting=threading.Event(), shutting_down=threading.Event())
			h = Mock(path="/api/v2/test", headers={}, wfile=Mock())
			def mutate(call_ctx, body):
				"""Reserve the requested action under the shared lock."""
				self.assertTrue(lock.locked())
				call_ctx["after"] = action
				return 202, {}

			def deliver(body):
				"""Observe the reservation during a stalled write."""
				self.assertFalse(lock.locked())
				self.assertEqual(ctx["restarting"].is_set(), bool(action))
				self.assertEqual(ctx["shutting_down"].is_set(), action == "shutdown")
				h.server.shutdown.assert_not_called()

			h.wfile.write.side_effect = deliver
			h.wfile.flush.side_effect = BrokenPipeError
			with patch.object(routes, "_match", return_value=(mutate, ())), patch.object(api_core, "_invalidate"):
				routes.handle(h, "POST", ctx)
				h.send_response.assert_called_once_with(202)
				self.assertEqual(h.server.shutdown.call_count, int(bool(action)))
				h.wfile.write.side_effect = None
				routes.handle(h, "POST", ctx)
				h.send_response.assert_called_with(409 if action else 202)


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1], verbosity=2)
