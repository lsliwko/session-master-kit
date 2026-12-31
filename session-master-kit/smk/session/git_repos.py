"""Git writes of the claimed master in the further repositories that the home setting `git_write_repos` lists.

This is a gate: the command is read here, on its own and strictly, and whatever is not surely one of the allowed forms is refused."""
import os
import re

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.project import settings
from smk.session import git_gate, home

SETTING = "git_write_repos"
_SPECIAL = set(";&|<>()$`\\#*?[]{}!^~\n\r")	# outside quotes each of these can make the shell do or write something else
# variables with which git works on another repository or takes settings from the environment
_ELSEWHERE = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE", "GIT_CONFIG",
              "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")
_ADD_OPTIONS = ("-A", "--all", "-u", "--update")
_PUSHES = (["origin", "main"], ["origin", "HEAD:refs/heads/main"])
# the keys a listed repository's own config may hold: none of them starts a program or changes what add, commit or push touch
_KEYS = {"core": ("repositoryformatversion", "filemode", "bare", "logallrefupdates", "ignorecase", "precomposeunicode", "symlinks"),
         "user": ("name", "email"), "maintenance": ("auto",)}
_NAMED_KEYS = {"remote": ("url", "fetch"), "branch": ("remote", "merge", "vscode-merge-base")}	# [section "name"]
_SECTION = re.compile(r'\[([A-Za-z0-9-]+)(?:[ \t]+"([^"\\]*)")?\][ \t]*(?:[#;].*)?')
_KEY = re.compile(r"([A-Za-z][A-Za-z0-9-]*)[ \t]*(?:=[ \t]*(.*)|[#;].*)?")


def _words(command):
	"""The words of COMMAND when it is surely one simple command with plain words, else None."""
	windows = PC.is_windows()
	words, word, quote = [], None, ""
	for c in command.strip(" \t\n"):
		if c == "\0" or "\u2018" <= c <= "\u201f" or windows and c == "%":	# typographic quotes are quotes in some shells
			return None
		if quote:
			if c == quote:
				quote = ""
			elif quote == '"' and c in "$`\\":
				return None
			else:
				word.append(c)
		elif c == '"' or c == "'" and not windows:	# cmd.exe does not know single quotes
			quote, word = c, [] if word is None else word
		elif c in " \t":
			if word is not None:
				words.append("".join(word))
			word = None
		elif c in _SPECIAL or c == "'" or c == "=" and word is None:
			return None
		else:
			word = [] if word is None else word
			word.append(c)
	if quote:
		return None
	return words if word is None else words + ["".join(word)]


def _form(sub, args):
	"""True when `git SUB ARGS` is one of the allowed forms."""
	if sub == "push":
		return args in _PUSHES
	if sub == "add":
		cut = args.index("--") if "--" in args else len(args)
		return bool(args) and all(a in _ADD_OPTIONS or a != "" and not a.startswith("-") for a in args[:cut]) and all(args[cut + 1:])
	if sub != "commit":
		return False
	pairs, rest = [], iter(args)
	for option in rest:
		if option in ("-q", "--quiet"):
			continue
		value = next(rest, None)
		if option not in ("-m", "-F") or value is None or (option, value) == ("-F", "-"):
			return False
		pairs.append(option)
	return bool(pairs) and pairs.count("-F") <= 1


def _other_url(value):
	"""True when the remote address VALUE is not surely one that git handles itself (a helper is another program)."""
	return ('"' in value or "\\" in value or value.startswith("-") or re.match(r"[^/]*::", value) is not None
	        or "://" in value and not re.match(r"(?:https?|ssh|git|file)://", value))


