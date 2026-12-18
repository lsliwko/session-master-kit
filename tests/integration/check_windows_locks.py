"""Exercise Windows lock ownership across a process exit under the integration deadline."""
import os
import subprocess
import sys

import itlib
from smk.base import platform_compat as pc


def windows_locks():
	"""A child holds the byte until its input closes, then the parent acquires it."""
	if not pc.is_windows():
		raise itlib.Skip("requires Windows byte-range locks")
	path = os.path.join(itlib.TMP, "x.lock")
	code = ("import sys; sys.path.insert(0, sys.argv[1]); from smk.base import platform_compat as pc; "
	        "f=open(sys.argv[2], 'a+'); pc.lock_ex(f); print('held', flush=True); sys.stdin.read()")
	with open(path, "a+") as handle:
		with itlib.spawn([sys.executable, "-I", "-B", "-c", code, itlib.KIT, path],
		                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as holder:
			assert holder.stdout.readline().strip() == "held", "child failed to acquire lock"
			assert not pc.lock_try(handle), "acquired a held byte"
		assert holder.returncode == 0, holder.returncode
		assert pc.lock_try(handle), "lock was not released on exit"
		pc.lock_un(handle)
	return "exclusive until the child exits"


CHECKS = [("windows_locks", itlib.wrap(windows_locks))]
