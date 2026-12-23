"""The folder of each kind of file per project: defaults, the home's older settings, the "folders" setting and refused places."""
import contextlib
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path[0] = tkit.KIT
from smk import project  # noqa: E402
from smk.base.errors import UnknownProject  # noqa: E402
from smk.project import folders  # noqa: E402
from smk.project.record import Project  # noqa: E402
sys.path.pop(0)


class Folders(unittest.TestCase):
	"""Build Project records over temporary folders; no kit is installed in them."""

	def setUp(self):
		"""One home, two added projects, a state folder outside all of them."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		for name in ("local", "one", "two", "state"):
			(self.root / name).mkdir()
		patch = mock.patch.dict(os.environ)
		patch.start()
		self.addCleanup(patch.stop)
		for name in ("SESSION_MASTER_PROJECT_ID", "SESSION_MASTER_RAG_DIR"):
			os.environ.pop(name, None)

	def record(self, one=None, projects=True, **config):
		"""A Project record whose project `one` has the extra settings ONE."""
		if projects:
			config["projects"] = {"one": dict({"folder": "../one"}, **(one or {})), "two": {"folder": "../two"}}
		home = self.root / "local"
		return Project(str(home), str(home / "session-master-kit"), config, str(self.root / "state"))

	def rel(self, key, kind, record):
		"""The folder as a path relative to the temporary root."""
		return Path(folders.folder(key, kind, record)).relative_to(os.path.normcase(self.root)).as_posix()

	def test_defaults(self):
		"""Every kind has one place below the docs folder of an added project."""
		record = self.record()
		expected = {kind: "docs/" + kind for kind in ("decisions", "task-outcomes", "tasks", "designs", "guides", "reference",
		                                               "performance", "agent-status", "handovers", "memory")}
		expected["briefs"] = "docs/agent-status/briefs"
		self.assertEqual(set(folders.KINDS), set(expected))
		for kind, place in expected.items():
			self.assertEqual(self.rel("two", kind, record), "two/" + place)
		self.assertEqual(self.rel("one", "tasks", self.record({"docs": "documentation"})), "one/documentation/tasks")
		self.assertEqual([p.name for p in (self.root / "two").iterdir()], [], "a folder was created")

	def test_rules_template_names_the_folders(self):
		"""The folder layout rule of the rules template names exactly the folders the kit uses (KINDS, TOOL_KINDS)."""
		text = (Path(tkit.KIT) / "templates" / "hard-rules.md").read_text(encoding="utf-8")
		rule = text[text.index("FOLDER LAYOUT OF docs/ AND tools/"):]
		self.assertEqual(set(re.findall(r"`docs/([a-z-]+(?:/briefs)?)/", rule)), set(folders.KINDS.values()))
		self.assertLessEqual(set(folders.TOOL_KINDS.values()), set(re.findall(r"`tools/([a-z-]+)/", rule)))
		for root_file in ("index.md", "hard-rules.md", "handover.md", "tools.md"):
			self.assertIn("`%s`" % root_file, rule)

	def test_home(self):
		"""Without a "folders" setting the home keeps the places of its tooling settings, also with a single project."""
		for projects in (True, False):
			record = self.record(projects=projects)
			self.assertEqual([self.rel("home", kind, record) for kind in ("tasks", "agent-status", "briefs", "decisions")],
			                 ["local/docs", "local/docs/agent-status", "local/session-master-kit/briefs", "local/docs/decisions"])
			record = self.record(projects=projects, tooling={"status_dir": "notes/status", "briefs_dir": "tools/briefs",
			                                                 "tasks_file": "notes/open.md"})
			self.assertEqual([self.rel("home", kind, record) for kind in ("tasks", "agent-status", "briefs")],
			                 ["local/notes", "local/notes/status", "local/tools/briefs"])
			record = self.record(projects=projects, tooling={"status_dir": "notes/status"}, folders={"agent-status": "docs/s", "tasks": "docs/tasks"})
			self.assertEqual([self.rel("home", kind, record) for kind in ("tasks", "agent-status", "briefs")],
			                 ["local/docs/tasks", "local/docs/s", "local/session-master-kit/briefs"])
			self.assertEqual(self.rel("home", "agent-status", self.record(projects=projects, tooling={"status_dir": str(self.root / "state")})), "state")
			record = self.record(projects=projects, tooling={"tasks_file": "~/notes/open.md"})
			self.assertEqual(folders.folder("home", "tasks", record), os.path.normpath(os.path.expanduser("~/notes")))

	def test_setting(self):
		"""A project's setting replaces only its own named kinds."""
		record = self.record({"folders": {"tasks": "docs/smk"}}, folders={"designs": "docs/plans"})
		self.assertEqual([self.rel(key, kind, record) for key, kind in (("one", "tasks"), ("one", "designs"), ("two", "tasks"), ("home", "designs"))],
		                 ["one/docs/smk", "one/docs/designs", "two/docs/tasks", "local/docs/plans"])

	def test_tools(self):
		"""Scripts of a job lie below the tools folder of their project, or where its setting says."""
		record = self.record({"tools": "scripts"}, folders={"jobs": "work/jobs"})
		self.assertEqual([self.rel(key, "jobs", record) for key in ("home", "one", "two")], ["local/work/jobs", "one/scripts/jobs", "two/tools/jobs"])
		self.assertEqual(self.rel("home", "jobs", self.record(projects=False)), "local/tools/jobs")

	def test_existing(self):
		"""A file of an earlier version is used where it lies until the new place has one; with neither the new place counts."""
		record = self.record({"folders": {"tasks": "notes"}}, folders={"tasks": "docs/tasks"})
		for key, root, new in (("home", "local", "docs/tasks/x"), ("one", "one", "notes/x")):
			old, new = self.root / root / "docs" / "x", self.root / root / new
			for made, expected in ((None, new), (old, old), (new, new)):
				if made:
					made.parent.mkdir(parents=True, exist_ok=True)
					made.touch()
				self.assertEqual(Path(folders.existing(key, "tasks", "x", "docs/x", record)), expected, (key, made))
		self.assertEqual(self.root / "local/docs/tasks/master-improvement-ledger.jsonl", Path(folders.improvement_ledger(record)))
		(self.root / "local/docs/master-improvement-ledger.jsonl").touch()
		self.assertEqual(self.root / "local/docs/master-improvement-ledger.jsonl", Path(folders.improvement_ledger(record)))

	def test_current(self):
		"""Without a record the one of this process applies."""
		with mock.patch.object(project, "current", self.record()):
			self.assertEqual(Path(folders.folder("one", "memory")), self.root / "one/docs/memory")

	def test_refused(self):
		"""A place outside the project, the project folder itself, an unknown kind and a wrong type stop the start of the kit."""
		bad = ("../two/docs", "docs/../../two", "", " ", ".", "docs/..", "/tmp/x", "~/x", str(self.root / "one" / "docs"), "\\\\host\\x", None, 3, ["docs"])
		for place in bad:
			with self.subTest(place=place):
				for record in (self.record({"folders": {"tasks": place}}), self.record(folders={"tasks": place})):
					self.assertRaises(ValueError, getattr, record, "registry")
				self.assertRaises(ValueError, folders.folder, "home", "memory", self.record(projects=False, folders={"tasks": place}))
		for setting in ({"task": "docs/x"}, ["tasks"], "docs", False):
			self.assertRaises(ValueError, getattr, self.record({"folders": setting}), "registry")
			self.assertRaises(ValueError, getattr, self.record(folders=setting), "registry")
		self.assertRaises(ValueError, folders.folder, "one", "task", self.record())
		self.assertRaises(ValueError, folders.folder, "one", "tasks", self.record({"docs": "../two"}))
		self.assertRaises(UnknownProject, folders.folder, "three", "tasks", self.record())
		self.assertRaises(UnknownProject, folders.folder, "one", "tasks", self.record(projects=False))

	def test_usable(self):
		"""The home goes on without a wrong value of `folders` or `write_folders`; one warning names each, right values stay."""
		for config, left, named in (
				({"folders": {"tasks": "docs/t"}, "write_folders": ["src"], "x": 1}, {"folders": {"tasks": "docs/t"}, "write_folders": ["src"], "x": 1}, ()),
				({}, {}, ()),
				({"folders": {"taks": "docs/x", "tasks": "../x", "designs": "docs/d"}, "x": 1}, {"folders": {"designs": "docs/d"}, "x": 1}, ("taks", "folders.tasks")),
				({"folders": ["docs"], "write_folders": "src"}, {"folders": {}, "write_folders": None}, ("for folders", "write_folders")),
				({"write_folders": [1]}, {"write_folders": None}, ("write_folders",))):
			with contextlib.redirect_stderr(io.StringIO()) as err:
				self.assertEqual(folders.usable(str(self.root / "local"), config), left)
			self.assertEqual(len(err.getvalue().splitlines()), bool(named), config)
			for name in named:
				self.assertIn(name, err.getvalue())

	def test_link(self):
		"""A link in the project that leads into another project is refused, one that stays inside is followed."""
		try:
			os.symlink(self.root / "two", self.root / "one" / "docs", target_is_directory=True)
			os.symlink(self.root / "one", self.root / "one" / "self", target_is_directory=True)
		except OSError:
			self.skipTest("no symbolic links here")
		record = self.record()
		self.assertRaises(ValueError, folders.folder, "one", "tasks", record)
		self.assertEqual(self.rel("one", "tasks", self.record({"docs": "self/notes"})), "one/self/notes/tasks")
		self.assertRaises(ValueError, getattr, self.record({"folders": {"tasks": "docs/x"}}), "registry")


if __name__ == "__main__":
	unittest.main()
