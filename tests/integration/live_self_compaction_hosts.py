#!/usr/bin/env python3
"""Self-compaction against a listening Codex app server and from each host's own entry point. Helpers and the cases without a
listener: tests/default/test-kit-self-compaction-hosts.py.
Usage: python3 -I live_self_compaction_hosts.py [KIT_ROOT]"""
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402

H = tkit.load_path("selfc_hosts", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "default",
                                                "test-kit-self-compaction-hosts.py"))	# takes KIT_ROOT from sys.argv
KIT, MARK, SC, GPT, HostCase, put, answer = H.KIT, H.MARK, H.SC, H.GPT, H.HostCase, H.put, H.answer
FakeOpencode, main_context, snapshot_parts = H.FakeOpencode, H.main_context, H.snapshot_parts
OPENCODE, home = H.OPENCODE, H.home


def listener(case):
	"""Return the ws:// address of a socket that listens until CASE ends."""
	sock = socket.socket()
	sock.bind(("127.0.0.1", 0))
	sock.listen(16)
	case.addCleanup(sock.close)
	return "ws://127.0.0.1:%d" % sock.getsockname()[1]


class FakeCodex:
	"""An app server: websocket on a unix socket or on TCP, one connection at a time."""

	def __init__(self, address=None, loaded=("t1",), busy=0, outcome="completed", on_read=None, refuse=False, hang_up=None, notes=()):
		"""Open a fake app server on a Unix socket or a local port that behaves as the arguments say."""
		self.notes = notes
		self.refuse, self.hang_up = refuse, hang_up
		self.loaded, self.busy, self.outcome, self.on_read, self.calls = list(loaded), busy, outcome, on_read, []
		if address:
			self.sock = socket.socket(socket.AF_UNIX)
			self.sock.bind(address)
			self.address = address
		else:
			self.sock = socket.socket()
			self.sock.bind(("127.0.0.1", 0))
			self.address = "ws://127.0.0.1:%d" % self.sock.getsockname()[1]
		self.sock.listen(4)
		threading.Thread(target=self.serve, daemon=True).start()

	def serve(self):
		"""Accept connections, do the upgrade handshake and answer the messages received."""
		while True:
			try:
				conn = self.sock.accept()[0]
			except OSError:
				return
			with conn, conn.makefile("rb") as stream:
				line = stream.readline()
				if not line:
					continue
				while line not in (b"\r\n", b""):
					line = stream.readline()
				if self.refuse:
					conn.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
					continue
				conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
				while True:
					head = stream.read(2)
					if len(head) < 2 or head[0] & 15 == 8:
						break
					size = head[1] & 127
					if size > 125:
						size = int.from_bytes(stream.read(2 if size == 126 else 8), "big")
					mask = stream.read(4)
					data = bytes(b ^ mask[i % 4] for i, b in enumerate(stream.read(size)))
					if head[0] & 15 == 1:
						self.answer(conn, json.loads(data))

	def send(self, conn, message, op=1):
		"""Send one message to the client as a frame with the given opcode."""
		data = message if isinstance(message, bytes) else json.dumps(message).encode()
		size = len(data)
		head = (bytes([0x80 | op, size]) if size < 126 else bytes([0x80 | op, 126]) + struct.pack(">H", size) if size < 65536
		        else bytes([0x80 | op, 127]) + struct.pack(">Q", size))
		conn.sendall(head + data)

	def answer(self, conn, message):
		"""Record a request and send the reply the fake is set up to give."""
		method, params = message["method"], message.get("params") or {}
		self.calls.append((method, params))
		if "id" not in message:
			return
		result = {}
		if method == self.hang_up:
			self.send(conn, b"", op=8)
			return
		if method == "thread/resume" and self.outcome == "error":
			self.send(conn, {"id": message["id"], "error": {"message": "no rollout"}})
			return
		if method == "thread/loaded/list":
			self.send(conn, b"", op=9)	# a ping and a notification in front of the answer
			self.send(conn, {"method": "note", "params": {"text": "x" * 70000}})
			result = {"data": self.loaded}
		elif method == "thread/read":
			self.busy -= 1
			for note in self.notes:
				self.send(conn, note)
			result = {"thread": {"status": {"type": "active" if self.busy >= 0 else "idle"}}}
			if self.on_read:
				self.on_read()
		self.send(conn, {"id": message["id"], "result": result})
		if method == "thread/compact/start":
			self.send(conn, {"method": "turn/completed", "params": {"threadId": "other", "turn": {"id": "x", "status": "failed"}}})
			self.send(conn, {"method": "turn/completed", "params": {"threadId": "t1", "turn": {"id": "turn9", "status": self.outcome}}})

	def methods(self):
		"""Return the names of the methods called so far."""
		return [m for m, _ in self.calls]


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "no unix sockets")
class Codex(HostCase):
	"""The compaction request on request through a fake app server of the Codex host."""
	def server(self, **kwargs):
		"""Start a fake app server at the default socket path."""
		path = os.path.join(self.tmp, "codex", "app-server-control", "app-server-control.sock")
		os.makedirs(os.path.dirname(path), exist_ok=True)
		fake = FakeCodex(path, **kwargs)
		self.addCleanup(fake.sock.close)
		return fake

	def test_a_silent_app_server_ends_the_call(self):
		"""A server that listens but never answers ends the call and is logged as not done."""
		path = os.path.join(self.tmp, "codex", "app-server-control", "app-server-control.sock")
		os.makedirs(os.path.dirname(path))
		sock = socket.socket(socket.AF_UNIX)	# listens, never answers
		self.addCleanup(sock.close)
		sock.bind(path)
		sock.listen(1)
		self.patch(mock.patch.dict(type(GPT).self_compact.__globals__, {"_COMPACT_SECONDS": 1}))
		worker = threading.Thread(target=SC.run, args=("gpt", "t1"), daemon=True)
		worker.start()
		worker.join(50)
		self.assertFalse(worker.is_alive(), "the call waits for ever")
		line, = self.log()
		self.assertIn("not done", line)

	def test_compacts_then_nudges_once(self):
		"""A busy session is waited for, compacted, sent one nudge and recorded."""
		fake = self.server(busy=1)
		self.assertIs(SC.run("gpt", "t1"), True)
		self.assertEqual(fake.methods(), ["initialize", "initialized", "thread/loaded/list", "thread/resume", "thread/read", "thread/read",
		                                  "thread/compact/start", "turn/start"])
		self.assertEqual(fake.calls[-1][1], {"threadId": "t1", "input": [{"type": "text", "text": SC.NUDGE}]})
		self.assertEqual(fake.calls[-2][1], {"threadId": "t1"})
		row, = self.rows()
		self.assertEqual((row["event"], row["provider"], row["session_id"], row["id"]), ("self", "gpt", "t1", "turn9"))
		self.assertLessEqual(row["epoch_seconds"], row["end_epoch_seconds"])
		self.assertIn("compacted on request (turn9)", self.log()[-1])

	def test_remote_address(self):
		"""A server named by a network address in the environment is used."""
		fake = FakeCodex()
		self.addCleanup(fake.sock.close)
		os.environ["CODEX_APP_SERVER"] = fake.address
		self.assertEqual(GPT.self_compaction_problem(), "")
		self.assertTrue(SC.run("gpt", "t1"))
		self.assertEqual(fake.methods().count("turn/start"), 1)

	def assert_not_done(self, fake, reason, compacts=0):
		"""Assert that the run fails with the given reason and sends no nudge and records nothing."""
		self.assertIs(SC.run("gpt", "t1"), False)
		self.assertEqual((fake.methods().count("thread/compact/start"), fake.methods().count("turn/start")), (compacts, 0))
		self.assertEqual(self.rows(), [])
		if reason:
			self.assertEqual(len(self.log()), 1)
			self.assertIn(reason, self.log()[0])

	def test_refused_connection(self):
		"""A refused connection is logged as the reason."""
		self.assert_not_done(self.server(refuse=True), "refused the connection")

	def test_server_hangs_up(self):
		"""A server that closes the connection is logged as the reason."""
		self.assert_not_done(self.server(hang_up="thread/loaded/list"), "closed the connection")

	def test_error_answer(self):
		"""An error answer of the server is logged with its method."""
		self.assert_not_done(self.server(outcome="error"), "thread/resume: no rollout")

	def test_session_not_in_the_server(self):
		"""A session the server has not loaded is not compacted."""
		self.assert_not_done(self.server(loaded=["else"]), "was not started through it")

	def test_session_stays_busy(self):
		"""A session that stays busy past the wait limit is not compacted."""
		with mock.patch.dict(type(GPT).self_compact.__globals__, {"_IDLE_SECONDS": 0.2}):
			self.assert_not_done(self.server(busy=10 ** 6), "stayed busy")

	def test_failed_compaction_is_not_repeated(self):
		"""A failed compaction is reported once and not tried again."""
		self.assert_not_done(self.server(outcome="failed"), "the compaction ended failed", compacts=1)

	@staticmethod
	def note(method, thread="t1", **params):
		"""Return a notification of a thread."""
		return {"method": method, "params": dict(params, threadId=thread)}

	def test_overtaken_while_waiting(self):
		"""When the session is interrupted or already compacted meanwhile, no compaction is requested."""
		for note in (self.note("turn/completed", turn={"id": "a", "status": "interrupted"}), self.note("thread/compacted"),
		             self.note("item/completed", item={"type": "contextCompaction"})):
			with self.subTest(note=note):
				fake = self.server(notes=[note])
				self.assert_not_done(fake, None)
				fake.sock.close()
				os.remove(fake.address)

	def test_other_notes_do_not_count(self):
		# the answer's own turn ending, another item and another thread: compacted, and the old turn is not taken for the compaction's
		"""Notes about other turns, items and threads do not stop the compaction."""
		fake = self.server(notes=[self.note("turn/completed", turn={"id": "answer", "status": "completed"}),
		                          self.note("item/completed", item={"type": "agentMessage"}), self.note("thread/compacted", thread="t2")])
		self.assertIs(SC.run("gpt", "t1"), True)
		self.assertEqual(self.rows()[0]["id"], "turn9")

	def test_switched_off_while_waiting(self):
		"""Switching the setting off during the wait stops the request."""
		self.assert_not_done(self.server(on_read=lambda: self.setting(False)), None)

	def test_off_calls_nothing(self):
		"""With the setting off the server is not called at all."""
		fake = self.server()
		self.setting(False)
		self.assert_not_done(fake, None)
		self.assertEqual(fake.calls, [])

	def test_one_request_at_a_time(self):
		"""A fresh lock blocks a second request, and an old lock is taken over."""
		fake = self.server()
		lock = os.path.join(self.state, "self-compact-t1.lock")
		put(lock, "")
		self.assert_not_done(fake, None)
		self.assertTrue(os.path.exists(lock))
		old = time.time() - SC.LOCK_SECONDS - 5
		os.utime(lock, (old, old))
		self.assertTrue(SC.run("gpt", "t1"))
		self.assertFalse(os.path.exists(lock))

	def test_true_reason_without_daemon(self):
		"""Without a shared daemon the reason says so, and with one there is none."""
		reason = GPT.self_compaction_problem()
		self.assertRegex(reason, "^not possible: .*shared daemon")
		self.server()
		self.assertEqual(GPT.self_compaction_problem(), "")

	def test_leftover_socket_is_not_a_server(self):
		"""A folder, a plain file or a dead address is not taken for a running server."""
		path = os.path.join(self.tmp, "codex", "app-server-control", "app-server-control.sock")
		os.makedirs(os.path.dirname(path))
		self.assertRegex(GPT.self_compaction_problem(), "^not possible")	# the folder alone
		put(path, "")
		self.assertRegex(GPT.self_compaction_problem(), "^not possible")
		os.environ["CODEX_APP_SERVER"] = "ws://127.0.0.1:1"
		self.assertRegex(GPT.self_compaction_problem(), "^not possible")


