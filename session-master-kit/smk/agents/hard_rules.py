"""The hard-rules file by kind of job: `master.py rules` and the rules line of `brief --kind` (submodule of master.py, bound as M).

A rule or heading may carry a tag on its first line: `[for: art, board]`. The kinds are the task categories (config `task_categories`).
Which jobs get a rule, first match wins: its own tag; the tag of the rule it belongs to (8a -> 8, 3.1 -> 3, same section); the tag of
the heading above it; else every job. Whatever is in doubt goes to every job: no tag, `all`, an unknown or misspelt kind, a tag
without its closing bracket. A file that cannot be split safely (unclosed code fence or comment) is always given whole.

Split form: the setting `hard_rules_areas` (`projects.KEY.hard_rules_areas`) names a folder of area files beside the rules file, which
is then the short core that every job reads. A job gets the core and the area files of its kinds, always whole. The first heading of an
area file says which: `# Dashboard [for: ui] [files: dashboard*, *.css]` (no `[for:]` = every job; `files` = names by which the
launcher finds the area in a brief or task). `--kind` also takes area names; an unknown word gives every file.
"""
import fnmatch
import os
import re
import sys
from smk.ledger import access
from smk.base.errors import KitError

M = globals().get("M")	# supplied by master._submod

_TAG = re.compile(r"\[\s*for\s*:([^\]]*)(\]?)", re.I)
_ID = r"\d+(?:\.\d+)*[A-Za-z0-9]*"
_RULE = re.compile(r"(?:(?:\*\*|__)?(%s)[.)](?:\*\*|__)?|[-*+])\s+" % _ID)
_HEAD = re.compile(r"(#{1,6})(?:\s+|$)(?:(%s)[.):]?\s)?" % _ID)


def known_kinds():
	"""The kinds a tag or `--kind` may name: the task categories, lower case."""
	return tuple(str(c).lower() for c in access.current(M._submod).T_CATEGORIES)


def rules_file():
	"""Path of the hard-rules file as configured (`hard_rules_file`, relative to the project)."""
	return str(M.CONFIG.get("hard_rules_file") or "docs/hard-rules.md")


def _key(key=None):
	"""The registered project KEY, else the selected or working-folder project; None without a registry."""
	reg = getattr(M, "PROJECTS", None)
	return (key or reg.current()) if reg else None


def rules_name(key=None):
	"""The hard-rules file as briefs and messages name it: the configured relative path for the home project, the absolute path of
	the project's own `hard_rules` file for an added project, else the home file as an absolute path."""
	key = _key(key)
	if not key or key == "home":
		return rules_file()
	return M.PROJECTS.own_file(key, "hard_rules") or os.path.join(M.REPO, rules_file())


def rules_path(key=None):
	"""Absolute path of the hard-rules file that applies to the project KEY (default: the selected or working-folder project)."""
	return os.path.join(M.REPO, rules_name(key))


def areas_dir(key=None):
	"""The folder of area files that applies to the project KEY, or None when its rules are one file."""
	key = _key(key)
	if key and key != "home" and M.PROJECTS.own_file(key, "hard_rules"):
		return M.PROJECTS.own_file(key, "hard_rules_areas")
	folder = M.CONFIG.get("hard_rules_areas")
	return os.path.join(M.REPO, os.path.expanduser(str(folder))) if folder else None


_FILES = re.compile(r"\[\s*files\s*:([^\]]*)\]", re.I)


def areas(key=None):
	"""{name: (path, kinds or None for every job, file patterns)} of the area files, by name; None when the rules are one file. A
	configured folder that cannot be read is an error, so that rules are never lost without a word."""
	folder = areas_dir(key)
	if not folder:
		return None
	found = {}
	try:
		for name in sorted(os.listdir(folder)):
			if not name.endswith(".md"):
				continue
			path = os.path.join(folder, name)
			with open(path, encoding="utf-8-sig", errors="replace") as f:
				head = next((line for line in f if line.startswith("#")), "")
			tag = line_tag(head, known_kinds() + ("master",))
			files = tuple(p.strip().lower() for body in _FILES.findall(head) for p in body.split(",") if p.strip())
			area = name[:-3].lower()
			if area in found:
				raise KitError("rules: two area files have the same name but for the case: %s and %s in %s; rename one"
				               % (os.path.basename(found[area][0]), name, folder))
			found[area] = (path, tag[0] if tag else None, files)
	except OSError as ex:
		raise KitError("rules: cannot read the area folder %s (%s)" % (folder, ex.strerror or ex))
	return found


