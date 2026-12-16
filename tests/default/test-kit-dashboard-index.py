#!/usr/bin/env python3
"""Exercise the v2 index handlers against isolated CLI-built indexes. Path scans and CLI, HTTP and MCP comparisons run in live-dashboard-index."""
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

ROOT = Path(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]).resolve()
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
