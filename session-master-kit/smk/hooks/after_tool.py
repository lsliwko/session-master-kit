"""The PostToolUse hook."""
import json
import os
import subprocess
import sys
import time

from smk.base.binding import for_master
from smk.agents import status_files
from smk.hooks import common
from smk.hooks import syntax_check
from smk.pluginhost import loader
from smk.session import home
from smk.session import locking
from smk.session import processes
from smk.session import tier_notice
from smk.session.home import P
from smk.base import platform_compat as PC


def _tool_output_bytes(data, raw):
	"""Estimate byte size of a PostToolUse tool response across Claude and Antigravity payloads."""
	for src in (data, raw):
		if not isinstance(src, dict):
			continue
		for k in ("tool_response", "toolResponse", "tool_result", "toolResult", "response", "output", "result"):
			v = src.get(k)
			if v is None:
				continue
			if isinstance(v, str):
				return len(v.encode("utf-8", "replace"))
			try:
				return len(json.dumps(v).encode("utf-8", "replace"))
			except Exception:
				return len(str(v))
	return 0


def _agent_draft_nudge(data, raw):
	"""Warn a sub-agent once after roughly 20k tokens of read output without a recorded edit."""
	agent = P.hook_agent_id(data) or P.transcript_agent_id(str(data.get("transcript_path") or ""))
	exempt = home.CONFIG.get("brief_hook_exempt_types", P.DEFAULT_EXEMPT_AGENT_TYPES)
	if not agent or str(data.get("agent_type")) in (exempt if isinstance(exempt, (list, tuple)) else P.DEFAULT_EXEMPT_AGENT_TYPES):
		return None
	tool = data.get("tool_name")
	wrote = tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch")
	if wrote:
		paths = common._edit_paths(data)
		folders = tuple(PC.path_key(os.path.realpath(folder)).rstrip("/") + "/" for _, folder in status_files.status_dirs())
		if paths and all(PC.path_key(path).startswith(folders) for path in paths):
			return None	# required status check-ins do not count as a draft
	if not wrote and tool not in ("Read", "Grep", "Glob", "Bash", "WebFetch", "WebSearch"):
		return None
	response = data.get("tool_response")
	if isinstance(response, dict) and (response.get("is_error") or response.get("success") is False):
		return None
	size = 0 if wrote else _tool_output_bytes(data, raw)
	if not wrote and not size:
		return None
	key = str(data.get("session_id") or "") + "/" + agent
	threshold = 80000	# approximate four UTF-8 bytes per token
	sf = PC.state_files()

	def record(state):
		"""Accumulate read bytes while the agent has neither edited nor been warned."""
		before = P.safe_int(state.get(key), 0)
		if before < 0 or before >= threshold:
			return None
		state[key] = -1 if wrote else before + size
		return state

	try:
		state = sf.update_json(os.path.join(home.STATE, "agent-draft.json"), record, wait=sf.HOOK_WAIT, fsync=False)
	except OSError:
		return None
	if state and state[key] >= threshold:
		return ("SAVE AN EARLY DRAFT: You have read about %s tokens of tool output without an edit. "
		        "Save a draft of your deliverable or findings before reading further." % format(state[key] // 4, ","))
	return None


def _copy_head_nudge():
	"""Report changed source commits once per open copy and new source HEAD."""
	if not os.path.isfile(os.path.join(home.STATE, "copies.json")):
		return None
	from smk.base.flat import submod
	try:
		from smk.copies import copies as copies_module
		copies = for_master(copies_module, submod)
		warnings = [warning for job, entry in copies.read_registry().items()
		            if os.path.isdir(entry.get("path") or "") and (entry.get("merge") or {}).get("state") != "applied"
		            for warning in [copies.source_advance_warning(job, entry)] if warning]
		if not warnings:
			return None
		sf = PC.state_files()
		fresh = []

		def record(seen):
			"""Persist the current warnings and return only newly observed ones."""
			fresh.extend(warning for warning in warnings if warning not in seen)
			return {warning: True for warning in warnings} if fresh else None

		sf.update_json(os.path.join(home.STATE, "copy-head-warnings.json"), record, wait=sf.HOOK_WAIT, fsync=False)
		return "\n".join(fresh)
	except Exception:
		return None


def _maybe_auto_reindex(tool, tool_input):
	"""Opt-in debounced background re-index of doc-search.py / code-search.py after Edit/Write."""
	ar = home.CONFIG.get("auto_reindex")
	if not ar or (isinstance(ar, dict) and ar.get("enabled") is False):
		return
	if tool not in ("Edit", "Write"):
		return
	fp = (tool_input or {}).get("file_path") or (tool_input or {}).get("Path") or ""
	if not fp:
		return
	cooldown = int(ar.get("cooldown_seconds", 30)) if isinstance(ar, dict) else 30
	is_doc = fp.lower().endswith((".md", ".txt", ".rst", ".adoc"))
	script = os.path.join(home.KIT_DIR, "doc-search.py" if is_doc else "code-search.py")
	if not os.path.isfile(script):
		return
	stamp_path = os.path.join(home.STATE, "auto-reindex.json")
	key = "doc" if is_doc else "code"
	scope = []
	if home.PROJECTS:
		target = home.PROJECTS.on_disk(fp)
		if not target:
			return
		key += ":" + target
		scope = ["--project", target]
	now = time.time()
	due = []

	def stamp(st):
		"""Record the index time unless the cooldown has not passed."""
		if now - float(st.get(key) or 0) < cooldown:
			return None
		st[key] = now
		due.append(True)
		return st
	try:
		locking.locked_json_update(stamp_path, stamp, wait=PC.state_files().HOOK_WAIT)
	except Exception:
		return
	if not due:
		return
	try:
		subprocess.Popen([sys.executable, "-I", script, "index", *scope], cwd=home.PROJECT, **processes.detach_kwargs(),
		                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	except Exception:
		pass


def _grep_hint(data, tool, tool_input):
	"""After a broad grep for a method or class: the index command for it (advice only, never fails the hook)."""
	command = str(tool_input.get("command") or tool_input.get("cmd") or "") if isinstance(tool_input, dict) else ""
	if tool != "Grep" and not (tool == "Bash" and ("grep" in command or "rg " in command)):
		return None
	try:
		from smk.project import folders
		from smk.search import grep_hint, paths

		def database():
			"""The code index of the current project."""
			projects = home.PROJECTS
			rag = folders.index_folder(home.PROJECT, home.STATE)
			return paths.indexes(home.PROJECT, home.CONFIG, rag, projects, projects.current() if projects else "home")["code"]
		configured = (home.CONFIG.get("reread_guard") or {}).get("search_dir")
		search_dir = PC.posix_path(os.path.join(home.PROJECT, str(configured)) if configured else home.KIT_DIR)
		return grep_hint.hint(data, tool, tool_input, home.STATE, database, search_dir) or None
	except Exception:
		return None


def _keywords_nudge(data):
	"""After a new document without its Keywords line: one reminder (advice only, never fails the hook)."""
	if data.get("tool_name") not in ("Edit", "Write", "MultiEdit", "apply_patch"):
		return None
	try:
		from smk.search import doc_keywords
		return doc_keywords.after_edit(data, common._edit_paths(data), home.PROJECT_RECORD, home.STATE, lambda kind: _tip_once(data, kind))
	except Exception:
		return None


def _tip_once(data, kind):
	"""True the first time this session (or sub-agent) gets the tip KIND; a failed check shows the tip."""
	sid = str(data.get("session_id") or "default")
	if P.hook_agent_id(data):
		sid += ":" + P.hook_agent_id(data)
	try:
		return tier_notice.once(home.STATE, sid, kind)
	except Exception:
		return True


def post_hook():
	"""Run PostToolUse callbacks, syntax, agent draft and large-output nudges, and optional auto-reindex."""
	import types
	raw = common._read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	common._hook_beat(data.get("session_id"))
	tool = data.get("tool_name", "")
	ti = data.get("tool_input", {})
	recs = [r for r in loader.loaded_plugins() if r["post"]]
	if recs:
		inp = types.MappingProxyType(dict(ti) if isinstance(ti, dict) else {})
		ro = types.MappingProxyType(dict(data))
		for rec in recs:
			for f in rec["post"]:
				loader.plugin_call(rec, "on_post_tool", f, tool, inp, ro)

	if home.PROJECTS:
		for path in common._edit_paths(data):
			_maybe_auto_reindex("Edit", {"file_path": path})
	else:
		_maybe_auto_reindex(tool, ti)

	# Large-output token nudge (enabled by default; disable via "large_output_guard": {"enabled": false})
	lg = home.CONFIG.get("large_output_guard")
	lg_enabled = (lg.get("enabled", True) is not False) if isinstance(lg, dict) else (lg is not False)
	lg_bytes = int(lg.get("threshold_bytes", 16384)) if isinstance(lg, dict) else 16384
	nudges = [syntax_check.nudge(data, home.PROJECT_RECORD), _agent_draft_nudge(data, raw), _copy_head_nudge(),
	          _grep_hint(data, tool, ti), _keywords_nudge(data)]
	if lg_enabled and tool in ("Bash", "Read") and lg_bytes > 0:
		out_sz = _tool_output_bytes(data, raw)
		path = (ti.get("file_path") or ti.get("Path") or "") if isinstance(ti, dict) and tool == "Read" else ""
		if out_sz >= lg_bytes and not (path and tier_notice.is_binary(path)) and _tip_once(data, "large-output-" + tool.lower()):
			kb = out_sz / 1024.0
			if tool == "Bash":
				nudges.append(f"LARGE OUTPUT ({kb:.0f} KB, Bash): pipe through head/grep next time.")
			else:
				nudges.append(f"LARGE OUTPUT ({kb:.0f} KB, Read): use code-search.py/doc-search.py or line ranges next time.")
	nudge = "\n".join(filter(None, nudges))
	if nudge:
		if P.protocol_has(proto, "queued_nudges"):
			P.queue_nudge(proto, home.STATE, data.get("session_id") or "default", nudge)
			P.emit_post_tool_noop(proto)
		else:
			P.emit_context_injection(proto, data.get("hook_event_name") or "PostToolUse", nudge)
	else:
		P.emit_post_tool_noop(proto)
	return 0
