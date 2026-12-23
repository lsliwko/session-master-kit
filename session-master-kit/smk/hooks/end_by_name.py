"""Agents end only processes that they started, by process id.

A name or a pattern also fits programs of the user, and some systems read options behind the first pattern as more patterns. Refused are
the commands of BY_NAME, taskkill by image name or filter, Stop-Process by name, and kill or Stop-Process with ids that pgrep, ps or a
similar search gave: in a shell command (also in `sh -c`, here-documents, behind sudo, xargs, ssh and similar), in the text of a Python call,
in `system(...)` of awk, perl, ruby and node, and in a shell or Python script that a tool call writes. Only what would run is read, so a text that mentions these commands is allowed.
Setting `end_by_name_check: false` switches the check off. A command name that a program builds itself is not seen."""
import os
import re
import shlex
import stat

from smk.hooks import common
from smk.session import home, shell_commands

BY_NAME = ("pkill", "killall")
REASON = ("never end processes by name or pattern (%s, or kill with ids from pgrep, ps or lsof): that also ends programs of the user. Keep the id "
          "of what you start (P=$!; kill \"$P\"), or start it in a process group of its own and end that group." % ", ".join(BY_NAME))
_SEARCHES = {"pgrep", "ps", "pidof", "lsof", "tasklist", "get-process"}
_HARMLESS = {"--help", "-h", "--version", "-V", "-l"}	# as the only option: the command prints something and ends
_SHELL_FILE, _PYTHON_FILE = re.compile(r"\.(?:sh|bash|zsh|ksh|command|bat|cmd|ps1)$", re.I), re.compile(r"\.pyw?$", re.I)
_OTHER_CODE = ("awk", "gawk", "perl", "ruby", "node")	# commands with a program text as an argument, in which system("...") runs a shell text
_PROGRAM = r"['\"](?:/[\w./]*/)?(?:%s)['\"]" % "|".join(BY_NAME)
# Two patterns for Python texts, compiled when one is checked.
_IN_PYTHON = (r"[\[(]\s*%s\s*,\s*[rf]?['\"]-|\b(?:run|call|check_call|check_output|Popen|exec\w+|spawn\w+)\(\s*[\[(]?\s*%s|"
                        r"['\"]taskkill(?:\.exe)?['\"][^\])]*['\"]/(?:im|fi)['\"]" % (_PROGRAM, _PROGRAM))
_STARTS = r"system|popen|run|call|check_call|check_output|getoutput|getstatusoutput|Popen|exec[lv]\w*|spawn[lv]\w*|posix_spawnp?|create_subprocess_\w+"
_SHELL_CALL = (r"\b(?:system|popen|Popen|run|call|check_call|check_output|getoutput|getstatusoutput)\(\s*[rfbu]*"
                         r"(\"\"\"|'''|\"|')((?:\\.|(?!\1).)*)\1")


def refused(data, commands):
	"""True when the tool call DATA (COMMANDS: what its shell command runs) ends processes by name, or writes a script that does."""
	if home.CONFIG.get("end_by_name_check", True) is False:
		return False
	return in_commands(commands) or any(_in_file(path, text) for path, text in _written(data))


def in_commands(commands):
	"""True when one of the shell COMMANDS ends processes by name or writes a script that does."""
	programs = {_place(c, w) for c in commands if c.name == "chmod" and re.match(r"[ugoa]*[+=][rwXst]*x|0?[1357]\d\d$", "".join(c.words[1:2])) for w in c.words[2:]}
	return any(_ends(c) or c.code and _in_python(c.code) or _in_script(c, programs)
	           or c.name in _OTHER_CODE and any(_in_python(shell_commands.plain(w)) for w in c.words[1:]) for c in commands)


def _place(command, word):
	"""The absolute path of WORD of COMMAND, as far as it is known."""
	return os.path.normpath(shell_commands.plain(shell_commands.joined(command.cwd, word) or word))


def _ends(command):
	"""True when the simple COMMAND ends processes that it finds by name or pattern."""
	name, words = command.name, [shell_commands.plain(w) for w in command.words[1:]]
	if name in BY_NAME:
		return command.extended or bool(words) and not (len(words) == 1 and words[0] in _HARMLESS)
	if name == "taskkill":
		return any(re.match(r"[-/]{1,2}(?:im|fi)$", w, re.I) for w in words)
	if name == "stop-process":
		return any(w.lower() in ("-name", "-processname") for w in words) or any(_SEARCHES & c.ran for c in command.piped)
	return name == "kill" and not {"-0", "-l"} & set(words) and bool(_SEARCHES & (command.names | command.fed))


