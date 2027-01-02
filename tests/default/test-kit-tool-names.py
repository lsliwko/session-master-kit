"""A tool call gets the same answer whatever its host calls the tool and its fields: the Git policy with its one-use permit, and the checks of
a plugin. Every forbidden call stands next to an allowed one of the same shape. Nothing is run."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

PLUGIN = '''"""Refuse one script, new files directly in docs/ and one text; record what the hook hands over."""
import os
SEEN = []

def check(tool, tool_input, data):
	SEEN.append((tool, dict(tool_input)))
	path = str(tool_input.get("file_path") or "")
	if tool == "Bash" and "demo-x.sh" in tool_input["command"]:
		return "deny", "no demo"
	if tool == "Write" and os.path.basename(os.path.dirname(path)) == "docs" and not os.path.exists(path):
		return "deny", "no new file"
	if "forbidden" in str(tool_input.get("content") or "") + str(tool_input.get("new_string") or ""):
		return "deny", "no such text"

def register(api):
	api.hook_check(check)
'''


def event(name, **fields):
	"""A payload with an event name, a tool name and its arguments."""
	return dict(hook_event_name=name, **fields)


# how each host reports a shell command
SHELLS = {
	"claude": lambda c: event("PreToolUse", tool_name="Bash", tool_input={"command": c}),
	"gemini": lambda c: event("BeforeTool", tool_name="run_shell_command", tool_input={"command": c}),
	"antigravity": lambda c: {"conversationId": "c", "toolCall": {"name": "run_command", "args": {"CommandLine": c}}},
	"codex": lambda c: event("PreToolUse", turn_id="1", tool_name="Bash", tool_input={"command": c}),
	"codex shell": lambda c: event("PreToolUse", turn_id="1", tool_name="shell", tool_input={"command": ["bash", "-lc", c]}),
	"codex list": lambda c: event("PreToolUse", turn_id="1", tool_name="local_shell", tool_input={"command": c.split()}),
	"codex shell_command": lambda c: event("PreToolUse", turn_id="1", tool_name="shell_command", tool_input={"command": c}),
	"codex exec_command": lambda c: event("PreToolUse", turn_id="1", tool_name="exec_command", tool_input={"cmd": c}),
	"codex without a turn": lambda c: event("PreToolUse", tool_name="exec_command", tool_input={"cmd": c}),
	"copilot": lambda c: {"toolName": "bash", "toolArgs": json.dumps({"command": c})},
	"copilot windows": lambda c: {"toolName": "powershell", "toolArgs": json.dumps({"command": c})},
	"cursor": lambda c: event("beforeShellExecution", command=c),
	"cursor terminal": lambda c: event("preToolUse", cursor_version="1", tool_name="run_terminal_cmd", tool_input={"command": c}),
	"cline": lambda c: event("PreToolUse", tool_name="execute_command", tool_input={"command": c}),
	"kiro": lambda c: event("preToolUse", tool_name="execute_bash", tool_input={"command": c}),
	"opencode": lambda c: event("PreToolUse", tool_name="bash", tool_input={"command": c}),
	"windsurf": lambda c: {"agent_action_name": "pre_run_command", "tool_info": {"command_line": c}},
}

# how each host reports a new file with its text
WRITES = {
	"claude": lambda p, t: event("PreToolUse", tool_name="Write", tool_input={"file_path": p, "content": t}),
	"gemini": lambda p, t: event("BeforeTool", tool_name="write_file", tool_input={"file_path": p, "content": t}),
	"antigravity": lambda p, t: {"conversationId": "c", "toolCall": {"name": "write_file", "args": {"Path": p, "Content": t}}},
	"codex": lambda p, t: event("PreToolUse", turn_id="1", tool_name="apply_patch", tool_input={"command": "*** Begin Patch\n*** Add File: %s\n+%s\n*** End Patch" % (p, t)}),
	"codex second file": lambda p, t: event("PreToolUse", turn_id="1", tool_name="apply_patch", tool_input={
		"command": "*** Begin Patch\n*** Update File: AGENTS.md\n@@\n-a\n+b\n*** Add File: %s\n+%s\n*** End Patch" % (p, t)}),
	"copilot": lambda p, t: {"toolName": "create", "toolArgs": {"path": p, "file_text": t}},
	"cline": lambda p, t: event("PreToolUse", tool_name="write_to_file", tool_input={"path": p, "content": t}),
	"kiro": lambda p, t: event("preToolUse", tool_name="fs_write", tool_input={"command": "create", "path": p, "file_text": t}),
	"opencode": lambda p, t: event("PreToolUse", tool_name="write", tool_input={"filePath": p, "content": t}),
}

# how each host reports a changed text in a file
EDITS = {
	"claude": lambda p, old, new: event("PreToolUse", tool_name="Edit", tool_input={"file_path": p, "old_string": old, "new_string": new}),
	"gemini": lambda p, old, new: event("BeforeTool", tool_name="replace", tool_input={"file_path": p, "old_string": old, "new_string": new}),
	"codex": lambda p, old, new: event("PreToolUse", turn_id="1", tool_name="apply_patch", tool_input={
		"command": "*** Begin Patch\n*** Update File: %s\n@@\n x\n-%s\n+%s\n*** End Patch" % (p, old, new)}),
	"copilot": lambda p, old, new: {"toolName": "edit", "toolArgs": {"path": p, "old_str": old, "new_str": new}},
	"opencode": lambda p, old, new: event("PreToolUse", tool_name="edit", tool_input={"filePath": p, "oldString": old, "newString": new}),
}


class ToolNames(unittest.TestCase):
	"""A home with the Git policy on, a plugin with a check and a claimed master."""

	@classmethod
	def setUpClass(cls):
		"""Load a kit with the plugin."""
		project = tkit.temp_project()
		cls.home = Path(project.proj).resolve()
		for name in ("docs/index.md", "AGENTS.md"):
			tkit.write(str(cls.home / name), "x\na\n")
		kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
		tkit.write(str(kit / "plugins" / "names_check.py"), PLUGIN)
		(kit / "session-master-config.json").write_text('{"git": "deny"}', encoding="utf-8")
		env = {k: v for k, v in project.env.items() if k != "MASTER_NO_PLUGINS"}
		stack = mock.patch.dict(os.environ, env, clear=True)
		stack.start()
		cls.addClassCleanup(stack.stop)
		cls.m = tkit.load_path("tool_names_master", kit / "master.py")
		cls.hook = sys.modules[cls.m._hook_builtin_reason.__module__]
		cls.permit = staticmethod(next(c.handler for c in cls.m.COMMANDS if c.name == "git-gate"))

	def setUp(self):
		"""Give each test its own state folder and the master claim."""
		self.stack = contextlib.ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(mock.patch.object(self.m, "session_pid", return_value=123))
		self.stack.enter_context(mock.patch.object(self.m, "owner_state", return_value="alive"))
		self.stack.enter_context(mock.patch.object(self.m, "STATE", tkit.temp_dir("names-state-")))
		self.m.write_lock(dict(name="master", pid=123, fence_token=1))

	def answer(self, payload):
		"""The reason with which the hook refuses the host's PAYLOAD, None when it allows it."""
		seen = []
		payload = dict(payload, cwd=str(self.home))
		with mock.patch.object(self.hook.P, "emit_pre_tool_result", lambda proto, denied_reason=None, **_: seen.append(denied_reason) or 0), \
		     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
			self.hook.hook()
		self.assertEqual(len(seen), 1, payload)
		return seen[0]

	def each(self, shapes, *args):
		"""{host: the hook's answer} for the call with ARGS in every one of SHAPES."""
		return {host: self.answer(shape(*args)) for host, shape in shapes.items()}

	def refused(self, answers, text):
		"""Every host's call was refused with TEXT."""
		self.assertEqual([host for host, reason in answers.items() if text not in (reason or "")], [])

	def passed(self, answers):
		"""No host's call was refused."""
		self.assertEqual({host: reason for host, reason in answers.items() if reason}, {})

	def test_shell_checks_of_a_plugin(self):
		"""A plugin sees the shell command of every host."""
		self.refused(self.each(SHELLS, "bash demo-x.sh"), "no demo")
		for command in ("ls docs", "bash other.sh", "git status"):
			self.passed(self.each(SHELLS, command))

	def test_new_files_and_edits(self):
		"""A plugin tells a new file from a changed one, and sees the text, whatever the host's tool is called."""
		self.refused(self.each(WRITES, "docs/new.md", "text"), "no new file")
		self.refused(self.each(WRITES, "docs/sub/new.md", "forbidden"), "no such text")
		self.refused(self.each(EDITS, "docs/index.md", "a", "forbidden"), "no such text")
		self.passed(self.each(WRITES, "docs/sub/new.md", "text"))
		self.passed(self.each(EDITS, "docs/index.md", "a", "b"))
		self.passed(self.each(EDITS, "docs/index.md", "forbidden", "b"))

	def test_every_file_of_a_patch(self):
		"""A move creates its target and a deleted file is no new one."""
		def patch(text):
			return self.answer(event("PreToolUse", turn_id="1", tool_name="apply_patch", tool_input={"command": "*** Begin Patch\n%s\n*** End Patch" % text}))
		self.assertIn("no new file", patch("*** Update File: docs/index.md\n*** Move to: docs/moved.md\n@@\n-a\n+b") or "")
		self.assertIsNone(patch("*** Update File: docs/index.md\n*** Move to: docs/sub/moved.md\n@@\n-a\n+b"))
		self.assertIsNone(patch("*** Delete File: docs/index.md"))
		self.assertIsNone(patch("*** Update File: AGENTS.md\n@@\n-a\n+b"))

	def test_git_policy(self):
		"""The home policy holds for the shell of every host, and reads stay free."""
		for command in ("git commit -m x", "git push --force origin main", "git reset --hard"):
			self.refused(self.each(SHELLS, command), "git policy")
		for command in ("git status", "git log -1", "git diff --stat"):
			self.passed(self.each(SHELLS, command))

	def allowed(self, shape, command, scope="both"):
		"""True when a fresh permit lets COMMAND pass in the host's SHAPE. A refused call must leave the permit."""
		with contextlib.redirect_stdout(io.StringIO()):
			self.assertIsNone(self.permit("git-gate", ["open", "--for", scope]))
		passed = self.answer(shape(command)) is None
		self.assertEqual(os.path.exists(os.path.join(self.m.STATE, "git-gate.json")), not passed, command)
		return passed

	def test_a_permit_is_for_a_plain_commit_or_push(self):
		"""The one-use permit covers no call that rewrites, deletes or skips checks, in any host's shape."""
		for command in ("git push --force origin main", "git push -f", "git push --force-with-lease origin main", "git push origin +main", "git push origin :main",
		                "git push origin +HEAD:refs/heads/main", "git push --delete origin main", "git push -d origin main", "git push --mirror", "git push --all",
		                "git push --prune origin", "git push --no-verify", "git push origin main other", "git push --receive-pack=x origin", "git push -o x origin",
		                "git push ../other main", "git push https://example.com/x main", "git push ext::sh main", "git push origin refs/heads/*", "git push -qf",
		                "git commit --amend", "git commit --amend -m x", "git commit --no-verify -m x", "git commit -n -m x", "git commit -nm x", "git commit --fixup HEAD",
		                "git commit -C HEAD", "git commit -m", "git commit --am", "git reset HEAD"):
			self.assertFalse(self.allowed(SHELLS["claude"], command), command)
		why_not = sys.modules["smk.session.git_gate"].why_not
		for args in (["commit", "-m"], ["commit", "--file"]):	# no value after the option: an answer, not an exception
			self.assertEqual(why_not(args), sys.modules["smk.session.git_gate"].PLAIN, args)
		for host in ("gemini", "codex shell", "codex exec_command", "antigravity", "opencode"):
			for command in ("git push --force origin main", "git commit --amend"):
				self.assertFalse(self.allowed(SHELLS[host], command), (host, command))
			self.assertTrue(self.allowed(SHELLS[host], "git push origin main"), host)
		for command in ("git commit", "git commit -m x", "git commit -qm x", "git commit -am x", "git commit --message=x", "git commit -m '--amend' -- docs/index.md",
		                "git commit -q -F docs/index.md", "git push", "git push origin", "git push -q origin main", "git push -u origin topic/a",
		                "git push origin HEAD:refs/heads/main", "git -C . push origin v1.0"):
			self.assertTrue(self.allowed(SHELLS["claude"], command), command)

	def test_no_permit_beside_the_commit_command(self):
		"""With `"git": "commit"` the only way is master.py git-commit: no permit is given, and one that is there does not count."""
		with contextlib.redirect_stdout(io.StringIO()):
			self.assertIsNone(self.permit("git-gate", ["open", "--for", "both"]))
		with mock.patch.dict(self.m.CONFIG, {"git": "commit"}):
			for command in ("git commit -m example", "git push origin main", "git push --force origin main"):
				reasons = self.each(SHELLS, command)
				self.refused(reasons, "git policy")
				self.refused(reasons, "git-commit")
			with self.assertRaisesRegex(self.m.KitError, "git-commit"), contextlib.redirect_stdout(io.StringIO()):
				self.permit("git-gate", ["open"])
			for command in ("git status", "git log -1", "git show HEAD"):
				self.passed(self.each(SHELLS, command))
		self.assertIsNone(self.answer(SHELLS["claude"]("git commit -m example")))	# the permit was not spent


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
