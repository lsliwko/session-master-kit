"""The hard-rules file by kind of job: `master.py rules` and the rules line of `brief --kind` (submodule of master.py, bound as M).

A rule or heading may carry a tag on its first line: `[for: art, board]`. The kinds are the task categories (config `task_categories`).
Which jobs get a rule, first match wins: its own tag; the tag of the rule it belongs to (8a -> 8, 3.1 -> 3, same section); the tag of
the heading above it; else every job. Whatever is in doubt goes to every job: no tag, `all`, an unknown or misspelt kind, a tag
without its closing bracket. A file that cannot be split safely (unclosed code fence or comment) is always given whole.
"""
import os
import re
import sys
from smk.base.errors import KitError

_TAG = re.compile(r"\[\s*for\s*:([^\]]*)(\]?)", re.I)
_ID = r"\d+(?:\.\d+)*[A-Za-z0-9]*"
_RULE = re.compile(r"(?:(?:\*\*|__)?(%s)[.)](?:\*\*|__)?|[-*+])\s+" % _ID)
_HEAD = re.compile(r"(#{1,6})(?:\s+|$)(?:(%s)[.):]?\s)?" % _ID)


def known_kinds():
	"""The kinds a tag or `--kind` may name: the task categories, lower case."""
	return tuple(str(c).lower() for c in M._submod("ledger").T_CATEGORIES)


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


def parse_kinds(text):
	"""List of kinds of a `--kind` value (`code` or `code,test`); exit 2 for an empty value or an unknown kind, so that a typo never
	hides rules."""
	kinds = [k for k in re.split(r"[,\s]+", text.lower()) if k]
	bad = [k for k in kinds if k not in known_kinds()]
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
	usage = "usage: master.py rules [--project KEY] [--kind K[,K]] [--list]"
	kind = M._opt(args, "--kind", usage=usage)
	listing = "--list" in args
	rest = [a for a in args if a != "--list"]
	if rest:
		sys.stderr.write("%s\n  unknown argument(s): %s\n" % (usage, " ".join(rest)))
		return 2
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
