#!/usr/bin/env python3
"""The four search ways (code / docs, MCP / REST API) each leave a metrics row the dashboard shows, and trimming keeps them."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]).resolve()
HOST = "127.0.0.1:8765"
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
            "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_VIA",
            "SESSION_MASTER_RAG_DIR", "SMK_SEARCH_NO_METRICS")
ROWS = ("code-search via MCP", "doc-search via MCP", "code-search via REST API", "doc-search via REST API")


class SearchWays(unittest.TestCase):
	"""One sample project; searches through the MCP server and the dashboard's REST handler."""

	def setUp(self):
		"""Create a project with a copy of the kit, a code file, a document and isolated state and index folders."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(tmp.name).resolve()
		self.proj, self.state = self.tmp / "proj", self.tmp / "state"
		(self.proj / "docs").mkdir(parents=True)
		(self.proj / ".claude").mkdir()
		(self.proj / "docs/a.md").write_text("# Alpha\n\nalpha searchable text\n", encoding="utf-8")
		(self.proj / "Sample.java").write_text("class Sample {\n void run() { ping(); }\n void ping() {}\n}\n", encoding="utf-8")
		self.kit = self.proj / "session-master-kit"
		self.kit.mkdir()
		tkit.copy_kit(str(self.kit), str(tkit.kit_dir(root=ROOT)), skip=(".state", "__pycache__", "plugins"))
		self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
		self.env.update(CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_MASTER_DIR=str(self.state),
		                CLAUDE_RAG_DIR=str(self.tmp / "rag"), MASTER_NO_STATS="1")
		self.metrics = self.state / "sqlite-metrics.jsonl"
		for script in ("code-search.py", "doc-search.py"):
			subprocess.run([sys.executable, "-I", str(self.kit / script), "index"], cwd=self.proj, env=self.env,
			               capture_output=True, timeout=60, check=True)

	def rows(self, tool, via):
		"""Return the recorded rows of one tool and route."""
		if not self.metrics.exists():
			return []
		rows = [json.loads(line) for line in self.metrics.read_text(encoding="utf-8").splitlines() if line.strip()]
		return [r for r in rows if r.get("tool") == tool and r.get("via") == via]

	def mcp(self, name, arguments):
		"""Run the MCP server on stdin: initialize, tools/list, then one tool call; return the call's result text."""
		requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
		             "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
		            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
		            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": name, "arguments": arguments}}]
		out = subprocess.run([sys.executable, "-I", str(self.kit / "search-mcp.py")], cwd=self.proj, env=self.env,
		                     input="".join(json.dumps(r) + "\n" for r in requests), capture_output=True, text=True,
		                     timeout=60, check=True).stdout
		replies = {m["id"]: m for m in map(json.loads, out.splitlines()) if "id" in m}
		self.assertIn(name, [t["name"] for t in replies[2]["result"]["tools"]])
		self.assertNotIn("error", replies[3])
		return "".join(c.get("text", "") for c in replies[3]["result"]["content"])

	def rest(self, route):
		"""Send one GET through the dashboard's v2 index dispatcher (it runs the search in a child process); return its data."""
		loader = tkit.kit_loader(self.kit / "kit_loader.py")
		api = loader.load("test_ways_v2", str(self.kit / "dashboard_api_v2.py"))
		providers = loader.load("test_ways_providers", str(self.kit / "providers" / "__init__.py"))
		api.bind({"P": providers, "M": SimpleNamespace(PROJECT=str(self.proj), STATE=str(self.state))})
		env = providers.child_env(str(self.proj), str(self.state))
		env.update(SESSION_MASTER_RAG_DIR=str(self.tmp / "rag"), CODE_SEARCH_DB=str(self.tmp / "rag" / "code.sqlite"))
		env.pop("SESSION_MASTER_HELPER_LLM", None)
		response = {}
		handler = SimpleNamespace(path="/api/v2/index/" + route, rfile=io.BytesIO(b""), wfile=io.BytesIO(),
		                          headers={"Host": HOST, "Origin": "http://" + HOST, "Content-Length": "0"},
		                          server=SimpleNamespace(server_port=8765), send_response=mock.Mock(),
		                          send_header=response.__setitem__, end_headers=mock.Mock())
		with mock.patch.dict(os.environ, env, clear=True):
			api.handle(handler, "GET", dict(server_id="test", write_lock=threading.Lock(), restarting=threading.Event()))
		text = handler.wfile.getvalue().decode()
		self.assertEqual(handler.send_response.call_args[0][0], 200, text)
		payload = json.loads(text)
		self.assertTrue(payload["ok"], text)
		return payload["data"]

	def test_code_search_via_mcp(self):
		"""search_code through the MCP server answers and records a code-search row with via=mcp."""
		self.assertIn("Sample", self.mcp("search_code", {"op": "def", "query": "Sample"}))
		self.assertTrue(self.rows("code-search", "mcp"))

	def test_docs_search_via_mcp(self):
		"""search_docs through the MCP server answers and records a doc-search row with via=mcp."""
		self.assertIn("alpha", self.mcp("search_docs", {"query": "alpha"}).lower())
		self.assertTrue(self.rows("doc-search", "mcp"))

	def test_code_search_via_rest(self):
		"""GET /api/v2/index/code answers and records a code-search row with via=http."""
		self.assertIn("Sample", self.rest("code?op=def&q=Sample")["text"])
		self.assertTrue(self.rows("code-search", "http"))

	def test_docs_search_via_rest(self):
		"""GET /api/v2/index/docs answers and records a doc-search row with via=http."""
		self.assertIn("alpha", self.rest("docs?q=alpha")["text"].lower())
		self.assertTrue(self.rows("doc-search", "http"))

	def test_trim_keeps_rare_rows(self):
		"""Trimming a busy CLI stream retains five calls per tool on each other route and a separate project."""
		self.state.mkdir(parents=True, exist_ok=True)
		now, lines = time.time(), []
		for i in range(5000):
			lines.append({"ts": now, "db": "rag/code.sqlite", "tool": "code-search", "op": "def", "ms": 1, "ok": True, "result_count": 1, "n": i})
			if i % 1000 == 0:
				for tool in ("code-search", "doc-search"):
					for via in ("mcp", "http"):
						lines.append({"ts": now, "db": "rag/x.sqlite", "tool": tool, "op": "q", "ms": 1, "ok": True, "via": via, "n": i})
		lines.extend([dict(lines[-1], ok=False), dict(lines[-1], project_id="other")])
		self.metrics.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
		self.assertGreater(self.metrics.stat().st_size, 262144)
		subprocess.run([sys.executable, "-I", str(self.kit / "code-search.py"), "def", "Sample"], cwd=self.proj, env=self.env,
		               capture_output=True, timeout=60, check=True)
		for tool in ("code-search", "doc-search"):
			for via in ("mcp", "http"):
				self.assertEqual(len(self.rows(tool, via)), 5 if via else 0, (tool, via))
		cli = [r for r in self.rows("code-search", None)]
		self.assertEqual(len(cli), 1024 + 2)
		self.assertEqual(cli[0]["n"], 5000 - 1023)
		self.assertFalse(cli[-3]["ok"])
		self.assertEqual(cli[-2]["project_id"], "other")

	def test_dashboard_shows_four_rows(self):
		"""The dashboard's SQLite data lists the four rows after one search each."""
		self.mcp("search_code", {"op": "def", "query": "Sample"})
		self.mcp("search_docs", {"query": "alpha"})
		self.rest("code?op=def&q=Sample")
		self.rest("docs?q=alpha")
		out = subprocess.run([sys.executable, "-I", str(self.kit / "dashboard.py"), "--json"], cwd=self.proj, env=self.env,
		                     capture_output=True, text=True, timeout=60, check=True).stdout
		reads = json.loads(out)["sqlite"]["rag_reads"]
		for name in ROWS:
			self.assertGreaterEqual(reads[name]["read_count"], 1, name)


load_tests = tkit.load_shard


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
