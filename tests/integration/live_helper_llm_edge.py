"""Live scenarios for test-kit-helper-llm-edge.py. Run via integration/run.py."""
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-helper-llm-edge")
H = base.H
_Fake = base._Fake
_Server = base._Server
cap = base.cap
io = base.io
json = base.json
socket = base.socket
sqlite3 = base.sqlite3
threading = base.threading
time = base.time


free_port = tkit.free_port

class Edge(base.Edge):
	"""Exercise HTTP failures and model responses with a local helper server."""
	@classmethod
	def setUpClass(cls):
		"""Start the fake server."""
		cls.srv = _Server(("127.0.0.1", 0), _Fake)
		threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
		cls.url = "http://127.0.0.1:%d" % cls.srv.server_address[1]

	@classmethod
	def tearDownClass(cls):
		"""Stop the server."""
		cls.srv.shutdown()
		cls.srv.server_close()

	def test_http_failures(self):
		"""HTTP error with a JSON detail, non-JSON answer, refused connection, timeout, unreachable check."""
		c = self.cfg()
		_Fake.mode = "err500"
		with self.assertRaises(H.HelperError) as cm:
			H._http("POST", "/api/chat", c, {}, 2)
		self.assertIn("500 boom", str(cm.exception))
		_Fake.mode = "text"
		with self.assertRaises(H.HelperError) as cm:
			H._http("POST", "/api/chat", c, {}, 2)
		self.assertIn("not JSON", str(cm.exception))
		dead = self.cfg(host="http://127.0.0.1:%d" % free_port())
		with self.assertRaises(H.HelperError) as cm:
			H._http("GET", "/api/tags", dead, timeout=10)	# Windows reports a refused connection after about 2 s
		self.assertIn("request failed", str(cm.exception))
		with self.assertRaises(H.HelperError) as cm:
			H.check_reachable(dead)
		self.assertIn("unreachable", str(cm.exception))
		lst = socket.socket()
		lst.bind(("127.0.0.1", 0))
		lst.listen(1)
		slow = self.cfg(host="http://127.0.0.1:%d" % lst.getsockname()[1])
		try:
			with self.assertRaises(H.HelperError) as cm:
				H._http("GET", "/api/tags", slow, timeout=0.3)
			self.assertEqual(str(cm.exception), "timeout")
		finally:
			lst.close()

	def test_models_chat_embed(self):
		"""list_models dedups; chat/embed errors, 404 fallbacks and shape checks."""
		c = self.cfg()
		self.assertEqual(H.list_models(c), ["m1:latest", "e1"])
		with self.assertRaises(H.HelperError):
			H.chat(self.cfg(model=""), "hi")
		with self.assertRaises(H.HelperError):
			H.embed(self.cfg(embed_model=""), ["a"])
		self.assertEqual(H.chat(c, "hi", system="sys"), "2, 1")
		_Fake.mode = "old"
		with self.assertRaises(H.HelperError) as cm:	# /api/generate answers a non-text response
			H.chat(c, "hi", system="sys")
		self.assertIn("no text", str(cm.exception))
		self.assertEqual(H.embed(c, ["a", "b"]), [[0.0, 1.0], [0.0, 1.0]])	# /api/embeddings fallback
		with self.assertRaises(H.HelperError) as cm:
			H.embed(c, ["a", "b"], timeout=0)
		self.assertIn("timeout", str(cm.exception))
		_Fake.mode = "ok"
		_Fake.embed_wrong = True
		with self.assertRaises(H.HelperError) as cm:
			H.embed(c, ["a", "b"])
		self.assertIn("wrong shape", str(cm.exception))
		_Fake.mode = "err500"
		with self.assertRaises(H.HelperError):
			H.chat(c, "hi")
		with self.assertRaises(H.HelperError):
			H.embed(c, ["a"])

	def test_cached_embeddings_deadline(self):
		"""Cached vectors are reused; uncached texts past the deadline raise timeout; vectors of finished batches stay cached."""
		c = self.cfg()
		v = H.cached_embeddings(c, self.state, ["a", "b", "c"], time.monotonic() + 5, batch=2)
		self.assertEqual(len(v), 3)
		self.assertEqual(H.cached_embeddings(c, self.state, ["a", "b"], time.monotonic() - 1), v[:2])
		with self.assertRaises(H.HelperError) as cm:
			H.cached_embeddings(c, self.state, ["a", "new text"], time.monotonic() - 1)
		self.assertEqual(str(cm.exception), "timeout")
		self.assertEqual(H._cosine([0, 0], [1, 0]), 0.0)
		self.assertEqual(H._cosine([1], [1, 0]), 0.0)

	def test_rerank_modes_and_failures(self):
		"""rerank in embed and chat mode; busy, down, no-passage answer, errors mark the server down; note texts."""
		docs = ["first migration text", "second", "third"]
		order, note = H.rerank(self.cfg(), self.state, "q", docs)
		self.assertEqual(order, [0, 1, 2], note)
		self.assertIn("reranked by helper e1 (embed", note)
		order, note = H.rerank(self.cfg(embed_model=""), self.state, "q", docs)
		self.assertEqual(order[:2], [1, 0])
		self.assertIn("(chat", note)
		self.assertEqual(H.rerank(self.cfg(enabled=False), self.state, "q", docs), (None, None))
		self.assertEqual(H.rerank(self.cfg(), self.state, "q", docs[:1]), (None, None))
		_Fake.answer = "none of them"
		order, note = H.rerank(self.cfg(embed_model=""), self.state, "q", docs)
		self.assertIsNone(order)
		self.assertIn("named no passage", note)
		self.assertIsNone(H.down_reason(self.state, self.cfg()))
		lock = H.try_lock(self.state, 30)
		order, note = H.rerank(self.cfg(), self.state, "q", docs)
		self.assertIn("busy", note)
		H.unlock(lock)
		_Fake.mode = "err500"
		order, note = H.rerank(self.cfg(embed_model=""), self.state, "q", docs)
		self.assertIsNone(order)
		self.assertIn("keyword order", note)
		order, note = H.rerank(self.cfg(), self.state, "q", docs)
		self.assertIn("helper skipped", note)
		H.clear_down(self.state)
		dead = self.cfg(host="http://127.0.0.1:%d" % free_port())
		self.assertIsNone(H.rerank(dead, self.state, "q", docs)[0])
		H.clear_down(self.state)
		self.assertIn("timeout", H.rerank(self.cfg(embed_model="", search_timeout=0.1), self.state, "q", docs)[1])
		self.assertEqual(H.parse_order(None, 3), None)
		self.assertEqual(H.parse_order("3 3 9", 3), [2, 0, 1])

	def test_status_and_log_summary(self):
		"""status() reports models, installed flags, down marker, busy and latency; _print_status prints them."""
		c = self.cfg()
		H.log_event(self.state, "ask", 10, True)
		H.log_event(self.state, "ask", 30, True)
		H.log_event(self.state, "ask", 5, False)
		H.mark_down(self.state, c, "marker")
		lock = H.try_lock(self.state, 30)
		d = H.status(c, self.state)
		self.assertTrue(d["reachable"] and d["busy"])
		self.assertEqual((d["model_installed"], d["embed_model_installed"]), (True, True))
		self.assertEqual(d["latency"]["ask"]["median_ms"], 20.0)
		_, out, _ = cap(H._print_status, d)
		for s in ("reachable", "skip marker", "busy", "median 20.0 ms", "ENABLED"):
			self.assertIn(s, out)
		H.unlock(lock)
		d = H.status(self.cfg(host="http://127.0.0.1:%d" % free_port()), self.state)
		self.assertFalse(d["reachable"])
		_, out, _ = cap(H._print_status, dict(d, down=None, busy=False, latency={}))
		self.assertIn("NOT reachable", out)
		self.assertIn("off", cap(H._print_status, dict(d, enabled=False, model="", search_mode=None, down=None, busy=False, latency={}))[1])
		self.assertEqual(H._median([3, 1, 2, 4]), 2.5)

	def test_cli(self):
		"""`helper status|ask|index`: usage errors, off, busy, success, failure, index sources and limits."""
		raw = {"helper_llm": {"enabled": True, "host": self.url, "model": "m1", "embed_model": "e1", "search_timeout": 5}}
		proj = os.path.join(self.tmp, "proj")
		os.makedirs(proj)
		self.assertEqual(cap(H.cli, ["bogus"], raw, self.state, proj)[0], 2)
		self.assertEqual(cap(H.cli, ["status", "extra"], raw, self.state, proj)[0], 2)
		self.assertEqual(cap(H.cli, ["ask"], raw, self.state, proj)[0], 2)
		self.assertEqual(cap(H.cli, ["ask", "--bad", "x"], raw, self.state, proj)[0], 2)
		self.assertEqual(cap(H.cli, ["ask", "--model"], raw, self.state, proj)[0], 2)
		rc, out, _ = cap(H.cli, [], raw, self.state, proj)
		self.assertEqual(rc, 0)
		rc, out, _ = cap(H.cli, ["status", "--json"], raw, self.state, proj)
		self.assertTrue(json.loads(out)["reachable"])
		rc, out, err = cap(H.cli, ["ask", "--system", "s", "--model", "m1", "--timeout", "5", "hello", "there"], raw, self.state, proj)
		self.assertEqual((rc, out.strip()), (0, "2, 1"))
		rc, out, _ = cap(H.cli, ["ask", "--json", "hi"], raw, self.state, proj)
		self.assertEqual(json.loads(out)["text"], "2, 1")
		sys.stdin, old = io.StringIO("from stdin"), sys.stdin
		try:
			self.assertEqual(cap(H.cli, ["ask", "-"], raw, self.state, proj)[0], 0)
		finally:
			sys.stdin = old
		self.assertEqual(cap(H.cli, ["ask", "hi"], {"helper_llm": {"enabled": False}}, self.state, proj)[0], 3)
		lock = H.try_lock(self.state, 30)
		self.assertEqual(cap(H.cli, ["ask", "hi"], raw, self.state, proj)[0], 3)
		self.assertEqual(cap(H.cli, ["index"], raw, self.state, proj)[0], 3)
		H.unlock(lock)
		_Fake.mode = "err500"
		only = {"helper_llm": dict(raw["helper_llm"], backends=["ollama"])}	# no real AI CLI of this machine may answer
		rc, out, err = cap(H.cli, ["ask", "hi"], only, self.state, proj)
		self.assertEqual(rc, 3)
		self.assertIn("500", err)
		_Fake.mode = "ok"
		self.assertEqual(cap(H.cli, ["index"], {"helper_llm": {"enabled": True}}, self.state, proj)[0], 3)
		self.assertEqual(cap(H.cli, ["index", "x"], raw, self.state, proj)[0], 2)
		rc, out, _ = cap(H.cli, ["index", "--docs", "--code"], raw, self.state, proj)	# no indexes yet
		self.assertEqual(rc, 0)
		self.assertIn("no doc index", out)
		self.assertIn("no code index", out)
		rag = os.path.join(self.state, "rag")
		os.makedirs(rag)
		c = sqlite3.connect(os.path.join(rag, "docs.sqlite"))
		c.execute("create table chunks(path text, l1 int, heading text, text text)")
		c.executemany("insert into chunks values(?,?,?,?)", [("a.md", 1, "H1", "alpha"), ("a.md", 5, "H2", "beta")])
		c.commit()
		c.close()
		c = sqlite3.connect(os.path.join(rag, "code.sqlite"))
		c.execute("create table sym(path text, line int, kind text, owner text, name text, sig text, doc text)")
		c.executemany("insert into sym values(?,?,?,?,?,?,?)", [("a.py", 1, "def", "", "f", "f()", "doc"), ("a.py", 2, "ref", "", "g", "g", "")])
		c.commit()
		c.close()
		_Fake.mode = "err500"
		rc, out, err = cap(H.cli, ["index"], raw, self.state, proj)
		self.assertEqual(rc, 3)
		self.assertIn("helper index:", err)
		_Fake.mode = "ok"
		rc, out, _ = cap(H.cli, ["index"], raw, self.state, proj)
		self.assertEqual(rc, 0)
		self.assertIn("3 text(s)", out)
		rc, out, _ = cap(H.cli, ["index", "--limit", "1", "--docs"], raw, self.state, proj)
		self.assertIn("1 text(s)", out)


if __name__ == "__main__":
	cases.run(Edge)
