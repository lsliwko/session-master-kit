#!/usr/bin/env python3
"""Exercise the v2 index handlers and compare HTTP and MCP against isolated CLI-built indexes."""
import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
from urllib.parse import urlencode

ROOT = Path(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]).resolve()
HOST = "127.0.0.1:8765"
SCRIPTS = {"code": "code-search.py", "docs": "doc-search.py"}


def _kit_loader(kit):
	"""Load the copy's loader without writing bytecode."""
	path = kit / "kit_loader.py"
	mod = type(sys)("smk_kit_loader")
	mod.__file__ = str(path)
	exec(compile(path.read_bytes(), str(path), "exec"), mod.__dict__)
	return mod


class IndexAPI(unittest.TestCase):
	"""Send HTTP-shaped messages through the same dispatcher as the dashboard."""

	def setUp(self):
		"""Create a fresh project, a private state folder and a separate copy of the tools."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		base = Path(tmp.name).resolve()
		self.project, self.state, self.kit = base / "project", base / "state", base / "session-master-kit"
		shutil.copytree(ROOT / "session-master-kit", self.kit, ignore=shutil.ignore_patterns(".state", "__pycache__", "plugins"))
		(self.project / "docs").mkdir(parents=True)
		(self.project / "docs/a.md").write_text("# Guide\n\nA sample document.\n\n## More\n\nMore sample text.\n", encoding="utf-8")
		(self.project / "Sample.java").write_text("class Sample {\n void run() { ping(); new Sample(); }\n void ping() {}\n}\n", encoding="utf-8")
		loader = _kit_loader(self.kit)
		self.api = loader.load("test_v2", str(self.kit / "dashboard_api_v2.py"))
		p = loader.load("test_providers", str(self.kit / "providers" / "__init__.py"))
		self.api.bind({"P": p, "M": SimpleNamespace(PROJECT=str(self.project), STATE=str(self.state))})
		self.env = p.child_env(str(self.project), str(self.state))
		self.env.update(SESSION_MASTER_RAG_DIR=str(self.state / "rag"), CODE_SEARCH_DB=str(self.state / "custom.sqlite"))
		self.env.pop("SESSION_MASTER_HELPER_LLM", None)
		env = mock.patch.dict(os.environ, self.env, clear=True)
		env.start()
		self.addCleanup(env.stop)
		self.ctx = dict(server_id="test", write_lock=threading.Lock(), restarting=threading.Event())
		self.dbs = {"code": self.state / "custom.sqlite", "docs": self.state / "rag" / "docs.sqlite"}

	def cli(self, kind, *args):
		"""Return the exact stdout of a real CLI operation."""
		return subprocess.run([sys.executable, "-I", "-X", "utf8", str(self.kit / SCRIPTS[kind]), *args],
		                      cwd=self.project, env=self.env, timeout=30, check=True, capture_output=True, text=True).stdout

	def call(self, route, status=200, body=None, headers=None, method=None):
		"""Dispatch one request and check its status, content type and envelope."""
		raw = b"" if body is None else json.dumps(body).encode()
		h = {"Host": HOST, "Origin": "http://" + HOST, "Content-Type": "application/json", "Content-Length": str(len(raw))}
		h.update(headers or {})
		response = {}
		handler = SimpleNamespace(path="/api/v2/index/" + route, headers=h, rfile=io.BytesIO(raw), wfile=io.BytesIO(),
		                          server=SimpleNamespace(server_port=8765), send_response=mock.Mock(),
		                          send_header=response.__setitem__, end_headers=mock.Mock())
		self.api.handle(handler, method or ("GET" if body is None else "POST"), self.ctx)
		text = handler.wfile.getvalue().decode()
		self.assertEqual(handler.send_response.call_args[0][0], status, text)
		if status == 304:
			self.assertEqual(text, "")
			return
		if response["Content-Type"].startswith("text/plain"):
			self.assertEqual(status, 200)
			return text
		self.assertIn("application/json", response["Content-Type"])
		payload = json.loads(text)
		self.assertEqual(payload["ok"], status == 200)
		if status != 200:
			self.assertNotIn("Traceback", text)
			return payload["error"]["code"]
		if body is None:
			self.assertEqual(response["ETag"], payload["version"])
		return payload["data"]

	def test_cli_parity(self):
		"""Compare every operation to the tool, including formatting, limits and empty results."""
		for kind in SCRIPTS:
			self.cli(kind, "index")
		for kind, op, term in (("code", "def", "Sample"), ("code", "q", "Sample"), ("code", "outline", "Sample"),
		                       ("code", "callers", "ping"), ("code", "uses", "Sample"), ("code", "hier", "Sample"),
		                       ("code", "callees", "run"), ("docs", "q", "sample"), ("docs", "section", "Guide")):
			with self.subTest(op=op, kind=kind):
				params = {"op": op, "q": term}
				args = [op, "--no-index"]
				if op == "section":
					params["file"] = "docs/a.md"
					args.append("docs/a.md")
				if op == "q":
					params["limit"] = "1"
					args.extend(["-k", "1"])
				route = kind + "?" + urlencode(params)
				expected = self.cli(kind, *args, term)
				self.assertEqual(self.call(route)["text"], expected)
				self.assertEqual(self.call(route + "&format=text"), expected)
		self.assertEqual(self.call("code?op=outline&q=Sample.java&limit=1")["count"], 1)
		self.assertEqual(self.call("code?op=outline&q=Sample&limit=1")["count"], 1)
		self.assertEqual(self.call("code?op=def&" + urlencode({"q": "' OR 1=1 --"}))["count"], 0)
		self.assertEqual(self.call("docs?q=--help")["count"], 0)
		data = self.call("docs?q=sample")
		self.call("docs?q=sample", 304, headers={"If-None-Match": self.api.version_of(data)})

	def test_mcp_http_parity(self):
		"""Send every search op to MCP over stdin and to a live loopback dashboard."""
		(self.project / ".git").mkdir()
		(self.project / "docs/b.md").write_text("# Other\n\nA sample résumé.\n", encoding="utf-8")
		for kind in SCRIPTS:
			self.cli(kind, "index")
		kit = self.project / "session-master-kit"
		shutil.move(self.kit, kit)
		env = dict(self.env, SESSION_MASTER_DASHBOARD_AUTO_RESTART="0")
		cases = (
			("code", "Sample", {"limit": 1}, "Sample.java"),
			("code", "Sample", {"op": "q"}, "Sample.java"),
			("code", "ping", {"op": "def", "limit": 100}, "ping"),
			("code", "Sample.java", {"op": "outline", "limit": 1}, "Sample"),
			("code", "ping", {"op": "callers", "limit": 1}, "run"),
			("code", "run", {"op": "callees"}, "ping"),
			("code", "Sample", {"op": "uses"}, "Sample.java"),
			("code", "Sample", {"op": "hier"}, "Sample"),
			("docs", "sample", {"op": "q"}, "docs/a.md"),
			("docs", "sample", {"limit": 1}, "docs/"),
			("docs", "résumé", {"op": "q"}, "résumé"),
			("docs", "Guide", {"op": "section", "file": "docs/a.md", "limit": 1}, "Guide"),
			("docs", "unmatchedterm", {"op": "q"}, "no match"),
		)
		requests = [dict(jsonrpc="2.0", id=i, method="tools/call",
		                 params={"name": "search_" + kind, "arguments": {"query": term, **options}})
		            for i, (kind, term, options, _) in enumerate(cases)]
		with subprocess.Popen([sys.executable, "-I", str(kit / "dashboard.py"), "--port", "0"], cwd=self.project, env=env,
		                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as server:
			try:
				deadline = time.monotonic() + 15
				pid_files = list((kit / ".state").glob("dashboard-*.pid"))
				while not pid_files and server.poll() is None and time.monotonic() < deadline:
					time.sleep(0.05)
					pid_files = list((kit / ".state").glob("dashboard-*.pid"))
				self.assertEqual(len(pid_files), 1, server.stderr.read().decode() if server.poll() is not None else "dashboard startup timed out")
				port = int(pid_files[0].stem.split("-")[-1])
				self.assertNotIn(port, (0, 8765))
				mcp = subprocess.run([sys.executable, "-I", str(kit / "search-mcp.py")], cwd=self.project / "docs", env=env,
				                     input="\n".join(map(json.dumps, requests)), text=True, encoding="utf-8",
				                     capture_output=True, timeout=60, check=True)
				replies = list(map(json.loads, mcp.stdout.splitlines()))
				self.assertEqual(len(replies), len(cases))
				for i, ((kind, term, options, match), reply) in enumerate(zip(cases, replies)):
					with self.subTest(kind=kind, options=options):
						query = urlencode({"q": term, "format": "text", **options})
						with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as client:
							client.request("GET", f"/api/v2/index/{kind}?{query}")
							response = client.getresponse()
							text = response.read().decode("utf-8")
							self.assertEqual(response.status, 200, text)
						self.assertIn(match, text)
						self.assertEqual(reply.get("id"), i)
						self.assertEqual(reply.get("result"), {"content": [{"type": "text", "text": text}]}, reply)
						if options.get("limit") == 1 and kind == "docs" and "op" not in options:
							self.assertEqual(text.count("## "), 1)
			finally:
				server.terminate()
				try:
					server.wait(timeout=5)
				except subprocess.TimeoutExpired:
					server.kill()
					server.wait(timeout=5)

	def test_status_and_updates(self):
		"""Read a stale snapshot during a writer transaction, then update selected and remaining files."""
		for kind, first, second in (("code", "a.py", "b.py"), ("docs", "docs/b.md", "docs/c.md")):
			self.cli(kind, "index")
			status, update = kind + "/status", kind + "/update"
			self.assertEqual(self.call(status)["files"], 1)
			with contextlib.closing(sqlite3.connect(self.dbs[kind])) as db:
				db.execute("update meta set v='1' where k='last_index'")
				db.commit()
				db.execute("delete from files")
				self.assertTrue(self.call(status)["stale"])
				self.assertEqual(self.call(status)["files"], 1)
				self.assertIn("Sample" if kind == "code" else "sample", self.call(kind + "?q=sample")["text"])
				self.assertEqual(self.call(update, 409, {"server_id": "test"}), "busy")
				db.rollback()
			for name in (first, second):
				(self.project / name).write_text("def changed():\n    pass\n" if kind == "code" else "# Changed\n", encoding="utf-8")
			self.assertEqual(self.call(update, body={"server_id": "test", "paths": ["./" + first]})["changed"], 1)
			self.assertTrue(self.call(status)["stale"])
			self.assertEqual(self.call(status)["files"], 2)
			self.assertEqual(self.call(update, body={"server_id": "test"})["changed"], 1)
			self.assertFalse(self.call(status)["stale"])
			self.assertEqual(self.call(kind + "?q=changed")["count"], 2)
			(self.project / first).unlink()
			self.assertEqual(self.call(update, body={"server_id": "test", "paths": [first]})["removed"], 1)
			self.assertEqual(self.call(status)["files"], 2)

	def test_incomplete_and_outdated(self):
		"""A partial update cannot clear an out-of-date code index or advance its parser version."""
		self.state.mkdir()
		self.dbs["code"].touch()
		self.call("code/status", 404)
		self.cli("code", "index")
		with contextlib.closing(sqlite3.connect(self.dbs["code"])) as db:
			db.execute("update meta set v='old' where k='parser_sig'")
			db.commit()
			self.call("code/update", 409, {"server_id": "test", "paths": ["Sample.java"]})
			self.assertEqual(db.execute("select count(*) from files").fetchone()[0], 1)
			self.assertEqual(self.call("code/update", body={"server_id": "test"})["changed"], 1)
			db.execute("delete from meta where k='last_index'")
			db.commit()
			self.call("code?q=sample", 404)

	def test_unavailable(self):
		"""Never create an index on error or read another project's database."""
		for kind in SCRIPTS:
			for route, body in (("?q=x&format=text", None), ("/status", None), ("/update", {"server_id": "test"})):
				self.assertEqual(self.call(kind + route, 404, body), "not_found")
			self.assertFalse(self.dbs[kind].exists())
			self.cli(kind, "index")
			with contextlib.closing(sqlite3.connect(self.dbs[kind])) as db:
				db.execute("update meta set v='foreign' where k='root'")
				db.commit()
			self.call(kind + "?q=x", 409)
			(self.kit / SCRIPTS[kind]).unlink()
			self.call(kind + "?q=x", 503)
			self.call(kind + "/update", 503, {"server_id": "test"})

	def test_validation(self):
		"""Reject extra fields, invalid limits, bad path lists, oversize bodies and unauthorized writes."""
		for route in ("code", "docs?q=", "code?q=a&q=b", "docs?q=a&limit=", "code?q=b&limit=101", "docs?q=a&limit=-1",
		              "docs?q=a&format=xml", "code?q=x&op=index", "docs?q=x&op=section", "code?q=x&sql=x",
		              "docs?q=%00", "code?q=" + "x"*513, "docs/status?unknown", "code/status?x=1"):
			self.call(route, 400)
		for kind in SCRIPTS:
			route = kind + "/update"
			for value in ([], "a", [3], ["x"] * 101, ["x"*513]):
				self.call(route, 400, {"server_id": "test", "paths": value})
			self.call(route, 400, {"server_id": "test", "root": "."})
			self.call(route, 403, {}, {"Origin": "http://foreign"})
			self.call(route, 403, {}, {"Origin": ""})
			self.call(route, 409, {"server_id": "old"})
			self.call(route, 413, {"paths": ["x"*17000]})
			self.call(route, 415, {}, {"Content-Type": "text/plain"})
			self.call(route + "?paths=x", 400, {"server_id": "test"})
			self.call(route, 405)
		self.ctx["restarting"].set()
		self.call("code/update", 409, {"server_id": "test"})

	def test_indexed_escape(self):
		"""An existing unsafe match cannot be read indirectly through a file suffix or full-text query."""
		self.cli("docs", "index")
		with contextlib.closing(sqlite3.connect(self.dbs["docs"])) as db:
			db.execute("update chunks set path='../docs/a.md'")
			db.commit()
		self.call("docs?op=section&file=a.md&q=Guide", 409)
		self.call("docs?q=sample", 409)

	def test_paths(self):
		"""Reject traversal and symlinks on reads and writes, also during full scans."""
		paths = ["../outside", "sub/../x", "/absolute", "C:/outside", r"..\outside", "x\0y"]
		for kind in SCRIPTS:
			self.cli(kind, "index")
		try:
			external = self.state / "external.py"
			external.write_text("def escaped(): pass\n", encoding="utf-8")
			(self.project / "link.py").symlink_to(external)
			(self.project / "docs/link.md").symlink_to(external)
			paths.extend(["link.py", "docs/link.md"])
		except (OSError, NotImplementedError):
			pass
		for path in paths:
			self.call("code?" + urlencode({"op": "outline", "q": path}), 400)
			self.call("docs?" + urlencode({"op": "section", "file": path, "q": "Guide"}), 400)
			for kind in SCRIPTS:
				self.call(kind + "/update", 400, {"server_id": "test", "paths": [path]})
		for kind in SCRIPTS:
			self.assertEqual(self.call(kind + "/update", body={"server_id": "test"})["changed"], 0)

	def test_busy(self):
		"""Overlap two requests and verify that timeouts and other failures release the update lock."""
		body = {"server_id": "test"}

		def overlap(*args, **kwargs):
			"""Simulate a second request while the first worker is running."""
			self.assertFalse(self.ctx["write_lock"].locked())
			self.assertEqual(self.call("docs/update", 409, body), "busy")
			raise subprocess.TimeoutExpired("worker", kwargs["timeout"])

		with mock.patch.object(subprocess, "run", side_effect=overlap):
			self.call("code/update", 503, body)
		with mock.patch.object(subprocess, "run", side_effect=OSError):
			self.call("docs/update", 503, body)
		self.assertFalse(self.api._INDEX_LOCK.locked())


if __name__ == "__main__":
	unittest.main()
