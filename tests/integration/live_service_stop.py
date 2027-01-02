"""Live stop scenario for test-kit-services.py. Run via integration/run.py."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-services")
json = base.json
Path = base.Path
time = base.time


class Services(base.Services):
	"""Check the stop marker against a live service and a reused process ID."""

	def test_marker_and_reused_number(self):
		"""Only the marker is created. The service exits and a reused pid cannot authorize a stop."""
		self.claim()
		pid = self.fake_rec()["pid"]
		marker = Path(self.P, ".smk", "noservices")
		marker.parent.mkdir(exist_ok=True)
		marker.touch()
		end = time.monotonic() + 6
		while self.alive(pid) and time.monotonic() < end:
			time.sleep(.05)
		self.assertFalse(self.alive(pid))
		record = Path(self.state, "services.json")
		rows = json.loads(record.read_bytes())
		rows["fake"].update(pid=self.old.pid, lstart="previous incarnation")
		record.write_text(json.dumps(rows))
		self.put_fake(pid=self.old.pid, owner=rows["fake"]["owner"])
		code, out = self.run_k("emergency", "stop")
		self.assertNotEqual(code, 0, out)
		self.assertIn("left alone", out)
		self.assertTrue(self.alive(self.old.pid))


if __name__ == "__main__":
	cases.run(Services)
