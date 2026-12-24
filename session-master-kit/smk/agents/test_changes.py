"""The warning about existing tests that an agent job weakens: a hint of one line, nothing blocks."""
import collections
import os
import re
import sys

from smk.base import platform_compat as PC
from smk.base import timefmt

TEST_FILE = re.compile(r"(^|/)tests?/|(^|/)test[-_][^/]*\.(py|sh)$|Test\.java$")
ASSERT = re.compile(r"\bassert\w*\b|\bfail\(")
TEST_CASE = re.compile(r"^(async )?def test|^@Test\b|^(public )?void test")
COMMENT = ("#", "//", "/*", "*")
EPOCH = re.compile(r"\t(1969-12-31|1970-01-01) ")	# `diff -N`: the date of a side that does not exist
BRIEFS = "brief-runs.md"	# the brief of every run of a job, kept in its work folder
LIMIT = 5000000


def _read(path):
	"""-> the text of the regular file at PATH, "" for anything else, for a file over LIMIT (neither is opened) and for an unreadable one."""
	try:
		if not os.path.isfile(path) or os.path.getsize(path) > LIMIT:
			return ""
		with PC.text_open(path, encoding="utf-8", errors="replace") as f:
			return f.read()
	except OSError:
		return ""


def keep_brief(work, text):
	"""Add TEXT, the brief of one run, to the job's WORK folder; never fails a launch."""
	try:
		path = os.path.join(str(work), BRIEFS)
		if os.path.isfile(path) or not os.path.lexists(path):
			with PC.text_open(path, "a", encoding="utf-8", errors="replace") as f:
				f.write(text + "\n\n")
	except Exception:
		pass


def _files(text):
	"""-> the files of a unified diff as [name, deleted, removed lines, added lines], the lines stripped.
	A line "--- x" is a header only before a "+++ " line: otherwise it is a removed comment that starts with "-- "."""
	files, held, epoch = [], None, False
	for line in text.split("\n"):
		if held is not None and line.startswith("+++ "):
			old, new = (side[4:].split("\t")[0].strip() for side in (held, line))
			epoch = bool(EPOCH.search(line))
			files.append([new if old == "/dev/null" else old, new == "/dev/null", [], []])
			held = None
			continue
		held = line if line.startswith("--- ") else None
		if held is None and files:
			if line.startswith(("-", "+")):
				files[-1][2 if line[0] == "-" else 3].append(line[1:].strip())
			elif epoch and line.startswith("@@ ") and " +0,0 @@" in line:
				files[-1][1] = True
	return files


def _kinds(line):
	"""-> (is an assert line, is a test case) of the stripped LINE; a comment is neither."""
	if line.startswith(COMMENT):
		return False, False
	return bool(ASSERT.search(line)), bool(TEST_CASE.search(line))


def _losses(text):
	"""-> [(name, deleted, asserts -, asserts +, test cases -, test cases +)] of the test files the diff TEXT weakens.
	A line that the diff adds again, in the same file or another test file, is not lost."""
	rows = []
	for name, deleted, removed, added in _files(text):
		if not TEST_FILE.search(name):
			continue
		# a deleted file without a counted line (a shell test) is compared line by line
		old = collections.Counter([l for l in removed if any(_kinds(l))] or (deleted and [l for l in removed if l]) or [])
		new = collections.Counter(l for l in added if l)
		rows.append((name, deleted, old - new, new - old))
	pool = sum((new for _, _, _, new in rows), collections.Counter())
	out = []
	for name, deleted, old, new in rows:
		moved = old & pool
		old, pool = old - moved, pool - moved
		n = [sum(c for l, c in side.items() if _kinds(l)[kind]) for kind in (0, 1) for side in (old, new)]
		if n[0] > n[1] or n[2] > n[3] or deleted and old:
			out.append((name, deleted, *n))
	return out


def weakened_tests(entry, since=None):
	"""-> a warning when a patch in the work folder of the agent job ENTRY (changed after SINCE) deletes an existing test file or takes
	assert lines or test cases out of one that no brief of the job names, else ""."""
	work = entry.get("work_dir")
	if not work:
		return ""
	names = sorted(os.listdir(work))
	paths = [os.path.join(work, n) for n in names if n.startswith("brief") and n.endswith(".md")]
	briefs = "\n".join(_read(p) for p in paths + [entry.get("brief_path")] if p)
	rows = []
	for patch in names:
		path = os.path.join(work, patch)
		if not patch.endswith(".patch") or since is not None and os.path.isfile(path) and os.path.getmtime(path) < since:
			continue
		for name, deleted, *n in _losses(_read(path)):
			if not re.search(r"(?<![\w.-])%s(?![\w-]|\.\w)" % re.escape(os.path.basename(name)), briefs):
				rows.append("%s in %s (%sassert lines -%d +%d, test cases -%d +%d)" % (name, patch, "deleted, " if deleted else "", *n))
	if not rows:
		return ""
	more = " and %d more" % (len(rows) - 5) if len(rows) > 5 else ""
	return "WARNING: %s weakens existing tests %s: %s%s" % (
		entry.get("agent"), "its brief does not name" if briefs else "(no brief found to compare)", "; ".join(rows[:5]), more)


def report(entry, row):
	"""Print the warning for the finished run ROW of ENTRY. Nothing here may stop or fail the publishing of the run."""
	try:
		since = None
		if row.get("seconds") is not None:	# from the end of the run, which may be published much later
			since = timefmt.parse_utc(row["ended"]) - row["seconds"] - 5
		line = weakened_tests(entry, since)
		if line:
			print(line, file=sys.stderr)
	except Exception:
		pass
