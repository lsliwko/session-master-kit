"""Question and task option parsing helpers of the commands."""
import re
import sys

from smk.base.errors import KitError
from smk.base.flat import submod as _submod


_Q_OPT = re.compile(r"\(([a-e])\)\s*(.+?)(?=\s*[;,.]?\s*\([a-e]\)\s|$)", re.S)


def q_options(text):
	"""{letter: option text} from "(a) ... (b) ..." in a question (first line of each option, max 70 chars)."""
	out = {}
	for m in _Q_OPT.finditer(text or ""):
		if m.group(1) not in out:
			out[m.group(1)] = m.group(2).strip().rstrip(";,.")[:70]
	return out if len(out) >= 2 else {}


def q_default(e):
	"""The default answer text (`- Default (OK =):` line) of a question entry."""
	m = re.search(r"(?m)^- Default \(OK =\): (.*)$", e)
	return m.group(1).strip() if m else ""


def q_ok(e):
	"""9.6.0: what a bare OK means for this question."""
	d = q_default(e)
	if d:
		return "OK = " + d
	if q_options(_submod("ledger").q_field(e, "Question")):
		return "OK = ? (options, no default: ask for the letter)"
	return ""


def q_note(nums):
	"""Short text for a demo turn log: per question its options and what OK means."""
	head, opn, ans = _submod("ledger").q_load()
	parts, evs = [], []
	for n in nums:
		e = next((x for x in opn if _submod("ledger").q_num(x) == n), None)
		if not e:
			continue
		o = q_options(_submod("ledger").q_field(e, "Question"))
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
	if evs and _submod("ledger").ledger_mode():
		try:
			_submod("ledger").ledger_append(evs)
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
		if i + 1 >= len(args):
			if usage:
				sys.stderr.write(usage + "\n  missing: a value after " + name + "; nothing was changed\n")
				sys.exit(2)
			sys.exit("missing value for " + name)
		v = args[i + 1]
		del args[i:i + 2]
		return v
	return default


def _picture_args(args, usage):
	"""Remove repeatable picture flags, rejecting a missing path."""
	pictures = []
	while "--picture" in args:
		i = args.index("--picture") + 1
		if i == len(args) or not args[i] or args[i].startswith("--"):
			sys.exit(usage + "\nmissing path after --picture")
		pictures.append(_opt(args, "--picture"))
	return pictures
