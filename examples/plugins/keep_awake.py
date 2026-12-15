"""Keep awake: holds one keep-awake process while work runs (`master.py keep-awake [MINUTES|stop|status]`).

Install: copy this file to session-master-kit/plugins/keep_awake.py. Optional config in session-master-kit/session-master-config.json:
  "plugins": {"keep_awake": {"minutes": 60, "on_events": ["agent_add", "proc_add"]}}
macOS and Windows: a Python child that holds the OS no-idle-sleep request (see platform_compat.py). Other systems: the command reports "unsupported" and does nothing. No external program is started.
State: <state dir>/plugins/keep_awake/keep-awake.json ({"pid", "until"}). Events in "on_events" (default agent_add, proc_add) extend it.
"""
import json
import os
import signal
import subprocess
import sys
import time

version = "1.0.0"
requires = ">=9.10"

def _pc():
	"""The shared platform_compat module (loaded by master.py; loaded from the kit folder when run on its own)."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util
		kit = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
		spec = importlib.util.spec_from_file_location("smk_platform_compat", os.path.join(kit, "platform_compat.py"))
		mod = importlib.util.module_from_spec(spec)
		sys.modules["smk_platform_compat"] = mod
		spec.loader.exec_module(mod)
	return mod


def _argv(seconds):
	"""Return the platform command (a Python child) that keeps the machine awake for SECONDS."""
	return _pc().keepawake_python_argv(seconds)


def _alive(pid):
	"""Return True when process PID is running."""
	return _pc().pid_running(pid)


def _detach():
	"""Return the Popen options that detach the child process."""
	return _pc().detach_kwargs_visible()


def register(api):
	"""Register the keep-awake command and hooks."""
	cfg = api.config()
	default_minutes = float(cfg.get("minutes", 60))
	path = api.state_path("keep-awake.json")

	def read():
		"""Return the stored keep-awake state."""
		try:
			with open(path) as f:
				return json.load(f)
		except (OSError, ValueError):
			return {}

	def write(d):
		"""Store the keep-awake state D."""
		with open(path, "w") as f:
			json.dump(d, f)

	def stop():
		"""Stop the running keep-awake process."""
		st = read()
		if _alive(st.get("pid")):
			_pc().stop_process(st["pid"])	# on Windows this terminates the process
		write({})

	def start(minutes):
		"""Start a keep-awake process for MINUTES."""
		argv = _argv(max(1, int(minutes * 60)))
		if not argv:
			write({"unsupported": True})
			return "keep-awake: unsupported on this system (no-op)"
		st = read()
		until = time.time() + minutes * 60
		if _alive(st.get("pid")) and st.get("until", 0) >= until - 120:
			return "keep-awake: already on until %s (pid %s)" % (time.strftime("%H:%M", time.localtime(st["until"])), st["pid"])
		stop()
		p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **_detach())
		write({"pid": p.pid, "until": until})
		api.log("started pid", p.pid, "for", minutes, "min")
		return "keep-awake: on until %s (pid %d)" % (time.strftime("%H:%M", time.localtime(until)), p.pid)

	def status_line():
		"""Return the keep-awake line for the status output."""
		st = read()
		if st.get("until", 0) > time.time() and _alive(st.get("pid")):
			return "keep-awake: on until %s (pid %s)" % (time.strftime("%H:%M", time.localtime(st["until"])), st["pid"])
		return "keep-awake: off" + ("" if _argv(1) else " (unsupported on this system)")

	def command(args):
		"""Run `keep-awake` ARGS: minutes, status or stop."""
		a = args[0] if args else str(default_minutes)
		if a == "status":
			print(status_line())
		elif a == "stop":
			stop()
			print("keep-awake: stopped")
		else:
			try:
				print(start(float(a)))
			except ValueError:
				sys.stderr.write("usage: master.py keep-awake [MINUTES|stop|status]\n")
				return 2
		return 0

	def on_event(payload):
		"""Renew the keep-awake period on a session event."""
		start(default_minutes)

	api.command("keep-awake", command, help="keep the machine awake for MINUTES (default from config), stop, status",
	            args="[MINUTES|stop|status]")
	api.on_claim(status_line)
	api.on_status(status_line)
	for ev in cfg.get("on_events", ["agent_add", "proc_add"]):
		api.on(ev, on_event)
