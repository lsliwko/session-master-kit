#!/usr/bin/env python3
"""A real dashboard server prints the saved settings that it does not use when it starts.
Usage: python3 -I live_setting_limits_start.py [KIT_ROOT]"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit  # noqa: E402  (shared test helper)
import dashfix as F  # noqa: E402

try:
	F.build()
	Path(F.STATE, "general-settings.json").write_text(json.dumps({"provider_rules": {"claude": {"agent_context": 1}}}), encoding="utf-8")
	port = kit.free_port()
	server = subprocess.Popen([sys.executable, "-I", F.DASH, "--port", str(port)], cwd=F.PROJ,
	                          env=dict(os.environ, **F.ENV, SESSION_MASTER_DASHBOARD_AUTO_RESTART="0"),
	                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
	try:
		for _ in range(750):
			try:
				urllib.request.urlopen("http://127.0.0.1:%d/api/server-id" % port, timeout=2).read()
				break
			except OSError:
				time.sleep(0.2)
	finally:
		server.terminate()
		out = server.communicate(timeout=150)[0]
	kit.ok("IGNORED: " in out and "agent_context 1 is not used" in out, "the server start names the ignored values", out)
finally:
	F.cleanup()
sys.exit(1 if kit.failures() else 0)
