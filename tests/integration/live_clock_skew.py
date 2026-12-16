"""Live scenarios for test-kit-clock-skew.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-clock-skew")
SKEWS = base.SKEWS
TMP = base.TMP
child = base.child


class Skew(base.Skew):
	"""Check lease acquisition and renewal with skewed clocks."""
	def test_lease_acquire_and_heartbeat_under_skew(self):
		"""Acquire, heartbeat and release of a lease work with the clock stepped back or forward; the heartbeat follows the skewed clock."""
		for name, skew in SKEWS:
			path = os.path.join(TMP, "acq-%d.lease" % int(skew))
			r = child("with M.lease(%r, 3, 'skew', timeout=20) as tok:\n    time.sleep(1.5)\n    print(abs(M._lease_read(%r)['heartbeat'] - time.time()) < 5)\n" % (path, path), skew)
			self.assertEqual(r.returncode, 0, r.stderr)
			self.assertEqual(r.stdout.strip(), "True", name)
			self.assertFalse(os.path.exists(path), "lease left behind after the block (%s)" % name)


if __name__ == "__main__":
	cases.run(Skew)
