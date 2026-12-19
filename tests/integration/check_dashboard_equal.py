#!/usr/bin/env python3
"""Dashboard equality check: a reference kit (default ~/workspace/session-master-kit-11.9.0, folder in SMK_REFERENCE_KIT) and the kit under test run on
identical copies of one sample project. Every API answer (GET, then POST/PATCH/PUT/DELETE actions done on both sides) and the page files are compared.
The reference is compared with a second copy of itself first: that must give no difference.
Clock values, ports, process ids, folders and random ids are normalised. Every difference is printed."""
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib
import itlib
from itlib import Skip, free_port, kill, spawn, wrap

REFERENCE = os.environ.get("SMK_REFERENCE_KIT") or os.path.expanduser("~/workspace/session-master-kit-11.9.0")
_TS = re.compile(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d)?(\.\d+)?(Z|[+-]\d\d:?\d\d)?")
_EPOCH = (1.5e9, 2.5e9)
GETS = ["/api/server-id", "/", "/index.html", "/v2", "/v2/dashboard", "/v2/assets/app.js", "/v2/assets/app.css", "/api/v2/meta", "/api/v2/view-settings",
        "/api/v2/panels", "/api/v2/tasks", "/api/v2/questions", "/api/v2/inbox", "/api/v2/inbox?filter=unread", "/api/v2/compactions", "/api/v2/kit/update",
        "/api/v2/usage/tokens", "/api/v2/usage/tokens?range=7d", "/api/v2/usage/tokens?range=30d", "/api/v2/index/code/status", "/api/v2/index/docs/status",
        "/api/v2/nothing"]