class Opencode(HostCase):
	"""The compaction request on request through a fake OpenCode service."""
	def setUp(self):
		"""Start a fake OpenCode service and write its service file."""
		super().setUp()
		self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpencode)
		self.server.calls, self.server.status, self.server.session = [], "completed", {"id": "ses_1", "location": {"directory": home.PROJECT}}
		self.server.messages = [{"type": "idle"}, answer()]
		threading.Thread(target=self.server.serve_forever, daemon=True).start()
		self.addCleanup(self.server.server_close)
		self.addCleanup(self.server.shutdown)
		put(os.path.join(self.tmp, "xdg", "opencode", "service.json"),
		    json.dumps({"url": "http://127.0.0.1:%d/" % self.server.server_address[1], "password": "pw"}))

	def posts(self):
		"""Return the path and body of each POST request."""
		return [(c[1], c[2]) for c in self.server.calls if c[0] == "POST"]

	def test_service_file_of_another_shape_gives_the_reason(self):
		"""A service file without the expected fields gives the reason why compaction is not possible."""
		for data in ("{}", "[]"):
			put(os.path.join(self.tmp, "xdg", "opencode", "service.json"), data)
			self.assertRegex(OPENCODE.self_compaction_problem(), "^not possible", data)

	def test_compacts_then_nudges_once(self):
		"""The session is compacted, waited for, nudged once and recorded, with the service password."""
		self.assertIs(SC.run("opencode", "ses_1"), True)
		(path, body), wait, prompt = self.posts()
		self.assertEqual(path, "/api/session/ses_1/compact")
		self.assertRegex(body["id"], "^msg_[0-9a-f]{12}smkself[0-9a-f]{8}$")
		self.assertLess(abs(int(body["id"][4:16], 16) - ((int(time.time() * 1000) * 0x1000) & 0xffffffffffff)), 60000 * 0x1000)
		self.assertEqual(wait, ("/api/experimental/session/ses_1/wait", {}))
		self.assertEqual(prompt, ("/api/session/ses_1/prompt", {"text": SC.NUDGE}))
		gets = [c[1] for c in self.server.calls if c[0] == "GET"]
		self.assertEqual(gets, ["/api/session/ses_1", "/api/session/ses_1/message?order=desc&limit=20", "/api/session/ses_1/message/" + body["id"]])
		self.assertEqual({c[3] for c in self.server.calls}, {"Basic " + base64.b64encode(b"opencode:pw").decode()})
		row, = self.rows()
		self.assertEqual((row["provider"], row["session_id"], row["id"]), ("opencode", "ses_1", body["id"]))

	def assert_nothing(self, posts=0):
		"""Assert that the run does nothing beyond the given number of POST requests."""
		self.assertIs(SC.run("opencode", "ses_1"), False)
		self.assertEqual(len(self.posts()), posts)
		self.assertEqual(self.rows(), [])

	def test_only_this_project(self):
		"""Only sessions in the project folder or below it are compacted."""
		project = os.path.join(self.tmp, "proj")
		os.makedirs(os.path.join(project, "sub"))
		os.symlink(project, os.path.join(self.tmp, "link"))
		self.patch(mock.patch.object(home, "PROJECT", project))
		for folder, mine in (("/some/other/project", False), (project + "-2", False), (self.tmp, False), (project, True),
		                     (os.path.join(project, "sub"), True), (os.path.join(self.tmp, "link", "sub"), True)):
			with self.subTest(folder=folder):
				self.server.session = {"id": "ses_1", "location": {"directory": folder}}
				self.assertIs(SC.run("opencode", "ses_1"), mine)
		with mock.patch.object(os.path, "normcase", str.lower):
			self.assertIs(SC._ours(project.upper()), True)
		self.server.session = {"id": "ses_1"}	# no location: not known to be ours
		self.assertIs(SC.run("opencode", "ses_1"), False)
		self.assertEqual([x for x in self.log() if "not done" in x], [])

	def test_no_line_without_a_request(self):
		"""A session that did not ask for compaction leaves no log line."""
		self.server.messages = [answer("plain")]
		for _ in range(3):
			self.assertFalse(SC.run("opencode", "ses_1"))
		os.environ["XDG_STATE_HOME"] = os.path.join(self.tmp, "empty")
		self.assertFalse(SC.run("opencode", "ses_1"))
		self.assertEqual(self.log(), [])

	def test_stopped_service_is_not_a_service(self):
		"""A service file of a stopped service does not count as a running service."""
		put(os.path.join(self.tmp, "xdg", "opencode", "service.json"), json.dumps({"url": "http://127.0.0.1:1", "pid": 999999}))
		self.assertRegex(OPENCODE.self_compaction_problem(), "^not possible")

	def test_never_through_a_proxy(self):
		"""Proxy settings of the environment are not used for the local service."""
		proxy = {"http_proxy": "http://127.0.0.1:1", "HTTP_PROXY": "http://127.0.0.1:1", "no_proxy": "", "NO_PROXY": ""}
		with mock.patch.dict(os.environ, proxy):
			self.assertIs(SC.run("opencode", "ses_1"), True)

	def test_only_the_text_of_the_answer_counts(self):
		"""A reasoning part beside the text of the answer does not hide the request."""
		message = answer()
		message["content"].append({"type": "reasoning", "text": "more"})
		self.server.messages = [message]
		self.assertIs(SC.run("opencode", "ses_1"), True)

	def test_context_counts_the_cache_and_starts_at_the_minimum(self):
		"""Cached tokens count toward the context size, and the minimum itself is enough."""
		for tokens in ({"input": 100000}, {"input": 1, "cache": {"read": 2, "write": 99997}}):
			with self.subTest(tokens=tokens):
				self.server.messages = [dict(answer(), tokens=tokens)]
				self.assertIs(SC.run("opencode", "ses_1"), True)

	def test_waits_long_for_the_compaction(self):
		"""The wait for the compaction has a long time limit."""
		seen = []
		real = urllib.request.OpenerDirector.open

		def opened(director, request, data=None, timeout=None):
			"""Record the last path part and time limit of a request, then send it."""
			seen.append((request.full_url.rsplit("/", 1)[1].split("?")[0], timeout))
			return real(director, request, data, timeout)

		with mock.patch.object(urllib.request.OpenerDirector, "open", opened):
			self.assertTrue(SC.run("opencode", "ses_1"))
		self.assertEqual(dict(seen)["wait"], 600)

	def test_sub_agent(self):
		"""The session of a sub-agent is not compacted."""
		self.server.session = dict(self.server.session, parentID="ses_0")
		self.assert_nothing()

	def test_no_marker_or_a_newer_prompt(self):
		"""Without the request in the latest answer, nothing is compacted or logged."""
		self.server.messages = [answer("plain")]
		self.assert_nothing()
		self.server.messages = [{"type": "user", "content": [{"type": "text", "text": MARK}]}, answer()]
		self.assert_nothing()
		self.server.messages = [{"type": "compaction"}, answer()]
		self.assert_nothing()
		self.server.messages = []
		self.assert_nothing()
		self.assertEqual(self.log(), [])

	def test_small_context(self):
		"""A context below the minimum is not compacted and is logged as small."""
		self.server.messages = [answer(tokens=99999)]
		self.assert_nothing()
		self.assertIn("still small", self.log()[-1])

	def test_switched_off_before_the_call(self):
		"""Switching the setting off before the call stops it."""
		self.patch(mock.patch.object(SC, "enabled", side_effect=[True, False]))
		self.assert_nothing()

	def test_failed_compaction_has_no_nudge(self):
		"""A failed compaction is logged and no nudge is sent."""
		self.server.status = "failed"
		self.assert_nothing(posts=2)
		self.assertEqual(len(self.log()), 1)
		self.assertIn("the compaction ended failed", self.log()[0])

	def test_without_service(self):
		"""Without a running service the reason is named and nothing is called."""
		os.environ["XDG_STATE_HOME"] = os.path.join(self.tmp, "empty")
		self.assertRegex(OPENCODE.self_compaction_problem(), "^not possible: no OpenCode background service")
		self.assert_nothing()
		self.assertEqual(self.server.calls, [])


