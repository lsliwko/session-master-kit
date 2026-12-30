"""Question and task option parsing helpers of the commands."""
import os
import re
import sys

from smk.ledger import access
from smk.base.choices import BEFORE, labelled_options, own_words
from smk.base.errors import KitError
from smk.base.flat import submod as _submod


_Q_OPT = re.compile(BEFORE + r"\(([a-e])\)[ \t]*(.+?)(?=" + BEFORE + r"\([a-e]\)\s|$)", re.M)


def _labelled(text):
	"""{letter: whole option text} of every "(x) ..." label of TEXT, also a single one."""
	out = {}
	for m in _Q_OPT.finditer(text or ""):
		if m.group(1) not in out:
			out[m.group(1)] = m.group(2).strip().rstrip(";,.")
	return out


def q_options(text):
	"""{letter: option text} from "(a) ... (b) ..." in a question (first line of each option)."""
	out = _labelled(text)
	return out if len(out) >= 2 else {}


# An option which only invites free text is no answer: the text field is always there.
_FREE_TEXT = re.compile(r"(?i)^(something|anything) else\b|^other( (answer|option|choice))?\s*($|[:,(\u2013\u2014-])"
                        r"|\b(write|type|enter|put|say|describe|explain|note)\b[^.;]{0,60}?\b(here|below|(in|into) the (text |answer )?(field|box))\b"
                        r"|\b(in (my|your) own words|free[- ]text)\b|^(i('ll| will) )?(write|type|tell you|tell me)\b[^.;]*\b(what|my own|your own)\b")


def answer_choices(text, default=None):
	"""The number of real one-click answers a question with TEXT and DEFAULT offers: its labelled options but the free-text ones;
	without a real one, the default."""
	return sum(not _FREE_TEXT.search(words) for words in labelled_options(text).values()) or (1 if default else 0)


def asks_question(text):
	"""True when a line of TEXT (so also its last sentence) ends with a question mark, outside code and quotations."""
	return any(line.rstrip(" \t*_)]").endswith(("?", "\uff1f")) for line in own_words(text).split("\n"))


def q_default(e):
	"""The default answer text (`- Default (OK =):` line) of a question entry."""
	m = re.search(r"(?m)^- Default \(OK =\): (.*)$", e)
	return m.group(1).strip() if m else ""


def q_ok(e):
	"""9.6.0: what a bare OK means for this question."""
	d = q_default(e)
	if d:
		return "OK = " + d
	if q_options(access.current(_submod)._question_text(e)):
		return "OK = ? (options, no default: ask for the letter)"
	return ""


def q_note(nums):
	"""Short text for a demo turn log: per question its options and what OK means."""
	ledger = access.current(_submod)
	head, opn, ans = ledger.q_load()
	parts, evs = [], []
	for n in nums:
		e = next((x for x in opn if ledger.q_num(x) == n), None)
		if not e:
			continue
		o = q_options(ledger._question_text(e))
		d = q_default(e)
		letters = "/".join("(%s)" % k for k in sorted(o))
		part = ""
		if d:
			part = "Q%d %sOK = %s" % (n, letters + "; " if letters else "", d)
		elif letters:
			part = "Q%d %s: say the letter" % (n, letters)
		if part:
			parts.append(part)
			evs.append({"kind": "q", "id": n, "event": "note", "text": part})
	print(" | ".join(parts))
	if evs and ledger.ledger_mode():
		try:
			ledger.ledger_append(evs)
		except (KitError, SystemExit):
			pass	# a non-master session may print the note; only the master records it


def missing_args_text(usage, title, text_args, what):
	"""Return `usage` plus a line that names what t-add/q-add lack: the --title option, the free text, or an option where the text belongs."""
	gaps = []
	if not title:
		gaps.append('--title "short title"')
	if not text_args:
		gaps.append(what)
	elif text_args[0].startswith("-"):
		gaps.append("%s (the first argument %r looks like an option; put the text last or after --)" % (what, text_args[0]))
	return usage + "\n  missing: " + ", ".join(gaps or ["a valid argument"]) + "; nothing was added"


def _opt(args, name, default=None, usage=None):
	"""Remove `name VALUE` from args and return VALUE (or default); a flag without value exits (code 2 with the usage text when given)."""
	if name in args:
		i = args.index(name)
		if i + 1 >= len(args) or re.fullmatch(r"--([a-z][a-z0-9-]*)?", args[i + 1]):	# the next option is no value
			if usage:
				sys.stderr.write(usage + "\n  missing: a value after " + name + "; nothing was changed\n")
				sys.exit(2)
			sys.exit("missing value for " + name)
		v = args[i + 1]
		del args[i:i + 2]
		return v
	return default


def _read(args, values, flags=(), repeated=(), missing=()):
	"""(options, other words) of args, read once from left to right. An option of VALUES whose next word is an option, or nothing, is refused
	(with the text of MISSING for it). A list for a REPEATED option, True for a flag; a second use of another one stays with the words."""
	found, words, i = {}, [], 0
	while i < len(args):
		name = args[i]
		i += 1
		if name in flags:
			found[name] = True
		elif name not in values:
			words.append(name)
		elif i == len(args) or re.fullmatch(r"--([a-z][a-z0-9-]*)?", args[i]):	# the next option is no value
			sys.exit(dict(missing).get(name, "missing value for " + name + "; nothing was changed"))
		else:
			if name in repeated:
				found.setdefault(name, []).append(args[i])
			elif name in found:
				words += [name, args[i]]
			else:
				found[name] = args[i]
			i += 1
	return found, words


def _quiet(reason):
	"""The reason of --quiet-questions, None without the option; a task number is no reason."""
	if reason is not None and re.fullmatch(r"\s*([Tt]?[0-9]+(,[Tt]?[0-9]+)*)?\s*", reason):
		sys.exit("--quiet-questions needs a reason; nothing was changed")
	return reason


def _picture_args(args, usage):
	"""Remove repeatable picture flags with their paths, rejecting a missing one. Further words after the first path are pictures
	too while each is a file or one word with a picture's suffix (checked, or refused, with the rest)."""
	pictures = []
	while "--picture" in args:
		i = args.index("--picture") + 1
		if i == len(args) or not args[i] or args[i].startswith("--"):
			sys.exit(usage + "\nmissing path after --picture")
		pictures.append(_opt(args, "--picture"))
		while i - 1 < len(args) and _is_picture(args[i - 1]):
			pictures.append(args.pop(i - 1))
	return pictures


def _is_picture(word):
	if word.startswith("--"):
		return False
	return os.path.isfile(os.path.expanduser(word)) or (word.split() == [word] and word.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")))