def pick(found, words):
	"""(area names, unknown words) for the kinds or area names WORDS among the areas FOUND; an unknown word gives every area."""
	chosen, unknown = set(), []
	every = {n for n, (_p, kinds, _f) in found.items() if kinds is None}
	for word in words:
		if word != "master" and (word in found or word in known_kinds()):
			chosen.update(every)
		if word in found:
			chosen.add(word)
		if word in known_kinds() or word == "master":
			chosen.update(n for n, (_p, kinds, _f) in found.items() if kinds and word in kinds)
		elif word not in found:
			unknown.append(word)
	return [n for n in found if unknown or n in chosen], unknown


def shown(path, key=None, absolute=False):
	"""An area file as briefs name it: relative for the home project, else absolute."""
	key = _key(key)
	if not absolute and (not key or key == "home"):
		return os.path.relpath(path, M.REPO).replace(os.sep, "/")
	return path


def command(key=None):
	"""The `master.py rules` command line as a brief writes it (without options of its own)."""
	key = _key(key)
	script = os.path.join(M.KIT_DIR, "master.py") if key and key != "home" else M.KIT_REL + "/master.py"
	return "python3 -I %s rules%s" % ('"%s"' % script if " " in script else script,
	                                  " --project %s" % key if key and key != "home" else "")


def job_line(chosen, found, kinds=None, key=None, absolute=False, how=""):
	"""The sentence of a brief that names the core and the area files of the job."""
	files = [rules_name(key) if not absolute else rules_path(key)] + [shown(found[n][0], key, absolute) for n in chosen]
	return "Read %s first (whole): the hard rules for this job%s%s. Work of another area: `%s --area NAME` first (names: %s)" % (
		", ".join(files), " (kinds: %s)" % ",".join(kinds) if kinds else "", how, command(key), ", ".join(n for n in found if n != "master"))


def detect(found, text):
	"""Area names whose `files` patterns match a word or path of TEXT (the master's area is never found this way)."""
	words = set()
	for token in re.findall(r"[\w./*-]+", text.lower()):
		token = token.strip("./-*")
		if token:
			words.update((token, token.rsplit("/", 1)[-1]))
	return [n for n, (_p, _k, patterns) in found.items() if n != "master" and any(fnmatch.fnmatch(w, p) for p in patterns for w in words)]


def task_texts(tasks):
	"""The texts of the open TASKS, for finding the areas of a job; "" when they cannot be read."""
	try:
		ledger = access.current(M._submod)
		opened = ledger.t_load()[1]
		return "\n".join(str(ledger.t_find(n, opened)) for n in tasks or ())
	except Exception:
		return ""


def launch_line(brief, key=None, explicit=None, extra=""):
	"""The line a launcher puts before a brief, else "": split form only, and only when the brief names no area file and no rules
	command of its own, or the master names kinds or areas (EXPLICIT, `a,b`) at the start. EXTRA: task texts, read with the brief to
	find the areas."""
	found = areas(key)
	if found is None:
		return ""
	if not explicit:
		if any(os.path.basename(os.path.dirname(p)) + "/" + os.path.basename(p) in brief.replace(os.sep, "/") for p, _k, _f in found.values()):
			return ""
		if re.search(r"""master\.py["']?\s+rules\s[^\n`]*--(?:kind|area)\s""", brief):
			return ""
	if explicit:
		chosen, _unknown = pick(found, [w for w in re.split(r"[,\s]+", explicit.lower()) if w])
		how = " (named by the master)"
	else:
		# the rules files, the status file and the report format are in every brief and say nothing about the work
		text = re.sub(r"\S*(?:hard-rules\.md|docs/agent-status/)\S*", " ", brief + "\n" + extra)
		chosen = detect(found, text)
		if chosen:	# a file without a tag is for every job
			chosen = [n for n in found if n in chosen or found[n][1] is None]
		how = " (chosen by the launcher from the files the brief and task name)"
		if not chosen:
			chosen, how = [n for n in found if n != "master"], " (the launcher found no area in the brief, so every area)"
	print("# rules of this job: core + %s%s" % (", ".join(chosen) or "no area", how), file=sys.stderr)
	return job_line(chosen, found, key=key, absolute=bool(_key(key) not in (None, "home")), how=how) + ".\n\n"


