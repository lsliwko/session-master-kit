"""The PreToolUse hook."""
import fnmatch
import functools
import json
import os
import re
import sys
import time

from smk.base.binding import for_master
from smk.agents import status_files
from smk.agents import workdirs
from smk.hooks import end_by_name
from smk.hooks import entry
from smk.hooks import common
from smk.hooks import edit_paths
from smk.pluginhost import loader
from smk.session import agent_commands
from smk.session import disk_guard
from smk.session import file_locks
from smk.session import git_gate
from smk.session import git_repos
from smk.session import guarded
from smk.session import handover
from smk.session import home
from smk.session import master_lock
from smk.session import processes
from smk.session import running
from smk.session import shell_commands
from smk.session import write_places
from smk.session import work_zone
from smk.project import config as config_mod
from smk.project import folders
from smk.project import names
from smk.project import registry as registry_paths
from smk.project import settings
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.base.flat import submod as _submod


def hook():
	"""PreToolUse hook: read the payload from stdin and print a deny decision when the master lock, a file lock or a plugin blocks the call; fails open."""
	try:
		raw = json.loads(edit_paths.call_text())
	except Exception:
		return 0
	if not isinstance(raw, dict):
		return 0
	proto, data = P.normalize_hook_payload(raw)
	if edit_paths.invalid_text(data):
		return 2
	command = (data.get("tool_input") or {}).get("command")
	if home.PROJECTS:
		data["project_id"] = home.PROJECTS.on_disk(common._hook_cwd(data)) or "home"
		paths = common._edit_paths(data)
		if paths:
			data["project_id"] = home.PROJECTS.on_disk(paths[0]) or "home"
	deny, allow = [], []
	try:	# 9.10.0: plugin hook_check decisions; a deny blocks for every session, deny wins over allow
		for call in edit_paths.calls(data, home.REPO):
			denied, allowed = loader.plugin_hook_checks(call)
			deny, allow = deny + denied, allow + allowed
	except Exception:
		pass
	if deny:
		common._record_refusal(data, "Plugin check")
		return P.emit_pre_tool_result(proto, denied_reason="BLOCKED (plugin): " + "; ".join(deny))
	blocked = _hook_builtin_reason(data) or _disk_space(data) or _docs_first(data)	# last: a refused call is no search
	if blocked:
		gate = re.match(r"BLOCKED \((master lock|file lock)\)", blocked)
		common._record_refusal(data, gate[1].capitalize() if gate else "Built-in check")
		return P.emit_pre_tool_result(proto, denied_reason=blocked)
	try:
		common.record_file_write(data)
	except Exception:
		pass
	default_dec = P.shell_default(proto, data, home.CONFIG) or "allow"
	if data.get("tool_name") == "Bash" and home.CONFIG.get("index_hints", True) and isinstance(command, str) and re.search(r"\b(?:[ef]?grep|rg)\s|\.(?:claude.projects|codex.(?:archived_)?sessions)\b", command):
		try:
			from smk.search import index_use as index_use_module
			index_use = for_master(index_use_module, _submod)
			hint = index_use.hint(data)
			if hint:
				return index_use.emit_hint(proto, hint, allow, default_dec)
		except Exception:
			pass
	return P.emit_pre_tool_result(proto, allow_reason=("plugin " + "; ".join(allow)) if allow else None, default_decision=default_dec)


@functools.lru_cache(maxsize=None)	# one process answers one call
def _records(registry, key):
	"""(task and question lists, folder of the history copy) of project KEY, as the settings name them."""
	lists, history = folders.list_places(key, home.PROJECT_RECORD)
	return list(lists.values()), history


def _protected_files(key):
	"""The master-only files of one registered folder: its protected files, its handover, its task and question lists."""
	row = home.PROJECTS.rows[key]
	files = list(row.get("protected_files", guarded.PROTECTED_FILES if key == "home" else guarded.DEFAULT_PROTECTED)) + list(guarded.LIST_FILES)
	if row.get("handover"):
		files.append(row["handover"])
	files += _records(home.PROJECTS, key)[0]
	return [os.path.join(row["folder"], p) for p in files]


def _protected_targets(key):
	"""_protected_files(KEY) for guarded.protected_target()."""
	return guarded.protected_places(_protected_files(key))


_HISTORY_NAMES = ("history-0000.jsonl", "history-9999.jsonl")	# a name with an unknown part that fits one of them can be a history file


