"""Where agents may write inside a project: its docs and tools folders, the places of the folder table (smk/project/folders.py), its
code folders and its temporary folder, so that no stray file or folder appears in a repo. The master and other plain sessions are not checked.
shell_writes() lists all that a command line writes, for the guard between projects (smk/hooks/before_tool.py).

Setting `write_folders` (home: top level, added project: projects.KEY.write_folders): the code folders and files as names or patterns
relative to the project, `["src", "lib-*", "README.md"]`; `["*"]` allows everything. Without it every entry that already lies in the
project's root is allowed and only a new one there is refused. A place the user asked for: `master.py write-allow` (master only, for some
hours, kept in the state folder). Paths outside every project are not checked. A program that writes files itself is not seen."""
import collections
import contextlib
import fnmatch
import functools
import glob
import io
import itertools
import os
import re
import shlex
import time
import tokenize

from smk.base import platform_compat as PC
from smk.base.errors import KitError, UnknownProject
from smk.project import folders
from smk.project.registry import canonical, real
from smk.session import git_gate, home, locking, shell_commands

ALLOWED = "write-allowed.json"	# in the state folder: {"rows": [{project, path, until, reason, at}]}
_ALL = ("rm", "rmdir", "touch", "mkdir", "tee", "truncate", "unlink", "chmod")	# every operand is written
_LAST = ("cp", "mv", "install", "ln", "rsync")	# the last operand is written
_GONE = ("rm", "rmdir", "unlink")
_VALUE = {"mkdir": "m", "touch": "trdA", "truncate": "sr", "cp": "tS", "mv": "tS", "ln": "tS", "install": "mogtS", "rsync": "ef"}	# short options with a value
# commands that run the command behind them -> their short options with a value
_WRAPPERS = {"sudo": "ugCpRhrtUD", "env": "uCPS", "nice": "n", "nohup": "", "command": "", "builtin": "", "exec": "a", "time": "fo",
             "xargs": "ILnPEsdaJRS", "timeout": "ks"}
_KEYWORDS = ("if", "then", "elif", "else", "while", "until", "do", "{", "!")
_SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
_SEARCHES = ("grep", "egrep", "fgrep", "rg")
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n.*?(?:\n[ \t]*\2(?=\s|$)|\Z)", re.S)
_PLAIN = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.|(?<![^\s;&|()])#[^\n]*", re.S)	# quoted text, escaped characters and comments
_SIGNS = ";&|()<>\n"
_SIGN = re.compile(r"&>>?|>>\|?|>&|>\||<>|<&|<<<|<<-?|[;&|()<>\n]")
_STREAM = re.compile(r"(?<![^\s;&|()<>])\d+(?=[<>])")	# the number of a redirected stream
_ARITHMETIC = re.compile(r"\$?\(\((?:[^()]|\([^()]*\))*\)\)")
_QUOTING = re.compile(r"\\\r?\n|[\"'\\]")
_MARK = 0xF0000	# + number of an inner text: its place in a word
_HIDDEN = {ord(c): 0xE000 + i for i, c in enumerate(_SIGNS)}	# stand-ins for the shell's signs inside quotes
_SHOWN = {v: chr(k) for k, v in _HIDDEN.items()}


def is_agent(data):
	"""True when the tool call DATA comes from an agent: named by the host, by its transcript or by the variables of an agent start."""
	return bool(home.P.hook_agent_id(data) or home.P.transcript_agent_id(str(data.get("transcript_path") or "")) or data.get("agent_id")
	            or data.get("agentId") or any(os.environ.get(k) for k in git_gate.AGENT_ENV))


def _inside(path, root):
	"""True when the canonical PATH is ROOT or lies below it; letter case counts as on this system."""
	path, root = PC.path_key(path), PC.path_key(root)
	return PC.path_under(path, root, separator="/")


def _owner(path):
	"""(project key, project folder) of PATH, or (None, None) outside every project."""
	if home.PROJECTS:
		key = home.PROJECTS.on_disk(path)
		return key, key and home.PROJECTS.folder(key)
	root = canonical(home.PROJECT)
	return ("home", root) if _inside(canonical(path), root) else (None, None)


def _parts(path, root, full=None):
	"""(root, parts of PATH below it); a work copy below .claude/worktrees/NAME counts as the project itself. FULL: canonical(PATH)."""
	full, names = full or canonical(path), []
	while not _inside(full, root) and os.path.dirname(full) != full:	# ROOT under another spelling: found by its place on the disk
		with contextlib.suppress(OSError):
			if os.path.samefile(full, root):
				break
		names.insert(0, os.path.basename(full))
		full = os.path.dirname(full)
	parts = _split(os.path.join(full[len(root.rstrip(os.sep)):], *names) if _inside(full, root) else os.path.join("", *names))
	if parts[:2] == [".claude", "worktrees"] and len(parts) > 3:
		return os.path.join(root, *parts[:3]), parts[3:]
	return root, parts


def _below(parts, place):
	"""True when PARTS is PLACE (parts of a path, each may be a pattern) or lies below it."""
	return len(parts) >= len(place) and all(fnmatch.fnmatchcase(PC.path_key(a), PC.path_key(b)) for a, b in zip(parts, place))


def _permitted(parts, place):
	"""True when PARTS is the permitted PLACE or lies below it: a permit is a path, not a pattern."""
	return [PC.path_key(a) for a in parts[:len(place)]] == [PC.path_key(b) for b in place]


def _split(place):
	"""The parts of a relative path or pattern."""
	return [p for p in PC.posix_path(place).split("/") if p not in ("", ".")]


def _places(key, root):
	"""The docs and tools folders of project KEY and every place of the folder table, as parts below ROOT; one by one, most writes end at
	the first."""
	def places():
		for name in ("docs", "tools"):
			yield home.PROJECTS.place(key, name) if home.PROJECTS and key != "home" else os.path.join(root, name)
		for kind in (*folders.KINDS, *folders.TOOL_KINDS):
			try:
				place = folders.folder(key, kind, home.PROJECT_RECORD)
			except ValueError:	# a link leads out of the project: no place in it, and the other rules stay
				continue
			yield place
	for place in places():
		full = canonical(place)
		if _inside(full, root) and full != root:
			yield _parts(place, root, full)[1]


def _setting(key):
	"""The setting `write_folders` of project KEY, None when it is not set."""
	value = (home.PROJECTS.rows[key] if home.PROJECTS and key != "home" else home.CONFIG).get("write_folders")
	return value if isinstance(value, list) else None


def permits(now=None):
	"""The places allowed by the master that are still valid."""
	rows = locking.read_json(os.path.join(home.STATE, ALLOWED), {})
	rows = rows.get("rows") if isinstance(rows, dict) else None
	now = time.time() if now is None else now
	return [r for r in (rows if isinstance(rows, list) else ()) if isinstance(r, dict) and isinstance(r.get("until"), (int, float)) and r["until"] > now]


def permits_path(path):
	"""True when a valid permit of the master covers PATH."""
	key, root = _owner(path)
	if not key:
		return False
	parts = _parts(path, root)[1]
	return any(r.get("project") == key and _permitted(parts, _split(str(r.get("path")))) for r in permits())


def refused(path):
	"""The reason why an agent may not write PATH (absolute), or None. The project's temporary folder is made when PATH lies in it."""
	key, root = _owner(path)
	if not key:
		return None
	top, parts = _parts(path, root)
	if not parts or any(_below(parts, p) for p in _places(key, root)):
		return None
	if _below(parts, [folders.TEMP]):
		if _below(parts, [folders.TEMP, folders.DATABASES]):
			return _databases_text(key)
		if len(parts) > 2:	# the folder's own .gitignore is there before the first file
			with contextlib.suppress(OSError):
				folders.project_temp(top)
		return None
	setting = _setting(key)
	if os.path.lexists(os.path.join(top, parts[0])) if setting is None else any(_below(parts, _split(p)) for p in setting):
		return None
	if any(r.get("project") == key and _permitted(parts, _split(str(r.get("path")))) for r in permits()):
		return None
	rel = "/".join(parts)
	where = "a new entry in the root" if setting is None else "outside its docs, tools and code folders"
	return ("%s is %s of project %s. Agents write only into docs, tools and the code folders; temporary files go into the job's work folder, or "
	        "into %s/%s/<job>/ of the project. "
	        "If the user asked for this place, the master allows it: master.py write-allow \"%s\" \"REASON\"%s" % (
		        rel, where, key, folders.TEMP, folders.TEMP_FILES, rel, "" if key == "home" else " --project " + key))


def _databases_text(key):
	"""Why no agent writes the databases of project KEY."""
	return "%s/%s holds the databases of project %s: only the kit writes there. Put your files into the job's work folder." % (folders.TEMP, folders.DATABASES, key)


def _bare(words):
	"""The command in WORDS without what stands before it: keywords of the shell, variables, and commands that run it, such as `sudo`."""
	while words:
		name = os.path.basename(words[0]).lower()
		if words[0] in _KEYWORDS or re.match(r"\w+\+?=", words[0]):
			words = words[1:]
		elif words[0] == "function":
			words = words[2:]
		elif name in _WRAPPERS:
			words = words[1:]
			if name == "command" and words[:1] in (["-v"], ["-V"]):	# it only asks for the names
				return []
			while words and words[0].startswith("-"):
				words = words[2 if not words[0].startswith("--") and words[0][-1] in _WRAPPERS[name] else 1:]
			words = words[name == "timeout":]
		else:
			break
	return words


def _targets(words, cwd):
	"""The paths that one command (its WORDS without redirects) writes."""
	name = os.path.basename(words[0]).lower() if words else ""
	if name in _OUTPUT:
		return _outputs(name, words[1:])
	if name not in _ALL and name not in _LAST:
		return []
	operands, folder, folders_only, plain, rest = [], None, False, False, iter(words[1:])
	for word in rest:
		if plain or not word.startswith("-"):
			operands.append(word)
		elif word == "--":
			plain = True
		elif word.startswith("--"):
			option, given, value = word.partition("=")
			if option == "--target-directory":
				folder = value if given else next(rest, "")
			folders_only |= option == "--directory"
		else:
			at = next((i for i, c in enumerate(word) if i and c in _VALUE.get(name, "")), len(word))
			folders_only |= "d" in word[1:at]
			value = (word[at + 1:] or next(rest, "")) if at < len(word) else ""
			if word[at:at + 1] == "t" and name in _LAST:
				folder = value
	if name in _GONE:	# nothing changes for a name that is not there
		return [w for w in operands if os.path.lexists(os.path.join(cwd, os.path.expanduser(w)))]
	if name in _ALL or name == "install" and folders_only:
		return operands[name == "chmod":]
	if folder is None:
		if name == "ln" and len(operands) == 1:
			folder = "."
		elif len(operands) < 2 or name == "rsync" and re.match(r"[^/]*:", operands[-1]):	# the target is on another machine
			return []
		else:
			folder = operands.pop()
			if not os.path.isdir(os.path.join(cwd, os.path.expanduser(folder))):
				return [folder]
	return [os.path.join(folder, os.path.basename(s.rstrip("/"))) for s in operands]


