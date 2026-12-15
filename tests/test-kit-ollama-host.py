#!/usr/bin/env python3
"""Ollama host selection and model probe: configured host, precedence, IPv4-first name lookup, cached results."""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))
import providers as P  # noqa: E402

ENV_KEYS = ("SESSION_MASTER_OLLAMA_HOST", "OLLAMA_HOST", "SESSION_MASTER_OLLAMA_MODELS", "SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR",
	"GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR")


class _Tags(http.server.BaseHTTPRequestHandler):
	"""Minimal /api/tags server that counts its requests."""
	hits = 0

	def do_GET(self):
		"""Answer /api/tags with one model; anything else is 404."""
		if self.path != "/api/tags":
			self.send_response(404)
			self.end_headers()
			return
		type(self).hits += 1
		body = json.dumps({"models": [{"name": "tiny:1b"}]}).encode()
		self.send_response(200)
		self.send_header("Content-Type", "application/json")
		self.send_header("Content-Length", str(len(body)))
		self.end_headers()
		self.wfile.write(body)

	def log_message(self, *a):
		"""Keep test output quiet."""
		pass  # overrides the logging of BaseHTTPRequestHandler


class OllamaHostTest(unittest.TestCase):
	"""ollama_host_setting(), ollama_base_url() and probe_ollama_models() with a temp project and a local fake server."""

	def setUp(self):
		"""Clear the Ollama env variables and caches; create a temp project with a kit folder."""
		self.saved = {k: os.environ.pop(k, None) for k in ENV_KEYS}
		self.tmp = tempfile.mkdtemp(prefix="smk-ollama-")
		os.makedirs(os.path.join(self.tmp, "session-master-kit"))
		os.environ["SESSION_MASTER_PROJECT_DIR"] = self.tmp
		P._OLLAMA_PROBE_CACHE.clear()
		P._RESOLVE_CACHE.clear()

	def tearDown(self):
		"""Restore the environment and remove the temp project."""
		for k, v in self.saved.items():
			os.environ.pop(k, None)
			if v is not None:
				os.environ[k] = v
		shutil.rmtree(self.tmp, ignore_errors=True)

	def write_config(self, text):
		"""Write session-master-config.json (JSON5) into the temp project's kit folder."""
		with open(os.path.join(self.tmp, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as f:
			f.write(text)

	def test_default_is_loopback(self):
		"""Without env or config the base URL is the local default."""
		self.assertEqual(P.ollama_base_url(), "http://127.0.0.1:11434")

	def test_config_host(self):
		"""ollama_host in the JSON5 configuration is used and gets the default port."""
		self.write_config('{ // remote box\n ollama_host: "http://gpu-box.local", }')
		self.assertEqual(P.ollama_base_url(), "http://gpu-box.local:11434")

	def test_config_without_project_variable(self):
		"""Without a project variable the configuration of the project above the installed kit folder is used (ollama_host, ipv4_only)."""
		shutil.rmtree(os.path.join(self.tmp, "session-master-kit"))
		shutil.copytree(os.path.join(ROOT, "session-master-kit"), os.path.join(self.tmp, "session-master-kit"),
			ignore=shutil.ignore_patterns("__pycache__", ".state", "session-master*.json"))
		self.write_config('{ollama_host: "http://gpu-box.local", helper_llm: {ipv4_only: true}}')
		env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
		code = ("import sys; sys.path.insert(0, sys.argv[1]); import providers as P; "
			"print(P.ollama_base_url(), P.get_provider('ollama')._ipv4_only())")
		r = subprocess.run([sys.executable, "-c", code, os.path.join(self.tmp, "session-master-kit")], cwd=self.tmp, env=env,
			capture_output=True, text=True, timeout=60)
		self.assertEqual(r.stdout.strip(), "http://gpu-box.local:11434 True", r.stderr)

	def test_precedence(self):
		"""SESSION_MASTER_OLLAMA_HOST beats the configuration, which beats OLLAMA_HOST (often a bind address)."""
		self.write_config('{ollama_host: "http://cfg-host:1"}')
		os.environ["OLLAMA_HOST"] = "0.0.0.0"
		self.assertEqual(P.ollama_base_url(), "http://cfg-host:1")
		os.environ["SESSION_MASTER_OLLAMA_HOST"] = "env-host:2"
		self.assertEqual(P.ollama_base_url(), "http://env-host:2")
		os.environ.pop("SESSION_MASTER_OLLAMA_HOST")
		self.write_config("{}")
		self.assertEqual(P.ollama_base_url(), "http://127.0.0.1:11434")

	def test_ipv4_url(self):
		"""Names resolve to an IPv4 address; literals and loopback names stay unchanged."""
		self.assertEqual(P._ipv4_url("http://localhost:11434/api/tags"), "http://localhost:11434/api/tags")
		self.assertEqual(P._ipv4_url("http://10.1.2.3:11434/x"), "http://10.1.2.3:11434/x")
		self.assertEqual(P._ipv4_url("http://[::1]:11434/x"), "http://[::1]:11434/x")
		P._RESOLVE_CACHE["gpu-box.local"] = (__import__("time").time(), "192.0.2.7")
		self.assertEqual(P._ipv4_url("http://gpu-box.local:11434/api/tags"), "http://192.0.2.7:11434/api/tags")

	def test_local_probe_not_cached(self):
		"""A loopback server reports its models and is asked again on every probe (no cache)."""
		srv = http.server.HTTPServer(("127.0.0.1", 0), _Tags)
		threading.Thread(target=srv.serve_forever, daemon=True).start()
		try:
			os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://127.0.0.1:%d" % srv.server_address[1]
			_Tags.hits = 0
			self.assertEqual(P.probe_ollama_models(), ("available", ["tiny:1b"]))
			self.assertEqual(P.detect_ollama_models(), ["tiny:1b"])
			self.assertEqual(_Tags.hits, 2)
		finally:
			srv.shutdown()
			srv.server_close()

	def test_remote_probe_cached(self):
		"""A server on another host is asked once per TTL with a 3-10 s timeout; failures are cached too."""
		os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://gpu-box.example:11434"
		calls = []

		def answer_tags(url, timeout):
			"""Record the call and answer like a server with one model."""
			calls.append((url, timeout))
			return "available", ["tiny:1b"]

		real = P._probe_ollama_url
		P._probe_ollama_url = answer_tags
		try:
			self.assertEqual(P.probe_ollama_models(), ("available", ["tiny:1b"]))
			self.assertEqual(P.probe_ollama_models(), ("available", ["tiny:1b"]))
			self.assertEqual(calls, [("http://gpu-box.example:11434/api/tags", 0.5)])
		finally:
			P._probe_ollama_url = real
		os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://unreachable.invalid:11434"
		self.assertEqual(P.probe_ollama_models(), ("unavailable", []))
		self.assertEqual(P._OLLAMA_PROBE_CACHE["http://unreachable.invalid:11434/api/tags"][1], "unavailable")

	def test_expired_remote_answer_does_not_wait(self):
		"""An expired answer is returned at once; one background thread asks the server again and updates the cache."""
		url = "http://gpu-box.example:11434/api/tags"
		os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://gpu-box.example:11434"
		release, calls = threading.Event(), []

		def slow_answer(url, timeout):
			"""Answer only after RELEASE is set."""
			calls.append(url)
			release.wait(10)
			return "available", ["new:1b"]

		real = P._probe_ollama_url
		P._probe_ollama_url = slow_answer
		try:
			P._OLLAMA_PROBE_CACHE[url] = (0, "unavailable", [])
			self.assertEqual(P.probe_ollama_models(), ("unavailable", []))
			self.assertEqual(P.probe_ollama_models(), ("unavailable", []))
			release.set()
			for _ in range(500):
				if P._OLLAMA_PROBE_CACHE[url][0]:
					break
				threading.Event().wait(0.01)
			self.assertEqual(P.probe_ollama_models(), ("available", ["new:1b"]))
			self.assertEqual(len(calls), 1)
		finally:
			release.set()
			P._probe_ollama_url = real

	def test_unreachable_local(self):
		"""A closed local port is reported as unavailable."""
		os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://127.0.0.1:9"
		self.assertEqual(P.probe_ollama_models(), ("unavailable", []))

	def test_models_override(self):
		"""SESSION_MASTER_OLLAMA_MODELS still wins for deterministic tests."""
		os.environ["SESSION_MASTER_OLLAMA_MODELS"] = "a:1, b:2"
		self.assertEqual(P.probe_ollama_models(), ("available", ["a:1", "b:2"]))


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