class _Caller:
	"""The session or agent behind a tool call, for the guard between registered projects."""

	def __init__(self, data):
		"""Take the hook payload DATA."""
		self.data, self.files, self.histories = data, {}, {}

	@functools.cached_property
	def roots(self):
		"""{project: the comparable parts of its folder}."""
		return {key: write_places.comparable(shell_commands.literal(row["folder"])) for key, row in home.PROJECTS.rows.items()}

	@functools.cached_property
	def entry(self):
		"""The newest registry entry of the agent: that of the hook's agent id, else that of the started job; {} without one."""
		agent = P.hook_agent_id(self.data) or P.transcript_agent_id(str(self.data.get("transcript_path") or ""))
		names = [n for n in (agent, os.environ.get("SMK_AGENT_JOB")) if n]
		rows = [e for e in running.read_procs() if e.get("kind") == "agent"] if names else []
		return next((e for name in names for e in reversed(rows) if name in (e.get("agent_id"), e.get("agent"))), {})

	@functools.cached_property
	def key(self):
		"""Project of the agent: SESSION_MASTER_PROJECT_ID, else the one its registry entry records, also by an older name; None for a session,
		for an agent that is not registered and for one of a project that is not registered any more."""
		rows, key = home.PROJECTS.rows, home.PROJECTS.selected or (self.entry.get("project_id") or "home" if self.entry else None)
		listed = names.of(home.PROJECTS.config, rows["home"]["folder"]) if key and key not in rows else None
		key = listed.key(key) if listed and listed.find(key) else key
		return key if key in rows else None

	def owners(self, write, parts):
		"""The projects that WRITE (its comparable PARTS) changes something in."""
		keys = {key for key, root in self.roots.items() if write_places.reaches(write, parts, root, True)}
		return keys or {home.PROJECTS.on_disk(shell_commands.plain(write.path))} - {None}

	def refuses(self, write):
		"""(foreign, reason) for one write_places.Write, None when it is allowed. Foreign: it changes another project than that of the agent,
		where only its registered status file and its work folder are its own. Else it changes a file that only the master writes."""
		parts = write_places.comparable(write.path)
		keys = self.owners(write, parts)
		others = sorted(keys - {self.key}) if self.key else ()
		if others and not self.own(write):
			return True, ("an agent of project %s cannot write %s, which belongs to project %s. In another project it writes only the status file "
			              "that it is registered with." % (self.key, shell_commands.plain(write.path), others[0]))
		for key in keys or ("home",):	# the ledger of the home can lie outside every project
			files = [PC.path_key(os.path.realpath(p)).split("/") for p in _protected_files(key)]
			if (any(self.changes(write, parts, p) for p in files) or self.history(key, write, parts)
			    or guarded.protected_target(shell_commands.plain(write.path), self.protected(key))):
				return False, home.msg("blocked_protected", key, file=PC.posix_path(shell_commands.plain(write.path)))
		return None

	def changes(self, write, parts, place):
		"""True when WRITE changes the protected file PLACE or its history, also with a file that it unpacks."""
		return (write_places.reaches(write, parts, place, named=True) or write_places.reaches(write, parts, place[:-1] + [place[-1] + ".history"], True, named=True)
		        or bool(write.packed and write_places.brings(write, parts, place[:-1], re.escape(place[-1]))))

	def history(self, key, write, parts):
		"""True when WRITE changes or adds a file of the copy that project KEY has of its history (tooling.project_history), or can add one because
		nobody knows what it copies or unpacks there."""
		folder = _records(home.PROJECTS, key)[1] if home.TOOLING.get("project_history") else None
		if not folder:
			return False
		if key not in self.histories:
			try:
				names = [n for n in os.listdir(folder) if re.fullmatch(folders.HISTORY_FILE, n)] if os.path.isdir(folder) else [""]	# none yet: the folder itself
			except OSError:	# cannot be read: any file of the history can be in it
				names = list(_HISTORY_NAMES)
			self.histories[key] = write_places.comparable(shell_commands.literal(folder)), names
		place, names = self.histories[key]
		new = parts[-1] if len(parts) == len(place) + 1 and all(map(write_places.fits, place, parts)) else ""
		return (bool(re.fullmatch(folders.HISTORY_FILE, new)) or shell_commands.UNKNOWN in new and any(write_places.fits(n, new) for n in _HISTORY_NAMES)
		        or any(write_places.reaches(write, parts, place + [PC.path_key(n)] if n else place) for n in names)
		        or write_places.brings(write, parts, place, folders.HISTORY_FILE, self.roots[key]) is not False)

	def protected(self, key):
		"""_protected_targets(KEY), found once per call."""
		if key not in self.files:
			self.files[key] = _protected_targets(key)
		return self.files[key]

	def own(self, write):
		"""True when WRITE changes nothing but the registered status file of the agent, or something in the work folder of its job."""
		return self.scratch(write.path) or self.status_file(shell_commands.plain(write.path))

	def scratch(self, path):
		"""True when PATH lies in the work folder of the agent's job, or of the started job that the agent helps."""
		path = shell_commands.plain(path)
		return workdirs.in_own_work(path, os.environ.get("SMK_AGENT_JOB")) or workdirs.in_own_work(path, self.entry.get("agent"))

	def status_file(self, path):
		"""True when PATH is the status file that the agent is registered with, in the status folder of a project. A link in its place leads
		elsewhere and does not count."""
		try:
			own = status_files.status_abspath(self.entry, strict=True)
			if not own:
				return False
			place = os.path.join(registry_paths.canonical(os.path.dirname(own)), os.path.basename(own))
			dirs = [registry_paths.canonical(status_files.status_dir(key)) for key in self.roots]
		except (KitError, ValueError):
			return False
		return os.path.dirname(place) in dirs and PC.path_key(place) == PC.path_key(registry_paths.canonical(path))


_EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch")


def _git_calls(commands):
	"""(command, its words, whether git_guard allows it to an agent, and at the home) for every call of git among COMMANDS. A call that gets
	all its words from a list (xargs git) is not allowed."""
	guard, out = _submod("git_guard"), []
	for command in commands:
		if command.name == "git" and not command.remote:
			words = [shell_commands.plain(w) for w in command.words[1:]]
			known = bool(words) or not command.extended
			out.append((command, words, known and guard.allowed(words), known and guard.allowed(words, home=True)))
	return out


