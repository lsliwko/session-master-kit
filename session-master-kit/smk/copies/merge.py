"""Pure three-way text merges, diff helpers and conflict formatting."""
import collections
import difflib
import os
import re

BASE_TEXT_MAX = 1 << 20	# text files up to this size keep their base content for 3-way merges
DIFF_COST_MAX = 5000000	# difflib work estimate (see _cost) above which a file is not merged line by line
CONFLICTS_SHOWN, CONFLICT_ROWS, CONFLICT_WIDTH = 20, 3, 160	# conflict report: hunks per file, lines per side, characters per line
MARK_OURS, MARK_SEP, MARK_THEIRS = b"<<<<<<< ours\n", b"=======\n", b">>>>>>> theirs\n"


def _is_text(data):
	"""Return True when the bytes DATA look like text (no NUL byte in the first 8000)."""
	return b"\0" not in data[:8000]


def _lines(data):
	"""Split bytes into lines that keep their ending; only LF ends a line, so a CR inside a line stays part of it."""
	parts = data.split(b"\n")
	return [p + b"\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _cost(a, b):
	"""Return an estimate of difflib's work on the line lists A and B: matching line pairs (huge for runs of identical lines)."""
	ca = collections.Counter(a)
	return sum(n * ca.get(l, 0) for l, n in collections.Counter(b).items())


def _too_costly(base, ours, theirs):
	"""Return True when a 3-way line merge of these byte contents would take too long (very repetitive text)."""
	b = _lines(base)
	return _cost(b, _lines(ours)) > DIFF_COST_MAX or _cost(b, _lines(theirs)) > DIFF_COST_MAX


def _delta(old, new):
	"""Return (lines added, lines removed) going from the bytes OLD to NEW (None = absent); (0, 0) for binary or huge files."""
	for d in (old, new):
		if d is not None and (not _is_text(d) or len(d) > BASE_TEXT_MAX):
			return 0, 0
	a, b = _lines(old or b""), _lines(new or b"")
	if _cost(a, b) > DIFF_COST_MAX:
		return max(0, len(b) - len(a)), max(0, len(a) - len(b))	# too repetitive to diff: line count difference only
	plus = minus = 0
	for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
		if tag != "equal":
			plus += j2 - j1
			minus += i2 - i1
	return plus, minus


# ---- 3-way line merge ----

def _only_added(base, side):
	"""Return {base index: lines inserted before it} when SIDE equals BASE plus pure insertions (no deletion or change), else None."""
	ins = {}
	for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, base, side, autojunk=False).get_opcodes():
		if tag == "insert":
			ins[i1] = side[j1:j2]
		elif tag != "equal":
			return None
	return ins


def keep_both_hunk(ours, base, theirs, style="", eol=b"\n"):
	"""Return (merged lines, words ours inserted into lines, words theirs inserted) of one conflict hunk in which both sides only ADD
	something, or None for a real edit/edit conflict.

	A side either adds whole lines or inserts words into lines (merge_inline; the number of lines is the same then). Every line of BASE
	stays; at each place the lines added by ours come first, then those added by theirs (so two entries added at the same place of a
	list end up in the order ours, theirs). STYLE: see _join_added. A missing final newline is no change of the last line: EOL is added
	while merging, and the result ends like the side its last line comes from.
	"""
	o, b, t = _with_eol(ours, eol), _with_eol(base, eol), _with_eol(theirs, eol)
	add_o, add_t = _only_added(b, o), _only_added(b, t)
	if (add_o is None and len(o) != len(b)) or (add_t is None and len(t) != len(b)):
		return None
	out, words = [], ([], [])
	for i in range(len(b) + 1):
		out += _join_added((add_o or {}).get(i, []), (add_t or {}).get(i, []), style)
		if i < len(b):
			line = merge_inline(b[i], o[i] if add_o is None else b[i], t[i] if add_t is None else b[i])
			if line is None:
				return None
			out.append(line[0])
			for side in (0, 1):
				words[side].extend(line[1 + side:2 + side] if line[1 + side] else [])
	if (add_t or {}).get(len(b)):
		bare = t != theirs
	elif (add_o or {}).get(len(b)):
		bare = o != ours
	else:
		bare = (o != ours) if (o != ours) != (b != base) else (t != theirs)
	return out[:-1] + [out[-1][:-len(eol)]] if bare and out and out[-1].endswith(eol) else out, b" ".join(words[0]), b" ".join(words[1])


