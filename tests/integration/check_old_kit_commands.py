"""Compare this kit with the released flat kit on about 60 commands and every hook event: exit code, output and the files of the state
folder, byte for byte after times, process ids and temporary names are replaced.

    SMK_OLD_KIT=<checkout root or kit folder of an older kit> python3 -I tests/integration/check_old_kit_commands.py [LAYOUT ...]

The older kit comes from SMK_OLD_KIT; without it the check prints SKIP. The machinery
(layouts, normalisation, state folder trees) is that of check_project_layouts.py; only the list of steps differs. A step list entry is
(script, arguments, payload): payload is the JSON document on standard input, or None for an empty one.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
	sys.path.insert(0, HERE)
import check_project_layouts as L  # noqa: E402
from itlib import wrap as _wrap  # noqa: E402

SID = "s-cmp"
import re  # noqa: E402
EXTRA_NORM = ([	# values that differ from run to run: random run ids, hashes of files that carry times, the load warning of a busy machine
	(re.compile(r"\b[0-9a-f]{24}\b"), "<run-id>"), (re.compile(r"\b[0-9a-f]{64}\b"), "<sha256>"),
	(re.compile(r"\b[0-9a-f]{32}\b"), "<id32>"), (re.compile(r"\bopen \d+(?:\.\d+)? ?[smhd]\b"), "open <age>"),
	(re.compile(r"\bport \d+\b"), "port <n>"), (re.compile(r"\b127\.0\.0\.1:\d+"), "127.0.0.1:<n>"),
	(re.compile(r"\"generation\": \"[0-9a-f]{16}\""), "\"generation\": \"<id16>\""),
	(re.compile(r"(?m)^python3 -I session-master-kit/master\.py optimize .*\n"), ""),	# `optimize` was added after 11.9.0: an extra command in the help
	(re.compile(r"\[--approval \[--all-pictures\]\]"), "[--approval]"),
	(re.compile(r"q-review N approve \[A\|B\|C\]"), "q-review N approve A|B|C"),
	# Compare the shared syntax while retaining every command and event from the older kit.
	(re.compile(r" \[--task N\] \[--kind K\] \[--limit MINUTES\]\n +\[--work-dir DIR\].*\n +python3 -I session-master-kit/master\.py agent-run --follow-up .*"), ""),
	(re.compile(r" \[--newlines\]"), ""),
	(re.compile(r'9\.9\.0: label (?:EVERY text option "\(a\) \.\.\. \(b\) \.\.\."|each option \(a\), \(b\), … on its own line\. --newlines expands \\n in the question);'), "9.9.0: label options;"),
	(re.compile(r"(?m)^python3 -I session-master-kit/master\.py report --baseline .*\n +# Compare usage and context .*\n"), ""),
	(re.compile(r"(?m)^python3 -I session-master-kit/master\.py command-audit .*\n"), ""),
	(re.compile(r" \[--audit \| --disposable \| --dedupe\]"), ""),
	(re.compile(r"(?m)post_compact, loop_tick$"), "post_compact"),
	(re.compile(r"WARNING: 1-minute load[^\n]*\n?"), ""),	# only on a busy machine, and only in the run that started then
])


def event(name, **fields):
	"""A hook payload of the event NAME with the common fields and FIELDS."""
	data = {"session_id": SID, "hook_event_name": name, "cwd": "."}
	data.update(fields)
	return data


def tool(name, tool_input, event_name="PreToolUse", **extra):
	"""A tool-call payload."""
	return event(event_name, tool_name=name, tool_input=tool_input, **extra)


COMMANDS = [
	["version"], ["help"], ["help", "claim"], ["help", "t-add"], ["no-such-command"], ["plugin-api"], ["plugins"], ["projects"],
	["who"], ["status"], ["am-i"], ["fence"], ["claim", "harness"], ["who"], ["status"], ["am-i"], ["fence"],
	["t-add", "--title", "T one", "first task"], ["t-add", "--title", "T two", "--category", "code", "second task"], ["t-add"],
	["t-list"], ["t-list", "--all"], ["t-list", "--flat"], ["t-show", "1"], ["t-status", "1", "doing: step"], ["t-pause", "2", "later"],
	["t-resume", "2"], ["t-block", "2", "--on", "T1"],
	["t-tokens", "1", "1000", "--seconds", "60", "--model", "m", "--kind", "code"], ["t-done", "1", "finished"], ["t-history", "1"], ["t-trace", "1", "--json"],
	["q-add", "--title", "Q one", "--default", "a", "first question"], ["q-add", "--title", "Q two", "second question"], ["q-list"], ["q-show", "1"],
	["q-asked", "1"], ["q-answer", "1", "yes"], ["q-handled", "1", "done"], ["q-list", "--all"], ["q-reopen", "1", "more?"], ["q-reply", "2", "an answer to it"],
	["post", "--from", "w", "report text"], ["inbox"], ["ack", "1"], ["inbox"], ["ack"],
	["proc-add", "--from", "w", "999999", "dead job"], ["agent-add", "--from", "w", "a1-job", "do a thing", "--status", "docs/agent-status/a1-job.md", "--task", "2"],
	["procs"], ["procs", "--all"], ["status-all"], ["status-all", "--full"], ["agent-done", "a1-job", "--tokens", "100", "--model", "m", "--kind", "code", "--seconds", "5"],
	["close-status", "--list"], ["keep-list"], ["lock-files", "a1-job", "docs/x.md"], ["file-locks"], ["unlock-files", "a1-job"],
	["start-load"], ["caffeine", "status"], ["models"], ["tokens", "--days", "7"], ["report", "--days", "7"], ["ledger-stats"],
	["stats", "show"], ["compact-ready", "--json"], ["context-tune", "--json", "--dry-run"], ["copies"], ["rules", "--list"], ["push-check"],
	["index-use", "--json"], ["brief", "a2-job", "--task", "2"], ["brief-check", "a2-job"], ["archive-state", "--dry-run"], ["after-demo-list"],
	["t-list"], ["q-list"], ["status"],
]

HOOKS = [
	("master", ["hook"], tool("Bash", {"command": "ls docs"})), ("master", ["hook"], tool("Bash", {"command": "git commit -m x"})),
	("master", ["hook"], tool("Write", {"file_path": "docs/handover.md", "content": "x"})), ("master", ["hook"], tool("Write", {"file_path": "docs/a.md", "content": "x"})),
	("master", ["hook"], tool("Edit", {"file_path": "docs/a.md", "old_string": "a", "new_string": "b"})), ("master", ["hook"], tool("Read", {"file_path": "docs/a.md"})),
	("master", ["hook"], tool("Agent", {"description": "d", "prompt": "do a thing", "subagent_type": "general-purpose"})),
	("master", ["hook"], tool("apply_patch", {"command": "*** Begin Patch\n*** Update File: docs/a.md\n+x\n*** End Patch"})), ("master", ["hook"], "not an object"), ("master", ["hook"], None),
	("master", ["prompt-hook"], event("UserPromptSubmit", prompt="hello")), ("master", ["prompt-hook"], event("UserPromptSubmit", prompt="")), ("master", ["prompt-hook"], None),
	("master", ["post-hook"], tool("Read", {"file_path": "docs/a.md"}, "PostToolUse", tool_response={"content": "x"})),
	("master", ["post-hook"], tool("Write", {"file_path": "docs/a.md", "content": "x\ny\n"}, "PostToolUse", tool_response={"ok": True})),
	("master", ["post-hook"], tool("Bash", {"command": "ls"}, "PostToolUse", tool_response={"stdout": "x" * 30000})),
	("master", ["post-hook"], tool("Agent", {"description": "d", "prompt": "p"}, "PostToolUse", tool_response={"agent_id": "agent-x"})), ("master", ["post-hook"], None),
	("master", ["agent-hook"], tool("Agent", {"description": "d", "prompt": "do a thing", "subagent_type": "general-purpose"}, "PostToolUse", tool_response={"agent_id": "agent-y"})),
	("master", ["agent-hook"], None),
	("master", ["stop-hook"], event("Stop", last_assistant_message="Which one do you want?")), ("master", ["stop-hook"], event("Stop", last_assistant_message="Done.")),
	("master", ["stop-hook"], event("Stop", stop_hook_active=True)), ("master", ["stop-hook"], None),
	("master", ["session-hook"], event("SessionStart", source="startup")), ("master", ["session-hook"], event("SessionStart", source="resume")),
	("master", ["session-hook"], event("SessionStart", source="compact")), ("master", ["session-hook"], event("SessionStart", source="clear")), ("master", ["session-hook"], None),
	("master", ["event-hook"], event("PreCompact", trigger="auto")), ("master", ["event-hook"], event("SessionEnd", reason="exit")),
	("master", ["event-hook"], event("SubagentStop")), ("master", ["event-hook"], event("Notification", message="m")), ("master", ["event-hook"], None),
	("write-gate-hook", [], tool("Write", {"file_path": "docs/handover.md", "content": "x"})), ("write-gate-hook", [], tool("Write", {"file_path": "docs/a.md", "content": "x"})),
	("agent-brief-hook", [], tool("Agent", {"description": "d", "prompt": "do a thing", "subagent_type": "general-purpose"})), ("context-cap-hook", [], tool("Agent", {"prompt": "p"})),
	("main-context-hook", [], event("UserPromptSubmit", prompt="hello")), ("reread-guard-hook", [], tool("Read", {"file_path": "docs/a.md"}, "PostToolUse", tool_response={"content": "x"})),
	("statusline", [], {"session_id": SID, "model": {"display_name": "X"}, "rate_limits": {"five_hour": {"used_percentage": 10}}}),
]

STEPS = [("master", c, None) for c in COMMANDS] + HOOKS + [("master", ["t-list"], None), ("master", ["status"], None), ("master", ["inbox"], None)]
KINDS = ["default", "configured"]


def _compare(old, kinds, say=print):
	"""Run L.compare with this module's steps and extra normalisation (restored afterwards) and return the number of differences."""
	saved = L.STEPS, L._NORM, L.NEW_KIT
	L.STEPS, L._NORM = STEPS, saved[1] + EXTRA_NORM
	if os.environ.get("SMK_NEW_KIT"):	# compare another tree than this checkout's (used to show that faults are caught)
		L.NEW_KIT = L.kit_folder(os.environ["SMK_NEW_KIT"])
	try:
		return L.compare(L.kit_folder(old), kinds, say)
	finally:
		L.STEPS, L._NORM, L.NEW_KIT = saved


def _check():
	"""Both layouts: the older kit and this kit give equal exit codes, outputs and state folders on all STEPS."""
	lines = []
	total = _compare(L.older_kit(), KINDS, lines.append)
	assert not total, "\n".join(lines)
	return "%d layouts, %d commands and %d hook events each, output and state folders equal to the older kit" % (len(KINDS), len(COMMANDS), len(HOOKS))


_run = _wrap(_check)
_run.time_limit = 4500 if os.name == "nt" else 2000
CHECKS = [("old_kit_commands", _run)]


def main():
	"""Command line: SMK_OLD_KIT names the older kit; optional arguments name layouts. Returns the number of differences."""
	old = os.environ.get("SMK_OLD_KIT")
	if not old:
		print("SKIP check_old_kit_commands: SMK_OLD_KIT is not set")
		return 0
	total = _compare(old, sys.argv[1:] or KINDS)
	print("%s total differences: %d (%d commands, %d hook events)" % ("PASS" if not total else "FAIL", total, len(COMMANDS), len(HOOKS)))
	return total


if __name__ == "__main__":
	sys.exit(1 if main() else 0)
