"""Check draft reminders and background notice routing without running live agents."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
sys.dont_write_bytecode = True


def load(name, path):
	"""Load a kit script from its checkout path."""
	return tkit.load_path(name, path, register=True)


class DraftReminder(unittest.TestCase):
	"""Exercise the real PostToolUse payload and output format."""

	def setUp(self):
		"""Keep hook state in a temporary directory and turn off unrelated notices."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.state = Path(tmp.name)
		self.master = load("draft_test_master", Path(tkit.kit_path("master", folder=KIT)))
		self.hook = self.master.post_hook
		config = {"large_output_guard": False, "brief_hook_exempt_types": ["Explore"]}
		settings = patch.multiple(self.master, CONFIG=config, REPO=str(self.state), STATE=str(self.state),
		                          TOOLING={}, _loaded_plugins=lambda: [])
		settings.start()
		self.addCleanup(settings.stop)

	def post(self, tool="Read", agent="agent1", output="", **fields):
		"""Return the context injected for one synthetic tool completion."""
		event = dict(hook_event_name="PostToolUse", session_id="session", cwd=str(self.state), tool_name=tool, tool_response=output)
		if agent is not None:
			event["agent_id"] = agent
		event.update(fields)
		out = io.StringIO()
		with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(out):
			self.assertEqual(self.hook(), 0)
		return json.loads(out.getvalue() or "{}").get("hookSpecificOutput", {}).get("additionalContext", "")

	def test_read_output_accumulates_per_agent_and_warns_once(self):
		"""A status check-in leaves the draft reminder armed, and a sibling's reads count separately."""
		self.assertEqual(self.post("Write", tool_input={"file_path": "docs/agent-status/job.md"}), "")
		self.assertEqual(self.post(output="x" * 40000), "")
		self.assertEqual(self.post(agent="agent2", output="x" * 40000), "")
		self.assertIn("20,000 tokens", self.post("Bash", output="x" * 40000))
		self.assertEqual(self.post(output="x" * 80000), "")
		self.assertIn("SAVE AN EARLY DRAFT", self.post("Grep", agent="agent2", output="x" * 40000))

	def test_edit_suppresses_reminder_and_failed_edit_does_not(self):
		"""Only a successful edit outside the status directory counts as work."""
		self.assertEqual(self.post("Edit", tool_input={"file_path": "draft.md"}), "")
		self.assertEqual(self.post(output="x" * 100000), "")
		self.assertEqual(self.post("Edit", agent="agent2", output={"is_error": True}, tool_input={"file_path": "draft.md"}), "")
		self.assertIn("SAVE AN EARLY DRAFT", self.post(agent="agent2", output="x" * 80000))

	def test_root_and_read_only_agents_are_exempt(self):
		"""The main session and configured read-only agent types stay quiet."""
		self.assertEqual(self.post(agent=None, output="x" * 100000), "")
		self.assertEqual(self.post(output="x" * 100000, agent_type="Explore"), "")
		self.assertFalse((self.state / "agent-draft.json").exists())

	def test_transcript_identity_preserves_large_output_nudge(self):
		"""The agent transcript identifies the reader, and both applicable nudges are delivered."""
		self.master.CONFIG["large_output_guard"] = True
		path = str(self.state / "subagents" / "agent-worker.jsonl")
		context = self.post(agent=None, transcript_path=path, output="x" * 80000)
		self.assertIn("SAVE AN EARLY DRAFT", context)
		self.assertIn("LARGE OUTPUT", context)


class BackgroundNotices(unittest.TestCase):
	"""Drive one task-loop round through the plugin command."""

	def test_housekeeping_is_logged_and_decisions_are_posted(self):
		"""A sweep, maintenance warnings and a routine diagnostic leave the inbox for a task decision."""
		plugin = load("notice_test_task_progress", ROOT / "examples/plugins/task_progress.py")
		owner = {"lstart": "start", "fence_token": 1, "provider": "claude"}
		sweep = "work sweep: removed 2 folder(s), 1 MB"
		upkeep = "maintenance: WARNING: low disk space"
		diagnostic = plugin.WARNING_PREFIX + "quota check failed"
		action = "task loop: T7: all agents done -> close it"
		modules = {"work_sweep": SimpleNamespace(loop_step=lambda: sweep),
		           "maintenance": SimpleNamespace(loop_step=lambda: upkeep, master_model_step=lambda *args, **kwargs: None)}
		with tempfile.TemporaryDirectory() as temp:
			root = Path(temp)
			api = Mock(project_dir=temp, state_dir=temp, state_path=lambda name: str(root / name))
			plugin.register(api)
			cmd = next(args[1] for args, _ in api.command.call_args_list if args[0] == "task-loop")
			inbox = root / "master-inbox.jsonl"
			master = SimpleNamespace(CONFIG={}, read_lock=lambda: owner, owner_state=Mock(side_effect=["alive", "dead"]),
			                         lease=lambda *args, **kwargs: contextlib.nullcontext(), proc_start_time=lambda pid: "start",
			                         _submod=modules.__getitem__, INBOX=str(inbox), GUARD=str(root / "guard"),
			                         lock_ex=lambda file: None, current_fence_token=lambda: 1)
			due = "batch 1 started: run `master.py batch run 1`"
			(root / "batches.json").write_text("{}", encoding="utf-8")	# something is on a batch list
			upkeep_package = SimpleNamespace(batch=SimpleNamespace(loop_lines=lambda: [due]))
			with patch.dict(sys.modules, {"__main__": master, "smk.upkeep": upkeep_package}), patch.object(plugin, "_loop_snapshot", return_value=(None, [diagnostic, action])), \
			     patch.object(plugin.time, "sleep"):
				self.assertEqual(cmd(["run"]), 0)
			self.assertEqual([json.loads(line)["text"] for line in inbox.read_text(encoding="utf-8").splitlines()], [action, due])
			self.assertEqual([args[0] for args, _ in api.log.call_args_list], [diagnostic, "task loop: " + sweep, "task loop: " + upkeep])


if __name__ == "__main__":
	unittest.main()