def _repository_places():
	"""A separate lookup for Git writes only, including a home without registered projects."""
	roots = {}
	projects = home.PROJECTS.rows if home.PROJECTS else {}
	for key, row in {**projects, "home": home.CONFIG}.items():
		entries = row.get("repos", [])
		if not isinstance(entries, list):
			raise KitError("repos must be a list for " + key)
		for i, entry in enumerate(entries):
			roots[key, i] = os.path.normcase(registry_paths.repository_path(home.PROJECT, entry))
	return registry_paths.Places(roots)


def _project_git(caller, commands):
	"""Why one of COMMANDS may not run git in the project that it works in or names a path of, else None."""
	extra = None
	for command, words, reads, _ in _git_calls(commands):
		paths = [command.cwd or "/"] + [shell_commands.joined(command.cwd, w.split("=", 1)[-1]) or "/" for w in words]
		if not reads:
			try:
				extra = extra or _repository_places()
			except KitError as error:
				return "git policy: %s" % error
			if extra.keys:
				cwd, args = command.cwd, iter(words)
				for word in args:
					if word.startswith("-C"):
						cwd = shell_commands.joined(cwd, word[2:] or next(args, ""))
						if cwd:
							paths.append(cwd)
				for path in paths:
					if owner := extra.holder(path):
						return "git policy for %s: direct writes to further repositories are not allowed" % owner[0]
		if not home.PROJECTS:
			continue
		for key in sorted({home.PROJECTS.on_disk(p) for p in paths} - {None}):
			if (key != "home" or caller.key not in (None, "home")) and (home.PROJECTS.rows[key].get("git") == "deny" or not reads):
				return "git policy for %s (`git %s` is not allowed here)" % (key, next((w for w in words if not w.startswith("-") and "/" not in w), ""))
	return None


def _master_only_text(marker, key="home"):
	"""Why a master-only command of project KEY is refused; the default text also says which MARKER would allow it."""
	custom = home.own("messages.blocked_master_only", key) if key != "home" else "blocked_master_only" in (home.CONFIG.get("messages") or {})
	return home.msg("blocked_master_only", key, marker=marker) + (
		f" (allowed with {marker} = your own build folder)" if marker and not custom else "")


def _unread_scripts(command):
	"""The shell COMMAND without the reads that it joins on one line: what a master-only check searches."""
	return command if re.search(r"[\r\n]", command) else write_places.changed_pipelines(command, write_places.unless_read)


