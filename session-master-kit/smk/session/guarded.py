"""Protected files and the check of what a command writes."""
import fnmatch
import os
import re
import shlex

from smk.session import home
from smk.base import platform_compat as PC
from smk.ledger import host, places
from smk.project import folders
from smk.project import registry
from smk.project import settings


DEFAULT_PROTECTED = ("docs/handover.md", "docs/open-questions.md", "docs/open-tasks.md", "docs/ledger.jsonl")	# of a project without the setting


def _setting(name, default):
	"""The home's setting NAME, else DEFAULT; a wrong value is named in one warning and must not switch the guard off."""
	value = settings.checked(name, home.CONFIG.get(name))
	return default if value is None else value


PROTECTED_FILES = tuple(_setting("protected_files", DEFAULT_PROTECTED))
HANDOVER_FILE = _setting("handover_file", None)
# A project can move its ledger while retaining the template's protected_files list.
with host.read_scope(REPO=home.REPO, TOOLING=home.TOOLING):
	_ledger = home.rel_repo_path(places.ledger_path())
if _ledger != "docs/ledger.jsonl" and _ledger not in PROTECTED_FILES:
	PROTECTED_FILES += (_ledger,)
if HANDOVER_FILE and HANDOVER_FILE not in PROTECTED_FILES:
	PROTECTED_FILES += (HANDOVER_FILE,)
# Existing project configurations predate the optional improvement ledger.
_notes = home.rel_repo_path(folders.improvement_ledger(home.PROJECT_RECORD))
if _notes not in PROTECTED_FILES:
	PROTECTED_FILES += (_notes,)


def _own_lists():
	"""(lists, history folders) of every project when each has its own (`tooling.project_history`): master-only without any setting."""
	lists, histories = [], []
	record = home.PROJECT_RECORD
	if folders.history_on(record):
		for key in record.registry.rows if record.registry else ("home",):
			files, history = folders.list_places(key, record)
			lists += files.values()
			histories.append(history)
	return tuple(lists), tuple(histories)


LIST_FILES, _HISTORIES = _own_lists()
HISTORY_DIRS = {PC.path_key(p) for d in _HISTORIES for p in (d, os.path.realpath(d))}
_LIST_PLACES = registry.Places({p: registry.canonical(p) for p in LIST_FILES})
_HISTORY_PLACES = registry.Places({d: registry.canonical(d) for d in _HISTORIES})
_LIST_KEYS = {PC.path_key(p) for f in LIST_FILES for p in (f, os.path.realpath(f))}
for _file in LIST_FILES:
	if home.rel_repo_path(_file) not in PROTECTED_FILES:
		PROTECTED_FILES += (home.rel_repo_path(_file),)
# each must also compile as a group of one joined pattern, else it would take the whole guard with it
_cmds = [c for c in _setting("master_only_commands", []) if settings._is_pattern("(?:%s)" % c)]


class _AnyOf:
	"""Patterns that are searched one by one: joined into one they can clash, such as by the same name of a group."""

	def __init__(self, patterns):
		"""Compile PATTERNS."""
		self.patterns = [re.compile("(?:%s)" % p) for p in patterns]

	def search(self, text):
		"""The first match of any pattern in TEXT, else None."""
		return next(filter(None, (p.search(text) for p in self.patterns)), None)


MAIN_CACHE_TOOLS = _AnyOf(_cmds) if _cmds else None
PRIVATE_MARKER = _setting("private_marker", "")
WRITE_HINT = re.compile(r"sed\s+-i|open\([^)]*['\"][wa]|\.write|tee\s|cp\s|mv\s|python3?\s+-\s*<<")
_FD_REDIRECT = re.compile(r"\d*>&\d+|\d*>>?\s*/dev/null")


WRITE_HINT_OTHER = re.compile(r"sed\s+-i|open\([^)]*['\"][wa]|\.write|tee\s|python3?\s+-\s*<<")	# WRITE_HINT without cp / mv


def _word_key(word, cwd):
	"""The comparison key of the path WORD of a command in the folder CWD."""
	word = os.path.expanduser(PC.posix_path(word))
	return PC.path_key(word if os.path.isabs(word) else os.path.join(cwd, word))


