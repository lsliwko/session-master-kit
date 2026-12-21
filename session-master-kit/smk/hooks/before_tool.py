"""The PreToolUse hook."""
import json
import os
import re
import sys
import time

from smk.agents import status_files
from smk.hooks import entry
from smk.hooks import common
from smk.pluginhost import loader
from smk.session import file_locks
from smk.session import git_gate
from smk.session import guarded
from smk.session import handover
from smk.session import home
from smk.session import master_lock
from smk.session import processes
from smk.session import running
from smk.project import registry as registry_paths
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod


def hook():
	"""PreToolUse hook: read the payload from stdin and print a deny decision when the master lock, a file lock or a plugin blocks the call; fails open."""
	try:
		raw = json.load(sys.stdin)
	except Exception:
		return 0
	if not isinstance(raw, dict):
		return 0
	proto, data = P.normalize_hook_payload(raw)
	if home.PROJECTS:
		data["project_id"] = home.PROJECTS.of(common._hook_cwd(data)) or "home"
		paths = common._edit_paths(data)
		if paths:
			data["project_id"] = home.PROJECTS.of(paths[0]) or "home"
	deny, allow = [], []
	try:	# 9.10.0: plugin hook_check decisions; a deny blocks for every session, deny wins over allow
		deny, allow = loader.plugin_hook_checks(data)
	except Exception:
		pass
	if deny:
		common._record_refusal(data, "Plugin check")
		return P.emit_pre_tool_result(proto, denied_reason="BLOCKED (plugin): " + "; ".join(deny))
	blocked = _hook_builtin_reason(data)
	if blocked:
		gate = re.match(r"BLOCKED \((master lock|file lock)\)", blocked)
		common._record_refusal(data, gate[1].capitalize() if gate else "Built-in check")
		return P.emit_pre_tool_result(proto, denied_reason=blocked)
	common.audit_command(data, "start")
	try:
		common.record_file_write(data)
	except Exception:
		pass
	default_dec = P.shell_default(proto, data, home.CONFIG) or "allow"
	command = (data.get("tool_input") or {}).get("command")
	if data.get("tool_name") == "Bash" and home.CONFIG.get("index_hints", True) and isinstance(command, str) and re.search(r"\b(?:[ef]?grep|rg)\s", command):
		try:
			hint = _submod("index_use").hint(data)
			if hint:
				return _submod("index_use").emit_hint(proto, hint, allow, default_dec)
		except Exception:
			pass
	return P.emit_pre_tool_result(proto, allow_reason=("plugin " + "; ".join(allow)) if allow else None, default_decision=default_dec)


def _protected_targets(key):
	"""Canonical names of the master-only files of one registered folder."""
	row = home.PROJECTS.rows[key]
	files = list(row.get("protected_files", guarded.PROTECTED_FILES))
	if row.get("handover"):
		files.append(row["handover"])
	return {PC.path_key(os.path.realpath(os.path.join(row["folder"], p))) for p in files}


def _agent_project(data):
	"""Registered project of the agent behind a tool call: SESSION_MASTER_PROJECT_ID, else the project of the registry entry of the
	hook's agent id; None for the session itself or an agent without a single registered project."""
	if home.PROJECTS.selected:
		return home.PROJECTS.selected
	aid = P.hook_agent_id(data)
	if not aid:
		return None
	keys = {e.get("project_id") for e in running.read_procs() if e.get("kind") == "agent" and aid in (e.get("agent_id"), e.get("agent"))}
	keys &= set(home.PROJECTS.rows)
	return keys.pop() if len(keys) == 1 else None


def _foreign_write(key, path):
	"""Reason why an agent of project KEY may not write PATH, else None. Writes into another registered project are refused; in the
	home folder an agent of an added project writes only status files and briefs. Paths outside every project stay allowed."""
	owner = home.PROJECTS.of(path)
	if owner in (None, key):
		return None
	if owner == "home":
		records = (home.TOOLING.get("status_dir", "docs/agent-status"), status_files.briefs_dir())
		if any(registry_paths.inside(registry_paths.canonical(path), registry_paths.canonical(os.path.join(home.REPO, r))) for r in records):
			return None
	return "an agent of project %s cannot write %s, which belongs to project %s." % (key, path, owner)


_WRITE_ALL = ("rm", "rmdir", "touch", "mkdir", "tee", "truncate", "unlink", "chmod")
_WRITE_LAST = ("cp", "mv", "install", "ln", "rsync")


def _shell_writes(words):
	"""Indexes of the words of one shell statement that a command writes: redirect targets, the operands of rm, touch, tee and
	similar, and the destination of cp, mv and similar."""
	out = {i for i in range(1, len(words)) if words[i - 1] in (">", ">>")}
	name = os.path.basename(words[0]).lower() if words else ""
	operands = [i for i in range(1, len(words)) if not words[i].startswith("-") and words[i] not in (">", ">>", "<")]
	if name in _WRITE_ALL:
		out.update(operands)
	elif name in _WRITE_LAST and len(operands) > 1:
		out.add(operands[-1])
	return out


