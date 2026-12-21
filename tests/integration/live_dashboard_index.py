"""Live scenarios for test-kit-dashboard-index.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-dashboard-index")
SCRIPTS = base.SCRIPTS
contextlib = base.contextlib
json = base.json
shutil = base.shutil
subprocess = base.subprocess


class IndexWorker(base.IndexWorker):
	"""Compare index responses across the CLI, the shared worker and MCP and check path handling."""
	def search_fixture(self):
		"""Build the same project-local catalog for every way of searching."""
		(self.project / ".claude").mkdir(exist_ok=True)
		adapters = {"label": ["labels.jsonl"]}
		conf = {"doc_search": {"catalog": True, "queries": adapters}, "code_search": {"queries": adapters}}
		(self.project / ".claude/session-master-config.json").write_text(json.dumps(conf), encoding="utf-8")
		(self.project / "tools").mkdir()
		(self.project / "tools/a.py").write_text('"""Verify bundles."""\n', encoding="utf-8")
		(self.project / "docs/tools.md").write_text("Run tools/a.py --fast\n", encoding="utf-8")
		(self.project / "docs/decisions.md").write_text("2025-01-01: Verify bundles locally\n", encoding="utf-8")
		(self.project / "labels.jsonl").write_text('{"name":"greeting","text":"bonjour"}\n', encoding="utf-8")
		(self.project / "Counter.java").write_text("class Counter {\n int total = 0;\n void grow() { total++; }\n"
		                                           " void set(int[] slots) { slots[0] = total; }\n}\n", encoding="utf-8")

	def test_cli_parity(self):
		"""Compare every operation to the tool, including formatting, limits and empty results."""
		self.search_fixture()
		for kind in SCRIPTS:
			self.cli(kind, "index")
		for kind, op, term in (("code", "def", "Sample"), ("code", "q", "Sample"), ("code", "outline", "Sample"),
		                       ("code", "callers", "ping"), ("code", "uses", "Sample"), ("code", "hier", "Sample"),
		                       ("code", "callees", "run"), ("docs", "q", "sample"), ("docs", "section", "Guide"),
		                       ("code", "writers", "Counter.total"), ("docs", "toc", "a.md"), ("docs", "tool", "bundles"),
		                       ("docs", "usage", "tools/a.py"), ("docs", "decision", "bundles"),
		                       ("code", "local", "greeting"), ("docs", "local", "greeting")):
			with self.subTest(op=op, kind=kind):
				params = {"q": term, "limit": None}
				args = [op, "--no-index"]
				if op == "local":
					params["adapter"] = "label"
					args.append("label")
				if op == "writers":
					params["no_init"] = True
					args.append("--no-init")
				if op == "decision":
					params["since"] = "2025-01-01"
					args.extend(["--since", params["since"]])
				if op == "section":
					params["file"] = "docs/a.md"
					args.append("docs/a.md")
				if op == "q":
					params["limit"] = 1
					args.extend(["-k", "1"])
				expected = self.cli(kind, *args, term)
				self.assertEqual(self.worker(kind, op, **params)["text"], expected)
		self.assertEqual(self.worker("code", "outline", q="Sample.java", limit=1)["count"], 1)
		self.assertEqual(self.worker("code", "outline", q="Sample", limit=1)["count"], 1)
		self.assertEqual(self.worker("code", "def", q="' OR 1=1 --", limit=None)["count"], 0)
		self.assertEqual(self.worker("docs", "q", q="--help", limit=None)["count"], 0)
		self.assertEqual(self.worker("code", "writers", q="total", limit=None)["count"], 2)
		self.assertEqual(self.worker("code", "writers", q="total", limit=None, no_init=True)["count"], 1)
		write = self.worker("code", "writers", q="Counter.slots", limit=None, no_init=True)
		self.assertEqual(write["count"], 1)
		self.assertIn("Counter.java:4  in Counter.set", write["text"])
		self.assertIn("slots[0] = total", write["text"])
		di = base._kit_loader(self.kit).load("live_dashboard_index", str(self.kit / "dashboard_index.py"))
		for kind, params in (("code", {"op": "writers", "query": "total", "no_init": 1}),
		                     ("docs", {"op": "decision", "query": "x", "since": "yesterday"})):
			with self.assertRaises(ValueError):
				di.query_options(kind, params)
		self.worker("docs", "local", 400, q="test", limit=None, adapter="missing")
		self.assertEqual(self.worker("docs", "toc", q="a.md", limit=1)["count"], 1)
		(self.project / "tools/a.py").write_text('"""Inspect snapshots."""\n', encoding="utf-8")
		self.cli("docs", "index")
		self.assertEqual(self.worker("docs", "tool", q="snapshots", limit=None)["count"], 1)
		self.assertEqual(self.worker("docs", "tool", q="bundles", limit=None)["count"], 0)
		metrics = (self.state / "sqlite-metrics.jsonl").read_text(encoding="utf-8")
		self.assertNotIn("snapshots", metrics)
		self.assertTrue(any(r["op"] == "tool" and r["result_count"] == 1
		                    for r in map(json.loads, metrics.splitlines())))

	def test_paths(self):
		"""Reject traversal and symlinks in the paths of worker reads."""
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
			self.worker("code", "outline", 400, q=path, limit=None)
			self.worker("docs", "section", 400, q="Guide", file=path, limit=None)

	def test_mcp_worker_parity(self):
		"""Send every search op to MCP over stdin and compare each reply with the worker's text."""
		self.search_fixture()
		(self.project / ".git").mkdir()
		(self.project / "docs/b.md").write_text("# Other\n\nA sample résumé.\n", encoding="utf-8")
		for kind in SCRIPTS:
			self.cli(kind, "index")
		kit = self.project / "session-master-kit"
		shutil.move(self.kit, kit)
		self.kit = kit
		env = self.env
		cases = (
			("code", "Sample", {"limit": 1}, "Sample.java"),
			("code", "Sample", {"op": "q"}, "Sample.java"),
			("code", "ping", {"op": "def", "limit": 100}, "ping"),
			("code", "Sample.java", {"op": "outline", "limit": 1}, "Sample"),
			("code", "ping", {"op": "callers", "limit": 1}, "run"),
			("code", "run", {"op": "callees"}, "ping"),
			("code", "Sample", {"op": "uses"}, "Sample.java"),
			("code", "Sample", {"op": "hier"}, "Sample"),
			("code", "total", {"op": "writers", "no_init": True}, "1 assignment of total"),
			("code", "greeting", {"op": "local", "adapter": "label"}, "bonjour"),
			("docs", "greeting", {"op": "local", "adapter": "label"}, "bonjour"),
			("docs", "docs/a.md", {"op": "toc", "limit": 1}, "Guide"),
			("docs", "bundles", {"op": "tool"}, "tools/a.py"),
			("docs", "tools/a.py", {"op": "usage"}, "--fast"),
			("docs", "bundles", {"op": "decision", "since": "2024-12-31"}, "locally"),
			("docs", "sample", {"op": "q"}, "docs/a.md"),
			("docs", "sample", {"limit": 1}, "docs/"),
			("docs", "résumé", {"op": "q"}, "résumé"),
			("docs", "Guide", {"op": "section", "file": "docs/a.md", "limit": 1}, "Guide"),
			("docs", "unmatchedterm", {"op": "q"}, "no match"),
		)
		requests = [dict(jsonrpc="2.0", id=i, method="tools/call",
		                 params={"name": "search_" + kind, "arguments": {"query": term, **options}})
		            for i, (kind, term, options, _) in enumerate(cases)]
		mcp = subprocess.run([sys.executable, "-I", str(kit / "search-mcp.py")], cwd=self.project / "docs", env=env,
		                     input="\n".join(map(json.dumps, requests)), text=True, encoding="utf-8",
		                     capture_output=True, timeout=60, check=True)
		replies = list(map(json.loads, mcp.stdout.splitlines()))
		self.assertEqual(len(replies), len(cases))
		for i, ((kind, term, options, match), reply) in enumerate(zip(cases, replies)):
			with self.subTest(kind=kind, options=options):
				params = {k: v for k, v in options.items() if k != "op"}
				text = self.worker(kind, options.get("op", "q"), q=term, **dict({"limit": None}, **params))["text"]
				self.assertIn(match, text)
				self.assertEqual(reply.get("id"), i)
				self.assertEqual(reply.get("result"), {"content": [{"type": "text", "text": text}]}, reply)
				if options.get("limit") == 1 and kind == "docs" and "op" not in options:
					self.assertEqual(text.count("## "), 1)


if __name__ == "__main__":
	cases.run(IndexWorker)
