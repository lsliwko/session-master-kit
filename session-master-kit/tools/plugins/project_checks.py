"""Checks of common project rules: each one is off until its setting switches it on (PLUGINS.md "project_checks").

Settings "plugins": {"project_checks": {...}}:
  "protected": {"folders": [..], "scripts": [..]}   folders never read or changed; scripts (names or patterns) never started
  "release_gate": true or {"commands": [regex], "review": true, "per_day": N}   no publishing without the user's recorded yes
  "links": true        no commit which moves or deletes a document that other files still link to
  "loose_files": true  no temporary files in the repository; new files of docs/ and tools/ go into the folder layout
  "large_files": true or MB (default 95)   no file above the limit added to git
  "line_ends": true    a file with Windows line ends keeps them
  "browser": true      a headless browser gets --use-mock-keychain (macOS asks for the keychain otherwise)
  "rule_checks": true  claim and status name the rules without a Check line
  "demo_install": true or {"commands": [regex]}   no install while a demo (`tooling.busy`) is open
A refusal names the way on. A guard against mistakes, not against tricks: paths built from variables are not seen.
An error of a check gives no decision, except for the release gate, which then refuses.
"""
import datetime
import fnmatch
import html
import json
import os
import re
import subprocess
import sys
from urllib.parse import unquote

from smk.session import shell_commands

version = "1.0.0"
requires = ">=10.2"

API = None
RULES_FILES = {}	# project key -> its rules file, from the settings
ADDED = {}	# project key -> folder of the registered projects
TOOLING = {}	# the home's tooling settings (where the ledger is)
GIT_ENV = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.quotepath", "GIT_CONFIG_VALUE_0": "off"}
FILE_TOOLS = ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "Grep", "Glob")
CHANGE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
READERS = {"cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "ugrep", "ls", "find", "cp", "mv", "rm", "sed", "awk",
	"wc", "file", "unzip", "tar", "du", "diff", "cd", "rsync", "open", "nl", "strings"}
RUNNERS = re.compile(r"python[\d.]*|node|bash|sh|zsh|source|\.")
DOCS_TOP = {"index.md", "hard-rules.md", "handover.md", "tools.md"}
TEMPORARY = re.compile(r"\.(log|tmp|bak|orig|rej|swp)$|~$")


def setting(name):
	return API.config().get(name)


def options(name):
	"""The setting NAME as a dict: {} for `true`."""
	value = setting(name)
	return value if isinstance(value, dict) else {}


def under(path, root):
	return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def full(path, cwd):
	return os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(path)))


def projects():
	"""{key: folder} of the home and the registered projects."""
	found = {"home": os.path.normpath(API.project_dir)}
	for key, folder in ADDED.items():
		found[key] = os.path.normpath(folder)
	return found


def project_of(path):
	"""(key, folder) of the project which holds PATH (the deepest one), else (None, None)."""
	found = [(len(root), key, root) for key, root in projects().items() if under(path, root)]
	return max(found)[1:] if found else (None, None)


def commands(command, cwd):
	"""[(program, words, folder, parsed command)] of a shell text, wrappers and variables dropped."""
	out = []
	for c in shell_commands.read(command, cwd, os.environ):
		if c.remote:
			continue
		words = [shell_commands.plain(w) for w in c.words]
		while words and (re.match(r"\w+=", words[0]) or os.path.basename(words[0]) in ("nice", "nohup", "env", "time", "caffeinate", "sudo")):
			drop = words.pop(0)
			while words and os.path.basename(drop) in ("nice", "caffeinate") and words[0].startswith("-"):
				if words.pop(0) == "-n" and words:
					words.pop(0)
		if words:
			out.append((os.path.basename(words[0]), words, str(c.cwd or cwd or ""), c))
	return out


