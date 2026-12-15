#!/usr/bin/env python3
"""Optional helper LLM (helper_llm.py): configuration, Ollama endpoints, fallbacks, search reranking and `master.py helper`.

Every request goes to a fake Ollama-compatible server on 127.0.0.1 started by the test; no real model is needed.
"""
import http.server
import importlib.util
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

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), ".."))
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
		"""Answer the chat, generate and embedding endpoints after the configured delay."""
		cls = type(self)
		cls.hits.append(("POST", self.path))
		data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
		cls.bodies.append(data)
		if cls.delay:
			time.sleep(cls.delay)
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


def _free_port():
	"""Return a local TCP port nobody listens on."""
	s = socket.socket()
	s.bind(("127.0.0.1", 0))
	port = s.getsockname()[1]
	s.close()
	return port


class HelperTest(unittest.TestCase):
	"""helper_llm.py functions and the doc-search / code-search / master.py integration against the fake server."""

	@classmethod
	def setUpClass(cls):
		"""Start the fake server once."""
		cls.srv = _Server(("127.0.0.1", 0), _Fake)
		threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
		cls.url = "http://127.0.0.1:%d" % cls.srv.server_address[1]

	@classmethod
	def tearDownClass(cls):
		"""Stop the fake server."""
		cls.srv.shutdown()
		cls.srv.server_close()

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
		spec = importlib.util.spec_from_file_location("kitcopy", os.path.join(ROOT, "tests", "kitcopy.py"))
		kitcopy = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(kitcopy)
		kitcopy.copy_kit(self.kit, KIT)	# the whole kit tree (a new module or providers/<name>.py needs no test edit)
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
		raw = {"enabled": True, "host": self.url, "search_timeout": 5}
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
		"""Without configuration the helper is off and search reranking is disabled."""
		c = H.helper_config({})
		self.assertFalse(c["enabled"])
		self.assertIsNone(H.search_mode(c))
		self.assertEqual(c["rerank_top_n"], 12)

	def test_config_values(self):
		"""A bare true enables it; values of the wrong type keep their defaults; the env switch wins."""
		self.assertTrue(H.helper_config({"helper_llm": True})["enabled"])
		c = H.helper_config({"helper_llm": {"enabled": "yes", "timeout": "x", "search_timeout": -1, "rerank_top_n": 1, "model": 5}})
		self.assertEqual((c["enabled"], c["timeout"], c["search_timeout"], c["rerank_top_n"], c["model"]), (False, 120.0, 8.0, 12, ""))
		os.environ["SESSION_MASTER_HELPER_LLM"] = "off"
		self.assertFalse(H.helper_config({"helper_llm": {"enabled": True}})["enabled"])
		os.environ["SESSION_MASTER_HELPER_LLM"] = "1"
		self.assertTrue(H.helper_config({})["enabled"])

	def test_search_mode(self):
		"""Embedding model -> embed, only a chat model -> chat, search false or no model -> None."""
		self.assertEqual(H.search_mode(self.cfg(model="m", embed_model="e")), "embed")
		self.assertEqual(H.search_mode(self.cfg(model="m")), "chat")
		self.assertIsNone(H.search_mode(self.cfg()))
		self.assertIsNone(H.search_mode(self.cfg(model="m", search=False)))

	def test_host_default_from_ollama_setting(self):
		"""Without helper_llm.host the kit's Ollama host setting is used."""
		os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://gpu-box.example:1234"
		self.assertEqual(H.base_url(H.helper_config({"helper_llm": True})), "http://gpu-box.example:1234")
		self.assertEqual(H.base_url(self.cfg()), self.url)

	def test_parse_order(self):
		"""Valid numbers first (deduplicated), the rest in the old order; no valid number -> None."""
		self.assertEqual(H.parse_order("3, 1, 3, 9", 4), [2, 0, 1, 3])
		self.assertEqual(H.parse_order("[2] then [1]", 2), [1, 0])
		self.assertIsNone(H.parse_order("none of them", 3))
		self.assertIsNone(H.parse_order("0, 7", 3))

	# ---- requests ----

	def test_off_sends_nothing(self):
		"""Helper off: rerank returns no order and no note, and the server gets no request."""
		order, note = H.rerank(H.helper_config({}), self.state, "q", ["a", "b"])
		self.assertEqual((order, note), (None, None))
		self.assertEqual(_Fake.hits, [])

	def test_chat_rerank(self):
		"""Chat mode: the answer's numbers become the order; options are sent; the log holds timing but no text."""
		order, note = H.rerank(self.cfg(model="tiny-chat:1b"), self.state, "secret query words", ["first doc", "second doc", "third"])
		self.assertEqual(order, [1, 0, 2])
		self.assertIn("reranked by helper tiny-chat:1b (chat, 3 results", note)
		self.assertEqual(_Fake.hits, [("POST", "/api/chat")])
		self.assertEqual(_Fake.bodies[0]["options"], {"temperature": 0})
		self.assertFalse(_Fake.bodies[0]["stream"])
		with open(os.path.join(self.state, H.LOG_FILE), encoding="utf-8") as f:
			log = f.read()
		self.assertIn('"op":"rerank"', log)
		self.assertNotIn("secret", log)
		self.assertFalse(os.path.exists(os.path.join(self.state, H.LOCK_FILE)))

	def test_generate_fallback(self):
		"""A server without /api/chat is asked via /api/generate; the thinking field never reaches the answer."""
		_Fake.no_chat = True
		self.assertEqual(H.chat(self.cfg(model="tiny-chat:1b"), "hello", system="sys"), "2, 1")
		self.assertEqual([h[1] for h in _Fake.hits], ["/api/chat", "/api/generate"])
		self.assertEqual(_Fake.bodies[1]["system"], "sys")
		_Fake.no_chat = False
		self.assertEqual(H.chat(self.cfg(model="tiny-chat:1b"), "hello"), "2, 1")

	def test_embed_rerank_and_cache(self):
		"""Embed mode ranks by cosine similarity; a repeated query is answered from the cache without a request."""
		docs = ["release release database", "the migration step", "other text"]
		cfg = self.cfg(model="tiny-chat:1b", embed_model="tiny-embed")
		order, note = H.rerank(cfg, self.state, "database migration", docs)
		self.assertEqual(order[0], 1)
		self.assertIn("(embed, 3 results", note)
		self.assertEqual(_Fake.hits, [("POST", "/api/embed")])
		self.assertEqual(len(_Fake.bodies[0]["input"]), 4)
		_Fake.hits = []
		order2, _ = H.rerank(cfg, self.state, "database migration", docs)
		self.assertEqual((order2, _Fake.hits), (order, []))

	def test_embeddings_fallback(self):
		"""A server without /api/embed is asked once per text via /api/embeddings."""
		_Fake.no_embed = True
		vecs = H.embed(self.cfg(embed_model="tiny-embed"), ["migration", "x"])
		self.assertEqual(vecs, [[1.0, 0.05], [0.05, 1.0]])
		self.assertEqual([h[1] for h in _Fake.hits], ["/api/embed", "/api/embeddings", "/api/embeddings"])

	def test_unreachable_marks_down(self):
		"""A closed port: no order, a skip marker; the next call is skipped without a connection attempt."""
		cfg = H.helper_config({"helper_llm": {"enabled": True, "model": "m", "host": "http://127.0.0.1:%d" % _free_port()}})
		with mock.patch.object(socket, "create_connection", side_effect=socket.create_connection) as connect:
			order, note = H.rerank(cfg, self.state, "q", ["a", "b"])
			self.assertIsNone(order)
			self.assertIn("unreachable", note)
			self.assertEqual(connect.call_count, 1)	# one attempt with the short limit; no wall-clock check (Windows uses the whole limit)
			self.assertLessEqual(connect.call_args[1]["timeout"], 1.5)
			order, note = H.rerank(cfg, self.state, "q", ["a", "b"])
			self.assertEqual(connect.call_count, 1)
		self.assertIsNone(order)
		self.assertIn("helper skipped", note)
		self.assertIsNotNone(H.down_reason(self.state, cfg))

	def test_slow_server_times_out(self):
		"""A server slower than search_timeout: keyword order after about the budget, never longer."""
		_Fake.delay = 2.0
		cfg = self.cfg(model="tiny-chat:1b", search_timeout=0.6)
		t0 = time.monotonic()
		order, note = H.rerank(cfg, self.state, "q", ["a", "b"])
		took = time.monotonic() - t0
		self.assertIsNone(order)
		self.assertIn("timeout", note)
		self.assertLess(took, 1.8)

	def test_busy_lock_skips(self):
		"""While another request holds the lock, rerank returns at once without a request."""
		lock = H.try_lock(self.state, 3600)	# a long `helper index` run
		self.assertTrue(lock)
		self.assertIsNone(H.try_lock(self.state, 1))
		order, note = H.rerank(self.cfg(model="tiny-chat:1b", search_timeout=0.5), self.state, "q", ["a", "b"])
		self.assertEqual((order, _Fake.hits), (None, []))
		self.assertIn("busy", note)
		H.unlock(lock)
		crashed = H.try_lock(self.state, -1)	# expired at once: a crashed request's lock is taken over
		newer = H.try_lock(self.state, 60)
		self.assertTrue(crashed and newer)
		H.unlock(crashed)	# the old holder must not remove the new holder's lock
		self.assertIsNone(H.try_lock(self.state, 60))
		H.unlock(newer)
		self.assertFalse(os.path.exists(os.path.join(self.state, H.LOCK_FILE)))

	def test_unparsable_answer_not_marked_down(self):
		"""An answer without passage numbers keeps the keyword order but does not mark the server down."""
		_Fake.answer = "I cannot tell."
		order, note = H.rerank(self.cfg(model="tiny-chat:1b"), self.state, "q", ["a", "b"])
		self.assertIsNone(order)
		self.assertIn("named no passage", note)
		self.assertIsNone(H.down_reason(self.state, self.cfg(model="tiny-chat:1b")))

	def test_hooks_never_use_helper(self):
		"""No hook script and no hook code of master.py loads the helper module."""
		names = [n for n in os.listdir(KIT) if n.endswith("-hook.py")] + ["master_hooks.py", "platform_compat.py"]
		names += [os.path.join("providers", n) for n in sorted(os.listdir(os.path.join(KIT, "providers"))) if n.endswith(".py")]	# the registry and the provider files; hooks load them
		for n in names:
			with open(os.path.join(KIT, n), encoding="utf-8") as f:
				text = f.read()
			self.assertNotIn("helper_llm.py", text, n)	# the module is never loaded; providers.py only reads the "helper_llm" config key
			self.assertNotIn("import helper_llm", text, n)

	# ---- integration ----

	def test_doc_search_rerank(self):
		"""doc-search q: keyword order without the helper, helper order with it, keyword order again when the server is down."""
		self.write_docs()
		self.write_config(False)
		rc, out, err = self.run_tool("doc-search.py", "q", "release database migration", "-k", "2")
		self.assertEqual(rc, 0, err)
		self.assertTrue(out.startswith("## Release"), out)
		self.assertEqual(err, "")
		self.assertEqual(_Fake.hits, [])
		self.write_config({"enabled": True, "host": self.url, "embed_model": "tiny-embed"})
		rc, out, err = self.run_tool("doc-search.py", "q", "release database migration", "-k", "2")
		self.assertEqual(rc, 0, err)
		self.assertTrue(out.startswith("## Notes"), out)
		self.assertIn("reranked by helper tiny-embed", err)
		rc, out2, _ = self.run_tool("doc-search.py", "q", "release database migration", "-k", "2", "--no-helper")
		self.assertTrue(out2.startswith("## Release"), out2)
		self.write_config({"enabled": True, "host": "http://127.0.0.1:%d" % _free_port(), "embed_model": "tiny-embed"})
		rc, out3, err3 = self.run_tool("doc-search.py", "q", "release database migration", "-k", "2")
		self.assertEqual((rc, out3), (0, out2))
		self.assertIn("keyword order", err3)

	def test_doc_search_helper_flag(self):
		"""--helper reranks even with helper_llm.search off; the env switch SESSION_MASTER_HELPER_LLM=0 turns it off."""
		self.write_docs()
		self.write_config({"enabled": True, "host": self.url, "embed_model": "tiny-embed", "search": False})
		rc, out, _ = self.run_tool("doc-search.py", "q", "release database migration", "-k", "1")
		self.assertTrue(out.startswith("## Release"), out)
		rc, out, _ = self.run_tool("doc-search.py", "q", "release database migration", "-k", "1", "--helper")
		self.assertTrue(out.startswith("## Notes"), out)
		rc, out, _ = self.run_tool("doc-search.py", "q", "release database migration", "-k", "1", "--helper",
		                           extra_env={"SESSION_MASTER_HELPER_LLM": "0"})
		self.assertTrue(out.startswith("## Release"), out)

	def test_code_search_rerank(self):
		"""code-search q reranks symbols with the helper and keeps the keyword order with --no-helper."""
		os.makedirs(os.path.join(self.proj, "src"))
		with open(os.path.join(self.proj, "src", "tool.py"), "w", encoding="utf-8") as f:
			f.write('def release_database():\n\t"""Release the database."""\n\treturn 1\n\n\ndef run_step():\n\t"""Run the migration of the database."""\n\treturn 2\n')
		self.write_config({"enabled": True, "host": self.url, "embed_model": "tiny-embed"})
		rc, _, err = self.run_tool("code-search.py", "index")
		self.assertEqual(rc, 0, err)
		rc, plain, _ = self.run_tool("code-search.py", "q", "release database migration", "--no-helper")
		self.assertIn("release_database", plain.splitlines()[0])
		rc, out, err = self.run_tool("code-search.py", "q", "release database migration")
		self.assertEqual(rc, 0, err)
		self.assertIn("run_step", out.splitlines()[0], out + err)
		self.assertIn("reranked by helper", err)

	def test_master_helper_commands(self):
		"""master.py helper: status (json), ask off/on, index into the embedding cache, usage errors."""
		self.write_config({"enabled": False, "host": self.url, "model": "tiny-chat:1b", "embed_model": "tiny-embed"})
		rc, out, err = self.run_tool("master.py", "helper", "status", "--json")
		self.assertEqual(rc, 0, err)
		d = json.loads(out)
		self.assertEqual((d["enabled"], d["reachable"], d["model_installed"], d["embed_model_installed"]), (False, True, True, True))
		rc, _, err = self.run_tool("master.py", "helper", "ask", "hi")
		self.assertEqual(rc, 3)
		self.assertIn("off", err)
		self.write_config({"enabled": True, "host": self.url, "model": "tiny-chat:1b", "embed_model": "tiny-embed"})
		_Fake.answer = "hello there"
		rc, out, err = self.run_tool("master.py", "helper", "ask", "--json", "say", "hello")
		self.assertEqual(rc, 0, err)
		self.assertEqual(json.loads(out)["text"], "hello there")
		self.write_docs()
		self.run_tool("doc-search.py", "index")
		rc, out, err = self.run_tool("master.py", "helper", "index", "--docs")
		self.assertEqual(rc, 0, err)
		self.assertIn("2 text(s)", out)
		rc, out, err = self.run_tool("master.py", "helper", "status")
		self.assertIn("ENABLED", out)
		self.assertIn("index ", out)
		rc, _, err = self.run_tool("master.py", "helper", "bogus")
		self.assertEqual(rc, 2)
		self.assertIn("usage: master.py helper", err)


