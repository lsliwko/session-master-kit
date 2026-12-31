"""Verify a loopback dashboard restart with a real on-disk edit, in a disposable kit."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


def wait_for_server(origin, previous=None):
	"""Poll ORIGIN until the dashboard answers (with a server id different from PREVIOUS); return its server id."""
	for _ in range(500):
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
		with urllib.request.urlopen(request, timeout=175) as response:
			status = response.status
	except urllib.error.HTTPError as error:
		status = error.code
		error.close()
	assert status == expected, (status, expected)


def stop_restarted(project, origin):
	"""Shut down the replacement process only when it serves this temporary project."""
	try:
		with urllib.request.urlopen(origin + "/api/v2/meta", timeout=25) as response:
			meta = json.load(response)["data"]
	except OSError:
		return
	assert meta["project_key"] == hashlib.sha256(os.fsencode(os.path.realpath(project))).hexdigest()[:20]
	request = urllib.request.Request(origin + "/api/v2/server/shutdown", json.dumps({"server_id": meta["server_id"]}).encode(),
	                                 {"Content-Type": "application/json", "Origin": origin})
	with urllib.request.urlopen(request, timeout=50) as response:
		assert response.status == 202
	for _ in range(500):
		try:
			with urllib.request.urlopen(origin + "/api/server-id", timeout=1):
				pass
		except OSError:
			return
		time.sleep(.1)
	raise AssertionError("replacement dashboard still listening after shutdown")


def wait_for_guard(kit):
	"""Wait until the guard of the replaced server has ended: it writes into the project until then."""
	sys.path.insert(0, str(kit))
	try:
		from smk.base import platform_compat
	finally:
		sys.path.pop(0)
	path = os.path.realpath(kit / "dashboard.py")
	for _ in range(1500):
		if not any("server-guard" in (row["cmd"] or "") and platform_compat.names_path(row["cmd"], path)
		           for row in platform_compat.list_processes()):
			return
		time.sleep(.1)
	raise AssertionError("the server guard still runs")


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
	for flag in ("--help", "--json", "--once"):	# older servers use --json or --once as a restart check
		subprocess.run(command + [flag], cwd=project, timeout=300, check=True, stdout=subprocess.DEVNULL)
	with subprocess.Popen(command + ["--port", str(port)], cwd=project, stderr=subprocess.DEVNULL) as server:
		try:
			current = wait_for_server(origin)
			restart(origin, "stale", 409)
			script.write_text(source + "\ninvalid syntax!\n", encoding="utf-8")
			restart(origin, current, 503)
			assert wait_for_server(origin) == current
			script.write_text(source, encoding="utf-8")
			api = kit / "dashboard_api_v2.py"
			api_source = api.read_text(encoding="utf-8")
			api.write_text(api_source + '\nraise ImportError("bad API")\n', encoding="utf-8")
			restart(origin, current, 503)
			assert wait_for_server(origin) == current
			api.write_text(api_source, encoding="utf-8")
			# Panel collection is independent of listener readiness.
			snapshot = kit / "smk/dashboard/snapshot.py"
			with snapshot.open("a", encoding="utf-8") as target:
				target.write('\ndef collect_snapshot(live=None, parts=None):\n\traise RuntimeError("panel unavailable")\n')
			template = kit / "assets/v2/index.html"
			template.write_text(template.read_text(encoding="utf-8").replace("Reset layout</button>", "Edit loaded</button>"), encoding="utf-8")
			restart(origin, current, 202)
			wait_for_server(origin, current)
			with urllib.request.urlopen(origin + "/", timeout=150) as page:
				body = page.read()
			assert b'Edit loaded</button>' in body
		finally:
			server.terminate()
			server.wait(timeout=50)
			stop_restarted(project, origin)
			wait_for_guard(kit)
