"""Measure the hook wait against a held state file."""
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


if __name__ == "__main__":
	cases.run(Lock)
