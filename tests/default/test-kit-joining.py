#!/usr/bin/env python3
"""Joining many patches: start versions and three-way `merge-patches`, remembered solutions (`merge-memory`), the next version
(`next`, `agent-done`), the lost-line report (`merge-check`) and the checks of joined files. Any OS, temp folders only, no git.
Usage: python3 -I test-kit-joining.py [KIT_ROOT]"""
import atexit
import difflib
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".."))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitjoining-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
PROJ, STATE = os.path.join(T, "proj"), os.path.join(T, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ".state"))
KIT = os.path.join(PROJ, "session-master-kit")
ENV = {k: v for k, v in os.environ.items() if k not in ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID")}
ENV.update(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", PYTHONIOENCODING="utf-8")
LINES = b"".join(b"line %d\n" % i for i in range(1, 31))
COUNT = [0]


def run(*args):
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
	                   env=ENV, cwd=PROJ, timeout=1500)
	return r.returncode, r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")


def write(path, data):
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "wb") as f:
		f.write(data)


def read(path):
	with open(path, "rb") as f:
		return f.read()


def folder(files):
	COUNT[0] += 1
	top = os.path.join(T, "f%d" % COUNT[0])
	os.makedirs(top)
	for rel, data in files.items():
		write(os.path.join(top, rel), data)
	return top


def patch(name, changes, start=True):
	"""A `diff -ruN` patch NAME.patch for CHANGES {path: (before, after)} with its start folder."""
	out = []
	for rel, (old, new) in changes.items():
		for line in difflib.diff_bytes(difflib.unified_diff, old.splitlines(True), new.splitlines(True),
		                               b"a/" + rel.encode() if old else b"/dev/null", b"b/" + rel.encode() if new else b"/dev/null"):
			out.append(line if line.endswith(b"\n") else line + b"\n\\ No newline at end of file\n")
	top = folder({})
	path = os.path.join(top, name + ".patch")
	write(path, b"".join(out))
	if start:
		for rel, (old, _new) in changes.items():
			if old:
				write(os.path.join(top, name + ".start", rel), old)
	return path


def edit(data, number, text):
	return data.replace(b"line %d\n" % number, text)