_STATEMENTS = re.compile(r"&&|\|\||[;|\n]")	# separators of shell statements
# Text after which the folder of a statement is not certain: variables, substitutions, subshells, groups, patterns, comments, here-documents,
# a path in one word with an option or behind a colon
_UNCLEAR = re.compile(r"""[$`(){*?\[#]|<<|(?<!\S)["']?-\w\S*(?:/|\.\.)|:(?:/|\.\.)""")
_BACKGROUND = re.compile(r"(?<![<>])&(?!>)")	# a single "&", not that of a redirect such as 2>&1 or &>file
# Words that run other commands or change the folder: anywhere in a statement, or as its first word
_NESTED = {"cd", "pushd", "popd", "eval", "source", "sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "cmd", "cmd.exe", "powershell", "pwsh"}
_BLOCK = {".", "then", "do"}


def _certain_folders(command, cwd):
	"""[bool]: for each statement of the shell COMMAND started in CWD, whether the folder that _project_shell follows (a plain `cd DIR`) is
	surely the one it runs in. After the first unclear statement none is certain. A `cd` that runs only when the statements before it
	succeed (`a && cd DIR`) is certain up to the end of its `&&` chain."""
	import shlex
	out, certain, chained, joint, real = [], True, False, "", registry_paths.real(cwd)
	statements, between = _STATEMENTS.split(command), _STATEMENTS.findall(command)
	for number, stmt in enumerate(statements):
		if number and not (between[number - 1] == "\n" and joint and not statements[number - 1].strip()):	# a line may end with its operator
			joint = between[number - 1]
		if chained and joint != "&&":
			certain = False
		try:
			words = shlex.split(stmt)
		except ValueError:	# a quoted text goes on in the next statement
			certain, words = False, []
		if _UNCLEAR.search(stmt) or _BACKGROUND.search(stmt) or words and words[0] in _BLOCK:
			certain = False
		if words[:1] == ["cd"] and len(words) == 2:
			folder = os.path.expanduser(words[1])
			cwd, real = os.path.normpath(os.path.join(cwd, folder)), registry_paths.real(os.path.join(real, folder))
			if (folder.startswith("-") or not os.path.isdir(cwd) or registry_paths.real(cwd) != real or joint in ("|", "||")
			    or between[number:number + 1] == ["|"]):
				certain = False
			chained = joint == "&&"
		elif any(os.path.basename(word) in _NESTED for word in words):
			certain = False
		out.append(certain)
	return out


def _without(command, numbers):
	"""COMMAND without the text of its statements NUMBERS; the separators stay."""
	between = _STATEMENTS.findall(command) + [""]
	return "".join(("" if n in numbers else stmt) + between[n] for n, stmt in enumerate(_STATEMENTS.split(command)))


def _project_shell(caller, command, commands, writes, away=None):
	"""Check every one of the WRITES of the shell COMMAND (COMMANDS: what it runs), its working folder and every named path, including cd and
	git -C. A statement outside every project counts for the project of the agent where master-only commands are concerned. The list AWAY
	receives the numbers of the statements that surely concern added projects only. Return (final, reason); a reason that is not final does
	not hold for the master."""
	refusals = [r for r in map(caller.refuses, writes) if r]
	if refusals:
		return max(refusals)
	if reason := _project_git(caller, commands):
		return True, reason
	cwd = common._hook_cwd(caller.data)
	folders_ = home.PROJECTS.places()
	certain = _certain_folders(command, cwd)
	reads_only = write_places.short_read(command)
	unread = _unread_scripts(command)
	for number, stmt in enumerate(_STATEMENTS.split(command)):
		words = guarded.shell_words(stmt)
		if not words:
			continue
		if words[0] == "cd" and len(words) > 1:
			cwd = registry_paths.real(os.path.join(cwd, os.path.expanduser(words[-1])))
			continue
		operands = [w.split("=", 1)[-1] for w in words]
		# Quoted filenames in a script argument are not separate shell words.
		operands.extend(re.findall(r"""["']([^"']+)["']""", stmt))
		paths = [registry_paths.real(os.path.join(cwd, os.path.expanduser(PC.posix_path(w)))) for w in operands]
		keys = {folders_.holder(p) for p in {*paths, cwd}} - {None}
		owners = keys or {caller.key} - {None}
		if away is not None and certain[number] and owners and "home" not in owners:
			away.append(number)
		for key in sorted(keys):
			row = home.PROJECTS.rows[key]
			if key != "home":
				allowed = row.get("allowed_commands", home.CONFIG.get("allowed_commands"))
				if allowed is not None and not any(re.search(p, stmt.strip()) for p in allowed):
					return True, "command outside allowed_commands for " + key
			if guarded.WRITE_HINT_OTHER.search(stmt) or re.search(r"\b(mv|rm|unlink|truncate|touch|chmod)\b", stmt):
				written = range(len(paths))
			else:	# a redirect or a copy writes one word
				written = [i for i in range(1, len(words)) if words[i - 1] in (">", ">>") or "cp" in words and i == len(words) - 1]
			if written:	# only then: the comparison reads the disk
				protected = caller.protected(key)
				wild = guarded.written_words(words)
				path = next((paths[i] for i in written if guarded.protected_target(paths[i], protected)
				             or i in wild and guarded.protected_glob(PC.path_key(paths[i]))), None)
				if path:
					return False, home.msg("blocked_protected", key, file=PC.posix_path(path))
		for key in sorted(owners):
			if not reads_only and any(re.search(p, stmt) and re.search(p, unread) for p in home.PROJECTS.rows[key].get("master_only_commands", [])):
				marker = home.own("private_marker", key)
				if not (marker and marker in command):
					return False, _master_only_text(marker, key)
	return False, None


def _git_reason(command, args, agent):
	"""Why the git call with the words ARGS of the shell COMMAND is refused, as a text for the refusal."""
	name = next((a for a in args if not a.startswith("-") and "/" not in a and "~" not in a), "")
	if agent:
		return "agents may only read; `git %s` is not a plain read" % name if name else "agents may only read with git"
	bare = re.sub(r"'[^']*'|" + r'"[^"]*"', "", command)
	if "~" in bare:
		return "~ is not allowed, write the full path"
	if sign := re.search(r"[;&|<>()$`\\*?\n]", bare):
		return "%r is not allowed: one plain git command per call" % sign[0]
	return "`git %s` in this form is not allowed" % name


def _home_git(data, command, agent):
	"""Apply the home policy to every call of git that COMMAND makes, after other checks. Only a single direct call can spend a permit."""
	denied, guard = "BLOCKED: git policy for home%s. Ask the master with master.py post.", _submod("git_guard")
	commands = shell_commands.read(command, common._hook_cwd(data), os.environ)
	calls = [(c, words) for c, words, _, reads in _git_calls(commands) if not reads]
	if not calls:
		return None
	allowed, why = (False, None) if agent else git_repos.check(command, data.get("session_id"))
	if allowed:
		return None
	call, args = calls[0]
	wrong = why or git_repos.problem()
	denied %= " (git_write_repos: %s)" % wrong if wrong else " (%s)" % _git_reason(command, args, agent)
	if (agent or len(commands) != 1 or call.writes or call.reads or call.text or "$(" in command or "`" in command
	    or not re.match(r"\s*['\"]?(?:[\w.:/\\-]*[/\\])?git(?:\.exe)?['\"]?\s", command, re.I) or re.search(r"[;&|()]\s*$", command)):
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
		if re.search(r"[$*?\[{}%s]" % shell_commands.UNKNOWN, path):
			return denied
		cwd = os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))
	if not args or args[0] not in ("commit", "push") or not home.under(cwd, home.REPO):
		return denied
	if why := git_gate.why_not(args):
		return denied if wrong else "BLOCKED: git policy for home (%s). Ask the master with master.py post." % why
	return None if git_gate.consume(args, data.get("session_id")) else denied


