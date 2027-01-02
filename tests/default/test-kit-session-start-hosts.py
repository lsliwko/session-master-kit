"""Session-start handover of the hosts besides Claude Code and Codex: the hook entries of their templates, `session-hook` answering each
host's session-start payload in that host's format, and the folder of a served hook call whose name needs no decoding."""
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

MARK = "HANDOVER-MARK-ONE"
# host -> (template, example, path to the list of session-start entries, the session-hook entry; timeouts in seconds)
SH = "sh session-master-kit/hook.sh session-hook"
HOSTS = {
	"antigravity": ("antigravity", "hooks.antigravity", ("session-master", "SessionStart"),
	                {"type": "command", "command": "sh ../session-master-kit/hook.sh session-hook", "timeout": 8}),
	"copilot": ("copilot", "hooks.copilot", ("hooks", "sessionStart"), {"type": "command", "bash": SH, "timeoutSec": 8}),
	"cursor": ("cursor", "hooks.cursor", ("hooks", "sessionStart"), {"command": SH}),
	"devin": ("devin-desktop", "hooks.devin-desktop", ("SessionStart", 0, "hooks"), {"type": "command", "command": SH}),
}


class SessionStart(unittest.TestCase):
	"""A home with the kit and one added project that has a handover."""

	@classmethod
	def setUpClass(cls):
		"""Make the project and the environment of a hook call."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		root = Path(tmp.name).resolve()
		cls.home, cls.one, state = root / "local", root / "code one", root / "state"
		for folder in (cls.home, cls.one / "docs", state):
			folder.mkdir(parents=True)
		(cls.one / "docs" / "handover.md").write_text(MARK + "\n")
		cls.kit = cls.home / "session-master-kit"
		tkit.copy_kit(str(cls.kit))
		(cls.kit / "session-master-config.json").write_text(json.dumps({"projects": {"one": {"folder": str(cls.one)}}}))
		cls.env = {k: v for k, v in os.environ.items() if not any(part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "SMK_"))}
		cls.env.update(SESSION_MASTER_DIR=str(state), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")

	def answer(self, payload, **env):
		"""The JSON that `session-hook` prints for PAYLOAD, run in the folder of the added project."""
		code, out, err = tkit.run_script(self.kit / "master.py", "session-hook", env=dict(self.env, **env), cwd=str(self.one),
		                                 stdin=json.dumps(payload))
		self.assertEqual(code, 0, err)
		return json.loads(out)

	def test_templates_run_session_hook(self):
		"""The template and the example of each host run `session-hook` at session start."""
		for host, (template, example, path, entry) in HOSTS.items():
			for file in (self.kit / "templates" / ("hooks.%s.example.json" % template),
			             Path(tkit.ROOT) / "examples" / "hooks" / (example + ".example.json")):
				entries = json.loads(file.read_text(encoding="utf-8"))
				for part in path:
					entries = entries[part]
				self.assertEqual([e for e in entries if "session-hook" in str(e)], [entry], (host, file))

	def test_antigravity(self):
		"""Antigravity reads `injectSteps`."""
		out = self.answer({"hookEventName": "SessionStart", "conversationId": "a", "cwd": str(self.one), "workspacePaths": [str(self.one)]})
		self.assertIn(MARK, out["injectSteps"][0]["systemMessage"]["systemMessage"])

	def test_copilot(self):
		"""Copilot CLI reads the top-level `additionalContext`."""
		out = self.answer({"sessionId": "c", "timestamp": 1, "cwd": str(self.one), "source": "new"})
		self.assertEqual(list(out), ["additionalContext"])
		self.assertIn(MARK, out["additionalContext"])

	def test_cursor(self):
		"""Cursor reads `additional_context`."""
		out = self.answer({"hook_event_name": "sessionStart", "cursor_version": "1", "session_id": "u", "composer_mode": "agent"})
		self.assertEqual(list(out), ["additional_context"])
		self.assertIn(MARK, out["additional_context"])

	def test_devin(self):
		"""Devin reads `hookSpecificOutput.additionalContext`; its SessionStart payload names no folder: the one the hook runs in counts."""
		out = self.answer({"hook_event_name": "SessionStart", "session_id": "d"})
		self.assertIn(MARK, out["hookSpecificOutput"]["additionalContext"])

	def test_devin_second_call_of_one_start(self):
		"""Devin runs the hook of its own file and of `.claude/settings.json`: the second call of one start prints nothing."""
		now = time.time()

		def call(sid, source, at=None):
			"""Run the session start hook and tell whether it printed the mark, or None for no output. AT = the time of its clock, else one time for all these calls."""
			payload = {"hook_event_name": "SessionStart", "session_id": sid, "source": source}
			clock = self.kit.parent / "at-time.py"	# a stopped clock: the time the processes take to start does not count
			clock.write_text("import runpy, sys, time\nat = float(sys.argv.pop(1))\ntime.time = lambda: at\nsys.argv.pop(0)\n"
			                 "sys.path.insert(0, %r)\nrunpy.run_path(sys.argv[0], run_name='__main__')\n" % str(self.kit))
			code, out, err = tkit.run_script(clock, str(now if at is None else at), self.kit / "master.py", "session-hook", env=dict(self.env, DEVIN_PROJECT_DIR=str(self.one)),
			                                 cwd=str(self.one), stdin=json.dumps(payload))
			self.assertEqual(code, 0, err)
			return MARK in out if out.strip() else None
		rows = Path(self.env["SESSION_MASTER_DIR"]) / "session-starts.json"
		self.assertEqual([call("t", "startup"), call("t", "startup")], [True, None])
		self.assertEqual([call("t", "resume"), call("v", "startup"), call("t", "startup")], [True, True, None])
		kept = json.loads(rows.read_text())
		rows.write_text(json.dumps({k: t - 11 for k, t in kept.items()}))
		self.assertTrue(call("t", "startup"), "a later start of the same session gets the handover again")
		self.assertEqual(list(json.loads(rows.read_text())), ["t startup"], "old rows are dropped")
		first = json.loads(rows.read_text())["t startup"]
		self.assertIsNone(call("t", "startup", first + 8), "the two hooks of one start may be some seconds apart")
		self.assertTrue(call("t", "startup", first + 10), "ten seconds later it is a new start")
		rows.unlink()
		rows.mkdir()
		self.addCleanup(rows.rmdir)
		self.assertTrue(call("t", "startup"), "without the record the handover is printed")

	def test_other_hosts_are_not_deduplicated(self):
		"""Without the Devin variable every call answers, and so does a Devin call without a session id."""
		payload = {"hook_event_name": "SessionStart", "session_id": "same", "source": "startup"}
		for _ in range(2):
			self.assertIn(MARK, self.answer(payload)["hookSpecificOutput"]["additionalContext"])
		for _ in range(2):
			out = self.answer({"hook_event_name": "SessionStart", "source": "startup"}, DEVIN_PROJECT_DIR=str(self.one))
			self.assertIn(MARK, out["hookSpecificOutput"]["additionalContext"])

	def test_other_events_and_empty_answers(self):
		"""Copilot replies with top-level context across its native hooks. Cursor does so at startup only."""
		providers = tkit.load("providers", root=str(self.home))
		for protocol, key in (("copilot", "additionalContext"), ("cursor", "additional_context")):
			prompt = {"additionalContext": "t"} if protocol == "copilot" else {
				"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "t"}}
			for event, text, expected in (("UserPromptSubmit", "t", prompt), ("SessionStart", "t", {key: "t"}), ("SessionStart", None, None)):
				with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
					self.assertEqual(providers.emit_context_injection(protocol, event, text), 0)
				self.assertEqual(json.loads(out.getvalue() or "null"), expected, (protocol, event, text))


class Folder(unittest.TestCase):
	"""The folder of a hook call that hook.cmd sends."""
	NAMES = ("a%20b", "a b zażółć")

	@classmethod
	def setUpClass(cls):
		"""Load a private copy of the kit as the server does."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		kit = Path(tmp.name).resolve() / "session-master-kit"
		tkit.copy_kit(str(kit))
		env = {k: v for k, v in os.environ.items() if not any(part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "SMK_"))}
		env.update(SESSION_MASTER_DIR=str(kit.parent / "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		patch = mock.patch.dict(os.environ, env, clear=True)
		patch.start()
		cls.addClassCleanup(patch.stop)
		assert tkit.load_path("folder_dashboard", kit / "dashboard.py").M
		from smk.dashboard import hook_api
		cls.api = hook_api

	def cwd(self, body, **headers):
		"""The folder the server runs the hook in for a POST with BODY and HEADERS."""
		given = {"X-SMK-Hook-Name": "hook", "X-SMK-Id": "request-folder", "Content-Length": str(len(body)), **headers}
		handler = SimpleNamespace(headers=given, rfile=io.BytesIO(body), wfile=io.BytesIO(), send_response=lambda *_: None,
		                          send_header=lambda *_: None, end_headers=lambda: None, _send_json=lambda *_: None)
		with mock.patch.object(self.api, "run", return_value={"rc": 0, "out": b"", "err": b"", "ms": 0, "repeated": False}) as run:
			self.api.handle(handler, "POST", "/api/v3/hook")
		return run.call_args.args[3]

	def test_folder_from_set_output(self):
		"""hook.cmd's folder is in PWD, which every server version reads, also a running one that is older than the launcher: the name
		arrives as it is, before CD."""
		for name in self.NAMES:
			env = ("CD=/elsewhere\r\nPWD=C:\\x\\%s\r\n" % name).encode("utf-8")
			self.assertEqual(self.cwd(b"{}&" + env, **{"X-SMK-Env-Bytes": str(len(env))}), "C:\\x\\" + name)

	def test_encoded_header_and_older_names(self):
		"""The encoded header of hook_client.py wins and is decoded; without it PWD, then CD."""
		from urllib.parse import quote
		for name in self.NAMES:
			self.assertEqual(self.cwd(b"{}\x1ePWD=/no\0\0", **{"X-SMK-Cwd": quote("/x/" + name)}), "/x/" + name)
		self.assertEqual(self.cwd(b"{}\x1ePWD=/p\0CD=/c\0\0"), "/p")
		self.assertEqual(self.cwd(b"{}\x1eCD=/c\0\0"), "/c")

	def test_hook_cmd(self):
		"""hook.cmd sets PWD and sends stdin directly to the client without dumping the environment."""
		text = Path(tkit.KIT, "hook.cmd").read_text(encoding="utf-8")
		before = text[:text.index('hook_client.py" "%_SMKN%" "%_SMKI%" -')]
		self.assertNotRegex(text, r"(?im)^\s*set\s*>")
		self.assertEqual(re.findall(r'(?im)^[ \t]*set[ \t]+("?PWD=.*?)[ \t]*$', before), ['"PWD=%CD%"'])
		self.assertNotIn("-H \"X-SMK-Cwd", text)


if __name__ == "__main__":
	unittest.main()