def _with_eol(lines, eol):
	"""Return LINES with EOL added to a last line that has no line ending (so that no other line can join it)."""
	return lines if not lines or lines[-1].endswith(b"\n") else lines[:-1] + [lines[-1] + eol]


# ---- files of config copies.keep_both ----

def _fence(line):
	"""Return True when LINE opens or closes a fenced code block."""
	s = line.strip()
	return s[:3] == b"~~~" or (s[:3] == b"```" and b"```" not in s[3:])


def _entries(lines, style):
	"""Group LINES into entries that are only compared as a whole; return a list of line lists.

	An entry is a line plus what follows it and belongs to it: more indented lines, lines without a letter or digit (brackets), fenced
	code and blank lines. In a "text" file (any list or code) lines with such a structure are one single entry.
	"""
	out, fence, indent = [], False, 0
	for l in lines:
		s, pad, mark = l.strip(), len(l) - len(l.lstrip()), _fence(l)
		if out and (not s or (out[-1][0].strip() and (fence or mark or pad > indent or not re.search(rb"[\w\x80-\xff]", s)))):
			out[-1].append(l)
		else:
			out.append([l])
			indent = pad
		fence = fence != mark
	if style == "text" and any(l.strip() for e in out for l in e[1:]):
		return [list(lines)]
	return out


def _entry_key(entry):
	"""Return what two equal entries have in common: their lines without line endings and blank lines (empty for blank lines only)."""
	return tuple(l.rstrip() for l in entry if l.strip())


def _sections(lines):
	"""Split markdown LINES at their headings (not inside fenced code); return [[path, heading line list, body lines], ...].

	The path holds the heading texts from the top level down; the first section (path ()) is the text before the first heading.
	"""
	out, stack, fence = [[(), [], []]], [], False
	for l in lines:
		m = None if fence else re.match(rb"(#{1,6})[ \t]+\S", l)
		if m:
			stack = [h for h in stack if h[0] < len(m.group(1))] + [(len(m.group(1)), l.strip())]
			out.append([tuple(h[1] for h in stack), [l], []])
		else:
			out[-1][2].append(l)
			fence = fence != _fence(l)
	return out


def _core(lines):
	"""Return (LINES without the blank lines at their end, those blank lines)."""
	n = len(lines)
	while n and not lines[n - 1].strip():
		n -= 1
	return lines[:n], lines[n:]


def _join_added(ours, theirs, style):
	"""Return the lines added by both sides at one place: ours, then theirs.

	With a STYLE (file listed in copies.keep_both) an entry that both sides added word for word is kept once. In a "markdown" file the
	lines before the first added heading belong to the section at this place, so they come before the headings of both sides.
	"""
	if not style or not ours or not theirs:
		return ours + theirs
	rest = []
	if style == "markdown":
		parts = []
		for side in (ours, theirs):
			secs = _sections(side)
			body, blank = _core(secs[0][2]) if len(secs) > 1 else (secs[0][2], [])
			parts.append(body)
			rest += blank + [l for s in secs[1:] for l in s[1] + s[2]]
		ours, theirs = parts
	have = set(_entry_key(e) for e in _entries(ours, style))
	return ours + [l for e in _entries(theirs, style) if not _entry_key(e) or _entry_key(e) not in have for l in e] + rest


