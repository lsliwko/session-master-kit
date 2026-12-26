#!/usr/bin/env python3
"""Starter files of docs/ and tools/: what the install and `master.py scaffold` create, what they keep and what claim names."""
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

FILES = ("docs/hard-rules.md", "docs/handover.md", "docs/index.md", "docs/tools.md", "docs/guides/README.md", "docs/reference/README.md",
         "docs/tasks/.gitkeep", "docs/agent-status/.gitkeep", "tools/README.md", "tools/jobs/README.md")


def tree(folder):
	"""{relative path: bytes, or the target of a link} of docs/ and tools/ of FOLDER."""
	out = {}
	for top in ("docs", "tools"):
		for path in sorted(Path(folder, top).rglob("*")):
			name = path.relative_to(folder).as_posix()
			if path.is_symlink():
				out[name] = "link " + os.readlink(path)
			elif path.is_file():
				out[name] = path.read_bytes()
	return out


class InstalledProject(unittest.TestCase):
	"""A temporary project, installed from this checkout."""

	def setUp(self):
		"""An empty project."""
		self.p = tkit.temp_project()
		self.proj = Path(self.p.proj)

	def install(self, *args):
		"""Install this kit into the project -> output."""
		rc, out, err = self.p.run("master", "install", self.p.proj, "--no-self-test", *args)
		self.assertEqual(rc, 0, out + err)
		return out + err

	def master(self, *args):
		"""Run the installed master.py -> (exit code, output)."""
		rc, out, err = self.p.run(str(self.proj / "session-master-kit/master.py"), *args)
		return rc, out + err

	def write(self, name, text):
		"""Write TEXT to NAME in the project."""
		path = self.proj / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(text.encode())
		return path

	def configure(self, settings):
		"""Write the configuration file of the project."""
		self.write("session-master-kit/session-master-config.json", json.dumps(settings))


class Scaffold(InstalledProject):
	"""What is created and what stays."""

	def test_empty_project_and_second_run(self):
		"""An empty project gets every file, with LF line ends; a second install changes nothing; index links resolve."""
		out = self.install()
		self.assertEqual(sorted(tree(self.proj)), sorted(FILES), out)
		first = tree(self.proj)
		self.assertFalse(any(b"\r" in data for data in first.values()))
		index = first["docs/index.md"].decode()
		for link in ("hard-rules.md", "handover.md", "tools.md", "guides/README.md", "reference/README.md"):
			self.assertIn("](%s)" % link, index)
			self.assertTrue((self.proj / "docs" / link).is_file(), link)
		self.assertIn("`tasks/`", index)
		# the starter files do not make the project count as used: the lists went below docs/tasks/
		self.assertIn("docs/tasks/open-tasks.md", (self.proj / "session-master-kit/session-master-config.json").read_text())
		self.assertNotIn("created docs", self.install())
		self.assertEqual(tree(self.proj), first)
		self.assertEqual(self.master("scaffold")[0], 0)
		self.assertEqual(tree(self.proj), first)

	def test_dry_run_writes_nothing(self):
		"""The preview of a first install names the files and makes none."""
		out = self.install("--dry-run")
		for name in FILES:
			self.assertIn("would create " + name, out)
		self.assertFalse((self.proj / "docs").exists() or (self.proj / "tools").exists(), out)

	def test_own_files_and_links_stay(self):
		"""An own file, a folder at a file's place and a broken link are kept byte for byte; the older list places get no new file."""
		self.write("docs/hard-rules.md", "own rules\r\n")
		self.write("docs/open-tasks.md", "# own tasks\n")
		self.write("docs/reference", "a file where a folder belongs\n")
		(self.proj / "docs/handover.md").mkdir(parents=True)
		if os.name != "nt":
			(self.proj / "docs/tools.md").symlink_to("gone")
		before = tree(self.proj)
		self.install()
		after = tree(self.proj)
		self.assertEqual({k: after[k] for k in before}, before)
		self.assertTrue((self.proj / "docs/handover.md").is_dir())
		self.assertNotIn("docs/.gitkeep", after)
		self.assertNotIn("docs/tasks/.gitkeep", after)
		self.assertNotIn("`tasks/`", after["docs/index.md"].decode())
		self.assertNotIn("reference/README.md", after["docs/index.md"].decode(), "a link to a file that was not made")

	@unittest.skipIf(os.name == "nt", "a symbolic link needs a permission on Windows")
	def test_outside_is_refused(self):
		"""A docs folder that is a link out of the project gets nothing, the rest is made and the install succeeds."""
		outside = Path(self.p.tmp) / "outside"
		outside.mkdir()
		(self.proj / "docs").symlink_to(outside)
		out = self.install()
		self.assertIn("refused docs/index.md", out)
		self.assertEqual(list(outside.iterdir()), [])
		self.assertTrue((self.proj / "tools/README.md").is_file())

	def test_renamed_places(self):
		"""The settings name the places; the texts use the real names."""
		self.configure({"hard_rules_file": "notes/rules.md", "precompact_guard": {"handover": "notes/state.md"},
		                "folders": {"guides": "manuals", "jobs": "scripts/one"}})
		self.install()
		for name in ("notes/rules.md", "notes/state.md", "manuals/README.md", "scripts/one/README.md"):
			self.assertTrue((self.proj / name).is_file(), name)
		self.assertFalse((self.proj / "docs/hard-rules.md").exists())
		self.assertFalse((self.proj / "docs/guides").exists())
		index = (self.proj / "docs/index.md").read_text()
		self.assertIn("(../notes/rules.md)", index)
		self.assertIn("(../manuals/README.md)", index)
		self.assertIn("`notes/rules.md`", (self.proj / "notes/state.md").read_text())

	def test_added_project_and_missing_lines(self):
		"""claim names what a registered project misses and writes nothing; scaffold --project adds it, after a dry run."""
		other = Path(self.p.tmp) / "other"
		other.mkdir()
		self.install()
		self.configure({"projects": {"other": {"folder": "../other", "docs": "documentation"}}})
		rc, out = self.master("claim", "fixture")
		self.assertEqual(rc, 0, out)
		self.assertIn("MISSING documentation/, tools/ in project other", out)
		self.assertNotIn("in project home", out)
		self.assertEqual(list(other.iterdir()), [])
		rc, out = self.master("scaffold", "--project", "other", "--dry-run")
		self.assertEqual(rc, 0, out)
		self.assertIn("would create documentation/index.md", out)
		self.assertEqual(list(other.iterdir()), [])
		rc, out = self.master("scaffold", "--project", "other")
		self.assertEqual(rc, 0, out)
		self.assertTrue((other / "documentation/hard-rules.md").is_file(), out)
		self.assertTrue((other / "tools/jobs/README.md").is_file())
		self.assertIn("projects.other.hard_rules", out)
		self.assertNotIn("MISSING", self.master("claim", "fixture")[1])
		(self.proj / "docs/hard-rules.md").unlink()
		self.assertIn("MISSING docs/hard-rules.md in project home", self.master("claim", "fixture")[1])
		self.assertFalse((self.proj / "docs/hard-rules.md").exists())