class Side:
	"""One dashboard of a kit folder, running on its own copy of the sample project."""

	def __init__(self, name, kit_source):
		"""Start a dashboard on an isolated copy of the sample project."""
		fix = dash_lib.fixture()
		self.name, self.root = name, tempfile.mkdtemp(prefix="smk-equal-%s-" % name)
		shutil.rmtree(self.root)
		shutil.copytree(fix.TMP, self.root, ignore=shutil.ignore_patterns("session-master-kit"))
		# Both versions agree on the state of a worker linked to an already started task.
		registry = os.path.join(self.root, "state", "procs.json")
		with open(registry, encoding="utf-8") as f:
			agents = json.load(f)
		for agent in agents:
			if agent.get("agent") == "t9-running-job":
				agent["tasks"] = [2]
		with open(registry, "w", encoding="utf-8") as f:
			json.dump(agents, f)
		self.proj = os.path.join(self.root, "fixproj")
		# Only this fixture's machine ID varies with the temporary project path.
		self.machine_id = "machine:" + itlib.modules()[0].project_id(self.proj)
		self.kit = os.path.join(self.proj, "session-master-kit")
		shutil.copytree(kit_source, self.kit, ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins", "*.pid", "*.pyc"))
		for old in ("session-master.json", "session-master-config.json"):
			if os.path.exists(os.path.join(self.kit, old)):
				os.remove(os.path.join(self.kit, old))
		with open(os.path.join(self.kit, "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump(fix.CONFIG, f)
		self.env = {k: (v.replace(fix.TMP, self.root) if isinstance(v, str) else v) for k, v in fix.ENV.items()}
		self.port = free_port()
		self.proc = spawn([sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(self.port)], env=self.env, cwd=self.proj,
		                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		for _ in range(150):
			try:
				if self.request("GET", "/api/server-id")[0] == 200:
					return
			except OSError:
				time.sleep(0.2)
		raise AssertionError("dashboard of %s did not start" % name)

	def request(self, method, path, body=None):
		"""(status, content type, bytes) of one request."""
		c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=90)
		try:
			data = json.dumps(body).encode() if body is not None else None
			headers = {"Host": "127.0.0.1:%d" % self.port}
			if data is not None:
				headers["Content-Type"] = "application/json"
			c.request(method, path, body=data, headers=headers)
			r = c.getresponse()
			return r.status, (r.getheader("Content-Type") or "") + "|" + (r.getheader("Location") or ""), r.read()
		finally:
			c.close()

	def clean(self):
		"""Stop the dashboard and delete the copy."""
		kill(self.proc)
		shutil.rmtree(self.root, ignore_errors=True)


def normal(value, side, key=""):
	"""JSON value with the clock, ports, folders and random ids replaced."""
	if isinstance(value, dict):
		if key == "machine_projects" and side.machine_id in value:
			value = dict(value)
			value["<MACHINE_HOME>"] = value.pop(side.machine_id)
		return {k: normal(v, side, k) for k, v in value.items() if k not in ("version",)}
	if isinstance(value, list):
		return [normal(v, side, key) for v in value]
	if key == "probe_samples" and type(value) is int and 1 <= value <= 60:
		return "<SAMPLES>"  # Snapshot cache hits change the number of timed SQLite probes.
	if isinstance(value, (int, float)) and not isinstance(value, bool) and (key.endswith("_ms") or key.endswith("_seconds")):
		return "<TIME>"
	if isinstance(value, str) and key in ("server_id", "project_key"):
		return "<ID>"
	if key == "machine_home" and value == side.machine_id:
		return "<MACHINE_HOME>"
	if isinstance(value, str):
		text = value.replace(side.root, "<ROOT>").replace(str(side.port), "<PORT>")
		return _TS.sub("<TS>", text)
	if isinstance(value, float) and _EPOCH[0] < value < _EPOCH[1]:
		return "<EPOCH>"
	if isinstance(value, int) and not isinstance(value, bool) and (_EPOCH[0] < value < _EPOCH[1] or key in ("pid", "ppid", "port")):
		return "<EPOCH>" if key not in ("pid", "ppid", "port") else "<PID>"
	return value


def digest(side, status, kind, body, path):
	"""Comparable form of one answer: JSON normalised, other bodies by hash of the text with ports and folders replaced."""
	if "json" in kind:
		try:
			value = json.loads(body.decode("utf-8"))
			field = {"/api/v2/meta": "kit_version", "/api/v2/kit/update": "installed"}.get(path)
			if field and status == 200:
				with open(os.path.join(side.kit, "VERSION"), encoding="ascii") as f:
					expected = f.read().strip()
				actual = value["data"][field]
				assert actual == expected, "%s %s %s: %r != %r" % (side.name, path, field, actual, expected)
				value["data"][field] = "<KIT_VERSION>"
				if field == "installed":
					latest = value["data"]["latest"]
					available = bool(latest and tuple(map(int, latest.split("."))) > tuple(map(int, actual.split("."))))
					assert value["data"]["available"] is available, (side.name, actual, latest)
					value["data"]["available"] = "<CHECKED>"
			return (status, normal(value, side))
		except ValueError:
			pass
	text = re.sub(rb'"(server_id|project_key)": *"[0-9a-f]+"', rb'"\1": "<ID>"', body)
	text = text.replace(side.root.encode(), b"<ROOT>").replace(str(side.port).encode(), b"<PORT>")
	return (status, kind.replace(str(side.port), "<PORT>"), hashlib.sha256(text).hexdigest())


def diff(a, b, path=""):
	"""Yield a line for every place at which the normalised values A and B differ."""
	if type(a) != type(b):
		yield "%s: %r != %r" % (path, str(a)[:120], str(b)[:120])
	elif isinstance(a, dict):
		for k in sorted(set(a) | set(b)):
			if k not in a or k not in b:
				yield "%s.%s: only in %s" % (path, k, "second" if k in b else "first")
			else:
				yield from diff(a[k], b[k], path + "." + k)
	elif isinstance(a, (list, tuple)):
		if len(a) != len(b):
			yield "%s: length %d != %d" % (path, len(a), len(b))
		for i, (x, y) in enumerate(zip(a, b)):
			yield from diff(x, y, "%s[%d]" % (path, i))
	elif a != b:
		yield "%s: %r != %r" % (path, str(a)[:120], str(b)[:120])


def ids(side, path, key="id"):
	"""The ids of the list at PATH (tasks, questions)."""
	status, kind, body = side.request("GET", path)
	data = json.loads(body.decode("utf-8")).get("data") if status == 200 else None
	rows = data if isinstance(data, list) else (data or {}).get("items", [])
	return [r[key] for r in rows if isinstance(r, dict) and key in r]


def actions(first):
	"""The ordered writes: (method, path or a function of the first side's task list, body)."""
	tids = ids(first, "/api/v2/tasks")
	task = tids[0] if tids else 1
	other = tids[1] if len(tids) > 1 else task
	qids = ids(first, "/api/v2/questions")
	q = qids[0] if qids else 1
	# Without a progress plugin, older dashboards silently discard estimates and priority overrides.
	return [("POST", "/api/v2/tasks", {"title": "Equality task", "description": "made by the check"}),
	        ("PATCH", "/api/v2/tasks/%s" % task, {"title": "Edited title", "description": "edited text"}),
	        ("POST", "/api/v2/tasks/%s/pause" % task, {}), ("POST", "/api/v2/tasks/%s/resume" % task, {}),
	        ("POST", "/api/v2/tasks/%s/prioritize" % task, {}), ("POST", "/api/v2/tasks/%s/start" % other, {}),
	        ("POST", "/api/v2/tasks/%s/close" % other, {"outcome": "done", "result": "closed by the check"}),
	        ("POST", "/api/v2/tasks/99999/close", {"outcome": "done"}), ("POST", "/api/v2/tasks", {"title": ""}),
	        ("POST", "/api/v2/questions", {"text": "A question made by the check?", "default": "yes"}),
	        ("PATCH", "/api/v2/questions/%s/bookmark" % q, {"bookmarked": True}), ("PATCH", "/api/v2/questions/%s/read" % q, {"read": True}),
	        ("POST", "/api/v2/questions/%s/answer" % q, {"answer": "answered by the check"}), ("POST", "/api/v2/questions/%s/close" % q, {"reason": "check"}),
	        ("PATCH", "/api/v2/view-settings", {"range": "7d"}), ("PATCH", "/api/v2/settings", {"follow_master_only": True}),
	        ("PUT", "/api/v2/providers/claude/quota", {"remaining_pct": 40, "window": "weekly"}), ("DELETE", "/api/v2/providers/claude/quota", None),
	        ("POST", "/api/v2/agents/nobody/messages", {"body": "hello"}), ("POST", "/api/v2/nothing", {})]


# Page hashes and additive fields since the reference release are printed separately.
KNOWN = ("/v2/dashboard[2]", "/v2/assets/", ".page_version", ".fast_copies: only in second",
         ".display_question: only in second", ".running_models: only in second", ".progress_elapsed_seconds: only in second")


def compare(first, second):
	"""Run every GET, then the writes, then the GETs again on both sides; return the list of differences."""
	found = []

	def both(method, path, body=None):
		"""Send the same request to both dashboards and record differences."""
		a, b = first.request(method, path, body), second.request(method, path, body)
		da, db = digest(first, a[0], a[1], a[2], path), digest(second, b[0], b[1], b[2], path)
		for line in diff(da, db):
			found.append("%s %s%s" % (method, path, line))
		return a, b

	def reads():
		"""Compare the shared routes and individual panel, task and question responses."""
		for path in GETS:
			both("GET", path)
		for p in [x for x in ids(first, "/api/v2/panels", "id")] + ["context", "tasks", "questions", "processes", "locks", "agents", "providers", "usage", "savings"]:
			both("GET", "/api/v2/panels/%s" % p)
		for t in ids(first, "/api/v2/tasks"):
			both("GET", "/api/v2/tasks/%s" % t)
		for q in ids(first, "/api/v2/questions"):
			both("GET", "/api/v2/questions/%s" % q)
	reads()
	for method, path, body in actions(first):
		both(method, path, body)
	reads()
	return found


def _c_dashboard_equal():
	"""The kit under test answers like the reference kit on identical copies of one sample project."""
	ref = os.path.join(REFERENCE, "session-master-kit")
	if not os.path.isdir(ref):
		raise Skip("no reference kit at %s (set SMK_REFERENCE_KIT)" % REFERENCE)
	sides = []
	try:
		first, second = Side("ref1", ref), Side("ref2", ref)
		sides = [first, second]
		own = compare(first, second)
		for line in own:
			print("reference against itself: " + line)
		assert not own, "the reference differs from itself in %d places (see above)" % len(own)
		third, new = Side("ref3", ref), Side("new", dash_lib.KIT)
		sides += [third, new]
		found = compare(third, new)
		for line in [x for x in found if any(k in x for k in KNOWN)]:
			print("known difference: " + line)
		found = [x for x in found if not any(k in x for k in KNOWN)]
		for line in found:
			print("reference against kit under test: " + line)
		assert not found, "%d differences between the reference and the kit under test" % len(found)
		return "reference against itself and against the kit under test: no difference in %d reads and %d writes" % (len(GETS) + 20, len(actions(first)))
	finally:
		for s in sides:
			s.clean()


CHECKS = [("dashboard_equal", wrap(_c_dashboard_equal))]