def _tidy_sections(merged, ours, theirs):
	"""Return the markdown lines MERGED with a heading or entry that both sides added to one section kept once.

	A heading that stands once in ours and once in theirs but twice in MERGED: the second section is joined to the first one. An entry
	that occurs in a section more often than in ours and in theirs was added by both: the surplus is dropped. Sections whose heading
	path is not unique on one side are left alone.
	"""
	sides = [_sections(x) for x in (ours, theirs)]
	paths = [collections.Counter(s[0] for s in x) for x in sides]
	res = []
	for s in _sections(merged):
		path = s[0]
		first = next((r for r in res if r[0] == path), None)
		if first is not None and all(p[path] == 1 for p in paths):
			body, blank = _core(first[2])
			lead = next((i for i, l in enumerate(s[2]) if l.strip()), len(s[2]))
			more, blank2 = _core(s[2][lead:])
			if body and more:
				gap = [] if re.match(rb"\s*([-*+]|\d+[.)])\s", more[0]) else s[2][:1]
				first[2] = body + gap + more + max(blank, blank2, key=len)
			elif more:
				first[2] = s[2]
			continue
		at = max([i + 1 for i, r in enumerate(res) if r[0][:len(path) - 1] == path[:-1]] or [len(res)]) if path else len(res)
		res.insert(at, s)	# after the last section below its parent: the end, unless the parent was joined to an earlier one
	seen_paths = collections.Counter(r[0] for r in res)
	counts = [collections.Counter((s[0], _entry_key(e)) for s in x for e in _entries(s[2], "markdown")) for x in sides]
	for r in res:
		if seen_paths[r[0]] > 1 or any(p[r[0]] > 1 for p in paths):
			continue
		seen, body = collections.Counter(), []
		for e in _entries(r[2], "markdown"):
			k = (r[0], _entry_key(e))
			seen[k] += 1
			if k[1] and all(c[k] for c in counts) and seen[k] > max(c[k] for c in counts):
				body += _core(e)[1] if body and body[-1].strip() else []
			else:
				body += e
		r[2] = body
	return [l for r in res for l in r[1] + r[2]]


def _misplaced(base, ours, theirs, merged):
	"""Return True when a line that ours or theirs added to a markdown file stands only under another heading in MERGED."""
	lines = lambda ls: collections.Counter((s[0], l.strip()) for s in _sections(ls) for l in s[2] if l.strip())
	b, m = lines(base), lines(merged)
	texts = set(k[1] for k in m)
	return any(n > b[k] and k not in m and k[1] in texts for side in (ours, theirs) for k, n in lines(side).items())


def merge_file(base, ours, theirs, keep_both=False, style="", details=None, swap=False):
	"""merge3 for one file, with the rules for files of config copies.keep_both (STYLE, see _keep_both_style); same result as merge3.

	In a "markdown" file doubled headings and entries are joined afterwards. When an added line would end up under another heading than
	on its own side, the file is merged without keeping both additions instead.
	"""
	found = []
	merged, conflicts, kept = merge3(base, ours, theirs, keep_both or bool(style), style, found, swap)
	if style == "markdown":
		eol = _eol_of(ours)
		if not conflicts:
			bare = bool(merged) and not merged[-1].endswith(b"\n")
			tidy = _tidy_sections(_with_eol(merged, eol), _with_eol(ours, eol), _with_eol(theirs, eol))
			if tidy != _with_eol(merged, eol):
				n = sum(1 for l in merged if l.strip()) - sum(1 for l in tidy if l.strip())
				kept = kept + [(None, "%d line(s) added by both sides kept once" % n)]
				merged = tidy[:-1] + [tidy[-1][:-len(eol)]] if bare and tidy[-1].endswith(eol) else tidy
		if _misplaced(base, ours, theirs, merged):
			found = []
			merged, conflicts, kept = merge3(base, ours, theirs, False, "", found, swap)
	if details is not None:
		details.extend(found)
	return merged, conflicts, kept


# ---- changes inside one line ----

_TOKEN = re.compile(rb"-*[\w\x80-\xff]+(?:[./:-]+[\w\x80-\xff]+)*|[ \t]+|.", re.S)
_WORD = re.compile(rb"[\w\x80-\xff]")


