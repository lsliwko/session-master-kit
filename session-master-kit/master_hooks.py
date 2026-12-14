# master_hooks.py: part of master.py, run inside its namespace by master._include("master_hooks") (hook, agent-hook, stop-hook). Code moved verbatim.
def hook():
	try:
		raw = json.load(sys.stdin)
	except Exception:
		return 0
	if not isinstance(raw, dict):
		return 0
	proto, data = P.normalize_hook_payload(raw)
	deny, allow = [], []
	try:	# 9.10.0: plugin hook_check decisions; a deny blocks for every session, deny wins over allow
		deny, allow = plugin_hook_checks(data)
	except Exception:
		pass
	if deny:
		return P.emit_pre_tool_result(proto, denied_reason="BLOCKED (plugin): " + "; ".join(deny))
	blocked = _hook_builtin_reason(data)
	if blocked:
		return P.emit_pre_tool_result(proto, denied_reason=blocked)
	default_dec = "allow"
	if proto == "antigravity" and data.get("raw_tool_name") == "run_command" and CONFIG.get("antigravity_shell_default"):
		default_dec = str(CONFIG["antigravity_shell_default"])
	return P.emit_pre_tool_result(proto, allow_reason=("plugin " + "; ".join(allow)) if allow else None, default_decision=default_dec)


def _hook_builtin_reason(data):
	tool = data.get("tool_name", "")
	inp = data.get("tool_input", {}) or {}
	reason = None
	if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
		path = inp.get("file_path", "") or inp.get("notebook_path", "")
		if path:
			rp = _norm_lock_path(path)
			flocks = read_file_locks(prune=True)
			fl = flocks.get(rp)
			me_fl = session_pid()
			hook_sid = str(data.get("session_id") or "")
			if fl:
				diff_sid = bool(fl.get("session_id") and hook_sid and fl["session_id"] != hook_sid)
				diff_pid = bool(fl.get("pid") and me_fl and fl["pid"] != me_fl)
				if diff_sid or diff_pid:
					return f"BLOCKED (file lock): {rp} is claimed by {fl.get('owner')} (pid {fl.get('pid')}). Coordinate via master.py post or unlock-files."
		if any(path.replace("\\", "/").endswith(p) for p in PROTECTED_FILES):	# Windows paths use backslashes
			reason = f"{path} is written only by the master session"
	elif tool == "Bash":
		cmd = inp.get("command", "")
		if any(p in cmd for p in PROTECTED_FILES) and WRITE_HINT.search(cmd):
			reason = msg("blocked_protected", file=next(p for p in PROTECTED_FILES if p in cmd))
		elif MAIN_CACHE_TOOLS and MAIN_CACHE_TOOLS.search(cmd) and not (PRIVATE_MARKER and PRIVATE_MARKER in cmd):
			custom = "blocked_master_only" in (CONFIG.get("messages") or {})
			reason = msg("blocked_master_only", marker=PRIVATE_MARKER) + (
				f" (allowed with {PRIVATE_MARKER} = your own build folder)" if PRIVATE_MARKER and not custom else "")
	if not reason:
		return None
	me = session_pid()
	owner = master_blocks(me, session_id=data.get("session_id"))
	if not owner:
		return None
	return (f"BLOCKED (master lock): {reason}. Master is {owner}. Send it what you need instead. "
	        + msg("blocked_rules"))


# ---- hooks (kit v7 / 10.4.0 multi-provider): both FAIL OPEN, never block, never error the tool call ----
AGENT_HOOK_EXEMPT = set(P.DEFAULT_EXEMPT_AGENT_TYPES)
def _status_res():
	"""(after 'Status file:', anywhere) regexes for <status_dir>/<job>.md in a brief (TOOLING["status_dir"])."""
	sd = re.escape(TOOLING.get("status_dir", "docs/agent-status").strip("/"))
	return (re.compile(r"[Ss]tatus file:?\s*`?((?:\S+/)?" + sd + r"/[\w.\-]+\.md)"), re.compile(r"((?:\S+/)?" + sd + r"/[\w.\-]+\.md)"))


def _find_agent_id(resp):
	"""Agent id from the Agent tool's response (shape not documented: search dict keys, then the text)."""
	if isinstance(resp, dict):
		for k in ("agentId", "agent_id", "agentID", "taskId", "task_id", "name"):
			v = resp.get(k)
			if isinstance(v, str) and v.strip():
				return v.strip()
		for v in resp.values():
			if isinstance(v, (dict, list)):
				r = _find_agent_id(v)
				if r:
					return r
	elif isinstance(resp, list):
		for v in resp:
			r = _find_agent_id(v)
			if r:
				return r
	elif isinstance(resp, str):
		m = re.search(r"agent[ _-]?id[\"'\s:=]+([\w-]{4,})", resp, re.I)
		if m:
			return m.group(1)
	return None


