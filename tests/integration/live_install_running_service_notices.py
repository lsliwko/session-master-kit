#!/usr/bin/env python3
"""`who` writes nothing, an unnamed elected master has a readable label in `status`, and `install` names the
running dashboard and task loop of the target (any OS, Python 3.12+, stdlib only). Temporary projects only.
Run via integration/run.py --only live-install-running-service-notices"""
import contextlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
T = Path(tempfile.mkdtemp(prefix="kitupghint-")).resolve()


ok = tkit.ok


def start_idle(word):
	"""Start a process whose command line contains WORD; return it."""
	return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", word])


def install(target, *extra):
	"""Run `master.py install TARGET --dry-run ...` from the checkout; return the output."""
	env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "SESSION_MASTER", "MASTER_"))}
	env.update(MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_LEDGER_FILE=str(T / "l2.jsonl"), HOME=str(T), USERPROFILE=str(T))
	p = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT), "install", str(target), "--dry-run", *extra], env=env,
	                   capture_output=True, text=True, timeout=600)
	return p.stdout + p.stderr


def check_install():
	"""install names the running dashboard and task loop of the target."""
	target = T / "proj"
	kit, plugins = target / "session-master-kit", target / "session-master-kit" / "plugins"
	(kit / ".state" / "plugins" / "task_progress").mkdir(parents=True)
	plugins.mkdir()
	# running dashboard (fake meta endpoint) and task loop
	PC = tkit.load_path("upghint_pc", Path(tkit.kit_path("platform_compat", folder=KIT)))
	version = {"v": "11.0.0"}

	class H(http.server.BaseHTTPRequestHandler):
		"""Answers /api/v2/meta like a dashboard of the test project."""
		def do_GET(self):
			"""Send the meta document."""
			body = json.dumps({"data": {"project_key": PC.folder_key(str(target)), "kit_version": version["v"]}}).encode()
			self.send_response(200)
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def log_message(self, *a):
			"""No logging."""
	srv = http.server.HTTPServer(("127.0.0.1", 0), H)
	threading.Thread(target=srv.serve_forever, daemon=True).start()
	port = srv.server_address[1]
	dash, loop = start_idle("dashboard.py"), start_idle("task-loop")
	try:
		(kit / ".state" / ("dashboard-%d.pid" % port)).write_text(str(dash.pid))
		(kit / ".state" / "plugins" / "task_progress" / "task-loop.pid.json").write_text(json.dumps({"pid": loop.pid}))
		out = install(target)
		ok("keeps the old code" in out and "--stop" in out and "kit_cli.py" in out, "an old dashboard: keeps the old code, restart commands named")
		ok("task loop (pid %d)" % loop.pid in out and "task-loop stop" in out and "task-loop start" in out, "the running task loop and its restart commands are named")
		version["v"] = "11.1.0"
		out = install(target)
		ok("restarts itself" in out and "keeps the old code" not in out.split("task loop")[0], "a dashboard of 11.1.0: restarts itself, no restart needed")
		ok(dash.poll() is None and loop.poll() is None, "no process was stopped")
		# state folder outside the kit folder (config state_dir)
		moved = T / "elsewhere"
		(moved / "plugins" / "task_progress").mkdir(parents=True)
		for f in list((kit / ".state").glob("dashboard-*.pid")):
			shutil.move(str(f), str(moved / f.name))
		shutil.move(str(kit / ".state" / "plugins" / "task_progress" / "task-loop.pid.json"), str(moved / "plugins" / "task_progress" / "task-loop.pid.json"))
		(kit / "session-master-config.json").write_text(json.dumps({"state_dir": str(moved)}))
		out = install(target)
		ok("dashboard (pid %d" % dash.pid in out and "task loop (pid %d)" % loop.pid in out, "processes of a configured state_dir are found")
		ok(not (T / "never").exists(), "nothing is created")
		(kit / "session-master-config.json").write_text(json.dumps({"state_dir": str(T / "never")}))
		install(target)
		ok(not (T / "never").exists(), "--dry-run does not create the state folder")
	finally:
		srv.shutdown()
		for p in (dash, loop):
			p.kill()
			p.wait()


try:
	check_install()
finally:
	shutil.rmtree(str(T), ignore_errors=True)
print("upgrade-hints: %s" % ("PASS" if not tkit.failures() else "FAIL %d" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)
