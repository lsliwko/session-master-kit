#!/usr/bin/env python3
"""Working copies: files that keep both additions (config copies.keep_both), changes inside one line, the conflict report, file modes,
`copy-refresh` (result equal to a direct merge, conflicts, markers, files that change meanwhile, an interrupted refresh) and
`copies --overlap`. Any OS, Python 3.12+, temp folders only, no git.
Usage: python3 -I test-kit-copies-refresh.py [KIT_ROOT]"""
import atexit
import contextlib
import hashlib
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".."))
T = tempfile.mkdtemp(prefix="kitcopyrefresh-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
PROJ, STATE = os.path.join(T, "proj"), os.path.join(T, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ".state", ))
KIT = os.path.join(PROJ, "session-master-kit")
with open(os.path.join(KIT, "session-master-config.json"), "w", encoding="utf-8") as _f:	# copies in the state folder
	_f.write('{"copies": {"dir": "%s"}}' % os.path.join(STATE, "copies", "{job}", "repo").replace("\\", "/"))
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", PYTHONIOENCODING="utf-8")
LINES = "".join("line %d\n" % i for i in range(1, 21))
LOG = "# Changes\n\n## Unreleased\n\n### Added\n\n- old one\n\n### Fixed\n\n- old fix\n\n## 1.0.0\n\n### Added\n\n- first\n"


def load_copies():
	"""Return copies.py as a module with the few functions of the kit it needs (state folder STATE, config CFG)."""
	tkit.load("master", folder=KIT)	# as in a running kit: the copy command asks the work zone, which loads the providers
	mod = types.ModuleType("copies_under_test")
	mod.__file__ = tkit.kit_path("copies", folder=KIT)
	with open(mod.__file__, encoding="utf-8") as f:
		exec(compile(f.read(), mod.__file__, "exec"), mod.__dict__)
	sf = mod.PC.state_files()
	mod.M = tkit.project_master(PROJ, STATE, folder=KIT, TOOLING={},
		read_procs=lambda: [], job_folder=lambda job, key="home": os.path.join(PROJ, ".smk", "agents", job), collect_status=lambda *args, **kwargs: False,
		entry_key=lambda e: "home", status_rel=lambda key="home": "docs/agent-status", default_status=lambda job, key="home", copy=False: "docs/agent-status/%s.md" % job,
		GUARD=os.path.join(STATE, "guard"), lock_ex=mod.PC.lock_ex, session_pid=os.getpid,
		master_blocks=lambda pid: "", _read_state_json=lambda p, kind: json.loads(read(p).decode("utf-8")) if os.path.exists(p) else kind(),
		_write_state_json=lambda p, data: sf.write_json(p, data))
	return mod


