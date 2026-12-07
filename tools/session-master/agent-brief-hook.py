#!/usr/bin/env python3
"""PreToolUse hook for Claude Code's Agent tool (session-master kit v2).

Blocks starting a sub-agent whose brief (prompt) does not tell it to read the project's hard-rules file first.
Config (optional) in <project>/.claude/session-master.json:
  "hard_rules_file": "docs/hard-rules.md"                 (text that must appear in every brief)
  "brief_hook_exempt_types": ["web-fetch", "claude-code-guide", "statusline-setup", "Explore"]   (read-only agent types)
Fails open on bad input. Exit 2 = blocked (stderr goes back to the model).
"""
import json, os, sys

PROJECT = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
CONFIG = {}
try:
	with open(os.path.join(PROJECT, ".claude", "session-master.json"), encoding="utf-8") as f:
		CONFIG = json.load(f)
except Exception:
	pass
RULES = CONFIG.get("hard_rules_file", "docs/hard-rules.md")
EXEMPT = set(CONFIG.get("brief_hook_exempt_types", ["web-fetch", "claude-code-guide", "statusline-setup", "Explore"]))

try:
	sys.stdin.reconfigure(encoding="utf-8")
except Exception:
	pass
try:
	data = json.load(sys.stdin)
except Exception:
	sys.exit(0)
if data.get("tool_name") != "Agent":
	sys.exit(0)
inp = data.get("tool_input") or {}
if inp.get("subagent_type") in EXEMPT:
	sys.exit(0)
if RULES in (inp.get("prompt") or ""):
	sys.exit(0)
sys.stderr.write('Blocked: every agent brief must start with "Read %s first (whole) and write `Hard rules read: %s` at the top of '
	'your status file." (template: templates/brief-template.md). Add it and start the agent again.\n' % (RULES, RULES))
sys.exit(2)
