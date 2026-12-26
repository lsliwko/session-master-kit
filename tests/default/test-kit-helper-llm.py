#!/usr/bin/env python3
"""Helper configuration, parsing, locking and address selection. Real HTTP requests run in live-helper-llm."""
import http.server
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import sqlite_fixture  # noqa: E402
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), "..", ".."))
KIT = os.path.join(ROOT, "session-master-kit")
sys.path.insert(0, KIT)
sys.dont_write_bytecode = True	# no __pycache__ in the kit folder
import helper_llm as H  # noqa: E402

ENV_KEYS = ("SESSION_MASTER_HELPER_LLM", "SESSION_MASTER_OLLAMA_HOST", "OLLAMA_HOST", "SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR",
	"GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR",
	"CLAUDE_RAG_DIR", "CODE_SEARCH_DB")


class _Fake(http.server.BaseHTTPRequestHandler):
	"""Fake Ollama server: /api/tags, /api/chat, /api/generate, /api/embed, /api/embeddings; behaviour set by class fields."""
	hits = []	# (method, path)
	bodies = []	# decoded JSON request bodies
	hosts = []	# Host header of every GET /api/tags request
	no_chat = False	# /api/chat answers 404 (older server)
	no_embed = False	# /api/embed answers 404 (older server)
	delay = 0.0	# seconds before every POST answer
	answer = "2, 1"	# chat/generate answer text
	models = ["tiny-chat:1b", "tiny-embed:latest"]

	def _send(self, code, obj):
		"""Send OBJ as a JSON answer with status CODE."""
		body = json.dumps(obj).encode()
		self.send_response(code)
		self.send_header("Content-Type", "application/json")
		self.send_header("Content-Length", str(len(body)))
		self.end_headers()
		self.wfile.write(body)

	def do_GET(self):
		"""Answer /api/tags with the configured models."""
		type(self).hits.append(("GET", self.path))
		type(self).hosts.append(self.headers.get("Host"))
		if self.path == "/api/tags":
			self._send(200, {"models": [{"name": m} for m in type(self).models]})
		else:
			self._send(404, {"error": "404 page not found"})

	def do_POST(self):
		"""Answer the chat, generate and embedding endpoints for the fixture."""
		cls = type(self)
		cls.hits.append(("POST", self.path))
		data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
		cls.bodies.append(data)
		try:
			if self.path == "/api/chat" and not cls.no_chat:
				self._send(200, {"message": {"role": "assistant", "content": cls.answer, "thinking": "ignored"}, "done": True})
			elif self.path == "/api/generate":
				self._send(200, {"response": cls.answer, "done": True})
			elif self.path == "/api/embed" and not cls.no_embed:
				self._send(200, {"embeddings": [_vec(t) for t in data.get("input", [])]})
			elif self.path == "/api/embeddings":
				self._send(200, {"embedding": _vec(data.get("prompt", ""))})
			else:
				self._send(404, {"error": "404 page not found"} if self.path != "/api/chat" else {})
		except ConnectionError:	# the client gave up (reset, aborted or broken pipe)
			pass

	def log_message(self, *a):
		"""Keep test output quiet."""
		pass  # overrides the logging of BaseHTTPRequestHandler


def _vec(text):
	"""Return a fake embedding: texts about migration point one way, all others the other way."""
	return [1.0, 0.05] if "migration" in text.lower() else [0.05, 1.0]


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
	"""Threaded fake server (a slow request does not block the next one)."""
	daemon_threads = True


