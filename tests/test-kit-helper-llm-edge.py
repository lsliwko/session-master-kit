#!/usr/bin/env python3
"""helper_llm.py edge paths: configuration coercion, state folder, skip marker, request lock expiry and takeover, timing-log rotation,
HTTP failure shapes, chat/embed fallbacks and shape errors, embedding cache deadline, rerank failure notes, status output and the
`helper status|ask|index` command line (usage errors, off, busy, unreachable, index sources).

Requests go to a fake Ollama-compatible server on 127.0.0.1 started by the test. Usage: python3 -I test-kit-helper-llm-edge.py [KIT_ROOT]
"""
import contextlib
import http.server
import io
import json
import os
import shutil
import socket
import socketserver
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))
sys.dont_write_bytecode = True
import helper_llm as H  # noqa: E402

ENV_KEYS = ("SESSION_MASTER_HELPER_LLM", "SESSION_MASTER_OLLAMA_HOST", "OLLAMA_HOST", "SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR",
            "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB")


class _Fake(http.server.BaseHTTPRequestHandler):
	"""Fake server whose POST answers are chosen by class fields: mode 'ok', 'text' (not JSON), 'err500', 'old' (404 on chat/embed)."""
	mode = "ok"
	answer = "2, 1"
	embed_wrong = False

	def _send(self, code, body, ctype="application/json"):
		"""Send BODY (bytes) with status CODE."""
		self.send_response(code)
		self.send_header("Content-Type", ctype)
		self.send_header("Content-Length", str(len(body)))
		self.end_headers()
		self.wfile.write(body)

	def do_GET(self):
		"""/api/tags lists a duplicate, a nameless entry and a :latest model."""
		self._send(200, json.dumps({"models": [{"name": "m1:latest"}, {"model": "m1:latest"}, {"x": 1}, "str", {"name": "e1"}]}).encode())

	def do_POST(self):
		"""Answer by mode."""
		cls = type(self)
		data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
		if cls.mode == "text":
			return self._send(200, b"not json at all", "text/plain")
		if cls.mode == "err500":
			return self._send(500, json.dumps({"error": "boom"}).encode())
		if cls.mode == "old" and self.path in ("/api/chat", "/api/embed"):
			return self._send(404, b"{}")
		if self.path in ("/api/chat",):
			return self._send(200, json.dumps({"message": {"content": cls.answer}}).encode())
		if self.path == "/api/generate":
			return self._send(200, json.dumps({"response": 5}).encode())
		if self.path == "/api/embed":
			n = len(data.get("input", []))
			return self._send(200, json.dumps({"embeddings": [[1.0, 0.0]] * (n - 1 if cls.embed_wrong else n)}).encode())
		if self.path == "/api/embeddings":
			return self._send(200, json.dumps({"embedding": [0.0, 1.0]}).encode())
		return self._send(404, b"{}")

	def log_message(self, *a):
		"""Quiet."""


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
	"""Threaded fake server."""
	daemon_threads = True


def free_port():
	"""A local TCP port nobody listens on."""
	s = socket.socket()
	s.bind(("127.0.0.1", 0))
	p = s.getsockname()[1]
	s.close()
	return p


def cap(fn, *a, **kw):
	"""Run FN capturing (result, stdout, stderr)."""
	o, e = io.StringIO(), io.StringIO()
	with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
		r = fn(*a, **kw)
	return r, o.getvalue(), e.getvalue()