_CODE_KINDS = ("code", "hard", "fix", "review")
_GIVEN = """# Rules and project files, given whole

The files below are whole and current. They count as read: where the brief, a rules line or a project text says to read one of them,
that is done; do not open them with a tool. Read with a tool only what is not here (another rules area: `master.py rules --area NAME`).
Your status file still starts with the `Hard rules read:` line the brief asks for.
"""


def fixed_part(key, kind, root, handover):
	"""-> (text, claudeMdExcludes) of the beginning that every agent of the project KEY and job KIND gets, ("", []) without hard
	rules. Order: rules core, shared rules, the project's instruction files, the rules areas of the kind by name. Nothing of the
	job (name, folder, date, brief, task) goes in, so that the text is byte-equal and comes from the prompt cache. ROOT: the folder
	the job starts in. A CLAUDE.md there that imports the file HANDOVER (the master's) is replaced by the text without it."""
	row = M.PROJECTS.rows[key] if M.PROJECTS else {}
	found = areas(key) or {}
	core = rules_path(key)
	if not found and not os.path.isfile(core):
		return "", []
	join = lambda name: os.path.normpath(os.path.join(root, os.path.expanduser(name)))
	named = [join(n) for n in row.get("rules", ["AGENTS.md"])]
	kinds = re.split(r"[,\s]+", kind)
	words = {"code" if k in _CODE_KINDS else k for k in kinds} | ({"test"} if "test" in kinds else set())
	words.discard("master")
	shared = [n for n in named if os.path.basename(n) != "AGENTS.md"] + [p for p, kinds, _f in found.values() if kinds is None]
	project = [n for n in named if os.path.basename(n) == "AGENTS.md"]
	excludes, extra = [], {}
	claude = join("CLAUDE.md")
	if key == "home" or not M.PROJECTS:	# the host loads the instruction files of this folder itself
		try:
			with open(claude, encoding="utf-8-sig", errors="replace") as f:
				lines = f.read().splitlines(True)
		except FileNotFoundError:	# no host file imports the project's instruction files: they are given here
			lines = None
		except OSError:
			lines = []
		given, lines = lines is None, lines or []
		imports, fenced = {}, False	# line number -> file; a line which names no file is text
		for number, line in enumerate(lines):
			if line.lstrip().startswith(("```", "~~~")):
				fenced = not fenced
			elif not fenced and line.startswith("@"):
				target = join(line[1:].strip())
				if target == join(handover) or os.path.isfile(target):
					imports[number] = target
		if join(handover) in imports.values():
			excludes = [claude, join("AGENTS.md")]
			extra[claude] = "".join(l for number, l in enumerate(lines) if number not in imports)
			project = [join("AGENTS.md")] + [p for p in imports.values() if p != join(handover)] + [claude]
		elif not given:
			project = []
	tagged = [p for p, kinds, _f in found.values() if kinds and words & kinds]
	texts = []
	bases = [root, M.PROJECTS.folder(key) if M.PROJECTS else M.REPO]

	def shown_as(path):
		"""PATH from the folder of the job or project, so that a copy of the job does not change the bytes."""
		for base in bases:
			try:
				name = os.path.relpath(path, base)
			except ValueError:	# another drive
				continue
			if name.split(os.sep)[0] != os.pardir:
				return name.replace(os.sep, "/")
		return path

	for path in dict.fromkeys(os.path.normpath(p) for p in [core] + shared + project + tagged):
		if path in extra:
			texts.append("Contents of %s:\n\n%s" % (shown_as(path), extra[path]))
			continue
		try:
			with open(path, encoding="utf-8-sig", errors="replace") as f:
				texts.append("Contents of %s:\n\n%s" % (shown_as(path), f.read()))
		except OSError:
			if path != os.path.normpath(core):
				print("agent-run: rules file %s cannot be read" % path, file=sys.stderr)
	return ("\n".join([_GIVEN] + texts), excludes) if texts else ("", [])


