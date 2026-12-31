#!/usr/bin/env python3
"""The start of a real dashboard server writes one restart row with its port and pid.
Usage: python3 -I live_server_restart_row.py [KIT_ROOT]"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitrestartrow-"))
PROJ, STATE = os.path.join(TMP, "proj"), os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
ENV = tkit.fixture_env(TMP, SESSION_MASTER_DIR=STATE, SESSION_MASTER_PROJECT_DIR=PROJ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE,
                       SESSION_MASTER_SERVER="off", SESSION_MASTER_DASHBOARD_AUTO_RESTART="0", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1")


def rows():
	"""Return the server rows of the restart log, or none without a log."""
	try:
		with open(os.path.join(STATE, "restarts.jsonl"), encoding="utf-8") as f:
			return [r for r in map(json.loads, f) if r["what"] == "server"]
	except FileNotFoundError:
		return []


try:
	with socket.socket() as sock:
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
	server = subprocess.Popen([sys.executable, "-I", os.path.join(PROJ, "session-master-kit", "dashboard.py"), "--port", str(port)],
	                          env=ENV, cwd=PROJ, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	try:
		for _ in range(750):
			if rows() or server.poll() is not None:
				break
			time.sleep(0.2)
		noted = rows()
		tkit.ok(len(noted) == 1 and noted[0]["port"] == port and noted[0]["pid"] == server.pid, "the server start is a restart", noted)
	finally:
		server.terminate()
		server.wait(150)
finally:
	shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if tkit.failures() else 0)
