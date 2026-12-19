"""Code of agent-brief-hook.py: the script is a thin entry point that loads this module."""
import json, os, re, sys


KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
_KL = sys.modules["smk_kit_loader"]
P = _KL.providers(KIT_DIR)

# Installed in <project>/session-master-kit/ -> the project is the folder above it
from smk import project as _project  # noqa: E402
from smk.session import tier_notice
_REC = _project.build(KIT_DIR)
PROJECT, CONFIG = _REC.path, _REC.config
_TOOLING = CONFIG.get("tooling") if isinstance(CONFIG.get("tooling"), dict) else {}
RULES = str(CONFIG.get("hard_rules_file") or "docs/hard-rules.md")
_exempt = CONFIG.get("brief_hook_exempt_types", P.DEFAULT_EXEMPT_AGENT_TYPES)
EXEMPT = set(_exempt) if isinstance(_exempt, (list, tuple, set)) else set(P.DEFAULT_EXEMPT_AGENT_TYPES)
TEMPLATE = _TOOLING.get("template") or "session-master-kit/templates/brief-template.md"
STATUS_DIR = str(_TOOLING.get("status_dir") or "docs/agent-status").strip("/\\") + "/"	# where agents' status files live (same setting as master.py)
BLOCKED = ('Blocked: every agent brief must start with "Read {rules} first (whole) and write `Hard rules read: {rules}` at the top of '
           'your status file." (template: {template}; or the `master.py rules --kind K` line of `brief --kind`). Add it and start the agent again.')

def names_rules(prompt):
	"""True when PROMPT names the hard-rules file or the command that prints the rules for a kind of job (--list only names them)."""
	return RULES in prompt or bool(re.search(r"""master\.py["']?\s+rules\s+--kind\s+\w(?![^\n`]*--list)""", prompt))


def needs_stop_after(prompt):
	"""Code, test and full-rules briefs must name a concrete stopping point by default."""
	brief_hook = CONFIG.get("brief_hook")
	if isinstance(brief_hook, dict) and brief_hook.get("require_stop_after") is False:
		return False
	kinds = re.search(r"""master\.py["']?\s+rules\s+--kind\s+([\w,-]+)""", prompt)
	if not kinds:
		kinds = re.search(r"(?im)^[ \t]*KIND:[ \t]*([\w,-]+)", prompt)
	return not kinds or bool({"code", "test", "hard"} & set(kinds[1].lower().split(",")))


def task_name_hint(inp):
	"""Non-blocking hint when the Agent description lacks T<n> of the tasks the brief's registered agent serves (never raises)."""
	try:
		import re
		m = re.search(r"([\w.\-]+)\.md", (inp.get("prompt") or "").split(STATUS_DIR, 1)[1])
		job = m.group(1)
		state = _REC.state	# same state folder as master.py
		with open(os.path.join(state, "procs.json"), encoding="utf-8") as f:
			tasks = []
			for e in json.load(f):
				if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id")) and e.get("tasks"):
					tasks = list(e["tasks"])
		desc = inp.get("description") or ""
		if not tasks:	# the registry links the agent from the job name or the description; otherwise it stays unassigned
			if re.match(r"t\d+-", job.lower()) or re.search(r"(?<![0-9A-Za-z])[Tt]\d+(?![0-9])", desc):
				return ""
			return "This agent is linked to no task (listed as unassigned): name the job t<N>-..., put T<N> in the Agent description, or use `master.py brief JOB --task N`."
		miss = [n for n in tasks if not re.search(r"(?<![0-9])[Tt]%d(?![0-9])" % n, desc)]
		if miss:
			return "Name the sub-agent after its tasks: set the Agent description to e.g. \"%s plus a short summary\" (missing %s)." % (
				" ".join("T%d" % n for n in tasks), " ".join("T%d" % n for n in miss))
	except Exception:
		pass
	return ""