class HelperTest(unittest.TestCase):
	"""helper_llm.py functions and the doc-search / code-search / master.py integration against the fake server."""

	url = "http://127.0.0.1:8000"
	port = 8000

	def setUp(self):
		"""Clear env variables and fake-server state; create a temp project with a kit folder and a state folder."""
		self.saved = {k: os.environ.pop(k, None) for k in ENV_KEYS}
		_Fake.hits, _Fake.bodies = [], []
		_Fake.no_chat = _Fake.no_embed = False
		_Fake.delay = 0.0
		_Fake.answer = "2, 1"
		self.tmp = tempfile.mkdtemp(prefix="smk-helper-")
		self.proj = os.path.join(self.tmp, "proj")
		self.state = os.path.join(self.tmp, "state")
		self.kit = os.path.join(self.proj, "session-master-kit")	# a copy: master.py takes its project from its own folder
		os.makedirs(self.kit)
		tkit.copy_kit(self.kit, KIT)	# the whole kit tree (a new module or providers/<name>.py needs no test edit)
		os.makedirs(os.path.join(self.proj, "docs"))
		os.makedirs(self.state)

	def tearDown(self):
		"""Restore the environment and remove the temp folders."""
		for k, v in self.saved.items():
			os.environ.pop(k, None)
			if v is not None:
				os.environ[k] = v
		shutil.rmtree(self.tmp, ignore_errors=True)

	def cfg(self, **kw):
		"""Return helper settings for the fake server: enabled, with the given overrides."""
		raw = {"enabled": True, "host": self.url}
		raw.update(kw)
		return H.helper_config({"helper_llm": raw})

	def write_config(self, helper):
		"""Write the temp project's session-master-config.json with the given "helper_llm" value (code search scans src/ only)."""
		with open(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as f:
			f.write('{ // test\n helper_llm: %s,\n code_search: {roots: ["src"]},\n}\n' % json.dumps(helper))

	def run_tool(self, *argv, extra_env=None):
		"""Run a kit script (argv[0] relative to the kit folder) for the temp project; return (exit code, stdout, stderr)."""
		env = dict(os.environ, SESSION_MASTER_PROJECT_DIR=self.proj, SESSION_MASTER_DIR=self.state, CLAUDE_PROJECT_DIR=self.proj,
		           CLAUDE_MASTER_DIR=self.state, MASTER_NO_CAFFEINE="1", HOME=self.tmp)
		env.update(extra_env or {})
		p = subprocess.run([sys.executable, "-I", os.path.join(self.kit, argv[0])] + list(argv[1:]), cwd=self.proj, env=env,
		                   capture_output=True, text=True, timeout=120)
		return p.returncode, p.stdout, p.stderr

	def write_docs(self):
		"""Write two doc sections: keyword search ranks "Release" first, the fake embedding prefers "Notes" (migration)."""
		with open(os.path.join(self.proj, "docs", "guide.md"), "w", encoding="utf-8") as f:
			f.write("# Release\n\nrelease release release database database\n\n# Notes\n\nThe migration step runs after the database backup.\n")
		self.run_tool("doc-search.py", "index")	# a query alone never builds the index

	# ---- configuration ----

	def test_defaults_off(self):
		"""Without configuration the helper is off."""
		self.assertFalse(H.helper_config({})["enabled"])

	def test_config_values(self):
		"""A bare true enables it; values of the wrong type keep their defaults; the env switch wins."""
		self.assertTrue(H.helper_config({"helper_llm": True})["enabled"])
		c = H.helper_config({"helper_llm": {"enabled": "yes", "timeout": "x", "connect_timeout": -1, "model": 5}})
		self.assertEqual((c["enabled"], c["timeout"], c["connect_timeout"], c["model"]), (False, 120.0, 1.5, ""))
		os.environ["SESSION_MASTER_HELPER_LLM"] = "off"
		self.assertFalse(H.helper_config({"helper_llm": {"enabled": True}})["enabled"])
		os.environ["SESSION_MASTER_HELPER_LLM"] = "1"
		self.assertTrue(H.helper_config({})["enabled"])

	def test_index_uses_installed_model_identity(self):
		"""Search can reuse the exact installed version. A changed digest requires fresh vectors."""
		config = {"helper_llm": {"enabled": True, "embed_model": "tiny-embed", "embed_db": "vectors.db"}}
		cfg = H.helper_config(config, self.state, self.proj)
		model = {"name": "tiny-embed:latest", "digest": "one"}
		with mock.patch.object(H, "_index_texts", return_value=["section"]), \
		     mock.patch.object(H, "check_reachable"), \
		     mock.patch.object(H, "_http", return_value={"models": [model]}), \
		     mock.patch.object(H, "embed", return_value=[[3, 4]]) as embed:
			for digest in ("one", "one", "two"):
				model["digest"] = digest
				self.assertEqual(H.cli(["index"], config, self.state, self.proj), 0)
				tag = "tiny-embed:latest@" + digest
				db = H._embed_db(self.state, cfg["embed_db"])
				try:
					self.assertIn(H._key(tag, "section"), dict(H.cached_units(db, tag, [H._key(tag, "section")])))
				finally:
					db.close()
			self.assertEqual(embed.call_count, 2)
			self.assertEqual(embed.call_args.args[0]["embed_model"], "tiny-embed")

	def test_custom_embedding_cache(self):
		"""Opening an empty batch creates only the selected file and parents without making a model request."""
		with mock.patch.dict(os.environ, HOME=self.tmp, USERPROFILE=self.tmp):
			for value, expected in (("indexes/embed.db", os.path.join(self.proj, "indexes", "embed.db")),
			                        ("~/nested/cache.db", os.path.join(self.tmp, "nested", "cache.db"))):
				raw = {"helper_llm": {"enabled": False, "embed_model": "test", "embed_db": value}}
				cfg = H.helper_config(raw, self.state, self.proj)
				self.assertEqual(cfg["embed_db"], expected)
				self.assertEqual(H.cached_embeddings(cfg, self.state, [], 0), [])
				self.assertTrue(os.path.isfile(expected))
		self.assertFalse(os.path.exists(os.path.join(self.state, "helper-embed.sqlite")))

	def test_host_default_from_ollama_setting(self):
		"""Without helper_llm.host the kit's Ollama host setting is used."""
		os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://gpu-box.example:1234"
		self.assertEqual(H.base_url(H.helper_config({"helper_llm": True})), "http://gpu-box.example:1234")
		self.assertEqual(H.base_url(self.cfg()), self.url)

	# ---- requests ----

	def test_busy_lock_skips(self):
		"""While another request holds the lock, a second request gets none and the server gets no request."""
		lock = H.try_lock(self.state, 3600)	# a long `helper index` run
		self.assertTrue(lock)
		self.assertIsNone(H.try_lock(self.state, 1))
		self.assertEqual(_Fake.hits, [])
		H.unlock(lock)
		crashed = H.try_lock(self.state, -1)	# expired at once: a crashed request's lock is taken over
		newer = H.try_lock(self.state, 60)
		self.assertTrue(crashed and newer)
		H.unlock(crashed)	# the old holder must not remove the new holder's lock
		self.assertIsNone(H.try_lock(self.state, 60))
		H.unlock(newer)
		self.assertFalse(os.path.exists(os.path.join(self.state, H.LOCK_FILE)))

	def test_hooks_never_use_helper(self):
		"""No hook script and no hook code of master.py loads the helper module."""
		names = [n for n in os.listdir(KIT) if n.endswith("-hook.py")] + [os.path.relpath(tkit.master_source("def hook():", folder=KIT), KIT), "platform_compat.py"]
		names += [os.path.join("providers", n) for n in sorted(os.listdir(os.path.join(KIT, "providers"))) if n.endswith(".py")]	# the registry and the provider files; hooks load them
		for n in names:
			with open(os.path.join(KIT, n), encoding="utf-8") as f:
				text = f.read()
			self.assertNotIn("helper_llm.py", text, n)	# the module is never loaded; providers.py only reads the "helper_llm" config key
			self.assertNotIn("import helper_llm", text, n)

	# ---- integration ----

class EmbedCacheOpenTest(unittest.TestCase):
	"""The embedding cache connection."""

	def test_failed_open_closes_its_connection(self):
		"""A failure in any statement of the open, Ctrl-C too, leaves no open handle."""
		with tempfile.TemporaryDirectory() as tmp:
			sqlite_fixture.check_open(self, lambda: H._embed_db(tmp, os.path.join(tmp, "e.sqlite")), 4)


class ResolverTest(unittest.TestCase):
	"""T115: host names are resolved IPv4 first, with an AF_UNSPEC fallback unless "ipv4_only" is set (fake resolver, fake server)."""

	NAME = "gpu-box.local"

	url = "http://127.0.0.1:8000"
	port = 8000

	def setUp(self):
		"""Install a fake socket.getaddrinfo that records its address families and clear the resolver cache."""
		self.P = H._providers()
		self.P._RESOLVE_CACHE.clear()
		self.calls = []
		self.v4 = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
		self.any = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 0))]
		self.has_v4 = True
		self.real = socket.getaddrinfo
		_Fake.hosts = []
		test = self

		def resolver(host, port, family=0, type=0, proto=0, flags=0):
			"""Answer NAME only: AF_INET gives the IPv4 address when the test has one, AF_UNSPEC the IPv6 address."""
			if host != test.NAME:
				return test.real(host, port, family, type, proto, flags)
			test.calls.append(family)
			if family == socket.AF_INET:
				if test.has_v4:
					return test.v4
				raise socket.gaierror("no IPv4 address")
			return test.any
		socket.getaddrinfo = resolver

	def tearDown(self):
		"""Restore socket.getaddrinfo and clear the resolver cache."""
		socket.getaddrinfo = self.real
		self.P._RESOLVE_CACHE.clear()

	def cfg(self, **kw):
		"""Return helper settings for NAME on the fake server's port."""
		raw = {"enabled": True, "host": "http://%s:%d" % (self.NAME, self.port)}
		raw.update(kw)
		return H.helper_config({"helper_llm": raw})

	def test_fallback_to_unspec_without_ipv4(self):
		"""A name without an IPv4 address is looked up again with AF_UNSPEC (the IPv6 address is bracketed in the URL)."""
		self.has_v4 = False
		url, host = self.P.resolve_url("http://%s:%d/api/tags" % (self.NAME, self.port))
		self.assertEqual(self.calls, [socket.AF_INET, socket.AF_UNSPEC])
		self.assertEqual(url, "http://[fe80::1]:%d/api/tags" % self.port)
		self.assertEqual(host, "%s:%d" % (self.NAME, self.port))

	def test_unresolvable_name_raises_once(self):
		"""A name without any address raises OSError; the next call within the failure TTL does not look it up again."""
		self.has_v4, self.any = False, []
		for _ in range(2):
			with self.assertRaises(OSError):
				self.P.resolve_url("http://%s:%d/api/tags" % (self.NAME, self.port))
		self.assertEqual(self.calls, [socket.AF_INET, socket.AF_UNSPEC])

	def test_ipv4_only_has_no_fallback(self):
		"""ipv4_only never asks for AF_UNSPEC: a name without an IPv4 address is unreachable."""
		self.has_v4 = False
		cfg = self.cfg(ipv4_only=True)
		self.assertTrue(cfg["ipv4_only"])
		with self.assertRaises(H.HelperError):
			H.list_models(cfg)
		with self.assertRaises(H.HelperError):
			H.check_reachable(cfg)
		self.assertEqual(set(self.calls), {socket.AF_INET})

	def test_literals_loopback_and_https_unchanged(self):
		"""Address literals, loopback names and https URLs are not resolved."""
		for u in ("http://127.0.0.1:1/x", "http://localhost:1/x", "http://[::1]:1/x", "https://%s/x" % self.NAME):
			self.assertEqual(self.P.resolve_url(u), (u, None))
		self.assertEqual(self.calls, [])

	def test_ollama_probe_follows_switch(self):
		"""providers.ollama_ipv4_only reads helper_llm.ipv4_only from the configuration."""
		self.assertTrue(self.P.ollama_ipv4_only({"helper_llm": {"ipv4_only": True}}))
		self.assertFalse(self.P.ollama_ipv4_only({"helper_llm": {"enabled": True}}))
		self.assertFalse(self.P.ollama_ipv4_only({}))


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
