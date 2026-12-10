#!/usr/bin/env python3
"""PreToolUse hook for Claude Code's Agent tool (session-master kit v2).

Blocks starting a sub-agent whose brief (prompt) does not tell it to read the project's hard-rules file first.
Config (optional) in session-master-kit/session-master.json (or the older .claude/session-master.json):
  "hard_rules_file": "docs/hard-rules.md"                 (text that must appear in every brief)
  "brief_hook_exempt_types": ["web-fetch", "claude-code-guide", "statusline-setup", "Explore"]   (read-only agent types)
  "messages": {"brief_hook_blocked": "..."}                (10.0.0: own block text; {rules} = hard_rules_file, {template} = brief template)
Fails open on bad input. Exit 2 = blocked (stderr goes back to the model).
"""
import json, os, sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
# 10.0.0: installed in <project>/session-master-kit/ -> the project is the folder above it
PROJECT = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
CONFIG = {}
for _p in (os.path.join(PROJECT, ".claude", "session-master.json"), os.path.join(KIT_DIR, "session-master.json")):
	try:
		with open(_p, encoding="utf-8") as f:
			CONFIG.update(json.load(f))
	except Exception:
		pass
RULES = CONFIG.get("hard_rules_file", "docs/hard-rules.md")
EXEMPT = set(CONFIG.get("brief_hook_exempt_types", ["web-fetch", "claude-code-guide", "statusline-setup", "Explore"]))
TEMPLATE = (CONFIG.get("tooling") or {}).get("template") or "session-master-kit/templates/brief-template.md"
BLOCKED = ('Blocked: every agent brief must start with "Read {rules} first (whole) and write `Hard rules read: {rules}` at the top of '
           'your status file." (template: {template}). Add it and start the agent again.')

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
text = BLOCKED.format(rules=RULES, template=TEMPLATE)
try:
	text = (CONFIG.get("messages") or {}).get("brief_hook_blocked", BLOCKED).format(rules=RULES, template=TEMPLATE)
except Exception:
	pass
sys.stderr.write(text + "\n")
sys.exit(2)
