#!/usr/bin/env python3
"""helper_llm.py edge paths: configuration coercion, state folder, skip marker, request lock expiry and takeover, timing-log rotation,
HTTP failure shapes, chat/embed fallbacks and shape errors, embedding cache deadline, status output and the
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
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), "..", ".."))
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


def cap(fn, *a, **kw):
	"""Run FN capturing (result, stdout, stderr)."""
	o, e = io.StringIO(), io.StringIO()
	with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
		r = fn(*a, **kw)
	return r, o.getvalue(), e.getvalue()


class Edge(unittest.TestCase):
	"""helper_llm behaviour at the edges."""

	url = "http://127.0.0.1:8000"
	port = 8000

	def setUp(self):
		"""Clean env, temp state and project folders, fake server defaults."""
		self.saved = {k: os.environ.pop(k, None) for k in ENV_KEYS}
		self.tmp = tempfile.mkdtemp(prefix="smk-hedge-")
		self.state = os.path.join(self.tmp, "state")
		os.makedirs(self.state)
		home = mock.patch.object(H._providers(), "project_dir", return_value=self.tmp)	# the default embedding cache lies in its .smk/db
		home.start()
		self.addCleanup(home.stop)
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
		raw = {"enabled": True, "host": self.url, "connect_timeout": 10, "model": "m1", "embed_model": "e1"}
		raw.update(kw)
		return H.helper_config({"helper_llm": raw})

	def test_offline_cache(self):
		"""Use a fixed clock and recorded JSON answers to exercise persistent vector caching and chat answers."""
		cfg = self.cfg()
		with mock.patch.object(H.time, "monotonic", return_value=100), mock.patch("urllib.request.urlopen") as request:
			request.return_value.__enter__.return_value.read.return_value = b'{"embeddings":[[1,0],[0,1]]}'
			for _ in range(2):
				self.assertEqual(len(H.cached_embeddings(cfg, self.state, ["first", "second"], 130)), 2)
			request.assert_called_once()
			self.assertEqual(json.loads(request.call_args[0][0].data)["input"], ["first", "second"])
			request.return_value.__enter__.return_value.read.return_value = b'{"message":{"content":"1, 2"}}'
			self.assertEqual(H.chat(cfg, "test"), "1, 2")
			request.return_value.__enter__.return_value.read.return_value = b"invalid"
			with self.assertRaisesRegex(H.HelperError, "not JSON"):
				H.chat(cfg, "test")

	def test_offline_commands(self):
		"""Dispatch CLI calls against a private index with no network or AI executable."""
		raw = {"helper_llm": {"enabled": True, "host": self.url, "model": "m1", "embed_model": "e1", "backends": ["ollama"]}}

		def command(*args):
			"""Capture the CLI result and output."""
			return cap(H.cli, list(args), raw, self.state, self.tmp)

		with mock.patch.object(H, "run_chat", return_value=("answer", "ollama", "m1")) as chat, \
		     mock.patch.object(H, "check_reachable"), mock.patch.object(H, "embed", return_value=[[1.0, 0.0]]), \
		     mock.patch.object(H._http_provider(), "_local_embedding_tag", return_value="m1:digest"):
			self.assertEqual(command("ask")[0], 2)
			rc, out, _ = command("ask", "--json", "a", "question")
			self.assertEqual((rc, json.loads(out)["text"]), (0, "answer"))
			self.assertEqual(chat.call_args[0][3], "a question")
			chat.side_effect = H.HelperError("offline")
			self.assertEqual(command("ask", "again")[0], 3)
			self.assertFalse(os.path.exists(os.path.join(self.state, H.LOCK_FILE)))
			self.assertIn("no doc index", command("index")[1])
			rag = os.path.join(self.tmp, ".smk", "db")
			os.makedirs(rag, exist_ok=True)
			for db, table, row in (
				("docs", "chunks(path,l1,heading,text)", "('a',1,'heading','text')"),
				("code", "sym(path,line,kind,owner,name,sig,doc)", "('b',1,'def','','f','f()','doc')"),
			):
				with contextlib.closing(sqlite3.connect(os.path.join(rag, db + ".sqlite"))) as conn:
					conn.execute("create table " + table)
					conn.execute("insert into " + table.split("(")[0] + " values" + row)
					conn.commit()
			self.assertEqual(len(H._index_texts(self.tmp, raw, self.state, True, True, None)), 2)
			rc, out, err = command("index", "--limit", "1")
			self.assertEqual(rc, 0, err)
			self.assertIn("1 text(s)", out)

	def test_config_coercion(self):
		"""Wrong types keep defaults, valid values apply, env switch wins, bool shorthand."""
		c = H.helper_config({"helper_llm": {"enabled": "yes", "timeout": -1, "connect_timeout": 3, "model": " x ",
			"host": "  ", "options": {"a": 1}, "keep_alive": "5m", "bogus": 1, "ipv4_only": True, "think": False}})
		self.assertEqual((c["enabled"], c["timeout"], c["connect_timeout"], c["model"]), (False, 120.0, 3.0, "x"))
		self.assertEqual((c["host"], c["options"], c["keep_alive"], c["ipv4_only"], c["think"]), (None, {"a": 1}, "5m", True, False))
		self.assertNotIn("bogus", c)
		self.assertTrue(H.helper_config({"helper_llm": True})["enabled"])
		self.assertEqual(H.helper_config(None)["enabled"], False)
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
		from unittest.mock import patch
		with patch.object(H.time, "time", return_value=time.time() + 3600):
			self.assertIsNone(H.down_reason(self.state, self.cfg(down_ttl=1)))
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

if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])