def _config_problem(text):
	"""What in the repository config TEXT is not on the list of harmless settings, or None."""
	section, name = None, None
	for number, line in enumerate(text.split("\n"), 1):
		line = (line[:-1] if line.endswith("\r") else line).strip(" \t")
		unread = "line %d of .git/config is not one the guard can read" % number
		if "\r" in line or "\0" in line or line.endswith("\\"):
			return unread
		if not line or line[0] in "#;":
			continue
		if line[0] == "[":
			found = _SECTION.fullmatch(line)
			if not found:
				return unread
			section, name = found[1].lower(), found[2]
			continue
		found = _KEY.fullmatch(line)
		if not found or section is None:
			return unread
		key = found[1].lower()
		full = ".".join(part for part in (section, name, key) if part is not None)
		if section == "gc":
			known = key != "recentobjectshook"	# names a program
		else:
			known = key in (_KEYS if name is None else _NAMED_KEYS).get(section, ())
		if not known:
			return "the key %s in .git/config is not one of the harmless ones" % full
		if key == "url" and _other_url(found[2] or ""):
			return "the value of %s in .git/config is not a plain remote address" % full
	return None


def _repository_problem(folder):
	"""Why git in FOLDER may do more than the allowed command says, or None."""
	store = os.path.join(folder, ".git")
	if os.path.islink(store) or not os.path.isdir(store) or os.path.lexists(os.path.join(store, "commondir")):
		return "the folder does not hold its own repository"
	if os.path.lexists(os.path.join(store, "config.worktree")):
		return ".git/config.worktree exists"
	try:
		with open(os.path.join(store, "config"), encoding="utf-8-sig", newline="") as f:
			text = f.read()
		hooks = os.path.join(store, "hooks")
		for entry in sorted(os.listdir(hooks)) if os.path.lexists(hooks) else ():
			if not entry.startswith(".") and not entry.endswith(".sample"):
				return "it has the hook .git/hooks/%s" % entry
	except (OSError, UnicodeError):
		return ".git/config or .git/hooks cannot be read"
	return _config_problem(text)


def _touches(folder, other):
	"""True when FOLDER is, holds or lies in OTHER, however their names are spelled. A folder that cannot be looked at counts too."""
	try:
		for inner, outer in ((folder, other), (other, folder)):
			while True:
				if os.path.samefile(inner, outer):
					return True
				if os.path.dirname(inner) == inner:
					break
				inner = os.path.dirname(inner)
	except OSError:
		return True
	return False


def listed(name=SETTING):
	"""The value of the home setting NAME, read from the settings file of the kit folder only."""
	try:
		block = home.P.json5_load(home.config_paths()[-1])
	except Exception:
		return None
	return block.get(name) if isinstance(block, dict) else None


def problem():
	"""What is wrong with the setting, or None."""
	value = listed()
	return None if value is None else settings.HOME_CHECKS[SETTING][1](value)[1]


def check(command, session_id):
	"""(allowed, why): allowed when COMMAND is one allowed direct git call of the claimed master in a listed repository; why names what in
	that repository forbids it, else None. The caller has refused agents."""
	no = False, None
	if home.CONFIG.get("git") != "commit" or home.CONFIG.get("git_guard") in ("read-only", "deny"):
		return no
	folders = settings.checked(SETTING, listed())
	words = _words(command)
	if not folders or not words or len(words) < 4 or words[:2] != ["git", "-C"] or any(name in os.environ for name in _ELSEWHERE):
		return no
	folder, sub, args = words[2], words[3], words[4:]
	if not _form(sub, args):
		return no
	real = os.path.normcase(os.path.realpath(folder))
	entries = [os.path.normcase(os.path.normpath(os.path.expanduser(entry))) for entry in folders]
	# neither the command nor the list may reach the folder through a link (it could be changed between this check and the run)
	if os.path.normcase(os.path.normpath(folder)) != real or real not in entries:
		return no
	if _touches(real, os.path.realpath(home.REPO)):	# the home keeps its one-use permit
		return no
	if why := _repository_problem(real):
		return False, "%s: %s" % (folder, why)
	try:
		with git_gate.master_only("A git write", session_id=session_id):
			return True, None
	except KitError:
		return no
