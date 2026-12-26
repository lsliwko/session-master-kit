"""The rule "agents read the docs first" (setting `docs_first`): a sub-agent's change of a code file is refused until its session has
searched with doc-search.py or code-search.py, or opened a file of docs/. Called by smk/hooks/before_tool.py after every other check, so a
refused call counts for nothing.

What frees an agent: a search or a read of docs/ in a shell command (noted here when the call passes), or a Read / Grep of docs/ found in
the agent's own transcript (looked up only when it would be refused). One empty file per agent in <state folder>/docs-first keeps the
answer, so it survives a compaction and a resumed session. A call is refused only after a file proved that this note can be saved; no link
is followed when writing. A search counts when it is run, whatever it finds. The caller lets the call go on
when this check raises (INSTRUCTIONS.md "When a safety check cannot run")."""
import hashlib
import os
import re
import shlex

from smk.base import platform_compat as PC
from smk.project import folders
from smk.session import agent_commands, home, shell_commands, write_places

CODE_FILE = re.compile(r"(?:\.(?:java|kt|scala|sbt|py|pyw|sh|bash|zsh|command|js|mjs|cjs|ts|jsx|tsx|vue|svelte|html?|css|scss|xml|properties|sql"
                       r"|c|h|cc|cpp|hpp|cs|go|rs|rb|php|pl|ps1|bat|cmd|swift|gd|lua|dart|gradle)|(?:^|/)(?:Makefile|Dockerfile))$", re.I)
SEARCH_TOOLS = ("doc-search.py", "code-search.py")
QUERIES = {"q", "section", "outline", "def", "callers", "uses", "refs", "hier"}	# not `index` and not help
READERS = {"cat", "head", "tail", "sed", "awk", "nl", "less", "more", "bat", "grep", "egrep", "fgrep", "rg"}
FOLDER = "docs-first"	# in the state folder
# Which words of a reading command are files. PATTERNS take a pattern or script as their first operand; FLAGS are their options without a
# value; VALUES the options that take the next word. Every other short option of a pattern program leaves the files unknown.
PATTERNS = {"grep", "egrep", "fgrep", "rg", "sed", "awk"}
FLAGS = {"grep": "rRinlLHhovwxcsEFPqIaGz", "egrep": "rRinlLHhovwxcsqIaz", "fgrep": "rRinlLHhovwxcsqIaz", "rg": "inlLHhovwxcsFPqaSuNI",
         "sed": "nErsuz", "awk": ""}
VALUES = {"grep": "ABCmef", "egrep": "ABCmef", "fgrep": "ABCmef", "rg": "ABCmef", "sed": "ef", "awk": "Fvf", "head": "nc", "tail": "nc",
          "nl": "bdfhilnsvw", "less": "pPbhjkoOtTxyz", "more": "pn", "bat": "lHrm"}


def refusal(P, data, edit_paths, cwd, scratch, indexes):
	"""Why the rule refuses the tool call DATA, else None. EDIT_PATHS: the files of an edit call; CWD: where a shell command starts;
	SCRATCH(path): True for a file in the agent's own work folder; INDEXES: smk.search.paths.indexes,
	given by the caller (the search layer is above this one). A call that passes and searches or reads docs is noted."""
	if not home.CONFIG.get("docs_first"):
		return None
	tool = data.get("tool_name")
	if tool not in ("Bash", "Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch"):
		return None
	transcript = str(data.get("transcript_path") or "")
	native = P.hook_agent_id(data) or P.transcript_agent_id(transcript) or data.get("agent_id") or data.get("agentId") or ""
	if not native and not agent_commands.started_agent():
		return None	# the master and other plain sessions
	who = "%s#%s" % (data.get("session_id") or data.get("conversationId") or os.environ.get("SMK_AGENT_JOB") or "", native)
	marker = os.path.join(home.STATE, FOLDER, hashlib.sha1(who.encode("utf-8", "replace")).hexdigest()[:24])
	if os.path.exists(marker):
		return None
	if os.path.lexists(marker):
		raise OSError("the record is a link without a target")	# the check cannot run
	commands, paths = [], edit_paths
	if tool == "Bash":
		command = str((data.get("tool_input") or {}).get("command", "")).replace("\0", "")
		commands = shell_commands.read(command, cwd, os.environ)
		paths = [shell_commands.plain(w.path) for w in write_places.shell_writes(commands)]
	code = next((p for p in paths if p and _is_project_code(p) and not _in_work(p) and not scratch(p)), None)
	if code is None:
		if any(_looks_up(c, cwd) for c in commands):
			_mark(marker)
		return None
	if _read_before(P, transcript, native):
		_mark(marker)
		return None
	probe = "%s.%d" % (marker, os.getpid())
	_create(probe)	# raises when a search could not free the agent: the check does not run
	os.remove(probe)
	return _message(_search_dir(code), indexes)


def _message(folder, indexes):
	"""The refusal: every command complete, the index runs first while the project of the search has no index."""
	tool = lambda name: "python3 -I " + shlex.quote("%s/%s" % (folder, name))
	first = "" if _indexed(indexes) else "first `%s index` and `%s index` (no index yet), then " % tuple(map(tool, SEARCH_TOOLS))
	return ('BLOCKED (agent): rule "agents read the docs of their area before they change code": run %s`%s q "question"` or '
	        '`%s q "words"`, then repeat this call.' % (first, tool(SEARCH_TOOLS[0]), tool(SEARCH_TOOLS[1])))


