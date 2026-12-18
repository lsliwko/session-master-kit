"""Exercise installed hooks in separate processes with the audit disabled, locked and enabled."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)


class InstalledAudit(unittest.TestCase):
	"""Check the hook responses and retained metadata of an isolated installation."""

	def test_hook_round_trip(self):
		"""Recording across processes preserves responses even while another process holds the log lock."""
		project = tkit.temp_project("audit-live-")
		kit = Path(project.proj, "session-master-kit")
		tkit.copy_kit(str(kit))
		master = str(kit / "master.py")
		config = kit / "session-master-config.json"
		log = Path(project.state, "command-audit.jsonl")
		shell = dict(tool_name="Bash", tool_input={"command": "echo private | cat"},
		             session_id="private-session", tool_use_id="private-call")

		def hooks():
			"""Deliver one complete shell call with a permission request between the two tool hooks."""
			return [project.run(master, hook, stdin=json.dumps(dict(shell, hook_event_name=event)))
			        for hook, event in (("hook", "PreToolUse"), ("event-hook", "PermissionRequest"),
			                            ("post-hook", "PostToolUse"))]

		baseline = hooks()
		self.assertEqual([rc for rc, out, err in baseline], [0, 0, 0])
		self.assertFalse(log.exists())
		config.write_text('{"command_audit": true}', encoding="utf-8")
		with tkit.load("platform_compat", register=True).state_files().locked(str(log), 0):
			self.assertEqual(hooks(), baseline)
			self.assertFalse(log.exists())
		self.assertEqual(hooks(), baseline)
		before = log.read_bytes()
		self.assertNotIn(b"private", before)
		rc, out, err = project.run(master, "command-audit", "--json")
		self.assertEqual(rc, 0, err)
		report = json.loads(out)
		self.assertTrue(report["enabled"])
		self.assertEqual((report["paired"], report["prompt"], report["denied"]), (1, 1, 0))
		self.assertEqual(log.read_bytes(), before)
		self.assertEqual(config.read_text(encoding="utf-8"), '{"command_audit": true}')


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