def git(root, *args):
	done = subprocess.run(["git", "--no-optional-locks", "-C", root] + list(args), capture_output=True, text=True, errors="replace",
		timeout=4, env=dict(os.environ, **GIT_ENV))
	if done.returncode and not (args[0] == "grep" and done.returncode == 1 and not done.stderr):	# git grep: 1 = no match
		raise OSError(done.stderr.strip()[:200] or "git %s: exit %d" % (args[0], done.returncode))
	return done.stdout


# --- protected places ----------------------------------------------------------------------------------------------------------------

def protected_path(path):
	"""The refusal when PATH lies in a protected folder, else None."""
	_key, root = project_of(path)
	for folder in options("protected").get("folders", []):
		place = full(folder, root or API.project_dir)
		if under(path, place):
			return ("BLOCKED (protected place): %s is a protected folder: never read, search or change it. Use the current folders and leave "
				"it out of searches by name. The list: plugins.project_checks.protected." % folder)
	return None


def protected_script(script, folder):
	path = full(script, folder)
	_key, root = project_of(path)
	rel = os.path.relpath(path, root).replace(os.sep, "/") if root else path
	for pattern in options("protected").get("scripts", []):
		if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(os.path.basename(path), pattern):
			return ("BLOCKED (protected place): %s is a script which only the user starts. Ask the user to run it. The list: "
				"plugins.project_checks.protected." % script)
	return None


def protected_command(name, words, folder):
	runner = RUNNERS.fullmatch(name)
	script = next((w for w in words[1:] if not w.startswith("-")), "") if runner else words[0]
	reason = protected_script(script, folder) if script and ("/" in script or runner) else None
	if reason or name not in READERS:
		return reason
	skip, pattern = False, name in ("grep", "egrep", "fgrep", "rg", "ugrep", "sed", "awk")	# their first operand is no path
	for word in words[1:]:
		if skip:
			skip = False
		elif word in ("-e", "--regexp", "-f", "--exclude", "--exclude-dir", "-g", "--glob"):
			skip, pattern = True, pattern and word not in ("-e", "--regexp", "-f")
		elif pattern and not word.startswith("-"):
			pattern = False
		elif not word.startswith(("-", ":!", ":(exclude", "!")):
			reason = protected_path(full(word, folder))
			if reason:
				return reason
	return protected_path(os.path.normpath(folder)) if folder else None


# --- loose files and line ends ------------------------------------------------------------------------------------------------------

def layout_reason(path):
	"""Only for files which do not exist yet."""
	if os.path.exists(path):
		return None
	_key, root = project_of(path)
	if not root or path == root:
		return None
	rel = os.path.relpath(path, root).replace(os.sep, "/")
	parts = rel.split("/")
	if parts[0] == ".smk":
		return None
	if TEMPORARY.search(rel):
		return "BLOCKED (loose files): no temporary files in a repository. Write %s into your work folder or into .smk/tmp/." % parts[-1]
	if len(parts) == 2 and parts[0] == "docs" and parts[1] not in DOCS_TOP:
		return "BLOCKED (loose files): only %s lie directly in docs/. Put %s into a folder below docs/." % (", ".join(sorted(DOCS_TOP)), parts[1])
	if len(parts) == 2 and parts[0] == "tools" and parts[1] != "README.md":
		return "BLOCKED (loose files): nothing lies loose in tools/. Put %s into a folder below tools/." % parts[1]
	return None


def created_reason(command, cwd):
	"""The new files which a shell command makes, as far as the text of the command says them."""
	from smk.session import write_places
	for c in shell_commands.read(command, cwd, os.environ):
		if c.name in ("rm", "rmdir", "unlink", "mkdir", "chmod"):
			c.words = []
		for w in write_places.shell_writes([c]):
			path, source = shell_commands.plain(w.path), w.source or ""
			if w.whole or shell_commands.UNKNOWN in w.path or re.search(r"[*?\[]|%s", w.path) or re.search(r"[*?\[]", source) or os.path.isdir(shell_commands.plain(source)):
				continue
			reason = layout_reason(os.path.normpath(path))
			if reason:
				return reason
	return None