def _disk_space(data):
	"""Why the disk guard refuses a shell command, else None."""
	if data.get("tool_name") != "Bash":
		return None
	def default():
		"""The project of the calling agent, else that of the call."""
		return (_Caller(data).key if home.PROJECTS else None) or data.get("project_id") or "home"
	return disk_guard.shell(home.PROJECT_RECORD, (data.get("tool_input") or {}).get("command", ""), common._hook_cwd(data), default)


def _docs_first(data):
	"""Why the rule "agents read the docs first" (smk/session/docs_first.py) refuses the call, else None; a failing check lets it go on."""
	try:
		if not home.CONFIG.get("docs_first"):
			return None
		from smk.search import paths as search_paths
		from smk.session import docs_first
		return docs_first.refusal(P, data, common._edit_paths(data), common._hook_cwd(data),
		                                     lambda path: _Caller(data).scratch(shell_commands.literal(path)),
		                                     search_paths.indexes)
	except Exception:
		from smk.hooks.entry import fail_open
		fail_open("docs_first")
		return None


def _changes_buttons(words):
	"""True when the unquoted command WORDS calls master.py with `--action`, or with the subcommand q-action behind master.py or a variable
	for it, options (each with at most one value) between them. In doubt True. One pass: a long command cannot stall the hook."""
	master = re.search(r"\bmaster\.py\b", words)
	if not master:
		return False
	if re.compile(r"\s--action\b").search(words, master.end()):
		return True
	# What the last part can be: "head" (master.py or a variable), "option" or "value" (of an option). A comma parts words, but a part
	# behind a comma may also still belong to the option or value before it, so several can hold at once.
	states, parts = set(), re.split(r"([\s,]+)", words)
	for gap, part in zip([""] + parts[1::2], parts[::2]):
		if states and re.match(r"q-action\b", part):
			return True
		now = states & {"option", "value"} if not gap.strip(",") else set()
		if states and part.startswith("-"):
			now.add("option")
		elif "option" in states:
			now.add("value")
		if re.search(r"\bmaster\.py$|\$(\{?\w+\}?|@)$", part):
			now.add("head")
		states = now
	return False


def _whitelisted(data):
	"""(allowed, note) for the shell call DATA: allowed when the claimed master makes it and the whole command fits an expression of the home
	setting `guard_whitelist`; NOTE names what is wrong with the setting, for the refusal."""
	if data.get("tool_name") != "Bash" or write_places.is_agent(data):
		return False, ""
	entries = git_repos.listed("guard_whitelist")
	if not isinstance(entries, list):
		return False, "" if entries is None else " guard_whitelist counts for nothing: expected a list of regular expressions."
	command = str((data.get("tool_input") or {}).get("command", "")).strip()
	good = [e for e in entries if isinstance(e, str) and settings._is_pattern(e)]
	broken = ", ".join(repr(e)[:60] for e in entries if e not in good)
	note = " guard_whitelist: no regular expression, counts for nothing: %s." % broken if broken else ""
	if not any(re.fullmatch(e, command) for e in good):
		return False, note
	try:
		with git_gate.master_only("A whitelisted command", session_id=data.get("session_id")):
			return True, ""
	except (KitError, OSError):	# no answer is not a permission
		return False, note


def _hook_builtin_reason(data):
	"""Why the built-in checks refuse the call, else None. A command of `guard_whitelist` is checked again without the refusals it opens."""
	reason = _builtin_reason(data)
	allowed, note = _whitelisted(data) if reason else (False, "")
	return _builtin_reason(data, True) if allowed else reason and reason + note


def _builtin_reason(data, listed=False):
	"""Check all other restrictions before consuming a one-shot Git permit. LISTED: the user allows the master this command, so the work zone,
	the command and git policies and the heavy runs do not refuse it; the master lock and the check for a moved folder still do."""
	agent = P.hook_agent_id(data) or P.transcript_agent_id(str(data.get("transcript_path") or ""))
	try:
		reason = _tool_restriction(data, agent, listed) or _moved_folder(data)
	except UnicodeError:	# pre_tool_hook names text that is not valid
		raise
	except Exception as ex:	# for an agent no answer is not a permission; the master must stay able to repair the kit
		if home.install_pending() or not (agent or write_places.is_agent(data)):
			raise
		return "BLOCKED (agent): the write check failed on this call (%s): report it to the master." % type(ex).__name__
	words = re.sub(r"\\\n|[\"'\\]", "", str((data.get("tool_input") or {}).get("command", "")))	# quoting does not hide a word
	if not reason and data.get("tool_name") == "Bash" and (agent or data.get("agent_id") or data.get("agentId")) and _changes_buttons(words):
		return "BLOCKED (agent): only the master attaches, changes or removes script buttons of a question. Ask it with master.py post."
	# a sub-agent is named by the host. A started agent is known by its variables: master.py checks them too, but a command can take
	# them away (`env -u`, `unset`) before it starts master.py
	if not reason and data.get("tool_name") == "Bash" and (agent or data.get("agent_id") or data.get("agentId") or agent_commands.started_agent()):
		commands = shell_commands.read(str((data.get("tool_input") or {}).get("command", "")), common._hook_cwd(data), os.environ)
		if name := _master_command(data, commands):
			return agent_commands.text(name)
	if reason or listed or data.get("tool_name") != "Bash" or not git_gate.enabled():
		return reason
	cmd = (data.get("tool_input") or {}).get("command", "")
	try:
		agent = agent or data.get("agent_id") or data.get("agentId")
		if agent and re.search(r"\bmaster\.py\b.*\bgit-gate\b", cmd):
			return "BLOCKED (agent): only the master can open the Git gate. Ask it with master.py post."
		return _home_git(data, cmd, agent)
	except Exception:
		return "BLOCKED: cannot verify home Git policy. Try again; if it stays, report it to the master."


