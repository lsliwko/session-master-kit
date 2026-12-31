"""Live scenarios for test-kit-master-lock-edge.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-master-lock-edge")
LEASE = base.LEASE
M = base.M
time = base.time
tearDownModule = base.tearDownModule


class Leases(base.Leases):
	"""Check heartbeat renewal while holding the master lease."""
	def test_context_manager_heartbeats(self):
		"""`with lease(...)` holds the lease inside the block, the heartbeat thread refreshes it, the file is gone afterwards."""
		with M.lease(LEASE, ttl=0.3, holder="cm"):
			t0 = self._hb()
			deadline = time.monotonic() + 10
			while self._hb() <= t0 and time.monotonic() < deadline:
				time.sleep(0.02)
			self.assertGreater(self._hb(), t0)
		self.assertFalse(os.path.exists(LEASE))


if __name__ == "__main__":
	cases.run(Leases)