def _cut(text):
	"""(TEXT with a mark in place of each `$(...)`, `<(...)` and backquoted text, these inner texts). Calculations `((...))` go away."""
	inner = []

	def read(at, close):
		"""Read from AT up to the sign CLOSE -> (the text with marks, the place behind it)."""
		out, depth, quoted = [], 0, False
		while at < len(text):
			char, start = text[at], at
			if char == "\\":
				at += 2
			elif char == "'" and not quoted:
				at = text.find("'", at + 1) + 1 or len(text)
			elif char == "#" and not quoted and (not at or text[at - 1] in " \t\n;&|()"):
				at = text.find("\n", at) if "\n" in text[at:] else len(text)
			elif (char == "$" or char == "(" and not quoted) and (found := _ARITHMETIC.match(text, at)):
				out.append("$0" if char == "$" else ":")
				start = at = found.end()
			elif text.startswith("$(", at) or char == "`" != close or not quoted and text.startswith(("<(", ">("), at):
				part, at = read(at + (1 if char == "`" else 2), "`" if char == "`" else ")")
				out.append("$" + chr(_MARK + len(inner)))
				inner.append(part)
				start = at
			elif char == close and not quoted and not depth:
				return "".join(out), at + 1
			else:
				quoted ^= char == '"'
				depth += (char == "(") - (char == ")") if not quoted else 0
				at += 1
			out.append(text[start:at])
		return "".join(out), at
	return read(0, "")[0], inner


def _commands(text, cwd, documents=False):
	"""Yield (words, targets of its output redirects, folder) of every simple command of the shell TEXT started in CWD, also of those in `$(...)`,
	backquotes, `sh -c` and `eval`. The folder is None when it cannot be known. DOCUMENTS: read here-documents as commands too. A text that
	cannot be read gives nothing, with DOCUMENTS itself as one word."""
	yield from _read(*_cut(text if documents else _HEREDOC.sub(r"\3\n", text)), cwd, documents)


def _read(text, inner, cwd, documents):
	"""_commands() for a TEXT with marks for the texts INNER."""
	plain = _PLAIN.sub(lambda m: "" if m.group()[0] == "#" or m.group() == "\\\n" else m.group().translate(_HIDDEN), text)
	lexer = shlex.shlex(_STREAM.sub("", plain), posix=True, punctuation_chars=_SIGNS)
	lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
	try:
		tokens = [part for token in (*lexer, ";") for part in (_SIGN.findall(token) if token and not token.strip(_SIGNS) else [token])]
	except ValueError:
		if documents:
			yield ["", _QUOTING.sub("", text)], [], cwd
		return
	words, targets, stack, pushed, before, pending = [], [], [], [], None, ""
	for token in tokens:
		if not token or token.strip(_SIGNS):
			token = token.translate(_SHOWN)
			if not pending:
				words.append(token)
			elif ">" in pending and not (pending == ">&" and re.fullmatch(r"\d+|-", token)):
				targets.append(token)
			pending = ""
		elif _bare(words)[:1] == ["[["] and "]]" not in words:	# a comparison
			words.append(token)
		elif "<" in token or ">" in token:
			pending = token
		else:
			for mark in re.findall("[\U000F0000-\U000FFFFD]", "".join(words + targets)):
				if ord(mark) - _MARK < len(inner):
					yield from _read(inner[ord(mark) - _MARK], inner, cwd, documents)
			bare = _bare(words)
			if bare or targets:
				yield bare, targets, cwd
			name = os.path.basename(bare[0]).lower() if bare else ""
			if name in _SHELLS or name == "eval":
				at = next((i for i, w in enumerate(bare) if i and (re.fullmatch(r"-\w*c\w*", w) or w[0:1] not in ("-", "+") and bare[i - 1] not in ("-o", "-O"))), 0)
				inside = " ".join(bare[1:]) if name == "eval" else bare[at + 1] if bare[at].startswith("-") and at + 1 < len(bare) else ""
				yield from _commands(inside, cwd, documents)
			elif name in ("cd", "pushd"):
				folder = next((w for w in bare[1:] if w == "-" or not w.startswith("-")), "~" if name == "cd" else "$")
				if name == "pushd":
					pushed.append(cwd)
				place = os.path.expanduser(folder)
				known = not re.search(r"[$`*?]", folder) and (cwd or os.path.isabs(place))
				before, cwd = cwd, before if folder == "-" else os.path.join(cwd or "", place) if known else None
			elif name == "popd":
				cwd = pushed.pop() if pushed else None
			if token == "(":
				stack.append(cwd)
			elif token == ")" and stack:
				cwd = stack.pop()
			words, targets, pending = [], [], ""


def shell_targets(command, cwd):
	"""Absolute paths that the shell COMMAND started in CWD writes: redirects, and the operands of cp, mv, mkdir, touch and similar. A word
	with a variable or pattern, a here-document and a command that cannot be parsed give nothing."""
	out = []
	for words, targets, folder in _commands(command, cwd):
		for name in (*targets, *_targets(words, folder or "")):
			path = os.path.expanduser(PC.posix_path(name))
			if name and not re.search(r"[$`*?\[{]", name) and (folder or os.path.isabs(path)):	# else the place cannot be known
				out.append(os.path.join(folder or "", path))
	return out


# `$(cat <<'END' ... END)`, the usual form of a long commit message: its text is data
_CAT_TEXT = re.compile(r"""\$\(cat <<(-)?[ \t]*(['"])(\w+)\2\n(?:(?!(?(1)\t*)\3\n).*\n)*(?(1)\t*)\3\n[ \t]*\)""")
# what zsh reads as a parameter with an index, also inside double quotes; the index is computed, and runs what it holds
_INDEXED = r"[#+=~^]*(?:\w+|[@*#?!$-])\["
_PIECE = re.compile(r"""(?P<blank>(?:[ \t]|\\\n|\d*>&\d(?![^ \t\n;&|<>()]))+)|(?P<comment>(?<![^ \t\n;&|])#[^\n]*)|(?P<end>\n|&&|\|\||\|&?|;)"""
                    r"""|(?P<document><<(?!<)-?)|(?P<redirect>&>>?|\d*>>?\|?|<<<|\d*<(?![<(&>]))"""
                    r"""|(?P<word>(?:'[^']*'|"(?:\\.|[^"\\`$]|\$\{\w+\}|\$(?![(\[{]|""" + _INDEXED + r"""))*"|\\.|\$\{\w+\}(?!\[)|\$\w+(?![\w\[])|\$(?![\w(\[{'"]|""" + _INDEXED + r""")"""
                    r"""|[^ \t\n;&|<>()`'"\\$])+)""", re.S)
# commands that run nothing of their words or input
_TEXT_ONLY = ("echo", "printf", "cat", "tee", "git", "grep", "egrep", "fgrep", "rg", "cd", "pushd", "popd", "pwd", "ls", "head", "tail", "wc",
              "mkdir", "touch", "date", "sleep", "true", "false", ":")