class Edge(unittest.TestCase):
	"""helper_llm behaviour at the edges."""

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

	def setUp(self):
		"""Clean env, temp state and project folders, fake server defaults."""
		self.saved = {k: os.environ.pop(k, None) for k in ENV_KEYS}
		self.tmp = tempfile.mkdtemp(prefix="smk-hedge-")
		self.state = os.path.join(self.tmp, "state")
		os.makedirs(self.state)
		_Fake.mode, _Fake.answer, _Fake.embed_wrong = "ok", "2, 1", False

	def tearDown(self):
		"""Restore env, remove folders."""
		for k, v in self.saved.items():
			os.environ.pop(k, None)
			if v is not None:
				os.environ[k] = v
		shutil.rmtree(self.tmp, ignore_errors=True)

	def cfg(self, **kw):
		"""Enabled settings for the fake server."""
		raw = {"enabled": True, "host": self.url, "search_timeout": 30, "connect_timeout": 10, "model": "m1", "embed_model": "e1"}
		raw.update(kw)
		return H.helper_config({"helper_llm": raw})

	def test_config_coercion(self):
		"""Wrong types keep defaults, valid values apply, env switch wins, bool shorthand."""
		c = H.helper_config({"helper_llm": {"enabled": "yes", "timeout": -1, "search_timeout": 3, "rerank_top_n": 1000, "model": " x ",
			"host": "  ", "options": {"a": 1}, "keep_alive": "5m", "bogus": 1, "ipv4_only": True, "think": False}})
		self.assertEqual((c["enabled"], c["timeout"], c["search_timeout"], c["rerank_top_n"], c["model"]), (False, 120.0, 3.0, 100, "x"))
		self.assertEqual((c["host"], c["options"], c["keep_alive"], c["ipv4_only"], c["think"]), (None, {"a": 1}, "5m", True, False))
		self.assertNotIn("bogus", c)
		self.assertTrue(H.helper_config({"helper_llm": True})["enabled"])
		self.assertEqual(H.helper_config(None)["enabled"], False)
		self.assertEqual(H.helper_config({"helper_llm": {"rerank_top_n": 1}})["rerank_top_n"], 12)
		os.environ["SESSION_MASTER_HELPER_LLM"] = "off"
		self.assertFalse(H.helper_config({"helper_llm": True})["enabled"])
		os.environ["SESSION_MASTER_HELPER_LLM"] = "1"
		self.assertTrue(H.helper_config({})["enabled"])

	def test_state_dir_and_base_url(self):
		"""State folder from env, config, default; base URL from host."""
		os.environ["SESSION_MASTER_DIR"] = self.tmp
		self.assertEqual(H.state_dir("/p", {}), os.path.abspath(self.tmp))
		del os.environ["SESSION_MASTER_DIR"]
		self.assertEqual(os.path.normpath(H.state_dir("/p", {"state_dir": "st"})), os.path.normpath("/p/st"))
		self.assertTrue(os.path.normpath(H.state_dir("/some/proj", {})).endswith(os.path.join("claude-master", "proj")))
		self.assertTrue(H.base_url({"host": "http://h:1/"}).startswith("http://h:1"))

	def test_down_marker(self):
		"""mark_down / down_reason / clear_down incl. a different URL, expiry and bad files."""
		c = self.cfg()
		self.assertIsNone(H.down_reason(self.state, c))
		H.mark_down(self.state, c, "why")
		self.assertEqual(H.down_reason(self.state, c), "why")
		self.assertIsNone(H.down_reason(self.state, self.cfg(host="http://127.0.0.1:9")))
		self.assertIsNone(H.down_reason(self.state, self.cfg(down_ttl=0.001)) if time.sleep(0.05) is None else None)
		H.clear_down(self.state)
		H.clear_down(self.state)
		self.assertIsNone(H.down_reason(self.state, c))
		H.mark_down(os.path.join(self.state, "no", "..", "x\0y"), c, "bad")	# errors are ignored

	def test_lock_expiry_and_takeover(self):
		"""A live lock blocks, an expired one is taken over, an unreadable old one expires by mtime, unlock leaves foreign locks."""
		a = H.try_lock(self.state, 30)
		self.assertTrue(a)
		self.assertIsNone(H.try_lock(self.state, 30))
		H.unlock(a)
		self.assertFalse(os.path.exists(a[0]))
		path = os.path.join(self.state, H.LOCK_FILE)
		with open(path, "w") as f:
			json.dump({"pid": 1, "ts": time.time() - 100, "max_age": 5, "token": "old"}, f)
		b = H.try_lock(self.state, 30)
		self.assertTrue(b)
		H.unlock((path, "someone-else"))
		self.assertTrue(os.path.exists(path))
		H.unlock(b)
		H.unlock(None)
		with open(path, "w") as f:
			f.write("garbage")
		self.assertFalse(H._lock_expired(path))
		old = time.time() - 120
		os.utime(path, (old, old))
		self.assertTrue(H._lock_expired(path))
		self.assertFalse(H._lock_expired(os.path.join(self.state, "missing")))
		c = H.try_lock(self.state, 30)
		self.assertTrue(c)
		H.unlock(c)
		with open(os.path.join(self.tmp, "afile"), "w") as f:
			f.write("x")
		self.assertIsNone(H.try_lock(os.path.join(self.tmp, "afile"), 5))	# the state path is a file

	def test_takeover_returns_a_live_lock(self):
		"""A lock that turns out to be live after the move is put back, with and without hard links; a newer lock is kept."""
		path = os.path.join(self.state, H.LOCK_FILE)
		for error in (None, OSError("no hard links")):
			a = H.try_lock(self.state, 30)
			self.assertTrue(a)
			link = mock.patch.object(os, "link", create=True, **({"side_effect": error} if error else {"wraps": os.link}))
			with mock.patch.object(H, "_lock_expired", side_effect=[True, False]), link:
				self.assertIsNone(H.try_lock(self.state, 30))
			with open(path) as f:
				self.assertEqual(json.load(f)["token"], a[1], error)
			self.assertEqual([n for n in os.listdir(self.state) if ".stale-" in n], [])
			H.unlock(a)
			self.assertFalse(os.path.exists(path))
		a = H.try_lock(self.state, 30)

		def newer(stale, dst):
			"""Another process creates its own lock before the moved one is put back."""
			with open(dst, "w") as f:
				f.write("newer")
			raise FileExistsError(dst)
		with mock.patch.object(H, "_lock_expired", side_effect=[True, False]), mock.patch.object(os, "link", newer, create=True):
			self.assertIsNone(H.try_lock(self.state, 30))
		with open(path) as f:
			self.assertEqual(f.read(), "newer")
		self.assertEqual([n for n in os.listdir(self.state) if ".stale-" in n], [])
		os.remove(path)

	def test_log_rotation_and_read(self):
		"""The timing log is cut to its newest 1000 lines past the size cap; read_log skips bad lines."""
		old = H.LOG_MAX_BYTES
		H.LOG_MAX_BYTES = 2000
		try:
			for i in range(1500):
				H.log_event(self.state, "op", i, True, n=i, skip=None)
		finally:
			H.LOG_MAX_BYTES = old
		rows = H.read_log(self.state, 5000)
		self.assertLess(len(rows), 1500)
		self.assertEqual(rows[-1]["n"], 1499)
		self.assertNotIn("skip", rows[-1])
		with open(os.path.join(self.state, H.LOG_FILE), "a") as f:
			f.write("{bad\n[1]\n")
		self.assertEqual(H.read_log(self.state, 5000)[-1]["n"], 1499)
		self.assertEqual(H.read_log(os.path.join(self.tmp, "nowhere")), [])
		H.log_event(os.path.join(self.state, H.LOG_FILE, "sub"), "op", 1, True)	# ignored error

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
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])
