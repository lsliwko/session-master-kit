"""Tasks panel version: values which only the clock moves never send the panel again, real changes do. Synthetic panel, no server."""
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
import dashfix as F
from dash_request import Client


def panel(elapsed, *, note="", beat=1.0, state="in_progress"):
	"""A tasks panel as the server builds it, ELAPSED seconds into a running task, with its copy under one project."""
	row = dict(id=1, state=state, note=note, elapsed_seconds=elapsed, remaining_seconds=600 - elapsed, eta_epoch=None,
	           view={"parts": ["Elapsed %ss" % elapsed]}, times={"total": "%ss" % elapsed})
	loop = dict(label="4", observed={"state": "running", "late": False, "beat_age": beat, "beat_text": "%ss" % beat},
	            recurring=[{"id": "r", "state": "on", "next": 100 + beat, "next_text": "now %s" % beat}])
	own = dict(open=[dict(row)], task_loop=loop)
	return dict(open=[row], recent_done=[], task_loop=loop, verification={"last_verified": 50 + beat, "stale": False}, by_project={"p": own})


class PanelClock(unittest.TestCase):
	"""One /panels read per step, with the panel data replaced."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture environment so the dashboard modules import like in the other dashboard tests."""
		F.build()
		os.environ.update(F.ENV)
		Client(F.KIT)
		global api_core, api_reads, api_views
		from smk.dashboard import api_core, api_reads, api_views

	def read(self, data, known=None):
		"""(the tasks entry of one panel read, the number of full encodings of the panel)."""
		encoded = []
		real = api_core.encode_json

		def counting(value):
			if value is data:
				encoded.append(value)
			return real(value)

		query = {"ids": ["tasks"], **({"known": ["tasks=" + known]} if known else {})}
		with patch.object(api_reads, "_panel_snapshot", return_value={}), patch.object(api_views, "panel_data", return_value=data), \
				patch.object(api_core, "encode_json", counting):
			self.answer = api_reads.get_panels({}, query)
			return self.answer["panels"]["tasks"], len(encoded)

	def test_time_alone_sends_no_panel(self):
		"""The answer is "unchanged" with the clock values only, and the panel is not encoded for it."""
		first, _ = self.read(panel(10))
		later, encodings = self.read(panel(70, beat=9.0), first["version"])
		self.assertTrue(later["unchanged"])
		self.assertNotIn("data", later)
		self.assertEqual(encodings, 0)
		clock = later["clock"]
		self.assertEqual(clock["rows"][1]["view"], {"parts": ["Elapsed 70s"]})
		self.assertEqual(clock["by_project"]["p"]["rows"][1]["elapsed_seconds"], 70)
		self.assertEqual((clock["observed"]["beat_text"], clock["recurring"]["r"]["next_text"], clock["verified"]), ("9.0s", "now 9.0", 59.0))

	def test_real_changes_send_the_panel(self):
		"""A note, a state or a late loop change the version at once; the data sent is whole."""
		first, _ = self.read(panel(10))
		for data in (panel(10, note="step 2"), panel(10, state="review")):
			expected = json.loads(json.dumps(data))
			self.read(data, first["version"])
			self.assertEqual(json.loads(self.answer.encode())["panels"]["tasks"]["data"], expected)	# the bytes that are sent
		late = panel(10)
		late["task_loop"]["observed"]["late"] = True
		self.assertIn("data", self.read(late, first["version"])[0])

	def test_page_puts_the_clock_into_its_rows(self):
		"""The page's applyClock updates the held rows of all projects and of one; skipped without node."""
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		app = Path(__file__).resolve().parents[2] / "session-master-kit" / "assets" / "v2" / "app.js"
		source = app.read_text(encoding="utf-8")
		method = source[source.index("      applyClock(key, clock) {"):source.index("      async loadBatch(")]
		script = ("const page = {panels: {k: {data: {open: [{id: 1, title: 't', elapsed_seconds: 1}], by_project: {p: {open: [{id: 1}]}}}}}, receivedAt: {}," + method + "};"
		          "page.applyClock('k', {rows: {1: {elapsed_seconds: 9}}, by_project: {p: {rows: {1: {elapsed_seconds: 8}}}}});"
		          "const d = page.panels.k.data; console.log(d.open[0].title, d.open[0].elapsed_seconds, d.by_project.p.open[0].elapsed_seconds, page.receivedAt.k > 0)")
		done = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=300)
		self.assertEqual(done.stdout.split(), ["t", "9", "8", "true"], done.stderr)


if __name__ == "__main__":
	unittest.main(failfast=True)