class ThreeWay(unittest.TestCase):
	def test_moved_context_merges_only_with_start(self):
		mine = edit(LINES, 10, b"ten changed\n")
		theirs = edit(LINES, 12, b"twelve changed\n")
		bare = patch("bare", {"a.txt": (LINES, theirs)}, start=False)
		full = patch("full", {"a.txt": (LINES, theirs)})
		target = folder({"a.txt": mine})
		rc, out = run("merge-patches", target, bare)
		self.assertEqual((rc, read(target + "/a.txt")), (1, mine), out)
		rc, out = run("merge-patches", target, full)
		self.assertEqual(rc, 0, out)
		self.assertIn("three-way: a.txt (patch full.patch)", out)
		self.assertEqual(read(target + "/a.txt"), edit(mine, 12, b"twelve changed\n"))

	def test_conflict_writes_nothing_then_memory(self):
		ours, theirs = edit(LINES, 15, b"ours\n"), edit(LINES, 15, b"theirs\n")
		p = patch("clash", {"m.txt": (LINES, theirs), "other.txt": (b"x\n", b"y\n")})
		target = folder({"m.txt": ours, "other.txt": b"x\n"})
		rc, out = run("merge-patches", target, p)
		self.assertEqual((rc, read(target + "/m.txt"), read(target + "/other.txt")), (1, ours, b"x\n"), out)
		self.assertIn("conflict: m.txt line 15", out)
		self.assertIn("clash.patch", out)
		new = os.path.join(T, "into")
		rc, out = run("merge-patches", target, p, "--into", new)
		self.assertEqual(rc, 1, out)
		self.assertIn(b"<<<<<<< ours", read(new + "/m.txt"))
		self.assertEqual(read(target + "/m.txt"), ours)
		solved = folder({"m.txt": edit(LINES, 15, b"ours and theirs\n")})
		rc, out = run("merge-memory", "learn", new, solved)
		self.assertIn("learned 1 solution", out)
		ident = out.split(":")[-1].strip()
		near = folder({"m.txt": edit(ours, 13, b"changed context\n"), "other.txt": b"x\n"})
		rc, out = run("merge-patches", near, p)
		self.assertEqual(rc, 1, out)
		self.assertNotIn("remembered", out)
		rc, out = run("merge-patches", target, p, "--no-memory")
		self.assertEqual(rc, 1, out)
		rc, out = run("merge-patches", target, p)
		self.assertEqual(rc, 0, out)
		self.assertIn("remembered %s m.txt:15" % ident, out)
		self.assertEqual(read(target + "/m.txt"), edit(LINES, 15, b"ours and theirs\n"))
		self.assertIn(ident, run("merge-memory", "list")[1])
		self.assertIn("ours and theirs", run("merge-memory", "show", ident)[1])
		self.assertEqual(run("merge-memory", "forget", ident)[0], 0)
		write(target + "/m.txt", ours)
		write(target + "/other.txt", b"x\n")
		self.assertEqual(run("merge-patches", target, p)[0], 1)

	def test_markdown_crlf_and_no_final_newline(self):
		log = b"# Log\n\n- old\n\n## 1.0\n"
		added = lambda text: log.replace(b"- old\n", b"- old\n" + text)
		crlf = LINES.replace(b"\n", b"\r\n")
		tail = LINES + b"last"
		p = patch("p", {"CHANGELOG.md": (log, added(b"- theirs\n")), "c.txt": (crlf, crlf.replace(b"line 12\r\n", b"t\r\n")),
		                "n.txt": (tail, tail.replace(b"line 3\n", b"three\n"))})
		target = folder({"CHANGELOG.md": added(b"- ours\n"), "c.txt": crlf.replace(b"line 10\r\n", b"o\r\n"),
		                 "n.txt": tail.replace(b"line 1\n", b"one\n")})
		rc, out = run("merge-patches", target, p)
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(target + "/CHANGELOG.md"), added(b"- ours\n- theirs\n"))
		self.assertEqual(read(target + "/c.txt"), crlf.replace(b"line 10\r\n", b"o\r\n").replace(b"line 12\r\n", b"t\r\n"))
		self.assertEqual(read(target + "/n.txt"), tail.replace(b"line 1\n", b"one\n").replace(b"line 3\n", b"three\n"))

	def test_delete_against_change_and_java_brackets(self):
		p = patch("gone", {"d.txt": (LINES, b"")})
		target = folder({"d.txt": edit(LINES, 3, b"changed\n")})
		rc, out = run("merge-patches", target, p)
		self.assertEqual(rc, 1, out)
		self.assertTrue(os.path.isfile(target + "/d.txt"))
		from_text = b"class A {\n\tint a;\n}\n"
		from_java = load("joining")
		self.assertTrue(from_java.java_balanced(from_text + b'// }\nString s = "{";\n'))
		self.assertFalse(from_java.java_balanced(from_text + b"}\n"))

	def test_removed_name_still_used(self):
		lib = b"def helper():\n\treturn 1\n\n\ndef keep():\n\treturn 2\n\n\n" + b"".join(b"X%d = 1\n" % i for i in range(9))
		p = patch("drop", {"lib.py": (lib, lib.replace(b"def helper():\n\treturn 1\n\n\n", b""))})
		target = folder({"lib.py": lib.replace(b"return 2", b"return 22"), "use.py": b"import lib\nlib.helper()\n"})
		p2 = patch("more", {"lib.py": (lib, lib.replace(b"X4 = 1", b"X4 = 3"))})
		rc, out = run("merge-patches", target, p, p2)
		self.assertEqual(rc, 0, out)
		self.assertIn("check: helper removed from lib.py by drop.patch is still used in use.py", out)

	def test_conflict_markers_remove_no_name(self):
		lib = b"def helper():\n\treturn 1\n"
		p = patch("theirs", {"lib.py": (lib, lib.replace(b"return 1", b"return 3"))})
		target = folder({"lib.py": lib.replace(b"return 1", b"return 2"), "use.py": b"import lib\nlib.helper()\n"})
		rc, out = run("merge-patches", target, p)
		self.assertEqual(rc, 1, out)
		self.assertNotIn("removed from", out)

	def test_export_needs_the_setting(self):
		p = patch("e", {"m.txt": (LINES, edit(LINES, 2, b"t\n"))})
		target = folder({"m.txt": edit(LINES, 2, b"o\n")})
		rc, out = run("merge-patches", target, p, "--into", os.path.join(T, "exp"), "--export", os.path.join(T, "e.json"))
		self.assertIn("copies.merge_export", out)
		self.assertFalse(os.path.exists(os.path.join(T, "exp")))

	def test_export_writes_a_new_file_only(self):
		import json
		conf = PROJ + "/.claude/session-master-config.json"
		before = read(conf) if os.path.exists(conf) else None
		data = json.loads(before) if before else {}
		write(conf, json.dumps(dict(data, copies=dict(data.get("copies") or {}, merge_export=True))).encode())
		self.addCleanup(lambda: write(conf, before) if before is not None else os.remove(conf))
		p = patch("e", {"m.txt": (LINES, edit(LINES, 2, b"t\n"))})
		target = folder({"m.txt": edit(LINES, 2, b"o\n"), "valuable.py": b"x = 1\n"})
		new = os.path.join(T, "exported")
		out = run("merge-patches", target, p, "--into", new, "--export", target + "/valuable.py")[1]
		self.assertIn("exists already", out)
		self.assertEqual((read(target + "/valuable.py"), os.path.exists(new)), (b"x = 1\n", False))
		out = run("merge-patches", target, p, "--into", new, "--export", new + ".json")[1]
		rows = json.loads(read(new + ".json"))
		self.assertEqual([(r["path"], r["patch"], r["base"], r["ours"], r["theirs"]) for r in rows], [("m.txt", "e.patch", "line 2\n", "o\n", "t\n")], out)
		self.assertIn("line 12\n", rows[0]["around"])
		clash = new + "-clash"	# the export names a file which the join itself makes: there after the first look
		rc, out = run("merge-patches", target, p, "--into", clash, "--export", clash + "/valuable.py")
		self.assertEqual((rc, "exists already" in out, os.path.exists(clash)), (1, True, False), out)
		taken = Path(T) / "taken.json"
		taken.write_bytes(b"of another merge")
		with self.assertRaisesRegex(ValueError, "exists already"):
			load("joining").export(taken, mock.Mock(conflicts=[]), [])
		self.assertEqual(taken.read_bytes(), b"of another merge")