def line_end_reason(tool_input, path):
	try:
		with open(path, "rb") as f:
			crlf = b"\r\n" in f.read(65536)
	except OSError:
		return None
	content = str(tool_input.get("content") or "")
	if crlf and "\n" in content and "\r\n" not in content:
		return "BLOCKED (line ends): %s has Windows line ends (CRLF) and keeps them. Use Edit, or write the content with CRLF." % os.path.basename(path)
	return None


# --- headless browsers ---------------------------------------------------------------------------------------------------------------

BROWSER_FLAG = re.compile(r"--(?:headless|remote-debugging-port)")
BROWSER_RUN = re.compile(r"--headless|--remote-debugging-port|\.(?:sh|bash|zsh|command|py|mjs|cjs|js|ts)\b|\b(?:node|bash|sh|zsh|source)\b")
MOCK = "--use-mock-keychain"
BROWSER = re.compile(r"(?i)chrom(?:e|ium)|msedge|microsoft[ -]edge|\bbrave\b")
BROWSER_PROGRAM = re.compile(r"(?:google[ -])?chrome(?:[ -](?:stable|beta|dev|canary|headless-shell|for testing))*|chromium(?:-browser)?"
	r"|(?:microsoft[ -])?(?:ms)?edge(?:-stable)?|brave(?:[ -]browser)?")
SHELL_EXT, CODE_EXT = (".sh", ".bash", ".zsh", ".command"), (".py", ".mjs", ".cjs", ".js", ".ts")
STARTS = re.compile(r"\b(?:spawn|spawnSync|execFile|execFileSync|execSync|exec|Popen|launch)\s*\(|\bsubprocess\.|\bos\.(?:system|exec|spawn|posix_spawn)")
ARGUMENT = re.compile(r"""[\s'"`\[(,=]--(?:headless|remote-debugging-port)""")


def code_fault(text):
	"""A Python or JavaScript text which starts a browser with one of the flags and names no mock keychain."""
	if MOCK in text or not BROWSER_FLAG.search(text):
		return False
	text = re.sub(r"(?m)^\s*(?:#|//).*$", "", text)
	return bool(ARGUMENT.search(text) and BROWSER.search(text) and STARTS.search(text))


def browser_command(c, words, text):
	if not any(w.startswith(("--headless", "--remote-debugging-port")) for w in words[1:]) or MOCK in words:
		return False
	if BROWSER_PROGRAM.fullmatch(c.name):
		return True
	if c.name == "open":
		return any(BROWSER.search(w) for w in words[1:])
	return shell_commands.UNKNOWN in c.words[0] and bool(BROWSER.search(text))


def shell_fault(text, cwd):
	if MOCK in text or not BROWSER_FLAG.search(text):
		return False
	return any(c.words and browser_command(c, [shell_commands.plain(w) for w in c.words], text)
		for c in shell_commands.read(text, cwd, os.environ))


def script_fault(path, text):
	"""TEXT as the content of the file PATH; only scripts are looked at."""
	if path.endswith(SHELL_EXT):
		return shell_fault(text, os.path.dirname(path))
	if path.endswith(CODE_EXT):
		return code_fault(text)
	if "." in os.path.basename(path) or not text.startswith("#!"):
		return False
	return shell_fault(text, os.path.dirname(path)) if re.match(r"#!.*\b(?:ba|z|da)?sh\b", text) else code_fault(text)


def keychain_refusal(what):
	return ("BLOCKED (browser in tests): %s starts Chrome, Chromium, Edge or Brave with --headless or --remote-debugging-port without "
		"--use-mock-keychain; macOS then asks for the keychain. Give the browser both flags: --use-mock-keychain --password-store=basic." % what)


def read_start(path):
	try:
		if os.path.isfile(path):
			with open(path, encoding="utf-8", errors="replace") as f:
				return f.read(300000)
	except OSError:
		pass
	return ""


