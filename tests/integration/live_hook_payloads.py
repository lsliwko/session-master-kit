"""Live scenarios for test-kit-hook-payloads.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-hook-payloads")
HOOKS = base.HOOKS
LIMIT = base.LIMIT
PAYLOADS = base.PAYLOADS
run = base.run
ThreadPoolExecutor = base.ThreadPoolExecutor
DENIES = base.DENIES


class HookPayloads(base.HookPayloads):
	"""Check hook responses and latency across the payload matrix."""
	@classmethod
	def setUpClass(cls):
		"""Run the whole hook x payload matrix once, in parallel."""
		jobs = [(h, p) for h in HOOKS for p in PAYLOADS]
		with ThreadPoolExecutor(6) as ex:
			cls.results = dict(zip([(h[0], p[0]) for h, p in jobs], ex.map(lambda hp: run(hp[0][1], hp[1][1]), jobs)))

	def test_exit_zero_no_traceback_no_deny(self):
		"""Check: all hook x payload combinations exit 0 without a traceback or a deny decision."""
		bad = []
		for (hook, pname), (rc, out, err, sec) in sorted(self.results.items()):
			if (hook, pname) in DENIES:	# a brief without the hard-rules text is blocked on purpose: exit 2 and a clean reason
				if rc != 2 or "Traceback" in err:
					bad.append("%s / %s: expected a clean block, got exit %s: %s" % (hook, pname, rc, err[-200:].strip()))
				continue
			if rc != 0:
				bad.append("%s / %s: exit %s: %s" % (hook, pname, rc, (err or out)[-200:].strip()))
			elif "Traceback" in err or "Traceback" in out:
				bad.append("%s / %s: traceback: %s" % (hook, pname, err[-300:].strip()))
			elif '"deny"' in out or '"block"' in out or "BLOCKED" in out:
				bad.append("%s / %s: deny/block printed: %s" % (hook, pname, out[:200]))
		self.assertEqual(bad, [], "\n" + "\n".join(bad))

	def test_fast(self):
		"""Check: no hook takes longer than the limit, also for the 5 MB payload. The matrix runs six at once, so a slow one is measured again alone."""
		argv, data = dict(HOOKS), dict(PAYLOADS)
		again = {(h, p): run(argv[h], data[p])[3] for (h, p), res in sorted(self.results.items()) if res[3] > LIMIT}
		slow = ["%s / %s: %.1f s" % (h, p, s) for (h, p), s in again.items() if s > LIMIT]
		self.assertEqual(slow, [], "\n" + "\n".join(slow))


if __name__ == "__main__":
	cases.run(HookPayloads)
