"""Non-blocking Windows byte-range locks."""
import os
from pathlib import Path
import sys
import tempfile
import unittest


class Locks(unittest.TestCase):
	"""Exercise Windows locks without starting a second process."""

	@unittest.skipUnless(os.name == "nt", "requires Windows byte-range locks")
	def test_windows_locks(self):
		"""A second handle can acquire the byte only after release."""
		sys.dont_write_bytecode = True
		kit = str(Path(__file__).resolve().parents[2] / "session-master-kit")
		sys.path.insert(0, kit)
		self.addCleanup(sys.path.remove, kit)
		from smk.base import platform_compat as pc
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, "x.lock")
			with open(path, "a+") as handle, open(path, "a+") as holder:
				self.assertTrue(pc.lock_try(holder))
				try:
					self.assertFalse(pc.lock_try(handle))
				finally:
					pc.lock_un(holder)
				self.assertTrue(pc.lock_try(handle))
				pc.lock_un(handle)