def browser_file_reason(tool, tool_input, path):
	if tool == "Write":
		text = str(tool_input.get("content") or "")
	else:	# the file as it will be
		text = read_start(path)
		for e in tool_input.get("edits") or [tool_input]:
			old, new = str(e.get("old_string") or ""), str(e.get("new_string") or "")
			text = text.replace(old, new, -1 if e.get("replace_all") else 1) if old else text + new
	return keychain_refusal(os.path.basename(path)) if script_fault(path, text) else None


def browser_shell_reason(command, cwd):
	"""The line itself, a script file which it writes, or a script file which it runs (only that file is read)."""
	for c in shell_commands.read(command, cwd, os.environ):
		if not c.words or c.remote:
			continue
		words, folder = [shell_commands.plain(w) for w in c.words], str(c.cwd or cwd or "")
		if browser_command(c, words, command):
			return keychain_refusal("this command")
		for target in list(c.writes) + (c.words[1:] if c.name == "tee" else []):
			target = shell_commands.plain(target)
			if not target.startswith("-") and script_fault(full(target, folder), shell_commands.printed(c)):
				return keychain_refusal(os.path.basename(target))
		interpreter = c.name.startswith("python") or c.name == "node"
		if RUNNERS.fullmatch(c.name):
			code = c.code if c.name.startswith("python") else ""
			if c.name == "node":
				code = next((words[i + 1] for i, w in enumerate(words[:-1]) if w in ("-e", "-p", "--eval", "--print")), c.text or "")
			if code and code_fault(code):
				return keychain_refusal("the program text of this command")
			if "--check" in words or (c.name in ("bash", "sh", "zsh") and "-n" in words):
				continue
			script = next((w for w in words[1:] if not w.startswith("-")), "")
		else:
			script = words[0] if "/" in words[0] else ""
		if script and shell_commands.UNKNOWN not in script:
			path = full(script, folder)
			text = read_start(path)
			if not BROWSER_FLAG.search(text):
				continue
			if "." not in os.path.basename(path) and RUNNERS.fullmatch(c.name):
				fault = code_fault(text) if interpreter else shell_fault(text, folder)
			else:
				fault = script_fault(path, text)
			if fault:
				return keychain_refusal(os.path.basename(path))
	return None


# --- commits: large files and links -------------------------------------------------------------------------------------------------

# records which keep old paths on purpose
OLD_PLACE = re.compile(r"(^|/)(agent-status|task-outcomes|archive|history|handovers)/|(^|/)docs/tasks/|(^|/)(CHANGELOG|HISTORY)\.md$|-history\.md$")
LINK_START = re.compile(r"\]\([\s>]*<?|(?m:^)[ \t>]*\[[^\]\n]+\]:[\s>]*<?|\]:[ \t]*<?|\b(?:href|src)\s*=[\s>]*[\"']?")
WORD = re.compile(r"\S*")
CLOSED = {"<": re.compile(r"[^<>\n]*(?=>)"), "\"": re.compile(r"[^\"\n]*(?=\")"), "'": re.compile(r"[^'\n]*(?=')")}
NAME_END = r"(?![\w/-]|\.\w)"


def link_targets(text):
	"""The target of each link of TEXT as it is written."""
	for start in LINK_START.finditer(text):
		closed = start[0][-1] in CLOSED and CLOSED[start[0][-1]].match(text, start.end())
		target, depth = (closed or WORD.match(text, start.end()))[0], 0
		for m in re.finditer(r"\\.|[()]", target) if start[0].startswith("](") and not closed else ():
			depth += (m[0] == "(") - (m[0] == ")")
			if depth < 0:
				target = target[:m.start()]
				break
		yield target


def plain_text(text, root):
	return re.sub(r"\\([^\w\s]|_)", r"\1", unquote(html.unescape(text))).replace(root + "/", "")


def names_doc(text, name, old, root):
	"""True when TEXT of the file NAME holds the path of the doc OLD, or one link to it."""
	if re.search(r"(?<![\w./-])" + re.escape(old) + NAME_END, plain_text(text, root)):
		return True
	for target in link_targets(text):
		target = plain_text(target, root)
		for end in [m.end() for m in re.finditer(re.escape(os.path.basename(old)) + NAME_END, target)]:
			if os.path.normpath(target[:end].lstrip("/") if target[0] == "/" else os.path.join(os.path.dirname(name), target[:end])) == old:
				return True
	return False