_REMOVERS = ("rm", "mv", "unlink", "truncate", "touch", "chmod")
_BEFORE = re.compile(r"[({!]+|\w+=[^(`]*|if|elif|while|until|then|do|else")	# can stand before the command of a statement
_LAUNCHERS = ("sudo", "doas", "env", "nice", "ionice", "nohup", "exec", "eval", "command", "builtin", "time", "timeout", "xargs", "caffeinate")


def shell_words(stmt):
	"""The words of the statement STMT. `<`, `>` and a `&` outside quotes stand alone; the `&` of a redirect (`2>&1`, `&>`) is left out."""
	try:
		lexer = shlex.shlex(re.sub(r"([<>]+)", r" \1 ", stmt), posix=True, punctuation_chars="&")
		lexer.whitespace_split, lexer.commenters = True, ""
		words = list(lexer)
	except ValueError:
		return stmt.split()
	return [word for i, word in enumerate(words) if word != "&" or words[i - 1:i] not in ([">"], [">>"], ["<"]) and words[i + 1:i + 2] not in ([">"], [">>"])]


def written_words(words, removing=True):
	"""Indexes of the WORDS of a statement in which a wildcard names files that the statement writes: redirect targets and the operands of
	the writing command itself, for every part that a `&` ends. A wildcard in any other word is text (a comment, a product, a search
	pattern). REMOVING = also those of rm, mv, touch and the like, which the check of a single project never looked at."""
	if "&" in words:
		end = words.index("&")
		return written_words(words[:end], removing) | {end + 1 + i for i in written_words(words[end + 1:], removing)}
	found = {i for i in range(1, len(words)) if words[i - 1] in (">", ">>")}
	names = [os.path.basename(re.split(r"[({!`]", word)[-1]).lower() for word in words]
	start = next((i for i, word in enumerate(words) if not _BEFORE.fullmatch(word)), len(words))
	if names[start:] and names[start] in _LAUNCHERS:
		start = next((i for i, name in enumerate(names) if i > start and name in ("sed", "tee", "cp", *_REMOVERS)), len(words))
	name = names[start] if names[start:] else ""
	operands = [i for i in range(start + 1, len(words)) if words[i] and words[i][0] not in "-<>" and words[i - 1] not in ("<", ">", ">>")]
	in_place = name == "sed" and any(re.match(r"-\w*i|--in-place", word) for word in words[start:])
	if in_place or name == "tee" or removing and name in _REMOVERS:
		return found.union(operands)
	return found.union(operands[-1:] if name in ("cp", "mv") else ())


def _writes_unnamed(stmt, cwd):
	"""True when a part of STMT writes a list or a history copy that it does not name: by wildcards, or by copying into the history folder."""
	for part in re.split(r"&&|\|\||[;|\n]", stmt):
		words = shell_words(part)
		paths = [_word_key(words[i], cwd) for i in written_words(words, removing=False)]
		if any(path in HISTORY_DIRS or protected_glob(path) for path in paths):
			return True
	return False


def _protected_spelling(stmt, cwd, files):
	"""STMT with every word that names a protected file (relative to CWD; `.`, `..`, doubled and backslash separators and case
	normalised as platform_compat decides) rewritten to the configured spelling of that file."""
	keys = {PC.path_key(os.path.join(home.REPO, p)): p for p in files}
	any_list = home.rel_repo_path(LIST_FILES[0]) if LIST_FILES else ""	# stands for a list by another path and for a file of a history copy

	def fix(m):
		"""The configured spelling for a word naming a protected file, else the word."""
		path = _word_key(m.group(0), cwd)
		return keys.get(path) or (any_list if path not in HISTORY_DIRS and _own_target(path) else m.group(0))
	return re.sub(r"[^\s'\"<>|;&()=]+", fix, stmt)


def _statement_writes_protected(stmt, files):
	"""writes_protected() for ONE statement: a copy or move writes its LAST operand only."""
	named = [p for p in files if p in stmt]
	if not named:
		return False
	if WRITE_HINT_OTHER.search(stmt):
		return True
	if WRITE_HINT.search(stmt):	# only cp / mv: the file counts when it is the destination
		return stmt.split()[-1].strip("'\"") in named
	plain = _FD_REDIRECT.sub(" ", stmt)
	return any(re.search(r">>?\s*['\"]?\S*" + re.escape(p), plain) for p in named)