def _list_item(tokens):
	"""Return what makes the inserted TOKENS whole list items: (b"," or b";" or b"|" or b" ", "lead" or "trail"), else None.

	`, "x"` and `"x", ` are items with their separator in front or behind; with blanks as separator only options, bracket groups and
	names with an inner `-`, `.`, `/` or `_` count (`[--force]`, `test-a.py`), because plain words are text, not a list.
	"""
	text = b"".join(tokens)
	core = text.strip()
	for a, b in ((b"(", b")"), (b"[", b"]"), (b"{", b"}")):
		depth = 0
		for ch in (text[i:i + 1] for i in range(len(text))):
			depth += (ch == a) - (ch == b)
			if depth < 0:
				return None
		if depth:
			return None
	if not _WORD.search(core) or any(core.count(q) % 2 for q in (b'"', b"'", b"`")):
		return None
	head, tail = core[:1], core[-1:]
	seps = (b",", b";", b"|")
	if head in seps and tail not in seps and core[1:2] not in seps:
		return head, "lead"
	if tail in seps and head not in seps and core[-2:-1] not in seps:
		return tail, "trail"
	if head in seps or tail in seps or text[:1].isspace() == text[-1:].isspace():
		return None
	if all(re.match(rb"(-+\w|\[.*\]$|[\w\x80-\xff]+([./-]|_(?=\w)))", w) for w in re.findall(rb"\[[^\]]*\]|\S+", core)):
		return b" ", "lead" if text[:1].isspace() else "trail"
	return None


def _item_texts(tokens):
	"""Return the set of list items (else the whole text) in the inserted TOKENS, to find what both sides inserted."""
	text = b"".join(tokens)
	parts = re.split(rb"[,;|]", text) if re.search(rb"[,;|]", text) else text.split() if _list_item(tokens) else [text]
	return set(p.strip() for p in parts if p.strip())


def merge_inline(base, ours, theirs):
	"""Merge one line into which one or both sides only inserted words; return (line, text inserted by ours, by theirs) or None.

	None (a conflict) when a side deletes or replaces a word, when both insert the same item, and when both insert at one place (no word
	of BASE between the insertions) unless these are whole list items of one kind (_list_item): ours first, then theirs.
	"""
	if ours == base == theirs:
		return base, b"", b""
	if not _WORD.search(base):
		return None	# nothing to recognise the line by
	ends = [l[len(l.rstrip(b"\r\n")):] for l in (base, ours, theirs)]
	b, o, t = (_TOKEN.findall(l[:len(l) - len(e)]) for l, e in zip((base, ours, theirs), ends))
	if _cost(b, o) > DIFF_COST_MAX or _cost(b, t) > DIFF_COST_MAX:
		return None
	ins = []	# [first possible place, last possible place, place, inserted tokens, side]
	for side, toks in enumerate((o, t)):
		for r in _regions(b, toks):
			if r[0] != r[1]:
				return None
			ins.append(_span(b, r) + (r[0], r[2], side))
	added = [[x for x in ins if x[4] == side] for side in (0, 1)]
	if any(_item_texts(x[3]) & _item_texts(y[3]) for x in added[0] for y in added[1]):
		return None
	ins.sort(key=lambda x: x[:2])
	out, pos, i = [], 0, 0
	while i < len(ins):
		group, hi = [ins[i]], ins[i][1]
		i += 1
		while i < len(ins) and (ins[i][0] <= hi or not any(_WORD.search(w) for w in b[hi:ins[i][0]])):
			hi = max(hi, ins[i][1])
			group.append(ins[i])
			i += 1
		if len(set(x[4] for x in group)) == 1:	# one side only
			for _lo, _hi, at, rep, _side in sorted(group, key=lambda x: x[2]):
				out += b[pos:at] + rep
				pos = at
			continue
		if len(group) != 2:
			return None
		group.sort(key=lambda x: x[4])
		for at in range(max(x[0] for x in group), min(x[1] for x in group) + 1):
			reps = []
			for _lo, _hi, i1, rep, _side in group:	# the same insertion, moved along equal neighbour tokens to place AT
				k = (at - i1) % len(rep)
				reps.append(rep[k:] + rep[:k])
			if _list_item(reps[0]) and _list_item(reps[0]) == _list_item(reps[1]):
				out += b[pos:at] + reps[0] + reps[1]
				pos = at
				break
		else:
			return None
	end = ends[1] if ends[1] != ends[0] else ends[2]
	return b"".join(out + b[pos:]) + end, b" ".join(b"".join(x[3]).strip() for x in added[0]), b" ".join(b"".join(x[3]).strip() for x in added[1])


