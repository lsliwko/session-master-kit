"""Verify a loopback dashboard restart with a real on-disk edit, in a disposable kit."""
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)


def wait_for_server(origin, previous=None):
	"""Poll ORIGIN until the dashboard answers (with a server id different from PREVIOUS); return its server id."""
	for _ in range(100):
		try:
			with urllib.request.urlopen(origin + "/api/server-id", timeout=1) as response:
				current = json.load(response)["server_id"]
			if current and current != previous:
				return current
		except OSError:
			pass
		time.sleep(.1)
	raise AssertionError("no new dashboard listener")


def restart(origin, server_id, expected):
	"""POST /api/v2/server/restart for SERVER_ID and check the EXPECTED status."""
	request = urllib.request.Request(origin + "/api/v2/server/restart", json.dumps({"server_id": server_id}).encode(),
	                                 {"Content-Type": "application/json", "Origin": origin})
	try:
		with urllib.request.urlopen(request, timeout=35) as response:
			status = response.status
	except urllib.error.HTTPError as error:
		status = error.code
		error.close()
	assert status == expected, (status, expected)


def stop_restarted(kit, port, first):
	"""Windows: a restart leaves a new process (a child of the ended FIRST one); stop it, so that nothing uses the project folder."""
	try:
		pid = int((kit / ".state" / ("dashboard-%d.pid" % port)).read_text(encoding="utf-8").split()[0])
	except (OSError, ValueError, IndexError):
		return
	if pid != first and tkit.signal_fixture(pid, signal.SIGTERM, str(kit / "dashboard.py")):
		time.sleep(2)	# Windows frees the working folder of an ended process a moment later


with tempfile.TemporaryDirectory() as project:
	os.environ["SESSION_MASTER_STATE_ROOT"] = os.path.join(project, "state-root")	# the dashboard creates its state folder here
	kit = Path(project) / "session-master-kit"
	shutil.copytree(Path(sys.argv[1]) / "session-master-kit", kit, ignore=shutil.ignore_patterns(".state", "__pycache__"))
	script = kit / "dashboard.py"
	source = script.read_text(encoding="utf-8")
	with socket.socket() as sock:
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
	origin = "http://127.0.0.1:%d" % port
	command = [sys.executable, "-I", str(script)]
	for flag in ("--help", "--json", "--once"):	# the startup check of a restart; --once comes from servers of kit 10.10.0 or older
		subprocess.run(command + [flag], cwd=project, timeout=60, check=True, stdout=subprocess.DEVNULL)
	with subprocess.Popen(command + ["--port", str(port)], cwd=project, stderr=subprocess.DEVNULL) as server:
		try:
			current = wait_for_server(origin)
			restart(origin, "stale", 409)
			script.write_text(source + "\ninvalid syntax!\n", encoding="utf-8")
			restart(origin, current, 503)
			assert wait_for_server(origin) == current
			script.write_text(source, encoding="utf-8")
			template = kit / "assets/v2/index.html"
			template.write_text(template.read_text(encoding="utf-8").replace("Reset layout</button>", "Edit loaded</button>"), encoding="utf-8")
			restart(origin, current, 202)
			wait_for_server(origin, current)
			with urllib.request.urlopen(origin + "/", timeout=30) as page:
				body = page.read()
			assert b'Edit loaded</button>' in body
		finally:
			server.terminate()
			server.wait(timeout=10)
			stop_restarted(kit, port, server.pid)