class Faults(InstalledProject):
	"""Writes that fail, links that leave the project and registered projects."""

	def setUp(self):
		"""An installed project that holds the master lock."""
		super().setUp()
		self.install()

	def test_cut_file_is_removed(self):
		"""A starter file that could not be written whole is not left behind, and the next run creates it."""
		import resource
		import subprocess
		(self.proj / "docs/hard-rules.md").unlink()
		subprocess.run([sys.executable, str(self.proj / "session-master-kit/master.py"), "scaffold"], cwd=self.p.proj, env=self.p.env,
		               capture_output=True, preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (100, 100)))
		self.assertFalse((self.proj / "docs/hard-rules.md").exists())
		rc, out = self.master("scaffold")
		self.assertIn("created docs/hard-rules.md", out)

	def test_broken_link_inside_is_kept(self):
		"""A link to a file of the project that does not exist stays and is no failure."""
		(self.proj / "docs/tools.md").unlink()
		os.symlink("elsewhere.md", self.proj / "docs/tools.md")
		rc, out = self.master("scaffold")
		self.assertEqual(rc, 0, out)
		self.assertIn("kept docs/elsewhere.md", out.replace("docs/tools.md", "docs/elsewhere.md"))
		self.assertTrue((self.proj / "docs/tools.md").is_symlink())

	def test_docs_folder_outside_is_not_sent_to_scaffold(self):
		"""The MISSING line gives the reason instead of a command that would refuse."""
		import shutil
		outside = Path(self.p.tmp) / "outside"
		outside.mkdir()
		shutil.rmtree(self.proj / "docs")
		os.symlink(outside, self.proj / "docs")
		out = self.master("claim", "fixture")[1]
		line = next(x for x in out.splitlines() if "MISSING docs/hard-rules.md" in x)
		self.assertIn("leaves the project", line)
		for one in (x for x in out.splitlines() if "MISSING" in x and "docs/" in x):	# no second line sends the same place to scaffold
			self.assertNotIn("master.py scaffold", one)

	def test_rules_file_of_a_registered_project_is_reported(self):
		"""projects.KEY.hard_rules naming an absent file is a MISSING line."""
		other = Path(self.p.tmp) / "other"
		(other / "docs").mkdir(parents=True)
		(other / "tools").mkdir()
		self.configure({"projects": {"other": {"folder": str(other), "hard_rules": "docs/own-rules.md"}}})
		self.assertIn("MISSING docs/own-rules.md in project other", self.master("claim", "fixture")[1])


class PauseSeveral(InstalledProject):
	"""t-pause and t-resume take several numbers."""

	def test_numbers(self):
		"""Every named task is paused with the reason; an unknown number is named and does not stop the others."""
		self.install()
		self.assertEqual(self.master("claim", "fixture")[0], 0)
		for title in ("one", "two", "three"):
			rc, out = self.master("t-add", "--title", title, "text")
			self.assertEqual(rc, 0, out)
		rc, out = self.master("t-pause", "T1,2", "T99", "T3", "later on")
		self.assertNotEqual(rc, 0, out)
		for n in (1, 2, 3):
			self.assertIn("T%d paused: later on" % n, out)
		self.assertIn("failed for T99", out)
		rc, out = self.master("t-resume", "1", "2,3")
		self.assertEqual(rc, 0, out)
		for n in (1, 2, 3):
			self.assertIn("T%d resumed" % n, out)
		for words in (("1", "2", "days"), ("1", "2", "weeks", "at", "least"), ("1", ",2")):
			rc, out = self.master("t-pause", *words)
			self.assertNotEqual(rc, 0, out)
			self.assertIn("Nothing was paused", out)
			self.assertNotIn("T1 paused", out)
		rc, out = self.master("t-pause", "1,", "2", "days")
		self.assertEqual(rc, 0, out)
		self.assertIn("T2 paused: days", out)


if __name__ == "__main__":
	unittest.main()
