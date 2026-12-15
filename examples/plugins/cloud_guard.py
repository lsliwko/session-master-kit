"""Block unapproved cloud / infrastructure CLI commands (AWS, GCP, Azure, Terraform, kubectl) unless explicitly approved.

Config (optional) in session-master-kit/session-master-config.json -> plugins.cloud_guard:
  {
    "approval_marker": "SMK_CLOUD_APPROVED=1",
    "tools": ["aws", "gcloud", "az", "terraform", "tofu", "pulumi"],
    "extra_patterns": []
  }
Best effort, not a sandbox: it matches shell text (quoted text is ignored except inline `-c`/`eval` scripts), so indirect
invocations (scripts, aliases, other interpreters) are not seen, and the approval marker is plain text the agent could type.
"""

import re

version = "1.0.0"

_DEFAULT_TOOLS = ("aws", "gcloud", "az", "terraform", "tofu", "pulumi")
_DEFAULT_MARKER = "SMK_CLOUD_APPROVED=1"
_KUBECTL_CHANGE = r"kubectl\s+(?:delete|apply|create|replace|patch|scale|drain|rollout)\s+"	# default extra pattern: changes, not `kubectl get`


def _build_regex(tools, extra_patterns):
	"""Compile one regex matching a guarded tool (or an extra pattern) at the start of a shell command.

	The match also covers commands behind chain operators, `$(...)`, backticks and wrapper prefixes (sudo, env, command, exec,
	time, nice, nohup, xargs, variable assignments, a leading backslash). Return None when there is nothing to match.
	"""
	parts = [rf"(?:/[^\s]*/)?{re.escape(t)}\s+" for t in tools if t]
	for pat in extra_patterns or ():
		if pat:
			parts.append(str(pat))
	if not parts:
		return None
	# 10.8.1: also wrapper prefixes (command/exec/time/nice/nohup/xargs/env flags, a leading backslash) and $(...)
	return re.compile(
		r"(?:^|&&|\|\||[;|&\n(`{!]|\$\(|\b(?:then|do|else)\b)\s*[\"']?\s*"
		r"(?:(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+|sudo\s+(?:-\S+\s+)*|env\s+(?:-\S+\s+)*|bash\s+|sh\s+|zsh\s+|command\s+|exec\s+|time\s+|"
		r"nice\s+(?:-n\s*-?\d+\s+|-\d+\s+)?|timeout\s+(?:-\S+\s+)*\d\S*\s+|nohup\s+|xargs\s+(?:-\S+\s+)*|\\)*)"
		r"(?:" + "|".join(parts) + r")"
	)


_QUOTED = re.compile(r"\"(?:\\.|[^\"\\])*\"|'[^']*'")
_INLINE_SCRIPT = re.compile(r"(?:\s-c|\s--command|\s-e|\beval)\s+(\"(?:\\.|[^\"\\])*\"|'[^']*')")


def _scan_texts(cmd):
	"""Texts to check: the command with quoted strings blanked (no match inside a commit message or echo text), plus the bodies of
	inline scripts (bash -c '...', python -c "...", eval '...'), which do run."""
	texts = [_QUOTED.sub('""', cmd)]
	for m in _INLINE_SCRIPT.finditer(cmd):
		texts.append(m.group(1)[1:-1])
	return texts


def register(api):
	"""Plugin entry point: block guarded cloud/IaC commands unless the command itself carries the approval marker.

	Reads `tools`, `extra_patterns` and `approval_marker` from the plugin config. Registers a Bash check hook and a brief pitfall line.
	"""
	cfg = api.config({}) if hasattr(api, "config") else {}
	if not isinstance(cfg, dict):
		cfg = {}
	marker = str(cfg.get("approval_marker") or _DEFAULT_MARKER)
	tools = cfg.get("tools") if isinstance(cfg.get("tools"), list) else list(_DEFAULT_TOOLS)
	extra = cfg.get("extra_patterns") if isinstance(cfg.get("extra_patterns"), list) else [_KUBECTL_CHANGE]
	cmd_re = _build_regex(tools, extra)

	def check_hook(tool, tool_input, _data):
		"""Return a deny verdict when a Bash command runs a guarded tool without the approval marker; otherwise None."""
		if tool != "Bash" or cmd_re is None:
			return None
		cmd = (tool_input or {}).get("command") or ""
		# 10.8.1: the marker approves only the command it prefixes (`SMK_CLOUD_APPROVED=1 aws ...`), not a later one in the chain
		hits = [m.group(0) for t in _scan_texts(cmd) for m in cmd_re.finditer(t)]
		if any(marker not in h for h in hits):
			return (
				"deny",
				f"CLOUD GUARD: Cloud/IaC command blocked without explicit user approval. "
				f"Ask the user first; once approved, prefix with {marker}.",
			)
		return None

	def pitfall(_job, _model, _board):
		"""Return the brief line forbidding cloud commands without explicit approval."""
		return f"NEVER run cloud/IaC commands ({', '.join(tools)}) without explicit user approval (prefix with {marker} once approved)."

	api.hook_check(check_hook)
	api.brief_pitfalls(pitfall)
