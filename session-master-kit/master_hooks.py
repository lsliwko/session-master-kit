"""Hook entry points of master.py (PreToolUse, agent and stop hooks); run inside its namespace by master._include."""
def hook():
	"""PreToolUse hook: read the payload from stdin and print a deny decision when the master lock, a file lock or a plugin blocks the call; fails open."""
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
	try:
		record_file_write(data)
	except Exception:
		pass
	default_dec = P.shell_default(proto, data, CONFIG) or "allow"
	command = (data.get("tool_input") or {}).get("command")
	if data.get("tool_name") == "Bash" and CONFIG.get("index_hints", True) and isinstance(command, str) and re.search(r"\b(?:[ef]?grep|rg)\s", command):
		try:
			hint = _submod("index_use").hint(data)
			if hint:
				return _submod("index_use").emit_hint(proto, hint, allow, default_dec)
		except Exception:
			pass
	return P.emit_pre_tool_result(proto, allow_reason=("plugin " + "; ".join(allow)) if allow else None, default_decision=default_dec)


WRITE_LOG_MAX_BYTES = 1000000	# write-log.jsonl is cut to its newest half past this size


def _text_lines(text):
	"""Number of lines in TEXT (0 for anything that is not a non-empty string)."""
	return len(text.splitlines()) if isinstance(text, str) and text else 0


def _patch_counts(patch, path):
	"""(plus, minus) of the apply_patch section for PATH, else of the whole PATCH when no section matches."""
	sections, cur = {}, None
	for line in patch.replace("\r\n", "\n").split("\n"):
		m = re.match(r"\*\*\* (?:Add|Update|Delete) File: (.+)$", line)
		if m:
			cur = sections.setdefault(m.group(1).strip(), [0, 0])
		elif cur is not None and line[:1] in ("+", "-") and not line.startswith(("+++", "---")):
			cur[0 if line[0] == "+" else 1] += 1
	norm = PC.posix_path(path)
	for name, pm in sections.items():
		if norm.endswith(PC.posix_path(name)):
			return pm[0], pm[1]
	return (sum(v[0] for v in sections.values()), sum(v[1] for v in sections.values()))