class LostLines(unittest.TestCase):
	def test_planted_lost_line(self):
		new = edit(LINES, 4, b"added by the patch\n")
		p = patch("p", {"a.txt": (LINES, new)})
		rc, out = run("merge-check", folder({"a.txt": new}), p)
		self.assertEqual((rc, out.strip()), (0, "no lost lines in 1 patch(es)"))
		rc, out = run("merge-check", folder({"a.txt": LINES}), p)
		self.assertEqual(rc, 0, out)
		self.assertIn("a.txt (p.patch): + added by the patch", out)


def load(name):
	if "smk" not in sys.modules:
		sys.path.insert(0, KIT)
		sys.modules.setdefault("smk_kit_loader", tkit.kit_loader(tkit.kit_path("kit_loader", folder=KIT)))
		from smk.base import flat
		flat.KL, flat.KIT = sys.modules["smk_kit_loader"], KIT
		flat.stand_in = lambda: None
	package = "smk.upkeep." if name == "next_version" else "smk.copies."
	return __import__(package + name, fromlist=[name])


def registry(folders, rows=None, copies=None):
	"""A project registry stand-in: of() knows FOLDERS {key: folder}, owner() also the working COPIES {folder: key}."""
	reg = mock.Mock()
	reg.of.side_effect = lambda p: next((k for k, f in folders.items() if str(p).startswith(f)), None)
	reg.owner.side_effect = lambda p: next((k for f, k in (copies or {}).items() if str(p).startswith(f)), None) or reg.of(p)
	reg.rows = rows or {k: {"folder": f} for k, f in folders.items()}
	return reg