def run(*args):
	"""Run master.py ARGS in the temp project; return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
	                   env=ENV, cwd=PROJ, timeout=1500)
	return r.returncode, r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")


write = tkit.write


def read(path):
	"""Return the bytes of PATH."""
	with open(path, "rb") as f:
		return f.read()


def tree(top):
	"""Return {relative path: (bytes, permission bits)} of every file under TOP but those of its temporary folder."""
	out = {}
	for dp, dn, fn in os.walk(top):
		dn[:] = [n for n in dn if n != ".smk"]
		for n in fn:
			p = os.path.join(dp, n)
			out[os.path.relpath(p, top).replace(os.sep, "/")] = (read(p), CM.PC.mode_bits(os.stat(p)))
	return out


CM = load_copies()


def merge_text(base, ours, theirs, name="", keep_both=False):
	"""Merge three texts as merge-copies does for the file NAME; return (text, conflicts, kept)."""
	sides = [CM._lines(x if isinstance(x, bytes) else x.encode("utf-8")) for x in (base, ours, theirs)]
	merged, conflicts, kept = CM.merge_file(*sides, keep_both=keep_both, style=CM._keep_both_style(name))
	return b"".join(merged).decode("utf-8"), conflicts, kept


class KeepBothFiles(unittest.TestCase):
	"""Files of config copies.keep_both."""

	def tearDown(self):
		"""Back to the default config."""
		CM.M.CONFIG = {}

	def test_patterns(self):
		"""Default CHANGELOG*; a list, one string or [] replaces it; patterns match names and relative paths."""
		style = CM._keep_both_style
		self.assertEqual([style(x) for x in ("CHANGELOG.md", "docs/CHANGELOG", "CHANGELOG.txt", "README.md", "a.py")], ["markdown", "markdown", "text", "", ""])
		CM.M.CONFIG = {"copies": {"keep_both": ["docs/*.list", "NEWS.md"]}}
		self.assertEqual([style(x) for x in ("docs/a.list", "NEWS.md", "CHANGELOG.md")], ["text", "markdown", ""])
		CM.M.CONFIG = {"copies": {"keep_both": "*.lst"}}
		self.assertEqual(style("a/b.lst"), "text")
		CM.M.CONFIG = {"copies": {"keep_both": []}}
		self.assertEqual(style("CHANGELOG.md"), "")

	def test_changelog_keeps_both_other_files_conflict(self):
		"""Entries added at one place: ours then theirs in a changelog, a conflict in any other file."""
		o, t = LOG.replace("- old one\n", "- old one\n- mine\n"), LOG.replace("- old one\n", "- old one\n- yours\n")
		self.assertEqual(merge_text(LOG, o, t, "CHANGELOG.md")[:2], (LOG.replace("- old one\n", "- old one\n- mine\n- yours\n"), 0))
		self.assertEqual(merge_text(LOG, o, t, "NOTES.md")[1], 1)

	def test_same_entry_once(self):
		"""An entry added word for word by both sides is kept once, at one place and at two places of a section; CRLF and no final newline."""
		o = LOG.replace("- old one\n", "- old one\n- same\n  more\n- mine\n")
		t = LOG.replace("- old one\n", "- old one\n- yours\n- same\n  more\n")
		want = LOG.replace("- old one\n", "- old one\n- same\n  more\n- mine\n- yours\n")
		self.assertEqual(merge_text(LOG, o, t, "CHANGELOG.md")[:2], (want, 0))
		crlf = [x.replace("\n", "\r\n") for x in (LOG, o, t, want)]
		self.assertEqual(merge_text(*crlf[:3], name="CHANGELOG.md")[:2], (crlf[3], 0))
		t = LOG.replace("- old one\n", "- same\n  more\n- old one\n")
		o = LOG.replace("- old one\n", "- old one\n- same\n  more\n")
		self.assertEqual(merge_text(LOG, o, t, "CHANGELOG.md")[0].count("- same\n"), 1)
		self.assertEqual(merge_text("- a", "- a\n- x\n- b", "- a\n- x\n- c", "CHANGELOG.md")[:2], ("- a\n- x\n- b\n- c", 0))

	def test_same_line_in_two_sections_stays(self):
		"""A line that stands in two sections is no duplicate, and an entry that was there twice stays twice."""
		o = LOG.replace("- old one\n", "- old one\n- same\n")
		t = LOG.replace("- old fix\n", "- old fix\n- same\n")
		self.assertEqual(merge_text(LOG, o, t, "CHANGELOG.md")[:2], (LOG.replace("- old one\n", "- old one\n- same\n").replace("- old fix\n", "- old fix\n- same\n"), 0))
		twice = LOG.replace("- old one\n", "- old one\n- old one\n")
		self.assertEqual(merge_text(twice, twice + "\n- x\n", twice, "CHANGELOG.md")[0], twice + "\n- x\n")

	def test_heading_added_twice(self):
		"""Both sides add `### Fixed`: one heading with the entries of both; also with different headings in between."""
		base = "# Changes\n\n## Unreleased\n\n### Added\n\n- old\n\n## 1.0.0\n\n- first\n"
		new = lambda text: base.replace("- old\n", "- old\n\n### Fixed\n\n" + text)
		self.assertEqual(merge_text(base, new("- mine\n"), new("- yours\n"), "CHANGELOG.md")[:2], (new("- mine\n- yours\n"), 0))
		got, conflicts, _k = merge_text(base, new("- mine\n"), base.replace("- old\n", "- old\n- more\n\n### Changed\n\n- c\n\n### Fixed\n\n- yours\n"), "CHANGELOG.md")
		self.assertEqual((conflicts, got.count("### Fixed"), got.count("### Changed")), (0, 1, 1), got)
		unreleased = {s[0][-1]: b"".join(s[2]) for s in CM._sections(CM._lines(got.encode())) if len(s[0]) == 3}
		self.assertEqual({k: v.split() for k, v in unreleased.items()}, {b"### Added": b"- old - more".split(), b"### Changed": b"- c".split(),
		                                                                b"### Fixed": b"- mine - yours".split()}, got)

	def test_entry_never_lands_under_another_heading(self):
		"""One side adds an entry, the other a new heading at the same place: the entry stays in its section."""
		o = LOG.replace("- old fix\n", "- old fix\n\n### Removed\n\n- gone\n")
		t = LOG.replace("- old fix\n", "- old fix\n- new fix\n")
		for a, b in ((o, t), (t, o)):
			got, conflicts, _k = merge_text(LOG, a, b, "CHANGELOG.md")
			self.assertEqual(conflicts, 0, got)
			self.assertLess(got.index("- new fix"), got.index("### Removed"), got)

	def test_fenced_heading_and_code(self):
		"""`# x` in a code block is no heading; equal lines of two different code blocks are not dropped."""
		block = lambda x: "- %s\n\n```\n# run\nfi\n%s\n```\n" % (x, x)
		got, conflicts, _k = merge_text(LOG, LOG.replace("- old one\n", "- old one\n" + block("a")), LOG.replace("- old one\n", "- old one\n" + block("b")), "CHANGELOG.md")
		self.assertEqual((conflicts, got), (0, LOG.replace("- old one\n", "- old one\n" + block("a") + block("b"))))

	def test_text_file_keeps_structured_blocks_whole(self):
		"""In a listed file that is no markdown only flat lines are compared; blocks with nested lines are kept completely."""
		CM.M.CONFIG = {"copies": {"keep_both": ["*.sh", "*.lst"]}}
		self.assertEqual(merge_text("a\nz\n", "a\nx\ny\nz\n", "a\nw\nx\nz\n", "c.lst")[0], "a\nx\ny\nw\nz\n")
		o, t = "a\nif 1; then\n\tb\nfi\nz\n", "a\nif 2; then\n\tb\nfi\nz\n"
		self.assertEqual(merge_text("a\nz\n", o, t, "c.sh")[0], "a\nif 1; then\n\tb\nfi\nif 2; then\n\tb\nfi\nz\n")

	def test_replaced_entry_still_conflicts(self):
		"""Both sides reword the same entry: a conflict, also in a changelog."""
		self.assertEqual(merge_text(LOG, LOG.replace("old fix", "my fix"), LOG.replace("old fix", "your fix"), "CHANGELOG.md")[1], 1)


class InlineMerge(unittest.TestCase):
	"""merge_inline: both sides insert words in one line."""

	def check(self, base, ours, theirs, want):
		"""WANT is the merged line, or None for a conflict."""
		got = CM.merge_inline(*[x.encode("utf-8") for x in (base, ours, theirs)])
		self.assertEqual(got[0].decode("utf-8") if got else None, want, (base, ours, theirs))

	def test_kept(self):
		"""Different places, and whole list items at one place (comma, options, test files), keep both."""
		self.check('x = f(a, b)\n', 'x = f(a, k, b)\n', 'x = f(a, b, c)\n', 'x = f(a, k, b, c)\n')
		self.check('x = ("a", "b")\n', 'x = ("a", "b", "k")\n', 'x = ("a", "b", "c d")\n', 'x = ("a", "b", "k", "c d")\n')
		self.check('x = ("a", "b")\n', 'x = ("k", "a", "b")\n', 'x = ("c", "a", "b")\n', 'x = ("k", "c", "a", "b")\n')
		self.check("cmd JOB [--a]\n", "cmd JOB [--a] [--b X]\n", "cmd JOB [--a] [--c]\n", "cmd JOB [--a] [--b X] [--c]\n")
		self.check("run test-a.py\r\n", "run test-a.py test-b.py\r\n", "run test-a.py test-c.py\r\n", "run test-a.py test-b.py test-c.py\r\n")
		self.check("the kit copies files\n", "the small kit copies files\n", "the kit copies files quickly\n", "the small kit copies files quickly\n")
		self.check("x = a, b", "x = a, b, c", "x = z, a, b", "x = z, a, b, c")

	def test_conflict(self):
		"""Deleted or replaced words, plain words at one place, the same item twice and broken brackets stay conflicts."""
		self.check("a, b\n", "a, c\n", "a, b, d\n", None)
		self.check("a, b\n", "a\n", "a, b, d\n", None)
		self.check("if a:\n", "if a and b:\n", "if a or c:\n", None)
		self.check("the kit\n", "the small kit\n", "the new kit\n", None)
		self.check("a, b\n", "a, b, k\n", "k, a, b\n", None)
		self.check("f(a)\n", "f(a, g(b)\n", "f(a, c)\n", None)
		self.check('x = "a"\n', 'x = "a", "b\n', 'x = "a", "c"\n', None)
		self.check("a = 1\n", "a = 12\n", "a = 1 + x\n", None)

	def test_only_when_asked(self):
		"""Without --keep-both and outside listed files one changed line stays a conflict."""
		sides = ("x = a, b\n", "x = a, b, c\n", "x = a, b, d\n")
		self.assertEqual(merge_text(*sides, name="a.py")[1], 1)
		got, conflicts, kept = merge_text(*sides, name="a.py", keep_both=True)
		self.assertEqual((got, conflicts, len(kept)), ("x = a, b, c, d\n", 0, 1))
		self.assertEqual(kept[0][1], "words inserted by ours: , c; words inserted by theirs: , d")

	def test_neighbour_lines(self):
		"""Lines added beside a line that got words, and words in two neighbour lines, are kept with --keep-both; other edits conflict."""
		merge = lambda *sides: merge_text(*sides, name="a.py", keep_both=True)
		self.assertEqual(merge("p\na, b\nz\n", "p\nnew\na, b\nz\n", "p\na, x, b\nz\n")[:2], ("p\nnew\na, x, b\nz\n", 0))
		self.assertEqual(merge("a, b\nc, d\n", "a, x, b\nc, d\n", "a, b\nc, y, d\n")[:2], ("a, x, b\nc, y, d\n", 0))
		self.assertEqual(merge("a, b", "a, b\nnew", "a, x, b")[:2], ("a, x, b\nnew", 0))
		self.assertEqual(merge("a, b\n", "new\na, b\n", "a, c\n")[1], 1)
		self.assertEqual(merge("a, b\nc, d\n", "a, x, b\nc, d\n", "a, b\nc, e\n")[1], 1)
		self.assertEqual(merge("{\na\n", "{ x\na\n", "{\na, b\n")[1], 1)
		self.assertEqual(merge_text("a, b\nc, d\n", "a, x, b\nc, d\n", "a, b\nc, y, d\n", name="a.py")[1], 1)

	def test_random_lines_lose_nothing(self):
		"""A merged line holds the words of base, ours and theirs in their order."""
		rnd, merged = random.Random(292), 0
		words = ["a", "b", "a,", "(", ")", "--x", ",", " ", "[--y]", "p/q"]

		def inside(part, whole):
			"""Return True when the tokens PART occur in WHOLE in this order."""
			it = iter(whole)
			return all(x in it for x in part)

		for _ in range(4000):
			base = [rnd.choice(words) for _i in range(rnd.randint(1, 6))]
			sides = []
			for _s in range(2):
				side = list(base)
				for _i in range(rnd.randint(1, 2)):
					side[rnd.randint(0, len(side)):0] = [rnd.choice(words) for _j in range(rnd.randint(1, 3))]
				sides.append(side)
			lines = [" ".join(x).encode() + b"\n" for x in [base] + sides]
			got = CM.merge_inline(*lines)
			if got:
				merged += 1
				toks = [[w for w in CM._TOKEN.findall(x[:-1]) if w.strip()] for x in lines + [got[0]]]
				self.assertTrue(all(inside(x, toks[3]) for x in toks[:3]), (lines, got[0]))
				self.assertEqual(len(toks[3]), len(toks[1]) + len(toks[2]) - len(toks[0]), (lines, got[0]))
		self.assertGreater(merged, 100)


class ConflictReport(unittest.TestCase):
	"""conflict_report: file, line and the three sides."""

	def report(self, base, ours, theirs, written=True, swap=False):
		"""Return (report text, merged lines) of a conflicting merge."""
		details = []
		merged = CM.merge3(*[CM._lines(x.encode("utf-8")) for x in (base, ours, theirs)], details=details, swap=swap)[0]
		return "\n".join(CM.conflict_report("f.py", details, written)), merged

	def test_lines(self):
		"""The line is the marker's in the written file, else the hunk's in ours; each side is named."""
		got, merged = self.report(LINES, "new\n" + LINES.replace("line 5\n", "five A\n"), LINES.replace("line 5\n", "five B\n"))
		self.assertEqual(got, "  conflict: f.py line 6\n    ours:   five A\n    base:   line 5\n    theirs: five B")
		self.assertEqual(merged[5], b"<<<<<<< ours\n")
		two = "new\n" + LINES.replace("line 5\n", "five A\n").replace("line 9\n", "nine A\n")
		got = self.report(LINES, two, LINES.replace("line 5\n", "five B\n").replace("line 9\n", "nine B\n"), written=False)[0]
		self.assertIn("f.py line 10\n    ours:   nine A", got)

	def test_swapped_sides(self):
		"""SWAP exchanges the names only."""
		got, merged = self.report("a\n", "target\n", "copy\n", swap=True)
		self.assertIn("ours:   copy\n    base:   a\n    theirs: target", got)
		self.assertEqual(merged, [b"<<<<<<< ours\n", b"copy\n", b"=======\n", b"target\n", b">>>>>>> theirs\n"])

	def test_long_and_many(self):
		"""Long lines are cut before the difference, many lines and an empty side are summarised, control characters do not get through."""
		got = self.report("x" * 500 + "\n", "x" * 500 + "A\x1b[31m\n", "x" * 500 + "B" * 900 + "\n")[0]
		self.assertTrue(all(len(l) <= CM.CONFLICT_WIDTH + 12 for l in got.splitlines()), got)
		self.assertIn("A [31m", got)
		got = self.report("a\nb\n", "a\n1\n2\n3\n4\n5\nb\n", "a\nz\nb\n")[0]
		self.assertIn("(+2 more line(s))", got)
		self.assertIn("base:   (no line)", got)


class CloneCopy(unittest.TestCase):
	"""Copy creation with supported, unsupported and partially supported cloning."""

	def setUp(self):
		"""Isolate the source, destination and state for each case."""
		tmp = tempfile.TemporaryDirectory(dir=T)
		self.addCleanup(tmp.cleanup)
		self.source, self.dest, state = (os.path.join(tmp.name, name) for name in ("src", "dst", "state"))
		os.makedirs(state)
		state_patch = mock.patch.multiple(CM.M, STATE=state, GUARD=os.path.join(state, "guard"))
		state_patch.start()
		self.addCleanup(state_patch.stop)

	def copy(self, clone, free=None, tree=None):
		"""Create a copy with a stubbed clone helper and optional free-space reading."""
		output = io.StringIO()
		usage = shutil.disk_usage(self.source)._replace(free=free) if free is not None else None
		with contextlib.ExitStack() as stack:
			self.clone = stack.enter_context(mock.patch.object(CM.PC, "clone_file", create=True, side_effect=clone))
			self.tree = stack.enter_context(mock.patch.object(CM.PC, "clone_tree", side_effect=tree, return_value=False))
			stack.enter_context(mock.patch.object(CM.PC, "supports_tree_clone", return_value=True))
			if usage is not None:
				stack.enter_context(mock.patch.object(shutil, "disk_usage", return_value=usage))
			stack.enter_context(contextlib.redirect_stdout(output))
			stack.enter_context(contextlib.redirect_stderr(output))
			rc = CM.make_copy("j", self.source, self.dest)
		return rc, output.getvalue()

	def test_tree_snapshot(self):
		"""One snapshot supplies the base even when the source changes. Excluded subtrees stay out."""
		p = os.path.join(self.source, "dir", "a.txt")
		write(p, b"old")
		for name in (".git/head", "dir/file.pyc", "dir/.state/x", "docs/agent-status/log", "skip/data"):
			write(os.path.join(self.source, name), b"ignored")

		def snapshot(src, dst):
			"""Model an atomic directory clone with a concurrent edit."""
			shutil.copytree(src, dst)
			write(p, b"new")
			return True

		with mock.patch.dict(CM.M.CONFIG, copies={"ignore": ["skip"]}):
			rc, out = self.copy(lambda a, b: bool(shutil.copyfile(a, b)), tree=snapshot)
		self.assertEqual(rc, 0, out)
		self.assertEqual((self.clone.call_count, self.tree.call_count), (1, 1))
		self.assertEqual(os.listdir(self.dest), ["dir"])
		self.assertEqual(os.listdir(os.path.join(self.dest, "dir")), ["a.txt"])
		with zipfile.ZipFile(CM._base_zip_path("j")) as archive:
			self.assertEqual(archive.read("dir/a.txt"), b"old")
		self.assertEqual(CM.scan_changes(CM.copy_info("j")), [])

	def test_nested_destination(self):
		"""Never clone a directory into itself, even when the volume supports cloning."""
		write(os.path.join(self.source, "a"), b"base")
		self.dest = os.path.join(self.source, "work")
		rc, out = self.copy(lambda a, b: bool(shutil.copyfile(a, b)))
		self.assertEqual(rc, 0, out)
		self.tree.assert_not_called()
		self.assertEqual(os.listdir(self.dest), ["a"])

	@unittest.skipIf(os.name == "nt", "symlink privileges")
	def test_tree_symlinks(self):
		"""Pruning removes file and directory links without touching their targets."""
		write(os.path.join(self.source, "a"), b"base")
		target = os.path.join(os.path.dirname(self.source), "outside")
		write(os.path.join(target, "keep"), b"untouched")
		os.symlink(target, os.path.join(self.source, "folder"))
		os.symlink(os.path.join(target, "keep"), os.path.join(self.source, "file"))
		rc, out = self.copy(lambda a, b: bool(shutil.copyfile(a, b)),
		                    tree=lambda a, b: bool(shutil.copytree(a, b, symlinks=True)))
		self.assertEqual(rc, 0, out)
		self.assertEqual(os.listdir(self.dest), ["a"])
		self.assertEqual(read(os.path.join(target, "keep")), b"untouched")

	@unittest.skipIf(os.name == "nt", "POSIX modes")
	def test_readonly_links(self):
		"""Link only declared non-writable files and catch a same-size write with restored mtime."""
		for name in ("assets/a", "assets/edit", "assets-more/a"):
			path = os.path.join(self.source, name)
			write(path, b"old")
			os.chmod(path, 0o644 if name.endswith("edit") else 0o444)
			os.utime(path, (1600000000, 1600000000))
		with mock.patch.object(CM.PC, "PLATFORM", "linux"), mock.patch.dict(
				CM.M.CONFIG, copies={"hardlink_readonly": ["assets"]}):
			rc, out = self.copy(lambda a, b: False)
		self.assertEqual(rc, 0, out)
		self.assertIn("1 read-only hard link", out)
		for name in ("assets/a", "assets/edit", "assets-more/a"):
			self.assertEqual(os.path.samefile(os.path.join(self.source, name), os.path.join(self.dest, name)), name == "assets/a")
		info = CM.copy_info("j")
		self.assertEqual(CM.scan_changes(info), [])
		path = os.path.join(self.dest, "assets/a")
		os.chmod(path, 0o644)
		write(path, b"new")
		os.chmod(path, 0o444)
		os.utime(path, (1600000000, 1600000000))
		with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(CM.MergeStop):
			CM.scan_changes(info)
		self.assertIn("WARNING: read-only hard link modified: assets/a", err.getvalue())

	def test_link_refused(self):
		"""Invalid roots fail closed and a failed link falls back to ordinary bytes."""
		path = os.path.join(self.source, "a")
		write(path, b"old")
		with mock.patch.dict(CM.M.CONFIG, copies={"hardlink_readonly": ["../other"]}):
			self.assertEqual(self.copy(lambda a, b: False)[0], 1)
		with mock.patch.dict(CM.M.CONFIG, copies={"hardlink_readonly": ["a"]}), mock.patch.object(
				CM.PC, "link_readonly", return_value=False) as link:
			rc, out = self.copy(lambda a, b: False)
		self.assertEqual(rc, 0, out)
		link.assert_called_once()
		self.assertFalse(os.path.samefile(path, os.path.join(self.dest, "a")))

	def test_clone_snapshot_and_metadata(self):
		"""The destination bytes, hash, size and archive agree even when the source changes after cloning."""
		p = os.path.join(self.source, "a.txt")
		write(p, b"frozen\n")
		os.chmod(p, 0o751)
		os.utime(p, (1700000000, 1700000000))
		st = os.stat(p)

		def clone(src, dst):
			"""Stand in for the file clone call."""
			write(dst, read(src))
			if src == p:
				write(p, b"new source content\n")
			return True

		rc, out = self.copy(clone)
		self.assertEqual(rc, 0, out)
		self.assertIn(", cloned)", out)
		self.assertEqual(self.clone.call_count, 2)
		copied = os.path.join(self.dest, "a.txt")
		self.assertEqual(read(copied), b"frozen\n")
		self.assertEqual(os.stat(copied).st_mtime_ns, st.st_mtime_ns)
		self.assertEqual(CM._mode(os.stat(copied)), CM._mode(st))
		self.assertEqual(CM.copy_info("j")["manifest"]["files"]["a.txt"],
		                 [hashlib.sha256(b"frozen\n").hexdigest(), 7, st.st_mtime_ns, CM._mode(st)])
		with zipfile.ZipFile(CM._base_zip_path("j")) as archive:
			self.assertEqual(archive.read("a.txt"), b"frozen\n")

	def test_unsupported_probe_uses_normal_copy_and_half_free_rule(self):
		"""One failed probe skips all file clones and retains the ordinary space threshold."""
		for name in ("a", "b"):
			write(os.path.join(self.source, name), b"file\n")
		rc, out = self.copy(lambda src, dst: False, free=19)
		self.assertEqual(rc, 1, out)
		self.assertIn("more than half", out)
		self.assertFalse(os.path.exists(self.dest))
		rc, out = self.copy(lambda src, dst: False, free=20)
		self.assertEqual(rc, 0, out)
		self.assertNotIn("cloned", out)
		self.assertEqual(self.clone.call_count, 1)
		self.assertEqual(read(os.path.join(self.dest, "a")), b"file\n")

	def test_probe_allows_large_clone_and_guards_fallback(self):
		"""Large files need no archive data, but a failed file clone rechecks the ordinary copy budget."""
		write(os.path.join(self.source, "a"), b"base\n")
		large = os.path.join(self.source, "b")
		write(large, b"\0" * (CM.BASE_TEXT_MAX + 1))
		write(os.path.join(self.source, "c"), b"last\n")

		def clone(src, dst):
			"""Stand in for the file clone call."""
			if src == large:
				return False
			write(dst, read(src))
			return True

		rc, out = self.copy(clone, free=65536)
		self.assertEqual(rc, 1, out)
		self.assertIn("more than half", out)
		self.assertFalse(os.path.exists(self.dest))
		self.assertFalse(os.path.exists(CM._base_zip_path("j")))
		self.assertNotIn("j", CM.read_registry())
		rc, out = self.copy(clone)
		self.assertEqual(rc, 0, out)
		self.assertIn(", 1 cloned)", out)
		self.assertEqual(self.clone.call_count, 3)
		self.assertEqual(read(os.path.join(self.dest, "b")), read(large))

	def test_clone_checks_archive_space(self):
		"""The base has a space limit of its own, and a large clone fits when the base fits."""
		write(os.path.join(self.source, "a"), b"\0" * (CM.BASE_TEXT_MAX + 1))
		clone = lambda src, dst: bool(shutil.copyfile(src, dst))
		rc, out = self.copy(clone, free=10)
		self.assertEqual(rc, 1, out)
		self.assertIn("base archive", out)
		self.assertFalse(os.path.exists(self.dest))
		rc, out = self.copy(clone, free=65536)
		self.assertEqual(rc, 0, out)
		self.assertIn(", cloned)", out)


class Refresh(unittest.TestCase):
	"""copy-refresh in this process: fresh state folder and target per test."""

	def setUp(self):
		"""Make a target with text, CRLF, unterminated, binary and nested files."""
		for d in (STATE, os.path.join(T, "r")):
			shutil.rmtree(d, ignore_errors=True)
		os.makedirs(STATE)
		CM.M.CONFIG = {"copies": {"dir": os.path.join(STATE, "copies", "{job}", "repo")}}
		self.R = os.path.join(T, "r", "target")
		for name, data in (("a.txt", LINES), ("win.txt", LINES.replace("\n", "\r\n")), ("bare.txt", LINES[:-1]), ("bin.dat", bytes(range(256))),
		                   ("sub/s.txt", "s\n"), ("sub/t.txt", "t\n"), ("CHANGELOG.md", LOG)):
			write(os.path.join(self.R, *name.split("/")), data)
		self.C = self.copy("j")

	def copy(self, job):
		"""Make the copy JOB of the target; return its folder."""
		with contextlib.redirect_stdout(None):
			self.assertEqual(CM.make_copy(job, self.R), 0)
		return os.path.join(STATE, "copies", job, "repo")

	def edit(self, top, name, old, new):
		"""Replace OLD by NEW in the file NAME of TOP."""
		p = os.path.join(top, *name.split("/"))
		data = read(p)
		self.assertIn(old.encode(), data)
		write(p, data.replace(old.encode(), new.encode(), 1))

	def refresh(self, rc=0, job="j", **kw):
		"""Run refresh_copy, check the exit code RC and return the output."""
		out = []
		self.assertEqual(CM.refresh_copy(job, out=out.append, **kw), rc, "\n".join(out))
		return "\n".join(str(x) for x in out)

	def merge(self, rc=0, job="j", **kw):
		"""Run merge_copies without tests, check the exit code RC and return the output."""
		out = []
		self.assertEqual(CM.merge_copies([job], no_test=True, out=out.append, **kw), rc, "\n".join(out))
		return "\n".join(str(x) for x in out)

	def changed(self, job="j"):
		"""Return the paths changed in the copy against its base."""
		return [c["path"] for c in CM.scan_changes(CM.copy_info(job))]

	def direct(self, **kw):
		"""Return the target tree a direct merge of the copy would give (the target itself stays as it is)."""
		keep = os.path.join(T, "r", "keep")
		shutil.copytree(self.R, keep, copy_function=lambda a, b: shutil.copystat(a, b) if CM.PC.clone_file(a, b) else shutil.copy2(a, b))
		self.merge(**kw)
		want = tree(self.R)
		shutil.rmtree(self.R)
		os.rename(keep, self.R)
		CM.update_registry("j", drop=("merge",))
		return want

	def both_sides(self):
		"""Change the target and the copy in every way that merges."""
		for top, n in ((self.R, 3), (self.C, 15)):
			for name in ("a.txt", "win.txt", "bare.txt"):
				self.edit(top, name, "line %d" % n, "LINE %d" % n)
		self.edit(self.R, "CHANGELOG.md", "- old one\n", "- old one\n- target\n- same\n")
		self.edit(self.C, "CHANGELOG.md", "- old one\n", "- old one\n- copy\n- same\n")
		write(os.path.join(self.R, "bin.dat"), bytes(range(255, -1, -1)))
		write(os.path.join(self.R, "new", "t.txt"), "t")
		write(os.path.join(self.C, "new", "c.txt"), "c\r\n")
		for top in (self.R, self.C):
			write(os.path.join(top, "both.txt"), "both\n")
		os.remove(os.path.join(self.R, "sub", "t.txt"))
		os.remove(os.path.join(self.C, "sub", "s.txt"))

	def test_case_rename_only(self):
		"""Equal bytes still require a rename, even when the add sorts before the delete."""
		os.rename(os.path.join(self.C, "a.txt"), os.path.join(self.C, "stage"))
		os.rename(os.path.join(self.C, "stage"), os.path.join(self.C, "A.txt"))
		self.merge()
		self.assertEqual(tree(self.R), tree(self.C))
		self.merge(force=True)
		self.assertEqual(tree(self.R), tree(self.C))
		self.assertFalse(os.path.exists(os.path.join(self.R, ".smk", "tmp")), "the rename needs no temporary folder")

	def test_case_rename_folder(self):
		"""A refresh changes a shared parent once and preserves both files."""
		os.rename(os.path.join(self.R, "sub"), os.path.join(self.R, "stage"))
		os.rename(os.path.join(self.R, "stage"), os.path.join(self.R, "Sub"))
		self.edit(self.R, "Sub/t.txt", "t", "changed")
		self.refresh()
		self.assertEqual(tree(self.C), tree(self.R))
		self.assertEqual(self.changed(), [])

	def test_case_rename_merge(self):
		"""Both sort orders, with and without edits, dry run, replay and revert."""
		for old, new in (("sub/s.txt", "sub/S.txt"), ("CHANGELOG.md", "changelog.md")):
			os.rename(os.path.join(self.C, old), os.path.join(self.C, "stage"))
			os.rename(os.path.join(self.C, "stage"), os.path.join(self.C, new))
		write(os.path.join(self.C, "changelog.md"), b"edited\r\n")
		before = tree(self.R)
		dry = self.merge(dry=True)
		self.assertEqual(tree(self.R), before)
		out = self.merge()
		self.assertEqual(tree(self.R), tree(self.C))
		for report in (dry, out):
			self.assertIn("sub/s.txt -> sub/S.txt", report)
			self.assertIn("CHANGELOG.md -> changelog.md", report)
			self.assertIn("git mv -f", report)
		self.assertIn("already applied", self.merge())
		for rel in ("sub/S.txt", "changelog.md"):
			os.remove(os.path.join(self.R, rel))
		for rel in ("sub/s.txt", "CHANGELOG.md"):
			write(os.path.join(self.R, rel), before[rel][0])
		self.merge()
		self.assertEqual(tree(self.R), tree(self.C))

	def test_case_rename_refresh(self):
		"""The old spelling leaves the base even after an interrupted refresh."""
		os.rename(os.path.join(self.R, "a.txt"), os.path.join(self.R, "stage"))
		os.rename(os.path.join(self.R, "stage"), os.path.join(self.R, "A.txt"))
		with mock.patch.object(CM, "_adopt_base", side_effect=KeyboardInterrupt):
			self.assertRaises(KeyboardInterrupt, self.refresh)
		self.refresh()
		self.assertEqual(tree(self.C), tree(self.R))
		self.assertEqual(self.changed(), [])
		self.edit(self.C, "A.txt", "line 1", "edited")
		self.merge()
		self.assertEqual(tree(self.C), tree(self.R))

	def test_case_rename_preserves_target_edits(self):
		"""A conflicting edit to the old path still stops the whole merge."""
		os.rename(os.path.join(self.C, "a.txt"), os.path.join(self.C, "stage"))
		os.rename(os.path.join(self.C, "stage"), os.path.join(self.C, "A.txt"))
		self.edit(self.R, "a.txt", "line 1", "edited")
		before = tree(self.R)
		self.merge(1)
		self.assertEqual(tree(self.R), before)

	def test_refresh_then_merge_equals_direct_merge(self):
		"""Text, CRLF, no final newline, binary, new, deleted and changelog files: same target with and without a refresh; mtimes are used safely."""
		self.both_sides()
		want = self.direct()
		out = self.refresh()
		self.assertIn("refreshed from", out)
		self.assertEqual(tree(self.C), want)
		self.assertEqual(self.changed(), ["CHANGELOG.md", "a.txt", "bare.txt", "new/c.txt", "sub/s.txt", "win.txt"])
		self.assertIn("already up to date", self.refresh())
		self.assertEqual(tree(self.C), want)
		self.merge()
		self.assertEqual(tree(self.R), want)
		self.assertEqual([n for n in os.listdir(os.path.join(STATE, "copies", "base")) if not n.endswith((".json", ".zip", ".lock")) or ".next" in n], [])

	def test_refresh_twice_with_work_between(self):
		"""A second refresh after more work on both sides merges only what is new."""
		self.both_sides()
		self.refresh()
		self.edit(self.C, "a.txt", "line 10\n", "line 10 copy\n")
		self.edit(self.R, "a.txt", "line 6\n", "line 6 target\n")
		want = self.direct()
		self.refresh()
		self.merge()
		self.assertEqual(tree(self.R), want)

	def test_refresh_after_merge(self):
		"""After an applied merge the refresh leaves no changes of the copy; later work merges without --force."""
		self.edit(self.C, "a.txt", "line 3\n", "line 3 copy\n")
		self.merge()
		self.edit(self.R, "a.txt", "line 9\n", "line 9 target\n")
		self.refresh()
		self.assertEqual(self.changed(), [])
		self.edit(self.C, "a.txt", "line 12\n", "line 12 copy\n")
		self.merge()
		self.assertEqual(read(os.path.join(self.R, "a.txt")).decode(), LINES.replace("line 3\n", "line 3 copy\n").replace("line 9\n", "line 9 target\n").replace("line 12\n", "line 12 copy\n"))

	@unittest.skipIf(os.name == "nt", "no permission bits")
	def test_modes(self):
		"""A mode changed only in the target survives a direct merge and a refresh; a mode changed in the copy arrives."""
		os.chmod(os.path.join(self.R, "a.txt"), 0o755)
		os.chmod(os.path.join(self.R, "sub", "s.txt"), 0o755)
		os.chmod(os.path.join(self.C, "bare.txt"), 0o755)
		self.edit(self.C, "a.txt", "line 3\n", "line 3 copy\n")
		want = self.direct()
		self.assertEqual([want[n][1] for n in ("a.txt", "sub/s.txt", "bare.txt", "win.txt")], [0o755, 0o755, 0o755, want["win.txt"][1]])
		self.refresh()
		self.assertEqual(tree(self.C), want)
		self.merge()
		self.assertEqual(tree(self.R), want)

	def test_conflict_writes_nothing_then_markers(self):
		"""A line changed on both sides is listed and nothing is written; --write-markers puts the markers into the copy, which blocks the merge."""
		self.edit(self.C, "a.txt", "line 3\n", "line 3 copy\n")
		self.edit(self.R, "a.txt", "line 3\n", "line 3 target\n")
		self.edit(self.R, "win.txt", "line 3", "LINE 3")
		before, base = tree(self.C), read(os.path.join(STATE, "copies", "base", "j.json"))
		out = self.refresh(1)
		self.assertIn("conflict: a.txt line 3\n    ours:   line 3 copy\n    base:   line 3\n    theirs: line 3 target", out)
		self.assertIn("nothing was written", out)
		self.assertEqual((tree(self.C), read(os.path.join(STATE, "copies", "base", "j.json"))), (before, base))
		self.refresh(1, write_markers=True)
		self.assertIn(b"<<<<<<< ours\nline 3 copy\n=======\nline 3 target\n>>>>>>> theirs\n", read(os.path.join(self.C, "a.txt")))
		self.assertIn(b"LINE 3\r\n", read(os.path.join(self.C, "win.txt")))
		target = tree(self.R)
		self.assertIn("still has conflict markers", self.merge(1))
		self.assertIn("still has conflict markers", self.refresh(1))
		self.assertEqual(tree(self.R), target)
		write(os.path.join(self.C, "a.txt"), LINES.replace("line 3\n", "line 3 copy target\n"))
		self.merge()
		self.assertIn(b"line 3 copy target\n", read(os.path.join(self.R, "a.txt")))

	def test_refused(self):
		"""Files that cannot be merged stop the refresh with nothing written: binary, deleted in the target, new on both sides, folder clash."""
		def binary():
			"""Both sides change the binary file."""
			write(os.path.join(self.R, "bin.dat"), b"\0t")
			write(os.path.join(self.C, "bin.dat"), b"\0c")

		def deleted():
			"""The target deletes a file the copy changed."""
			os.remove(os.path.join(self.R, "a.txt"))
			self.edit(self.C, "a.txt", "line 3\n", "line 3 copy\n")

		def added():
			"""Both sides add one path with different content."""
			write(os.path.join(self.R, "n.txt"), "t\n")
			write(os.path.join(self.C, "n.txt"), "c\n")

		def clash():
			"""The target adds a folder where the copy has a new file."""
			write(os.path.join(self.R, "x", "y.txt"), "t\n")
			write(os.path.join(self.C, "x"), "c\n")

		for change, text in ((binary, "cannot be merged line by line"), (deleted, "deleted in the target"), (added, "already exists in the target"), (clash, "folder")):
			with self.subTest(change.__name__):
				self.setUp2(change)
				before = tree(self.C)
				self.assertIn(text, self.refresh(1, write_markers=True))
				self.assertEqual(tree(self.C), before)

	def setUp2(self, change):
		"""Start again from a fresh target and copy, then apply CHANGE."""
		self.setUp()
		change()

	def test_target_with_markers_and_unfinished_merge(self):
		"""No refresh from a target with open conflict markers, nor while the merge of this copy is unfinished."""
		k = self.copy("k")
		self.edit(self.C, "a.txt", "line 3\n", "line 3 copy\n")
		self.edit(self.R, "a.txt", "line 3\n", "line 3 target\n")
		self.merge(1)
		self.assertIn("is not finished (conflict)", self.refresh(1))
		self.assertIn("unresolved conflicts", self.refresh(1, job="k"))
		self.assertEqual(read(os.path.join(k, "a.txt")).decode(), LINES)

	def test_file_changes_before_the_write(self):
		"""A file changed after the plan was made: nothing is written, the base stays."""
		self.both_sides()
		base, real = read(os.path.join(STATE, "copies", "base", "j.json")), CM._plan_refresh

		def plan(*args):
			"""Plan, then change a file of the copy like a working agent."""
			got = real(*args)
			write(os.path.join(self.C, "bin.dat"), b"\0agent")
			return got
		CM._plan_refresh = plan
		try:
			self.assertIn("changed in the copy during the refresh: bin.dat; nothing was written", self.refresh(1))
		finally:
			CM._plan_refresh = real
		self.assertEqual((read(os.path.join(self.C, "bin.dat")), read(os.path.join(STATE, "copies", "base", "j.json"))), (b"\0agent", base))
		self.assertFalse(os.path.exists(os.path.join(self.C, "new", "t.txt")))

	def stopped(self, error):
		"""Refresh while the second write meets ERROR ("edit": the third file changes; else this exception is raised)."""
		real, calls = CM.apply_actions, []

		def apply(top, actions):
			"""Count the writes and disturb them."""
			calls.append(actions[0]["path"])
			if error != "edit" and len(calls) == 3:
				raise error
			real(top, actions)
			if error == "edit" and len(calls) == 2:
				self.edit(self.C, "win.txt", "line 18", "line 18 agent")
		CM.apply_actions = apply
		try:
			return self.refresh(1) if error == "edit" or isinstance(error, OSError) else self.assertRaises(type(error), CM.refresh_copy, "j", out=lambda line: None)
		finally:
			CM.apply_actions = real

	def test_only_the_scanned_bytes_are_merged(self):
		"""A file of the copy that changes, goes or comes back between the scan and the plan stops the merge before the first write."""
		self.edit(self.C, "a.txt", "line 5", "LINE 5")
		self.edit(self.C, "win.txt", "line 5", "LINE 5")
		os.remove(os.path.join(self.C, "sub", "s.txt"))
		before, copied, plan = tree(self.R), {n: read(os.path.join(self.C, n)) for n in ("a.txt", "win.txt")}, CM.plan_merge
		for name, late in (("win.txt", lambda p: write(p, "unchecked\n")), ("win.txt", os.remove), ("sub/s.txt", lambda p: write(p, "s\n"))):
			def planned(*args, **kw):
				"""Another process works in the copy just before the plan."""
				late(os.path.join(self.C, *name.split("/")))
				return plan(*args, **kw)
			with unittest.mock.patch.object(CM, "plan_merge", planned):
				self.assertIn("%s changed in the copy while it was read" % name, self.merge(1))
			self.assertEqual(tree(self.R), before)
			for n, data in copied.items():
				write(os.path.join(self.C, n), data)
			if name == "sub/s.txt":
				os.remove(os.path.join(self.C, "sub", "s.txt"))
		self.merge()
		self.assertEqual(tree(self.R), tree(self.C))

	@unittest.skipIf(CM.PC.is_windows(), "no permission bits")
	def test_a_chmod_during_the_refresh_stays(self):
		"""The mode of a copy file that changes after the plan is not written back, whether the refresh replaces or deletes the file."""
		self.edit(self.R, "a.txt", "line 5", "LINE 5")
		os.remove(os.path.join(self.R, "bin.dat"))
		plan = CM._plan_refresh
		for name in ("a.txt", "bin.dat"):
			path = os.path.join(self.C, name)

			def planned(*args):
				"""The agent makes the file executable after the plan."""
				done = plan(*args)
				os.chmod(path, 0o755)
				return done
			with unittest.mock.patch.object(CM, "_plan_refresh", planned):
				self.assertIn("changed in the copy during the refresh: " + name, self.refresh(1))
			self.assertEqual(CM._mode(os.stat(path)), 0o755)
			os.chmod(path, 0o644)
		self.refresh()
		self.assertEqual(tree(self.R), tree(self.C))

	def test_the_base_archive_is_opened_once(self):
		"""One plan opens the archive of the base once, at the first file that needs it."""
		write(os.path.join(self.C, "new.txt"), "n\n")
		opened, real = [], CM.zipfile.ZipFile

		def zipped(*args, **kw):
			"""Count the archives that are opened."""
			opened.append(args[0])
			return real(*args, **kw)
		for expected, change in ((0, lambda: None), (1, lambda: [self.edit(self.C, n, "line 5", "LINE 5") for n in ("a.txt", "win.txt", "bare.txt")])):
			change()
			info = CM.copy_info("j")
			changes = CM.scan_changes(info)
			opened.clear()
			with unittest.mock.patch.object(CM.zipfile, "ZipFile", zipped):
				actions, state, totals = CM.plan_merge("j", info, changes, self.R)
			self.assertEqual((len(opened), len(actions), state), (expected, len(changes), "applied"))
		self.assertEqual((totals["plus"], totals["minus"]), (4, 3))

	def test_stopped_refresh_continues(self):
		"""A file that changes meanwhile, a write error and Ctrl-C stop the refresh; the rerun completes it without doubling anything."""
		for error in ("edit", PermissionError("locked"), KeyboardInterrupt()):
			with self.subTest(str(error) or type(error).__name__):
				self.setUp2(self.both_sides)
				want = self.direct()
				out = self.stopped(error)
				if out:
					self.assertIn("run the command again for the rest", out)
				self.refresh()
				if error == "edit":
					want["win.txt"] = (want["win.txt"][0].replace(b"line 18", b"line 18 agent"), want["win.txt"][1])
				self.assertEqual(tree(self.C), want)
				self.merge()
				self.assertEqual(tree(self.R), want)

	def test_killed_refresh(self):
		"""The process dies between the writes and the new base: merge-copies refuses, copy-refresh finishes the work."""
		self.both_sides()
		want, real = self.direct(), CM._adopt_base

		def dead(*args):
			"""Stand for a killed process."""
			raise KeyboardInterrupt()
		CM._adopt_base = dead
		try:
			self.stopped(KeyboardInterrupt())
		finally:
			CM._adopt_base = real
		self.assertIn("run copy-refresh j", self.merge(1))
		self.assertIn("finished the base of an interrupted refresh", self.refresh())
		self.assertEqual(tree(self.C), want)
		self.merge()
		self.assertEqual(tree(self.R), want)

	def test_busy_copy(self):
		"""While one command works on a copy, a second one stops with a clear message."""
		CM.COPY_LOCK_WAIT, wait = 0.05, CM.COPY_LOCK_WAIT
		try:
			with CM._copy_lock("j"):
				r = subprocess.run([sys.executable, "-I", "-c", LOCK_PROBE, tkit.kit_path("platform_compat", folder=KIT), os.path.join(STATE, "copies", "base", "j.lock")],
				                   stdout=subprocess.PIPE, timeout=300)
				self.assertEqual(r.stdout.strip(), b"busy")
				self.assertIn("in use by another", self.refresh(1))
		finally:
			CM.COPY_LOCK_WAIT = wait

	def test_random_trees(self):
		"""Random edits on both sides: when a direct merge works, refresh + merge gives the same target; else both stop."""
		rnd, same = random.Random(4), 0
		for _ in range(40):
			self.setUp()
			for top in (self.R, self.C):
				for _i in range(rnd.randint(1, 6)):
					name = rnd.choice(["a.txt", "win.txt", "bare.txt", "CHANGELOG.md", "sub/s.txt", "n%d.txt" % rnd.randint(1, 4)])
					p = os.path.join(top, *name.split("/"))
					lines = CM._lines(read(p)) if os.path.exists(p) else []
					at = rnd.randint(0, len(lines))
					what = rnd.random()
					if what < 0.1 and lines:
						os.remove(p)
					elif what < 0.4:
						write(p, b"".join(lines[:at] + lines[at + 1:]))
					else:
						write(p, b"".join(lines[:at] + [b"- new %d\n" % rnd.randint(1, 5)] + lines[at:]))
			out = []
			keep = os.path.join(T, "r", "keep")
			shutil.copytree(self.R, keep, copy_function=lambda a, b: shutil.copystat(a, b) if CM.PC.clone_file(a, b) else shutil.copy2(a, b))
			direct = CM.merge_copies(["j"], no_test=True, out=out.append)
			want = tree(self.R)
			shutil.rmtree(self.R)
			os.rename(keep, self.R)
			CM.update_registry("j", drop=("merge",))
			before = tree(self.C)
			rc = CM.refresh_copy("j", out=out.append)
			self.assertEqual(rc, direct, "\n".join(map(str, out)))
			if rc:
				self.assertEqual(tree(self.C), before)
				continue
			same += 1
			self.merge()
			self.assertEqual(tree(self.R), want, "\n".join(map(str, out)))
		self.assertGreater(same, 5)


LOCK_PROBE = """import sys
m = type(sys)("pc"); m.__file__ = sys.argv[1]
exec(compile(open(sys.argv[1], encoding="utf-8").read(), sys.argv[1], "exec"), m.__dict__)
print("free" if m.lock_try(open(sys.argv[2], "a+")) else "busy")
"""


class Commands(unittest.TestCase):
	"""The command line in a temp project."""

	def setUp(self):
		"""Make a target and two copies of it."""
		for d in (STATE, os.path.join(T, "r")):
			shutil.rmtree(d, ignore_errors=True)
		self.R = os.path.join(T, "r", "target")
		write(os.path.join(self.R, "a.txt"), LINES)
		write(os.path.join(self.R, "b.txt"), "b\n")
		self.copies = {}
		for job in ("j1", "j2"):
			rc, out = run("copy", job, "--source", self.R)
			self.assertEqual(rc, 0, out)
			self.copies[job] = os.path.join(STATE, "copies", job, "repo")

	def test_overlap(self):
		"""Files changed in more than one open copy are listed with the jobs; an applied copy no longer counts."""
		rc, out = run("copies", "--overlap")
		self.assertEqual((rc, out.strip()), (0, "0 file(s) changed in more than one of 2 open copies"))
		for n, job in ((3, "j1"), (15, "j2")):
			write(os.path.join(self.copies[job], "a.txt"), LINES.replace("line %d\n" % n, "LINE\n"))
		write(os.path.join(self.copies["j1"], "b.txt"), "only j1\n")
		rc, out = run("copies", "--overlap")
		self.assertEqual((rc, out.split("\n")[0]), (0, "a.txt: j1, j2"), out)
		self.assertNotIn("b.txt", out)
		self.assertEqual(run("merge-copies", "j1", "--target", self.R, "--no-test")[0], 0)
		self.assertIn("0 file(s) changed in more than one of 1 open copy", run("copies", "--overlap")[1])
		self.assertEqual(run("copies", "--nope")[0], 2)

	def test_refresh_and_report(self):
		"""copy-refresh works as a command; a conflict of merge-copies (also --dry-run) is printed with its lines."""
		write(os.path.join(self.copies["j1"], "a.txt"), LINES.replace("line 3\n", "line 3 copy\n"))
		write(os.path.join(self.R, "b.txt"), "b target\n")
		rc, out = run("copy-refresh", "j1")
		self.assertEqual(rc, 0, out)
		self.assertIn("j1: refreshed from", out)
		self.assertEqual(read(os.path.join(self.copies["j1"], "b.txt")), b"b target\n")
		write(os.path.join(self.R, "a.txt"), LINES.replace("line 3\n", "line 3 target\n"))
		text = "conflict: a.txt line 3\n    ours:   line 3 target\n    base:   line 3\n    theirs: line 3 copy"
		for extra in (["--dry-run"], []):
			rc, out = run("merge-copies", "j1", "--target", self.R, "--no-test", *extra)
			self.assertEqual(rc, 1, out)
			self.assertIn(text, out.replace("\r\n", "\n"))

	def test_usage(self):
		"""Wrong arguments print the usage, an unknown job a clear message, help knows the command."""
		for args in ((), ("j1", "j2"), ("--nope",), ("j1", "--target")):
			rc, out = run("copy-refresh", *args)
			self.assertEqual(rc, 2, out)
			self.assertIn("usage: master.py copy-refresh", out)
		rc, out = run("copy-refresh", "nojob")
		self.assertEqual(rc, 1, out)
		self.assertIn("no copy for nojob", out)
		self.assertIn("copy-refresh JOB", run("help", "copy-refresh")[1])


load_tests = tkit.load_shard


if __name__ == "__main__":
	unittest.main(verbosity=2)