def _moved_folder(data):
	"""Reason to block a tool call that can write while a link of a registered folder is changed: the checks before this one compared
	the path as it is now with the folders as they were when the hook started. Also blocks the master; the next call finds the new folder."""
	if home.PROJECTS and data.get("tool_name") in (*_EDIT_TOOLS, "Bash") and registry_paths.moved(home.PROJECTS.configured):
		return "BLOCKED: a project folder was changed during this check. Try again."
	return None


def _git_values(text):
	"""The fields of the settings text TEXT that no agent changes: (`git_write_repos`, `guard_whitelist`, {(project, field): value}); None when it is not a settings object."""
	try:
		data = config_mod.json5_loads(text.lstrip("\ufeff"))
		return data.get("git_write_repos"), data.get("guard_whitelist"), {(k, name): v[name] for k, v in [("", data), *(data.get("projects") or {}).items()] if isinstance(v, dict)
		                                     for name in ("git", "repos", "finish_steps") if name in v}
	except Exception:
		return None


def _edited(text, data):
	"""TEXT as the edit of the tool call DATA leaves it (line ends as LF), None when that cannot be computed."""
	tool, inp = data.get("tool_name"), data.get("tool_input") or {}
	text = text.replace("\r\n", "\n")
	if tool == "Write":
		new = inp.get("content")
		return new if isinstance(new, str) else None
	if tool not in ("Edit", "MultiEdit"):
		return None
	for edit in inp.get("edits") or [inp]:
		old, new = edit.get("old_string"), edit.get("new_string")
		if not old or not isinstance(old, str) or not isinstance(new, str) or old.replace("\r\n", "\n") not in text:
			return None
		text = text.replace(old.replace("\r\n", "\n"), new.replace("\r\n", "\n"), -1 if edit.get("replace_all") else 1)
	return text


def _only_reads(cmd, cwd):
	"""True when the shell command CMD, started in CWD, is sure to only read."""
	return write_places.plain_reads(cmd, cwd) or write_places.sure_reads(cmd)


def _literal_output(cmd):
	"""Discard inert data only for one literal redirection. Keep the destination for all path checks."""
	target = r"""(?:[a-zA-Z0-9_./-]+|'[a-zA-Z0-9_./ -]+'|"[a-zA-Z0-9_./ -]+")"""
	doc = re.fullmatch(r"[ \t]*cat[ \t]+(>>?[ \t]*" + target + r")[ \t]+<<'(\w+)'[ \t]*\n(.*)\n\2\n?", cmd, re.S)
	if doc and doc[2] not in doc[3].split("\n"):
		return "cat " + doc[1]
	line = re.fullmatch(r"[ \t]*(?:echo|printf)[ \t]+'[^'\n]*'[ \t]*(>>?[ \t]*" + target + r")[ \t]*\n?", cmd)
	return "echo " + line[1] if line else cmd


def _writes_git_setting(data, cmd, commands, writes):
	"""True when a sub-agent's tool call may change a `git` field of a settings file of the home: an edit that changes one or whose result
	cannot be computed, or a shell command that names the file and is not sure to only read."""
	# every name the settings may have, not only the files in use: a new file would be loaded by the next call
	folders = (os.path.join(home.REPO, home.P.default_project_dir()), home.KIT_DIR, os.path.dirname(home.config_paths()[-1]))
	files = {os.path.realpath(os.path.join(folder, name)) for folder in folders for name in home.P.CONFIG_NAMES}
	folded = {p.casefold() for p in files}	# some disks do not tell letter cases apart
	if data.get("tool_name") == "Bash":
		cwd = common._hook_cwd(data)
		left = write_places.may_run(_literal_output(cmd), cwd)
		commands = commands if left == cmd else shell_commands.read(left, cwd, os.environ)
		named = write_places.changed_pipelines(left, write_places.quiet_patterns)
		return (write_places.writes_to(writes, files, home.REPO)
		        or (write_places.names_file(named, commands, cwd, files, home.REPO) or write_places.expands_to(commands, cwd, files))
		        and not _only_reads(write_places.unrolled(cmd), cwd))
	for path in (os.path.realpath(p) for p in common._edit_paths(data)):
		if path.casefold() not in folded:
			continue
		if not os.path.exists(path):
			return True
		with open(path, encoding="utf-8", errors="replace") as stream:
			old = stream.read()
		new = _edited(old, data)
		if new is None or _git_values(new) != _git_values(old):
			return True
	return False


