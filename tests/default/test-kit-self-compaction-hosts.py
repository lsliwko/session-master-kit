#!/usr/bin/env python3
"""Self-compaction of Codex, OpenCode and Copilot CLI against fake servers: the call, one nudge, the kind "self" and the reasons. The Codex connection is a stand-in in memory;
what needs a real listener or a whole host entry point is in tests/integration/live_self_compaction_hosts.py.
Run: python3 -I tests/default/test-kit-self-compaction-hosts.py [KIT_ROOT]"""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
sys.dont_write_bytecode = True
sys.path.insert(0, str(KIT))

tkit.load("master", folder=str(KIT))	# the command modules take their project record from it
from smk.dashboard import snapshot_parts
from smk.hooks import main_context, stop
from smk.session import home, self_compact as SC

P = home.P
GPT, OPENCODE, COPILOT = P.get_provider("gpt"), P.get_provider("opencode"), P.get_provider("copilot")
MARK = "done.\n\n[[compact now]]"


def put(path, data):
	"""Write DATA to PATH, creating its folder."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(data)


class FakeCodex:
	"""The address used by the panel and context hint."""
	address = "ws://127.0.0.1:4000"


def app_server(case, fake):
	"""Allow a connection to the indicated address for the duration of the case."""
	def create_connection(address, timeout=None):
		if "ws://%s:%d" % address != fake.address:
			raise ConnectionRefusedError(address)
		return io.BytesIO()
	case.patch(mock.patch.dict(type(GPT).self_compact.__globals__, {"socket": SimpleNamespace(create_connection=create_connection)}))
	return fake


class HostCase(unittest.TestCase):
	"""A state folder, the setting on and an environment without the user's hosts."""

	def setUp(self):
		"""Make a temporary state folder and provider homes, with self-compaction switched on."""
		self.tmp = tempfile.mkdtemp(prefix="sc-", dir="/tmp" if os.path.isdir("/tmp") else None)	# short: socket paths
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.state = os.path.join(self.tmp, "state")
		os.makedirs(self.state)
		self.patch(mock.patch.object(home, "STATE", self.state))
		self.patch(mock.patch.object(home, "CONFIG", {}))
		self.patch(mock.patch.dict(os.environ, {"CODEX_HOME": os.path.join(self.tmp, "codex"), "COPILOT_HOME": os.path.join(self.tmp, "copilot"),
		                                        "XDG_STATE_HOME": os.path.join(self.tmp, "xdg")}))
		os.environ.pop("CODEX_APP_SERVER", None)
		self.setting(True)

	def patch(self, patcher):
		"""Start a patch and undo it after the test."""
		value = patcher.start()
		self.addCleanup(patcher.stop)
		return value

	def setting(self, on):
		"""Write the self-compaction switch into the general settings."""
		put(os.path.join(self.state, "general-settings.json"), json.dumps({"self_compaction": on}))

	def log(self):
		"""Return the lines of the self-compaction log."""
		try:
			with open(os.path.join(self.state, SC.LOG), encoding="utf-8") as f:
				return f.read().splitlines()
		except OSError:
			return []

	def rows(self):
		"""Return the recorded compaction rows."""
		try:
			with open(os.path.join(self.state, "compactions.jsonl"), encoding="utf-8") as f:
				return [json.loads(x) for x in f]
		except OSError:
			return []

	def rollout(self, tokens=150000, text=None, name="rollout-t1.jsonl"):
		"""A Codex transcript with TOKENS context and TEXT as the last answer."""
		rows = [{"type": "session_meta", "payload": {"id": "t1"}},
		        {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": tokens}}}}]
		if text:
			rows.append({"type": "response_item", "payload": {"type": "message", "role": "assistant",
			                                                  "content": [{"type": "output_text", "text": text}]}})
		path = os.path.join(self.tmp, name)
		put(path, "".join(json.dumps(r) + "\n" for r in rows))
		return path


class Marker(unittest.TestCase):
	"""Tests for the request marker in an answer."""
	def test_only_the_exact_last_line(self):
		"""Only a last line holding the marker alone asks for compaction."""
		self.assertTrue(GPT.asks_compaction("text\n  [[compact now]]"))
		self.assertTrue(GPT.asks_compaction("a\n[[compact now]]\n\n"))
		self.assertTrue(GPT.asks_compaction("  [[compact now]]  "))
		for text in ("say [[compact now]]", "[[compact now]]\nmore", "`[[compact now]]`", "", None):
			self.assertFalse(GPT.asks_compaction(text), text)


class Reasons(unittest.TestCase):
	"""Tests for the reason a provider cannot compact itself."""
	def test_provider_without_a_call_says_why(self):
		"""A provider without the call names its reason, and Claude without its mod names a missing file."""
		aider = P.get_provider("aider")
		self.assertEqual(aider.self_compaction_problem(), aider.SELF_COMPACT_REASON)
		self.assertTrue(aider.self_compaction_problem())
		with mock.patch("smk.project.current", SimpleNamespace(path=os.path.join(os.sep, "no-such-project"))):
			self.assertRegex(P.get_provider("claude").self_compaction_problem(), "^not possible: .*plugin.json is missing")


class Stop(HostCase):
	"""The Codex Stop hook."""

	def setUp(self):
		"""Make the provider able to compact and replace the process start with a mock."""
		super().setUp()
		self.patch(mock.patch.object(type(GPT), "self_compaction_problem", lambda prov: ""))
		self.spawn = self.patch(mock.patch.object(SC, "_spawn"))

	def stop(self, proto="codex", **more):
		"""Run the stop hook for a session whose answer asks for compaction."""
		data = dict({"session_id": "t1", "transcript_path": self.rollout(), "last_assistant_message": MARK}, **more)
		return SC.on_stop(proto, data)

	def test_starts_the_call_once(self):
		"""A request starts one detached self-compact call."""
		self.assertIs(self.stop(), True)
		self.spawn.assert_called_once_with(["self-compact", "--provider", "gpt", "--session", "t1"])

	def test_answer_from_the_transcript(self):
		"""Without an answer in the hook data the marker is read from the transcript."""
		self.assertTrue(SC.on_stop("codex", {"session_id": "t1", "transcript_path": self.rollout(text=MARK)}))
		self.assertFalse(SC.on_stop("codex", {"session_id": "t1", "transcript_path": self.rollout(text="plain")}))
		self.assertEqual(self.spawn.call_count, 1)

	def test_nothing_without_a_request(self):
		"""No marker, a sub-agent, no session, Claude or the switch off start nothing."""
		self.assertFalse(self.stop(last_assistant_message="plain"))
		self.assertFalse(self.stop(agent_id="a1"))
		self.assertFalse(self.stop(session_id=None))
		self.assertFalse(self.stop(proto="claude"))	# Claude compacts through its mod
		with mock.patch.object(P, "is_agent_transcript", lambda path: True):
			self.assertFalse(self.stop())
		self.setting(False)
		self.assertFalse(self.stop())
		self.spawn.assert_not_called()
		self.assertEqual(self.log(), [])

	def test_small_context_and_no_server_are_logged(self):
		"""A small context or an unreachable server starts nothing and is logged."""
		self.assertFalse(self.stop(transcript_path=self.rollout(tokens=99999, name="rollout-small.jsonl")))
		self.assertIn("still small", self.log()[-1])
		with mock.patch.object(type(GPT), "self_compaction_problem", lambda prov: "not possible: nowhere"):
			self.assertFalse(self.stop())
		self.assertIn("gpt t1: not possible: nowhere", self.log()[-1])
		self.spawn.assert_not_called()

	def test_failure_stays_quiet(self):
		"""A failed process start is logged and raises nothing."""
		self.spawn.side_effect = OSError("no fork")
		self.assertFalse(self.stop())
		self.assertIn("no fork", self.log()[-1])

	def test_stop_hook_ends_without_reminder(self):
		"""A started compaction ends the hook before the reminders; else they come as before."""
		emit = self.patch(mock.patch.object(P, "emit_stop_reminder"))
		self.patch(mock.patch.object(stop.common, "guard_reasons", lambda data, **_: []))
		for started, calls in ((True, 0), (False, 1)):
			emit.reset_mock()
			with mock.patch.object(SC, "on_stop", return_value=started) as on_stop, \
			     mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"session_id": "t1", "turn_id": "u"}))):
				stop.stop_hook()
			on_stop.assert_called_once()
			self.assertEqual(emit.call_count, calls)

	def test_spawn_is_detached(self):
		"""The call runs in its own session with the isolated interpreter and no pipes."""
		self.spawn.side_effect = None
		mock.patch.stopall()
		with mock.patch.object(subprocess, "Popen") as popen:
			SC._spawn(["self-compact", "x"])
		args, kwargs = popen.call_args
		self.assertEqual(args[0], [sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py"), "self-compact", "x"])
		self.assertIs(kwargs["start_new_session"], True)
		self.assertEqual((kwargs["stdout"], kwargs["stdin"], kwargs["cwd"]), (subprocess.DEVNULL, subprocess.DEVNULL, home.PROJECT))


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "no unix sockets")
class Codex(HostCase):
	"""Tests for self-compaction through the Codex app server."""
	def test_address_without_a_port_gives_the_reason(self):
		"""An address without a port is reported as not possible."""
		os.environ["CODEX_APP_SERVER"] = "ws://localhost"
		self.assertRegex(GPT.self_compaction_problem(), "^not possible")

	def test_dead_server_is_one_line(self):
		"""A dead server produces exactly one log line."""
		os.environ["CODEX_APP_SERVER"] = "ws://127.0.0.1:1"
		self.assertFalse(SC.run("gpt", "t1"))
		self.assertEqual(len(self.log()), 1)
		self.assertIn("not done", self.log()[0])


class FakeOpencode(BaseHTTPRequestHandler):
	"""Fake opencode HTTP server that records each request."""
	def log_message(self, *args):
		"""Keep the server quiet."""
		pass

	def reply(self, data):
		"""Send the data as a JSON answer."""
		body = json.dumps({"data": data}).encode()
		self.send_response(200)
		self.send_header("Content-Length", str(len(body)))
		self.end_headers()
		self.wfile.write(body)

	def do_GET(self):
		"""Record the request and answer a message, the message list or the session."""
		s = self.server
		s.calls.append(("GET", self.path, None, self.headers.get("Authorization")))
		if "/message/" in self.path:
			self.reply({"type": "compaction", "status": s.status})
		elif "/message?" in self.path:
			self.reply(s.messages)
		else:
			self.reply(s.session)

	def do_POST(self):
		"""Record the posted body and answer with an empty object."""
		s = self.server
		body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
		s.calls.append(("POST", self.path, body, self.headers.get("Authorization")))
		self.reply({})


def answer(text=MARK, tokens=150000):
	"""Return an assistant message with the given text and token count."""
	return {"type": "assistant", "content": [{"type": "reasoning", "text": "r"}, {"type": "text", "text": text}],
	        "tokens": {"input": tokens - 30000, "cache": {"read": 20000, "write": 10000}, "output": 5}}


class Copilot(HostCase):
	"""Tests for self-compaction planned for the Copilot extension."""
	def experimental(self, value=True):
		"""Write the experimental switch into the Copilot settings."""
		put(os.path.join(self.tmp, "copilot", "settings.json"), json.dumps({"experimental": value}))

	def command(self, *args):
		"""Run the self-compact command for Copilot and return its code and JSON."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			rc = SC.command(["--provider", "copilot", "--session", "c1"] + list(args))
		return rc, json.loads(out.getvalue())

	def test_reason_follows_the_settings(self):
		"""The reason is empty only when the experimental setting is true."""
		self.assertRegex(COPILOT.self_compaction_problem(), "^not possible: .*experimental")
		self.experimental("yes")
		self.assertTrue(COPILOT.self_compaction_problem())
		self.experimental()
		self.assertEqual(COPILOT.self_compaction_problem(), "")

	def test_plan(self):
		"""The plan says to compact only with a large context and both switches on."""
		self.experimental()
		self.assertEqual(self.command("--tokens", "150000"), (0, {"compact": True, "nudge": SC.NUDGE}))
		self.assertEqual(self.command("--tokens", "99999")[1], {"compact": False, "reason": "the context is still small"})
		self.assertEqual(self.command("--tokens", "undefined")[1]["compact"], False)
		self.experimental(False)
		self.assertIn("experimental", self.command("--tokens", "150000")[1]["reason"])
		self.setting(False)
		self.assertEqual(self.command("--tokens", "150000")[1]["reason"], "self-compaction is switched off")
		self.assertEqual(len(self.log()), 4)

	def test_outcome(self):
		"""A failure is only logged, and success records a row."""
		self.assertEqual(self.command("--failed", "Error: no"), (0, {}))
		self.assertEqual(self.rows(), [])
		self.assertIn("copilot c1: not done: Error: no", self.log()[-1])
		self.assertEqual(self.command("--done"), (0, {}))
		row, = self.rows()
		self.assertEqual((row["event"], row["provider"], row["session_id"]), ("self", "copilot", "c1"))

	def test_usage(self):
		"""Bad arguments print the usage, and a failed run returns 1."""
		for args in ([], ["--provider", "gpt"], ["--provider", "gpt", "--session", "a", "--bad", "1"]):
			with contextlib.redirect_stderr(io.StringIO()) as err:
				self.assertEqual(SC.command(args), 2)
			self.assertIn("usage:", err.getvalue())
		with mock.patch.object(SC, "run", return_value=False) as run:
			self.assertEqual(SC.command(["--provider", "gpt", "--session", "a"]), 1)
		run.assert_called_once_with("gpt", "a")

	def test_master_command(self):
		"""master.py knows the command and its help."""
		env = dict(os.environ, SESSION_MASTER_DIR=self.state, SESSION_MASTER_PROJECT_DIR=self.tmp, SESSION_MASTER_SERVER="off")
		rc, out, err = tkit.run_script(str(KIT / "master.py"), "help", "self-compact", env=env, cwd=self.tmp, stdin="")
		self.assertIn("--provider NAME --session ID", out, err)
		rc, out, err = tkit.run_script(str(KIT / "master.py"), "self-compact", env=env, cwd=self.tmp, stdin="")
		self.assertEqual(rc, 2, out + err)
		self.assertIn("usage: master.py self-compact", err)


class DefaultPlaces(unittest.TestCase):
	"""Tests for the default file places of the providers."""
	def test_below_the_home_folder(self):
		"""Without overrides the provider files are looked for below the home folder."""
		drop = ("CODEX_HOME", "CODEX_APP_SERVER", "COPILOT_HOME", "XDG_STATE_HOME")
		with mock.patch.dict(os.environ, {"HOME": "/h", "USERPROFILE": "/h"}):
			for name in drop:
				os.environ.pop(name, None)
			self.assertEqual(GPT._app_server_address(), os.path.join("/h/.codex", "app-server-control", "app-server-control.sock"))
			self.assertEqual(OPENCODE._service_file(), os.path.join("/h/.local/state", "opencode", "service.json"))
			with mock.patch("builtins.open", side_effect=OSError) as opened:
				self.assertTrue(COPILOT.self_compaction_problem())
			self.assertEqual(opened.call_args[0][0], os.path.join("/h/.copilot", "settings.json"))


class Failure(HostCase):
	"""After a call that failed the hard-limit reminder names /compact again."""

	def own(self):
		"""Make this session the master and ask whether it compacts itself."""
		put(os.path.join(self.state, "master.json"), json.dumps({"name": "m", "session_id": "c1"}))
		put(os.path.join(self.tmp, "copilot", "settings.json"), '{"experimental": true}')
		with mock.patch.object(main_context, "STATE", self.state):
			return main_context.self_compacts("c1", "copilot")

	def test_failed_then_working_again(self):
		"""A reported failure turns self-compaction off until a later success."""
		self.assertTrue(self.own())
		SC.extension("copilot", "c1", failed="Error: refused")
		self.assertFalse(self.own())
		SC.extension("copilot", "c1", done=True)
		self.assertTrue(self.own())

	def test_a_failed_call_is_remembered(self):
		"""An error raised by the compaction call leaves a failure mark."""
		with mock.patch.object(type(GPT), "self_compact", side_effect=RuntimeError("no")):
			self.assertFalse(SC.run("gpt", "t1"))
		self.assertTrue(os.path.exists(GPT.failure_mark(self.state, "t1")))

	def test_without_unix_sockets(self):
		"""Without Unix sockets the local app server is reported as not possible."""
		with mock.patch.object(socket, "AF_UNIX", create=True) as family:
			del socket.AF_UNIX
			self.assertRegex(GPT.self_compaction_problem(), "^not possible")
			self.assertIsNotNone(family)

	def test_a_start_that_fails(self):
		"""A process that cannot start leaves a failure mark and one log line."""
		data = {"session_id": "t1", "last_assistant_message": MARK, "transcript_path": self.rollout()}
		with mock.patch.object(SC, "_spawn", side_effect=OSError("no")), mock.patch.object(type(GPT), "self_compaction_problem", return_value=""):
			self.assertFalse(SC.on_stop("codex", data))
		self.assertTrue(os.path.exists(GPT.failure_mark(self.state, "t1")))
		self.assertEqual(len(self.log()), 1)

	def test_one_short_line(self):
		"""A log message is kept on one line of limited length."""
		SC.log("a\nb " + "x" * 500)
		line, = self.log()
		self.assertEqual(len(line.split(" ", 1)[1]), 300)
		self.assertIn(" a b x", line)

	def test_session_id_stays_a_file_name(self):
		"""A session id with path parts cannot leave the state folder."""
		for sid in ("../../x", "a/b"):
			path = SC._lock(sid)
			self.assertEqual(os.path.dirname(path), self.state)
			self.assertEqual(os.path.dirname(GPT.failure_mark(self.state, sid)), self.state)

	def test_row_holds_the_time_before_the_call(self):
		"""The row holds the start time before the call and the end time after it."""
		clock = [1000.0]

		def slow(prov, sid, nudge, tokens, wanted, done, ours):
			"""Advance the clock during the call and report it done."""
			clock[0] = 2000.0
			done("x")
			return True

		with mock.patch.object(type(GPT), "self_compact", slow), mock.patch.object(SC.time, "time", lambda: clock[0]):
			self.assertTrue(SC.run("gpt", "t1"))
		self.assertEqual((self.rows()[0]["epoch_seconds"], self.rows()[0]["end_epoch_seconds"]), (1000.0, 2000.0))

	def test_the_minimum_is_enough(self):
		"""A context of exactly the minimum size is compacted."""
		put(os.path.join(self.tmp, "copilot", "settings.json"), '{"experimental": true}')
		self.assertTrue(SC.extension("copilot", "c1", SC.MIN_TOKENS)["compact"])
		data = {"session_id": "t1", "last_assistant_message": MARK, "transcript_path": self.rollout(SC.MIN_TOKENS)}
		with mock.patch.object(SC, "_spawn") as spawn, mock.patch.object(type(GPT), "self_compaction_problem", return_value=""):
			self.assertTrue(SC.on_stop("codex", data))
		spawn.assert_called_once()

	def test_transcript_below_the_home_folder(self):
		"""A transcript path starting with a tilde is read from the home folder."""
		self.rollout()
		data = {"session_id": "t1", "last_assistant_message": MARK, "transcript_path": "~/rollout-t1.jsonl"}
		with mock.patch.dict(os.environ, {"HOME": self.tmp, "USERPROFILE": self.tmp}), mock.patch.object(SC, "_spawn") as spawn, \
		     mock.patch.object(type(GPT), "self_compaction_problem", return_value=""):
			self.assertTrue(SC.on_stop("codex", data))
		spawn.assert_called_once()

	def test_unreadable_copilot_settings(self):
		"""Copilot settings that are invalid or disable extensions prevent self-compaction."""
		for text in ("[]", "{"):
			put(os.path.join(self.tmp, "copilot", "settings.json"), text)
			self.assertRegex(COPILOT.self_compaction_problem(), "^not possible")
		put(os.path.join(self.tmp, "copilot", "settings.json"), '{"experimental":true,"extensions":{"enabled":false}}')
		self.assertIn("extensions are disabled", COPILOT.self_compaction_problem())


class Kinds(HostCase):
	"""The entries a session asked for get the kind "self"."""

	def events(self, prov, **kwargs):
		"""Return the compaction events of the test session."""
		return prov.compaction_events(self.tmp, "s", log_path=os.path.join(self.state, "compactions.jsonl"), **kwargs)

	def row(self, **fields):
		"""Append one row to the compaction record."""
		with open(os.path.join(self.state, "compactions.jsonl"), "a", encoding="utf-8") as f:
			f.write(json.dumps(fields) + "\n")

	def test_without_a_host_record(self):
		"""Only the session's own provider rows yield a self-compaction event."""
		self.assertIsNone(self.events(OPENCODE))
		self.row(event="self", provider="opencode", session_id="other", ts=1000, end=1010)
		self.row(event="self", provider="copilot", session_id="s", ts=1000, end=1010)
		self.assertIsNone(self.events(OPENCODE))
		self.row(event="self", provider="opencode", session_id="s", ts=1000, end=1010)
		event, = self.events(OPENCODE)
		self.assertEqual((event["kind"], event["trigger"], event["timestamp"]), ("self", "manual", "1970-01-01T00:16:50+00:00"))

	def test_marks_the_hook_pair(self):
		"""The host's event matching a request is marked as self-compaction."""
		for ts in (500, 1005):
			self.row(event="pre", session_id="s", ts=ts - 2)
			self.row(event="post", session_id="s", ts=ts)
		self.row(event="self", provider="copilot", session_id="s", ts=1000, end=1010)
		first, second = self.events(COPILOT)
		self.assertNotEqual(first.get("kind"), "self")
		self.assertEqual(second["kind"], "self")

	def test_saved_entry_is_not_doubled(self):
		"""A request already saved in the history is listed once."""
		keys = OPENCODE._compaction_detail("1970-01-01T00:16:45+00:00")
		self.row(**dict(keys, kind="self", event="history", provider="opencode", session_id="s"))
		self.row(event="self", provider="opencode", session_id="s", ts=1000, end=1010)
		event, = self.events(OPENCODE)
		self.assertEqual(event["kind"], "self")

	def test_one_entry_per_request(self):
		"""Repeated rows of one request do not mark or add more events than there are."""
		for ts in (1005, 1006):
			self.row(event="pre", session_id="s", ts=ts)
			self.row(event="post", session_id="s", ts=ts)
		for _ in range(2):
			self.row(event="self", provider="copilot", session_id="s", ts=1000, end=1010)
		self.assertEqual([e["kind"] for e in self.events(COPILOT)], ["self", "self"])

	def test_an_added_entry_keeps_the_order(self):
		"""An event added for a request is sorted by its time."""
		self.row(event="pre", session_id="s", ts=1999)
		self.row(event="post", session_id="s", ts=2000)
		self.row(event="self", provider="copilot", session_id="s", ts=1000, end=1010)
		self.assertEqual([e["kind"] == "self" for e in self.events(COPILOT)], [True, False])

	def test_the_margins_of_a_request(self):
		"""A host entry counts for a request only within the margins around it."""
		# a host's entry counts from 5 s before the request to 60 s after its end
		for ts, mine in ((995, True), (994, False), (1070, True), (1071, False)):
			with self.subTest(ts=ts):
				if os.path.exists(os.path.join(self.state, "compactions.jsonl")):
					os.remove(os.path.join(self.state, "compactions.jsonl"))
				name = "s%d" % ts
				self.row(event="pre", session_id=name, ts=ts)
				self.row(event="post", session_id=name, ts=ts)
				self.row(event="self", provider="copilot", session_id=name, ts=1000, end=1010)
				got = COPILOT.compaction_events(self.tmp, name, log_path=os.path.join(self.state, "compactions.jsonl"))
				self.assertEqual(len(got), 1 if mine else 2)

	def test_codex_rollout(self):
		"""The matching compaction of a Codex rollout is marked as self-compaction."""
		path = os.path.join(self.tmp, "rollout-s.jsonl")
		put(path, "".join(json.dumps({"type": "compacted", "timestamp": t, "payload": {}}) + "\n"
		                  for t in ("1970-01-01T00:10:00Z", "1970-01-01T00:16:45Z")))
		self.row(event="self", provider="gpt", session_id="s", ts=1000, end=1010)
		first, second = self.events(GPT, path=path)
		self.assertNotEqual(first.get("kind"), "self")
		self.assertEqual(second["kind"], "self")


class Shown(HostCase):
	"""Dashboard panel and hint of the master."""

	def test_hint_starts_where_the_call_acts(self):
		"""The context hint starts at the same size at which the call acts."""
		self.assertEqual(main_context.HINT_MIN, SC.MIN_TOKENS)

	def test_panel_names_the_reason(self):
		"""The panel shows the provider's reason, or support once a server answers."""
		got = snapshot_parts._self_compaction("gpt")
		self.assertEqual((got["supported"], got["reason"]), (False, GPT.self_compaction_problem()))
		os.environ["CODEX_APP_SERVER"] = app_server(self, FakeCodex()).address
		got = snapshot_parts._self_compaction("gpt")
		self.assertEqual((got["supported"], got["reason"]), (True, ""))

	def test_hint_only_for_a_reachable_session(self):
		"""The session is said to compact itself only when its server is reachable."""
		put(os.path.join(self.state, "master.json"), json.dumps({"name": "m", "session_id": "t1"}))
		with mock.patch.object(main_context, "STATE", self.state):
			self.assertFalse(main_context.self_compacts("t1", "gpt"))
			os.environ["CODEX_APP_SERVER"] = app_server(self, FakeCodex()).address
			self.assertTrue(main_context.self_compacts("t1", "gpt"))


class Install(unittest.TestCase):
	"""Tests for installing the self-compaction plugins into a project."""
	PLACES = {"opencode": (".opencode/plugins/smk-self-compact", "index.js", "templates/smk-self-compact/opencode"),
	          "copilot": (".github/extensions/smk-self-compact", "extension.mjs", "templates/smk-self-compact/copilot")}

	def setUp(self):
		"""Make an empty target folder and load the installer."""
		tmp = tempfile.mkdtemp(prefix="sci-")
		self.addCleanup(shutil.rmtree, tmp, True)
		self.target = tmp
		self.I = tkit.load_path("selfc_hosts_installer", tkit.kit_path("installer", folder=str(KIT)))

	def install(self, provider):
		"""Run the self-compaction install and return its output."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			self.I._install_self_compaction(self.target, provider, True)
		return out.getvalue()

	def test_installed_updated_and_foreign_kept(self):
		"""Kit files are created and updated, and a file that is not the kit's is kept."""
		for provider, (folder, name, source) in self.PLACES.items():
			kit_text = (KIT / source / name).read_text(encoding="utf-8")
			path = os.path.join(self.target, folder, name)
			self.assertIn("create " + folder, self.install(provider))
			with open(path, encoding="utf-8") as f:
				self.assertEqual(f.read(), kit_text)
			put(path, kit_text + "// older\n")
			self.assertIn("update " + folder, self.install(provider))
			put(path, "// mine\n")
			self.assertIn("kept    %s (not the kit's" % folder, self.install(provider))
			with open(path, encoding="utf-8") as f:
				self.assertEqual(f.read(), "// mine\n")

	def test_package_data(self):
		"""The package data ships every plugin template."""
		import glob
		import re
		patterns = json.loads(re.search(r"(?m)^session_master_kit = (\[.*\])$", (ROOT / "pyproject.toml").read_text(encoding="utf-8"))[1])
		shipped = {os.path.relpath(p, str(KIT)).replace(os.sep, "/") for pat in patterns for p in glob.glob(str(KIT / pat))}
		for folder, name, source in self.PLACES.values():
			self.assertIn(source + "/" + name, shipped)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Shims(unittest.TestCase):
	"""The two host files, run by node with a fake host and a fake python3."""

	def setUp(self):
		"""Make a temporary folder with a fake python3 that records its calls."""
		self.tmp = tempfile.mkdtemp(prefix="scj-")
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.calls = os.path.join(self.tmp, "calls")
		put(os.path.join(self.tmp, "bin", "python3"), '#!/bin/sh\necho "$@" >> "%s"\necho \'{"compact": true, "nudge": "go"}\'\n' % self.calls)
		os.chmod(os.path.join(self.tmp, "bin", "python3"), 0o755)

	only_fake = False	# True: PATH holds the fake interpreters alone
	during = ""	# what the fake host does while it compacts

	def node(self, script):
		"""Run the script with node and return its JSON output."""
		path = os.path.join(self.tmp, "run.mjs")
		put(path, script)
		rest = "" if self.only_fake else os.pathsep + os.environ["PATH"]
		env = dict(os.environ, PATH=os.path.join(self.tmp, "bin") + rest)
		run = subprocess.run([shutil.which("node"), path], capture_output=True, text=True, timeout=300, env=env, cwd=self.tmp)
		self.assertEqual(run.returncode, 0, run.stderr)
		return json.loads(run.stdout)

	def made(self):
		"""Return the recorded calls of the fake python."""
		try:
			with open(self.calls, encoding="utf-8") as f:
				return f.read().splitlines()
		except OSError:
			return []

	def python_only(self):
		"""Leave `python` as the one interpreter."""
		os.rename(os.path.join(self.tmp, "bin", "python3"), os.path.join(self.tmp, "bin", "python"))
		self.only_fake = True

	def test_python_as_the_second_name(self):
		"""Both plugins still work when only the name python exists."""
		self.python_only()
		self.assertEqual(self.extension([self.USAGE, self.ASKED, self.IDLE]), ["compact", "send go"])
		self.assertEqual(len(self.made()), 2)
		self.test_opencode_plugin(before=2)

	def test_copilot_one_request_at_a_time(self):
		"""A second idle during the first one does not compact twice."""
		source = [self.USAGE, self.ASKED]
		self.assertEqual(self.extension(source, after="""
const first = handlers["session.idle"]({data: {}});
await handlers["assistant.message"](%s);
await handlers["session.idle"]({data: {}});
await first;
""" % json.dumps(self.ASKED[1])), ["compact", "send go"])

	def test_opencode_plugin(self, before=0):
		"""The plugin compacts only the session whose turn succeeded."""
		shutil.copy(str(KIT / "templates/smk-self-compact/opencode/index.js"), os.path.join(self.tmp, "plugin.mjs"))
		out = self.node("""
import plugin from "./plugin.mjs";
let types, signal;
const events = [{type: "session.execution.started", data: {sessionID: "no"}}, {type: "session.execution.succeeded", data: {sessionID: "ses_1"}}];
const stop = plugin.setup({location: {directory: process.cwd()}, event: {subscribe: async function* (o) { types = o.types; signal = o.signal; yield* events; }}});
setTimeout(() => { stop(); process.stdout.write(JSON.stringify([plugin.id, types, signal.aborted])); }, 1500);
""")
		self.assertEqual(out, ["smk-self-compact", ["session.execution.succeeded"], True])
		self.assertEqual(self.made()[before:], ["-I session-master-kit/master.py self-compact --provider opencode --session ses_1"])

	def extension(self, events, success=True, after=""):
		"""Load the extension with a fake SDK, send the events and return its actions."""
		source = (KIT / "templates/smk-self-compact/copilot/extension.mjs").read_text(encoding="utf-8")
		put(os.path.join(self.tmp, "ext.mjs"), source.replace('"@microsoft/copilot-sdk/extension"', '"./sdk.mjs"'))
		put(os.path.join(self.tmp, "sdk.mjs"), """
export const seen = [], handlers = {};
export const joinSession = async () => ({ sessionId: "c1", on: (n, f) => { handlers[n] = f; },
  rpc: { history: { compact: async () => { seen.push("compact"); %s return { success: %s }; } } },
  send: async (m) => { seen.push("send " + m.prompt); } });
""" % (self.during, json.dumps(success)))
		return self.node("""
import "./ext.mjs";
import { seen, handlers } from "./sdk.mjs";
for (const [name, event] of %s) await handlers[name](event);
%s
process.stdout.write(JSON.stringify(seen));
""" % (json.dumps(events), after))

	USAGE = ["session.usage_info", {"data": {"currentTokens": 150000}}]
	ASKED = ["assistant.message", {"data": {"content": MARK}}]
	IDLE = ["session.idle", {"data": {}}]

	def test_copilot_compacts_then_nudges_once(self):
		"""A request compacts once, then records the success and sends the nudge."""
		sub = ["assistant.message", {"agentId": "a", "data": {"content": "plain"}}]
		small = ["session.usage_info", {"agentId": "a", "data": {"currentTokens": 5}}]
		self.assertEqual(self.extension([self.USAGE, self.ASKED, sub, small, self.IDLE, self.IDLE]), ["compact", "send go"])
		base = "-I session-master-kit/master.py self-compact --provider copilot --session c1 "
		self.assertEqual(self.made(), [base + "--tokens 150000", base + "--done"])

	def test_copilot_nothing_without_a_request(self):
		"""A child's marker, an aborted turn or a plain answer compacts nothing."""
		child = ["assistant.message", {"data": {"content": MARK, "parentToolCallId": "p"}}]
		aborted = ["session.idle", {"data": {"aborted": True}}]
		self.assertEqual(self.extension([child, self.IDLE, self.ASKED, aborted, ["assistant.message", {"data": {"content": "no"}}], self.IDLE]), [])
		self.assertEqual(self.made(), [])

	def test_copilot_quoted_marker_and_a_refused_plan(self):
		"""A quoted marker asks nothing, and a refused plan does not compact."""
		quoted = ["assistant.message", {"data": {"content": "say [[compact now]]"}}]
		self.assertEqual(self.extension([quoted, self.IDLE]), [])
		self.assertEqual(self.made(), [])
		put(os.path.join(self.tmp, "bin", "python3"), '#!/bin/sh\necho \'{"compact": false, "reason": "off"}\'\n')
		self.assertEqual(self.extension([self.ASKED, self.IDLE]), [])

	def overtaken(self, name, event):
		"""What the extension does when NAME arrives while the kit is asked for the plan."""
		return self.extension([self.USAGE, self.ASKED], after="""
const first = handlers["session.idle"]({data: {}});
await handlers[%s](%s);
await first;
""" % (json.dumps(name), json.dumps(event)))

	def test_copilot_overtaken_while_waiting(self):
		"""Another compaction or an abort while waiting cancels the call."""
		self.assertEqual(self.overtaken("session.compaction_start", {"data": {}}), [])
		self.assertEqual(self.overtaken("session.idle", {"data": {"aborted": True}}), [])
		self.assertEqual(self.overtaken("session.compaction_start", {"agentId": "a", "data": {}}), ["compact", "send go"])

	def test_copilot_abort_during_the_compaction(self):
		"""An abort during the compaction drops the nudge, but its own start does not."""
		self.during = 'await handlers["session.compaction_start"]({data: {}}); await handlers["session.idle"]({data: {aborted: true}});'
		self.assertEqual(self.extension([self.USAGE, self.ASKED, self.IDLE]), ["compact"])
		self.during = 'await handlers["session.compaction_start"]({data: {}});'	# the call's own start
		self.assertEqual(self.extension([self.ASKED, self.IDLE]), ["compact", "send go"])

	def test_copilot_abort_does_not_stick(self):
		"""An earlier abort does not block a later request."""
		aborted = ["session.idle", {"data": {"aborted": True}}]
		self.assertEqual(self.extension([aborted, self.ASKED, self.IDLE]), ["compact", "send go"])

	def test_copilot_marker_with_blanks(self):
		"""The marker is recognized with blanks around it."""
		self.assertEqual(self.extension([["assistant.message", {"data": {"content": "x\n  [[compact now]]  "}}], self.IDLE]), ["compact", "send go"])

	def test_copilot_kit_that_fails_is_asked_once_per_step(self):
		"""A failing kit command is asked once per step under the first name only."""
		put(os.path.join(self.tmp, "bin", "python3"), '#!/bin/sh\necho "$@" >> "%s"\nexit 2\n' % self.calls)
		put(os.path.join(self.tmp, "bin", "python"), '#!/bin/sh\necho second >> "%s"\nexit 2\n' % self.calls)
		os.chmod(os.path.join(self.tmp, "bin", "python"), 0o755)
		self.assertEqual(self.extension([self.ASKED, self.IDLE]), [])	# node ends well: the failed report is swallowed
		self.assertEqual([c.split(" c1 ")[1].split()[0] for c in self.made() if c.startswith(("-I", "second"))], ["--tokens", "--failed"])

	def test_opencode_plugin_older_field(self):
		"""The plugin also reads the session id from the older event field."""
		shutil.copy(str(KIT / "templates/smk-self-compact/opencode/index.js"), os.path.join(self.tmp, "plugin.mjs"))
		self.node("""
import plugin from "./plugin.mjs";
plugin.setup({location: {directory: process.cwd()}, event: {subscribe: async function* () { yield {type: "session.execution.succeeded", properties: {sessionID: "ses_2"}}; }}});
setTimeout(() => process.stdout.write("[]"), 1500);
""")
		self.assertEqual(self.made(), ["-I session-master-kit/master.py self-compact --provider opencode --session ses_2"])

	def test_copilot_serves_a_later_request(self):
		"""A second request after the first one is served too."""
		self.assertEqual(self.extension([self.ASKED, self.IDLE, self.ASKED, self.IDLE]), ["compact", "send go", "compact", "send go"])

	def test_copilot_refusal_is_reported_once(self):
		"""A refused compaction is reported once and not retried."""
		self.assertEqual(self.extension([self.ASKED, self.IDLE, self.IDLE], success=False), ["compact"])
		self.assertEqual([c.split(" c1 ")[1].split()[0] for c in self.made()], ["--tokens", "--failed"])


if __name__ == "__main__":
	unittest.main()
