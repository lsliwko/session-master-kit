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


class _Fake(base._Fake):
	"""Add a controlled response delay for real timeout tests."""
	def do_POST(self):
		"""Delay only the configured POST responses."""
		if self.delay:
			time.sleep(self.delay)
		super().do_POST()


base._Fake = _Fake


def _free_port():
	"""Return a local TCP port nobody listens on."""
	s = socket.socket()
	s.bind(("127.0.0.1", 0))
	port = s.getsockname()[1]
	s.close()
	return port

class HelperTest(base.HelperTest):
	"""Exercise chat, generation, embeddings and reranking against a local HTTP server."""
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

	def test_unparsable_answer_not_marked_down(self):
		"""An answer without passage numbers keeps the keyword order but does not mark the server down."""
		_Fake.answer = "I cannot tell."
		order, note = H.rerank(self.cfg(model="tiny-chat:1b"), self.state, "q", ["a", "b"])
		self.assertIsNone(order)
		self.assertIn("named no passage", note)
		self.assertIsNone(H.down_reason(self.state, self.cfg(model="tiny-chat:1b")))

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