def parse_kinds(text, key=None):
	"""List of kinds of a `--kind` value (`code` or `code,test`); exit 2 for an empty value or an unknown kind, so that a typo never
	hides rules. With area files, area names count too and an unknown word is allowed: it gives every file."""
	kinds = [k for k in re.split(r"[,\s]+", text.lower()) if k]
	found = areas(key)
	bad = [k for k in kinds if k not in known_kinds() and k not in (found or ())]
	if found is not None and kinds:
		if bad and pick(found, bad)[1]:
			print("# rules: unknown kind %s: every rules file is given" % ", ".join(pick(found, bad)[1]), file=sys.stderr)
		return list(dict.fromkeys(kinds))
	if bad or not kinds:
		raise KitError("--kind: %s; kinds: %s (without --kind: every rule; or read %s whole)" % (
			"unknown kind " + ", ".join(bad) if bad else "a kind is missing", ", ".join(known_kinds()), rules_name()), code=2)
	return list(dict.fromkeys(kinds))


def _plain(line):
	"""LINE without its `code spans`, where a tag or comment mark is only an example."""
	return re.sub(r"`[^`]*`", "", line)


def line_tag(line, known):
	"""(kinds, unknown words) of the tags on LINE; None without a tag. Kinds None = every job."""
	tags = _TAG.findall(_plain(line))
	if not tags:
		return None
	words = [w for body, _end in tags for w in re.split(r"[,\s]+", body.lower()) if w]
	unknown = [w for w in words if w not in known and w != "all"] + ["no closing ]" for _body, end in tags if not end]
	return (None if unknown or "all" in words or not words else frozenset(words)), unknown


def _parents(num):
	"""Numbers of the rules NUM belongs to, nearest first: 8a1 -> 8a, 8."""
	parts = re.findall(r"\.?\d+|[A-Za-z]+", num)
	return ["".join(parts[:i]) for i in range(len(parts) - 1, 0, -1)]


def split_rules(text, known):
	"""(blocks, problem) of the rules file TEXT. The blocks joined are TEXT again; a block is a heading, a rule with its continuation
	lines and indented sub-rules, or a paragraph that belongs to no rule. PROBLEM names why the file cannot be split, else ""."""
	blocks, fence, comment, blank, limit = [], "", False, True, 4
	for no, line in enumerate(text.splitlines(True), 1):
		bare, body = line.strip(), line.expandtabs(4)
		indent = len(body) - len(body.lstrip())
		new = None
		if not fence and not comment and bare:
			head, rule = _HEAD.match(bare), _RULE.match(bare)
			prev = blocks[-1] if blocks else None
			if indent < limit and head:
				new = {"type": "head", "level": len(head.group(1)), "id": head.group(2)}
			elif indent < limit and rule:
				new = {"type": "rule", "id": rule.group(1), "width": indent + rule.end()}
			elif re.match(r"(=+|--+)$", bare) and not blank and prev["type"] == "text" and len(prev["lines"]) == 1:
				prev.update(type="head", level=1 if bare[0] == "=" else 2)	# heading underlined with === or ---
			elif not prev or blank and indent < limit or prev["type"] == "head":
				new = {"type": "text", "id": None}
		if new:
			blocks.append(dict(new, line=no, lines=[], tag=line_tag(line, known)))
			# a line indented less than the rule's text starts something new; 1-2 spaces may only align the numbers (" 9." above "10.")
			limit = min(3, new.get("width", 4))
		if not blocks:
			blocks.append({"type": "text", "id": None, "line": no, "lines": [], "tag": None})
		blocks[-1]["lines"].append(line)
		if fence:
			fence = "" if bare.startswith(fence) else fence
		elif not comment and bare[:3] in ("```", "~~~"):
			fence = bare[:3]
		else:
			rest = _plain(line)
			comment = rest.rfind("<!--") > rest.rfind("-->") if "<!--" in rest else comment and "-->" not in rest
		blank = not bare
	return blocks, "unclosed code fence" if fence else "unclosed comment" if comment else ""