def task_provider_block(inp, prov):
	"""Denial text when a task of the brief's registered agent is bound to another provider than PROV or is BLOCKED, else "" (never raises)."""
	try:
		import re, subprocess
		job = re.search(r"([\w.\-]+)\.md", (inp.get("prompt") or "").split(STATUS_DIR, 1)[1]).group(1)
		with open(os.path.join(_REC.state, "procs.json"), encoding="utf-8") as f:
			tasks = [n for e in json.load(f) if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id")) for n in e.get("tasks") or []]
		if not tasks:
			return ""
		r = subprocess.run([sys.executable, "-I", os.path.join(KIT_DIR, "master.py"), "t-provider-check", "--provider", prov,
		                    ",".join(str(n) for n in dict.fromkeys(tasks))], cwd=PROJECT, capture_output=True, timeout=20, **P.PC.text_kwargs())
		text = (r.stderr or r.stdout or "").strip()
		if r.returncode and ("only be run by provider" in text or "is BLOCKED" in text):
			return "Blocked: " + text
	except Exception:
		pass
	return ""


def main():
	"""Run the hook on the payload on stdin; return the provider decision code."""
	try:
		sys.stdin.reconfigure(encoding="utf-8")
	except Exception:
		pass
	try:
		raw = json.load(sys.stdin)
	except Exception:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	if data.get("tool_name") != "Agent":
		return P.emit_pre_tool_result(proto)
	inp = data.get("tool_input") or {}
	if not isinstance(inp.get("prompt"), str):
		inp = dict(inp, prompt=str(inp.get("prompt") or ""))
	if str(inp.get("subagent_type")) in EXEMPT:
		return P.emit_pre_tool_result(proto)
	if names_rules(str(inp.get("prompt") or "")):
		prompt = inp["prompt"]
		if needs_stop_after(prompt) and not re.search(r"(?m)^[ \t]*STOP AFTER:[ \t]*\S[^\r\n]*", prompt):
			return P.emit_pre_tool_result(proto, denied_reason=(
				"Blocked: code and full-rules agent briefs require a STOP AFTER: line naming the final checks and report."))
		# model check: coding briefs should run on the mid tier unless the brief records a reason (MODEL: X (reason: ...))
		model = str(inp.get("model") or "").strip()
		prov = P.env_provider_hint() or P.DEFAULT_PROVIDER
		try:
			tiers = P.model_tiers(CONFIG, P.saved_settings(_REC.state, CONFIG))
			tier = P.premium_tier(model, prov, tiers) if model and prov in tiers else None
		except Exception:
			tier = None
		if tier and "(reason:" not in (inp.get("prompt") or ""):
			mid = tiers[prov]["mid"]
			return P.emit_pre_tool_result(proto, denied_reason=(
				'Blocked: Agent model "%s" is the %s tier. Coding sub-agents use the mid tier (model "%s") unless the brief records a '
				'justification (`master.py brief JOB --model %s --model-reason TEXT --task N`, MODEL line "(reason: ...)").' % (model, tier, mid, tier)))
		blocked = task_provider_block(inp, prov)
		if blocked:
			return P.emit_pre_tool_result(proto, denied_reason=blocked)
		hints = []
		model_hints = P.protocol_has(proto, "agent_model_hints")	# the host's Agent tool takes a model; replies in the default format
		if not model and model_hints:
			hints.append("No Agent `model` set: the sub-agent inherits the master's (top) model. Set model to the brief's MODEL line (mid tier) for coding tasks.")
		nh = task_name_hint(inp)
		if nh and model_hints:
			hints.append(nh)
		if hints:
			return P.emit_pre_tool_context(proto, "\n".join([tier_notice.NOTICE, " ".join(hints)]))
		if model_hints or proto == "codex":
			return P.emit_context_injection(proto, "PreToolUse", tier_notice.NOTICE)
		return P.emit_pre_tool_result(proto)
	text = BLOCKED.format(rules=RULES, template=TEMPLATE)
	try:
		text = (CONFIG.get("messages") or {}).get("brief_hook_blocked", BLOCKED).format(rules=RULES, template=TEMPLATE)
	except Exception:
		pass
	return P.emit_pre_tool_result(proto, denied_reason=text)
