"""Two independent home-only masters migrate from a saved private port to one shared dashboard."""
import contextlib
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit


def stop(proc):
	"""Reap only a process created by this scenario."""
	if proc.poll() is None:
		proc.kill()
	proc.wait(timeout=10)


def read(port, path):
	"""Read one panel response directly from the temporary listener."""
	with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
		conn.request("GET", "/api/v2/" + path)
		response = conn.getresponse()
		data = json.loads(response.read())
		assert response.status == 200, data
		return data["data"]


with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as children:
	base = Path(tmp).resolve()
	src = Path(__file__).resolve().parents[2] / "session-master-kit"
	port = tkit.free_port()
	old_port = tkit.free_port((8765, port))
	env = {k: v for k, v in os.environ.items() if "MASTER" not in k and "PROJECT_DIR" not in k}
	env.update(HOME=str(base), USERPROFILE=str(base), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1",
	           MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1", SMK_QUOTA_CACHE_ONLY="1",
	           SESSION_MASTER_DASHBOARD_START_PORT=str(old_port), SESSION_MASTER_DASHBOARD_AUTO_RESTART="0")
	# Prevent a real provider ancestor from taking precedence over the two synthetic session PIDs.
	cli = base / "fixture.py"
	cli.write_text("import sys\nsys.path.insert(0, sys.argv.pop(1))\nimport master\n"
	               "master.detect_provider_cmd = lambda cmd: None\nmaster.main()\n")
	masters = {}
	for name in ("first", "second"):
		project = base / name
		kit = project / src.name
		shutil.copytree(src, kit, ignore=shutil.ignore_patterns(".state", "plugins", "__pycache__", "session-master*.json"))
		(project / "docs").mkdir()
		(kit / "session-master.json").write_text(json.dumps({"project_name": name.title() + " Project"}))
		session = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(120)"], cwd=project, env=env)
		children.callback(stop, session)
		masters[name] = session.pid
		local = dict(env, SESSION_MASTER_PID=str(session.pid))
		for args in (("projects",), ("claim", name), ("t-add", "--title", name + " task", "Details"),
		             ("q-add", "--title", name + " question", "Ready?")):
			out = subprocess.check_output([sys.executable, "-I", cli, kit, *args], cwd=project, env=local, text=True, timeout=20)
			if args == ("projects",):
				assert json.loads(out) == {"home": {"folder": str(project)}}, out
		bound = port if name == "first" else old_port
		server = subprocess.Popen([sys.executable, "-I", kit / "dashboard.py", "--port", str(bound)], cwd=project, env=env)
		children.callback(stop, server)
		for _ in range(100):
			try:
				info = read(bound, "meta")
				break
			except ConnectionRefusedError:
				time.sleep(.1)
		else:
			raise AssertionError("Dashboard did not start")
		if name == "first":
			before = info
			assert len(before["machine_projects"]) == 1
		else:
			assert info["server_id"] != before["server_id"]
			stop(server)

	saved = base / ".cache" / "claude-master" / "second" / "dashboard-port"
	out = subprocess.check_output([sys.executable, "-I", kit / "dashboard.py"], cwd=project, env=env, text=True, timeout=15)
	assert ":%d/v2/dashboard" % port in out and saved.read_text().strip() == str(old_port), out
	meta = read(port, "meta")
	assert meta["server_id"] == before["server_id"] and len(meta["machine_projects"]) == 2
	for key, label in meta["machine_projects"].items():
		name = label.split()[0].lower()
		panels = read(port, "panels?ids=context,tasks,questions&project=" + key)["panels"]
		master = panels["context"]["data"]["master"]
		assert master["alive"] and master["pid"] == masters[name] and master["name"] == name, master
		for kind in ("tasks", "questions"):
			row, = panels[kind]["data"]["open"]
			assert row["id"] == 1 and row["title"] == name + " " + kind[:-1], row
	print("PASS two home-only masters, independent T1/Q1, shared port %d before saved port %d" % (port, old_port))