def resolve(blocks):
	"""Set `kinds` (None = every job), `why` (where the tag comes from) and `parents` (headings above) on every block."""
	heads, rules, last, last_num = [], {}, None, None
	for b in blocks:
		if b["type"] == "head":
			heads = [h for h in heads if h["level"] < b["level"]]
			rules, last, last_num = {}, None, None
		b["parents"] = list(heads)
		up = next((rules[p] for p in _parents(b["id"]) if p in rules), None) if b["type"] == "rule" and b["id"] else None
		if b["tag"]:
			b["kinds"], b["why"] = b["tag"][0], "unknown: " + ", ".join(b["tag"][1]) if b["tag"][1] else ""
		elif up:
			b["kinds"], b["why"] = up["kinds"], "from " + up["id"]
		elif heads:
			b["kinds"], b["why"] = heads[-1]["kinds"], "from heading" if heads[-1]["kinds"] else ""
			# a paragraph (or a bullet after a numbered rule) may continue the rule before it: the jobs of that rule get it too
			before = last if b["type"] == "text" else last_num if b["type"] == "rule" and not b["id"] else None
			if before and b["kinds"]:
				b["kinds"] = before["kinds"] and b["kinds"] | before["kinds"]
		else:
			b["kinds"], b["why"] = None, ""
		if b["type"] == "head":
			heads.append(b)
		elif b["type"] == "rule":
			last = b
			if b["id"]:
				rules[b["id"]] = last_num = b
	return blocks


def select(text, kinds=None):
	"""(blocks, left-out labels, problem) of the rules TEXT for KINDS (None = all); every block gets `on` (True = goes to these jobs). A
	heading stays when something below it stays."""
	blocks, problem = split_rules(text, known_kinds())
	resolve(blocks)
	for b in blocks:
		b["on"] = bool(not kinds or problem or b["kinds"] is None or b["kinds"] & set(kinds))
	for b in blocks:
		if b["on"]:
			for h in b["parents"]:
				h["on"] = True
	ids = [b["id"] for b in blocks if b["id"]]
	left = []
	for b in blocks:
		b["label"] = "line %d" % b["line"] if not b["id"] else b["id"] if ids.count(b["id"]) == 1 else "%s (line %d)" % (b["id"], b["line"])
		# a heading without a number is named by what is below it
		if not b["on"] and (b["type"] != "head" or b["id"] or not any(h is b for x in blocks for h in x["parents"])):
			left.append(b["label"])
	return blocks, left, problem


def read_rules(key=None):
	"""Text of the project's hard-rules file; exit 1 when it cannot be read."""
	path = rules_path(key)
	try:
		with open(path, encoding="utf-8-sig", errors="replace") as f:
			return f.read()
	except OSError as ex:
		raise KitError("rules: cannot read %s (%s)" % (path, ex.strerror or ex))


def summary(blocks, left, problem, kinds, key=None):
	"""The closing line: how many rules apply, the numbers left out and the full file."""
	rules = [b for b in blocks if b["type"] == "rule"]
	return "Rules for %s: %d of %d; left out: %s%s (full file: %s)" % (
		", ".join(kinds) if kinds else "every kind", sum(b["on"] for b in rules), len(rules), ", ".join(left) or "none",
		"; file not split: " + problem if problem else "", rules_name(key))


def cli(args):
	"""`rules [--project KEY] [--kind K[,K]] [--list]`: print the rules for the kinds word for word (no --kind: all), or one line per
	rule with --list. `--project` (handled by the command table) and SESSION_MASTER_PROJECT_ID pick the registered project."""
	args = list(args)
	usage = "usage: master.py rules [--project KEY] [--kind K[,K] | --area NAME[,NAME]] [--list]"
	kind = M._opt(args, "--kind", usage=usage)
	area = M._opt(args, "--area", usage=usage)
	listing = "--list" in args
	rest = [a for a in args if a != "--list"]
	if rest:
		sys.stderr.write("%s\n  unknown argument(s): %s\n" % (usage, " ".join(rest)))
		return 2
	found = areas()
	if area is not None:
		names = [n for n in re.split(r"[,\s]+", area.lower()) if n]
		if found is None or kind is not None or not names or any(n not in found for n in names):
			raise KitError("--area: %s" % ("the rules of this project are one file (no `hard_rules_areas`)" if found is None else
			               "not with --kind" if kind is not None else "areas: " + ", ".join(found)), code=2)
		print(_texts(found[n][0] for n in names), end="")
		return 0
	if found is not None:
		return _cli_split(found, parse_kinds(kind) if kind is not None else None, listing)
	kinds = parse_kinds(kind) if kind is not None else None
	blocks, left, problem = select(read_rules(), kinds)
	if listing:
		for b in blocks:
			if b["type"] == "rule" or b["tag"]:
				who = ", ".join(sorted(b["kinds"])) if b["kinds"] else "all"
				print("%s%-8s %-28s %s" % (("+ " if b["on"] else "- ") if kinds else "", b["label"], who + (" (%s)" % b["why"] if b["why"] else ""),
				                           b["lines"][0].strip()[:80]))
	else:
		text = "".join("".join(b["lines"]) for b in blocks if b["on"])
		print(text + ("" if text.endswith("\n") else "\n"))
	print(summary(blocks, left, problem, kinds))
	return 0


