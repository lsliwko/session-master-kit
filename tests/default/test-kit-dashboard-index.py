#!/usr/bin/env python3
"""Exercise the shared index worker of the MCP server against isolated CLI-built indexes, and check that the dashboard has no index routes."""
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
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]).resolve()
HOST = "127.0.0.1:8765"
SCRIPTS = {"code": "code-search.py", "docs": "doc-search.py"}


def _kit_loader(kit):
	"""Load the copy's loader without writing bytecode."""
	path = kit / "kit_loader.py"
	return tkit.kit_loader(path)


class IndexWorker(unittest.TestCase):
	"""Run the shared index worker of the MCP server against isolated CLI-built indexes."""

	def setUp(self):
		"""Create a fresh project, a private state folder and a separate copy of the tools."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		base = Path(tmp.name).resolve()
		self.project, self.state, self.kit = base / "project", base / "state", base / "session-master-kit"
		tkit.copy_kit(self.kit, tkit.kit_dir(root=ROOT), skip=(".state", "__pycache__", "plugins", ))
		(self.project / "docs").mkdir(parents=True)
		(self.project / "docs/a.md").write_text("# Guide\n\nA sample document.\n\n## More\n\nMore sample text.\n", encoding="utf-8")
		(self.project / "Sample.java").write_text("class Sample {\n void run() { ping(); new Sample(); }\n void ping() {}\n}\n", encoding="utf-8")
		loader = _kit_loader(self.kit)
		self.api = loader.load("test_v2", str(self.kit / "dashboard_api_v2.py"))
		p = loader.load("test_providers", str(self.kit / "providers" / "__init__.py"))
		self.api.bind({"P": p, "M": tkit.project_master(self.project, self.state, folder=self.kit, providers=p)})
		self.api.handle	# import the routes while this copy exists: later tests share the loaded modules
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

	def worker(self, kind, op, status=None, **options):
		"""Run one worker request as the MCP server does; return the data, or the error code when STATUS is given."""
		out = subprocess.run([sys.executable, "-I", "-X", "utf8", str(self.kit / "dashboard_index.py"), kind, op],
		                     input=json.dumps(dict({"limit": None}, **options)), cwd=self.project, env=self.env, timeout=35, check=True,
		                     capture_output=True, text=True).stdout
		data = json.loads(out)
		if status is None:
			self.assertNotIn("error", data, out)
			return data
		self.assertEqual(data["error"][0], status, out)
		return data["error"][1]

	def test_snapshot_read(self):
		"""A query reads the committed snapshot while another connection holds a write transaction."""
		for kind in SCRIPTS:
			self.cli(kind, "index")
			with contextlib.closing(sqlite3.connect(self.dbs[kind])) as db:
				db.execute("update meta set v='1' where k='last_index'")
				db.commit()
				db.execute("delete from files")
				self.assertIn("Sample" if kind == "code" else "sample", self.worker(kind, "q", q="sample")["text"])
				db.rollback()

	def test_show_and_refs(self):
		"""The `show` and `refs` operations return the CLI text."""
		self.cli("code", "index")
		show = self.worker("code", "show", q="Sample", pick=1, lines=1)
		self.assertEqual(show["count"], 1)
		self.assertIn("Sample.java:1", show["text"])
		self.assertIn("-- defined (1) --", self.worker("code", "refs", q="Sample", limit=1)["text"])

	def test_unavailable(self):
		"""Never create an index on error or read another project's database."""
		for kind in SCRIPTS:
			self.assertEqual(self.worker(kind, "q", 404, q="x"), "not_found")
			self.assertFalse(self.dbs[kind].exists())
			self.cli(kind, "index")
			with contextlib.closing(sqlite3.connect(self.dbs[kind])) as db:
				db.execute("delete from meta where k='last_index'")
				db.commit()
			self.worker(kind, "q", 404, q="x")
			self.cli(kind, "index")
			with contextlib.closing(sqlite3.connect(self.dbs[kind])) as db:
				db.execute("update meta set v='foreign' where k='root'")
				db.commit()
			self.worker(kind, "q", 409, q="x")
			(self.kit / SCRIPTS[kind]).unlink()
			self.worker(kind, "q", 503, q="x")

	def test_indexed_escape(self):
		"""An existing unsafe match cannot be read indirectly through a file suffix or full-text query."""
		self.cli("docs", "index")
		with contextlib.closing(sqlite3.connect(self.dbs["docs"])) as db:
			db.execute("update chunks set path='../docs/a.md'")
			db.commit()
		self.worker("docs", "section", 409, q="Guide", file="a.md")
		self.worker("docs", "q", 409, q="sample")
		self.assertEqual(self.worker("docs", "section", 400, q="Guide", file="../a.md"), "bad_request")

	def test_no_search_routes(self):
		"""The dashboard serves no index search, status or update routes: they answer 404 like any unknown route."""
		for method, route in (("GET", "code?q=Sample"), ("GET", "docs?q=sample&format=text"), ("GET", "code/status"),
		                      ("GET", "docs/status"), ("POST", "code/update"), ("POST", "docs/update")):
			raw = json.dumps({"server_id": "test"}).encode() if method == "POST" else b""
			h = {"Host": HOST, "Origin": "http://" + HOST, "Content-Type": "application/json", "Content-Length": str(len(raw))}
			handler = SimpleNamespace(path="/api/v2/index/" + route, headers=h, rfile=io.BytesIO(raw), wfile=io.BytesIO(),
			                          server=SimpleNamespace(server_port=8765), send_response=mock.Mock(),
			                          send_header=mock.Mock(), end_headers=mock.Mock())
			self.api.handle(handler, method, self.ctx)
			self.assertEqual(handler.send_response.call_args[0][0], 404, route)
			self.assertEqual(json.loads(handler.wfile.getvalue())["error"]["code"], "not_found")