def _in_python(text):
	"""True when the Python TEXT starts such a command, as a list of words or as a text for the shell."""
	if "kill" not in text.lower() and "stop-process" not in text.lower():
		return False
	try:
		started = _started(text)
	except (SyntaxError, ValueError, RecursionError, MemoryError):	# a part of a program, or no Python: only texts that stand in the call
		started = [re.sub(r"\\(.)", r"\1", m[2]) for m in re.finditer(_SHELL_CALL, text, re.S)]
	return bool(re.search(_IN_PYTHON, text, re.I)) or any(in_commands(shell_commands.read(t, None)) for t in started)


def _started(text):
	"""The shell texts of the commands that the Python TEXT starts: of a call with its words, with a text, or with a name that has such a
	value."""
	import ast
	import textwrap
	import warnings
	with warnings.catch_warnings():
		warnings.simplefilter("ignore")
		nodes = list(ast.walk(ast.parse(textwrap.dedent(text))))
	values = {}
	for node in nodes:
		for target in node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) else ():
			if isinstance(target, ast.Name) and node.value:
				values.setdefault(target.id, []).append(node.value)

	def words(node):
		"""The shell text of an argument; `x` stands for what is not known."""
		if isinstance(node, (ast.List, ast.Tuple)):
			return " ".join(shlex.quote(words(e)) for e in node.elts)
		if isinstance(node, ast.JoinedStr):
			return "".join(words(v) for v in node.values)
		if isinstance(node, ast.BinOp):
			return words(node.left) + (" " if isinstance(node.left, (ast.List, ast.Tuple)) else "") + words(node.right) if isinstance(node.op, ast.Add) else words(node.left)
		return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else "x"

	out = []
	for node in nodes:
		if not isinstance(node, ast.Call) or not re.fullmatch(_STARTS, getattr(node.func, "attr", getattr(node.func, "id", ""))):
			continue
		given = node.args + [k.value for k in node.keywords if k.arg in ("args", "cmd", "command")]
		given += [v for a in given if isinstance(a, ast.Name) for v in values.get(a.id, ())]
		out += [words(a) for a in given] + [words(ast.Tuple(given, ast.Load()))]	# also the words of os.execlp() one by one
	return out


def _in_script(command, programs):
	"""True when COMMAND writes a text it knows into a script that would end processes by name. PROGRAMS: files that a command makes executable."""
	places = command.writes + (command.words[1:] if command.name == "tee" else [])
	text = shell_commands.printed(command) if places else ""
	return bool(text) and any(_in_file(p, text, p in programs) for p in (_place(command, w) for w in places))


def _in_file(path, text, program=False):
	"""True when TEXT, written to PATH, is a script or a part of one that ends processes by name. A file without an extension counts as a
	script when it begins with `#!`, a PROGRAM always."""
	first = "#!sh" if _SHELL_FILE.search(path) else "#!python" if _PYTHON_FILE.search(path) else ""
	if not first and not os.path.splitext(path)[1]:
		first = text.split("\n", 1)[0]
		if not first.startswith("#!"):
			try:
				if stat.S_ISREG(os.stat(path).st_mode):	# reading a pipe or a device can wait for ever
					with open(path, encoding="utf-8", errors="replace") as f:	# a part of a file that is there
						first = f.readline(200)
			except (OSError, ValueError):
				pass
	if program and not first.startswith("#!"):
		first = text if text.startswith("#!") else "#!sh"
	if not first.startswith("#!"):
		return False
	first = first.split("\n", 1)[0]
	return _in_python(text) if "python" in first else in_commands(shell_commands.read(text, None))


def _written(data):
	"""[(absolute path, text)] that a file tool writes; of a patch the added lines."""
	tool, inp = data.get("tool_name"), data.get("tool_input") or {}
	if tool not in ("Write", "Edit", "MultiEdit", "apply_patch"):
		return []
	path = inp.get("file_path") or ""
	parts = [(path, inp.get("content"))] + [(path, e.get("new_string")) for e in [inp, *(inp.get("edits") or ())] if isinstance(e, dict)]
	patch = inp.get("command") or inp.get("input") or inp.get("patch")
	pieces = re.split(r"(?m)^\*\*\* (?:Add|Update|Delete) File: (.+)$", patch if isinstance(patch, str) else "")
	parts += [(name.strip(), "\n".join(line[1:] for line in text.splitlines() if line.startswith("+"))) for name, text in zip(pieces[1::2], pieces[2::2])]
	return [(os.path.join(common._hook_cwd(data), p), t) for p, t in parts if isinstance(p, str) and p and isinstance(t, str) and t]
