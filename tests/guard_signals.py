"""Run one test script with os.kill restricted to its live subprocesses."""
import operator
import os
import runpy
import subprocess
import sys
import weakref


def install():
	"""Track actual Popen instances so a mock or a reused PID cannot authorize a signal."""
	children = weakref.WeakValueDictionary()
	getpid = os.getpid  # a test that patches os.getpid must not change who owns the children
	owner = getpid()
	start = subprocess.Popen.__init__
	send = os.kill

	def remember(proc, *args, **kwargs):
		"""Register only successfully started children."""
		start(proc, *args, **kwargs)
		children[proc.pid] = proc

	def guarded_kill(pid, sig):
		"""Never forward a group signal, a foreign PID or a PID whose child has exited."""
		pid, sig = operator.index(pid), operator.index(sig)
		if sig == 0 and pid > 0 and os.name == "posix":
			os.getpgid(pid)  # existence probe without a signal, including for the runner
			return
		proc = children.get(pid)
		if pid <= 0 or getpid() != owner or proc is None or proc.poll() is not None:
			raise AssertionError("refusing os.kill(%d, %d): not a live test child" % (pid, sig))
		return send(pid, sig)

	subprocess.Popen.__init__ = remember
	os.kill = guarded_kill


if __name__ == "__main__":
	install()
	del sys.argv[0]
	runpy.run_path(sys.argv[0], run_name="__main__")
