"""Code of agent-brief-hook.py: the script is a thin entry point that loads this module."""
import json, os, re, sys


KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
_KL = sys.modules["smk_kit_loader"]
P = _KL.providers(KIT_DIR)

# Installed in <project>/session-master-kit/ -> the project is the folder above it
from smk import project as _project  # noqa: E402
from smk.base.errors import KitError
from smk.agents import prompt_order
from smk.project import names
from smk.providers.protocol import audit_ids
from smk.session import disk_guard
from smk.session import tier_notice
_REC = _project.build(KIT_DIR)
PROJECT, CONFIG = _REC.path, _REC.config
_TOOLING = CONFIG.get("tooling") if isinstance(CONFIG.get("tooling"), dict) else {}
RULES = str(CONFIG.get("hard_rules_file") or "docs/hard-rules.md")
_exempt = CONFIG.get("brief_hook_exempt_types", P.DEFAULT_EXEMPT_AGENT_TYPES)
EXEMPT = set(_exempt) if isinstance(_exempt, (list, tuple, set)) else set(P.DEFAULT_EXEMPT_AGENT_TYPES)
TEMPLATE = _TOOLING.get("template") or "session-master-kit/templates/brief-template.md"
BLOCKED = ('Blocked: every agent brief must start with "Read {rules} first (whole) and write `Hard rules read: {rules}` at the top of '
           'your status file." (template: {template}; or the `master.py rules --kind K` line of `brief --kind`). Add it and start the agent again.')

# Codex hands its hooks the message of spawn_agent encrypted: nothing in it can be checked
SEALED = re.compile(r"gAAAAA[\w=-]{60,}")


def _project_rules():
	"""The own hard-rules files of the registered projects (absolute paths); empty without a registry or when it cannot be read."""
	try:
		reg = _REC.registry
		return [reg.own_file(k, "hard_rules") for k in reg.rows if reg.own_file(k, "hard_rules")] if reg else []
	except Exception:
		return []


PROJECT_OPT = r"""--project(?:\s+|=)(?:"[^"\n]*"|'[^'\n]*'|[\w.-]+)\s+"""	# the value of --project, quoted or not


def _asks_rules_of(key, prompt):
	"""Whether PROMPT asks for the rules of project KEY, by its key, its name or an alias."""
	listed = names.of(CONFIG, PROJECT)
	for match in re.finditer(r"""master\.py["']?\s+rules\s+(""" + PROJECT_OPT + ")", prompt):
		value = re.sub(r"""^--project(\s+|=)|\s+$""", "", match[1]).strip("\"'")
		row = listed.find(value) if listed else None
		if value == key or row and row["key"] == key:
			return True
	return False


def names_rules(prompt):
	"""True when PROMPT names the hard-rules file (of the home or of a registered project) or the command that prints the rules for a
	kind of job (--list only names them)."""
	return (RULES in prompt or any(p in prompt for p in _project_rules())
	        or bool(re.search(r"""master\.py["']?\s+rules\s+(?:""" + PROJECT_OPT + r""")?--kind\s+\w(?![^\n`]*--list)""", prompt)))


def needs_stop_after(prompt):
	"""Code, test and full-rules briefs must name a concrete stopping point by default."""
	brief_hook = CONFIG.get("brief_hook")
	if isinstance(brief_hook, dict) and brief_hook.get("require_stop_after") is False:
		return False
	kinds = re.search(r"""master\.py["']?\s+rules\s+(?:""" + PROJECT_OPT + r""")?--kind\s+([\w,-]+)""", prompt)
	if not kinds:
		kinds = re.search(r"the hard rules for this job \(kinds: ([\w,-]+)\)", prompt)
	if not kinds:
		kinds = re.search(r"(?im)^[ \t]*KIND:[ \t]*([\w,-]+)", prompt)
	return not kinds or bool({"code", "test", "hard"} & set(kinds[1].lower().split(",")))


def _is_job(e, job):
	"""Whether registry row E is the agent of status-file name JOB: by agent name or id, by its status file, or by the name
	without the date that `brief` adds (t1-job-20261221 -> t1-job)."""
	names = (e.get("agent"), e.get("agent_id"))
	return e.get("kind") == "agent" and (job in names or re.sub(r"-\d{8}$", "", job) in names
	                                     or os.path.basename(str(e.get("status") or "")) == job + ".md")


def _status_files():
	"""The kit's module for the status files of all projects, with the setup that master.py does when this script runs on its own."""
	from smk.base import flat
	if flat.KL is None:
		flat.KL, flat.KIT = _KL, KIT_DIR
	from smk.agents import status_files
	return status_files


def _brief_status(prompt):
	"""Path of the status file that the brief PROMPT names, in the status folder of any project: the one directly after "Status file:", else the
	first one. Raises when it names none."""
	named, first = _status_files().status_res()
	text = prompt.replace(os.sep, "/")
	return (named.search(text) or first.search(text)).group(1)


def _brief_job(prompt):
	"""Job name of the status file that the brief PROMPT names. Raises when it names none."""
	return os.path.basename(_brief_status(prompt))[:-3]


def status_place_block(inp, cwd):
	"""Denial text when the agent would start in an added project and write its report where it cannot be registered, else "" (never raises)."""
	try:
		_status_files().native_status(_brief_status(inp.get("prompt") or ""), cwd)
	except KitError as ex:
		return "Blocked: %s." % ex
	except Exception:
		pass
	return ""


