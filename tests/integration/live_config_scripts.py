"""Live scenarios for test-kit-config-scripts.py. Run via integration/run.py."""
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-config-scripts")
socket = base.socket
urllib = base.urllib


free_port = tkit.free_port

class ShellScripts(base.ShellScripts):
	"""Start and stop the dashboard through the shell wrapper."""
	def test_dashboard_starts_and_stops(self):
		"""dashboard.sh starts the server detached on a free port, prints the URL, and --stop ends it."""
		port = free_port()
		r = self.script("dashboard.sh", "--dir", self.proj, "--port", str(port))
		self.addCleanup(self.script, "dashboard.sh", "--dir", self.proj, "--port", str(port), "--stop")
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertIn("http://127.0.0.1:%d/" % port, r.stdout)
		with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=10) as resp:
			self.assertEqual(resp.status, 200)
		again = self.script("dashboard.sh", "--dir", self.proj, "--port", str(port))
		self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
		self.assertIn("dashboard already running", again.stdout)
		self.assertIn("http://127.0.0.1:%d/" % port, again.stdout)
		stop = self.script("dashboard.sh", "--dir", self.proj, "--port", str(port), "--stop")
		self.assertEqual(stop.returncode, 0, stop.stdout + stop.stderr)
		import time
		for _ in range(50):
			with socket.socket() as s:
				s.settimeout(0.3)
				if s.connect_ex(("127.0.0.1", port)) != 0:
					return
			time.sleep(0.2)
		self.fail("dashboard still listening after --stop")


if __name__ == "__main__":
	cases.run(ShellScripts)