def _indexed(indexes):
	"""True when both search indexes of the caller's project exist."""
	projects = home.PROJECTS
	key = projects.current() if projects else "home"
	rag = projects.rag if projects else folders.index_folder(home.REPO, home.STATE)
	config = projects.search_config(key) if projects else home.CONFIG
	return all(os.path.isfile(p) for p in indexes(home.REPO, config, rag, projects, key).values())


def _in_work(path):
	"""True for a file below the work folder that the agent's start names (SMK_AGENT_WORK)."""
	work = os.environ.get("SMK_AGENT_WORK")
	return bool(work) and PC.path_key(os.path.realpath(path)).startswith(PC.path_key(os.path.realpath(work)).rstrip("/") + "/")


def _mark(marker):
	"""Note that this agent has looked up; a note that cannot be written is left out."""
	try:
		_create(marker)
	except OSError:
		pass


def _create(path):
	"""Make the new empty file PATH. A linked folder or an existing entry, also a link, raises: nothing is written through a link."""
	folder = os.path.dirname(path)
	os.makedirs(folder, exist_ok=True)
	if os.path.islink(folder):
		raise OSError("the record folder is a link")
	os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666))


def _root(path):
	"""The folder of the project (the home without one) that holds PATH, else None."""
	key = home.PROJECTS.on_disk(path) if home.PROJECTS else None
	root = os.path.realpath(home.PROJECTS.rows[key]["folder"] if key else home.REPO)
	return root if PC.path_key(os.path.realpath(path)).startswith(PC.path_key(root).rstrip("/") + "/") else None


def _parts(path, root):
	"""The names of PATH below ROOT."""
	return PC.posix_path(os.path.relpath(os.path.realpath(path), root)).split("/")


def _is_project_code(path):
	"""True for a code file, outside docs/, the brief folder and .smk/, of a project that has a docs/ folder."""
	root = _root(path) if CODE_FILE.search(PC.posix_path(path)) else None
	if not root or not os.path.isdir(os.path.join(root, "docs")):
		return False
	parts = _parts(path, root)
	return parts[0] not in ("docs", ".smk") and parts[:3] != ["tools", "agents", "briefs"]


def _is_document(path):
	"""True for an existing file or folder of a project's docs/ that is not a hard rules file, a brief or a status file."""
	root = _root(path)
	if not root or not os.path.exists(path):
		return False
	parts = _parts(path, root)
	return (parts[0] == "docs" and parts[-1] != "hard-rules.md" and parts[1:2] not in (["rules"], ["agent-status"])
	        and not any("brief" in p for p in parts))


def _looks_up(command, cwd):
	"""True when the shell COMMAND is a query of a search tool or reads a document."""
	words = [shell_commands.plain(w) for w in command.words]
	if command.remote or not words:
		return False
	program = os.path.basename(words[0])
	at = next((i for i, w in enumerate(words) if os.path.basename(w) in SEARCH_TOOLS), None)
	if at is not None and (at == 0 or program.lower().startswith("py")):
		rest = words[at + 1:]
		return bool(QUERIES & set(rest)) and "--help" not in rest and "-h" not in rest
	base = command.cwd and shell_commands.plain(command.cwd) or cwd
	files = [*_operands(program, words[1:]), shell_commands.plain(command.reads)] if program in READERS else []
	return any(w and _is_document(os.path.join(base, os.path.expanduser(w))) for w in files)


def _operands(program, args):
	"""The words of ARGS that PROGRAM opens as files. In doubt none or fewer: the refusal names a search that always works."""
	files, rest, pattern, args = [], False, program in PATTERNS, iter(args)
	for word in args:
		if rest or not word.startswith("-") or word == "-":
			files.append(word)
		elif word == "--":
			rest = True
		elif word.startswith("--"):
			if word.split("=")[0] in ("--regexp", "--file"):
				pattern = False
			if "=" not in word and word != "--color":
				next(args, None)	# may take the next word
		elif not (word[1] in "ABCm" and word[2:].isdigit()):
			for at, letter in enumerate(word[1:], 1):
				if letter in VALUES.get(program, ""):
					pattern = pattern and letter not in ("f" if program == "awk" else "ef")	# the pattern came with the option
					if at == len(word) - 1:
						next(args, None)
					break
				if program in PATTERNS and letter not in FLAGS[program]:
					return []
	return files[1:] if pattern else files


def _read_before(P, transcript, native):
	"""True when the agent's own transcript holds a read of a document. No transcript: False. One that cannot be read raises."""
	paths = P.transcript_read_paths(os.path.expanduser(transcript), native) if transcript else []
	return any(path and _is_document(os.path.join(home.REPO, path)) for path in paths)


def _search_dir(path):
	"""Folder of the search tools as the refusal names them: relative at the home, the full path for another project."""
	key = home.PROJECTS.on_disk(path) if home.PROJECTS else None
	return PC.posix_path(home.KIT_DIR) if key and key != "home" else home.KIT_REL