def record_file_write(data):
	"""11.0.0: append {ts, file, plus, minus} to STATE/write-log.jsonl for an Edit/Write/MultiEdit/apply_patch call (line counts from
	the tool input); `t-done --auto-size` sums these records. The file is cut to its newest half past WRITE_LOG_MAX_BYTES."""
	if data.get("tool_name") not in ("Edit", "Write", "MultiEdit", "apply_patch"):
		return
	inp = data.get("tool_input") or {}
	path = inp.get("file_path") or inp.get("path") or ""
	if not isinstance(path, str) or not path:	# patch only (codex payloads normalize to Edit with an empty path): the first file header names the path
		patch = inp.get("command") or inp.get("input") or inp.get("patch")
		m = re.search(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", patch if isinstance(patch, str) else "", re.M)
		path = m.group(1).strip() if m else ""
	if not isinstance(path, str) or not path:
		return
	if isinstance(inp.get("edits"), list):	# MultiEdit
		plus = sum(_text_lines(e.get("new_string")) for e in inp["edits"] if isinstance(e, dict))
		minus = sum(_text_lines(e.get("old_string")) for e in inp["edits"] if isinstance(e, dict))
	elif isinstance(inp.get("content"), str):	# Write: the old file length is the removed side when known
		plus, minus = _text_lines(inp["content"]), 0
		try:
			with open(path, encoding="utf-8", errors="replace") as f:
				minus = _text_lines(f.read())
		except OSError:
			pass
	elif "new_string" in inp or "old_string" in inp:
		plus, minus = _text_lines(inp.get("new_string")), _text_lines(inp.get("old_string"))
	else:	# apply_patch: the patch text
		patch = inp.get("command") or inp.get("input") or inp.get("patch")
		plus, minus = _patch_counts(patch, path) if isinstance(patch, str) else (0, 0)
	log = os.path.join(STATE, "write-log.jsonl")
	os.makedirs(STATE, exist_ok=True)
	sf = PC.state_files()
	try:
		with sf.locked(log, sf.HOOK_WAIT):	# append and cut under one lock: parallel writers lose no line
			with open(log, "a", encoding="utf-8") as f:
				f.write(json.dumps({"ts": round(time.time(), 1), "file": path, "plus": plus, "minus": minus}) + "\n")
			if os.path.getsize(log) > WRITE_LOG_MAX_BYTES:
				with open(log, encoding="utf-8", errors="replace") as f:
					lines = f.readlines()
				tmp = log + ".tmp%d" % os.getpid()
				with open(tmp, "w", encoding="utf-8") as f:
					f.writelines(lines[len(lines) // 2:])
				PC.replace_atomic(tmp, log)
	except sf.LockTimeout:	# a hook goes on without its record
		pass


def _hook_agent_owns(data, fl):
	"""False when the hook input names a sub-agent (P.hook_agent_id) that is not the owner of the file claim FL (its id, or the registered
	agent name of that id); True for the session itself (no agent id), so only the owner passes a claim of an agent."""
	aid = P.hook_agent_id(data)
	if not aid:
		return True
	names = {aid}
	try:
		names.update(e.get("agent") for e in read_procs() if e.get("kind") == "agent" and e.get("agent_id") == aid)
	except Exception:
		pass
	return fl.get("owner") in names


def _is_protected_path(path):
	"""True when PATH (any separators, relative to the project or absolute) is one of PROTECTED_FILES (compared as normalised absolute paths)."""
	if re.match(r"^[A-Za-z]:[\\/]", path) and not PC.is_windows():	# a drive path cannot be resolved against this project: compare the ending
		return any(PC.posix_path(path).lower().endswith("/" + p.lower()) for p in PROTECTED_FILES)
	ap = PC.path_key(path if os.path.isabs(path) or re.match(r"^[A-Za-z]:[\\/]", path) else os.path.join(REPO, PC.posix_path(path)))
	return any(ap == PC.path_key(os.path.join(REPO, p)) for p in PROTECTED_FILES)


def _hook_builtin_reason(data):
	"""Reason why the built-in rules block this tool call (protected files, file locks, master-only commands), else None."""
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
				if diff_sid or diff_pid or not _hook_agent_owns(data, fl):
					return f"BLOCKED (file lock): {rp} is claimed by {fl.get('owner')} (pid {fl.get('pid')}). Coordinate via master.py post or unlock-files."
		if _is_protected_path(path):
			reason = f"{path} is written only by the master session"
	elif tool == "Bash":
		cmd = inp.get("command", "")
		if writes_protected(cmd):
			reason = msg("blocked_protected", file=next((p for p in PROTECTED_FILES if p in cmd), PROTECTED_FILES[0]))
		elif MAIN_CACHE_TOOLS and MAIN_CACHE_TOOLS.search(cmd) and not (PRIVATE_MARKER and PRIVATE_MARKER in cmd):
			custom = "blocked_master_only" in (CONFIG.get("messages") or {})
			reason = msg("blocked_master_only", marker=PRIVATE_MARKER) + (
				f" (allowed with {PRIVATE_MARKER} = your own build folder)" if PRIVATE_MARKER and not custom else "")
		if not reason and (CONFIG.get("machine") or {}).get("heavy_commands"):
			try:
				busy = _submod("machine_runs").hook_reason(cmd)
			except Exception:
				busy = None
			if busy:
				return busy
	if not reason:
		return None
	me = session_pid()
	try:
		owner = master_blocks(me, session_id=data.get("session_id"))
	except OSError as ex:	# no answer is not a permission
		owner = "UNKNOWN (%s; retry)" % ex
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
	if str(inp.get("subagent_type")) in AGENT_HOOK_EXEMPT:
		P.emit_post_tool_noop(proto)
		return
	prompt = inp.get("prompt") if isinstance(inp.get("prompt"), str) else ""
	r_named, r_any = _status_res()
	m = r_named.search(prompt) or r_any.search(prompt)
	if not m:
		P.emit_post_tool_noop(proto)
		return
	status = m.group(1)
	if os.path.isabs(status) and _under(status, REPO):
		status = PC.posix_path(rel_repo_path(status))
	resp = data.get("tool_response")
	if isinstance(resp, dict) and str(resp.get("status", "")).lower() in ("completed", "complete", "done"):
		P.emit_post_tool_noop(proto)
		return
	job = os.path.splitext(os.path.basename(status))[0]
	me = session_pid()
	prov = P.protocol_owner(proto)
	effort = inp.get("effort")
	agent_add(session_owner_name(me), job, (inp.get("description") or job)[:120], status, agent_id=_find_agent_id(resp), me=me,
	          by="agent-hook", quiet=True, provider=prov.NAME if prov else None,
	          model=_submod("agent_metadata").known(inp.get("model")) or None, prompt=prompt,
	          effort=effort if prov and effort in prov.EFFORT_LEVELS else None)
	if os.environ.get("MASTER_NO_CAFFEINE") != "1":
		try:
			caffeine(60, quiet=True)
		except Exception:
			pass
	P.emit_post_tool_noop(proto)


Q_REF = re.compile(r"\bQ\d+\b")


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
	if not data.get("stop_hook_active"):
		reasons = guard_reasons(data)	# 10.10.0: block the end of the turn once until the handover is rewritten
		if reasons:
			P.emit_stop_reminder(proto, _submod("precompact_guard").critical_text(reasons, "stop"), block=True)
			return
	if data.get("stop_hook_active"):
		# A stop right after a blocked stop: block again only for plugin lines that were not part of the previous block (new
		# inbox posts, new work); repeats end the chain, so the stop can never loop.
		P.emit_stop_reminder(proto, _stop_chain_text(data, active=True), block=True)
		return
	path = data.get("transcript_path")
	if not path or not os.path.exists(os.path.expanduser(path)):
		# no readable transcript (provider without transcript_path): the question check is skipped, the plugin text still blocks
		P.emit_stop_reminder(proto, _stop_chain_text(data, active=False), block=True)
		return
	if asks_unnumbered_question(P.last_assistant_text(os.path.expanduser(path))):
		P.emit_stop_reminder(proto, msg("stop_hook"))
	else:
		P.emit_stop_reminder(proto, _stop_chain_text(data, active=False), block=True)


def _stop_chain_text(data, active):
	"""Plugin stop text for one stop of a stop chain (fails open). The lines that block are stored in STATE/stop-chain.json: a
	normal stop starts a new chain with its lines; a stop with stop_hook_active keeps only the lines the chain has not shown yet
	(None when there are none) and adds them to the chain."""
	text = _stop_nudge_text(data)
	lines = [l for l in (text or "").splitlines() if l.strip()]
	path = os.path.join(STATE, "stop-chain.json")
	shown = []
	if active:
		try:
			with open(path, encoding="utf-8") as f:
				saved = json.load(f)
			shown = [l for l in saved.get("lines") or [] if isinstance(l, str)] if isinstance(saved, dict) else []
		except (OSError, ValueError, AttributeError):
			shown = []
		lines = [l for l in lines if l not in shown]
	try:
		P.write_atomic(path, json.dumps({"lines": shown + lines, "ts": time.time()}), fsync=False)
	except Exception:
		if active:
			return None	# the chain cannot be recorded: do not risk an endless block
	return "\n".join(lines) or None


def _stop_nudge_text(data):
	"""10.8.0: texts of the plugins' on_stop callbacks (fails open)."""
	import types
	ro = types.MappingProxyType(dict(data))
	texts = question_reminders(data)
	for rec in _loaded_plugins():
		for f in rec["stop"]:
			try:
				t = _prompt_text(_plugin_call(rec, "on_stop", f, ro))
			except Exception:
				t = ""
			if t:
				texts.append(t)
	return "\n".join(texts) or None


