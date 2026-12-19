"""Check hook deadlines and concurrent updates to locked state files."""
import os
import sys
import time
import types
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-state-files")
PC = base.PC
SF, put, get = base.SF, base.put, base.get
compact = cases.fixture("test-kit-compact")
T, ON, P = compact.T, compact.ON, compact.P


class Lock(base.Lock):
	"""Exercise native file locks and contention on supported systems."""
	def check(self):
		"""Only the deadline needs a real elapsed-time check."""
		self.held()
		with mock.patch.object(SF, "HOOK_WAIT", 0.1):
			start = time.monotonic()
			SF.update_json(self.path, lambda d: {"a": 1}, hook=True)
			self.assertLess(time.monotonic() - start, 2)

	def test_native_deadline(self):
		"""The real lock of this system."""
		self.check()

	def test_windows_deadline(self):
		"""The same rules with the Windows branch: msvcrt.locking refuses a byte that another open file holds."""
		owners = {}

		def locking(fd, mode, nbytes):
			"""Fake msvcrt.locking on inode level; a closed owner has lost its lock."""
			st = os.fstat(fd)
			key = (st.st_dev, st.st_ino)
			if mode == fake.LK_UNLCK:
				owners.pop(key, None)
				return
			owner = owners.get(key)
			if owner is not None and not owner.closed:
				raise OSError(36, "deadlock avoided")
			owners[key] = files[fd]

		fake = types.SimpleNamespace(LK_LOCK=1, LK_NBLCK=2, LK_RLCK=3, LK_NBRLCK=4, LK_UNLCK=0, locking=locking)
		files, real = {}, PC.lock_try

		def lock_try(f):
			"""Remember the file object of the descriptor, then run the real function."""
			files[f.fileno()] = f
			return real(f)

		with mock.patch.dict(sys.modules, {"msvcrt": fake}), mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC, "lock_try", lock_try):
			self.assertTrue(PC.is_windows())
			self.check()
		self.assertTrue(owners, "the fake msvcrt was not used")


class ApplyLimits(compact.ApplyLimits):
	"""Verify that concurrent tuning and explicit writes preserve both limits."""
	def test_recompute_and_apply_in_parallel(self):
		"""run_tune and apply_limits from several threads never lose the applied limit (state file lock)."""
		import threading
		errors = []

		def recompute():
			"""Recompute the limits 8 times."""
			try:
				for _ in range(8):
					T.run_tune(self.st, ON, P)
			except Exception as ex:
				errors.append(ex)

		def apply():
			"""Apply a limit of each model 8 times."""
			try:
				for i in range(8):
					T.apply_limits(self.st, ON, self.OPUS, 200000 + i * 1000, 150000, P.write_atomic)
					T.apply_limits(self.st, ON, self.SONNET, 160000 + i * 1000, 120000, P.write_atomic)
			except Exception as ex:
				errors.append(ex)
		threads = [threading.Thread(target=recompute), threading.Thread(target=recompute), threading.Thread(target=apply)]
		for t in threads:
			t.start()
		for t in threads:
			t.join()
		self.assertEqual(errors, [])
		self.assertEqual((T.applied_limits(self.st, self.OPUS), T.applied_limits(self.st, self.SONNET)), ((150000, 207000), (120000, 167000)))


if __name__ == "__main__":
	cases.run(Lock, ApplyLimits)
