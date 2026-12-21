"""Keep-awake process of the master session."""
import os
import subprocess
import time

from smk.session import home
from smk.session import locking
from smk.session import processes
from smk.base import platform_compat as PC
open = PC.text_open  # text files are UTF-8 on every OS


CAFFEINE = os.path.join(home.STATE_DIR, "caffeine.json")
# commands that mean "work is going on": each one keeps the Mac awake for the next hour (the master session manages caffeine)
CAFFEINE_ACTIONS = ("claim", "agent-add", "proc-add", "after-demo", "brief", "proc-wait", "post")


def caffeine(minutes=60, quiet=False):
	"""(Re)start ONE detached keep-awake process owned by the master for MINUTES from now (0 = stop). each OS uses its own keep-awake tool (see platform_compat.py); no tool = no-op.
	Never shortens a longer keep-awake the master already holds."""
	argv = processes.keepawake_argv(max(1, int(minutes * 60)))
	if not argv:
		return
	os.makedirs(home.STATE_DIR, exist_ok=True)
	with open(CAFFEINE + ".lock", "a+") as g:	# one keep-awake process even when sessions call this at the same time
		locking.lock_ex(g)
		_caffeine_locked(argv, minutes, quiet)


def _caffeine_locked(argv, minutes, quiet):
	"""Body of caffeine(), run under the caffeine lock: reuse a running keep-awake that covers MINUTES, else restart it."""
	st = locking.read_json(CAFFEINE, {})
	pid, until = st.get("pid"), st.get("until", 0)
	running = processes.keepawake_alive(pid, st.get("lstart"))
	want = time.time() + minutes * 60
	if minutes and running and until >= want - 120:	# already covers the next MINUTES (2 min slack: no restart on every call)
		return
	if running:
		try:
			processes.terminate(pid)
		except Exception:
			pass
	if not minutes:
		locking.write_json(CAFFEINE, {})
		if not quiet:
			print("caffeine: stopped")
		return
	if "-c" in argv:	# a Python child: the process list shows the project it belongs to
		argv = argv + [home.PROJECT]
	p = subprocess.Popen(argv, **processes.detach_kwargs(), env=home.P.service_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	locking.write_json(CAFFEINE, {"pid": p.pid, "lstart": processes.proc_start_time(p.pid), "until": want})
	if not quiet:
		print(f"caffeine: machine kept awake until {time.strftime('%H:%M', time.localtime(want))} (pid {p.pid})")


def caffeine_status():
	"""Print whether the keep-awake process is on and until when."""
	st = locking.read_json(CAFFEINE, {})
	if st.get("until", 0) > time.time():
		print(f"caffeine: on until {time.strftime('%H:%M', time.localtime(st['until']))} (pid {st.get('pid')})")
	else:
		print("caffeine: off")