class Faults(unittest.TestCase):
	"""Writing through links, partial joins, dry runs, the pending store and project settings."""

	@unittest.skipIf(os.name == "nt", "needs symlinks")
	def test_start_folder_and_parents_are_never_links(self):
		J = load("joining")
		p = patch("linked", {"x": (b"one\n", b"two\n")}, start=False)
		outside = folder({"x": b"untouched\n", "sub/s": b"private\n"})
		os.symlink(outside, p[:-6] + ".start")
		with self.assertRaises(ValueError):
			J.save_starts(p, lambda _rel: [b"one\n"])
		self.assertEqual(read(outside + "/x"), b"untouched\n")
		os.remove(p[:-6] + ".start")
		os.makedirs(p[:-6] + ".start")
		os.link(outside + "/x", p[:-6] + ".start/x")
		J.save_starts(p, lambda _rel: [b"one\n"])
		self.assertEqual((read(outside + "/x"), read(p[:-6] + ".start/x")), (b"untouched\n", b"one\n"))
		os.symlink(outside + "/sub", p[:-6] + ".start/extra")
		nv = load("next_version")
		with mock.patch.object(nv, "folder", return_value=folder({})):
			kept = nv._keep_patch("home", p, "job")
		self.assertEqual(sorted(os.listdir(kept[:-6] + ".start")), ["x"])

	def test_junction_is_a_link_and_into_does_not_follow_one(self):
		J = load("joining")
		with mock.patch.object(os.path, "isjunction", side_effect=lambda p: os.path.basename(str(p)) == "j", create=True):
			with self.assertRaises(ValueError):
				J.P._target_file(Path(T), "j/x")
		if os.name != "nt":
			top, missing = folder({}), os.path.join(T, "made-through-link")
			os.symlink(missing, top + "/into")
			with self.assertRaises(ValueError):
				J.copy_folder(folder({"a": b"a"}), top + "/into")
			self.assertFalse(os.path.exists(missing))

	def test_partial_deletion_patch_is_refused(self):
		p = patch("part", {"a.txt": (b"first\nsecond\n", b"second\n")})
		data = read(p).replace(b"+++ b/a.txt", b"+++ /dev/null")
		write(p, data)
		target = folder({"a.txt": b"first\nsecond\n"})
		rc, out = run("merge-patches", target, p)
		self.assertEqual(rc, 1, out)
		self.assertEqual(read(target + "/a.txt"), b"first\nsecond\n")

	def test_into_reports_a_file_which_does_not_compile(self):
		p = patch("bad", {"y.py": (b"", b"if :\n")})
		new = os.path.join(T, "into-bad")
		rc, out = run("merge-patches", folder({"keep": b"k"}), p, "--into", new)
		self.assertEqual(rc, 1, out)
		self.assertIn("y.py", out)
		self.assertNotIn("checks passed", out)

	def test_into_failing_leaves_no_folder(self):
		J = load("joining")
		new = os.path.join(T, "into-half")
		from smk.base import flat
		walk = mock.Mock(_walk=lambda source, _skip, strict: [("a", os.path.join(source, "a"))])
		with mock.patch.dict(flat.MODS, {"copies": walk}), mock.patch.object(J.shutil, "copy2", side_effect=OSError("full")), mock.patch("smk.base.platform_compat.clone_file", return_value=False):
			with self.assertRaises(OSError):
				J.copy_folder(folder({"a": b"a"}), new)
		self.assertFalse(os.path.exists(new))

	def test_dry_run_keeps_expired_entries_and_removal_may_race(self):
		R = load("merge_memory")
		state = folder({})
		expired = os.path.join(R.folder("home", state), "0" * 64 + ".json")
		write(expired, b'{"used": 1}')
		R.solve("home", "x", [], [], b"\n", False, state)
		self.assertTrue(os.path.exists(expired))
		real = os.remove

		def twice(path):
			real(path)
			real(path)
		with mock.patch.object(R.os, "remove", side_effect=twice):
			self.assertEqual(R.entries("home", state), {})

	def test_memory_reads_and_writes_under_one_lock(self):
		R = load("merge_memory")
		state = folder({})
		with mock.patch.object(R, "_locked", wraps=R._locked) as lock:
			R.solve("home", "x", [], [], b"\n", True, state)
			lock.assert_called_once_with("home", state)

	def test_project_named_pending_keeps_the_pending_store(self):
		R = load("merge_memory")
		state = folder({})
		with mock.patch.object(R, "_state", return_value=state):
			R.pending_save(state, "home", {})
			R.entries("pending")
			self.assertTrue(os.path.exists(R.pending_path(state)))

	def test_a_working_copy_belongs_to_the_project_of_its_source(self):
		R = load("merge_memory")
		from smk.session import home
		with mock.patch.object(home, "PROJECTS", registry({"game": "/g"}, copies={"/copies/j": "game"}), create=True):
			self.assertEqual(R.project_of("/copies/j/repo"), "game")

	def test_project_switches_win_over_the_home(self):
		J = load("joining")
		nv = load("next_version")
		from smk.copies import copies
		rows = {"game": {"folder": "/g", "copies": {"next": False}}, "other": {"folder": "/o"}}
		fake = mock.Mock(CONFIG={"copies": {"merge_export": True}}, PROJECTS=registry({"game": "/g", "other": "/o"}, rows))
		from smk.session import home
		with mock.patch.object(copies, "M", fake, create=True), mock.patch.object(home, "PROJECTS", fake.PROJECTS, create=True), \
		     mock.patch.object(nv, "_copies", return_value=copies), mock.patch.dict(sys.modules["smk.base.flat"].MODS, {"copies": copies}):
			self.assertEqual((nv.enabled("game"), nv.enabled("other")), (False, True))
			self.assertEqual((J.export_enabled("/g"), J.export_enabled("/home")), (False, True))

	def test_interrupted_and_failed_joins_leave_the_tree(self):
		nv = load("next_version")
		base = folder({"a.txt": b"a\n", "b.txt": b"b\n"})
		top = folder({"tree/a.txt": b"half\n"})	# the first copy stopped: no state
		p = patch("two", {"a.txt": (b"a\n", b"A\n"), "b.txt": (b"b\n", b"B\n")})
		C = mock.MagicMock(MergeStop=type("Stop", (Exception,), {}))
		C.fast_copies.return_value = {"state": "on"}
		C.copies_dir.return_value = os.path.join(T, "no-copies")
		C._walk.side_effect = lambda source, _skip, strict=False: [(n, os.path.join(source, n)) for n in sorted(os.listdir(source)) if n != ".smk"]
		C._keep_both_style.return_value = ""
		from smk.base import flat
		from smk.session import home
		real, done = nv.P.PC.replace_atomic, []

		def second_fails(src, dst):
			if os.path.basename(str(dst)) == "b.txt":
				raise OSError("disk full")
			real(src, dst)
		with mock.patch.object(nv, "folder", return_value=top), mock.patch.object(nv, "_copies", return_value=C), \
		     mock.patch.object(nv, "source_of", return_value=base), mock.patch.object(nv, "warn", return_value=done), \
		     mock.patch.dict(flat.MODS, {"copies": C}), mock.patch.object(home, "STATE", folder({}), create=True), \
		     mock.patch.object(home, "PROJECTS", None, create=True):
			with mock.patch.object(nv.P.PC, "replace_atomic", side_effect=second_fails):
				out = nv.add("home", p, "two")
			self.assertIn("NOT joined", out[0])
			self.assertEqual((read(top + "/tree/a.txt"), read(top + "/tree/b.txt")), (b"a\n", b"b\n"))
			os.replace(top + "/tree", top + "/tree.old")	# stopped between the two renames of a swap
			self.assertIn("joined, 2", nv.add("home", p, "two")[0])
			self.assertEqual(read(top + "/tree/b.txt"), b"B\n")
			self.assertFalse(os.path.exists(top + "/tree.old"))
			insert = patch("insert", {"a.txt": (b"A\n", b"new\nA\n")}, start=False)
			save = nv._save

			def killed(project, state):
				if any(r["job"] == "insert" for r in state["rows"]):
					raise KeyboardInterrupt	# after the swap, before its row is recorded
				save(project, state)
			with mock.patch.object(nv, "_save", side_effect=killed), self.assertRaises(KeyboardInterrupt):
				nv.add("home", insert, "insert")
			self.assertIn("joined, 1", nv.add("home", insert, "insert")[0])
			self.assertEqual((read(top + "/tree/a.txt"), read(top + "/tree/b.txt")), (b"new\nA\n", b"B\n"))
			third = patch("third", {"b.txt": (b"B\n", b"C\n")})
			with mock.patch.object(nv, "open", side_effect=PermissionError("in use"), create=True), self.assertRaises(PermissionError):
				nv.add("home", third, "third")	# the state cannot be read: the tree stays
			self.assertEqual(read(top + "/tree/a.txt"), b"new\nA\n")
			for locked in (1, 9):	# the swap fails once, or the way back too
				left = [locked]

				def no_swap(src, dst):
					if os.path.basename(str(dst)) == "tree" and left[0]:
						left[0] -= 1
						raise PermissionError("in use")
					real(src, dst)
				with mock.patch.object(nv.P.PC, "replace_atomic", side_effect=no_swap):
					self.assertIn("NOT joined", nv.add("home", third, "third")[0])
				kept = top + ("/tree" if locked == 1 else "/tree.old")
				self.assertEqual((read(kept + "/a.txt"), read(kept + "/b.txt")), (b"new\nA\n", b"B\n"))
			self.assertIn("joined, 1", nv.add("home", third, "third")[0])
			self.assertEqual((read(top + "/tree/a.txt"), read(top + "/tree/b.txt")), (b"new\nA\n", b"C\n"))
			self.assertFalse(os.path.exists(top + "/tree.old"))

	@unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, "needs POSIX modes")
	def test_an_unreadable_folder_stops_a_copy(self):
		J = load("joining")
		from smk.base import flat
		from smk.copies import copies
		top = folder({"a.txt": b"a\n", "sub/b.txt": b"b\n"})
		new = os.path.join(T, "unreadable-copy")
		os.chmod(top + "/sub", 0)
		self.addCleanup(os.chmod, top + "/sub", 0o755)
		with mock.patch.object(copies, "_cfg", return_value={}), mock.patch.object(copies, "_status_folder", return_value=lambda: "none"), \
		     mock.patch.dict(flat.MODS, {"copies": copies}), self.assertRaisesRegex(copies.MergeStop, "cannot read the folder"):
			J.copy_folder(top, new)
		self.assertFalse(os.path.exists(new))

	def test_reset_is_for_the_master(self):
		nv = load("next_version")
		from smk.base import flat
		from smk.base.errors import KitError
		from smk.session import home
		ledger = mock.Mock()
		ledger.master_only_write.side_effect = KitError("BLOCKED (master lock)")
		with mock.patch.dict(flat.MODS, {"ledger": ledger}), mock.patch.object(nv, "reset") as reset, \
		     mock.patch.object(home, "asked_project", return_value=None, create=True):
			with self.assertRaises(KitError):
				nv.cli("next", ["reset"])
			reset.assert_not_called()

	@unittest.skipIf(os.name == "nt", "needs POSIX modes")
	def test_linux_clone_keeps_the_mode(self):
		load("joining")
		from smk.base import platform_compat as PC
		import fcntl
		top = folder({"run.sh": b"#!/bin/sh\n"})
		os.chmod(top + "/run.sh", 0o755)
		with mock.patch.object(PC, "PLATFORM", "linux"), \
		     mock.patch.object(fcntl, "ioctl", side_effect=lambda out, _op, src: os.write(out, os.read(src, 100))):
			self.assertTrue(PC.clone_file(top + "/run.sh", top + "/copy.sh"))
		self.assertEqual(os.stat(top + "/copy.sh").st_mode & 0o777, 0o755)

	def test_lost_lines_of_a_deletion_and_of_a_twice_added_line(self):
		gone = patch("gone", {"d.txt": (b"kept line\n", b"")})
		data = read(gone).replace(b"+++ b/d.txt", b"+++ /dev/null")
		write(gone, data)
		rc, out = run("merge-check", folder({"d.txt": b"kept line\n"}), gone)
		self.assertIn("- kept line", out)
		twice = patch("twice", {"a.txt": (LINES, edit(LINES, 4, b"added twice\n").replace(b"line 9\n", b"added twice\n"))})
		rc, out = run("merge-check", folder({"a.txt": edit(LINES, 4, b"added twice\n")}), twice)
		self.assertIn("+ added twice", out)

	def test_merge_copies_takes_no_memory(self):
		rc, out = run("merge-copies", "nojob", "--no-memory")
		self.assertNotIn("usage:", out)