def _project_shell(data, command):
	"""Check the working folder and every named path, including cd and git -C."""
	import shlex
	cwd = common._hook_cwd(data)
	agent_key = _agent_project(data)
	for stmt in re.split(r"&&|\|\||[;|\n]", command):
		try:
			words = shlex.split(re.sub(r"([<>]+)", r" \1 ", stmt))
		except ValueError:
			words = stmt.split()
		if not words:
			continue
		if words[0] == "cd" and len(words) > 1:
			cwd = os.path.realpath(os.path.join(cwd, os.path.expanduser(words[-1])))
			continue
		operands = [w.split("=", 1)[-1] for w in words]
		# Quoted filenames in a script argument are not separate shell words.
		operands.extend(re.findall(r"""["']([^"']+)["']""", stmt))
		paths = [os.path.realpath(os.path.join(cwd, os.path.expanduser(PC.posix_path(w)))) for w in operands]
		if agent_key:
			for i in sorted(_shell_writes(words)):
				foreign = _foreign_write(agent_key, paths[i])
				if foreign:
					return True, foreign
		keys = {home.PROJECTS.of(p) for p in paths + [cwd]} - {None}
		for key in sorted(keys):
			row = home.PROJECTS.rows[key]
			if key != "home":
				allowed = row.get("allowed_commands", home.CONFIG.get("allowed_commands"))
				if allowed is not None and not any(re.search(p, stmt.strip()) for p in allowed):
					return True, "command outside allowed_commands for " + key
				for i, word in enumerate(words):
					if os.path.basename(word).lower() in ("git", "git.exe"):
						if row.get("git") == "deny" or not _submod("git_guard").allowed(words[i + 1:]):
							return True, "git policy for " + key
			protected = _protected_targets(key)
			targets = {i for i, path in enumerate(paths) if guarded.protected_target(PC.path_key(path), protected)}
			if targets:
				redirect = any(0 < i < len(words) and words[i - 1] in (">", ">>") for i in targets)
				copy = "cp" in words and len(words) - 1 in targets
				if redirect or copy or guarded.WRITE_HINT_OTHER.search(stmt) or re.search(r"\b(mv|rm|unlink|truncate|touch|chmod)\b", stmt):
					return False, home.msg("blocked_protected", file=key)
			if any(re.search(p, stmt) for p in row.get("master_only_commands", [])):
				return False, home.msg("blocked_master_only", marker="")
	return False, None


def _home_git(data, command, agent):
	"""Apply the home policy after other checks. Only a single direct call can spend a permit."""
	import shlex
	denied = "BLOCKED: git policy for home"
	lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>\n")
	lexer.whitespace = " \t\r"
	lexer.whitespace_split = True
	lexer.commenters = ""
	try:
		words = list(lexer)
	except ValueError:
		return denied if re.search(r"\bgit\b", command, re.I) else None
	parts = [[]]
	for word in words:
		if re.fullmatch(r"[;&|()<>\n]+", word):
			parts.append([])
		else:
			parts[-1].append(word)
	for part in parts:
		for i, word in enumerate(part):
			if os.path.basename(PC.posix_path(word)).lower() not in ("git", "git.exe"):
				continue
			args = part[i + 1:]
			guard = _submod("git_guard")
			if guard.allowed(args, home=True):
				break
			if agent or i or len(parts) != 1 or "$(" in command or "`" in command:
				return denied
			cwd = common._hook_cwd(data)
			while args and args[0].startswith("-"):
				if args[0] in guard.GLOBAL_FLAGS:
					args.pop(0)
					continue
				if not args[0].startswith("-C"):
					return denied
				path = args.pop(0)[2:]
				if not path and args:
					path = args.pop(0)
				if re.search(r"[$*?\[{}]", path):
					return denied
				cwd = os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))
			if not args or args[0] not in ("commit", "push") or not home.under(cwd, home.REPO):
				return denied
			return None if git_gate.consume(args[0], data.get("session_id")) else denied
	return None


def _hook_builtin_reason(data):
	"""Check all other restrictions before consuming a one-shot Git permit."""
	agent = P.hook_agent_id(data) or P.transcript_agent_id(str(data.get("transcript_path") or ""))
	reason = _tool_restriction(data, agent)
	if reason or data.get("tool_name") != "Bash" or not git_gate.enabled():
		return reason
	cmd = (data.get("tool_input") or {}).get("command", "")
	try:
		agent = agent or data.get("agent_id") or data.get("agentId")
		if agent and re.search(r"\bmaster\.py\b.*\bgit-gate\b", cmd):
			return "BLOCKED (agent): only the master can open the Git gate."
		return _home_git(data, cmd, agent)
	except Exception:
		return "BLOCKED: cannot verify home Git policy"