def _regions(base, side):
	"""Return [(base start, base end, replacement lines)] for every difference of SIDE against BASE."""
	return [(i1, i2, side[j1:j2]) for tag, i1, i2, j1, j2 in
	        difflib.SequenceMatcher(None, base, side, autojunk=False).get_opcodes() if tag != "equal"]


def _span(base, reg):
	"""Return the base range (lo, hi) a region could take when its pure insertion or deletion slides over identical neighbour lines.

	Changes inside a run of identical lines are placed ambiguously by difflib (one side may show an edit as insert plus delete at
	the other end of the run); hunks are grouped by these ranges, so such changes of both sides always meet in one hunk.
	"""
	i1, i2, rep = reg
	lo, hi = i1, i2
	if i1 == i2 and rep:
		cur = list(rep)
		while lo > 0 and base[lo - 1] == cur[-1]:
			cur = cur[-1:] + cur[:-1]
			lo -= 1
		cur = list(rep)
		while hi < len(base) and base[hi] == cur[0]:
			cur = cur[1:] + cur[:1]
			hi += 1
	elif not rep:
		k = i2 - i1
		while lo > 0 and base[lo - 1] == base[lo + k - 1]:
			lo -= 1
		while hi < len(base) and base[hi] == base[hi - k]:
			hi += 1
	return lo, hi


def _render(base, regs, lo, hi):
	"""Return BASE[lo:hi] with the regions REGS (all inside lo..hi) applied."""
	out, p = [], lo
	for i1, i2, rep in sorted(regs, key=lambda r: (r[0], r[1])):
		out += base[p:i1] + rep
		p = i2
	return out + base[p:hi]


def _eol_of(lines):
	"""Return the line ending of a file given as line list (CRLF when one of its first 50 lines has it)."""
	return b"\r\n" if any(l.endswith(b"\r\n") for l in lines[:50]) else b"\n"


