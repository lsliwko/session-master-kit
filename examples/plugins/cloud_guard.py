"""Block unapproved cloud / infrastructure CLI commands (AWS, GCP, Azure, Terraform, kubectl) unless explicitly approved.

Config (optional) in session-master-kit/session-master.json -> plugins.cloud_guard:
  {
    "approval_marker": "SMK_CLOUD_APPROVED=1",
    "tools": ["aws", "gcloud", "az", "terraform", "tofu", "pulumi"],
    "extra_patterns": []
  }
"""

import re

version = "1.0.0"

_DEFAULT_TOOLS = ("aws", "gcloud", "az", "terraform", "tofu", "pulumi")
_DEFAULT_MARKER = "SMK_CLOUD_APPROVED=1"


def _build_regex(tools, extra_patterns):
	parts = [rf"(?:/[^\s]*/)?{re.escape(t)}\s+" for t in tools if t]
	for pat in extra_patterns or ():
		if pat:
			parts.append(str(pat))
	if not parts:
		return None
	return re.compile(
		r"(?:^|(?:&&|\|\||[;|\n(]|`\s*))\s*"
		r"(?:(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+|sudo\s+|env\s+|bash\s+|sh\s+|zsh\s+)*)"
		r"(?:" + "|".join(parts) + r")"
	)


def register(api):
	cfg = api.config({}) if hasattr(api, "config") else {}
	if not isinstance(cfg, dict):
		cfg = {}
	marker = str(cfg.get("approval_marker") or _DEFAULT_MARKER)
	tools = cfg.get("tools") if isinstance(cfg.get("tools"), list) else list(_DEFAULT_TOOLS)
	extra = cfg.get("extra_patterns") if isinstance(cfg.get("extra_patterns"), list) else []
	cmd_re = _build_regex(tools, extra)

	def check_hook(tool, tool_input, _data):
		if tool != "Bash" or cmd_re is None:
			return None
		cmd = (tool_input or {}).get("command") or ""
		if marker in cmd:
			return None
		if cmd_re.search(cmd):
			return (
				"deny",
				f"CLOUD GUARD: Cloud/IaC command blocked without explicit user approval. "
				f"Ask the user first; once approved, prefix with {marker}.",
			)
		return None

	def pitfall(_job, _model, _board):
		return f"NEVER run cloud/IaC commands ({', '.join(tools)}) without explicit user approval (prefix with {marker} once approved)."

	api.hook_check(check_hook)
	api.brief_pitfalls(pitfall)
