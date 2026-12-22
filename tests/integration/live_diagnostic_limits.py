"""Metadata-only automatic diagnostics using invented secrets and synthetic subprocess pipes."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
project = tempfile.TemporaryDirectory()
os.environ.update(SESSION_MASTER_PROJECT_DIR=project.name, SESSION_MASTER_DIR=project.name, MASTER_NO_PLUGINS="1")

from smk.dashboard import api_core, api_reads, api_routes, metrics_output, restart
from smk.pluginhost import loader

SECRET = "synthetic-canary-5f3bf"
URL = "https://user:%s@example.invalid/path?token=%s" % (SECRET, SECRET)


def pipe(data):
	"""The read end of a real pipe that delivers DATA (the kit reads the raw descriptor)."""
	r, w = os.pipe()

	def send():
		"""Write DATA and close the pipe."""
		with os.fdopen(w, "wb") as f:
			f.write(data)

	threading.Thread(target=send, daemon=True).start()
	return os.fdopen(r, "rb")


class Diagnostics(unittest.TestCase):
	"""Inspect actual output sinks without running any commands."""

	def setUp(self):
		"""Give each plugin its own local state and command log."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name).resolve()
		self.log = self.root / "events.jsonl"
		for change in (patch.object(loader.home, "STATE", str(self.root)),
		               patch.dict(loader.home.CONFIG, plugin_command_log=str(self.log))):
			change.start()
			self.addCleanup(change.stop)
		self.rec = loader._new_plugin_rec("sample", "")
		self.api = loader.PluginAPI(self.rec)

	def test_logs(self):
		"""Arguments, cwd, stderr and callback exceptions stay out of all automatic logs."""
		proc = Mock(pid=42, returncode=1, stdout=pipe(b""), stderr=pipe(SECRET.encode()))
		with patch.object(loader.subprocess, "Popen", side_effect=[proc, OSError(URL)]):
			self.assertEqual(self.api.run([SECRET, URL], cwd=SECRET)["stderr"], SECRET)
			self.assertNotIn(SECRET, str(self.api.run([SECRET])))
			self.api.run(SECRET)
		def failure():
			"""Emit sensitive action output, then raise."""
			print(SECRET)
			print(URL, file=sys.stderr)
			raise RuntimeError(URL)

		err = io.StringIO()
		with contextlib.redirect_stderr(err):
			self.api._act("post", failure)
			loader.plugin_call(self.rec, "on_prompt", Mock(side_effect=RuntimeError(URL)))
		self.assertNotIn(SECRET, err.getvalue())
		self.assertIn("RuntimeError", err.getvalue())
		self.assertEqual(len(self.log.read_text().splitlines()), 3)
		self.assertTrue((self.root / "plugin-errors.jsonl").exists())
		self.assertIn("run ", Path(self.api.state_path("plugin.log")).read_text())
		for path in self.root.rglob("*"):
			if path.is_file():
				self.assertNotIn(SECRET.encode(), path.read_bytes())

	def test_capture(self):
		"""Drain both streams past the cap and mark the bounded files."""
		proc = Mock(pid=42, returncode=0, stdout=pipe(b"x" * 90000), stderr=pipe(b"y" * 90000))
		with patch.object(loader.subprocess, "Popen", return_value=proc), patch.object(loader, "_RUN_BYTES", 8192):
			result = self.api.run(["sample"])
		self.assertTrue(result["ok"])
		for key in ("stdout", "stderr"):
			self.assertLess(len(result[key]), 4200)
			raw = Path(result[key + "_path"]).read_bytes()
			self.assertLess(len(raw), 8300)
			self.assertIn(b"capture limit", raw)

	def test_transcript(self):
		"""Tool arguments, malformed calls, result text and unknown names are private."""
		items = [("tool", "Bash", {"command": SECRET}), ("tool", SECRET, URL), ("tool", "Read", {"url": URL}),
		         ("tool", "Agent", {"prompt": SECRET}), ("result", None, SECRET)]
		with patch.object(metrics_output.metrics_sqlite, "_registry") as registry:
			registry.return_value.record_items.return_value = items
			lines = metrics_output._record_entries({})
		self.assertEqual(len(lines), 5)
		self.assertNotIn(SECRET, str(lines))
		for text in (URL, "Authorization: Bearer " + SECRET, "api_key=" + SECRET):
			self.assertEqual(metrics_output._clip(text, 600), "[redacted]")

	def test_registration(self):
		"""Import and registration failures retain safe validation categories."""
		source = self.root / "sample.py"
		for code, reason in (("raise RuntimeError(%r)" % SECRET, "RuntimeError"),
		                     ("def register(api): api.on(%r, print)" % SECRET, "unknown event"),
		                     ("", "no register(api) function")):
			source.write_text(code, encoding="utf-8")
			rec = loader._new_plugin_rec("sample", str(source))
			loader._load_plugin(rec)
			self.assertEqual(rec["state"], "failed")
			self.assertIn(reason, rec["error"])
			self.assertNotIn(SECRET, rec["error"])

	def test_api(self):
		"""Correlate unexpected errors locally, preserve validation messages and isolate failed panels."""
		h = Mock(path="/api/v2/test", headers={}, wfile=io.BytesIO())
		err = io.StringIO()
		with contextlib.redirect_stderr(err), patch.object(api_routes, "_match", side_effect=ValueError(URL)):
			api_routes.handle(h, "GET", {})
			try:
				raise RuntimeError(URL)
			except RuntimeError:
				restart._handle_server_error(None, None, ("localhost", 1))
		h.send_response.assert_called_once_with(500)
		reply = json.loads(h.wfile.getvalue())
		self.assertNotIn(SECRET, str(reply))
		self.assertIn(reply["error"]["message"].split()[-1].rstrip(")"), err.getvalue())
		with contextlib.redirect_stderr(err), patch.object(api_core, "_live_snapshot", return_value={}), \
		     patch.object(api_core, "_page_assets", return_value=("v", {})), \
		     patch.object(api_reads.api_views, "panel_data", side_effect=[ValueError(URL), {}]):
			data = api_reads.get_panels({}, {"ids": ["tasks,questions"]})
		self.assertNotIn(SECRET, str(data) + err.getvalue())
		self.assertIn("data", data["panels"]["questions"])
		with self.assertRaisesRegex(api_core.ApiError, "limit must"):
			api_reads.get_inbox({}, {"limit": ["0"]})


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1], verbosity=2)