def _texts(paths):
	"""The files PATHS, each ending with a newline, with a blank line between them."""
	texts = []
	for path in paths:
		try:
			with open(path, encoding="utf-8-sig", errors="replace") as f:
				texts.append(f.read().rstrip("\n") + "\n")
		except OSError as ex:
			raise KitError("rules: cannot read %s (%s)" % (path, ex.strerror or ex))
	return "\n".join(texts)


def _cli_split(found, kinds, listing):
	"""`rules` for a project with area files: the core and the areas of KINDS (None = all) whole, or one line per file."""
	chosen = pick(found, kinds)[0] if kinds else list(found)
	if listing:
		for name, path in [("core", rules_path())] + [(n, found[n][0]) for n in found]:
			numbers = [b["id"] for b in split_rules(_texts([path]), known_kinds())[0] if b["type"] == "rule" and b["id"]]
			who = ", ".join(sorted(found[name][1])) if name in found and found[name][1] else "all"
			print("%s%-20s %-28s %s" % (("+ " if name == "core" or name in chosen else "- ") if kinds else "", name, who, " ".join(numbers)))
	else:
		print(_texts([rules_path()] + [found[n][0] for n in chosen]))
	left = [n for n in found if n not in chosen]
	print("Rules for %s: core + %s; not loaded: %s%s" % (", ".join(kinds) if kinds else "every kind", ", ".join(chosen) or "no area",
	      ", ".join(left) or "none", " (`%s --area NAME` prints one)" % command() if left else ""))
	return 0


def brief_text(text, kinds, absolute=False, key=None):
	"""Brief TEXT whose "read the whole rules file" is replaced by the `rules --kind` command; ABSOLUTE: full paths (work in another
	repo). KEY: the registered project whose hard rules apply (its key goes into the command). Without that sentence the text stays
	as it is and a note is printed."""
	own = bool(key and key != "home")
	name = rules_name(key) if own else rules_file()
	old = re.search(r"Read (?:%s|docs/hard-rules\.md) first(?: \(whole\))?" % re.escape(name), text)
	if not old:
		print("# master.py brief: --kind has no effect: the template has no \"Read %s first (whole)\"" % name, file=sys.stderr)
		return text
	found = areas(key)
	if found is not None:
		chosen = pick(found, kinds)[0]
		print("# master.py brief: rules of this job: core + %s" % (", ".join(chosen) or "no area"), file=sys.stderr)
		return text[:old.start()] + job_line(chosen, found, kinds, key, absolute or own) + text[old.end():]
	script = M.KIT_REL + "/master.py"
	full = name
	if absolute or own:
		script, full = os.path.join(M.KIT_DIR, "master.py"), os.path.join(M.REPO, name)
	if " " in script:
		script = '"%s"' % script
	line = "Run `python3 -I %s rules %s--kind %s` first, read its whole output (the hard rules for this job; on an error or cut output read %s whole)" % (
		script, "--project %s " % key if own else "", ",".join(kinds), full)
	text = text[:old.start()] + line + text[old.end():]
	text = re.sub(r"Hard rules read: (?:%s|docs/hard-rules\.md)" % re.escape(name), lambda _m: "Hard rules read: %s (%s)" % (name, ", ".join(kinds)), text)
	if os.path.isfile(os.path.join(M.REPO, name)):
		print("# master.py brief: " + summary(*select(read_rules(key if own else "home"), kinds), kinds=kinds, key=key if own else "home"), file=sys.stderr)
	return text