class ResolverTest(unittest.TestCase):
	"""T115: host names are resolved IPv4 first, with an AF_UNSPEC fallback unless "ipv4_only" is set (fake resolver, fake server)."""

	NAME = "gpu-box.local"

	@classmethod
	def setUpClass(cls):
		"""Start the fake server once."""
		cls.srv = _Server(("127.0.0.1", 0), _Fake)
		threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
		cls.port = cls.srv.server_address[1]

	@classmethod
	def tearDownClass(cls):
		"""Stop the fake server."""
		cls.srv.shutdown()
		cls.srv.server_close()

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

	def test_ipv4_first_keeps_host_header_and_caches(self):
		"""The request goes to the IPv4 address with the original Host header; the second request does not resolve again."""
		cfg = self.cfg()
		self.assertIn("tiny-chat:1b", H.list_models(cfg))
		H.list_models(cfg)
		self.assertEqual(self.calls, [socket.AF_INET])
		self.assertEqual(_Fake.hosts, ["%s:%d" % (self.NAME, self.port)] * 2)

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

	def test_ipv4_only_default_false_and_works_with_ipv4(self):
		"""The switch defaults to false and an IPv4 name still works with it on."""
		self.assertFalse(H.helper_config({})["ipv4_only"])
		self.assertIn("tiny-chat:1b", H.list_models(self.cfg(ipv4_only=True)))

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
