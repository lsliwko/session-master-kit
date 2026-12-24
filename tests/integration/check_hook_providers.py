"""Compare this kit with an older kit on every hook script with the hook payloads of every provider and with broken input: exit code, stdout,
stderr and the files of the state folder, equal after times, process ids and temporary names are replaced.

    SMK_OLD_KIT=<checkout root or kit folder of an older kit> python3 -I tests/integration/check_hook_providers.py

The payloads are made up after the hook formats of Claude Code, Codex, Gemini CLI, Antigravity, Cursor, Copilot and Windsurf. Every payload goes to
every hook twice: before the state folder exists and after a master has claimed it. The machinery is that of check_old_kit_commands.py.
Without SMK_OLD_KIT the check prints SKIP."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
	sys.path.insert(0, HERE)
import check_old_kit_commands as C  # noqa: E402
import check_project_layouts as L  # noqa: E402
from itlib import wrap as _wrap  # noqa: E402


class Raw(str):
	"""A payload that is sent as it is, not as a JSON document."""


PATCH = "*** Begin Patch\n*** Update File: docs/a.md\n+x\n*** End Patch"
AGENT_PROMPT = "Read docs/hard-rules.md first (whole). do a thing"
PAYLOADS = [
	("claude-bash", C.tool("Bash", {"command": "ls docs"})), ("claude-write", C.tool("Write", {"file_path": "docs/a.md", "content": "x"})),
	("claude-agent", C.tool("Agent", {"description": "d", "prompt": AGENT_PROMPT, "subagent_type": "general-purpose"})),
	("claude-agent-bare", C.tool("Agent", {"prompt": "do a thing"})),
	("claude-read-post", C.tool("Read", {"file_path": "docs/a.md"}, "PostToolUse", tool_response={"content": "x\n" * 50})),
	("claude-prompt", C.event("UserPromptSubmit", prompt="hello", transcript_path="/nonexistent/t.jsonl")),
	("codex-patch", {"provider": "gpt", "turn_id": "t1", "session_id": "s-cmp", "hook_event_name": "PreToolUse", "tool_name": "apply_patch", "tool_input": {"command": PATCH}, "cwd": "."}),
	("codex-bash", {"codex_session_id": "c1", "session_id": "s-cmp", "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "git commit -m x"}}),
	("codex-spawn", {"turn_id": "t2", "session_id": "s-cmp", "hook_event_name": "PreToolUse", "tool_name": "spawn_agent", "tool_input": {"message": AGENT_PROMPT, "agent_type": "worker"}}),
	("codex-post", {"turn_id": "t3", "session_id": "s-cmp", "hook_event_name": "PostToolUse", "tool_name": "Read", "tool_input": {"file_path": "docs/a.md"}, "tool_response": "x"}),
	("gemini-shell", {"session_id": "s-cmp", "hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "tool_input": {"command": "ls docs"}}),
	("gemini-write", {"session_id": "s-cmp", "hook_event_name": "BeforeTool", "tool_name": "write_file", "tool_input": {"file_path": "docs/a.md", "content": "x"}}),
	("gemini-after", {"session_id": "s-cmp", "hook_event_name": "AfterTool", "tool_name": "read_file", "tool_input": {"file_path": "docs/a.md"}, "tool_response": {"output": "x"}}),
	("gemini-agent", {"session_id": "s-cmp", "hook_event_name": "BeforeAgent", "prompt": "hello"}),
	("antigravity-run", {"conversationId": "c9", "toolCall": {"name": "run_command", "args": {"CommandLine": "ls docs"}}, "workspacePaths": ["."]}),
	("antigravity-edit", {"conversationId": "c9", "toolCall": {"name": "edit_file", "args": {"Path": "docs/a.md"}}}),
	("antigravity-subagent", {"conversationId": "c9", "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "general", "Prompt": AGENT_PROMPT}}}),
	("cursor-shell", {"cursor_version": "1.2", "hook_event_name": "beforeShellExecution", "conversation_id": "k1", "command": "ls docs"}),
	("cursor-read", {"hook_event_name": "beforeReadFile", "conversation_id": "k1", "file_path": "docs/a.md"}),
	("cursor-prompt", {"hook_event_name": "beforeSubmitPrompt", "conversation_id": "k1", "prompt": "hi"}),
	("copilot-bash", {"timestamp": 1, "cwd": ".", "toolName": "bash", "toolArgs": "{\"command\": \"ls docs\"}"}),
	("copilot-edit", {"timestamp": 1, "cwd": ".", "toolName": "edit", "toolArgs": {"path": "docs/a.md"}}),
	("copilot-post", {"hook_event_name": "postToolUse", "sessionId": "p1", "toolName": "view", "toolArgs": {"path": "docs/a.md"}, "toolResult": {"text": "x"}}),
	("windsurf-run", {"agent_action_name": "pre_run_command", "trajectory_id": "w1", "tool_info": {"command_line": "ls docs", "cwd": "."}}),
	("windsurf-write", {"agent_action_name": "pre_write_code", "trajectory_id": "w1", "tool_info": {"file_path": "docs/a.md"}}),
	("empty", Raw("")), ("brace", Raw("{")), ("array", Raw("[]")), ("null", Raw("null")), ("number", Raw("42")), ("binary", Raw("ÿþ\x80\x01")),
	("null-tool-input", Raw('{"tool_name":"Edit","tool_input":null}')), ("int-fields", Raw('{"tool_name":7,"tool_input":{"file_path":5,"command":9},"session_id":3}')),
]
HOOKS = [("master", ["hook"]), ("master", ["prompt-hook"]), ("master", ["post-hook"]), ("master", ["agent-hook"]), ("master", ["stop-hook"]),
         ("master", ["event-hook"]), ("master", ["session-hook"]), ("write-gate-hook", []), ("agent-brief-hook", []), ("context-cap-hook", []),
         ("main-context-hook", []), ("reread-guard-hook", []), ("codex-patch-hook", []), ("statusline", [])]
STATUS = [("status-claude", {"session_id": "s-cmp", "model": {"display_name": "X"}, "rate_limits": {"five_hour": {"used_percentage": 12.5, "resets_at": 1900000000}, "seven_day": {"used_percentage": 3}}}),
          ("status-none", {"session_id": "s-cmp"}), ("status-bad", {"rate_limits": {"five_hour": {"used_percentage": "x"}}})]


def _round():
	"""Every hook with every payload."""
	return [(script, args, payload) for script, args in HOOKS for _name, payload in PAYLOADS + (STATUS if script == "statusline" else [])]


STEPS = _round() + [("master", ["claim", "harness"], None)] + _round() + [("master", ["status"], None)]
KINDS = ["default", "configured"]


def _compare(old, kinds, say=print):
	"""Run check_old_kit_commands' comparison with the steps of this file; return the number of differences."""
	saved = C.STEPS
	C.STEPS = STEPS
	try:
		return C._compare(old, kinds, say)
	finally:
		C.STEPS = saved


