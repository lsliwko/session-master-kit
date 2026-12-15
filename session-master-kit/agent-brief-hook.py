#!/usr/bin/env python3
"""PreToolUse hook for Claude Code's Agent tool (session-master kit v2).

Blocks starting a sub-agent whose brief (prompt) does not mention the project's hard-rules file (the text of `hard_rules_file`).
Config (optional) in session-master-kit/session-master-config.json (or the older .claude/session-master-config.json):
  "hard_rules_file": "docs/hard-rules.md"                 (text that must appear in every brief)
  "brief_hook_exempt_types": ["web-fetch", "claude-code-guide", "statusline-setup", "Explore"]   (read-only agent types)
  "messages": {"brief_hook_blocked": "..."}                (10.0.0: own block text; {rules} = hard_rules_file, {template} = brief template)
Fails open on bad input. Exit 2 = blocked (stderr goes back to the model).
"""
import importlib.util, json, os, sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
_prev_bc = sys.dont_write_bytecode
sys.dont_write_bytecode = True
_pspec = importlib.util.spec_from_file_location("session_master_providers", os.path.join(KIT_DIR, "providers", "__init__.py"))
P = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(P)
sys.dont_write_bytecode = _prev_bc

# Installed in <project>/session-master-kit/ -> the project is the folder above it
PROJECT = P.project_dir(KIT_DIR)
CONFIG = P.load_config(PROJECT, KIT_DIR)
_TOOLING = CONFIG.get("tooling") if isinstance(CONFIG.get("tooling"), dict) else {}
RULES = str(CONFIG.get("hard_rules_file") or "docs/hard-rules.md")
_exempt = CONFIG.get("brief_hook_exempt_types", P.DEFAULT_EXEMPT_AGENT_TYPES)
EXEMPT = set(_exempt) if isinstance(_exempt, (list, tuple, set)) else set(P.DEFAULT_EXEMPT_AGENT_TYPES)
TEMPLATE = _TOOLING.get("template") or "session-master-kit/templates/brief-template.md"
STATUS_DIR = str(_TOOLING.get("status_dir") or "docs/agent-status").strip("/\\") + "/"	# where agents' status files live (same setting as master.py)
BLOCKED = ('Blocked: every agent brief must start with "Read {rules} first (whole) and write `Hard rules read: {rules}` at the top of '
           'your status file." (template: {template}). Add it and start the agent again.')

def task_name_hint(inp):
	"""Non-blocking hint when the Agent description lacks T<n> of the tasks the brief's registered agent serves (never raises)."""
	try:
		import re
		m = re.search(r"([\w.\-]+)\.md", (inp.get("prompt") or "").split(STATUS_DIR, 1)[1])
		job = m.group(1)
		state = P.state_dir(PROJECT, CONFIG)	# same state folder as master.py
		with open(os.path.join(state, "procs.json"), encoding="utf-8") as f:
			tasks = []
			for e in json.load(f):
				if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id")) and e.get("tasks"):
					tasks = list(e["tasks"])
		desc = inp.get("description") or ""
		miss = [n for n in tasks if not re.search(r"(?<![0-9])[Tt]%d(?![0-9])" % n, desc)]
		if miss:
			return "Name the sub-agent after its tasks: set the Agent description to e.g. \"%s plus a short summary\" (missing %s)." % (
				" ".join("T%d" % n for n in tasks), " ".join("T%d" % n for n in miss))
	except Exception:
		pass
	return ""


try:
	sys.stdin.reconfigure(encoding="utf-8")
except Exception:
	pass
try:
	raw = json.load(sys.stdin)
except Exception:
	sys.exit(0)
proto, data = P.normalize_hook_payload(raw)
if data.get("tool_name") != "Agent":
	sys.exit(P.emit_pre_tool_result(proto))
inp = data.get("tool_input") or {}
if not isinstance(inp.get("prompt"), str):
	inp = dict(inp, prompt=str(inp.get("prompt") or ""))
if str(inp.get("subagent_type")) in EXEMPT:
	sys.exit(P.emit_pre_tool_result(proto))
if RULES in str(inp.get("prompt") or ""):
	# model check: coding briefs should run on the mid tier unless the brief records a reason (MODEL: X (reason: ...))
	model = str(inp.get("model") or "").strip()
	prov = P.env_provider_hint() or P.DEFAULT_PROVIDER
	try:
		tiers = P.model_tiers(CONFIG, {})
		tier = P.premium_tier(model, prov, tiers) if model and prov in tiers else None
	except Exception:
		tier = None
	if tier and "(reason:" not in (inp.get("prompt") or ""):
		mid = (P.model_tiers(CONFIG, {}).get(prov) or {}).get("mid", "mid")
		sys.exit(P.emit_pre_tool_result(proto, denied_reason=(
			'Blocked: Agent model "%s" is the %s tier. Coding sub-agents use the mid tier (model "%s") unless the brief records a '
			'justification (`master.py brief JOB --model %s --model-reason TEXT --task N`, MODEL line "(reason: ...)").' % (model, tier, mid, tier))))
	hints = []
	model_hints = P.protocol_has(proto, "agent_model_hints")	# the host's Agent tool takes a model; replies in the default format
	if not model and model_hints:
		hints.append("No Agent `model` set: the sub-agent inherits the master's (top) model. Set model to the brief's MODEL line (mid tier) for coding tasks.")
	nh = task_name_hint(inp)
	if nh and model_hints:
		hints.append(nh)
	if hints:
		sys.exit(P.emit_pre_tool_context(proto, " ".join(hints)))
	sys.exit(P.emit_pre_tool_result(proto))
text = BLOCKED.format(rules=RULES, template=TEMPLATE)
try:
	text = (CONFIG.get("messages") or {}).get("brief_hook_blocked", BLOCKED).format(rules=RULES, template=TEMPLATE)
except Exception:
	pass
sys.exit(P.emit_pre_tool_result(proto, denied_reason=text))
