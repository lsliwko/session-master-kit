"""Live scenarios for test-kit-state-recovery-atomic-writes-and-tokens.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-state-recovery-atomic-writes-and-tokens")
KIT = base.KIT
load = base.load
time = base.time
tearDownModule = base.tearDownModule


class QuotaAndHooks(base.QuotaAndHooks):
	"""Check the prompt hook time limit."""
	def test_prompt_hook_time_box(self):
		"""A slow or failing hook step returns None after at most its time limit, a fast one returns its result."""
		hook = load("kit1081_mch", os.path.join(KIT, "main-context-hook.py"))
		t = time.time()
		self.assertIsNone(hook._time_boxed(lambda: time.sleep(3) or "late", 0.2))
		self.assertLess(time.time() - t, 2)
		self.assertEqual(hook._time_boxed(lambda: "fast", 2), "fast")
		self.assertIsNone(hook._time_boxed(lambda: 1 / 0, 2))


if __name__ == "__main__":
	cases.run(QuotaAndHooks)