def matched_lines(out):
	"""(file, line with the line before it) of `git grep -z -B1` output."""
	found, last, before = [], None, ""
	for row in out.split("\n"):
		name, nul, line = row.partition("\0")
		if nul:
			found.append((name, before + "\n" + line if name == last else line))
		last, before = name, line
	return found


def link_reason(root, changed):
	"""A doc which is moved or deleted leaves no link to its old path: HEAD with the CHANGED files as they are now."""
	gone = [n for n in changed if n.startswith("docs/") and n.endswith(".md") and not os.path.lexists(os.path.join(root, n))]
	if not gone:
		return None
	words = ["-e", ".md", "--or", "-e", "%", "--or", "-e", "&"]
	head = [(n.split(":", 1)[1], line) for n, line in matched_lines(git(root, "grep", "-z", "-B1", "-I", "-F", *words, "HEAD", "--", "*.md"))]
	rows = [(n, line) for n, line in head if n not in changed]
	new = [n for n in changed if n.endswith(".md") and os.path.isfile(os.path.join(root, n))]
	if new:
		rows += matched_lines(git(root, "grep", "--untracked", "-z", "-B1", "-I", "-F", *words, "--", *new))
	rows = [(n, line, plain_text(line, root)) for n, line in rows if not OLD_PLACE.search(n)]
	for old in gone:
		base = os.path.basename(old)
		files = dict.fromkeys(n for n, line, plain in rows if base in plain and names_doc(line, n, old, root))
		if files:
			return "BLOCKED (links): these files still link to %s: %s. Correct them in the same commit." % (old, ", ".join(list(files)[:5]))
	return None


def large_reason(root, names):
	limit = setting("large_files")
	limit = 95 if limit is True else limit
	for name in names:
		path = os.path.join(root, name)
		if os.path.isfile(path) and os.path.getsize(path) > limit * 1000 * 1000:
			return ("BLOCKED (large files): %s is over %g MB. Keep it out of git, or pack and split it. The limit: "
				"plugins.project_checks.large_files." % (name, limit))
	return None


def commit_files(words, folder):
	"""(root, files which the call adds or commits, is it a commit) of `git add|commit` or `master.py git-commit`, else None."""
	name = os.path.basename(words[0])
	if any(os.path.basename(w) == "master.py" for w in words[:3]) and "git-commit" in words and "--" in words:
		cut = words.index("--")
		key = words[words.index("--project") + 1] if "--project" in words[:cut - 1] else "home"
		root, named = projects().get(key), words[cut + 1:]
		if not root or not named:
			return None
		changed = git(root, "diff", "HEAD", "--name-only", "--no-renames", "--relative", "--", *named).splitlines()
		return root, changed + git(root, "ls-files", "--others", "--exclude-standard", "--", *named).splitlines(), True
	if name != "git":
		return None
	args, where = words[1:], folder
	while args and args[0].startswith("-"):
		flag = args.pop(0)
		if flag in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") and args:
			value = args.pop(0)
			where = full(value, where) if flag == "-C" else where
	if not args or args[0] not in ("add", "commit"):
		return None
	verb, rest = args[0], args[1:]
	try:
		root = git(where, "rev-parse", "--show-toplevel").strip()
	except FileNotFoundError:
		print("project_checks: Git is unavailable. Cannot preview files for git %s." % verb, file=sys.stderr)
		return None
	except OSError:
		print("project_checks: Cannot identify the Git work tree for git %s. Check the working folder." % verb, file=sys.stderr)
		return None
	if verb == "add":
		rest = [w for w in rest if w not in ("-p", "--patch", "-i", "--interactive", "-e", "--edit")]
		try:
			lines = git(where, "add", "--dry-run", *rest).splitlines()
		except OSError:
			print("project_checks: git add preview failed in %r. Check the path %r." % (where, rest[-1] if rest else "."), file=sys.stderr)
			return None
		return root, [m[1] for m in (re.match(r"(?:add|remove) '(.*)'$", line) for line in lines) if m], False
	changed = git(root, "diff", "--cached", "--name-only", "--no-renames").splitlines()
	if any(w == "--all" or re.fullmatch(r"-[a-zA-Z]*a[a-zA-Z]*", w) for w in rest):
		changed += git(root, "diff", "--name-only", "--no-renames").splitlines()
	if "--" in rest:
		changed += git(where, "diff", "HEAD", "--name-only", "--no-renames", "--", *rest[rest.index("--") + 1:]).splitlines()
	return root, changed, True


