"""Keep awake: holds one keep-awake process while work runs (`master.py keep-awake [MINUTES|stop|status]`).

Install: copy this file to session-master-kit/plugins/keep_awake.py. Optional config in session-master-kit/session-master-config.json:
  "plugins": {"keep_awake": {"minutes": 60, "on_events": ["agent_add", "proc_add"]}}
macOS: `caffeinate -dimsu -t SECONDS`; Linux: `systemd-inhibit --what=idle:sleep sleep SECONDS`; Windows: a Python child that calls
SetThreadExecutionState. Systems without such a tool: the command reports "unsupported" and does nothing.
State: <state dir>/plugins/keep_awake/keep-awake.json ({"pid", "until"}). Events in "on_events" (default agent_add, proc_add) extend it.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time

version = "1.0.0"
requires = ">=9.10"

_WIN = ("import ctypes,time;ctypes.windll.kernel32.SetThreadExecutionState(0x80000000|0x1|0x2);time.sleep(%d)")


def _argv(seconds):
	"""Return the platform command that keeps the machine awake for SECONDS."""
	if sys.platform == "darwin" and shutil.which("caffeinate"):
		return ["caffeinate", "-dimsu", "-t", str(seconds)]
	if sys.platform.startswith("linux") and shutil.which("systemd-inhibit"):
		return ["systemd-inhibit", "--what=idle:sleep", "--why=session-master keep-awake", "sleep", str(seconds)]
	if sys.platform == "win32":
		return [sys.executable, "-c", _WIN % seconds]
	return None


def _alive(pid):
	"""Return True when process PID is running."""
	if not pid:
		return False
	if sys.platform == "win32":
		r = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
		return str(pid) in r.stdout.decode("utf-8", "replace")
	try:
		os.kill(pid, 0)
		return True
	except OSError:
		return False


def _detach():
	"""Return the Popen options that detach the child process."""
	if sys.platform == "win32":
		return {"creationflags": 0x00000008 | 0x00000200}	# DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
	return {"start_new_session": True}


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
			try:
				if sys.platform == "win32":
					subprocess.run(["taskkill", "/PID", str(st["pid"]), "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
				else:
					os.kill(st["pid"], signal.SIGTERM)
			except OSError:
				pass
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