def session_owner_name(me):
	"""Session name for a claude PID from the master lock (master or one of its `previous`), else 'session-pid-N'."""
	lock = read_lock() or {}
	if lock.get("pid") == me and lock.get("name"):
		return lock["name"]
	for p in lock.get("previous", []) + lock.get("dead", []):
		if p.get("pid") == me and p.get("name"):
			return p["name"]
	return f"session-pid-{me}"


def agent_hook():
	"""PostToolUse hook on Agent/invoke_subagent: registers the started agent when its brief names a status file
	docs/agent-status/<job>.md. Name = <job>; agent id kept as agent_id. A sync agent that already completed is not registered."""
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	if data.get("tool_name") != "Agent":
		P.emit_post_tool_noop(proto)
		return
	inp = data.get("tool_input") or {}
	if inp.get("subagent_type") in AGENT_HOOK_EXEMPT:
		P.emit_post_tool_noop(proto)
		return
	prompt = inp.get("prompt") or ""
	r_named, r_any = _status_res()
	m = r_named.search(prompt) or r_any.search(prompt)
	if not m:
		P.emit_post_tool_noop(proto)
		return
	status = m.group(1)
	if os.path.isabs(status) and _under(status, REPO):
		status = os.path.relpath(status, REPO).replace("\\", "/")
	resp = data.get("tool_response")
	if isinstance(resp, dict) and str(resp.get("status", "")).lower() in ("completed", "complete", "done"):
		P.emit_post_tool_noop(proto)
		return
	job = os.path.splitext(os.path.basename(status))[0]
	me = session_pid()
	agent_add(session_owner_name(me), job, (inp.get("description") or job)[:120], status, agent_id=_find_agent_id(resp), me=me,
	          by="agent-hook", quiet=True)
	if os.environ.get("MASTER_NO_CAFFEINE") != "1":
		try:
			caffeine(60, quiet=True)
		except Exception:
			pass
	P.emit_post_tool_noop(proto)


Q_REF = re.compile(r"\bQ\d+\b")


def _last_assistant_text(path, nbytes=262144):
	"""Text of the last assistant message with text in a Claude Code transcript (.jsonl); reads only the file's tail."""
	with open(path, "rb") as f:
		f.seek(0, 2)
		size = f.tell()
		f.seek(max(0, size - nbytes))
		lines = f.read().decode("utf-8", "replace").splitlines()
	for line in reversed(lines):
		try:
			e = json.loads(line)
		except Exception:
			continue
		if e.get("type") != "assistant":
			continue
		content = (e.get("message") or {}).get("content")
		if isinstance(content, str):
			return content
		texts = [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
		if any(t.strip() for t in texts):
			return "\n".join(texts)
	return ""


def asks_unnumbered_question(text):
	"""True when the text has a question line (outside code blocks / quotes) and no Q<n> anywhere."""
	if not text or Q_REF.search(text):
		return False
	fence = False
	for line in text.splitlines():
		s = line.strip()
		if s.startswith("```"):
			fence = not fence
			continue
		if fence or s.startswith(">") or len(s) < 8:
			continue
		if s.rstrip("*_`) ").endswith("?"):
			return True
	return False


def stop_hook():
	"""Stop hook: the last assistant text asks the user something without a Q<n> -> reminder (the open-questions rule)."""
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	if isinstance(data, dict):
		plugin_hook_event("stop", data)	# 10.1.0: observe-only plugin event, before the built-in reminder
	if data.get("stop_hook_active"):
		P.emit_stop_reminder(proto, None)
		return
	path = data.get("transcript_path")
	if not path or not os.path.exists(os.path.expanduser(path)):
		P.emit_stop_reminder(proto, None)
		return
	if asks_unnumbered_question(P.last_assistant_text(os.path.expanduser(path))):
		P.emit_stop_reminder(proto, msg("stop_hook"))
	else:
		P.emit_stop_reminder(proto, _stop_nudge_text(data), block=True)


def _stop_nudge_text(data):
	"""10.8.0: texts of the plugins' on_stop callbacks (fails open)."""
	import types
	ro = types.MappingProxyType(dict(data))
	texts = []
	for rec in _loaded_plugins():
		for f in rec["stop"]:
			try:
				t = _prompt_text(_plugin_call(rec, "on_stop", f, ro))
			except Exception:
				t = ""
			if t:
				texts.append(t)
	return "\n".join(texts) or None