_GIT_READS = ("log", "commit", "show", "diff", "status", "grep", "add")
_OPTION_RUNNERS = ("find", "rg", "git", "sed", "nice", "printf")	# an option of these writes or runs, so no word may turn into one unseen
_PARTS = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|\$\{\w+\}|[^'"\\$]+|\$""", re.S)	# the quoted and bare parts of a word
_VARIABLE = r"\$[\w{@*#?!$=~^+-]"

_ONE_WORD = re.compile(r'''"\$(\{[A-Za-z_]\w*\}|[A-Za-z_]\w*)[^"$\[\\]*"''')	# a quoted variable that gives exactly one word


def _expansions(piece, word):
	"""(brace list or `$~`, variable or pattern that can become an option, unquoted pattern or folder sign) of the shell word PIECE, which reads WORD
	without quotes."""
	parts = _PARTS.findall(piece.replace("\\\n", ""))
	bare = "".join("$" if p.startswith("${") else "q" if p[0] in "'\"\\" else p for p in parts)	# quoted text is one plain letter
	brace = re.search(r"\{-|\{.*(?:,|\.\.).*\}", re.sub(r"\$(?!\{)", "q", bare))
	brace = brace or re.search(r"\$[#+=^]*~", bare)	# zsh reads the value as a pattern, and a pattern can run code
	quoted = any(p[0] == '"' and re.search(_VARIABLE, p) for p in parts)
	split = any(p[0] == '"' and re.search(r"\$[=@]", p) for p in parts)	# more than one word, although quoted
	variable = re.search(_VARIABLE, bare) or "$" in [p[0] for p in parts if p.startswith("${")] or quoted and word.startswith(("-", "$")) or split
	pattern = re.search(r"[*?\[]", bare) and word.startswith(("-", "*", "?", "["))
	return bool(brace), bool(variable or pattern), bool(re.search(r"[*?\[]|^[~=]", bare))


def _simple_commands(text, bodies=None, piped=None):
	"""[(words without quotes, targets of redirects, whether a variable is set)] of TEXT when it is made of simple commands, pipes, lists,
	redirects and here-documents only; None for anything else, such as brackets, `$(...)`, a brace list, `$~name`, a `$` or an unquoted here-document
	line that goes on in the next line, or a variable or pattern that can become an option of find, rg, git, sed or nice. The list BODIES
	receives (number of the command, start and end of the text, whether its end word is quoted) of every here-document, the set PIPED the numbers of
	the commands whose output the next one reads."""
	if re.search(r"\$[#+=~^]*(?:\w*|[@*#?!$-])\\\n", text):	# a name that goes on in the next line
		return None
	out, words, targets, documents, at, redirect, assigned, loose = [], [], [], [], 0, "", False, False
	piped = set() if piped is None else piped
	while at < len(text):
		found = _PIECE.match(text, at)
		if not found:
			return None
		at, kind, piece = found.end(), found.lastgroup, found[0]
		if kind in ("redirect", "document"):
			if redirect:
				return None
			redirect = piece
		elif kind == "word":
			word = "".join(shlex.split(piece.replace("\\\n", ""))) if piece.strip("\\\n") else ""
			brace, open_word, glob = _expansions(piece, word)
			if brace:
				return None
			folder = words[:1] == ["git"] and _before_subcommand(words) == ["-C"] and _ONE_WORD.fullmatch(piece)	# `git -C "$DIR"`: the value of -C
			loose = loose or open_word and not folder or glob and words[:1] == ["printf"]	# a file name can be its format
			if redirect.startswith("<<") and redirect != "<<<":
				documents.append((word, redirect == "<<-", any(c in piece for c in "'\"\\"), len(out)))
			elif redirect:
				targets += [word] if ">" in redirect else []
			elif not words and re.match(r"\w+\+?=", piece):
				assigned = True
			else:
				words.append(word)
			redirect = ""
		elif kind == "end":
			if redirect or loose and words and words[0] in _OPTION_RUNNERS:
				return None
			if words or targets:
				out.append((words, targets, assigned))
			elif assigned:
				out.append(([":"], [], True))
			if piece in ("|", "|&"):
				piped.add(len(out) - 1)
			words, targets, assigned, loose = [], [], False, False
			if piece == "\n":
				for word, tabs, quoted, owner in documents:
					end = re.compile(r"^%s%s(?:\n|\Z)" % (r"\t*" if tabs else "", re.escape(word)), re.M).search(text, at)
					if not end or not quoted and re.search(r"\\\n|`|\$[(\[{](?!\w+\})|\$" + _INDEXED, text[at:end.start()]):
						return None
					if bodies is not None:
						bodies.append((owner, at, end.start(), quoted))
					at = end.end()
				documents = []
	if redirect or documents or loose and words and words[0] in _OPTION_RUNNERS:
		return None
	if words or targets or assigned:
		out.append((words or [":"], targets, assigned))
	return out


_ADDRESS = r"(?:\d+|\$|/(?:\\.|[^/\\\n])*/)"
_PRINT_LINES = re.compile(r"%s(?:,(?:\+\d+|%s))?p" % (_ADDRESS, _ADDRESS))


def _before_subcommand(words):
	"""The WORDS of a `git` command from the first that is neither `--no-pager` nor `-C` with its value; a last `-C` stays."""
	at = 1
	while at + 1 < len(words) and words[at] in ("-C", "--no-pager"):
		at += 2 if words[at] == "-C" else 1
	return words[at:]


def _literal_path(word):
	"""True for a path that the shell takes as written and that names the same place with and without its links followed."""
	return bool(word) and not (word.startswith(("-", "+", "=")) or re.search(r"[$`*?\[~]", word) or ".." in re.split(r"[/\\]", word))


def _kit_file(word, folders, names=()):
	"""True when WORD names a file of the installed kit (one of NAMES, directly in it, when given) from each of FOLDERS, those that the command
	may run in. Neither the file nor its folder is a link: Python takes the modules of a script from the folder of the path as written."""
	if not _literal_path(word) or not (folders or os.path.isabs(word)):
		return False
	kit = os.path.realpath(home.KIT_DIR)
	for start in folders or ("",):
		path = os.path.normpath(os.path.join(start, word))
		folder = os.path.dirname(path)
		real = os.path.realpath(folder)
		if os.path.islink(path) or os.path.islink(folder):
			return False
		if not (real == kit and os.path.basename(path) in names if names else real == kit or real.startswith(kit + os.sep)):
			return False
	return True


def _folders(commands, cwd):
	"""The folders that one of COMMANDS, a line started in CWD, may run in; empty when that cannot be told."""
	folders = {cwd} if cwd else set()
	for words, _, _ in commands:
		if words[:1] == ["popd"]:
			return set()
		if words[:1] in (["cd"], ["pushd"]):
			if len(words) != 2 or not _literal_path(words[1]):	# zsh has a `cd` with two operands
				return set()
			folders |= {os.path.join(f, words[1]) for f in folders}
			if len(folders) > 64:	# every relative change doubles them
				return set()
	return folders


def _python(words):
	"""(isolated, the words after -I and -B) of a Python command, (False, []) for another one."""
	rest, isolated = words[1:], False
	if words[0] not in ("python", "python3"):
		return False, []
	while rest[:1] in (["-I"], ["-B"]):
		isolated, rest = isolated or rest[0] == "-I", rest[1:]
	return isolated, rest


def _reads_file(words, folders=()):
	"""True for a command that only reads the files that it names: diff, sed that prints lines, the kit's search tools, a compile check of the
	kit's own files. FOLDERS are those that it may run in."""
	if words[:2] == ["nice", "-n"] and len(words) > 3:
		words = words[3:]
	name, rest = words[0], words[1:]
	if name == "diff":
		return True
	if name == "sed":
		return rest[:1] == ["-n"] and len(rest) > 1 and bool(_PRINT_LINES.fullmatch(rest[1])) and not any(w.startswith("-") for w in rest[2:])
	isolated, rest = _python(words)
	if rest[:2] == ["-m", "py_compile"]:	# without -I a module of the folder takes the place of this one
		return isolated and all(_kit_file(w, folders) for w in rest[2:])
	return rest[:1] != [] and _kit_file(rest[0], folders, ("code-search.py", "doc-search.py"))


# a printf format that computes no number; no other escape, as zsh reads them before the `%`
_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?")
_TEXT_FORMAT = re.compile(r"""(?:[^%$\\]|\\[ntr\\"']|%[sbq%])*""")


def _only_text(command, reads=None, cwd=None):
	"""True when it is sure that the shell COMMAND runs nothing that it holds as text: its commands only print, search or write text, or
	only read files as READS tells (a function of a command's words and of the folders that it may run in; the line starts in CWD)."""
	try:
		commands = _simple_commands(_CAT_TEXT.sub("TEXT", command) + "\n")
	except ValueError:
		return False
	if commands is None:
		return False
	folders = _folders(commands, cwd)
	if any(words and words[0] not in _TEXT_ONLY and not (reads and reads(words, folders)) for words, _, _ in commands):
		return False
	programs = {words[0] for words, _, _ in commands if words}
	if (programs & {"git", "rg"} or programs - set(_TEXT_ONLY)) and any(assigned for _, _, assigned in commands):	# a variable can name a program that they run
		return False
	for words, targets, _ in commands:
		name, rest = words[0] if words else "", words[1:]
		if name == "printf" and any(w.startswith("-v") for w in rest):	# it sets a variable, and runs what its index holds
			return False
		if name == "printf":
			options = rest[:1] != ["--"]
			given = rest if options else rest[1:]
			# zsh computes a number from an argument: a name or an index in it runs what the parameter holds; a lone `-` ends its options
			if not all(map(_NUMBER.fullmatch, rest[1:])) and not (_TEXT_FORMAT.fullmatch(given[0]) and not (options and given[0].startswith(("-", "+")))):
				return False
		if name == "rg" and any(w.startswith("--pre") for w in rest):
			return False
		if name == "git":
			while rest[:1] in (["-C"], ["--no-pager"]):
				rest = rest[2 if rest[0] == "-C" else 1:]
			if rest[:1] == [] or rest[0] not in _GIT_READS or any(re.match(r"--op|-[A-Za-z0-9]*O", w) for w in rest if rest[0] == "grep"):
				return False
		if "git" in programs and any(re.search(r"\.git/|hooks", w) for w in targets + (rest if name == "tee" else [])):	# a hook that git runs
			return False
	return True


def _started_texts(command):
	"""The texts for a shell that COMMAND starts in other ways than as its own commands: from Python, as a here-string of a shell, from a variable
	of git, or with rg --pre."""
	for one in shell_commands.read(command, os.sep):
		if one.code:
			with contextlib.suppress(SyntaxError, ValueError, RecursionError, MemoryError):
				yield from shell_commands.started_from_python(one.code)
		if one.name in _SHELLS:
			yield one.text
		if one.name == "rg":
			yield from _values([shell_commands.plain(w) for w in one.words[1:]], "", "pre", "")
		yield from one.external


_PATH_WORD = re.compile(r"[^\s'\"`;&|<>()=,{}]+")
_PLAIN_READS = ("cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "jq", "wc", "cut", "ls", "stat", "diff", "cd", "pushd", "popd", "pwd")
_FIND_ACTS = ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls")


def _matches(path, file):
	"""True when PATH, whose parts may be patterns, names FILE."""
	parts, wanted = path.split(os.sep), file.split(os.sep)
	return len(parts) == len(wanted) and all(fnmatch.fnmatchcase(w, p) for p, w in zip(parts, wanted))


def _guessed(command, cwd):
	"""True when the folder after COMMAND, of a line started in CWD, may not be the one that shell_commands takes."""
	if command.name not in ("cd", "pushd"):
		return command.name in ("popd", "chdir")
	operands = [w for w in command.words[1:] if w == "-" or not w.startswith("-")]
	if len(operands) != 1 or shell_commands.UNKNOWN in operands[0]:
		return True
	place = os.path.expanduser(shell_commands.plain(operands[0]))
	return place.startswith(("-", "+", "=")) or bool(re.search(r"[$`*?\[~]", place))


# the quoted pattern of a grep call: the program searches for it and opens no file of that name (`-f` names a file and stays)
_GREP_PATTERN = re.compile(r"""(\b[ef]?grep(?:\s+-[A-Za-eg-z0-9]+)*)\s+(?:'[^']*'|"(?:\\.|[^"\\$`]|\$(?![({]))*")(?=[\s;|&)]|$)""")


def names_file(command, commands, cwd, files, root):
	"""True when the shell COMMAND (COMMANDS = as read, started in CWD) names one of FILES: by a path or pattern that matches it from a folder of the command,
	by its bare name in a folder below ROOT or an unknown one, by a pattern of that name when a word also names the file's folder or (not for a lone `*`) a
	folder is unknown, or as what a `find -name` below a folder that holds it looks for. After a `cd`, `pushd` or `popd` whose folder cannot be told
	(not one plain operand) the folder is unknown, and then the last parts of the file's path count too. Accepted limits: a folder change that the text does not show (a
	sourced script, code built at run time) is not seen, and in a command that names the file's folder any lone `*` counts, also in arithmetic of inline code."""
	folders = {shell_commands.plain(c.cwd) if c.cwd else None for c in commands if c.name not in ("cd", "pushd")} or {cwd}
	folders |= {os.path.normpath(f) for f in folders if f}	# the shell takes `..` as written, a link before it too
	guessed = "OLDPWD" in command or any(_guessed(c, cwd) for c in commands)
	if guessed:
		folders.add(None)
	for code in (c.code for c in commands if c.code):
		command = command.replace(code, _no_file_stars(code))
	text = os.path.expandvars(_QUOTING.sub("", _GREP_PATTERN.sub(r"\1", command)))
	text = re.sub(r"(?<!\S)-i?name\s+\S+", "", text)	# what find looks for is judged with its folders below
	words = set(_PATH_WORD.findall(text))
	ends = {os.path.basename(os.path.normpath(w)) for w in words}	# the last parts, to see a folder that is named
	for word in words:
		word = os.path.expanduser(word)
		if word.startswith(os.sep) and word.count(os.sep) == 1:	# the rest of a path that code joins: Path(folder)/"name"
			word = word[1:]
		parts = [p for p in os.path.normpath(word).split(os.sep) if p != ".."]
		ending = guessed and not os.path.isabs(word) and any(p.strip("*") for p in parts)
		for file in files:
			if ending and _matches(os.sep.join(parts), os.sep.join(file.split(os.sep)[-len(parts):])):
				return True
			place, name = os.path.split(file)
			if word == name:
				if any(f is None or (os.path.realpath(f) + os.sep).startswith(os.path.realpath(root) + os.sep) for f in folders):
					return True
			elif fnmatch.fnmatchcase(name, word) and (os.path.basename(place) in ends or word.strip("*") and None in folders):
				return True
			if any(_matches(os.path.realpath(os.path.join(f, word)), file) for f in folders if f):
				return True
	for one in commands:
		if one.name == "find":
			starts, only = shell_commands.roots(one)
			start = [os.path.realpath(os.path.join(shell_commands.plain(one.cwd or cwd), shell_commands.plain(w))) + os.sep for w in starts]
			if any((guessed or file.startswith(s)) and fnmatch.fnmatchcase(os.path.basename(file), p) for file in files for s in start for p in only or ()):
				return True
	return False


def _holds(path, file):
	"""True when PATH, whose parts may be patterns, names a folder that holds FILE. A pattern does not reach a name with a leading dot."""
	parts, wanted = path.rstrip(os.sep).split(os.sep), file.split(os.sep)
	return len(parts) < len(wanted) and all(p == w or fnmatch.fnmatchcase(w, p) and (p[:1] == "." or w[:1] != ".") for p, w in zip(parts, wanted))


def writes_to(writes, files, root):
	"""True when one of WRITES (shell_writes) reaches one of FILES: by its path or a pattern of it, or by removing or moving a folder that
	holds it (a folder below ROOT: what holds ROOT itself is judged by the other guards). FILES are compared without letter case."""
	below = os.path.realpath(root).casefold() + os.sep
	for write in writes:
		if not write.path:
			continue
		path = os.path.realpath(shell_commands.plain(write.path)).casefold()
		for file in (f.casefold() for f in files):
			if path == file or _matches(path, file) or write.whole and not write.only and path.startswith(below) and _holds(path, file):
				return True
	return False


def expands_to(commands, cwd, files):
	"""True when a word of one of COMMANDS, with the line's own variables filled in as they were read, names one of FILES: by a path or pattern
	that matches it, or as a folder of one with an index that only the running shell knows (`cat $DIR[$(id)]`)."""
	holders = {os.path.dirname(f) for f in files}
	for one in commands:
		start = shell_commands.plain(one.cwd) if one.cwd else cwd
		for word in one.words[1:]:
			at = word.find("[")
			if at > 0 and shell_commands.UNKNOWN in word[at:] and os.path.realpath(os.path.join(start or "", word[:at])) in holders:
				return True
			if os.sep in word and start and any(_matches(os.path.realpath(os.path.join(start, word)), f) for f in files):
				return True
	return False


def _plain_read(words, folders):
	"""True for a program of the short list of plain reads, one that _reads_file() knows, `find` without an action, a `git` command that
	only reads, or one of the kit's own commands."""
	if words[:2] == ["nice", "-n"] and len(words) > 3:
		words = words[3:]
	name, rest = words[0], words[1:]
	if name in _PLAIN_READS:
		return not (name == "rg" and any(w.startswith(("--pre", "--hostname-bin")) for w in rest))
	if name == "find":
		return not set(rest) & set(_FIND_ACTS)
	if name == "git":
		while rest[:1] in (["-C"], ["--no-pager"]):
			rest = rest[2 if rest[0] == "-C" else 1:]
		return (rest[:1] != [] and rest[0] in ("log", "show", "diff", "status", "grep", "blame")
		        and not any(re.match(r"--(ou|op|ext|textc)", w) or rest[0] == "grep" and re.match(r"-[A-Za-z0-9]*O", w) for w in rest))
	if _reads_file(words, folders):
		return True
	isolated, rest = _python(words)
	if rest[:2] == ["-m", "json.tool"]:	# a second file name is written; `-`, `--` and `-1` count as names
		files = [w for w in rest[2:] if not re.fullmatch(r"--[a-z][a-z-]*(=\d+)?", w)]
		return isolated and len(files) <= 1 and (rest[2:] == ["-"] or not any(w.startswith("-") for w in files)) and not any(re.search(r"[$*?\[]", w) for w in rest[2:])	# one word each
	return rest[:1] != [] and _kit_file(rest[0], folders, ("master.py",))


# Programs without any option that writes or runs: variables and patterns in their words cannot make them do more than read.
_PURE_READS = ("cat", "head", "tail", "grep", "egrep", "fgrep", "wc", "cut", "ls", "stat", "echo", "cd", "pwd", "true", "du", "diff")
# sort and file have options that write (-o, -C): only these options, and no word that a pattern could turn into an option
_SAFE_OPTIONS = {"sort": re.compile(r"-[bcdfghiMmnrRsuVz]*(?:[kt].*)?"), "file": re.compile(r"-[bhiLNrsz]+|--(?:brief|mime(?:-type)?)")}
_USE = r"\$[A-Z]{1,2}(?![\w\[{(])"	# a short upper-case variable; no index or modifier in brackets, which zsh computes
_PURE = re.compile(r"""(?P<blank>[ \t]+|2>&1(?![^ \t\n;|&])|[12]?>[ \t]?/dev/null(?![^ \t\n;|&]))|(?P<join>&&|\|\||\||;|&|\n)"""
                   r"""|(?P<word>(?:'[^'\n]*'|"(?:[^"$`\\\n]|\\.|%(use)s)*"|%(use)s|\\[^\n]|(?<![^ \t\n;|&])~(?=/)"""
                   r"""|[^ \t\n;|&<>()$`{}\[\]\\'"~#]|(?<=[^ \t\n;|&])#)+)""" % {"use": _USE})
_PURE_VALUE = re.compile(r"""([A-Z]{1,2})=(["']?)([\w./][\w./+-]*)\2""")


def _copies_out(words):
	"""True for `cp [-p] SOURCE... DESTINATION` whose destination is a plain path that lies in /tmp on the disk: it writes there only."""
	files = [w for w in words[1:] if w != "-p"]
	if len(files) < 2 or any(w.startswith(("-", '"-', "'-")) for w in files) or not re.fullmatch(r"/tmp/[\w./+-]*", files[-1]):
		return False
	temp = os.path.realpath("/tmp") + os.sep
	ends = [files[-1]] + [os.path.join(files[-1], os.path.basename(w.strip("'\""))) for w in files[:-1]]	# a link in /tmp leads elsewhere
	return all((os.path.realpath(end) + os.sep).startswith(temp) for end in ends)


def sure_reads(command):
	"""True when the shell COMMAND is sure to only read: programs of _PURE_READS, `sed -n` that prints lines, `sort`, `file`,
	`python3 -m json.tool` of one file named through a variable, and `cp` into /tmp, joined by `;`, `&&`, `&`, `||`, `|` or lines, with variables that the command sets to a plain path. No redirect but to /dev/null, no substitution, no loop.
	Anything else is not sure."""
	at, statements, words = 0, [], []
	while at < len(command):
		found = _PURE.match(command, at)
		if not found:
			return False
		at = found.end()
		if found.lastgroup == "word":
			words.append(found["word"])
		elif found.lastgroup == "join":
			statements.append((words, found["join"]))
			words = []
	assigned, ran = set(), False
	for words, joined in statements + [(words, "")]:
		if not words:
			continue
		value = _PURE_VALUE.fullmatch(words[0])
		if value and len(words) == 1:
			if joined not in ("&", "|"):	# those run it in a shell of its own
				assigned.add(value[1])
			continue
		if any(name not in assigned for word in words for name in re.findall(r"(?<!\\)\$([A-Z]{1,2})", re.sub(r"'[^'\n]*'", "", word))):
			return False
		if words[0] == "sed":
			if not (len(words) > 2 and words[1] == "-n" and _PRINT_LINES.fullmatch(words[2].strip("'\""))
			        and not any(w.startswith(("-", "*", "?", '"-', "'-")) for w in words[3:])):
				return False
		elif words[0] in _SAFE_OPTIONS:
			if any(w.startswith(("*", "?", '"-', "'-", '"$', "'$")) or w.startswith("-") and not _SAFE_OPTIONS[words[0]].fullmatch(w) for w in words[1:]):
				return False
		elif words[0] == "cp":
			if not _copies_out(words):
				return False
		elif words[0] in ("python3", "python"):
			rest = words[2:] if words[1:2] == ["-I"] else words[1:]
			if not (len(rest) == 3 and rest[:2] == ["-m", "json.tool"] and rest[2].lstrip('"').startswith("$") and not set(rest[2]) & set("*?[")):
				return False
		elif words[0] not in _PURE_READS:
			return False
		ran = True
	return ran


# `date` with a format only prints
_DATE = re.compile(r"""\$\(date(?: -u)?(?: '\+[^'\n]*'| \+[\w%:.-]+)?\)""")
# programs that run nothing: a line of these and of here-documents for `cat` leaves what it writes as data
_STORES = ("cat", "head", "tail", "grep", "egrep", "fgrep", "wc", "cut", "ls", "stat", "diff", "cd", "pwd", "echo", "printf", "mkdir", "true", "date", "sed")
# settings, rules and hook files, and start files of a shell
_GUARDED = re.compile(r"""(?:^|/)(?:\.[^/]*|(?:rules|plugins|smk-plugins)/.*|(?:agents|claude|gemini|hard-rules)\.md|session-master[\w.-]*\.json5?"""
                      r"""|settings(?:\.local)?\.json|hooks\.json|config\.toml|hook\.sh)$""", re.I)


def _data_file(word, folders):
	"""True when a text may be stored in the file WORD without being checked: a plain path, from every one of FOLDERS no settings, rules or
	hook file and no file of the installed kit."""
	if not word or re.search(r"[$`*?\[{~]", word) or not (folders or os.path.isabs(word)):
		return False
	kit = os.path.realpath(home.KIT_DIR).casefold() + os.sep
	written = "/".join(p for p in PC.posix_path(word).split("/") if p not in (".", ".."))
	for start in folders or ("",):
		path = os.path.realpath(os.path.join(start, word))
		if path.casefold().startswith(kit) or _GUARDED.search(PC.posix_path(path)) or _GUARDED.search(written):
			return False
	return True


_DOCUMENT = re.compile(r"\.(?:md|rst|txt|log|csv|tsv)$", re.I)	# a file that no program runs unless a command names it


# words that open or close a block, and commands after which another command of the line can do something else or write to another place
_BLOCKS = ("{", "}", "if", "then", "elif", "else", "fi", "while", "until", "for", "foreach", "select", "repeat", "do", "done", "end", "case", "esac", "function",
           "time", "!", "coproc", "exec", "alias", "hash", "enable", "disable", "eval", "source", ".", "trap", "emulate", "setopt", "unsetopt", "shopt",
           "set", "export", "typeset", "declare", "local", "readonly", "autoload", "zmodload", "bindkey", "builtin", "command")


def _one_by_one(commands):
	"""True when each of COMMANDS does what its own words say: no block, no variable that stays set, no command that changes the shell."""
	return not any(words[0] in _BLOCKS or assigned and words == [":"] for words, _, assigned in commands if words)


def _without_notes(command, cwd):
	"""The shell COMMAND, started in CWD, without the text of each here-document that `cat` stores in a document, when no other command of the
	line can run that file: none but plain reads names it, and none takes its words or its input from another one or from a pattern, or has a
	word that only the running shell knows."""
	bodies, piped = [], set()
	try:
		commands = _simple_commands(command + "\n", bodies, piped)
	except ValueError:
		return command
	if commands is None or not bodies or not _one_by_one(commands):
		return command
	folders, notes = _folders(commands, cwd), {owner for owner, *_ in bodies}
	for owner, _, _, quoted in bodies:
		words, targets, _ = commands[owner]
		if not quoted or owner in piped or words != ["cat"] or not targets or not all(_DOCUMENT.search(t) and _data_file(t, folders) for t in targets):
			return command
	names = set()	# of the notes and of the files that plain reads write, which may hold a note's text
	outside, read = command, []	# READ: words that may name a note
	for _, start, end, _ in reversed(bodies):
		outside = outside[:start] + outside[end:]
	for number, (words, targets, _) in enumerate(commands):
		if number in notes or words and _harmless(words, folders):
			if not all(t == "/dev/null" or _DOCUMENT.search(t) for t in targets):
				return command
			read += words + targets
			names |= {os.path.basename(t).casefold() for t in targets if t != "/dev/null"}
		elif number - 1 in piped or any(os.path.basename(w) in ("xargs", "find", "parallel") for w in words) or re.search(r"[$`*?\[]", " ".join(words + targets)):
			return command
	text, read = _QUOTING.sub("", outside).casefold(), "\n".join(read).casefold()
	if re.search(r"<\s*\S*[$*?\[]", text) or any(text.count(n) != read.count(n) for n in names):
		return command
	return outside


def unread(command, cwd):
	"""The shell COMMAND, started in CWD, without the text of its here-documents when it is sure that the line only stores or reads them: every
	here-document has a quoted end word, every program is of _STORES and every file written is a _data_file(), or they are notes that no other
	command runs (_without_notes). Else COMMAND as it is."""
	if "<<" not in command or not all(found[1] for found in _HEREDOC.finditer(command)):
		return command
	short = _without_notes(command, cwd)
	if short != command:
		return short
	try:
		commands = _simple_commands(_DATE.sub("DATE", command) + "\n")
	except ValueError:
		return command
	if commands is None:
		return command
	folders = _folders(commands, cwd)
	for words, targets, assigned in commands:
		name, rest = words[0] if words else "", words[1:]
		if (assigned or name not in _STORES or name == "sed" and not _reads_file(words)
		    or name == "printf" and not (rest and _TEXT_FORMAT.fullmatch(rest[0]) and not rest[0].startswith(("-", "+")))
		    or not all(target == "/dev/null" or _data_file(target, folders) for target in targets)):
			return command
	return _HEREDOC.sub(lambda found: found[3] + "\n", command)


def only_reads(text):
	"""True when the pipeline TEXT only reads: programs of _SHORT_READS and `sed -n` that prints lines, with no redirect but to /dev/null, no
	variable and no substitution."""
	if "<<" in text or re.search(r"`|\$[\w({\[]", text):
		return False
	try:
		commands = _simple_commands(text + "\n")
	except ValueError:
		return False
	return bool(commands) and all(words and not assigned and all(t == "/dev/null" for t in targets)
	                              and (words[0] in _SHORT_READS or words[0] == "sed" and _reads_file(words)) for words, targets, assigned in commands)


def quiet_patterns(text):
	"""The pipeline TEXT; when it only reads, without the `*` of its quoted words: a pattern to search for names no file."""
	return re.sub(r"""'[^']*'|"(?:\\.|[^"\\])*\"""", lambda found: found[0].replace("*", " "), text) if only_reads(text.strip()) else text


def unless_read(text):
	"""The pipeline TEXT, nothing when it is a short_read(): a program that is only named there does not run."""
	return "" if short_read(text.strip()) else text


_SHORT_SET = re.compile(r"""[ \t]*([A-Z]{1,2})=(["']?)(~?[\w./][\w./+-]*)\2[ \t]*(?:;|&&|\n)\s*""")
_SETS = re.compile(r"\b(?:read|for|select|unset|export|local|typeset|declare|integer|float|readonly|let|set|vared|getopts|mapfile|readarray|eval)\b|printf\s+-v")	# commands that set a variable by its bare name


def _filled(command):
	"""The shell COMMAND with the values of the short upper-case variables that it sets at its start to a plain path. COMMAND as it is when it
	uses one of them in another way than `$NAME` and `${NAME}`, or may set it again."""
	at, values = 0, {}
	while found := _SHORT_SET.match(command, at):
		if found[1] in values or found[3][0] == "~" and (found[2] or not found[3].startswith("~/")):
			return command
		at, values[found[1]] = found.end(), os.path.expanduser(found[3])
	names, rest = "|".join(values), command[at:]
	if (not names or re.search(r"(?<![\w$])(?:%s)(?:\[[^\]]*\])?\+?=|\$(?:%s)[\[:(]|\$(?!\{(?:%s)\})(?:\{[^}]*|[^\w\s]+)(?<!\w)(?:%s)(?!\w)|\$\{(?:%s)\}[\[:(]" % ((names,) * 5), rest)
	    or _SETS.search(rest) and re.search(r"(?<![\w$])(?:%s)(?!\w)" % names, rest)):
		return command
	return re.sub(r"\$(?:\{(%s)\}|(%s)(?!\w))" % (names, names), lambda found: values[found[1] or found[2]], rest)


_FED_READS = ("cat", "head", "tail", "grep", "egrep", "fgrep", "wc", "ls", "stat", "du", "basename", "dirname", "echo")	# whatever options they are given
_COUNTS = re.compile(r"-[0r]+|-[nLP]\d+")


def _harmless(words, folders):
	"""True when the command WORDS, in one of FOLDERS, runs and writes nothing, whatever its words name: a plain read other than a command of
	master.py, a program that only prints or changes its input, or `xargs` in front of such a read."""
	name, rest = words[0], words[1:]
	if name in ("cd", "pushd", "popd"):	# the commands behind it need the folder
		return False
	if name in ("echo", "true", "date", "sleep", "tr", "nl", "du", "basename", "dirname"):
		return True
	if name == "printf":
		return bool(rest) and bool(_TEXT_FORMAT.fullmatch(rest[0])) and not rest[0].startswith(("-", "+"))
	if name in _SAFE_OPTIONS:
		return not any(w.startswith("-") and not _SAFE_OPTIONS[name].fullmatch(w) or re.search(r"^[$*?\[]", w) for w in rest)
	if name == "uniq":	# a second file is written
		return all(re.fullmatch(r"-[cdiu]+", w) for w in rest)
	if name == "xargs":
		while rest and (_COUNTS.fullmatch(rest[0]) or rest[0] in ("-n", "-L", "-P") and rest[1:] and rest[1].isdecimal()):
			rest = rest[2 if rest[0] in ("-n", "-L", "-P") else 1:]
		return rest[:1] != [] and rest[0] in _FED_READS
	return _plain_read(words, folders) and not (name in ("python", "python3", "nice") and any(os.path.basename(w) == "master.py" for w in words))


def may_run(command, cwd):
	"""What the shell COMMAND, started in CWD, may run or change: COMMAND without what is surely data, that is the text of a here-document that
	it only stores and every pipeline that only reads or prints. The checks for a name (names_code, permits_itself, names_file) look here:
	a name in a search pattern, a note or a printed text runs nothing. Whatever is not sure stays."""
	command = unread(_filled(command), cwd)
	try:
		commands = _simple_commands(command + "\n")
	except ValueError:
		return command
	if commands is None or not _one_by_one(commands):
		return command
	folders = _folders(commands, cwd)

	def kept(text):
		"""The pipeline TEXT, nothing when all its programs are _harmless() and it writes no file."""
		parts = _simple_commands(text.strip() + "\n")
		sure = parts and all(words and not assigned and _harmless(words, folders) and all(t == "/dev/null" for t in targets) for words, targets, assigned in parts)
		return " true " if sure and "<<" not in text else text
	return command if _UNSURE.search(command) else _each_pipeline(command, kept)	# parsed above


_UNSURE = re.compile(r"\$\{?_(?!\w)|;;")


def changed_pipelines(command, change):
	"""The shell COMMAND with every pipeline as CHANGE (quiet_patterns, unless_read) gives it. COMMAND as it is when it is not sure what its
	pipelines are, or a word of it takes the last word of a command before (`$_`)."""
	try:
		if _UNSURE.search(command) or _simple_commands(command + "\n") is None:
			return command
	except ValueError:
		return command
	return _each_pipeline(command, change)


def _each_pipeline(command, change):
	"""changed_pipelines() of a COMMAND that is known to be made of simple commands."""
	out, kept, start, at, piped, documents = [], 0, 0, 0, False, []
	while at < len(command):
		found = _PIECE.match(command, at)
		if not found:
			return command
		piece, kind, at = found[0], found.lastgroup, found.end()
		if kind == "document":
			word = re.compile(r"""[ \t]*['"\\]?([\w.+-]*)""").match(command, at)
			documents.append((word[1], piece == "<<-"))
		if kind == "end" and not (piece in ("|", "|&") or piece == "\n" and piped):
			if not documents:
				out += command[kept:start], change(command[start:found.start()])
				kept = found.start()
			start = at
		if kind not in ("blank", "comment"):
			piped = piece in ("|", "|&") or piped and piece == "\n"
		if piece == "\n" and documents:
			for word, tabs in documents:	# a text is kept: it is not read as commands here
				done = re.compile(r"^%s%s(?:\n|\Z)" % (r"\t*" if tabs else "", re.escape(word)), re.M).search(command, at)
				if not done:
					return command
				at = done.end()
			documents, start = [], at
	if not documents:
		out += command[kept:start], change(command[start:])
		kept = len(command)
	return "".join(out) + command[kept:]


def _no_file_stars(code):
	"""The Python CODE without the `*` that is surely no file pattern: an operator, one in a comment, behind a character class of a regular
	expression (`\\s*`), in a marker line of a patch, in `(*)` and `(*(`, or in a text that is Python itself: `, *, name=` and `"x"] * 9`.
	A `*` in any other text stays."""
	try:
		tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
	except (tokenize.TokenError, SyntaxError, ValueError):
		return code
	lines = code.split("\n")
	for token in reversed(tokens):
		(row, column), (_, stop) = token.start, token.end
		if token.type == tokenize.OP and token.string in ("*", "**", "*=", "**=") or token.type == tokenize.COMMENT:
			lines[row - 1] = lines[row - 1][:column] + token.string.replace("*", " ") + lines[row - 1][stop:]
	text = re.sub(r"\(\*+(?=[()])", "(", "\n".join(lines))
	text = re.sub(r"""(?<=, )\*(?=, \w+[=:,)])|(?<=["']\] )\*(?= \d)""", "", text)
	text = re.sub(r"\*\*\* (?=(?:Begin|End) Patch|(?:Update|Add|Delete) File:|Move to:)", "", text)
	return re.sub(r"(\\[sSdDwWbB.])[*+]\??", r"\1", text)


def plain_reads(command, cwd=None):
	"""True when it is sure that the shell COMMAND, started in CWD, runs only plain reads."""
	try:
		commands = _simple_commands(command + "\n")
	except ValueError:
		return False
	if commands is None:
		return False
	folders = _folders(commands, cwd)
	return all(words and _plain_read(words, folders) and not assigned for words, _, assigned in commands)


_WORD_LOOP = re.compile(r"(?<![\w$.-])for[ \t]+([A-Za-z_]\w*)[ \t]+in((?:[ \t]+[\w./][\w./+-]*){1,20})[ \t]*(?:;|\n)\s*do\s+(.*?)(?:;|\n)\s*done(?![\w-])", re.S)


def unrolled(command):
	"""The shell COMMAND with every `for` loop over plain words written out, one body after the other, so that it can be judged as the
	commands it runs. A loop whose body names its variable in another way than `$NAME` and `${NAME}` stays as it is."""
	def written(found):
		name, words, body = found[1], found[2].split(), found[3]
		use = r"\$(?:\{%s\}|%s(?!\w))" % (name, name)
		if re.search(r"(?<!\w)%s(?!\w)" % name, re.sub(use, "", body)):	# `read f`, `printf -v f`: the value may change
			return found[0]
		return "; ".join(re.sub(use, lambda _: word, body) for word in words)
	return _WORD_LOOP.sub(written, command)


# one piece of a command that only reads; outside single quotes nothing that the shell expands, redirects or runs
_SHORT_PIECE = re.compile(r"""[ \t]+|2>(?:/dev/null|&1)(?![^ \t;|&])|(?P<join>&&|\||;)"""
                          r"""|(?P<word>(?:'[^'\r\n]*'|"(?:[^"$`{}\\*?\[\]~()<>&\r\n]|\\[|.])*"|[^ \t\r\n;|&<>()$`{}\\*?\[\]~'"])+)""")
_SHORT_READS = ("cat", "head", "tail", "grep", "wc", "cut", "ls", "stat")	# none has an option that writes or runs


def short_read(command):
	"""True when the shell COMMAND is one line of the programs of _SHORT_READS, joined by `|`, `&&` or `;`, so that it may name a
	master-only script: it cannot run it."""
	at, program = 0, ""
	while at < len(command):
		found = _SHORT_PIECE.match(command, at)
		if not found:
			return False
		at = found.end()
		if found.lastgroup == "join":
			if not program:
				return False
			program = ""
		elif found.lastgroup == "word" and not program:
			program = found[0]
			if program not in _SHORT_READS:
				return False
	return bool(program)


_ASSIGNED = re.compile(r'''(?:\w(?:\[\w+\])?\+?=|\bread\b[^\n;&|]*<<<[ \t]*)((?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^\s'";&|<>])+)''')	# the value of an assignment or of `read <<<`


_RUNS_LATER = re.compile(r"\$\(|`|\(e|\(\+")


def permits_itself(command, name="write-allow"):
	"""True when the shell COMMAND runs `master.py NAME` (a command of the master only), however the words are quoted or spread over lines, or when it cannot be told
	that it does not; a text that is only printed, searched for or written into a file is allowed."""
	joined = _QUOTING.sub("", command)
	if "master.py" not in joined or name not in joined:
		return False
	if _only_text(command):
		return False
	if any(permits_itself(text, name) for text in _started_texts(command)):
		return True
	# an assignment holds its text for a later command: an index or a pattern of it can run code then
	if any(re.search(r"\bmaster\.py\b.*\b%s\b" % name, _QUOTING.sub("", value), re.S) for value in _ASSIGNED.findall(command) if _RUNS_LATER.search(value)):
		return True
	return bool(re.search(r"(?:^|[\s;&|(])\w+=%s\b" % name, joined)) or any(
		re.search(r"(?:^|[^\w-])%s$" % name, word) or re.search(r"\bmaster\.py\b.*\b%s\b" % name, word, re.S)
		for words, _, _ in _commands(command, None, True) if words and os.path.basename(words[0]).lower() not in _SEARCHES
		for word in words[1:])


_TEST_FILE = re.compile(r"(?<![^\s'\"])(?:[\w./-]*/)?test-kit-[\w-]+\.py(?![\w.-])")


def names_code(command, name, cwd=None):
	"""True when the shell COMMAND holds NAME (a module that only a command of the master uses) and may run what it holds."""
	command = _TEST_FILE.sub("TEST", command)	# the file name of a test of the kit is no use of the module
	return name in _QUOTING.sub("", command) and _uses(command, name) and not _only_text(command, _reads_file, cwd) and not sure_reads(command)


# a statement of its own, not piped, which only reads the files that it names
_LONE_READ = re.compile(r"(?:^|(?<=[;\n]))[ \t]*(?:grep|wc|cat|head|tail|ls)\b[^\n;|&<>`()]*(?=$|[;\n])")
_LOADERS = re.compile(r"import_module|__import__|submod|spec_from_file_location|SourceFileLoader|run_path|run_module|getattr\s*\(|sys\.modules")


def _only_data(code, name):
	"""True when the Python text CODE surely holds NAME only inside texts: it parses, imports nothing with that name, has no such variable or
	attribute, and calls nothing that starts a program, loads a module, runs a text or sends a request."""
	import ast
	import textwrap
	try:
		nodes = list(ast.walk(ast.parse(textwrap.dedent(code))))
	except (SyntaxError, ValueError, RecursionError, MemoryError):
		return False
	for node in nodes:
		if isinstance(node, (ast.Import, ast.ImportFrom)):
			words = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
			if any(name in w or w.split(".")[0] in _ACTING_MODULES for w in words):
				return False
		elif isinstance(node, (ast.Name, ast.Attribute)):
			used = node.id if isinstance(node, ast.Name) else node.attr
			if used == name or used in _ACTING:
				return False
	return True


_ACTING_MODULES = ("subprocess", "importlib", "runpy", "urllib", "http", "requests", "socket", "smk", "pty", "multiprocessing", "ctypes")
_ACTING = ("system", "popen", "exec", "eval", "compile", "__import__", "getattr", "submod", "modules", "__builtins__", "globals",
           "execv", "execve", "execvp", "execlp", "execl", "spawnl", "spawnv", "spawnvp", "posix_spawn")


def _uses(command, name):
	"""True when the shell COMMAND holds NAME in a form that can use it: the module file in any program but a plain read, an import, an
	attribute, a loader of modules, a value of a variable or a loop, and for a name with `-` its address of the dashboard or the command of
	master.py. A bare name (a list of tests, a sentence of a report) uses nothing."""
	for code in (c.code for c in shell_commands.read(command, os.sep) if c.code and c.name.startswith("python")):
		if _only_data(code, name):	# the name stands in texts that this Python code only handles
			command = command.replace(code, "")
	text = _LONE_READ.sub("", _QUOTING.sub("", command))
	one = re.escape(name)
	forms = [r"\w+=[^\s;&|]*(?<![\w-])%s(?![\w-])" % one]
	if "-" in name:
		forms += [r"/%s(?![\w-])" % one, r"\bmaster\.py(?:\s+-\S+(?:\s+[^-\s]\S*)?)*\s+%s(?![\w-])" % one]
	else:
		if _LOADERS.search(text) or re.search(r"\bxargs\b", text):
			return True
		forms += [r"\b%s\.py\b" % one, r"\b(?:from|import)\b[^\n;]*\b%s\b" % one, r"\bimport\s*\([^)]*\b%s\b" % one,
		          r"\b%s\s*\.\s*[A-Za-z_]" % one, r"(?<!\S)-m\s*[\w.]*\b%s\b" % one, r"\bcode-search\.py\b[^\n;&|]*\b%s\b" % one,
		          r"(?s)\bfor\s+\w+\s+in\b[^\n;]*\b%s\b.*(?:(?<!test-kit-)\$\{?\w+\}?\.py|import\s+\$|-m\s*\$)" % one]
	return any(re.search(form, text) for form in forms)


Write = collections.namedtuple("Write", "path whole source only packed", defaults=(False, "", (), None))
Write.__doc__ = """One path that a command line writes. PATH: absolute; quoted special characters as marks of shell_commands, others are wildcards,
as is an unknown part behind a known beginning. WHOLE: all that lies below it goes too (rm -r, the source of mv). SOURCE: this file or folder
is copied over it (UNKNOWN: one that is not known). ONLY: WHOLE concerns only files and folders with a name like one of these patterns, and of
SOURCE only entries with such a name are copied. PACKED: a function that returns the paths in the archive or patch that is unpacked into
PATH, None when they are not known."""
_WILD = re.compile(r"[*?\[]")
_ANY_NAME = re.compile(shell_commands.UNKNOWN + r"+(?:\.\w+)?")	# a name of which at most the extension is known


_NAME = r"""\s*[rbuf]*(?P<q>['"])(?P<name>[^'"\n]+)(?P=q)\s*"""	# a file name written as a text in Python code
_IN_CODE = (	# calls that write the file of this name; compiled when a Python text is checked (re.X)
	r"\bopen\(\s*(?:file\s*=)?" + _NAME + r""",(?:[^()]*?\bmode\s*=)?\s*['"][rbt]*[wax+]""",
	r"\bPath\(" + _NAME + r"""\)\s*\.\s*(?:write_\w+|unlink|touch|rename|replace|rmdir|mkdir|symlink_to|hardlink_to|open\((?:[^()]*?\bmode\s*=)?\s*['"][rbt]*[wax+])""",
	r"\b(?:os|shutil)\.(?:remove|unlink|rmdir|rmtree|removedirs|truncate|mkdir|makedirs|rename|renames|replace|move)\(" + _NAME,
	r"\b(?:os|shutil)\.(?:rename|renames|replace|move|link|symlink|copy\w*)\([^,()\n]+," + _NAME)
# command that writes into a folder -> (option that names the folder, short options with a value, options with which it writes nothing)
_INTO = {"patch": ("d", "dipoFrBDYzgV", {"dry-run", "v", "version", "help"}), "tar": ("C", "CfTXK", {"list"}), "unzip": ("d", "dxP", set("ltpZvh"))}
_LONG_VALUE = ("target-directory", "directory", "file", "input", "output", "exclude", "include", "filter", "exclude-from", "include-from", "files-from", "rsh")
# programs whose options name a file that they write -> (short options with a value, long option that names the folder of these files)
_OUTPUT = {"sort": ("kotST", ""), "curl": ("AbcCdDeEFhHKmoPQrtTuUwxXyYz", "output-dir")}
_IN_PLACE = {"sed": re.compile(r"-[aEnrsuz]*i|--in-place"), "perl": re.compile(r"-[0acFlnpsStTuUwWX]*i")}


def _options(words, values):
	"""(operands, {option: value}) of the WORDS after a command; VALUES: short options with a value."""
	operands, options, words = [], {}, iter(words)
	for word in words:
		if word == "--":
			operands += words
		elif word.startswith("--"):
			name, given, value = word[2:].partition("=")
			options[name] = value if given or name not in _LONG_VALUE else next(words, "")
		elif word.startswith("-") and word != "-":
			at = next((i for i, c in enumerate(word) if i and c in values), len(word))
			options.update(dict.fromkeys(word[1:at], ""))
			if at < len(word):
				options[word[at]] = word[at + 1:] or next(words, "")
		else:
			operands.append(word)
	return operands, options


def _found(pairs, full):
	"""The writes to the paths of PAIRS, (word, name patterns or None) as in Command.given."""
	return [Write(full(w), only is not None, only=only or ()) for w, only in pairs]


def _printed(words):
	"""The PAIRS for _found that the commands name whose output stands in WORDS."""
	return [pair for w in words for pair in getattr(w, "paths", ())]


def _copied(command, full):
	"""The writes of cp, mv, ln, install and rsync."""
	name, pairs = command.name, list(command.given)
	operands, options = _options(command.words[1:], _VALUE.get(name, "") + ("" if name == "rsync" else "tS"))
	if name == "install" and "d" in options:
		return [Write(full(w)) for w in operands]
	folder = options.get("t") or options.get("target-directory") or ("." if name == "ln" and len(operands) == 1 else "")
	sources, last = (operands, folder) if folder else (operands[:-1], operands[-1] if operands else "")
	if len(found := _printed([last])) == 1:
		last = found[0][0]
	pairs += [(w, only) for w, only in _printed(sources) if only is not None]
	sources = [w for s in sources for w in ([p for p, only in _printed([s]) if only is None] or [s])]
	place, given = full(last), _found(pairs, full)
	remote = name == "rsync" and ":" in last.split("/")[0] and not re.match(r"[A-Za-z]:[\\/]", last)
	if not place or remote or not (sources or given):	# not known, on another machine, or no copy at all
		return [Write(full(s), True) for s in sources] + given if name == "mv" and not place else []
	inside = folder or last.endswith("/") or len(sources) > 1 or os.path.isdir(shell_commands.plain(place)) and not {"T", "no-target-directory"} & set(options)
	symbolic, second = {"s", "symbolic"} & set(options), {"ln": "", "cp": "l"}.get(name)
	names = dict.fromkeys(shell_commands.UNKNOWN + os.path.splitext(n)[1] if _WILD.search(n) else n for _, only in pairs for n in only or (shell_commands.UNKNOWN,))
	out = [Write(os.path.join(place, n) if inside else place) for n in names]
	for source in sources:
		base = os.path.basename(source.rstrip("/"))
		merged = base in ("", ".", "..") or name == "rsync" and source.endswith("/")	# what the source holds goes into the target
		target = os.path.join(place, base) if inside and not merged else place
		if name == "ln" and symbolic:
			out.append(Write(target, source=shell_commands.joined(os.path.dirname(target), source) or ""))
			continue
		origin = full(source)
		if origin and not merged and (_WILD.search(base) or shell_commands.UNKNOWN in base):	# the files of this name that are there
			out.append(Write(place, source=os.path.dirname(origin.rstrip("/")), only=(shell_commands.plain(base),)))
		else:
			out.append(Write(target, source=origin or (shell_commands.UNKNOWN if merged else "")))
		if name == "mv":
			out.append(Write(full(source), True))
		elif name == "ln" or second and {second, "link"} & set(options):	# a second name of the file: it can be written through both
			out.append(Write(full(source)))
	if name == "rsync" and any(o == "del" or o.startswith("delete") for o in options):
		out.append(Write(place, True))
	moved = name == "rsync" and {"remove-source-files", "remove-sent-files"} & set(options)
	return out + ([Write(full(s), True) for s in sources] if moved else []) + (given if name == "mv" or moved else [])


@functools.lru_cache(maxsize=None)	# one process answers one call
def _members(name, archive, text):
	"""The paths in the file ARCHIVE of the command NAME (tar, unzip, patch), for a patch else those in its input TEXT; None when they
	cannot be known soon."""
	import tarfile
	import zipfile
	try:
		if archive and (not os.path.isfile(archive) or os.path.getsize(archive) > 20_000_000):
			return None
		if name == "patch":
			if archive:
				with open(archive, encoding="utf-8", errors="replace") as f:
					text = f.read()
			return re.findall(r"^(?:\+\+\+|---|\*\*\*|rename to|copy to) ([^\t\r\n]+)", text, re.M) or None
		if name == "unzip":
			with zipfile.ZipFile(archive) as f:
				return f.namelist()
		names, end = [], time.monotonic() + 1
		with tarfile.open(archive) as f:
			for member in f:
				names.append(member.name)
				if time.monotonic() > end:
					return None
		return names
	except Exception:	# no file, or none of this kind
		return None


def _unpacked(command, full):
	"""The writes of patch, tar and unzip."""
	name, words = command.name, command.words[1:]
	letter, values, idle = _INTO[name]
	if name == "tar" and words and not words[0].startswith("-"):	# `tar xfC ARCHIVE FOLDER`: the values follow in the order of the letters
		rest = iter(words[1:])
		words = [w for c in words[0] for w in (("-" + c, next(rest, "")) if c in values else ("-" + c,))] + list(rest)
	operands, options = _options(words, values)
	archive = options.get("f") or options.get("file")
	if name == "tar" and not {"x", "extract", "get"} & set(options):
		makes = {"c", "create", "r", "append", "u", "update"} & set(options)
		return ([Write(full(archive))] if makes and archive not in (None, "-") else []) + (
			[Write(full(w), True) for w in operands] if makes and "remove-files" in options else [])
	if idle & set(options):
		return []
	if name == "patch" and (out := options.get("o") or options.get("output")):
		return [Write(full(out))]
	folder = full(options.get(letter) or options.get("directory") or ".")
	if name != "tar":
		archive = operands[0] if name == "unzip" and operands else options.get("i") or options.get("input") or "".join(operands[1:2])
	archive = archive if archive and archive != "-" else command.reads
	members = functools.partial(_members, name, shell_commands.plain(full(archive) or "") if archive else "", command.text)
	return [Write(folder, packed=members)] + [Write(os.path.join(folder, w)) for w in operands[:1] if folder and name == "patch"]


def _values(words, letter, long, values):
	"""Every value of the option -LETTER or --LONG in WORDS; VALUES: the short options with a value."""
	out, words = [], iter(words)
	for word in words:
		if word.startswith("--"):
			name, given, value = word[2:].partition("=")
			if name == long:
				out.append(value if given else next(words, ""))
		elif word.startswith("-"):
			at = next((i for i, c in enumerate(word) if i and c in values), 0)
			if at:
				value = word[at + 1:] or next(words, "")
				out += [value] if word[at] == letter else []
	return out


def _outputs(name, words):
	"""The files that the options of the program NAME (of _OUTPUT) with the arguments WORDS name for its output."""
	values, option = _OUTPUT[name]
	folder = (_values(words, "", option, values) or [""])[-1] if option else ""
	return [os.path.join(folder, w) if folder else w for w in _values(words, "o", "output", values) if w != "-"]


def _command_writes(command, full):
	"""The writes of one simple COMMAND; FULL makes a word an absolute path (None when that is not possible)."""
	name, words, given = command.name, command.words[1:], _found(command.given, full)
	if name in _ALL:
		operands, options = _options(words, _VALUE.get(name, ""))
		if name == "chmod" and "reference" not in options:
			operands = operands[1:]
		given += _found(_printed(operands), full)
		if name == "rm" and {"r", "R", "recursive"} & set(options):
			given = [w._replace(whole=True) for w in given]
		out = [Write(full(w), name == "rm") for w in operands] + given
		return [w for w in out if name != "mkdir" or not os.path.isdir(shell_commands.plain(w.path or ""))]	# `mkdir -p` of a folder that is there changes nothing
	if name in _LAST:
		return _copied(command, full)
	if name in _IN_PLACE:
		rest = [w for w in words if w and not _IN_PLACE[name].match(w)]
		if len(rest) == len([w for w in words if w]):
			return []
		operands, options = _options(rest, "efl" if name == "sed" else "eEmMI")
		operands = operands[0 if {"e", "f", "expression", "file"} & set(options) or name == "perl" and "E" in options else 1:]
		return [Write(full(w)) for w in operands] + given + _found(_printed(operands), full)
	if name == "dd":
		return [Write(full(w[3:])) for w in words if w.startswith("of=")]
	if name == "find" and "-delete" in words:
		roots, only = shell_commands.roots(command)
		return [Write(full(w), True, only=only) for w in roots + [w for w, _ in _printed(roots)]]
	if name in _INTO:
		return _unpacked(command, full)
	if name in _OUTPUT:
		return [Write(full(w)) for w in _outputs(name, words)]
	return [Write(full(m["name"])) for pattern in _IN_CODE for m in re.finditer(pattern, command.code, re.X)]


def _choices(word):
	"""The words that the shell makes of `{a,b}` in WORD; more than 100 are left as they are."""
	out, todo = [], [word]
	while todo and len(todo) + len(out) < 100:
		word = todo.pop()
		found = re.search(r"\{([^{}]*,[^{}]*)\}", word)
		if found:
			todo += [word[:found.start()] + part + word[found.end():] for part in found[1].split(",")]
		else:
			out.append(word)
	paths = getattr(word, "paths", ()) if len(out + todo) == 1 else ()
	return out + todo if not paths else [shell_commands.from_output((out + todo)[0], paths)]


def _through_links(path, whole):
	"""PATH with wildcards, once for every link that they match: with the place the link leads to. WHOLE: a match of the last part goes away
	itself, not what it links to. At most 3000 names are compared."""
	words, out, left = PC.posix_path(path).split("/"), [], 3000
	at = next((i for i, w in enumerate(words) if _WILD.search(w)), len(words))
	places = [shell_commands.plain("/".join(words[:at])) or "/"]
	for i in range(at, len(words)):
		following = []
		for place in places:
			names = [shell_commands.plain(words[i])]
			if _WILD.search(words[i]):
				try:
					with os.scandir(place) as entries:
						names = [e.name for e in itertools.islice(entries, max(left, 0))]
				except OSError:
					continue
				left -= len(names)
				names = [n for n in names if fits(PC.path_key(n), _wildcards(words[i]))]
			for entry in (os.path.join(place, n) for n in names):
				if os.path.islink(entry):
					if i + 1 < len(words) or not whole:
						out.append("/".join([shell_commands.literal(os.path.realpath(entry)), *words[i + 1:]]))
				elif i + 1 < len(words) and os.path.isdir(entry):
					following.append(entry)
		places = following
	return out


def shell_writes(commands):
	"""Every path on this machine that COMMANDS (shell_commands.read) write, as far as the text tells it: also through wildcards, `{a,b}`,
	a link made before in the same text, the paths named in a `$(...)` that is an operand, and in the Python text of a call. A path is
	known by its beginning; one that begins with an unknown value is left out. A program that writes files itself is not seen."""
	out, links = [], []

	def full(word, cwd):
		"""The absolute path of WORD, through the links of this text; None when it cannot be known."""
		path = shell_commands.joined(cwd, word) if word and not word.startswith(shell_commands.UNKNOWN) else None
		for name, target in reversed(links):
			if path and _inside(os.path.normpath(path), name):
				path = target + os.path.normpath(path)[len(name):]
		return path

	for command in commands:
		if command.remote:
			continue
		words = command.words
		command.words = [w for word in words for w in _choices(word)]
		found = _command_writes(command, lambda word: full(word, command.cwd)) if words else []
		targets = [w for word in command.writes for w in _choices(word)]
		found += [Write(full(w, command.cwd)) for w in targets] + _found(_printed(targets), lambda word: full(word, command.cwd))
		command.words = words
		out += [w for w in found if w.path]
		out += [w._replace(path=p) for w in found if w.path and _WILD.search(w.path) for p in _through_links(w.path, w.whole)]
		if command.name == "ln" and any(re.match(r"-[a-zA-Z]*s|--symbolic", w) for w in words):
			links += [(os.path.normpath(w.path), os.path.normpath(os.path.join(os.path.dirname(w.path), w.source))) for w in found if w.path and w.source]
	return out


def unsure_writes(commands):
	"""True when one of COMMANDS (shell_commands.read) writes to a place that the text does not tell, or runs a text that another program reads
	as code: what only prints or searches a text, and Python code without a call that writes, is sure."""
	def full(word, cwd):
		return shell_commands.joined(cwd, word) if word and shell_commands.UNKNOWN not in word else None

	for command in commands:
		words = [w for word in command.words for w in _choices(word)]
		whole, command.words = command.words, words
		found = _command_writes(command, lambda word: full(word, command.cwd)) if words and not command.remote else []
		command.words = whole
		if not all(w.path for w in found) or not all(full(w, command.cwd) for w in command.writes):
			return True
		if command.name in _LAST and words and not command.remote:	# a copy to an unknown place has no Write at all
			operands, options = _options(words[1:], _VALUE.get(command.name, "") + ("" if command.name == "rsync" else "tS"))
			folder = options.get("t") or options.get("target-directory") or (operands[-1] if len(operands) > 1 else "")
			if folder and not full(folder, command.cwd):
				return True
		if command.extended and not command.given and command.name in (*_ALL, *_LAST, *_IN_PLACE, *_INTO, "dd"):
			return True
		texts = [command.code] if command.code else [command.text, *map(shell_commands.plain, words[1:])] if command.name not in (*_TEXT_ONLY, *_PURE_READS) else []
		if any(_WRITING.search(text) for text in texts if text):
			return True
	return False


# a text that writes when a program runs it: shell, Python, Perl, awk
_WRITING = re.compile(r"(?:^|[;&|\s])(?:cp|mv|rsync|tee|ln|install|dd|touch|rm)\s|>>?|open\(.*?['\"][rbt]*[wax+][bt+]*['\"]|\bwrite_(?:text|bytes)\(|\bshutil\.|\bos\.(?:re|sym|link)")


def comparable(path):
	"""The parts of the absolute PATH of a Write for reaches(): links resolved up to the first wildcard, letter case as on this system."""
	words = PC.posix_path(path).split("/")
	at = next((i for i, w in enumerate(words) if _WILD.search(w) or shell_commands.UNKNOWN in w), len(words))
	parts = PC.path_key(real(shell_commands.plain("/".join(words[:at])) or "/")).rstrip("/").split("/")
	for word in words[at:]:
		if word == "..":
			parts = parts[:-1]
		elif word not in ("", "."):
			parts.append(_wildcards(word))
	return parts


def _wildcards(word):
	"""The part WORD of a path as a pattern for fits()."""
	return PC.path_key(shell_commands.plain(word)).replace("[^", "[!")


def fits(name, part):
	"""True when PART, a part of a path with wildcards or unknown pieces, can stand for NAME. As in a shell a wildcard at its start is no dot."""
	if name[:1] == "." != part[:1]:
		return False
	return part == name or fnmatch.fnmatchcase(name, part.replace(shell_commands.UNKNOWN, "*"))


def _existing(path):
	"""The files and folders that the PATH of a Write stands for, at most 50."""
	if not _WILD.search(path) and shell_commands.UNKNOWN not in path:
		return [p for p in (shell_commands.plain(path),) if os.path.lexists(p)]
	pattern = re.sub("[%s]" % shell_commands.literal("*?["), lambda m: "[%s]" % shell_commands.plain(m[0]), path)
	return list(itertools.islice(glob.iglob(shell_commands.plain(pattern).replace("[^", "[!").replace(shell_commands.UNKNOWN, "*")), 50))


def _copies(write, name):
	"""True when WRITE copies the entry NAME of its source."""
	return not write.only or any(fits(PC.path_key(name), PC.path_key(o).replace("[^", "[!")) for o in write.only)


def reaches(write, parts, place, folder=False, named=False):
	"""True when WRITE, whose path has the comparable PARTS, can change PLACE (the comparable parts of an existing path); FOLDER: or anything in
	it. NAMED: a part that is unknown but for its extension does not count as the last part of PLACE."""
	at = {0}	# the numbers of parts of PLACE that the parts so far can stand for
	for part in parts:
		if folder and len(place) in at:
			return True
		if part == "**":
			at = {j for i in at for j in range(i, len(place) + 1)}
		else:
			last = len(place) - (named and bool(_ANY_NAME.fullmatch(part)))
			at = {i + 1 for i in at if i < last and fits(place[i], part)}
		if not at:
			return False
	if len(place) in at:
		return True
	names = [PC.path_key(o) for o in write.only]
	for rest in (place[i:] for i in at):	# WRITE is a folder above PLACE
		if write.whole and (not names or any(fnmatch.fnmatchcase(r, n) for r in rest for n in names)):
			return True
		if not write.whole and write.source and _copies(write, rest[0]) and any(os.path.lexists(os.path.join(s, *rest)) for s in _existing(write.source)):
			return True
	return False


def brings(write, parts, place, name, root=()):
	"""True when what WRITE (its comparable PARTS) copies or unpacks has a file for the folder PLACE (comparable parts) whose name fits the
	expression NAME, False when it has none, None when that is not known. A patch for the whole project ROOT (comparable parts) that cannot
	be read counts as one without such a file: often the same command line makes a patch and applies it there."""
	if not (write.source or write.packed) or len(parts) > len(place) or not all(map(fits, place, parts)):
		return False
	rest = place[len(parts):]
	if write.packed:
		members = write.packed()
		found = [PC.path_key(PC.posix_path(m)).strip("/").split("/") for m in members or ()]
		if members is None:
			return False if write.packed.args[0] == "patch" and len(parts) <= len(root) else None
		return any(re.fullmatch(name, m[-1]) and m[:-1][-len(rest):] == rest if rest else re.fullmatch(name, m[-1]) for m in found)
	if rest and not _copies(write, rest[0]):
		return False
	sources = _existing(write.source)
	for source in sources:
		with contextlib.suppress(OSError):
			if any(re.fullmatch(name, PC.path_key(n)) and (rest or _copies(write, n)) for n in os.listdir(os.path.join(source, *rest))):
				return True
	return False if sources else None


def databases(writes):
	"""Why an agent may not do one of WRITES: it would change, remove or move the databases in the temporary folder of a project. Else None."""
	rows = {k: r["folder"] for k, r in home.PROJECTS.rows.items()} if home.PROJECTS else {"home": canonical(home.PROJECT)}
	places = []
	for key, root in rows.items():
		folder = os.path.join(root, folders.TEMP, folders.DATABASES)
		place = comparable(shell_commands.literal(folder))
		names = os.listdir(folder) if os.path.isdir(folder) else []
		places.append((key, place, [place + [PC.path_key(n)] for n in names]))
	for write in writes:
		parts = comparable(write.path)
		for key, place, files in places:
			if reaches(write, parts, place, True) or any(reaches(write, parts, f) for f in files):
				return _databases_text(key)
	return None


def allow(path, reason, hours=24.0, project=None):
	"""Let agents write PATH (relative to the project, or absolute) and what lies below it for HOURS. Master only. Return the row."""
	key, rel = _named(path, project)
	if not reason.strip() or not 0 < hours <= 24 * 366:
		raise KitError("write-allow needs a reason and --hours above 0", code=2)
	row = {"project": key, "path": rel, "until": time.time() + hours * 3600, "reason": reason.strip(), "at": time.time()}
	with git_gate.master_only("write-allow"):
		_save([r for r in permits() if (r.get("project"), r.get("path")) != (key, rel)] + [row])
	return row


def withdraw(path, project=None):
	"""End the permit of PATH. Master only. Return whether there was one."""
	key, rel = _named(path, project)
	with git_gate.master_only("write-allow"):
		rows = permits()
		left = [r for r in rows if (r.get("project"), r.get("path")) != (key, rel)]
		_save(left)
	return len(left) < len(rows)


def _save(rows):
	"""Write the valid permits; expired ones go away."""
	locking.write_json(os.path.join(home.STATE, ALLOWED), {"rows": rows})


def _named(path, project):
	"""(project key, path below its folder) of a place named by the master."""
	if home.PROJECTS:
		base = home.PROJECTS.folder(project or "home")
	elif project in (None, "home"):
		base = canonical(home.PROJECT)
	else:
		raise UnknownProject("unknown project: " + project)
	full = os.path.join(base, os.path.expanduser(path))
	key, root = _owner(full)
	parts = _parts(full, root)[1] if key else []
	if not parts or project and key != project:
		raise KitError("write-allow needs a path inside %s, not the folder itself: %s" % (project or "a project", path), code=2)
	return key, "/".join(parts)