class EntryCase(HostCase):
	"""From the host's own entry point to the call on the host, in a project with its own copy of the kit."""

	def setUp(self):
		"""Copy the kit into a test project and set its state folder."""
		super().setUp()
		self.project = os.path.join(os.path.realpath(self.tmp), "proj")
		shutil.copytree(str(KIT), os.path.join(self.project, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__"))
		self.env = dict(os.environ, SESSION_MASTER_DIR=self.state)

	def wait_for(self, check):
		"""Wait until the check holds or the time is up, then a moment more."""
		deadline = time.time() + 180
		while not check() and time.time() < deadline:
			time.sleep(0.1)
		time.sleep(0.3)

	def stop_payload(self, **extra):
		"""Return the input of a stop hook whose last message asks for compaction."""
		return json.dumps(dict({"session_id": "t1", "transcript_path": self.rollout(), "cwd": self.project, "hook_event_name": "Stop",
		                        "stop_hook_active": False, "last_assistant_message": MARK}, **extra))

	def stop_hook(self, payload):
		"""Run the stop hook of the copied kit and return its output."""
		run = subprocess.run([sys.executable, "-I", "session-master-kit/master.py", "stop-hook"], cwd=self.project, env=self.env,
		                     input=payload, capture_output=True, text=True, timeout=300)
		self.assertEqual(run.returncode, 0, run.stderr)
		return run.stdout


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "no unix sockets")
class Entry(EntryCase):
	"""The entry points of each host start the compaction request."""
	def test_codex_stop_hook(self):
		"""The Codex stop hook compacts and nudges the session, and ignores input of another host."""
		path = os.path.join(self.tmp, "codex", "app-server-control", "app-server-control.sock")
		os.makedirs(os.path.dirname(path))
		fake = FakeCodex(path)
		self.addCleanup(fake.sock.close)
		self.stop_hook(self.stop_payload())	# a payload without turn_id is another host's
		self.assertEqual(fake.calls, [])
		self.assertEqual(self.stop_hook(self.stop_payload(turn_id="u1", model="gpt-6.2-sol")).strip(), "")
		self.wait_for(lambda: "turn/start" in fake.methods())
		self.assertEqual(fake.methods().count("thread/compact/start"), 1)
		self.assertEqual(fake.calls[-1][1]["input"][0]["text"], SC.NUDGE)

	@unittest.skipUnless(shutil.which("node"), "node is not installed")
	def test_opencode_plugin(self):
		"""The OpenCode plugin compacts, waits and sends the prompt after a finished run."""
		server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpencode)
		server.calls, server.status, server.messages = [], "completed", [answer()]
		server.session = {"id": "ses_1", "location": {"directory": self.project}}
		threading.Thread(target=server.serve_forever, daemon=True).start()
		self.addCleanup(server.server_close)
		self.addCleanup(server.shutdown)
		put(os.path.join(self.tmp, "xdg", "opencode", "service.json"), json.dumps({"url": "http://127.0.0.1:%d" % server.server_address[1]}))
		shutil.copy(str(KIT / "templates/smk-self-compact/opencode/index.js"), os.path.join(self.tmp, "plugin.mjs"))
		put(os.path.join(self.tmp, "run.mjs"), """import plugin from "./plugin.mjs";
plugin.setup({location: {directory: %s}, event: {subscribe: async function* () { yield {type: "session.execution.succeeded", data: {sessionID: "ses_1"}}; }}});
""" % json.dumps(self.project))
		subprocess.run([shutil.which("node"), os.path.join(self.tmp, "run.mjs")], env=self.env, check=True, timeout=300)
		self.wait_for(lambda: any(c[1].endswith("/prompt") for c in server.calls))
		self.assertEqual([c[1].rsplit("/", 1)[1] for c in server.calls if c[0] == "POST"], ["compact", "wait", "prompt"])

	@unittest.skipUnless(shutil.which("node"), "node is not installed")
	def test_copilot_extension(self):
		"""The Copilot extension compacts and sends the nudge when the session is idle."""
		put(os.path.join(self.tmp, "copilot", "settings.json"), '{"experimental": true}')
		source = (KIT / "templates/smk-self-compact/copilot/extension.mjs").read_text(encoding="utf-8")
		put(os.path.join(self.tmp, "ext.mjs"), source.replace('"@microsoft/copilot-sdk/extension"', '"./sdk.mjs"'))
		put(os.path.join(self.tmp, "sdk.mjs"), """export const seen = [], handlers = {};
export const joinSession = async () => ({ sessionId: "c1", on: (n, f) => { handlers[n] = f; },
  rpc: { history: { compact: async () => { seen.push("compact"); return { success: true }; } } },
  send: async (m) => { seen.push("send " + m.prompt); } });
""")
		put(os.path.join(self.tmp, "run.mjs"), """import "./ext.mjs";
import { seen, handlers } from "./sdk.mjs";
await handlers["session.usage_info"]({data: {currentTokens: 150000}});
await handlers["assistant.message"]({data: {content: %s}});
await handlers["session.idle"]({data: {}});
process.stdout.write(JSON.stringify(seen));
""" % json.dumps(MARK))
		run = subprocess.run([shutil.which("node"), os.path.join(self.tmp, "run.mjs")], cwd=self.project, env=self.env,
		                     capture_output=True, text=True, timeout=300)
		self.assertEqual(json.loads(run.stdout), ["compact", "send " + SC.NUDGE], run.stderr)
		self.assertEqual(self.rows()[0]["provider"], "copilot")


class Shown(HostCase):
	"""Dashboard panel and hint of the master with a reachable app server."""

	def test_panel_names_no_reason(self):
		"""The panel shows self-compaction as supported, without a reason, when a server is reachable."""
		os.environ["CODEX_APP_SERVER"] = listener(self)
		got = snapshot_parts._self_compaction("gpt")
		self.assertEqual((got["supported"], got["reason"]), (True, ""))

	def test_hint_for_a_reachable_session(self):
		"""A master session on a reachable server is marked as able to compact itself."""
		put(os.path.join(self.state, "master.json"), json.dumps({"name": "m", "session_id": "t1"}))
		with mock.patch.object(main_context, "STATE", self.state):
			os.environ["CODEX_APP_SERVER"] = listener(self)
			self.assertTrue(main_context.self_compacts("t1", "gpt"))


if __name__ == "__main__":
	unittest.main()
