"""The hook after the Agent tool."""
import json
import os
import sys

from smk.base.binding import for_master
from smk.agents import registry
from smk.session import running
from smk.agents import status_files
from smk.base.errors import KitError
from smk.session import home
from smk.session import keepawake
from smk.session import master_lock
from smk.session import processes
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod


# ---- hooks (kit v7 / 10.4.0 multi-provider): both FAIL OPEN, never block, never error the tool call ----
AGENT_HOOK_EXEMPT = set(P.DEFAULT_EXEMPT_AGENT_TYPES)


def agent_hook():
	"""PostToolUse hook on Agent/invoke_subagent: registers the started agent when its brief names a status file
	docs/agent-status/<job>.md. Name = <job>; agent id kept as agent_id. A sync agent that already completed is not registered."""
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	if data.get("tool_name") != "Agent":
		P.emit_post_tool_noop(proto)
		return
	inp = data.get("tool_input") or {}
	if str(inp.get("subagent_type")) in AGENT_HOOK_EXEMPT:
		P.emit_post_tool_noop(proto)
		return
	prompt = inp.get("prompt") if isinstance(inp.get("prompt"), str) else ""
	r_named, r_any = status_files.status_res()
	path_text = prompt.replace(os.sep, "/")
	matches = r_named.findall(path_text) or r_any.findall(path_text)
	paths = {status_files.clean_status_path(p) for p in matches}
	if len(paths) != 1:
		P.emit_post_tool_noop(proto)
		return
	try:
		path = paths.pop()
		copied = status_files.registered_copy_status(path)
		path = copied or status_files.native_status(path, data.get("cwd"))
		key = (status_files.path_project(path) if os.path.isabs(path) else None) or "home"
		if key != "home" and os.path.dirname(path) not in map(PC.posix_path, status_files.report_folders(key)):
			key = "home"	# some other folder of that repo: refused below
		status = copied or status_files.validate_status_path(path, key)
	except KitError:
		P.emit_post_tool_noop(proto)
		return
	if status.lower().endswith((".brief.md", "-brief.md", ".report.md", "-report.md")):
		P.emit_post_tool_noop(proto)
		return
	if not copied and os.path.isabs(status) and home.under(status, home.REPO):
		status = PC.posix_path(home.rel_repo_path(status))
	resp = data.get("tool_response")
	if isinstance(resp, dict) and str(resp.get("status", "")).lower() in ("completed", "complete", "done"):
		P.emit_post_tool_noop(proto)
		return
	job = os.path.splitext(os.path.basename(status))[0]
	me = processes.session_pid()
	prov = P.protocol_owner(proto)
	effort = inp.get("effort")
	from smk.usage import agent_metadata
	registry.agent_add(master_lock.session_owner_name(me), job, (inp.get("description") or job)[:120], status, agent_id=registry.find_agent_id(resp), me=me,
	          by="agent-hook", quiet=True, provider=prov.NAME if prov else None,
	          model=for_master(agent_metadata, _submod).known(inp.get("model")) or None, prompt=prompt,
	          effort=effort if prov and effort in prov.EFFORT_LEVELS else None)
	if os.environ.get("MASTER_NO_CAFFEINE") != "1":
		try:
			keepawake.caffeine(60, quiet=True)
		except Exception:
			pass
	P.emit_post_tool_noop(proto)
