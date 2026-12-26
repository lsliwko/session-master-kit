"""What a shell text runs, read without running it (sh, bash, zsh).

read(text, cwd) returns every simple command with its words, its redirects and its folder. Commands in subshells, loops, functions,
`$(...)`, `sh -c`, `eval`, `ssh` and here-documents for a shell are found too, and those behind sudo, env, nice, xargs, `find -exec` and
similar, and those of a script that the same text writes before it runs it. Variables that the text or the environment sets are known; what
only the running shell knows is UNKNOWN. Of a Python call the program text (`-c`, here-document, such a script) is kept in `code`; what a
program does itself is not read."""
import os
import re
import shlex

from smk.base import platform_compat as PC

UNKNOWN = "\ue00f"	# in a word: text that only the running shell knows
_SPECIAL = "*?[]{}~"	# they mean something to the shell unless they are quoted
_QUOTED = {ord(c): 0xE000 + i for i, c in enumerate(_SPECIAL)}
_PLAIN = {v: chr(k) for k, v in _QUOTED.items()}
_BLANK = re.compile(r"(?:[ \t\r]|\\\r?\n)+")
_REDIRECT = re.compile(r"(?:\d+|&)?(<<<|<<-?|<>|<&|>>\|?|>&|>\||[<>])(?!\()")
_SIGN = re.compile(r"\|\||&&|;;&?|;&|\|&|[;&|\n()]")
_RUN = re.compile(r"[^\s;&|()<>'\"\\$`]+")
_ASSIGN = re.compile(r"([A-Za-z_]\w*)\+?=")
_VARIABLE = re.compile(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)(?:\[[@*]\])?\}|[0-9@*#?$!-])")
_CHANGED = re.compile(r"\$\{[!#]?(\w*)(:?[-=])?")	# `${X:-Y}` and other forms with more than a name
_IN_BRACES = re.compile(r"[^'\"\\$`}]+")
_IN_DOCUMENT = re.compile(r"[\\$`]")
_ARITHMETIC = re.compile(r"\((?:[^()]|\([^()]*\))*\)\)")
_BRACKETS = re.compile(r"[^()\n]*\)")
_IN_QUOTES = re.compile(r'[^"\\$`]+')
_BACKQUOTES = re.compile(r"(?:\\.|[^`\\])*`", re.S)
_ESCAPES = re.compile(r"\$'((?:\\.|[^'\\])*)'", re.S)
_OPEN = ("if", "while", "until", "{")
_CLOSE = ("done", "fi", "esac", "}")
_KEYWORDS = (*_OPEN, *_CLOSE, "then", "elif", "else", "do", "!", "coproc")
_DECLARE = ("export", "local", "declare", "typeset", "readonly")
_SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
_INPUT = ("-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0")	# in the place of a script file
# command that runs the command behind it -> its short options whose value is the next word
_WRAPPERS = {"sudo": "ugCpRhrtUD", "doas": "uC", "env": "uCP", "nice": "n", "nohup": "", "command": "", "builtin": "", "exec": "a", "time": "fo",
             "xargs": "ILnPEsdaJRS", "timeout": "ks", "gtimeout": "ks", "ionice": "cnpPu", "taskpolicy": "cdgltp", "caffeinate": "tw",
             "setsid": "", "stdbuf": "ioe", "unbuffer": "", "arch": "e", "busybox": "", "flock": "wE", "watch": "n", "parallel": "jSIaN"}
# their long options whose value is the next word; the start of a name is enough for the program
_LONG = {"sudo": ("user", "group", "host", "prompt", "chdir", "chroot", "close-from", "command-timeout", "other-user", "role", "type"),
         "env": ("unset", "chdir", "argv0"), "nice": ("adjustment",), "time": ("format", "output"), "timeout": ("signal", "kill-after"),
         "gtimeout": ("signal", "kill-after"), "ionice": ("class", "classdata", "pid", "pgid", "uid"), "stdbuf": ("input", "output", "error"),
         "xargs": ("arg-file", "delimiter", "max-args", "max-procs", "max-chars", "process-slot-var"),
         "flock": ("timeout", "conflict-exit-code"), "watch": ("interval",), "parallel": ("jobs", "sshlogin", "arg-file", "max-args")}
_NO_PATHS = ("cd", "pushd", "popd", "basename", "date", "wc", "seq", "test", "[", "[[")	# what they print names no path of their words
_SSH_VALUES = "bBcDeEFiIJlLmoOpPQRSwW"
_SPARE = 200	# quotes read in a text beyond one per character: more means unclosed ones, whose rest would be read again and again


def literal(path):
	"""The file name PATH as a word without wildcards."""
	return path.translate(_QUOTED)


def plain(word):
	"""WORD as the program gets it: quoted special characters are ordinary ones."""
	return word.translate(_PLAIN)


class Output(str):
	"""A word that begins with the output of commands. PATHS: what these commands name, as in Command.given."""

	paths = ()


def from_output(text, paths):
	"""The word TEXT with PATHS, a plain one without any."""
	word = Output(text)
	word.paths = tuple(dict.fromkeys(paths))
	return word if word.paths else text


class Command:
	"""One simple command."""

	def __init__(self, words, cwd, names=(), piped=None, remote=False):
		"""WORDS (still with marks for quoted characters, see plain), the folder CWD (None = not known), the NAMES of the commands whose output
		is in the words, PIPED = the commands before it in its pipeline, REMOTE = it runs on another machine."""
		self.words, self.cwd, self.names, self.remote = words, cwd, set(names), remote
		self.name = ""	# the program in lower case, without folder and `.exe`
		self.ran = set()	# names of all commands it runs, also in its words
		self.piped = list(piped or ())
		self.writes = []	# targets of its output redirects
		self.added = []	# those that are appended to
		self.external = []	# values that its words give GIT_EXTERNAL_DIFF, which names what git runs
		self.reads = ""	# the file of its input redirect
		self.text = ""	# its here-document or here-string
		self.extended = False	# find or xargs adds operands
		self.given = []	# those that are known: (word, name patterns or None); None = single files below WORD
		self.code = ""	# the Python text it runs
		self.fed = set()	# names of the commands whose output gives an xargs command its operands


def read(text, cwd, environment=None):
	"""The commands of the shell TEXT started in the folder CWD, in reading order. ENVIRONMENT: the variables set before (default: none)."""
	text = text.replace("\0", "")	# no path can hold one, and a shell drops it
	reader = _Reader(cwd and literal(cwd), environment or {}, len(text) + _SPARE)
	try:
		reader.inner(text)
	except Exception:	# hundreds of brackets in each other, or a fault here: what was read counts, so the other checks go on
		pass
	return reader.commands


class _Reader:
	"""Reads one text; inner() is used again for texts inside it."""

	def __init__(self, cwd, environment, left):
		"""Start in CWD with the variables ENVIRONMENT; LEFT = how many quotes may be read."""
		self.text, self.at, self.cwd, self.environment, self.left = "", 0, cwd, environment, left
		self.commands, self.variables, self.remote = [], {}, False
		self.opened = []	# (number of its first command, commands whose output it gets) of every bracket, loop and condition around this place
		self.before = None	# the folder before the last cd
		self.files, self.done = {}, set()	# file -> the text that a command before wrote into it; those that were read as a script
		self.document = None	# (end of the line, end of the here-documents that begin behind it)
		self.made = {}	# file -> names of the commands whose output a command before wrote into it

	def inner(self, text, keep=False):
		"""Read TEXT as commands of its own -> the names of these commands. Its folder change ends with it unless KEEP."""
		saved = self.text, self.at, self.document
		cwd, self.text, self.at, self.document = (self.cwd, self.before), text, 0, None
		names = set()
		while self.at < len(self.text):
			names |= self.block()
		self.text, self.at, self.document = saved
		if not keep:
			self.cwd, self.before = cwd
		return names

	def line_end(self):
		"""Where the line of the present place ends."""
		end = self.text.find("\n", self.at)
		return end if end >= 0 else len(self.text)

	def block(self, close=""):
		"""Read commands up to the sign CLOSE or the end -> the names of all commands in it. With CLOSE its folder change ends with it."""
		names, cwd, pipeline, command = set(), (self.cwd, self.before), [], Command([], self.cwd)
		piping = False	# behind a `|`, where a line can end
		while self.at < len(self.text):
			blank = _BLANK.match(self.text, self.at)
			if blank:
				self.at = blank.end()
			elif self.text[self.at] == "#":
				self.at = self.line_end()
			elif redirect := _REDIRECT.match(self.text, self.at):
				self.at = redirect.end()
				self.redirect(redirect[1], command)
			elif sign := _SIGN.match(self.text, self.at):
				self.at, sign = sign.end(), sign[0]
				if sign == "(":
					names |= self.parenthesis(command, pipeline)
					continue
				if sign == ")" and close != ")":	# the pattern of a case branch
					command = Command([], self.cwd)
					continue
				piping = sign in ("|", "|&") or piping and sign == "\n" and not command.words and not command.writes
				names |= self.finish(command, pipeline)
				pipeline = pipeline if piping else []
				command = Command([], self.cwd)
				if self.document and self.at > self.document[0]:
					self.at, self.document = max(self.at, self.document[1]), None
				if sign == ")":
					break
			else:
				start = self.at
				word, output = self.word()
				self.at = max(self.at, start + 1)
				command.words.append(word)
				command.names |= output
		names |= self.finish(command, pipeline)
		if close:
			self.cwd, self.before = cwd
		return names

	def parenthesis(self, command, pipeline):
		"""Read on after a `(`: a subshell, a calculation, the brackets of a function, or a pattern at the end of a word."""
		if command.words and command.words[-1] not in _KEYWORDS:
			end = _BRACKETS.match(self.text, self.at)
			self.at = end.end() if end else self.at
			if end and end[0].strip() == ")" or command.words[0] == "case":
				command.words.clear()
			return set()
		if calculation := _ARITHMETIC.match(self.text, self.at):
			self.at = calculation.end()
			return set()
		first = len(self.commands)
		names = self.fed(pipeline, self.block, ")")
		pipeline += self.commands[first:]
		return names

	def open(self, pipeline):
		"""Note the start of a bracket, a loop or a condition behind PIPELINE."""
		self.opened.append((len(self.commands), list(pipeline) or list(self.opened[-1][1] if self.opened else ())))

	def fed(self, pipeline, read, *arguments):
		"""The answer of READ(*ARGUMENTS), whose commands get the output of PIPELINE."""
		depth = len(self.opened)
		self.open(pipeline)
		names = read(*arguments)
		del self.opened[depth:]
		return names

	def redirect(self, sign, command):
		"""Take the word after the redirect SIGN of COMMAND."""
		blank = _BLANK.match(self.text, self.at)
		start = self.at = blank.end() if blank else self.at
		word, output = self.word()
		if sign in ("<<", "<<-"):
			command.text = self.behind(plain(word), "\t*" if sign == "<<-" else "")
			if not re.search(r"['\"\\]", self.text[start:self.at]):
				command.text = self.document_text(command.text, output)
		elif sign == "<<<":
			command.text = plain(word)
		elif ">" in sign and not (sign == ">&" and re.fullmatch(r"\d+|-", word)):
			command.writes.append(word)
			command.added += [word] if ">>" in sign else []
		elif sign == "<":
			command.reads = word
		command.names |= output

	def behind(self, word, tabs):
		"""The here-document that ends with the line WORD (after TABS); it begins behind this line, or behind the one before it."""
		line = self.document[0] if self.document else self.line_end()
		start = self.document[1] if self.document else line + 1
		end = re.compile(r"^%s%s\r?(?:\n|\Z)|\Z" % (tabs, re.escape(word)), re.M).search(self.text, min(start, len(self.text)))
		self.document = line, end.end()
		return self.text[start:end.start()]

	def document_text(self, text, names):
		"""The TEXT of a here-document whose end word has no quotes, as its command gets it; what the shell runs in it is read, its names go
		into NAMES."""
		saved = self.text, self.at, self.document
		self.text, self.at, self.document = text, 0, None
		while mark := _IN_DOCUMENT.search(self.text, self.at):
			self.at = mark.start()
			if mark[0] == "\\":
				self.at += 2
			else:
				self.value([], names)
		self.text, self.at, self.document = saved
		return re.sub(r"\\([$`\\])", r"\1", text)

	def word(self):
		"""Read one word -> (text, names of the commands whose output is in it)."""
		out, names = [], set()
		while self.at < len(self.text):
			char = self.text[self.at]
			run = _RUN.match(self.text, self.at)
			if run:
				out.append(run[0])
				self.at = run.end()
			elif char == "'":
				end = self.text.find("'", self.at + 1)
				out.append(self.text[self.at + 1:end].translate(_QUOTED) if end > 0 else "")	# not closed: a part of a text, go on behind it
				self.at = end + 1 if end > 0 else self.at + 1
			elif char == '"':
				self.quoted(out, names)
			elif char == "\\":
				out.append(self.text[self.at + 1:self.at + 2].strip("\n").translate(_QUOTED))
				self.at += 2
			elif char in "$`":
				self.value(out, names)
			elif char in "<>" and self.text.startswith("(", self.at + 1):
				self.at += 2
				names |= self.block(")")
				out.append(UNKNOWN)
			elif char == "(" and _ASSIGN.fullmatch("".join(out)):
				self.array(out, names)
			else:
				break
		return self.together(out), names

	def together(self, out):
		"""One word of the pieces OUT. Behind the name of a folder the output of commands that list this folder is a wildcard, elsewhere only an
		output at the start keeps its paths."""
		text, paths = "", ()
		for piece in out:
			found = getattr(piece, "paths", ())
			if text and text[-1] == "/" and any(plain(p).rstrip("/") == plain(text).rstrip("/") for p, _ in found):
				piece = piece.replace(UNKNOWN, "*", 1)
			elif not text:
				paths = found
			text += piece
		return from_output(text, paths)

	def quoted(self, out, names):
		"""Read a text in double quotes."""
		start, found, self.left = self.at + 1, [], self.left - 1
		self.at = start
		while self.at < len(self.text) and self.left > 0:
			run = _IN_QUOTES.match(self.text, self.at)
			char = self.text[self.at]
			if run:
				found.append(run[0].translate(_QUOTED))
				self.at = run.end()
			elif char == '"':
				self.at += 1
				out += found
				return
			elif char == "\\":
				pair = self.text[self.at:self.at + 2]
				found.append("" if pair == "\\\n" else (pair[1:] if pair[1:] in '"\\$`' else pair).translate(_QUOTED))
				self.at += 2
			else:
				self.value(found, names)
		self.at = start	# not closed: a part of a text, go on behind the quote

	def value(self, out, names):
		"""Read a `$` or a backquote and what belongs to it."""
		text, start = self.text, self.at
		variable = _VARIABLE.match(text, start)
		if text.startswith("$((", start) and "))" in text[start:]:
			self.at = text.index("))", start) + 2
			out.append(UNKNOWN)
		elif text.startswith("$(", start):
			first, self.at = len(self.commands), self.at + 2
			names |= self.block(")")
			out.append(self.printed_by(first))
		elif text[start] == "`":
			end = _BACKQUOTES.match(text, start + 1)
			self.at = end.end() if end else start + 1
			if end:
				first = len(self.commands)
				names |= self.inner(re.sub(r"\\([`\\$])", r"\1", end[0][:-1]))
				out.append(self.printed_by(first))
		elif text.startswith("$'", start) and (end := _ESCAPES.match(text, start)):
			out.append(re.sub(r"\\(.)", r"\1", end[1]).translate(_QUOTED))
			self.at = end.end()
		elif variable:
			self.at = variable.end()
			value, output = self.lookup(variable[1] or variable[2])
			names |= output
			out.append(value)
		elif changed := self.left > 0 and _CHANGED.match(text, start):
			self.at = changed.end()
			value, output = self.lookup(changed[1])
			names |= output
			other = self.braces(names)
			if other is None:	# not closed: a part of a text, go on behind it
				self.at = start + 2
			out.append(UNKNOWN if not changed[2] or other is None else other if value == UNKNOWN else value)
		else:
			self.at += 1
			out.append("" if text[start + 1:start + 2] == '"' else "$")

	def braces(self, names):
		"""Read the rest of a `${...}` -> its text, None when it is not closed."""
		found, self.left = [], self.left - 1
		while self.at < len(self.text) and self.left > 0:
			run = _IN_BRACES.match(self.text, self.at)
			char = self.text[self.at]
			if run:
				found.append(run[0])
				self.at = run.end()
			elif char == "}":
				self.at += 1
				return self.together(found)
			elif char == '"':
				self.quoted(found, names)
			elif char in "$`":
				self.value(found, names)
			else:
				found.append(self.text[self.at + 1:self.at + 2].translate(_QUOTED) if char == "\\" else "")
				self.at += 2 if char == "\\" else 1
		return None

	def printed_by(self, first):
		"""The word for the output of the commands read since number FIRST."""
		return from_output(UNKNOWN, [path for c in self.commands[first:] if c.name not in _NO_PATHS and not c.remote for path in named(c)])

	def lookup(self, name):
		"""(value, names of the commands it comes from) of the variable NAME (None: one that only the shell knows)."""
		if name == "PWD" and self.cwd:
			return self.cwd, set()
		if name in self.variables:
			return self.variables[name]
		return literal(self.environment[name]) if name and name in self.environment else UNKNOWN, set()

	def array(self, out, names):
		"""Read the words of an array `NAME=(...)`; the value stands for each of them."""
		words, self.at = [], self.at + 1
		while self.at < len(self.text) and self.text[self.at] != ")":
			start = self.at
			word, output = self.word()
			names |= output
			words += [word] if word else []
			self.at = max(self.at, start + 1)
		self.at += 1
		out.append(_any(words))

	def finish(self, command, pipeline):
		"""Take the complete simple COMMAND of the PIPELINE -> the names of what it runs, also in its words."""
		words, command.cwd, command.remote = command.words, self.cwd, self.remote
		command.external = [plain(w).partition("=")[2] for w in words if w.startswith("GIT_EXTERNAL_DIFF=")]
		if self.made:	# what such a file holds reaches the command that names it or reads it
			for word in (command.reads,) if "tee" in words else (*words, command.reads):	# tee writes the files it names
				command.names |= self.made.get(self.path(word), set())
		while words and (words[0] in _KEYWORDS or words[0] == "function"):
			word = words.pop(0)
			if word == "function":
				del words[:1]	# its name
			if word in _OPEN:
				self.open(pipeline)
			elif word in _CLOSE and self.opened:
				inside = self.commands[self.opened.pop()[0]:]
				pipeline += inside
				for one in inside:	# `done < <(...)`: this output reached the commands of the loop
					one.names |= command.names
		if words and words[0] in ("for", "select", "case"):
			self.open(pipeline)
			if len(words) > 1 and words[0] != "case":
				self.variables[words[1]] = (_any(words[3:]), set(command.names))
			words.clear()
		elif words and words[0] == "[[":
			command.writes.clear()
		while words and (assign := _ASSIGN.match(words[0])):
			self.variables[assign[1]] = (words.pop(0)[assign.end():], set(command.names))
		if not words and not command.writes:
			return set(command.names)
		command.piped = list(pipeline) or list(self.opened[-1][1] if self.opened else ())
		pipeline.append(command)
		return self.run(command)

	def path(self, word):
		"""The key of the file WORD in `files`, None when it is not known."""
		path = joined(self.cwd, word) if word and UNKNOWN not in word else None
		return path and os.path.normpath(plain(path))

	def script(self, word):
		"""What this text wrote into the file WORD before, an empty text when it wrote nothing or was read as a script in this folder already."""
		path = self.path(word)
		text = self.files.get(path, "")
		if not text or (path, self.cwd, text) in self.done:
			return ""
		self.done.add((path, self.cwd, text))
		return text

	def run(self, command):
		"""Record COMMAND and what it runs itself -> their names."""
		self.commands.append(command)
		command.name = re.sub(r"\.exe$", "", PC.posix_path(plain(command.words[0])).rsplit("/", 1)[-1].lower()) if command.words else ""
		command.ran = {command.name, *command.names, *self.effect(command)}
		for word in command.writes + (command.words[1:] if command.name == "tee" else []):
			if path := self.path(word):
				self.files[path] = "\n".join(filter(None, (self.files.get(path), printed(command))))
				adds = word in command.added or command.name == "tee" and any(w[:1] == "-" and "a" in w for w in command.words)
				self.made[path] = (self.made.get(path, set()) if adds else set()).union(command.ran, *[c.ran for c in command.piped])
		return command.ran

	def effect(self, command):
		"""Follow what COMMAND changes for the next ones and read the commands in it -> their names."""
		name, operands = command.name, command.words[1:]
		if name in ("cd", "pushd", "popd"):
			folder = next((w for w in operands if not w.startswith("-") or w == "-"), "~" if name == "cd" else "-")
			paths = getattr(folder, "paths", ())
			folder = paths[0][0] if len(paths) == 1 else folder
			self.before, self.cwd = self.cwd, self.before if folder == "-" else None if folder.startswith(UNKNOWN) else joined(self.cwd, folder)
		elif name in _DECLARE:
			for word in operands:
				if assign := _ASSIGN.match(word):
					self.variables[assign[1]] = (word[assign.end():], set(command.names))
		elif name in ("read", "mapfile", "readarray"):
			for word in operands:
				self.variables[word] = (UNKNOWN, command.names.union(*[c.ran for c in command.piped]))
		elif name in _WRAPPERS:
			return self.wrapped(command)
		elif name == "find":
			return self.found(command)
		return self.texts(command) | self.queued(command)

	def queued(self, command):
		"""Read the command behind `master.py queue add ... --`, which runs later as written -> its names."""
		words = [plain(w) for w in command.words]
		at = next((i for i, w in enumerate(words) if os.path.basename(w) == "master.py"), None)
		if at is None or words[at + 1:at + 3] != ["queue", "add"] or "--" not in words[at + 3:]:
			return set()
		rest = command.words[words.index("--", at + 3) + 1:]
		return self.run(Command(rest, command.cwd, command.names, remote=command.remote)) if rest else set()

	def texts(self, command):
		"""Read the shell or Python text that COMMAND gets as an argument or as its input -> the names of the commands in it."""
		name, words = command.name, command.words[1:]
		python = re.fullmatch(r"python[\d.]*w?|py", name)
		own = self.script(command.words[0]) if command.words and "/" in command.words[0] else ""	# by its path
		if name in _SHELLS or python or own:
			text, file = (own, "") if own else _program(words, python)
			if file is None:
				text = command.text or self.script(command.reads) or "\n".join(self.shown(c) for c in command.piped)
			elif file:
				text = self.script(file)
			if python or own and re.match(r"#!.*python", own):
				command.code = text
				return set()
			first = len(self.commands)
			names = self.fed(command.piped, self.inner, text)
			for inner in self.commands[first:]:	# the text gets the operands of find or xargs as `{}` or `$1`
				inner.given += command.given
			return names
		if name in ("source", ".") and words:
			return self.inner(command.text or self.script(command.reads) if plain(words[0]) in _INPUT else self.script(words[0]), keep=True)
		if name == "su" and "-c" in words[:-1]:
			return self.inner(plain(words[words.index("-c") + 1]))
		if name == "trap" and words:
			return self.inner(plain(words[0]))
		if name == "eval":
			return self.inner(plain(" ".join(words)), keep=True)
		if name == "ssh":
			at = _skip(words, _SSH_VALUES) + 1
			remote, cwd, self.remote, self.cwd = self.remote, self.cwd, True, None
			names = self.inner(plain(" ".join(words[at:])) or command.text)
			self.remote, self.cwd = remote, cwd
			return names
		return set()

	def shown(self, command):
		"""printed(COMMAND), also of a file that this text wrote."""
		return "\n".join(filter(None, map(self.script, command.words[1:]))) or printed(command) if command.name == "cat" else printed(command)

	def wrapped(self, command):
		"""Read the command behind a wrapper such as sudo or xargs -> its names."""
		name, words = command.name, command.words[1:]
		if name == "command" and any(w in ("-v", "-V") for w in words):	# it only looks the name up
			return set()
		if name == "env":
			words = _split_string(words)
		at = _skip(words, _WRAPPERS[name], _LONG.get(name, ()))
		if name.endswith("timeout") or name == "flock":
			at += 1
		while at < len(words) and name in ("env", "sudo") and _ASSIGN.match(words[at]):
			at += 1
		inner = Command(words[at:], command.cwd, command.names, command.piped, command.remote)
		inner.text, inner.given, inner.fed, inner.extended = command.text, list(command.given), command.fed, command.extended or name in ("xargs", "parallel")
		if name == "parallel" and (end := next((i for i, w in enumerate(inner.words) if w.startswith(":::")), None)) is not None:
			inner.given += [(w, None) for w in inner.words[end + 1:]]
			inner.words = inner.words[:end]
		if not inner.words:
			return set()
		if inner.words[0] == "-c" or name == "watch" or name == "parallel" and " " in plain(inner.words[0]):	# one text for a shell
			inner.words = ["sh", "-c", " ".join(w for w in inner.words if w != "-c")]
		if name in ("xargs", "parallel"):
			inner.fed = set().union(*[c.ran for c in command.piped])
			for before in command.piped:
				inner.given += named(before)
			mark = next((words[i + 1] if w == "-I" else w[2:] for i, w in enumerate(words[:at]) if w.startswith("-I")), None)
			inner.words = [w for w in inner.words if not mark or plain(w) != plain(mark)]
		return self.run(inner)

	def found(self, command):
		"""Read the commands that `find` runs for its files -> their names."""
		names, words, (places, only) = set(), command.words, roots(command)
		for i, word in enumerate(words):
			if word in ("-exec", "-execdir", "-ok", "-okdir"):
				end = next((k for k in range(i + 1, len(words)) if words[k] in (";", "+")), len(words))
				inner = Command([w for w in words[i + 1:end] if plain(w) != "{}"], command.cwd, command.names, remote=command.remote)
				inner.given, inner.extended = [(w, only) for w in places], True
				names |= self.run(inner) if inner.words else set()
		return names


def _any(words):
	"""One word that stands for each of WORDS."""
	return words[0] if len(words) == 1 else from_output("{%s}" % ",".join(words), [p for w in words for p in getattr(w, "paths", ())]) if words else UNKNOWN


def _skip(words, values, long=()):
	"""The number of options at the start of WORDS; VALUES: the short ones whose value is the next word, LONG: the long ones."""
	at = 0
	while at < len(words) and words[at].startswith("-") and words[at] != "-":
		word = words[at]
		if word == "--":
			return at + 1
		if word.startswith("--"):
			value = any(v.startswith(word[2:]) for v in long)
		else:
			value = word[-1] in values and not set(word[1:-1]) & set(values)
		at += 2 if value else 1
	return at


def _split_string(words):
	"""The WORDS of a call of env with the text of its option -S as words."""
	for i in range(_skip(words, "uCPS", ("unset", "chdir", "argv0", "split-string"))):
		found = re.fullmatch(r"-[0iv]*S(.*)|--s[a-z-]*(?:=(.*))?", words[i], re.S)
		if found:
			text = found[1] or found[2]
			rest = words[i + 1:] if text else words[i + 2:]
			text = plain(text or "".join(words[i + 1:i + 2]))
			try:
				return words[:i] + [literal(w) for w in shlex.split(text)] + rest
			except ValueError:
				return words[:i] + [literal(w) for w in text.split()] + rest
	return words


def _program(words, python):
	"""(text, script file) that a shell or PYTHON called with WORDS runs; the file is None when it reads its input."""
	at, text, reads = 0, False, False
	while at < len(words) and words[at][:1] in ("-", "+") and plain(words[at]) not in _INPUT:
		word, at = plain(words[at]), at + 1
		if word == "--":
			break
		if word.startswith("--"):
			at += word in ("--rcfile", "--init-file", "--check-hash-based-pycs")
		elif python:
			found = re.match(r"-[A-Za-z]*?([cmWX])(.*)", word, re.S)
			if found and found[1] in "cm":
				return (found[2] or plain("".join(words[at:at + 1])) if found[1] == "c" else ""), ""
			at += bool(found) and not found[2]
		else:
			text, reads, at = text or "c" in word, reads or "s" in word, at + bool({"o", "O"} & set(word))
	if text:
		return plain("".join(words[at:at + 1])), ""
	return "", None if reads or at >= len(words) or plain(words[at]) in _INPUT else words[at]


def named(command):
	"""[(word, name patterns or None)]: the paths in the words of COMMAND that what it prints can lead to, as in Command.given."""
	if command.name == "find":
		places, only = roots(command)
		return [(w, only) for w in places]
	words = [w for w in command.words[1:] if not w.startswith("-")]
	if command.name in ("grep", "egrep", "fgrep", "rg") and "-e" not in command.words:
		del words[:1]	# what it looks for
	return [(os.path.dirname(w.rstrip("/")) or "." if command.name == "dirname" else w, None) for w in words]


def printed(command):
	"""The text that COMMAND prints, as far as it is known: the words of echo and printf, the here-document of cat and tee."""
	if command.name in ("echo", "printf"):
		return plain(" ".join(w for w in command.words[1:] if not w.startswith("-"))).replace("\\n", "\n")
	return (command.text or "\n".join(printed(c) for c in command.piped)) if command.name in ("cat", "tee") else ""


def roots(command):
	"""(folders that the `find` COMMAND looks in, the name patterns it is limited to; none = everything)."""
	words = command.words[1:]
	at = _skip([w if re.fullmatch(r"-[HLPEXdsx]+|-O\d", w) else "x" for w in words], "")
	end = next((i for i in range(at, len(words)) if words[i][:1] in ("-", "(", "!")), len(words))
	return words[at:end] or ["."], _names([plain(w) for w in words[end:]])


def _names(words):
	"""The name patterns that the find expression WORDS is limited to; () when one of its alternatives (-o) takes other names too."""
	stack, no, at = [(False, [()])], False, 0	# for every open bracket: whether it is negated, the patterns of each alternative
	while at < len(words):
		word, found = words[at], ()
		at += 1
		if word in ("-exec", "-execdir", "-ok", "-okdir"):	# the words of another command
			at = next((i + 1 for i in range(at, len(words)) if words[i] == ";" or words[i] == "+" and words[i - 1] == "{}"), len(words))
		elif word in ("-name", "-iname"):
			found, at = tuple(words[at:at + 1]), at + 1
		elif word in ("-o", "-or", ","):
			stack[-1][1].append(())
		elif word == "(":
			stack.append((no, [()]))
		elif word == ")" and len(stack) > 1:
			no, parts = stack.pop()
			found = sum(parts, ()) if all(parts) else ()
		if found and not no:
			stack[-1][1][-1] += found
		no = word in ("!", "-not")
	parts = [p for _, group in stack for p in group]
	return sum(parts, ()) if all(parts) else ()


def joined(cwd, word):
	"""The absolute path of WORD in the folder CWD; None when it is relative and the folder is not known."""
	path = os.path.expanduser(PC.posix_path(word))
	return os.path.join(cwd, path) if cwd else path if os.path.isabs(path) else None


_STARTS = r"system|popen|run|call|check_call|check_output|getoutput|getstatusoutput|Popen|exec[lv]\w*|spawn[lv]\w*|posix_spawnp?|create_subprocess_\w+"


def started_from_python(text):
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