class NextVersion(unittest.TestCase):
	def test_agent_done_joins_the_patch_of_job_patch_make(self):
		source = folder({"made.txt": LINES})
		write(PROJ + "/made.txt", LINES)
		run("next", "reset")
		work = os.path.join(T, "work", "made")
		rc, out = run("agent-add", "--from", "boss", "made", "work", "--status", os.path.join(PROJ, "made.md"), "--work-dir", work)
		self.assertEqual(rc, 0, out)
		rc, out = run("job-patch", "base", "made", source)
		self.assertEqual(rc, 0, out)
		write(work + "/tree/made.txt", edit(LINES, 5, b"five\n"))
		for name, text in (("first.patch", b"five\n"), ("second.patch", b"the second\n")):
			write(work + "/tree/made.txt", edit(LINES, 5, text))
			rc, out = run("job-patch", "make", "made", name)
			self.assertEqual(rc, 0, out)
		write(work + "/unchecked.patch", b"")
		rc, out = run("agent-done", "made")
		self.assertIn("next: made joined, 1 file(s)", out)
		tree = run("next", "show")[1].split("tree: ")[1].strip()
		self.assertEqual(read(tree + "/made.txt"), edit(LINES, 5, b"the second\n"))
		run("next", "reset")

	def handed(self, job, name=None):
		"""A job with a checked patch of one change in made.txt; return its work folder."""
		self.addCleanup(run, "next", "reset")
		source = folder({"made.txt": LINES})
		write(PROJ + "/made.txt", LINES)
		run("next", "reset")
		work = os.path.join(T, "work", job)
		rc, out = run("agent-add", "--from", "boss", job, "work", "--status", os.path.join(PROJ, job + ".md"), "--work-dir", work)
		self.assertEqual(rc, 0, out)
		rc, out = run("job-patch", "base", job, source)
		self.assertEqual(rc, 0, out)
		write(work + "/tree/made.txt", edit(LINES, 5, b"five\n"))
		rc, out = run("job-patch", "make", job, name or job + ".patch")
		self.assertEqual(rc, 0, out)
		return work

	def test_a_job_that_did_not_deliver_joins_nothing(self):
		for job, args, status in (("bad", ("--result", "bad"), None), ("part", ("--result", "partial"), None),
		                          ("failed", ("--force",), b"STATUS: FAILED no\n")):
			self.handed(job)
			if status:
				write(os.path.join(PROJ, job + ".md"), status)
			rc, out = run("agent-done", job, *args)
			self.assertEqual(rc, 0, out)
			self.assertIn("next: %s NOT joined" % job, out)
			self.assertNotIn("next: %s joined" % job, out)
			rc, out = run("agent-done", job, *(a for a in args if a == "--force"))	# again without a verdict: the first one stands
			self.assertNotIn("next: %s joined" % job, out)

	def test_only_the_checked_bytes_are_joined(self):
		work = self.handed("edited")
		write(work + "/edited.patch", read(work + "/edited.patch").replace(b"+five", b"+other"))
		rc, out = run("agent-done", "edited", "--force")
		self.assertIn("next: edited NOT joined", out)
		self.assertNotIn("next: edited joined", out)

	def test_a_patch_swapped_after_the_check_is_not_joined(self):
		work = self.handed("swapped")
		from smk.copies import job_patch
		from smk.upkeep import next_version
		path = work + "/swapped.patch"

		def swap(job, folder_):
			write(path, read(path).replace(b"+five", b"+other"))

		class Joined(Exception):
			"""The patch went on to the join."""

		sha = hashlib.sha256(read(path)).hexdigest()
		for problem, joins in ((lambda job, folder_: None, True), (swap, False)):
			with mock.patch.object(job_patch, "problem", problem), \
			     mock.patch.object(job_patch, "record", lambda job, folder_: {"patch": "swapped.patch", "sha": sha}), \
			     mock.patch.object(next_version, "enabled", lambda project: True), \
			     mock.patch.object(next_version, "_candidates", lambda *a: lambda rel: iter(())), \
			     mock.patch.object(next_version, "_locked", side_effect=Joined):
				if joins:
					self.assertRaises(Joined, next_version.at_agent_done, "swapped", "home", work)
				else:
					self.assertIn("NOT joined", "\n".join(next_version.at_agent_done("swapped", "home", work)))

	def test_a_patch_made_again_under_a_name_of_another_case_is_joined(self):
		work = self.handed("cased", "TWO.patch")
		rc, out = run("job-patch", "make", "cased", "two.patch")
		self.assertEqual(rc, 0, out)
		rc, out = run("agent-done", "cased")
		self.assertIn("next: cased joined, 1 file(s)", out)

	def test_agent_done_joins_and_leaves_out_a_conflict(self):
		write(PROJ + "/src/a.txt", LINES)
		run("next", "reset")
		for job, line, text in (("first", 5, b"five\n"), ("second", 5, b"other\n")):
			work = os.path.join(T, "work", job)
			write(work + "/base/src/a.txt", LINES)
			rc, out = run("agent-add", "--from", "boss", job, "work", "--status", os.path.join(PROJ, job + ".md"), "--work-dir", work)
			self.assertEqual(rc, 0, out)
			write(work + "/%s.patch" % job, read(patch(job, {"src/a.txt": (LINES, edit(LINES, line, text))}, start=False)))
			rc, out = run("agent-done", job)
			self.assertIn("next: %s %s" % (job, "joined, 1 file(s)" if job == "first" else "NOT joined (conflict: src/a.txt)"), out)
		out = run("next", "show")[1]
		self.assertIn("joined: 1", out)
		self.assertIn("conflict: 1", out)
		tree = out.split("tree: ")[1].strip()
		self.assertEqual(read(tree + "/src/a.txt"), edit(LINES, 5, b"five\n"))
		self.assertEqual(read(PROJ + "/src/a.txt"), LINES)
		rc, out = run("next", "reset")
		self.assertEqual((rc, read(tree + "/src/a.txt")), (0, LINES), out)

	def test_one_warning_per_pair(self):
		nv = load("next_version")
		state = {"source": T, "warned": []}
		copies = mock.Mock()
		copies.read_registry.return_value = {"running": {"source": T}, "idle": {"source": T}}
		copies.scan_changes.side_effect = lambda info: [{"path": "a.py" if info == "running" else "z.py"}]
		copies.copy_info.side_effect = lambda name: name
		entries = [{"kind": "agent", "agent": n} for n in ("running", "idle", "done-job")]
		with mock.patch.object(nv, "_copies", return_value=copies), mock.patch.object(nv, "_send") as send, \
		     mock.patch.object(nv, "_agents", return_value=entries):
			self.assertEqual(nv.warn("home", state, "done-job", "p.patch", ["a.py", "README.md"]), ["running"])
			self.assertEqual(nv.warn("home", state, "done-job", "p.patch", ["a.py"]), [])
		self.assertEqual(send.call_count, 1)

	def test_saved_results_keep_the_start_folder(self):
		load("joining")
		import job_results as jr
		work = folder({"x.patch": b"p", "x.start/src/a.txt": b"s", "y.start/a": b"no patch"})
		jr.M = mock.Mock()
		jr.M._submod.return_value._private_part.return_value = False
		jr.M._submod.return_value._BINARY_CONTROLS = re.compile("\x00")
		jr.M.PC.picture_path.side_effect = lambda p: open(p, "rb")
		names = [rel for rel, _data in jr._selected(Path(work), 1000, ())]
		self.assertEqual(names, ["x.patch", "x.start/src/a.txt"])


if __name__ == "__main__":
	unittest.main()
