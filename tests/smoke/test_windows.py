"""Real Windows locking across two Python processes."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class Locks(unittest.TestCase):
	"""The file must be exclusive until the child exits."""

	@unittest.skipUnless(os.name == "nt", "requires Windows byte-range locks")
	def test_windows_locks(self):
		"""Use a pipe to hold the lock until the other handle has tried it."""
		kit = str(Path(__file__).resolve().parents[2] / "session-master-kit")
		sys.path.insert(0, kit)
		self.addCleanup(sys.path.remove, kit)
		import platform_compat as pc
		code = ("import sys; sys.path.insert(0, sys.argv[1]); import platform_compat as pc; "
		        "f=open(sys.argv[2], 'a+'); pc.lock_ex(f); print('held', flush=True); sys.stdin.read()")
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, "x.lock")
			with open(path, "a+") as handle:
				with subprocess.Popen([sys.executable, "-I", "-c", code, kit, path],
				                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as holder:
					self.assertEqual(holder.stdout.readline().strip(), "held")
					self.assertFalse(pc.lock_try(handle))
				self.assertEqual(holder.returncode, 0)
				self.assertTrue(pc.lock_try(handle))
				pc.lock_un(handle)
