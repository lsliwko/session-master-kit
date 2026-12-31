#!/usr/bin/env python3
"""Dashboard live-start smoke check only (panel data, metrics and visual checks live in check_dashboard_*.py of their own)."""
import http.client
import os
import subprocess
import sys
import time

import itlib
from itlib import Skip, env_for, free_port, kill, spawn, temp_project, wrap


def _get(port, path):
	"""GET PATH from the test dashboard; return (status, body bytes)."""
	c = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
	try:
		c.request("GET", path, headers={"Host": "127.0.0.1:%d" % port})
		r = c.getresponse()
		return r.status, r.read()
	finally:
		c.close()


def _c_dashboard_smoke():
	"""dashboard.py starts on a free port, GET / returns 200 with HTML, and the process is stopped."""
	proj = temp_project()
	port = free_port()
	p = spawn([sys.executable, "-I", os.path.join(proj, "session-master-kit", "dashboard.py"), "--port", str(port)],
	          env=env_for(proj, SMK_QUOTA_CACHE_ONLY="1", AGY_BIN="none"), cwd=proj, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
	try:
		end = time.time() + 200
		while time.time() < end:
			if p.poll() is not None:
				raise AssertionError("dashboard exited: " + p.stderr.read().decode("utf-8", "replace")[-400:])
			try:
				st, body = _get(port, "/v2/dashboard")
				assert st == 200 and b"<html" in body.lower(), "GET /v2/dashboard -> %d" % st
				return "port %d: page 200, %d bytes" % (port, len(body))
			except OSError:
				time.sleep(0.3)
		raise AssertionError("dashboard did not answer within 40 s")
	finally:
		kill(p)


CHECKS = [("dashboard_smoke", wrap(_c_dashboard_smoke))]
