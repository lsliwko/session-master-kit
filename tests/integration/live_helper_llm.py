"""Live scenarios for test-kit-helper-llm.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-helper-llm")
H = base.H
_Server = base._Server
json = base.json
mock = base.mock
socket = base.socket
threading = base.threading
time = base.time


_Fake = base._Fake


class HelperTest(base.HelperTest):
	"""Exercise chat, generation and embeddings against a local HTTP server."""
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

	def test_chat_options(self):
		"""Chat requests send the options and no streaming; the lock is released afterwards."""
		self.assertEqual(H.chat(self.cfg(model="tiny-chat:1b"), "secret query words"), "2, 1")
		self.assertEqual(_Fake.hits, [("POST", "/api/chat")])
		self.assertEqual(_Fake.bodies[0]["options"], {"temperature": 0})
		self.assertFalse(_Fake.bodies[0]["stream"])
		self.assertFalse(os.path.exists(os.path.join(self.state, H.LOCK_FILE)))

	def test_generate_fallback(self):
		"""A server without /api/chat is asked via /api/generate; the thinking field never reaches the answer."""
		_Fake.no_chat = True
		self.assertEqual(H.chat(self.cfg(model="tiny-chat:1b"), "hello", system="sys"), "2, 1")
		self.assertEqual([h[1] for h in _Fake.hits], ["/api/chat", "/api/generate"])
		self.assertEqual(_Fake.bodies[1]["system"], "sys")
		_Fake.no_chat = False
		self.assertEqual(H.chat(self.cfg(model="tiny-chat:1b"), "hello"), "2, 1")

	def test_embed_cache(self):
		"""Embeddings are cached per model and text: a repeated batch is answered without a request."""
		docs = ["release release database", "the migration step", "other text"]
		cfg = self.cfg(model="tiny-chat:1b", embed_model="tiny-embed")
		first = H.cached_embeddings(cfg, self.state, docs, time.monotonic() + 30)
		self.assertEqual(_Fake.hits, [("POST", "/api/embed")])
		self.assertEqual(len(_Fake.bodies[0]["input"]), 3)
		_Fake.hits = []
		self.assertEqual((H.cached_embeddings(cfg, self.state, docs, time.monotonic() + 30), _Fake.hits), (first, []))

	def test_embeddings_fallback(self):
		"""A server without /api/embed is asked once per text via /api/embeddings."""
		_Fake.no_embed = True
		vecs = H.embed(self.cfg(embed_model="tiny-embed"), ["migration", "x"])
		self.assertEqual(vecs, [[1.0, 0.05], [0.05, 1.0]])
		self.assertEqual([h[1] for h in _Fake.hits], ["/api/embed", "/api/embeddings", "/api/embeddings"])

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


class ResolverTest(base.ResolverTest):
	"""Check address selection, caching and host headers on live connections."""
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

	def test_ipv4_first_keeps_host_header_and_caches(self):
		"""The request goes to the IPv4 address with the original Host header; the second request does not resolve again."""
		cfg = self.cfg()
		self.assertIn("tiny-chat:1b", H.list_models(cfg))
		H.list_models(cfg)
		self.assertEqual(self.calls, [socket.AF_INET])
		self.assertEqual(_Fake.hosts, ["%s:%d" % (self.NAME, self.port)] * 2)

	def test_ipv4_only_default_false_and_works_with_ipv4(self):
		"""The switch defaults to false and an IPv4 name still works with it on."""
		self.assertFalse(H.helper_config({})["ipv4_only"])
		self.assertIn("tiny-chat:1b", H.list_models(self.cfg(ipv4_only=True)))


if __name__ == "__main__":
	cases.run(HelperTest, ResolverTest)