def _tool_restriction(data, agent):
	"""Reason why the built-in rules block this tool call (protected files, file locks, master-only commands), else None."""
	tool = data.get("tool_name", "")
	inp = data.get("tool_input", {}) or {}
	if agent:
		handover_path = PC.path_key(os.path.join(home.REPO, handover.HANDOVER))
		path = inp.get("file_path") or inp.get("notebook_path") or ""
		cmd = inp.get("command") or ""
		preview = re.fullmatch(r"\s*[^;&|<>\n]+\bmaster\.py[\"']?\s+handover-refresh\s+--preview\s*", cmd)
		if ((tool in ("Edit", "Write", "MultiEdit", "NotebookEdit") and path
		     and PC.path_key(os.path.join(home.REPO, PC.posix_path(path))) == handover_path)
		    or (tool == "Bash" and (guarded.writes_protected(cmd, (handover.HANDOVER,))
		        or re.search(r"\bmaster\.py\b[\"']?\s+handover-refresh\b", cmd)
		        and not preview))):
			return "BLOCKED (master lock): only the master session can refresh or edit the handover."
	reason = None
	if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch"):
		paths = common._edit_paths(data) if home.PROJECTS else [inp.get("file_path", "") or inp.get("notebook_path", "")]
		agent_key = _agent_project(data) if home.PROJECTS else None
		for path in paths:
			if not path:
				continue
			foreign = _foreign_write(agent_key, path) if agent_key else None
			if foreign:	# before the file lock: unlocking cannot make a foreign project writable
				return "BLOCKED: " + foreign
			rp = file_locks.norm_lock_path(path)
			flocks = file_locks.read_file_locks(prune=True)
			fl = flocks.get(rp)
			me_fl = processes.session_pid()
			hook_sid = str(data.get("session_id") or "")
			if fl:
				diff_sid = bool(fl.get("session_id") and hook_sid and fl["session_id"] != hook_sid)
				diff_pid = bool(fl.get("pid") and me_fl and fl["pid"] != me_fl)
				if diff_sid or diff_pid or not common._hook_agent_owns(data, fl):
					return f"BLOCKED (file lock): {rp} is claimed by {fl.get('owner')} (pid {fl.get('pid')}). Coordinate via master.py post or unlock-files."
			protected = guarded.protected_target(PC.path_key(path), _protected_targets(home.PROJECTS.of(path) or "home")) if home.PROJECTS else guarded.is_protected_path(path)
			if protected:
				reason = f"{path} is written only by the master session"
	elif tool == "Bash":
		cmd = inp.get("command", "")
		if home.PROJECTS:
			deny, reason = _project_shell(data, cmd)
			if deny:
				return "BLOCKED: " + reason
		if not home.PROJECTS and guarded.writes_protected(cmd):
			reason = home.msg("blocked_protected", file=next((p for p in guarded.PROTECTED_FILES if p in cmd), guarded.PROTECTED_FILES[0]))
		elif guarded.MAIN_CACHE_TOOLS and guarded.MAIN_CACHE_TOOLS.search(cmd) and not (guarded.PRIVATE_MARKER and guarded.PRIVATE_MARKER in cmd):
			custom = "blocked_master_only" in (home.CONFIG.get("messages") or {})
			reason = home.msg("blocked_master_only", marker=guarded.PRIVATE_MARKER) + (
				f" (allowed with {guarded.PRIVATE_MARKER} = your own build folder)" if guarded.PRIVATE_MARKER and not custom else "")
		if not reason and (home.CONFIG.get("machine") or {}).get("heavy_commands"):
			try:
				busy = _submod("machine_runs").hook_reason(cmd)
			except Exception:
				busy = None
			if busy:
				return busy
	if not reason:
		return None
	if home.PROJECTS and (P.hook_agent_id(data) or os.environ.get("SESSION_MASTER_PROJECT_ID")):
		return "BLOCKED (agent): " + reason
	me = processes.session_pid()
	try:
		owner = master_lock.master_blocks(me, session_id=data.get("session_id"))
	except OSError as ex:	# no answer is not a permission
		owner = "UNKNOWN (%s; retry)" % ex
	if not owner:
		return None
	return (f"BLOCKED (master lock): {reason}. Master is {owner}. Send it what you need instead. "
	        + home.msg("blocked_rules"))


def pre_tool_hook():
	"""The PreToolUse hook as the `hook` command runs it: fails open, but retries while the kit files are being replaced."""
	import io
	payload = sys.stdin.read()	# kept, so that a retry during an install sees the same payload
	for attempt in range(10):
		sys.stdin = io.StringIO(payload)
		try:
			return hook()
		except Exception:
			if attempt == 9 or not home.install_pending():	# fail open, but not while the kit files are being replaced
				return entry.fail_open("pre_tool_hook")
			time.sleep(0.3)
