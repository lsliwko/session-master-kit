"""Local command audit across provider payloads, gate answers and damaged or rotated logs."""
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

project = tkit.temp_project("audit-")
with patch.dict(os.environ, project.env, clear=True):
	master = tkit.load("master")
	from smk.hooks import after_tool, before_tool, events
	from smk.session import home
	from smk.usage import command_audit as audit

SHELL = dict(tool_name="Bash", session_id="private-session", tool_use_id="private-call",
             tool_input={"command": "echo private-key | cat /private/path"})


class CommandAudit(unittest.TestCase):
	"""Drive hook handlers with synthetic payloads and an isolated state folder."""

	def setUp(self):
		"""Give each test an empty log location."""
		state = tkit.temp_dir("audit-state-")
		self.log = Path(state, audit.LOG)
		for change in (patch.object(home, "STATE", state), patch.dict(home.CONFIG, command_audit=True),
		               patch.dict(os.environ, project.env, clear=True)):
			change.start()
			self.addCleanup(change.stop)

	def send(self, handler, payload):
		"""Return the complete hook answer."""
		with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), patch.object(sys, "stdout", io.StringIO()) as out, \
		     patch.object(sys, "stderr", io.StringIO()) as err:
			return handler(), out.getvalue(), err.getvalue()

	def test_opt_in_and_decisions(self):
		"""A busy or broken log must leave the plugin refusal and the normal response intact."""
		with patch.dict(home.CONFIG, command_audit=False):
			allowed = self.send(before_tool.hook, SHELL)
			with patch.object(before_tool.loader, "plugin_hook_checks", return_value=(["private-denial"], [])):
				denied = self.send(before_tool.hook, SHELL)
		self.assertFalse(self.log.exists())
		self.assertNotEqual(allowed, denied)
		with patch.object(audit, "record", side_effect=OSError):
			self.assertEqual(self.send(before_tool.hook, SHELL), allowed)
			with patch.object(before_tool.loader, "plugin_hook_checks", return_value=(["private-denial"], [])):
				self.assertEqual(self.send(before_tool.hook, SHELL), denied)
		with patch.object(before_tool.loader, "plugin_hook_checks", return_value=(["private-denial"], [])):
			self.assertEqual(self.send(before_tool.hook, SHELL), denied)
		report = audit.summary(home.STATE)
		self.assertEqual((report["start"], report["blocked"], report["prompt"]), (0, 1, 0))
		self.assertEqual(report["causes"][0]["cause"], "Plugin check")
		self.assertNotIn("private", self.log.read_text())

	def test_protocols(self):
		"""Canonical shell aliases and different ID layouts pair independently even with reused IDs."""
		payloads = [SHELL,
		            dict(provider="gpt", tool_name="exec_command", tool_input={"cmd": "echo private"},
		                 codex_session_id="private-session", call_id="private-call"),
		            dict(conversationId="private-session", toolCall=dict(id="private-call", name="run_command",
		                 args={"CommandLine": "echo private"})),
		            dict(session_id="private-session", tool_name="run_shell_command", tool_input={"command": "echo private"},
		                 tool_call_id="private-call", hook_event_name="BeforeTool")]
		for payload in payloads:
			self.send(before_tool.hook, payload)
		for payload in reversed(payloads):
			self.send(after_tool.post_hook, dict(payload, hook_event_name="AfterTool" if "hook_event_name" in payload else "PostToolUse",
			                                    tool_response={"stdout": "private", "exit_code": 1}))
		report = audit.summary(home.STATE)
		self.assertEqual((report["paired"], report["failed"]), (4, 4))
		rows = [json.loads(line) for line in self.log.read_text().splitlines()]
		self.assertEqual({r["protocol"] for r in rows}, {"claude", "codex", "gemini-cli", "antigravity"})
		self.assertNotIn("private", self.log.read_text())

	def test_unmatched(self):
		"""Missing, repeated and unrelated IDs cannot consume a start twice or across sessions."""
		for payload in (SHELL, dict(SHELL, tool_use_id=None)):
			self.send(before_tool.hook, payload)
		for payload in (dict(SHELL, session_id="other"), dict(SHELL, tool_use_id=None), dict(SHELL, agent_id="other"),
		                dict(SHELL, provider="gpt"), SHELL, SHELL):
			self.send(events.event_hook, dict(payload, hook_event_name="PostToolUseFailure"))
		report = audit.summary(home.STATE)
		self.assertEqual((report["paired"], report["unmatched_starts"], report["unmatched_finishes"]), (1, 1, 5))
		self.assertEqual(report["failed"], 6)

	def test_structured_results(self):
		"""Use result flags and exit codes without searching command output for error words."""
		payload = dict(sessionId="private-session", toolCallId="private-call", toolName="bash",
		               toolArgs={"command": "echo private"})
		for result in ({"resultType": "failure"}, {"resultType": "success", "text": "error: private"}):
			self.send(before_tool.hook, payload)
			self.send(after_tool.post_hook, dict(payload, toolResult=result))
		for fields in (dict(tool_result={"isError": True}), dict(exit_code=2), dict(tool_response="error")):
			self.send(after_tool.post_hook, dict(SHELL, **fields))
		report = audit.summary(home.STATE)
		self.assertEqual((report["paired"], report["finish"], report["failed"]), (2, 5, 3))
		self.assertNotIn("private", self.log.read_text())

	def test_groups(self):
		"""Separate kit gates from reported permission reasons even when the same call is observed twice."""
		with patch.object(before_tool, "_hook_builtin_reason", return_value="BLOCKED (file lock): private"):
			self.send(before_tool.hook, dict(SHELL, tool_name="Edit"))
		for reason, command in (("workspace", "cd private"), ({"type": "rule"}, "a && b"), ("mode", "a > b")):
			self.send(events.event_hook, dict(SHELL, hook_event_name="PermissionDenied", reason=reason,
			                                  tool_input={"command": command}))
		groups = audit.summary(home.STATE)["causes"]
		self.assertEqual({(g["event"], g["cause"], g["shape"]) for g in groups},
		                 {("blocked", "File lock", "file-tool"), ("denied", "path", "change-directory"),
		                  ("denied", "policy", "chain"), ("denied", "mode", "redirect")})
		self.assertNotIn("private", self.log.read_text())

	def test_permissions(self):
		"""A request is distinct from a denial. The CLI groups causes without printing raw fields."""
		for name in ("PermissionRequest", "PermissionRequest", "PermissionDenied"):
			payload = dict(SHELL, hook_event_name=name, permissionDecisionReason="sandbox private", cwd="/private")
			self.assertEqual(self.send(events.event_hook, payload), (0, "", ""))
		self.send(events.event_hook, dict(tool_name="Read", hook_event_name="PermissionRequest"))
		self.send(events.event_hook, dict(SHELL, hook_event_name="Notification"))
		self.send(before_tool.hook, dict(SHELL, tool_name="Read"))
		with self.log.open("ab") as f:
			f.write(b'{"event":"private"}\n{bad\n')
		before = self.log.read_bytes()
		rc, out, err = project.run("master", "command-audit", "--json", env=dict(project.env, SESSION_MASTER_DIR=home.STATE))
		self.assertEqual(rc, 0, err)
		report = json.loads(out)
		self.assertEqual((report["start"], report["prompt"], report["denied"], report["skipped"]), (0, 3, 1, 2))
		self.assertEqual(report["causes"][0], dict(count=2, cause="sandbox", event="prompt", shape="pipeline", protocol="claude"))
		self.assertIn("unknown  file-tool", audit.format_report(report))
		self.assertNotIn("private", out)
		self.assertNotIn(b"private", before.splitlines()[0])
		self.assertEqual(self.log.read_bytes(), before)

	def test_unavailable_log(self):
		"""A non-file or a held lock cannot delay or change a hook answer."""
		with patch.dict(home.CONFIG, command_audit=False):
			expected = self.send(before_tool.hook, SHELL)
		with patch.object(audit.PC.state_files(), "locked", side_effect=OSError) as lock:
			self.assertEqual(self.send(before_tool.hook, SHELL), expected)
			lock.assert_called_once_with(str(self.log), 0)
		self.log.mkdir()
		self.assertEqual(self.send(before_tool.hook, SHELL), expected)
		with self.assertRaises(audit.KitError):
			audit.summary(home.STATE)

	def test_retention(self):
		"""Rotation retains recent complete events and recovers from a cut tail."""
		with patch.object(audit, "LIMIT", 1024):
			self.log.write_bytes(b"x" * 2048)
			for i in range(20):
				self.send(before_tool.hook, dict(SHELL, tool_use_id=str(i)))
				self.assertLessEqual(self.log.stat().st_size, audit.LIMIT)
			self.send(after_tool.post_hook, dict(SHELL, tool_use_id="19"))
			report = audit.summary(home.STATE)
			self.assertEqual((report["paired"], report["skipped"]), (1, 0))
			self.assertLess(report["start"], 20)


if __name__ == "__main__":
	unittest.main()