def commit_reason(words, folder):
	found = commit_files(list(words), folder)
	if not found:
		return None
	root, names, commit = found
	reason = large_reason(root, names) if setting("large_files") else None
	if not reason and commit and setting("links"):
		reason = link_reason(root, names)
	return reason


# --- release gate -------------------------------------------------------------------------------------------------------------------

PUBLISH = (r"gh release create\b", r"npm publish\b", r"(?:python[\d.]* -m )?twine upload\b", r"mvn(?:w)? .*\bdeploy\b",
	r"cargo publish\b", r"docker push\b", r"git (?:-C \S+ )?push\b.*(?:--tags|--follow-tags| v?\d+\.\d+)")
VERSION = re.compile(r"(?<![\w.])v?(\d+(?:\.\d+)+(?:[-+][0-9A-Za-z]+(?:[.+-][0-9A-Za-z]+)*)?)(?![\w.])")	# the whole tag
TAG_END = r"(?![-+.]?\w)"	# the tag named ends here: a preview tag and its final tag are two releases


def chose_it(answer, prompt, wanted):
	"""True when ANSWER is the letter of the option of PROMPT which releases WANTED, alone or with the words of the option."""
	m = re.fullmatch(r"(?s)\(?([a-z])\)?(?:[ \t.:]+(.*))?", answer.strip(), re.I)
	if not m:
		return False
	plain = lambda text: " ".join(re.sub(r"[*_`]", "", text).split()).rstrip(".").lower()
	for found in re.finditer(r"(?ims)^\W*\(%s\)[ \t]*(.*?)(?=^\W*\([a-z]\)|\n\s*\n|\Z)" % m[1], prompt):
		words = plain(found[1])
		if re.match(r"(?:release|publish) v?%s%s" % (re.escape(wanted.lower()), TAG_END), words):
			return plain(m[2] or "") in ("", words)
	return False


def recorded_yes(wanted, key):
	"""True when the latest decision of all questions of project KEY which offer `Release WANTED` chose it."""
	from smk.ledger import places, revisions
	path = places.configured_ledger(API.project_dir, TOOLING)
	if not os.path.isfile(path):
		return False
	offered = re.compile(r"(?im)^\W*\([a-z]\)[ \t]*[*_`]*(?:release|publish)[ \t]+v?%s%s" % (re.escape(wanted), TAG_END))
	values, decisions = revisions.load(path).values, []
	for name, question in values.items():
		if not re.match(r"Q\d+$", name) or question.get("project_id", "home") != key:
			continue
		prompt, decision = "", None
		for i in range(1, question.get("last", 0) + 1):
			turn = values.get("%s/%d" % (name, i)) or {}
			text = str(turn.get("text") or "")
			if turn.get("turn") == "answer" and turn.get("side") != "master" and not turn.get("closure"):
				if offered.search(prompt):
					decision = (str(turn.get("ts") or ""), chose_it(text, prompt, wanted))
			elif turn.get("turn") in ("add", "reopen") or turn.get("ask"):
				prompt, decision = text, None
		if decision:
			decisions.append(decision)
	return bool(decisions) and max(decisions, key=lambda d: d[0])[1]


