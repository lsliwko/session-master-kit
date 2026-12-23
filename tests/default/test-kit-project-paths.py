"""Which registered folder a path lies in when the path is spelled differently: letter case on a case-insensitive disk, links, a second
name of the same folder; on a case-sensitive disk another spelling is another folder. A link that is changed later."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
sys.path.insert(0, tkit.kit_dir())
from smk.project import registry  # noqa: E402
sys.path.pop(0)


class Holder(unittest.TestCase):
	"""registry.holder and Registry.on_disk."""

	def setUp(self):
		"""Two folders, one with a file."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(registry.canonical(tmp.name))
		(self.root / "Code" / "src").mkdir(parents=True)
		(self.root / "code two").mkdir()
		(self.root / "Code" / "src" / "a.py").write_text("")
		self.folders = {"one": str(self.root / "Code"), "two": str(self.root / "code two"), "gone": str(self.root / "gone")}
		self.any_case = (self.root / "CODE").exists()

	def test_usual_spelling(self):
		"""A path in a folder, the folder itself, one outside, and one that only starts with the same letters; the text alone is enough."""
		with mock.patch.object(registry, "_disk_place", side_effect=lambda path: (path, (object(),), [])):
			for path, key in (("Code/src/a.py", "one"), ("Code", "one"), ("Code/new/x.py", "one"), ("code two/x", "two"), ("gone/x", "gone")):
				self.assertEqual(registry.holder(self.root / path, self.folders), key, path)
		for path in ("Code2/x.py", "other", ".", "/"):
			self.assertIsNone(registry.holder(self.root / path, self.folders), path)
		self.assertIsNone(registry.holder(self.root / "Code", {}))
		self.assertIsNone(registry.holder(self.root / "Code", {"gone": self.folders["gone"]}))

	def test_other_letter_case(self):
		"""The same folder on a case-insensitive disk, another one on a case-sensitive disk; also for a file that does not exist yet."""
		for path, key in (("CODE/src/a.py", "one"), ("code/SRC/new/x.py", "one"), ("CODE", "one"), ("Code TWO/x.py", "two")):
			self.assertEqual(registry.holder(self.root / path, self.folders), key if self.any_case else None, path)

	def test_two_folders_that_differ_in_letter_case(self):
		"""On a case-sensitive disk each of them is a folder of its own."""
		if self.any_case:
			self.skipTest("case-insensitive disk")
		(self.root / "code").mkdir()
		self.assertIsNone(registry.holder(self.root / "code" / "x.py", self.folders))
		self.assertEqual(registry.holder(self.root / "code" / "x.py", dict(self.folders, small=str(self.root / "code"))), "small")

	def test_second_name_of_a_folder(self):
		"""A folder reached under another path without a link (letter case, second mount point) is recognised by its number on the disk."""
		within = os.path.join(self.folders["two"], "mount")	# another project's folder mounted there: the nearest folder counts
		ids = {self.folders["one"]: (1, 5), "/mount/code": (1, 5), "/mount/other": (2, 5), within: (1, 5)}
		with mock.patch.object(registry, "_disk_place", side_effect=lambda path: (path, ids.get(path, (path,)), [])), \
		     mock.patch.object(registry, "canonical", side_effect=str):
			self.assertEqual(registry.holder("/mount/code/src/new.py", self.folders), "one")
			self.assertEqual(registry.holder("/mount/code", self.folders), "one")
			self.assertEqual(registry.holder(os.path.join(within, "new.py"), self.folders), "one")
			self.assertEqual(registry.holder(os.path.join(self.folders["two"], "new.py"), self.folders), "two")
			self.assertIsNone(registry.holder("/mount/other/new.py", self.folders))
			self.assertIsNone(registry.holder("/mount", self.folders))

	def test_folder_that_does_not_exist_yet(self):
		"""It is recognised by its nearest existing parent and the names below, each whole; letter case as the system compares paths."""
		numbers = {"/a": 5, "/mount": 5, "/": 1}

		def stat(path):
			"""os.stat with these folders only."""
			if path not in numbers:
				raise FileNotFoundError(path)
			return self.info(1, numbers[path])

		with mock.patch.object(registry.os, "stat", side_effect=stat), mock.patch.object(registry, "canonical", side_effect=str):
			for path, key in (("/mount/new", "one"), ("/mount/new/sub/x.py", "one"), ("/mount/x/new", None), ("/mount/new2", None), ("/new", None),
			                  ("/mount/NEW/x.py", "one" if registry.PC.path_key("A") == "a" else None)):
				self.assertEqual(registry.holder(path, {"one": "/a/new"}), key, path)
			self.assertIsNone(registry.holder("/mount/new", {"one": "/a/new/deeper"}))
			for order in (("/a/new", "/a/new/deeper"), ("/a/new/deeper", "/a/new")):	# the nearest one counts
				for path, folder in (("/mount/new/deeper/x.py", "/a/new/deeper"), ("/mount/new/x.py", "/a/new")):
					self.assertEqual(registry.holder(path, {folder: folder for folder in order}), folder, path)
			for folder in ("/new", "/no/part/of/it/exists"):
				self.assertEqual(registry.holder(folder + "/x.py", {"one": folder}), "one")

	def test_link(self):
		"""A link counts as its target, however the target or the link is spelled."""
		target = self.root / ("CODE" if self.any_case else "Code") / "src"
		try:
			(self.root / "link").symlink_to(target, target_is_directory=True)
		except OSError:
			self.skipTest("no links")
		for name in ("link", *(("LINK",) if self.any_case else ())):
			self.assertEqual(registry.holder(self.root / name / "new.py", self.folders), "one", name)

	def info(self, disk, number):
		"""The answer of os.stat for a folder with this file number."""
		return os.stat_result((0o40755, number, disk, 1, 0, 0, 0, 0, 0, 0))

	def test_no_file_numbers(self):
		"""On a file system without file numbers two folders are not taken for the same one; equal numbers count on the same disk only."""
		for top in (0, 2):
			numbers = {"/net/one": (7, 0), "/net/two": (7, 0), "/net": (7, 0), "/": (1, top), "/disk": (7, 5), "/other": (8, 5)}
			with mock.patch.object(registry.os, "stat", side_effect=lambda path: self.info(*numbers[path])):
				places = [registry._place(*registry._disk_place(path)) for path in numbers]
			self.assertEqual(len(set(places)), len(numbers), places)
			self.assertEqual(places[0], ((1, 2) if top else ("/",)) + ("net", "one"))
		self.assertNotEqual(registry._disk_place(self.folders["one"]), registry._disk_place(self.folders["two"]))

	def test_long_words(self):
		"""A word of a command can have thousands of slashes. The disk is read once for each name, and a word that no system call takes as a
		path is cut, not skipped."""
		folders, stat, seen = registry.Places(self.folders), os.stat, []

		def counted(path):
			"""os.stat with a limit on the number of calls."""
			seen.append(path)
			self.assertLess(len(seen), 11000)
			return stat(path)

		with mock.patch.object(registry.os, "stat", side_effect=counted):
			self.assertEqual(folders.holder(str(self.root / "Code") + "/a" * 5000), "one")
			self.assertIsNone(folders.holder(str(self.root / "none") + "/a" * 5000))
		self.assertGreater(len(seen), 10000)
		self.assertEqual(len(seen), len(set(seen)))
		for word, key in (("Code" + "/a" * 100000, "one"), ("Code" + "/." * 100000 + "/x.py", "one"), ("none" + "/a/.." * 50000 + "/../code two/x", "two"),
		                  ("none" + "/a" * 100000, None)):
			path = os.path.join(self.root, word)
			self.assertEqual(folders.holder(path), key, word[:20])
			self.assertLessEqual(len(registry.canonical(path)), 32767)
		try:
			(self.root / "link").symlink_to(self.root / "Code" / "src", target_is_directory=True)
		except OSError:
			self.skipTest("no links")
		self.assertEqual(registry.real(os.path.join(self.root, "link" + "/." * 10000, "..", "x.py")), str(self.root / "Code" / "x.py"))	# not cut: links count

	def test_folder_below_the_home_folder(self):
		"""`~` in the configured folder of a project is the home folder of the user."""
		(self.root / "home").mkdir()
		with mock.patch.dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root)):
			rows = registry.Registry(str(self.root / "home"), str(self.root / "state"), {"projects": {"two": {"folder": "~/code two"}}}).rows
		self.assertEqual(rows["two"]["folder"], self.folders["two"])

	def test_changed_link_of_the_home_folder(self):
		"""moved() looks at the home folder too, by the path that the kit uses."""
		link = self.root / "home"
		try:
			link.symlink_to(self.root / "Code", target_is_directory=True)
		except OSError:
			self.skipTest("no links")
		known = registry.Registry(str(link), str(self.root / "state"), {"projects": {"two": {"folder": self.folders["two"]}}}).configured
		self.assertFalse(registry.moved(known))
		link.unlink()
		(self.root / "other").mkdir()
		link.symlink_to(self.root / "other", target_is_directory=True)
		self.assertTrue(registry.moved(known))

	def test_changed_link(self):
		"""A registry notes where each configured folder led to; moved() tells when a link leads elsewhere, or nowhere, since then."""
		link = self.root / "current"
		try:
			link.symlink_to(self.root / "Code", target_is_directory=True)
		except OSError:
			self.skipTest("no links")
		home = self.root / "home"
		home.mkdir()
		known = registry.Registry(str(home), str(self.root / "state"), {"projects": {
			"linked": {"folder": "../current"}, "two": {"folder": self.folders["two"]}}}).configured
		self.assertEqual(sorted(known.values()), sorted((str(home), self.folders["one"], self.folders["two"])))
		self.assertFalse(registry.moved(known))
		self.assertFalse(registry.moved({}))
		link.unlink()
		self.assertTrue(registry.moved(known))
		link.symlink_to(self.root / "code two", target_is_directory=True)
		self.assertTrue(registry.moved(known))


if __name__ == "__main__":
	unittest.main()
