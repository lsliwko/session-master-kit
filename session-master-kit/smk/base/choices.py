"""The label "(a)" of a choice in a question, for the commands, the ledger and the dashboard."""
import re

# What stands before a label: anything but a letter or a digit. Directly behind a word, as in "file(s)", a letter in brackets is none.
BEFORE = r"(?<![^\W_])"
# Keep punctuation through the next label or line end. A leading separator leaves the option empty.
_LABEL = BEFORE + r"\([a-z]\)"
BUTTON = re.compile(_LABEL + r"\s*+(?!;)(?:(?!" + _LABEL + r")[^\n])+", re.I)

_CODE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1[ \t]*$|\Z)|(`+)(?:(?!\n[ \t]*\n).)+?\2")
# An apostrophe inside a word opens and closes no quotation. Marks which differ at start and end also quote over several lines of a paragraph.
_QUOTED = re.compile(r'"[^"\n]*"|\u201c(?:(?!\n[ \t]*\n)[^\u201d])*\u201d|\u00ab(?:(?!\n[ \t]*\n)[^\u00bb])*\u00bb|(?<!\w)[\u2018\'](?!\s)[^\n]*?(?<!\s)[\u2019\'](?!\w)')


def own_words(text, *, keep_positions=False):
	"""Mask code, quotations and quoted lines. Search needs offsets into the original text."""
	mask = (lambda m: "x" * len(m[0])) if keep_positions else "x"
	text = _QUOTED.sub(mask, _CODE.sub(mask, text or ""))
	if keep_positions:
		return "\n".join(" " * len(line) if line.lstrip().startswith(">") else line for line in text.split("\n"))
	return "\n".join(line for line in text.split("\n") if not line.lstrip().startswith(">"))


def labelled_options(text, *, original=False):
	"""Find clickable labels outside quotations. Return button text or, for search, the original wording."""
	out = {}
	for m in BUTTON.finditer(own_words(text, keep_positions=original)):
		body = m[0][3:].lstrip()
		words = body.rstrip().rstrip(";,.!? \t\r\n")
		if words:	# the dashboard drops trailing marks
			if original:
				start = m.end() - len(body)
				words = text[start:start + len(words)]
			out.setdefault(m[0][1].lower(), words)
	return out