def stored(name, default):
	try:
		with open(API.state_path(name), encoding="utf-8") as f:
			return json.load(f)
	except FileNotFoundError:
		return default


def store(name, value):
	path = API.state_path(name)
	new = "%s.%d.new" % (path, os.getpid())
	with open(new, "w", encoding="utf-8") as f:
		json.dump(value, f)
	sys.modules["smk_platform_compat"].replace_atomic(new, path)


def release_reason(words, folder):
	gate = options("release_gate")
	line = " ".join([os.path.basename(words[0])] + words[1:])
	if not any(re.match(p, line) for p in gate.get("commands", PUBLISH)):
		return None
	key, root = project_of(os.path.normpath(folder or API.project_dir))
	key, root = key or "home", root or API.project_dir
	found = VERSION.search(line)
	wanted = found[1] if found else read_start(os.path.join(root, "VERSION")).strip().lstrip("v")
	if not wanted:
		return "BLOCKED (release gate): the version of this release is unknown. Name it in the command or in the file VERSION of the project."
	if not recorded_yes(wanted, key):
		return ("BLOCKED (release gate): no recorded yes of the user for release %s. Ask with the option line `(a) Release %s`, record the answer "
			"(dashboard or `master.py q-answer`), then repeat." % (wanted, wanted))
	if gate.get("review") and stored("reviews.json", {}).get("%s %s" % (key, wanted)) is None:
		return ("BLOCKED (release gate): no passed review recorded for release %s. With a batch in state `passed`: "
			"`master.py release-review %s BATCH`." % (wanted, wanted))
	limit = gate.get("per_day")
	if limit:
		today, done = datetime.date.today().isoformat(), stored("published.json", [])
		done = [row for row in done if row[0] == today]
		if [today, key, wanted] not in done:
			if len(done) >= limit:
				return ("BLOCKED (release gate): at most %d releases a day, and today has %d (%s). Release %s tomorrow." % (
					limit, len(done), ", ".join(row[2] for row in done), wanted))
			store("published.json", done + [[today, key, wanted]])
	return None


def release_review(args):
	"""`master.py release-review VERSION BATCH [--project KEY]`: record the passed batch which reviewed the release."""
	from smk.upkeep import batch
	# A malformed project option must never record the review against the home project.
	project = args[2:]
	valid = not project or (len(project) == 2 and project[0] == "--project" and project[1].strip() and not project[1].startswith("--"))
	if len(args) < 2 or not valid or not args[0].lstrip("v").strip() or args[0].startswith("--") or not args[1].isdigit():
		print("usage: master.py release-review VERSION BATCH [--project KEY]")
		return 1
	key = project[1] if project else "home"
	found = batch.read()["batches"].get(args[1])
	if type(found) is not dict or found.get("project") != key or found.get("state") not in ("passed", "installed"):
		print("release-review: batch %s is not a passed batch of project %s (`master.py batch`)" % (args[1], key))
		return 1
	version = args[0].lstrip("v")
	releases = {change["release"] for change in found.get("changes", []) if change.get("release")}
	if releases and version not in releases:
		print("release-review: batch %s is tagged for %s, not %s" % (args[1], ", ".join(sorted(releases)), version))
		return 1
	with API.lock("reviews") as held:
		if not held:
			print("release-review: the review records are in use, nothing was recorded; repeat the command")
			return 1
		store("reviews.json", dict(stored("reviews.json", {}), **{"%s %s" % (key, version): args[1]}))
	print("release %s of project %s: review recorded (batch %s)" % (args[0], key, args[1]))
	return 0


# --- demo and install, rules without a check ---------------------------------------------------------------------------------------

