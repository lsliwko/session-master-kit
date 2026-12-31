"""Exercise Windows lock ownership across a process exit under the integration deadline."""
import os
import subprocess
import sys
import threading
import time
from unittest import mock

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
		with itlib.spawn([sys.executable, "-I", "-B", "-c", code, itlib.KIT, path],
		                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as holder:
			assert holder.stdout.readline().strip() == "held", "child failed to acquire lock"
			got = []
			waiter = threading.Thread(target=lambda: got.append(pc.lock_ex(handle, 30)), daemon=True)
			waiter.start()
			waiter.join(0.7)
			assert not got, "acquired a held byte"
			holder.kill()	# the system frees the byte of a dead process
			waiter.join(100)
			assert got == [True], "the waiter did not get the byte of the killed holder"
		pc.lock_un(handle)
	return "exclusive until the child exits, a waiter gets the byte of a killed one"


def windows_wait():
	"""The wait ends with the release or at its limit, never by asking again and again; afterwards the thread and the file work as before."""
	if not pc.is_windows():
		raise itlib.Skip("requires Windows byte-range locks")
	path = os.path.join(itlib.TMP, "wait.lock")
	with mock.patch.object(pc, "backoff", side_effect=AssertionError("polled")), open(path, "a+") as handle, open(path, "a+") as holder:
		for close in (False, True):
			assert pc.lock_ex(holder, 0), "the free byte was not given"
			start = time.monotonic()
			assert not pc.lock_ex(handle, 0.2), "acquired a held byte"
			assert time.monotonic() - start >= 0.19, "the wait ended before its limit"
			asked, got = threading.Event(), []
			real = pc._wait_windows

			def wait(f, seconds):
				asked.set()
				return real(f, seconds)

			with mock.patch.object(pc, "_wait_windows", wait):
				waiter = threading.Thread(target=lambda: got.append((pc.lock_ex(handle, 30), time.monotonic())), daemon=True)
				waiter.start()
				assert asked.wait(100), "no wait in the system began"
				waiter.join(0.7)	# longer than one slice of the wait
				assert not got, "acquired a held byte"
				freed = time.monotonic()
				holder.close() if close else pc.lock_un(holder)
				waiter.join(100)
			assert got and got[0][0] and got[0][1] >= freed, got
			with open(path, "a+") as third:
				assert not pc.lock_try(third), "a second handle got the held byte"
				handle.seek(1)
				handle.write("record")
				handle.flush()
				pc.lock_un(handle)
				assert pc.lock_try(third), "the byte was not released"
				pc.lock_un(third)
	return "one wait in the system until the release or the limit"


CHECKS = [("windows_locks", itlib.wrap(windows_locks)), ("windows_wait", itlib.wrap(windows_wait))]