def _master_command(data, commands):
	"""The first master-only command that one of COMMANDS runs with the installed master.py, else None."""
	mine = os.path.realpath(os.path.join(home.KIT_DIR, "master.py"))
	for command in commands:
		raw = command.words
		if raw and len(raw[0].split()) > 1:	# `M="python3 master.py"; $M ...`: bash splits the value into words
			raw = raw[0].split() + raw[1:]
		words = [shell_commands.plain(w) for w in raw]
		at = next((i for i, w in enumerate(raw) if _may_be_master(w)), None)
		if command.remote or at is None or not (at == 0 or os.path.basename(words[0]).lower().startswith("py")):
			continue
		place = os.path.join(command.cwd or common._hook_cwd(data), os.path.expanduser(words[at]))
		if shell_commands.UNKNOWN not in raw[at]:
			place = os.path.join(os.path.dirname(place), "master.py")	# a pattern stands for the file name
			if os.path.realpath(place) != mine:
				continue	# another copy of the kit, such as that of a test
		if at + 1 >= len(words):
			if command.fed:	# xargs gives the command name
				return "COMMAND"
			continue
		name, rest = words[at + 1], words[at + 2:]
		if shell_commands.UNKNOWN in name:
			return "COMMAND"
		for one in name[1:-1].split(",") if name[:1] == "{" and name[-1:] == "}" else [name]:	# the values of a loop variable
			if not agent_commands.allowed(one, rest):
				return one
	return None


def _may_be_master(word):
	"""True for a shell WORD, quoted characters still marked, that names a file master.py: by its name or a pattern of it."""
	name = os.path.basename(word)
	return shell_commands.plain(name) == "master.py" or "." in name and fnmatch.fnmatchcase("master.py", name)


def _is_master(data):
	"""True when the tool call DATA comes from the session that holds the master lock."""
	lock = master_lock.read_lock()
	sid = str(data.get("session_id") or "")
	return bool(lock and sid and str(lock.get("session_id") or "") == sid)


def _tool_restriction(data, agent, listed=False):
	"""Reason why the built-in rules block this tool call (protected files, file locks, master-only commands), else None."""
	tool = data.get("tool_name", "")
	inp = data.get("tool_input", {}) or {}
	if agent:
		handover_places = guarded.protected_places([os.path.join(home.REPO, handover.HANDOVER)])
		path = inp.get("file_path") or inp.get("notebook_path") or ""
		cmd = inp.get("command") or ""
		preview = re.fullmatch(r"\s*[^;&|<>\n]+\bmaster\.py[\"']?\s+handover-refresh\s+--preview\s*", cmd)
		if ((tool in ("Edit", "Write", "MultiEdit", "NotebookEdit") and path
		     and guarded.protected_target(os.path.join(home.REPO, PC.posix_path(path)), handover_places, own=False))
		    or (tool == "Bash" and (guarded.writes_protected(cmd, (handover.HANDOVER,))
		        or re.search(r"\bmaster\.py\b[\"']?\s+handover-refresh\b", cmd)
		        and not preview))):
			return "BLOCKED (master lock): only the master session can refresh or edit the handover."
	reason = None
	checked = write_places.is_agent(data)
	cmd = inp.get("command", "").replace("\0", "") if tool == "Bash" else ""
	master = not checked and _is_master(data)
	commands = shell_commands.read(cmd, common._hook_cwd(data), os.environ) if cmd and (checked or master or home.PROJECTS or home.CONFIG.get("repos")) else []
	if checked and end_by_name.refused(data, commands):
		return "BLOCKED (agent): " + end_by_name.REASON
	writes = write_places.shell_writes(commands)
	if checked and _writes_git_setting(data, cmd, commands, writes):
		cause = ("this command names a settings file and is not a plain read (only reads such as cat, head and grep, without command substitutions, loops, brace lists, or variables and patterns that could add an option), so it counts as a change of the git setting"
		         if tool == "Bash" and not any(os.path.basename(w.path) in home.P.CONFIG_NAMES for w in writes)
		         else "only the user can change the git setting, in the dashboard")
		return ("BLOCKED (agent): " + cause + ". A sub-agent may only read a settings file of the "
		        "kit from the shell, and edit it where the result can be checked: report your wish to the master.")
	edited = ((common._edit_paths(data) or [inp.get("file_path", "") or inp.get("notebook_path", "")]) if tool in _EDIT_TOOLS else [])
	edited = [os.path.join(common._hook_cwd(data), p) for p in edited if p]
	if not listed and (misplaced := work_zone.refusal(writes, commands, edited, checked, master)):
		return ("BLOCKED (agent): " if checked else "BLOCKED (master): ") + misplaced
	caller = _Caller(data) if home.PROJECTS else None
	if tool in _EDIT_TOOLS:
		paths = common._edit_paths(data) or [inp.get("file_path", "") or inp.get("notebook_path", "")]	# resolved: a relative name meets its claim
		for path in paths:
			if not path:
				continue
			refusal = caller and caller.refuses(write_places.Write(shell_commands.literal(path)))
			if refusal and refusal[0]:	# before the file lock: unlocking cannot make a foreign project writable
				return "BLOCKED: " + refusal[1]
			misplaced = checked and write_places.refused(os.path.join(common._hook_cwd(data), path))
			if misplaced and not (caller and caller.scratch(shell_commands.literal(path))):
				return "BLOCKED: " + misplaced
			rp = file_locks.norm_lock_path(path)
			try:
				flocks = file_locks.read_file_locks(prune=True)
			except (OSError, KitError) as ex:	# no answer is not a permission
				from smk.agents.registry import LEDGER
				if os.path.realpath(os.path.join(common._hook_cwd(data), path)) != os.path.realpath(LEDGER):	# the edit that can repair it
					return "BLOCKED (file lock): the claims are not known (%s), so %s is not changed. Report it to the master." % (ex, rp)
				flocks = {}
			fl = flocks.get(rp)
			if fl:
				me_fl = processes.session_pid()	# a walk over the process tree: only a claimed file needs it
				hook_sid = str(data.get("session_id") or "")
				diff_sid = bool(fl.get("session_id") and hook_sid and fl["session_id"] != hook_sid)
				diff_pid = bool(fl.get("pid") and me_fl and fl["pid"] != me_fl)
				if diff_sid or diff_pid or not common._hook_agent_owns(data, fl):
					return f"BLOCKED (file lock): {rp} is claimed by {fl.get('owner')} (pid {fl.get('pid')}). Coordinate via master.py post or unlock-files."
			if refusal or not home.PROJECTS and guarded.is_protected_path(path):
				reason = f"{path} is written only by the master session"
	elif tool == "Bash":
		cwd = common._hook_cwd(data)
		text = write_places.unread(cmd, cwd)	# the text of the line that may run: without what it only stores
		ran = write_places.may_run(cmd, cwd) if checked else ""
		if checked and write_places.permits_itself(ran):
			return "BLOCKED (agent): only the master can allow another place. Ask it with master.py post."
		if checked and (write_places.permits_itself(ran, "git-commit") or write_places.names_code(ran, "git_commit", cwd)):
			return "BLOCKED (agent): only the master can commit and push. Ask it with master.py post."
		if checked and (write_places.names_code(ran, "git-setting", cwd) or write_places.names_code(ran, "projects_panel", cwd)):
			return "BLOCKED (agent): only the user can change the git setting, in the dashboard. Ask for it with master.py post."
		home_cmd = text
		if not home.PROJECTS and "repos" in home.CONFIG and not listed:
			if reason := _project_git(None, commands):
				return "BLOCKED: " + reason
		if home.PROJECTS:
			away = []
			deny, reason = _project_shell(caller, text, commands, writes, away)
			if deny and not listed:
				return "BLOCKED: " + reason
			if away:	# the home's own patterns are not for the commands of other projects
				home_cmd = _without(text, away)
		if checked and writes and (kept := write_places.databases(writes)):
			return "BLOCKED: " + kept
		for path in write_places.shell_targets(cmd, common._hook_cwd(data)) if checked else ():
			misplaced = write_places.refused(path)
			if misplaced and not (caller and caller.scratch(shell_commands.literal(path))):
				return "BLOCKED: " + misplaced
		if not home.PROJECTS and guarded.writes_protected(text):
			reason = home.msg("blocked_protected", file=next((p for p in guarded.PROTECTED_FILES if p in text), guarded.PROTECTED_FILES[0]))
		elif not reason and guarded.MAIN_CACHE_TOOLS and guarded.MAIN_CACHE_TOOLS.search(_unread_scripts(home_cmd)) and not write_places.short_read(cmd) and not (guarded.PRIVATE_MARKER and guarded.PRIVATE_MARKER in text):
			reason = _master_only_text(guarded.PRIVATE_MARKER)
		if not reason and not listed and (home.CONFIG.get("machine") or {}).get("heavy_commands"):
			try:
				from smk.jobqueue import machine_runs
				busy = for_master(machine_runs, _submod).hook_reason(text)
			except Exception:
				busy = None
			if busy:
				return busy
	if not reason:
		return None
	if caller and (P.hook_agent_id(data) or caller.key):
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