def demo_reason(words):
	line = " ".join([os.path.basename(words[0])] + words[1:])
	master = any(os.path.basename(w) == "master.py" for w in words[:3])
	installs = (master and ("merge-copies" in words and "--dry" not in words and "--dry-run" not in words
		or "batch" in words and "install" in words))
	patterns = options("demo_install").get("commands", [r".*\binstall\.py\b"])
	if not installs and not any(re.match(p, line) for p in patterns):
		return None
	from smk.agents import demos
	if not demos.busy_matches():
		return None
	return ("BLOCKED (demo open): a demo or app that the user is looking at is open, so nothing is installed now. Wait until it is closed "
		"(`master.py demo-open`), or queue the install: `master.py after-demo add -- COMMAND`.")


def unchecked(path):
	"""Numbers of the rules of the file PATH which name no `Check:`; blanks `<...>` do not count."""
	found, number, text = [], None, ""
	for line in read_start(path).splitlines() + ["## end"]:
		start = re.match(r"\s{0,3}(\d+[a-z]?)\.\s", line)
		if start or line.startswith("#"):
			if number and "Check:" not in text and not re.match(r"\s*\**<", text):
				found.append(number)
			number, text = (start[1], line[start.end():]) if start else (None, "")
		else:
			text += "\n" + line
	return found


def rule_lines():
	if not setting("rule_checks"):
		return []
	out = []
	for key, root in projects().items():
		name = RULES_FILES.get(key) or "docs/hard-rules.md"
		missing = unchecked(os.path.join(root, name))
		if missing:
			out.append("rules without a `Check:` line in %s of project %s: %s (add `Check: PATH or COMMAND` or `Check: none, WHY`)"
				% (name, key, ", ".join(missing)))
	return out


# --- entry ---------------------------------------------------------------------------------------------------------------------------

def shell_reason(command, data):
	cwd = str(data.get("cwd") or "")
	parsed = commands(command, cwd)
	if setting("release_gate"):
		for _name, words, folder, _c in parsed:
			try:
				reason = release_reason(words, folder)
			except Exception as ex:
				reason = "BLOCKED (release gate): the check could not run (%s: %s). Remove the cause and repeat." % (type(ex).__name__, str(ex)[:200])
			if reason:
				return reason
	for name, words, folder, _c in parsed:
		reason = protected_command(name, words, folder) if setting("protected") else None
		if not reason and setting("demo_install"):
			reason = demo_reason(words)
		if not reason and (setting("links") or setting("large_files")):
			reason = commit_reason(words, folder)
		if reason:
			return reason
	reason = created_reason(command, cwd) if setting("loose_files") else None
	if not reason and setting("browser") and BROWSER_RUN.search(command):
		reason = browser_shell_reason(command, cwd)
	return reason


def file_reason(tool, tool_input, data):
	path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path") or "")
	if not path:
		return None
	path = full(path, str(data.get("cwd") or ""))
	reason = protected_path(path) if setting("protected") else None
	if reason or tool not in CHANGE_TOOLS:
		return reason
	if tool == "Write" and setting("loose_files"):
		reason = layout_reason(path)
	if not reason and tool == "Write" and setting("line_ends"):
		reason = line_end_reason(tool_input, path)
	if not reason and setting("browser"):
		reason = browser_file_reason(tool, tool_input, path)
	return reason


def check(tool, tool_input, data):
	if not API.config():
		return None
	if tool == "Bash":
		reason = shell_reason(str(tool_input.get("command") or ""), data)
	elif tool in FILE_TOOLS:
		reason = file_reason(tool, tool_input, data)
	else:
		return None
	return ("deny", reason) if reason else None


def register(api):
	global API
	API = api
	from smk.session import home
	rows = home.PROJECTS.rows if home.PROJECTS else {}
	ADDED.update({key: row["folder"] for key, row in rows.items()})
	TOOLING.update(home.TOOLING)
	RULES_FILES.update({key: row.get("hard_rules") for key, row in rows.items()})
	RULES_FILES["home"] = home.CONFIG.get("hard_rules_file")
	api.hook_check(check)
	api.on_claim(rule_lines)
	api.on_status(rule_lines)
	api.command("release-review", release_review, help="record the passed batch which reviewed a release", args="VERSION BATCH [--project KEY]", min_args=2)