def merge3(base, ours, theirs, keep_both=False, style="", details=None, swap=False):
	"""3-way line merge of the line lists BASE, OURS and THEIRS; return (merged lines, remaining conflict count, kept-both hunks).

	Each kept-both entry is (hunk number, what was kept). Differences that touch or overlap form one hunk; a hunk changed by one side
	only, or identically by both, merges; otherwise it is a conflict (marker block, or both additions kept when KEEP_BOTH and both
	sides only add lines or insert words into lines, see keep_both_hunk). DETAILS (a list) gets one dict per
	conflict for conflict_report. SWAP exchanges the two sides in markers and DETAILS, not in the merge itself.
	"""
	allr = [(r, "o") for r in _regions(base, ours)] + [(r, "t") for r in _regions(base, theirs)]
	spans = {id(r): _span(base, r) for r, _ in allr}
	allr.sort(key=lambda x: (spans[id(x[0])][0], spans[id(x[0])][1]))
	eol = _eol_of(ours)	# conflict markers follow the file's line ending
	names = ("theirs", "ours") if swap else ("ours", "theirs")
	m_ours, m_sep, m_theirs = MARK_OURS[:-1] + eol, MARK_SEP[:-1] + eol, MARK_THEIRS[:-1] + eol
	out, pos, conflicts, kept, n = [], 0, 0, [], 0
	shift = [0, 0]	# line number in ours / theirs minus line number in base
	i = 0
	while i < len(allr):
		lo, hi = spans[id(allr[i][0])]
		grp = [allr[i]]
		i += 1
		while i < len(allr) and spans[id(allr[i][0])][0] <= hi:
			hi = max(hi, spans[id(allr[i][0])][1])
			grp.append(allr[i])
			i += 1
		out += base[pos:lo]
		pos = hi
		o_regs = [r for r, s in grp if s == "o"]
		t_regs = [r for r, s in grp if s == "t"]
		ot, tt = _render(base, o_regs, lo, hi), _render(base, t_regs, lo, hi)
		if not t_regs or ot == tt:
			out += ot
		elif not o_regs:
			out += tt
		else:
			n += 1
			both = keep_both_hunk(ot, base[lo:hi], tt, style, eol) if keep_both else None
			if both is not None:
				out += both[0]
				what = []
				if len(ot) + len(tt) > 2 * (hi - lo) or not both[1] + both[2]:
					what.append("kept %s (+%d line(s)) then %s (+%d line(s))" % (names[0], len(ot) - (hi - lo), names[1], len(tt) - (hi - lo)))
				what += ["words inserted by %s: %s" % (who, _clip(_printable(x), 60)) for who, x in zip(names, both[1:]) if x]
				kept.append((n, "; ".join(what)))
			else:
				conflicts += 1
				first, second = (tt, ot) if swap else (ot, tt)
				if details is not None:
					details.append({"marker": len(out) + 1, "line": lo + shift[1 if swap else 0] + 1, "ours": first, "base": base[lo:hi], "theirs": second})
				out += [m_ours] + _with_eol(first, eol) + [m_sep] + _with_eol(second, eol) + [m_theirs]
		shift = [shift[0] + len(ot) - (hi - lo), shift[1] + len(tt) - (hi - lo)]
	out += base[pos:]
	return out, conflicts, kept


def _printable(data):
	"""Return the bytes DATA as one line of text: no line ending, other control characters as blanks."""
	return "".join(c if c.isprintable() else " " for c in data.decode("utf-8", "replace").rstrip("\r\n"))


def _clip(text, width):
	"""Return TEXT cut to WIDTH characters."""
	return text if len(text) <= width else text[:width - 3] + "..."


def conflict_report(path, details, written):
	"""Return the output lines for the conflicts DETAILS (from merge3) of the file PATH: file, line, then ours, base and theirs.

	At most CONFLICT_ROWS lines per side; a long beginning that is equal on all sides is cut, so the difference is visible. WRITTEN: the
	line number is that of the marker in the written file, else that of the hunk in ours.
	"""
	out = []
	for d in details[:CONFLICTS_SHOWN]:
		out.append("  conflict: %s line %d" % (path, d["marker" if written else "line"]))
		sides = [(name, [_printable(l) for l in d[name]]) for name in ("ours", "base", "theirs")]
		for name, rows in sides:
			shown = []
			for i, row in enumerate(rows[:CONFLICT_ROWS]):
				same = [r[i] for _n, r in sides if len(r) > i]
				equal = len(os.path.commonprefix(same)) if len(set(same)) > 1 else 0
				shown.append(_clip("..." + row[equal - 30:] if equal > 40 else row, CONFLICT_WIDTH))
			if len(rows) > CONFLICT_ROWS:
				shown.append("(+%d more line(s))" % (len(rows) - CONFLICT_ROWS))
			for i, row in enumerate(shown or ["(no line)"]):
				out.append("    %-8s%s" % (name + ":" if i == 0 else "", row))
	if len(details) > CONFLICTS_SHOWN:
		out.append("  conflict: %s: %d more hunk(s)" % (path, len(details) - CONFLICTS_SHOWN))
	return out


def _marker_count(data):
	"""Return the number of `<<<<<<< ours` lines in the bytes DATA."""
	return sum(1 for l in (data or b"").splitlines() if l.startswith(b"<<<<<<< ours"))