def _from_agent(payload):
	"""True when the call with the hook input PAYLOAD may be an agent's. A part that cannot be read leaves the other signs to decide."""
	try:
		data = json.loads(payload)
		if not isinstance(data, dict):
			return False
	except ValueError:
		return False	# no call: the host sent no readable input
	if data.get("agent_id") or data.get("agentId") or any(os.environ.get(k) for k in git_gate.AGENT_ENV):
		return True
	cid, root = data.get("conversationId"), data.get("rootConversationId")
	if cid and root and cid != root:	# a host's own sub-agent: read from the raw call, so no failing part can hide it
		return True
	try:
		return write_places.is_agent(P.normalize_hook_payload(data)[1])
	except Exception:	# the sub-agent sign of the transcript name
		try:
			return bool(P.transcript_agent_id(str(data.get("transcript_path") or "")))
		except Exception:
			return True	# the caller cannot be told


def pre_tool_hook():
	"""The PreToolUse hook as the `hook` command runs it: fails open, but retries while the kit files are being replaced.
	A call whose text is not valid is blocked,
	and so is an agent's call when the checks fail while no install is pending."""
	import io
	payload = edit_paths.call_text()	# kept, so that a retry during an install sees the same payload
	for attempt in range(10):
		sys.stdin = io.StringIO(payload)
		try:
			return hook()
		except UnicodeError as ex:	# half a character in a path or command: the host replaces it, so the check would see another path
			print("BLOCKED: the call holds text that is not valid (%s). Write the text again without half characters." % ex, file=sys.stderr)
			return 2
		except Exception as ex:
			pending = home.install_pending()
			if not pending and _from_agent(payload):
				print("BLOCKED (agent): the write check failed on this call (%s): report it to the master." % type(ex).__name__, file=sys.stderr)
				return 2
			if attempt == 9 or not pending:	# fail open, but not while the kit files are being replaced
				return entry.fail_open("pre_tool_hook")
			time.sleep(0.3)
