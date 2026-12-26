"""Keep the master session to orchestration: no code, no picture analysis, no long investigation of its own.

Applies only to the session that holds the master lock; agents (also native sub-agents), reviewers and other sessions pass.
Settings "plugins": {"master_orchestrate": {"code": "refuse", "pictures": "refuse", "investigate": "hint"}} with off | hint | refuse,
"delegate" (the text that says how to start an agent), "large_file_lines" (400), "inline_lines" (15), "search_hint_after" (6).
Exception: master.py master-allow "REASON" [--minutes 10], logged, counted in status. If the check fails, the call passes (no safety rule).
"""
import json
import os
import re
import shlex
import sys
import time

version = "1.0.0"
requires = ">=10.2"

DEFAULTS = {"code": "refuse", "pictures": "refuse", "investigate": "hint", "large_file_lines": 400, "inline_lines": 15, "search_hint_after": 6,
            "delegate": "write a brief (master.py brief JOB --task N) and start an agent for it"}
CODE = r"(?:java|kt|scala|sbt|py|pyw|sh|bash|zsh|command|js|mjs|cjs|ts|jsx|tsx|html?|css|scss|xml|brd|properties|sql|c|h|cpp|hpp|go|rs|rb|pl|ps1|bat|cmd|swift|clp|gradle)"
CODE_FILE = re.compile(r"(?:\.%s|(?:^|/)(?:Makefile|Dockerfile))$" % CODE, re.I)
MEDIA = re.compile(r"\.(?:png|jpe?g|gif|webp|bmp|tiff?|heic|pdf|mp4|mov|avi|mkv|webm)$", re.I)
# files the author puts into the chat
# documents and briefs are the master's own, whatever their name ends with
FREE = re.compile(r"(?:^|/)docs/|(?:^|/)tools/agents/briefs/|/\.claude/projects/[^/]+/memory/")
CHAT_MEDIA = re.compile(r"/\.claude/(?:image-cache|uploads)/|/TemporaryItems/|/codex-clipboard")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch")
MAX_MINUTES = 60
INTERPRETER = re.compile(r"^(?:python[\d.]*|bash|sh|zsh|node|ruby|perl|swift)$")
WRAPPERS = ("nice", "env", "time", "nohup", "caffeinate", "timeout", "sudo", "command", "exec", "then", "do", "else", "!")
BUILDS = ("mvn", "mvnw", "gradle", "gradlew", "ant", "javac", "pytest", "sbt", "xcodebuild", "cargo", "make")
TEST_SCRIPT = re.compile(r"(?:^|/)(?:run-tests?[\w-]*|test-[\w-]+|test_[\w-]+|[\w-]+-tests?|run-packs|run-parallel|run-it|compile)\.(?:sh|py)$")
CHECKS = re.compile(r"(?:^|/)tools/checks/|(?:^|/)session-master-kit/|--self-test|--smoke|--help|--dry-run|--report|--status|--check\b")
PY_OPEN = re.compile(r"""\bopen\s*\(\s*((?:[^(),\n]|\([^()\n]*\))+?)\s*,\s*(?:mode\s*=\s*)?["'](?:[wax][bt]?\+?|r[bt]?\+)["']""")
PY_WRITE_TEXT = re.compile(r"""((?:[\w.]+(?:\([^()\n]*\))?))\.write_(?:text|bytes)\s*\(""")
PY_CODE_NAME = re.compile(r"""["']([^"'\s]*\.%s)["']""" % CODE, re.I)
PICTURE_PROGRAM = re.compile(r"\b(?:from|import)\s+(?:PIL|cv2|numpy_image|imageio|skimage)\b|\bimport Vision\b|VNDetect|VNRecognize")
PICTURE_COPY = re.compile(r"\.(?:thumbnail|resize)\s*\(")
_HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(\\?)([\"']?)([A-Za-z_][\w-]*)\2")


def _is_code(path):
	return bool(CODE_FILE.search(path)) and not FREE.search(path)


def _split_documents(command):
	"""(command without here-document bodies, [(line that starts the document, body)])."""
	lines, out, docs, i = command.split("\n"), [], [], 0
	while i < len(lines):
		line = lines[i]
		out.append(line)
		i += 1
		for match in _HEREDOC.finditer(line):
			if line[:match.start()].count("'") % 2 or line[:match.start()].count('"') % 2:
				continue	# "<<" inside a quoted text
			body = []
			while i < len(lines) and lines[i].strip() != match.group(3):
				body.append(lines[i])
				i += 1
			i += 1
			docs.append((line, "\n".join(body)))
	return "\n".join(out), docs


def _segments(text):
	"""Simple commands of TEXT as (words, redirect targets); quoted text stays one word."""
	lexer = shlex.shlex(text.replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars="();<>|&")
	lexer.whitespace_split = True
	lexer.commenters = ""
	words, targets, redirect, comment = [], [], False, False
	for token in lexer:
		if token and set(token) <= set("();<>|&"):
			if ">" in token:
				if words and words[-1].isdigit():
					words.pop()
				redirect = not token.endswith(">&")
			elif "<" in token:
				redirect = False
				words.append("<")
			else:
				if words or targets:
					yield words, targets
				words, targets, redirect, comment = [], [], False, False
			continue
		if comment or token.startswith("#"):
			comment = True
		elif redirect:
			targets.append(token)
			redirect = False
		else:
			words.append(token)
	if words or targets:
		yield words, targets


def _program(words):
	"""(name, arguments) behind variables and wrappers such as nice -n 20 or env A=1."""
	i = 0
	while i < len(words):
		word = words[i]
		if re.match(r"^\w+=", word) or os.path.basename(word) in WRAPPERS:
			i += 1
		elif i and (word.startswith("-") or re.match(r"^\d+[smh]?$", word)):
			i += 1
		else:
			return os.path.basename(word), words[i + 1:], word
	return "", [], ""


def _inline(words_of_command, docs):
	"""Program texts that the command hands to an interpreter: -c/-e arguments and here-documents."""
	out = []
	for words, _ in words_of_command:
		name, args, _raw = _program(words)
		if INTERPRETER.match(name):
			for flag, value in zip(args, args[1:]):
				if flag in ("-c", "-e"):
					out.append((name, value))
	for line, body in docs:
		try:
			for words, _ in _segments(_HEREDOC.sub(" ", line)):
				name = _program(words)[0]
				if INTERPRETER.match(name):
					out.append((name, body))
		except ValueError:
			pass
	return out


def _picture_command(name, args):
	"""True when an image or video tool does more than make a small or converted copy."""
	text = " ".join(args)
	if name in ("tesseract", "compare", "identify", "montage"):
		return name != "identify" or "-verbose" in args or "-format" in args and "%[pixel" in text
	if name == "sips":
		return bool(re.search(r"(?:^| )(?:-c|--cropToHeightWidth|--cropOffset)(?: |$)", text))
	if name in ("magick", "convert", "mogrify"):
		if args[:1] in (["identify"], ["compare"], ["montage"]):
			return _picture_command(args[0], args[1:])
		return bool(re.search(r"(?:^| )(?:-crop|-compose|-composite|txt:|histogram:|info:)", text))
	if name == "ffmpeg":
		return bool(re.search(r"crop=|select=|tile=|fps=|-vframes|-frames:v|-ss ", text))
	return False


def _python_writes(body):
	"""Code files a Python program opens for writing: the target itself, else (target unknown) any code file it names."""
	for match in list(PY_OPEN.finditer(body)) + list(PY_WRITE_TEXT.finditer(body)):
		target = match.group(1)
		named = PY_CODE_NAME.findall(target)
		if not named and re.match(r"^\w+$", target):
			value = re.search(r"""(?m)(?:^|;)\s*(?:for\s+)?%s\s*(?:=|in)\s*(.*)$""" % target, body)
			if value:
				named = PY_CODE_NAME.findall(value.group(1))
				if not named and re.search(r"""["'][^"'\s]*\.\w+["']""", value.group(1)):
					continue	# a file of another kind
		elif not named and re.search(r"""["'][^"'\s]*\.\w+["']""", target):
			continue
		named = named or PY_CODE_NAME.findall(body)
		if named:
			return named[:1]
	return []


def _write_refusals(segments, programs, docs):
	"""Code files that the shell command writes itself. A finished patch from a file is installing, not coding."""
	found = []
	for words, targets in segments:
		found += [t for t in targets if _is_code(t)]
		name, args, _raw = _program(words)
		if name == "tee":
			found += [a for a in args if _is_code(a)]
		elif name in ("sed", "gsed", "perl") and any(re.match(r"^-[a-zA-Z0-9]*i|^--in-place", a) for a in args):
			found += [a for a in args[1:] if _is_code(a) and " " not in a]
		elif name == "patch" and not any(a in ("--dry-run", "-C", "--check", "--version") for a in args):
			if any("patch" in line.split() or "apply_patch" in line.split() for line, _ in docs):
				found.append("a patch typed by hand")
	for name, body in programs:
		if name.startswith("python"):
			found += [p for p in _python_writes(body) if not FREE.search(p)]
	return found


def _resolve(path, cwd):
	path = os.path.expanduser(path)
	return path if os.path.isabs(path) else os.path.join(cwd or ".", path)


def _lines(path, limit):
	"""True when the file PATH has more than LIMIT lines."""
	try:
		if os.path.getsize(path) < limit * 8:
			return False
		with open(path, "rb") as f:
			return f.read(4_000_000).count(b"\n") > limit
	except OSError:
		return False


def _searches(name, args):
	"""True when a simple command looks something up in source files."""
	if name in ("grep", "egrep", "fgrep", "rg", "ugrep"):
		files = [a for a in args if not a.startswith("-")][1:]
		return bool(files) and any(CODE_FILE.search(a) or a.endswith("/") or re.search(r"(?:^|/)(?:src|session-master-kit|tools)(?:/|$)", a) or a == "." for a in files)
	if name == "find":
		return any(re.search(r"(?:^|/)(?:src|session-master-kit|tools)(?:/|$)", a) or CODE_FILE.search(a) for a in args)
	if name in ("sed", "cat", "head", "tail", "awk"):
		return any(CODE_FILE.search(a) and " " not in a for a in args) and "-i" not in args and "-f" != (args[:1] or [""])[0]
	return name in ("code-search.py",)


def shell_findings(command, cwd, settings):
	"""([(rule, what)], searched) for one shell command."""
	found, searched = [], False
	text, docs = _split_documents(command)
	try:
		segments = list(_segments(text))
	except ValueError:
		return found, searched
	programs = _inline(segments, docs)
	for what in _write_refusals(segments, programs, docs)[:1]:
		found.append(("code", "writes " + what[-80:]))
	long_at = settings["inline_lines"]
	for name, body in programs:
		if PICTURE_PROGRAM.search(body) and not PICTURE_COPY.search(body):
			found.append(("pictures", "an inline program analyses a picture"))
		records = re.search(r"""\.md["']""", body) and not _python_writes(body)	# rewriting a handover or a status file
		if len([ln for ln in body.split("\n") if ln.strip()]) > long_at and not records:
			found.append(("investigate", "inline %s program of more than %d lines" % (name, long_at)))
	for words, _targets in segments:
		name, args, raw = _program(words)
		if not name:
			continue
		if _picture_command(name, args):
			found.append(("pictures", "%s on a picture or video" % name))
		script, rest = raw, args
		if INTERPRETER.match(name):
			if "-c" in args or "-n" in args and name in ("bash", "sh", "zsh"):
				script = ""
			elif "-m" in args:
				module = args[args.index("-m") + 1:][:1]
				script = ""
				if module and module[0] in ("pytest", "unittest"):
					found.append(("investigate", "a test run (%s)" % module[0]))
			else:
				script = next((a for a in args if not a.startswith("-") and a != "<"), "")
		whole = " ".join(words)
		if name in BUILDS and not CHECKS.search(whole) and not (name == "make" and args[:1] == ["-n"]):
			found.append(("investigate", "a build or test run (%s)" % name))
		elif script and TEST_SCRIPT.search(script) and not CHECKS.search(whole):
			found.append(("investigate", "a test or build run (%s)" % os.path.basename(script)))
		if name == "cat":
			for a in rest:
				if CODE_FILE.search(a) and _lines(_resolve(a, cwd), settings["large_file_lines"]):
					found.append(("investigate", "reads all of the large file " + os.path.basename(a)))
		searched = searched or _searches(name, args) or os.path.basename(script) == "code-search.py"
	return found, searched


def classify(tool, inp, cwd, settings):
	"""([(rule, what)], searched) for one tool call of the master."""
	if tool in ("Bash", "shell", "exec_command", "local_shell"):
		command = inp.get("command") or inp.get("cmd") or ""
		if isinstance(command, list):
			command = command[-1] if len(command) > 2 and command[1] in ("-c", "-lc") else shlex.join(map(str, command))
		return shell_findings(str(command), inp.get("workdir") or cwd, settings)
	path = str(inp.get("file_path") or inp.get("notebook_path") or inp.get("path") or "")
	if tool in EDIT_TOOLS:
		paths = [path] if path else []
		if tool == "apply_patch":
			paths += re.findall(r"(?m)^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$", str(inp.get("command") or inp.get("input") or ""))
		code = next((p for p in paths if _is_code(p)), None)
		return ([("code", "writes " + os.path.basename(code))] if code else []), False
	if tool in ("Read", "view_image"):
		if (tool == "view_image" or MEDIA.search(path)) and not CHAT_MEDIA.search(path):
			return [("pictures", "looks at " + os.path.basename(path)[-60:])], False
		whole = not inp.get("offset") and not inp.get("limit")
		if tool == "Read" and whole and CODE_FILE.search(path) and _lines(path, settings["large_file_lines"]):
			return [("investigate", "reads all of the large file " + os.path.basename(path))], False
		return [], bool(CODE_FILE.search(path))
	return [], False


ADVICE = {"code": "The master does not write code: %(delegate)s.",
          "pictures": "The master does not analyse pictures: have an agent look and report in words (%(delegate)s). A small copy for the author and sending it stay free.",
          "investigate": "Long investigation, builds and test runs belong to an agent: %(delegate)s; or search with code-search.py and read line ranges."}
LAST = ' Last way: master.py master-allow "why" --minutes 10.'


def message(findings, settings):
	"""(refusal text or None, hint text or None) for FINDINGS under SETTINGS."""
	refuse, hint = [], []
	for rule, what in findings:
		level = settings.get(rule)
		if level == "refuse":
			refuse.append((rule, what))
		elif level == "hint":
			hint.append((rule, what))
	def text(rows):
		rule, what = rows[0]
		return "%s. %s" % (what, ADVICE[rule] % settings)
	return (text(refuse) + LAST if refuse else None), (text(hint) if hint else None)


def is_master(data):
	"""True when the call comes from the session that holds the master lock, itself (not a sub-agent or started agent)."""
	if data.get("agent_id") or data.get("agentId") or data.get("rootConversationId") not in (None, data.get("conversationId")):
		return False
	from smk.session import agent_commands, master_lock, processes
	lock = master_lock.read_lock() or {}
	if not lock.get("pid"):
		return False
	session, owner = data.get("session_id"), lock.get("session_id")
	if session and owner and str(session) != str(owner):
		return False
	if os.environ.get("SMK_AGENT_JOB") and agent_commands.started_agent():
		return False
	if session and owner:
		return True
	return master_lock.owner_mismatch(lock, processes.session_pid(), session) is None


def register(api):
	def settings():
		return dict(DEFAULTS, **api.config())

	def load(name, default):
		try:
			with open(api.state_path(name), encoding="utf-8") as f:
				return json.load(f)
		except (OSError, ValueError):
			return default

	def save(name, value):
		path = api.state_path(name)
		with open(path + ".tmp", "w", encoding="utf-8") as f:
			json.dump(value, f)
		sys.modules["smk_platform_compat"].replace_atomic(path + ".tmp", path)

	def broken(exc):
		"""Log a failed check once per kind of error."""
		kind = "%s: %s" % (type(exc).__name__, str(exc)[:200])
		seen = load("errors.json", [])
		if kind not in seen:
			save("errors.json", (seen + [kind])[-20:])
			api.log("check failed, call passed:", kind)

	def allowed():
		return any(row.get("until", 0) > time.time() for row in load("allow.json", []))

	def searches_in_a_row(session, searched, after):
		row = load("search.json", {})
		count = row.get("count", 0) if row.get("session") == session else 0
		new = count + 1 if searched else 0
		if new != count:
			save("search.json", {"session": session, "count": new})
		return new >= after and new % after == 0

	def check(tool, tool_input, data):
		try:
			command = str(tool_input.get("command") or tool_input.get("cmd") or "")
			if "master-allow" in command and re.search(r"\bmaster\.py\S*\s+master-allow\s+[^-\s]", command) and (data.get("agent_id") or data.get("agentId")):
				return "deny", "only the master itself allows an exception."
			cfg = settings()
			if all(cfg.get(rule) == "off" for rule in ADVICE):
				return None
			findings, searched = classify(tool, tool_input, data.get("cwd"), cfg)
			if not findings and not searched and tool not in ("Bash", "Read"):
				return None
			if not is_master(data):
				return None
			if cfg.get("investigate") != "off" and searches_in_a_row(data.get("session_id"), searched, cfg["search_hint_after"]):
				findings = findings + [("search", "%d searches in a row" % load("search.json", {}).get("count", 0))]
			if not findings or allowed():
				return None
			refusal, hint = message([f for f in findings if f[0] in ADVICE], cfg)
			if refusal:
				return "deny", refusal
			if any(f[0] == "search" for f in findings):
				hint = "Many searches in a row: give this investigation to an agent (%s)." % cfg["delegate"]
			if hint:	# added to the context of the session; no decision, so the permission flow stays as it is
				from smk.providers import protocol
				protocol.emit_context_injection(data.get("_protocol"), "PreToolUse", "HINT: " + hint)
		except Exception as exc:
			try:
				broken(exc)
			except Exception:
				pass
		return None

	def today():
		day = time.strftime("%Y-%m-%d")
		return [row for row in load("allow.json", []) if row.get("at", "").startswith(day)]

	def status():
		rows = today()
		if not rows:
			return None
		return "master-allow today: %d (%s)" % (len(rows), "; ".join("%s %s, %d min" % (r["at"][11:16], r["reason"], r["minutes"]) for r in rows[-10:]))

	def allow(args):
		from smk.session import agent_commands, master_lock, processes
		usage = 'usage: master.py master-allow "REASON" [--minutes 10]'
		args, minutes = list(args), 10
		if "--minutes" in args:
			i = args.index("--minutes")
			value = args[i + 1] if i + 1 < len(args) else ""
			if not value.isdigit() or not 0 < int(value) <= MAX_MINUTES:
				print("--minutes takes 1 to %d" % MAX_MINUTES, file=sys.stderr)
				return 2
			minutes = int(value)
			del args[i:i + 2]
		reason = " ".join(args).strip()
		if not reason or reason.startswith("-"):
			print(usage, file=sys.stderr)
			return 2
		if agent_commands.started_agent() or not (master_lock.read_lock() or {}).get("pid") or master_lock.master_blocks(processes.session_pid()):
			print("only the master allows an exception", file=sys.stderr)
			return 2
		now = time.time()
		with api.lock("allow"):
			save("allow.json", (load("allow.json", []) + [{"at": time.strftime("%Y-%m-%d %H:%M:%S"), "until": now + minutes * 60, "minutes": minutes, "reason": reason[:200]}])[-200:])
		api.log("master-allow", minutes, "min:", reason[:200])
		print("allowed until %s: %s" % (time.strftime("%H:%M", time.localtime(now + minutes * 60)), reason))

	api.hook_check(check)
	api.command("master-allow", allow, help="let the master do an agent's work for a while, with a logged reason", args='"REASON" [--minutes N]', min_args=1)
	api.on_status(status)