def task_name_hint(inp):
	"""Non-blocking hint when the Agent description lacks T<n> of the tasks the brief's registered agent serves (never raises)."""
	try:
		import re
		job = _brief_job(inp.get("prompt") or "")
		state = _REC.state	# same state folder as master.py
		with open(os.path.join(state, "procs.json"), encoding="utf-8") as f:
			tasks = []
			for e in json.load(f):
				if _is_job(e, job) and e.get("tasks"):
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


def _refusal_files(prompt):
	"""(hard-rules file, brief template) that the refusal names: those of the added project whose registered agent the brief PROMPT is for,
	else those of the home."""
	try:
		reg = _REC.registry
		job = _brief_job(prompt)
		with open(os.path.join(_REC.state, "procs.json"), encoding="utf-8") as f:
			key, = {e.get("project_id") for e in json.load(f) if _is_job(e, job)} & (set(reg.rows) - {"home"})
		return reg.own_file(key, "hard_rules") or RULES, reg.own_file(key, "brief_template") or os.path.join(KIT_DIR, "templates", "brief-template.md")
	except Exception:	# no registry, no job named or registered, a job of the home
		return RULES, TEMPLATE


def project_rules_block(inp):
	"""Denial text when the brief's registered agent belongs to a project with its own hard-rules file that the brief does not name,
	else "" (never raises)."""
	try:
		reg = _REC.registry
		if not reg:
			return ""
		prompt = inp.get("prompt") or ""
		job = _brief_job(prompt)
		with open(os.path.join(_REC.state, "procs.json"), encoding="utf-8") as f:
			keys = {e.get("project_id") for e in json.load(f) if _is_job(e, job)}
		for key in sorted(k for k in keys if k in reg.rows):
			own = reg.own_file(key, "hard_rules")
			if own and own not in prompt and not _asks_rules_of(key, prompt):
				return "Blocked: the agent works in project %s; its brief must name that project's hard rules (%s)." % (key, own)
	except Exception:
		pass
	return ""


def task_provider_block(inp, prov):
	"""Denial text when a task of the brief's registered agent is bound to another provider than PROV or is BLOCKED, else "" (never raises)."""
	try:
		import re, subprocess
		job = _brief_job(inp.get("prompt") or "")
		with open(os.path.join(_REC.state, "procs.json"), encoding="utf-8") as f:
			tasks = [n for e in json.load(f) if _is_job(e, job) for n in e.get("tasks") or []]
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


def _tier_notice(data):
	"""The model tier reminder, unless this session already got it (from this hook or the prompt hook) since its last compaction."""
	try:
		fresh, changed = tier_notice.deliver(_REC.state, audit_ids(data)[0], "tier", {"text": tier_notice.NOTICE})
	except Exception:
		return tier_notice.NOTICE
	return tier_notice.NOTICE if fresh or changed else None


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
	from smk.base import suspension
	if suspension.active():
		return P.emit_pre_tool_result(proto, denied_reason=suspension.ERROR)
	inp = data.get("tool_input") or {}
	if not isinstance(inp.get("prompt"), str):
		inp = dict(inp, prompt=str(inp.get("prompt") or ""))
	if full := disk_guard.agent_start(_REC, data.get("cwd") or os.getcwd()):
		return P.emit_pre_tool_result(proto, denied_reason=full)
	if str(inp.get("subagent_type")) in EXEMPT or SEALED.fullmatch(inp["prompt"]):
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
		try:
			job = _brief_job(prompt)
		except Exception:
			job = ""
		refusal, order_hint = prompt_order.check(prompt, job)
		undated = re.sub(r"-\d{8}$", "", job)	# a status file name with its date
		if undated != job and not refusal:
			refusal = prompt_order.check(prompt, undated)[0]
		blocked = refusal or project_rules_block(inp) or status_place_block(inp, data.get("cwd")) or task_provider_block(inp, prov)
		if blocked:
			return P.emit_pre_tool_result(proto, denied_reason=blocked)
		hints = [order_hint] if order_hint else []
		model_hints = P.protocol_has(proto, "agent_model_hints")	# the host's Agent tool takes a model; replies in the default format
		if not model and model_hints:
			hints.append("No Agent `model` set: the sub-agent inherits the master's (top) model. Set model to the brief's MODEL line (mid tier) for coding tasks.")
		nh = task_name_hint(inp)
		if nh and model_hints:
			hints.append(nh)
		notice = _tier_notice(data) if (hints or model_hints or proto == "codex") else None
		if hints:
			return P.emit_pre_tool_context(proto, "\n".join(x for x in (notice, " ".join(hints)) if x))
		if notice:
			return P.emit_context_injection(proto, "PreToolUse", notice)
		return P.emit_pre_tool_result(proto)
	rules, template = _refusal_files(str(inp.get("prompt") or ""))
	text = BLOCKED.format(rules=rules, template=template)
	try:
		text = (CONFIG.get("messages") or {}).get("brief_hook_blocked", BLOCKED).format(rules=rules, template=template)
	except Exception:
		pass
	return P.emit_pre_tool_result(proto, denied_reason=text)
