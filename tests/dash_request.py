"""Socket-free request adapter for tests of the dashboard API."""
import io
import json
import os
import sys
from unittest.mock import patch
from types import SimpleNamespace


class Client:
	"""Run the production dispatcher against an in-memory request and response."""

	def __init__(self, kit):
		"""Load the dashboard after the fixture environment has been set."""
		sys.path.insert(0, kit)
		import dashboard
		from smk.dashboard import actions_questions
		self.writers, actions_questions.WRITE_TIMEOUT = actions_questions, 86400	# a test waits for its writer, however slow the machine
		self.api = dashboard._load("dashboard_api_v2")
		# Capture the real handler before serve() binds a socket or starts any threads.
		with patch.object(dashboard, "_load", return_value=self.api), \
		     patch.object(dashboard, "_bind_server", side_effect=StopIteration) as bind:
			try:
				dashboard.serve(port=8000)
			except StopIteration:
				self.handler = bind.call_args[0][0]

	def request(self, method, path, headers=None, data=b""):
		"""Return the status, headers and unmodified response bytes."""
		resp = {}
		h = object.__new__(self.handler)
		h.server = SimpleNamespace(server_port=8000, shutdown=lambda: None)
		h.path, h.rfile, h.wfile = path, io.BytesIO(data), io.BytesIO()
		h.headers = {"Host": "127.0.0.1:8000", "Content-Length": str(len(data))}
		h.headers.update(headers or {})
		h.send_response = lambda code: setattr(h, "status", code)
		h.send_header = resp.__setitem__
		h.end_headers = lambda: None
		# The dashboard normally asks installed providers for their available models.
		with patch.object(self.api.D.P.PC, "find_program", return_value=None):
			getattr(h, "do_" + method)()
		if method != "GET": self.writers.writers_done()	# the lists and the inbox notice of a question follow its answer
		return h.status, resp, h.wfile.getvalue()


if __name__ == "__main__":
	status, headers, body = Client(sys.argv[1]).request("GET", sys.argv[2], json.loads(sys.argv[3]))
	sys.stdout.buffer.write(json.dumps([status, headers]).encode() + b"\n" + body)
