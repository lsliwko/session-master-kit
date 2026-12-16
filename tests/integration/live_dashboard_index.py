"""Live scenarios for test-kit-dashboard-index.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-dashboard-index")
SCRIPTS = base.SCRIPTS
contextlib = base.contextlib
http = base.http
json = base.json
shutil = base.shutil
subprocess = base.subprocess
time = base.time
urlencode = base.urlencode


class IndexAPI(base.IndexAPI):
	"""Compare index responses across the CLI, HTTP and MCP and check path handling."""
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


if __name__ == "__main__":
	cases.run(IndexAPI)