def writes_protected(cmd, protected=None):
	"""True when shell command CMD names a protected file and looks like writing it: an output redirect INTO the file (fd redirects
	such as `2>&1` and `2>/dev/null` are ignored), an editing/write idiom (WRITE_HINT) or a cp / mv with the file as destination.
	Words are compared as normalised paths (`docs/./x`, `docs//x`, a leading `cd DIR`)."""
	files = list(PROTECTED_FILES if protected is None else protected)
	cwd = home.REPO
	for stmt in (re.split(r"&&|\|\||;", cmd) if re.search(r"\bcd\s", cmd) else [cmd]):
		cd = re.match(r"\s*cd\s+['\"]?([^\s'\";&|]+)", stmt)
		if cd:
			cwd = os.path.join(cwd, PC.posix_path(cd.group(1)))
			continue
		if _statement_writes_protected(_protected_spelling(stmt, cwd, files), files):
			return True
		if protected is None and LIST_FILES and _writes_unnamed(stmt, cwd):	# single project
			return True
	return False


def _expands_to(pattern, path):
	"""True when a shell can expand PATTERN to PATH; only `**` crosses folders."""
	parts, at = path.split("/"), {0}	# the numbers of parts that the words so far can cover
	for word in pattern.split("/"):
		if word == "**":
			at = {j for i in at for j in range(i, len(parts) + 1)}
		else:
			at = {i + 1 for i in at if i < len(parts) and fnmatch.fnmatchcase(parts[i], word.replace("[^", "[!"))}
	return len(parts) in at


def protected_glob(path):
	"""True when PATH has shell wildcards (`*`, `?`, `[`) and can stand for a list, a history folder or a file the kit wrote in one."""
	if not re.search(r"[*?\[]", path):
		return False
	if any(_expands_to(path, p) for p in HISTORY_DIRS.union(_LIST_KEYS)):
		return True
	for history in HISTORY_DIRS:
		if _expands_to(os.path.dirname(path), history) and os.path.isdir(history):
			try:
				names = [PC.path_key(name) for name in os.listdir(history) if re.fullmatch(folders.HISTORY_FILE, name, re.I)]
			except OSError:	# no answer is not a permission
				return True
			if any(_expands_to(os.path.basename(path), name) for name in names):
				return True
	return False


def _own_target(path):
	"""True when PATH is a list of a project, a history folder or a file the kit writes in one, however it is spelled."""
	if not LIST_FILES and not _HISTORIES:	# nothing to compare with: the disk is not asked
		return False
	real = registry.canonical(path)
	if _LIST_PLACES.at(real) is not None or _HISTORY_PLACES.at(real) is not None:
		return True
	return bool(re.fullmatch(folders.HISTORY_FILE, os.path.basename(real), re.I)) and _HISTORY_PLACES.at(os.path.dirname(real)) is not None


def protected_places(files):
	"""What protected_target() compares with: the places of the absolute paths FILES and of the history folder of each."""
	real = {p: registry.canonical(p) for p in files}
	return registry.Places(real), registry.Places({p: registry.canonical(p + ".history") for p in {*real, *real.values()}})


def protected_target(path, protected, own=True):
	"""True when PATH is one of the files of PROTECTED (see protected_places), however it is spelled: letter case, links, a second mount
	point. A ledger and its immutable history share the same ownership boundary; so do a project's history folder and the files in it,
	which count with any PROTECTED unless OWN is False."""
	if own and _own_target(path):
		return True
	if not protected:
		return False
	files, histories = protected
	return files.at(registry.canonical(path)) is not None or histories.holder(path) is not None


def is_protected_path(path):
	"""True when PATH (any separators, relative to the project or absolute) is one of PROTECTED_FILES (see protected_target)."""
	if re.match(r"^[A-Za-z]:[\\/]", path) and not PC.is_windows():	# a drive path cannot be resolved against this project: compare the ending
		return any(PC.posix_path(path).lower().endswith("/" + p.lower()) for p in PROTECTED_FILES)
	path = os.path.expanduser(PC.posix_path(path))
	return protected_target(os.path.join(home.REPO, path), protected_places([os.path.join(home.REPO, p) for p in PROTECTED_FILES]))
