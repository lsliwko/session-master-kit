"""Shared fixture helpers of the dashboard integration checks: one rich fixture project, one dashboard server on a free port, JSON/HTTP access."""
import atexit
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
KIT = os.path.join(ROOT, "session-master-kit")
sys.dont_write_bytecode = True
_STATE = {"fix": None, "proc": None, "port": None}


def fixture():
	"""Import tests/dashfix.py once (it builds the known-input project on first use) and return the module."""
	if _STATE["fix"] is None:
		sys.path.insert(0, os.path.join(ROOT, "tests"))
		old = sys.argv
		sys.argv = [old[0], ROOT]
		try:
			import dashfix
		finally:
			sys.argv = old
		dashfix.build()
		_STATE["fix"] = dashfix
	return _STATE["fix"]


def free_port():
	"""A free TCP port on 127.0.0.1 that is not 8765."""
	while True:
		with socket.socket() as s:
			s.bind(("127.0.0.1", 0))
			port = s.getsockname()[1]
		if port != 8765:
			return port


def server():
	"""Start (once) the fixture dashboard on a free port; return its base URL."""
	f = fixture()
	if _STATE["proc"] is None or _STATE["proc"].poll() is not None:
		port = free_port()
		_STATE["proc"] = subprocess.Popen([sys.executable, "-I", f.DASH, "--port", str(port)], env=f.ENV, cwd=f.PROJ,
		                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		_STATE["port"] = port
		for _ in range(100):
			try:
				urllib.request.urlopen("http://127.0.0.1:%d/api/server-id" % port, timeout=2).read()
				break
			except Exception:
				time.sleep(0.2)
		else:
			stop()
			raise AssertionError("fixture dashboard did not start")
	return "http://127.0.0.1:%d" % _STATE["port"]


def get(path, base=None, timeout=60):
	"""GET PATH from the fixture server; return (status, body bytes)."""
	try:
		with urllib.request.urlopen((base or server()) + path, timeout=timeout) as r:
			return r.status, r.read()
	except urllib.error.HTTPError as e:
		return e.code, e.read()


def api(path):
	"""The `data` of GET /api/v2 + PATH on the fixture server."""
	status, body = get("/api/v2" + path)
	assert status == 200, "GET /api/v2%s -> HTTP %s" % (path, status)
	return json.loads(body.decode("utf-8"))["data"]


def api_snapshot():
	"""The snapshot of the fixture (`dashboard.py --json`, the data behind every /api/v2 panel)."""
	return fixture().fresh_snapshot()


def stop_server():
	"""Stop the fixture server before changing its configuration."""
	p = _STATE["proc"]
	if p is not None and p.poll() is None:
		p.terminate()
		try:
			p.wait(5)
		except subprocess.TimeoutExpired:
			p.kill()
			p.wait(5)
	_STATE["proc"] = None


def stop():
	"""Stop the fixture server and delete the fixture project (idempotent)."""
	stop_server()
	if _STATE["fix"] is not None:
		try:
			_STATE["fix"].cleanup()
		finally:
			_STATE["fix"] = None


atexit.register(stop)


def walk(obj, path=""):
	"""Yield (path, value) for every leaf of a JSON structure."""
	if isinstance(obj, dict):
		for k, v in obj.items():
			yield from walk(v, "%s.%s" % (path, k))
	elif isinstance(obj, list):
		for i, v in enumerate(obj):
			yield from walk(v, "%s[%d]" % (path, i))
	else:
		yield path, obj


def bad_numbers(snap, negative_ok=("overdue", "previous", "delta", "diff", "offset", "skew", "age", "remaining", "ttl", "change_pct")):
	"""List NaN/inf leaves and negative numbers in a snapshot (keys whose name hints a signed value are exempt)."""
	bad = []
	for path, v in walk(snap):
		if v == -1 and re.fullmatch(r"\.model_feedback\[\d+\]\.last", path):
			continue	# no verdict has been recorded for this model
		if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
			bad.append("%s=%r" % (path, v))
		elif isinstance(v, (int, float)) and not isinstance(v, bool) and v < 0 and not any(h in path.lower() for h in negative_ok):
			bad.append("%s=%r" % (path, v))
	return bad