class QueryValidation(unittest.TestCase):
	"""Option checks and project selection of the shared index worker, without a database."""

	def setUp(self):
		"""Load the worker module of the checkout."""
		self.di = _kit_loader(ROOT / "session-master-kit").load("test_dashboard_index", tkit.kit_path("dashboard_index", root=ROOT))

	def test_show_options(self):
		"""`pick` and `lines` accept bounded whole numbers and exclude `limit` with `lines`."""
		op, options = self.di.query_options("code", {"op": "show", "query": "Sample", "pick": 3, "lines": 40})
		self.assertEqual((op, options["pick"], options["lines"]), ("show", 3, 40))
		for bad in ({"pick": "0"}, {"pick": 1000001}, {"lines": 2001}, {"lines": "x"}, {"pick": True}):
			with self.assertRaises(ValueError):
				self.di.query_options("code", dict(op="show", query="Sample", **bad))
		with self.assertRaises(ValueError):
			self.di.query_options("code", {"op": "show", "query": "Sample", "lines": 5, "limit": 5})

	def test_project_selection(self):
		"""One project, every project, and an unknown project, with the project name added to texts and errors."""
		di = self.di
		registry = SimpleNamespace(rows={"home": {}, "other": {}}, current=lambda: "home")
		providers = SimpleNamespace(project_registry=lambda kit: registry)
		seen = []

		def fake_run(kind, op, options, resolve):
			"""Record the project the worker would search and answer with one row."""
			seen.append(os.environ["SESSION_MASTER_PROJECT_ID"])
			if os.environ["SESSION_MASTER_PROJECT_ID"] == "other" and options.get("fail"):
				return {"error": [400, "bad_request", "boom"]}
			return {"index": kind, "op": op, "count": 2, "text": "row\n"}
		loader = SimpleNamespace(providers=lambda kit: providers)
		with mock.patch.object(di, "_kit_loader", lambda: loader), mock.patch.object(di, "_run", fake_run), \
		     mock.patch.dict(os.environ, {"SESSION_MASTER_PROJECT_ID": "keep"}):
			one = di.run("code", "q", {"q": "x"})
			self.assertEqual((one["project_id"], one["text"], seen), ("home", "[home]\nrow\n", ["home"]))
			self.assertEqual(di.run("code", "q", {"q": "x", "project": "bogus"})["error"][1], "bad_request")
			everything = di.run("code", "q", {"q": "x", "project": "all"})
			self.assertEqual((everything["count"], [r["project_id"] for r in everything["projects"]]), (4, ["home", "other"]))
			failed = di.run("code", "q", {"q": "x", "project": "all", "fail": True})
			self.assertEqual(failed["error"][2], "[other] boom")
			self.assertEqual(os.environ["SESSION_MASTER_PROJECT_ID"], "keep")
		with mock.patch.object(di, "_kit_loader", lambda: SimpleNamespace(providers=lambda kit: SimpleNamespace(project_registry=lambda kit: None))), \
		     mock.patch.object(di, "_run", lambda *args: {"plain": True}):
			self.assertEqual(di.run("code", "q", {"q": "x"}), {"plain": True})


if __name__ == "__main__":
	unittest.main()
