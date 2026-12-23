"""The dashboard as a service of the master (smk.session.services): state from its ownership record, start and stop through kit_cli.py.

The entry file hands SERVICE to the session layer through smk.base.signals, so the session code never imports the dashboard."""
import os
import subprocess
import sys

from smk.base import platform_compat as PC
from smk.dashboard import ownership
from smk.session import home
from smk.session import services
from smk.session.home import P

_PORT = {}	# the port of the dashboard a take-over stopped, for the start that follows


def _state_dir():
	"""The kit state folder that holds the dashboard records."""
	return home.KIT_STATE


def check():
	"""State of this project's dashboard (port and owner from its record)."""
	state, records = _state_dir(), ownership.records(*ownership.folders(home.KIT_DIR))
	script = os.path.join(home.KIT_DIR, "dashboard.py")
	found = ownership.find(home.KIT_DIR, home.PROJECT)
	if found:
		rec = next((r for port, path in records if port == found[0] for r in [ownership.read(path)] if r and r.get("pid") == found[1]), {})
		return {"state": "alive", "pid": found[1], "port": found[0], "owner": rec.get("owner"), "detail": "port %d" % found[0]}
	for port, path in records:
		rec = ownership.read(path)
		if ownership.state_of(rec, port, home.PROJECT, script) != "dead":
			return {"state": "unknown", "pid": (rec or {}).get("pid"), "port": port, "detail": "port %d not confirmed" % port}
	shared = ownership.find_shared(home.PROJECT, P)
	if shared:
		return {"state": "foreign", "pid": shared[1], "port": shared[0], "detail": "the dashboard of another project on port %d" % shared[0]}
	if os.path.exists(os.path.join(state, "dashboard.stopped")):
		return {"state": "stopped", "detail": "dashboard --stop"}
	return {"state": "dead"}


def _last_port():
	"""The port this project's dashboard last served on, or None."""
	try:
		with open(os.path.join(home.STATE, "dashboard-port"), encoding="utf-8") as f:
			port = int(f.read().strip())
		return port if 1 <= port <= 65535 else None
	except (OSError, ValueError):
		return None


def _kit_cli(env, *args, command="dashboard", extra=()):
	"""Run kit_cli.py COMMAND ARGS for this project with ENV; raise OSError on failure."""
	r = subprocess.run([sys.executable, "-I", os.path.join(home.KIT_DIR, "kit_cli.py"), command, *args, *extra, "--dir", home.PROJECT], env=env,
	                   stdin=subprocess.DEVNULL, capture_output=True, timeout=services.START_TIMEOUT, **PC.text_kwargs())
	if r.returncode:
		raise OSError(" ".join((r.stdout + r.stderr).split()) or "exit %d" % r.returncode)


def start(env):
	"""Start the SMK server (dashboard + API) detached on its last port, with ENV; the attempt writes a start log."""
	port = _PORT.get("port") or _last_port()
	_kit_cli(env, *(["--port", str(port)] if port else []), command="server", extra=("--start", "--quiet", "--reason", "master service"))


def stop():
	"""Stop the dashboard for a restart (no stop-on-purpose marker); its port is kept for the start that follows."""
	st = check()
	_PORT["port"] = st.get("port")
	_kit_cli(P.service_env(), "--stop", "--takeover", *(["--port", str(st["port"])] if st.get("port") else []))


def used():
	"""The project uses its dashboard once one has served (remembered port) or a record exists."""
	return os.path.exists(os.path.join(home.STATE, "dashboard-port")) or bool(ownership.records(*ownership.folders(home.KIT_DIR)))


SERVICE = services.Service("dashboard", check, start, stop, used)
