"""Protected files and the check of what a command writes."""
import os
import re

from smk.session import home
from smk.base import platform_compat as PC
from smk.ledger import host, places


PROTECTED_FILES = tuple(home.CONFIG.get("protected_files", ["docs/handover.md", "docs/open-questions.md", "docs/open-tasks.md", "docs/ledger.jsonl"]))
# A project can move its ledger while retaining the template's protected_files list.
with host.read_scope(REPO=home.REPO, TOOLING=home.TOOLING):
	_ledger = home.rel_repo_path(places.ledger_path())
if _ledger != "docs/ledger.jsonl" and _ledger not in PROTECTED_FILES:
	PROTECTED_FILES += (_ledger,)
if home.CONFIG.get("handover_file") and home.CONFIG["handover_file"] not in PROTECTED_FILES:
	PROTECTED_FILES += (home.CONFIG["handover_file"],)
# Existing project configurations predate the optional improvement ledger.
if "docs/master-improvement-ledger.jsonl" not in PROTECTED_FILES:
	PROTECTED_FILES += ("docs/master-improvement-ledger.jsonl",)
_cmds = home.CONFIG.get("master_only_commands", [])
MAIN_CACHE_TOOLS = re.compile("|".join("(?:%s)" % c for c in _cmds)) if _cmds else None
PRIVATE_MARKER = home.CONFIG.get("private_marker", "")
WRITE_HINT = re.compile(r"sed\s+-i|open\([^)]*['\"][wa]|\.write|tee\s|cp\s|mv\s|python3?\s+-\s*<<")
_FD_REDIRECT = re.compile(r"\d*>&\d+|\d*>>?\s*/dev/null")


WRITE_HINT_OTHER = re.compile(r"sed\s+-i|open\([^)]*['\"][wa]|\.write|tee\s|python3?\s+-\s*<<")	# WRITE_HINT without cp / mv


def _protected_spelling(stmt, cwd, files):
	"""STMT with every word that names a protected file (relative to CWD; `.`, `..`, doubled and backslash separators and case
	normalised as platform_compat decides) rewritten to the configured spelling of that file."""
	keys = {PC.path_key(os.path.join(home.REPO, p)): p for p in files}

	def fix(m):
		"""The configured spelling for a word naming a protected file, else the word."""
		w = os.path.expanduser(PC.posix_path(m.group(0)))
		return keys.get(PC.path_key(w if os.path.isabs(w) else os.path.join(cwd, w)), m.group(0))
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
	return False


def protected_target(path, targets):
	"""A ledger and its immutable history share the same ownership boundary."""
	return path in targets or any(path == p + ".history" or path.startswith(p + ".history/") for p in targets)


def is_protected_path(path):
	"""True when PATH (any separators, relative to the project or absolute) is one of PROTECTED_FILES (compared as normalised absolute paths)."""
	if re.match(r"^[A-Za-z]:[\\/]", path) and not PC.is_windows():	# a drive path cannot be resolved against this project: compare the ending
		return any(PC.posix_path(path).lower().endswith("/" + p.lower()) for p in PROTECTED_FILES)
	path = os.path.expanduser(PC.posix_path(path))
	ap = PC.path_key(os.path.join(home.REPO, path))
	return protected_target(ap, {PC.path_key(os.path.join(home.REPO, p)) for p in PROTECTED_FILES})