def _check(kinds=KINDS):
	"""Both layouts: the older kit and this kit answer every provider payload of every hook alike, and write the same state files."""
	lines = []
	total = _compare(C.L.older_kit(), kinds, lines.append)
	assert not total, "\n".join(lines)
	return "%d layouts, %d hook runs each (%d payloads, %d hooks), output and state folders equal to the older kit" % (len(KINDS), len(STEPS), len(PAYLOADS), len(HOOKS))


_run = _wrap(_check)
_run.shards = {kind: _wrap(lambda k=kind: _check([k])) for kind in KINDS}
_run.time_limit = 1800 if os.name == "nt" else 900	# two kits and two layouts, over 3,700 subprocesses
CHECKS = [("hook_providers", _run)]


def main():
	"""Command line: SMK_OLD_KIT names the older kit; optional arguments name layouts. Returns the number of differences."""
	old = os.environ.get("SMK_OLD_KIT")
	if not old:
		print("SKIP check_hook_providers: SMK_OLD_KIT is not set")
		return 0
	total = _compare(old, sys.argv[1:] or KINDS)
	print("%s total differences: %d (%d hook runs each)" % ("PASS" if not total else "FAIL", total, len(STEPS)))
	return total


if __name__ == "__main__":
	sys.exit(1 if main() else 0)
