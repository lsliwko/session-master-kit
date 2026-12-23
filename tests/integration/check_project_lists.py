"""The task and question lists of every project: the slower cases of tests/default/test-kit-project-lists.py."""
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import unittest

_path = Path(__file__).resolve().parent.parent / "default" / "test-kit-project-lists.py"
_spec = importlib.util.spec_from_file_location("project_lists_fixture", _path)
FIXTURE = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(FIXTURE)
tkit = FIXTURE.tkit


class Slow(FIXTURE.Fixture):
	"""Settings, links and search."""

	def test_project_no_longer_registered(self):
		"""Entries of a project that is not registered any more stand in the home's list: none is lost."""
		self.configure(projects={"one": {"folder": "../one"}})
		self.run_kit("t-add", "--title", "next", "text")
		self.run_kit("t-status", "2", "doing: x")
		self.assertEqual(self.ids("home", "tasks"), ["T2", "T3", "T4"])

	def test_author_question(self):
		"""A question the author asked stands in the "From author" part of its project's list only."""
		self.script("ask.py", FIXTURE.LOAD + "M.flat.submod('ledger').api.chat_write('ask', None, 'why so?', 'two', None)\n")
		self.assertIn("why so?", (self.folder("two") / "open-questions.md").read_text().split("## From author")[1])
		for key in ("home", "one"):
			self.assertNotIn("why so?", (self.folder(key) / "open-questions.md").read_text())

	def test_unchanged_list_is_not_rewritten(self):
		"""A write for one project does not touch the list file of another."""
		path = self.folder("two") / "open-tasks.md"
		os.utime(path, ns=(10 ** 18, 10 ** 18))
		out = self.run_kit("t-status", "1", "doing: x")
		self.assertNotIn("hand", out)
		self.assertEqual(path.stat().st_mtime_ns, 10 ** 18)
		self.assertIn("doing: x", (self.folder("one") / "open-tasks.md").read_text())

	@unittest.skipIf(os.name == "nt", "needs symbolic links")
	def test_link_out_of_the_project(self):
		"""A list that is a link out of its project is not followed."""
		outside = self.root / "outside.md"
		outside.write_text("keep")
		(self.folder("one") / "open-tasks.md").unlink()
		(self.folder("one") / "open-tasks.md").symlink_to(outside)
		out = self.run_kit("t-add", "--title", "t", "text")
		self.assertIn("Project lists: one: not written", out)
		self.run_kit("t-status", "1", "doing: x")
		self.run_kit("q-add", "--project", "one", "--title", "q", "text")
		self.assertEqual((outside.read_text(), self.ids("one", "questions")), ("keep", ["Q1", "Q4"]))	# the other list is written

	@unittest.skipIf(os.name == "nt", "needs symbolic links")
	def test_bad_place_hides_nothing(self):
		"""A list or a history folder that is a link out of its project takes neither the protection from the other files of that project
		nor puts them into a search."""
		self.configure(code_search={"include_patterns": [r"\.jsonl$"], "exclude_patterns": []}, doc_search={"globs": ["**/*.md", "**/*.jsonl"]})
		one, outside = self.folder("one"), self.root / "outside"
		outside.mkdir()
		self.addCleanup(shutil.rmtree, outside)
		(outside / "history-0001.jsonl").write_text("{}\n")
		for name in ("open-tasks.md", "history"):
			self.start()
			(one / name).rename(self.one / "away")
			(one / name).symlink_to(outside / "tasks.md" if name.endswith(".md") else outside)
			names = ("open-tasks.md", "open-questions.md", "history/history-0001.jsonl")
			found = self.blocked(*(one / n for n in names), *(f"echo x >> {one / n}" for n in names), f"rm {one}/open-*.md", f"rm {one}/history/*.jsonl")
			self.assertEqual([call for call, hit in found.items() if not hit], [], name)
			self.assertEqual(list(self.blocked(self.folder("two") / "open-tasks.md", project="two").values()), [True])
			for script in ("doc-search.py", "code-search.py"):
				self.run_kit("--project", "one", "index", script=script)
				found = self.run_kit("--project", "one", "q", "question of one", script=script, code=None)
				self.assertNotRegex(found, r"tasks/open-questions\.md|tasks/history/history-0001", script)

	@unittest.skipIf(os.name == "nt", "needs symbolic links")
	def test_link_without_its_target(self):
		"""A link at a list place whose target is missing is the project's own: it stays and is named."""
		path = self.folder("one") / "open-tasks.md"
		path.unlink()
		path.symlink_to("../my-notes.md")
		out = self.run_kit("t-add", "--project", "one", "--title", "t", "text")
		self.assertEqual((path.is_symlink(), out.count(str(path))), (True, 1), out)
		self.assertFalse((self.one / "docs/my-notes.md").exists())

	def test_home_place_with_a_file(self):
		"""Where the "folders" setting of the home moves its lists: a file that is not the kit's stays, named once, also before the first
		entry. A list of the kit that was not written by this home is replaced after a copy in the state folder."""
		former = (self.home / "docs/open-tasks.md").read_text().replace("### T3 |", "### T90 |")
		self.start("claimed")
		self.configure(folders={"tasks": "docs/plan"})
		own = "# My plan\n\n## Open\n\n- buy the parts\n"
		tasks, questions = (self.home / "docs/plan" / ("open-%s.md" % name) for name in ("tasks", "questions"))
		tasks.parent.mkdir()
		tasks.write_text(own)
		questions.write_text(own)
		for command, path in (("t-add", tasks), ("q-add", questions)):
			out = self.run_kit(command, "--project", "one", "--title", "x", "text")
			self.assertEqual((out.count("WARNING"), out.count(str(path)), path.read_text()), (1, 1, own), out)
		self.assertEqual((self.ids("one", "tasks"), self.ids("one", "questions")), (["T1"], ["Q1"]))
		self.assertIn("PROJECT LISTS: not complete", self.run_kit("ledger-copies", code=1))
		self.assertFalse((self.root / "state/hand-edits").exists())
		tasks.write_text(former)
		self.assertIn("was there before", self.run_kit("t-add", "--title", "y", "text"))
		self.assertIn("### T2 ", tasks.read_text())
		self.assertEqual((self.root / "state/hand-edits/home-open-tasks.md.hand-edit.bak").read_text(), former)
		tasks.write_text(own)	# in place of a list the kit wrote
		out = self.run_kit("t-list")
		self.assertIn("is not a list of the kit", out)
		self.assertNotIn("edited by hand", out)
		self.start("claimed")
		tasks.parent.mkdir()
		tasks.write_text(former)
		self.assertIn("Missing project ledger", self.run_kit("t-add", "--title", "y", "text", code=None))
		self.assertEqual(tasks.read_text(), former)

	def test_home_lists_without_a_ledger(self):
		"""Lists of the kit at the usual place that no ledger holds yet stop every write also when "folders" moves the lists. `ledger-import`
		reads them there, keeps them in the state folder and names them as former lists; a file of the project's own at the new place stays."""
		former, own = (self.home / "docs/open-tasks.md").read_text(), "# My plan\n"
		self.start("claimed")
		self.configure(folders={"tasks": "docs/plan"})
		plan = self.home / "docs/plan"
		plan.mkdir()
		(plan / "open-questions.md").write_text(own)
		(self.home / "docs/open-tasks.md").write_text(former)
		self.assertIn("Missing project ledger", self.run_kit("t-add", "--title", "n", "text", code=None))
		out = self.run_kit("ledger-import")
		self.assertIn(str(self.home / "docs/open-tasks.md") + " is a former list", out)
		self.assertIn("### T3 ", (plan / "open-tasks.md").read_text())
		self.assertEqual((plan / "open-questions.md").read_text(), own)
		self.assertEqual((self.root / "state/hand-edits/home-open-tasks.md.hand-edit.bak").read_text(), former)
		self.assertEqual(list((self.home / "docs").rglob("*.bak")), [])

	def test_home_place_that_cannot_be_read(self):
		"""A folder, or a file that cannot be read, where "folders" moves a list of the home gets one warning; reads and writes go on."""
		self.configure(folders={"tasks": "docs/plan"})
		path = self.home / "docs/plan/open-tasks.md"
		path.mkdir(parents=True)
		for command in (("t-add", "--title", "n", "text"), ("t-list",), ("status-all",), ("ledger-copies",)):
			out = self.run_kit(*command, code=int(command[0] == "ledger-copies"))
			self.assertEqual(out.count(str(path)), 1, out)
		path.rmdir()
		path.write_text("own")
		out = self.script("unreadable.py", FIXTURE.LOAD + """L = M.flat.submod('ledger')
from smk.ledger import store
read = store._open_read
def refuse(path, *a, **kw):
	if str(path) == sys.argv[2]:
		raise PermissionError('no access')
	return read(path, *a, **kw)
store._open_read = refuse
L.t_load()
L.t_add('n', 't')
""", str(path))
		self.assertEqual((out.count(str(path)), path.read_text()), (1, "own"), out)
		self.assertIn("T5", self.run_kit("t-list"))

	def test_one_name_for_both_home_lists(self):
		"""Two lists with one file name in two folders keep two files when "folders" puts them into one."""
		self.configure(folders={"tasks": "docs/plan"}, tooling={"project_history": True, "ledger_file": "docs/ledger.jsonl", "tasks_file": "a/list.md", "questions_file": "b/List.md"})
		self.run_kit("q-add", "--title", "q", "--blocks", "3", "text")
		self.assertIn("### T3 ", (self.home / "docs/plan/open-tasks.md").read_text())
		self.assertIn("### Q4 ", (self.home / "docs/plan/open-questions.md").read_text())

	def test_former_lists(self):
		"""Lists that a change of the settings leaves behind stay and are named once, by the next write or by `ledger-copies`."""
		def named(out):
			"""The former lists in the output OUT."""
			return re.findall(r"Project lists: (\S+) is a former list", out)
		def both(key):
			"""The two lists of KEY."""
			return [str(self.folder(key) / name) for name in ("open-questions.md", "open-tasks.md")]
		self.configure(folders={"tasks": "docs/plan"})
		self.assertEqual(sorted(named(self.run_kit("t-status", "1", "doing: x"))), both("home"))
		self.assertEqual(named(self.run_kit("t-status", "1", "doing: y")), [])
		self.configure(projects={"one": {"folder": "../one", "folders": {"tasks": "plan"}}, "two": self.config["projects"]["two"]})
		self.start()
		self.assertEqual(sorted(named(self.run_kit("ledger-copies"))), both("one"))
		self.assertTrue(all(Path(path).is_file() for path in both("one")))
		self.start()
		self.configure(history=False)
		self.assertEqual(sorted(named(self.run_kit("t-status", "1", "doing: x"))), sorted(both("one") + both("two")))
		self.run_kit("t-status", "1", "doing: y", env={"MASTER_TASKS_FILE": str(self.root / "other.md")})
		self.configure()
		self.assertEqual(named(self.run_kit("t-status", "1", "doing: z")), [])	# a file that a variable named is none
		other = self.root / "docs/open-tasks.md"	# nor is a list of the home from which this one was copied
		other.parent.mkdir()
		shutil.copy(self.folder("home") / "open-tasks.md", other)
		hashes = Path(tkit.side(self.home / "docs/ledger.jsonl", ".views.json", self.env))
		hashes.write_text(json.dumps({**json.loads(hashes.read_text()), str(other): "0"}))
		self.assertEqual(named(self.run_kit("t-status", "1", "doing: w")), [])

	def test_home_folder_setting(self):
		"""The home's "folders" setting moves its lists, under the file names of `tooling`, and they are master-only there."""
		self.configure(folders={"tasks": "docs/tasks"}, tooling={"project_history": True, "tasks_file": "docs/my-tasks.md"})
		self.run_kit("t-add", "--title", "t", "text")
		self.assertEqual(re.findall(r"(?m)^### (T\d+) ", (self.home / "docs/tasks/my-tasks.md").read_text()), ["T3", "T4"])
		self.assertEqual(self.ids("home", "tasks"), ["T3"])
		self.run_kit("t-status", "1", "doing: x")
		self.assertIn("doing: x", (self.folder("one") / "open-tasks.md").read_text())
		self.assertTrue(all(self.blocked(self.home / "docs/tasks/my-tasks.md", self.home / "docs/tasks/open-questions.md", project=None).values()))
		self.run_kit("q-add", "--title", "q", "text")
		self.assertIn("### Q4 ", (self.home / "docs/tasks/open-questions.md").read_text())
		self.assertEqual(self.ids("home", "questions"), ["Q3"])
		other = self.root / "other.md"	# a variable wins over the setting
		self.run_kit("t-add", "--title", "t", "text", env={"MASTER_TASKS_FILE": str(other)})
		self.assertIn("### T5 ", other.read_text())
		other.unlink()

	def test_home_folder_setting_not_used(self):
		"""With the setting off, and when a link leads the place out of the home, the lists stay where `tooling` names them."""
		self.configure(history=False, folders={"tasks": "docs/tasks"})
		self.run_kit("t-add", "--title", "t", "text")
		self.assertIn("T4", self.ids("home", "tasks"))
		self.assertFalse((self.home / "docs/tasks").exists())
		if os.name != "nt":
			(self.home / "docs/tasks").mkdir()
			(self.home / "docs/tasks/open-tasks.md").symlink_to(self.root / "outside.md")
			self.configure(folders={"tasks": "docs/tasks"})
			self.run_kit("t-status", "3", "doing: x")
			self.assertFalse((self.root / "outside.md").exists())
		self.configure(projects=None, folders={"tasks": "~/plan"})	# not allowed there
		self.run_kit("t-status", "3", "doing: y")
		self.assertIn("doing: y", (self.home / "docs/open-tasks.md").read_text())
		self.assertFalse((self.home / "~").exists())

	def test_named_home_lists_are_protected(self):
		"""Lists that `tooling` names, also with `~`, are master-only without protected_files."""
		self.configure(tooling={"project_history": True, "tasks_file": "~/local/docs/my-tasks.md", "questions_file": "docs/my-questions.md"}, protected_files=["x.md"])
		self.run_kit("q-add", "--title", "q", "--blocks", "3", "text")
		names = ("my-tasks.md", "my-questions.md")
		self.assertTrue(all((self.home / "docs" / name).is_file() for name in names))
		found = self.blocked(*(self.home / "docs" / name for name in names), "rm docs/my-t*.md", "rm docs/my-q*.md", project=None)
		self.assertEqual([call for call, hit in found.items() if not hit], [])

	@unittest.skipIf(os.name == "nt", "needs symbolic links")
	def test_guard_linked_folder(self):
		"""The lists and the history copy are protected by both paths when a folder on the way is a link inside the project."""
		one = self.folder("one")
		one.rename(self.one / "real")
		one.symlink_to("../real")
		self.configure(protected_files=["x.md"])
		found = self.blocked(*(call for base in (one, self.one / "real") for call in (
			base / "open-tasks.md", base / "history/history-0001.jsonl", f"rm {base}/open-*.md", f"rm {base}/history/*.jsonl", f"rm {base}/history/history-0001.jsonl")))
		self.assertEqual([call for call, hit in found.items() if not hit], [])
		docs = self.home / "docs"
		docs.rename(self.home / "documents")
		docs.symlink_to("documents")
		self.addCleanup(lambda: (docs.unlink(), shutil.rmtree(self.home / "documents")))
		self.configure(projects=None, protected_files=["x.md"])
		found = self.blocked(*(call for base in ("docs", "documents") for call in (
			self.home / base / "open-tasks.md", self.home / base / "history/history-0001.jsonl", f"sed -i s/a/b/ {base}/open-*.md", f"sed -i s/a/b/ {base}/history/*.jsonl",
			f"echo x >> {base}/open-tasks.md", f"echo x >> {base}/history/history-0001.jsonl")), project=None)
		self.assertEqual([call for call, hit in found.items() if not hit], [])

	def test_guard_without_history_folder(self):
		"""While a project has no history folder, wildcards in its place hide nothing."""
		one = self.folder("one")
		shutil.rmtree(one / "history")
		found = self.blocked(f"rm {one}/history/*.tmp")
		self.assertEqual([call for call, hit in found.items() if hit], [])

	def test_own_head(self):
		"""A list with the head of the configuration is the kit's: a hand edit is kept and the list renewed. An unchanged list is renewed
		also after that setting is gone."""
		path = self.folder("one") / "open-tasks.md"
		path.unlink()
		self.configure(tasks_head="# My tasks\n")
		self.run_kit("t-status", "1", "doing: x")
		self.assertTrue(path.read_text().startswith("# My tasks\n"))
		with open(path, "a") as f:
			f.write("note\n")
		self.assertIn("edited by hand", self.run_kit("t-status", "1", "doing: y"))
		self.assertNotIn("note", path.read_text())
		self.configure()
		self.assertNotIn("not a list", self.run_kit("t-status", "1", "doing: z"))
		self.assertIn("doing: z", path.read_text())

	def test_heads(self):
		"""Lists with the built-in heads are the kit's, for both kinds, also after own heads were set, and so are lists with those own heads.
		A line above the head stays."""
		self.start()
		both = ("tasks", "questions")
		for heads in ({}, {"tasks_head": "# My tasks\n", "questions_head": "# My questions\n"}):
			if heads:	# files with the built-in heads first, then new ones with the own heads
				paths = [self.edit("one", name) for name in both]
				self.configure(**heads)
				self.run_kit("ledger-copies")
				self.assertFalse(any("my note" in path.read_text() for path in paths))
				for path in paths:
					path.unlink()
				self.run_kit("ledger-copies")
			paths = [self.edit("one", name) for name in both]
			self.assertEqual([path.read_text().startswith("# My") for path in paths], [bool(heads)] * 2)
			self.run_kit("ledger-copies")
			self.assertFalse(any("my note" in path.read_text() for path in paths))
		self.configure()
		self.start()
		path = self.edit("one", above=True)
		self.run_kit("t-status", "1", "doing: x")
		self.assertTrue(path.read_text().startswith("my note\n"))
		self.assertIn("doing: x", path.read_text())

	def test_environment_file(self):
		"""A variable that names another list file keeps all entries there and writes into no project."""
		other = self.root / "other.md"
		self.run_kit("t-add", "--project", "one", "--title", "t", "text", env={"MASTER_TASKS_FILE": str(other)})
		self.assertIn("### T4 ", other.read_text())
		self.assertEqual(self.ids("one", "tasks"), ["T1"])
		other.unlink()
		env = {"MASTER_TASKS_FILE": str(other)}	# the questions stay with their projects
		self.run_kit("q-add", "--project", "one", "--title", "q", "text", env=env)
		self.assertEqual(self.every("questions"), {"one": ["Q1", "Q4"], "two": ["Q2"], "home": ["Q3"]})
		(self.folder("one") / "open-questions.md").unlink()
		self.run_kit("ledger-copies", env=env)
		self.assertFalse(other.exists() or (self.folder("one") / "open-questions.md").exists())
		self.start()
		other = self.home / "docs/other.md"
		self.run_kit("q-add", "--project", "one", "--title", "q", "text", env={"MASTER_QUESTIONS_FILE": str(other)})
		self.assertIn("### Q4 ", other.read_text())
		self.assertEqual(self.every("questions"), {"one": ["Q1"], "two": ["Q2"], "home": ["Q3"]})
		shutil.copy(self.home / "docs/ledger.jsonl", self.root / "sandbox.jsonl")	# another ledger writes into no project
		self.run_kit("t-add", "--project", "one", "--title", "sandbox", "text", env={"MASTER_LEDGER_FILE": str(self.root / "sandbox.jsonl")})
		self.assertEqual((self.ids("one", "tasks"), self.ids("two", "tasks")), (["T1"], ["T2"]))
		self.start()	# nor into the home, also where "folders" moves its lists
		self.configure(folders={"tasks": "docs/plan"})
		own = self.home / "docs/plan/open-tasks.md"
		own.parent.mkdir()
		own.write_text("own")
		sandbox = self.root / "new.jsonl"
		self.run_kit("t-add", "--title", "sandbox", "text", env={"MASTER_LEDGER_FILE": str(sandbox)})
		self.assertEqual((own.read_text(), self.every("tasks")), ("own", {"one": ["T1"], "two": ["T2"], "home": ["T3"]}))
		self.assertIn("### T1 ", Path(str(sandbox) + ".open-tasks.md").read_text())

	def test_single_project(self):
		"""The setting without added projects: commands, `ledger-copies` and document search work with the home alone."""
		self.configure(projects=None)
		(self.home / "docs/note.md").write_text("# Note\n\nplainword\n")
		self.run_kit("t-status", "1", "doing: x")
		self.run_kit("ledger-copies", code=None)
		self.assertEqual(self.ids("home", "tasks"), ["T1", "T2", "T3"])
		self.run_kit("index", script="doc-search.py")
		self.assertIn("note.md", self.run_kit("q", "plainword", script="doc-search.py"))
		self.configure(projects=None, folders={"tasks": "docs/plan"})
		self.run_kit("t-status", "1", "doing: y")
		self.assertIn("doing: y", (self.home / "docs/plan/open-tasks.md").read_text())

	def test_stand_alone_script(self):
		"""A script that uses the ledger without master.py works with the setting on, also before the first entry."""
		self.start("claimed")
		self.configure(folders={"tasks": "docs/plan"})
		self.run_kit("record", "1", "--models", "claude:opus", "--quality", "4", script="model_quality.py")

	def test_killed_writer(self):
		"""The temp file of a killed writer goes with the next write of any project; other files stay."""
		notes = self.folder("one") / "open-tasks.md.tmp.notes"
		notes.write_text("mine")
		self.script("killed.py", FIXTURE.LOAD + "import os\nL = M.flat.submod('ledger')\nold = os.replace\n"
		            "os.replace = lambda a, b: os._exit(9) if 'one' in str(b).split(os.sep) and str(b).endswith('.md') else old(a, b)\nL.t_status(1, 'doing: x')\n", code=9)
		left = lambda: [path.name for folder in (self.folder("one"), self.one / ".smk/tmp") for path in folder.glob("*.tmp.*") if path != notes]
		self.assertEqual(len(left()), 1)
		self.run_kit("t-status", "3", "doing: x")
		self.assertEqual((left(), notes.read_text()), ([], "mine"))

	def test_lost_hashes(self):
		"""After the hash file is lost, an unchanged list is recorded without a copy or a message; an edited one is still kept, in the home too."""
		hashes = Path(tkit.side(self.home / "docs/ledger.jsonl", ".views.json", self.env))
		hashes.unlink()
		self.run_kit("ledger-copies")
		self.assertNotIn("was there before", self.run_kit("t-status", "1", "doing: x"))
		self.assertFalse((self.root / "state/hand-edits").exists())
		self.edit("home")
		hashes.unlink()
		self.run_kit("t-status", "3", "doing: x")
		self.assertIn("my note", (self.root / "state/hand-edits/home-open-tasks.md.hand-edit.bak").read_text())
		(self.home / "docs/open-tasks.md").write_text("other text\n")	# at its usual place the home's list is always the kit's
		self.run_kit("t-status", "3", "doing: x")
		self.assertEqual(self.ids("home", "tasks"), ["T3"])
		self.assertEqual((self.root / "state/hand-edits/home-open-tasks.md.hand-edit-2.bak").read_text(), "other text\n")

	def edit(self, key, name="tasks", above=False):
		"""Add a line at the end of a list, or ABOVE its head."""
		path = self.folder(key) / ("open-%s.md" % name)
		path.write_text("my note\n\n" + path.read_text() if above else path.read_text() + "my note\n")
		return path

	def test_copies_of_edits(self):
		"""The same edit twice leaves one copy, and a link at the name of a copy is not followed."""
		folder = self.root / "state/hand-edits"
		for _ in range(2):
			self.edit("one")
			self.run_kit("t-status", "3", "doing: x")	# the list of one stays the same
		self.assertEqual([path.name for path in folder.iterdir()], ["one-open-tasks.md.hand-edit.bak"])
		if os.name != "nt":
			(folder / "two-open-tasks.md.hand-edit.bak").symlink_to(self.root / "nowhere.md")
			self.edit("two")
			self.run_kit("t-status", "3", "doing: x")
			self.assertIn("my note", (folder / "two-open-tasks.md.hand-edit-2.bak").read_text())
			self.assertFalse((self.root / "nowhere.md").exists())

	def test_setting_off(self):
		"""Off, the home's list is treated as before: the warning gives the plain name of the copy, a list without a known hash is replaced."""
		self.configure(history=False)
		self.run_kit("t-status", "3", "doing: x")
		self.edit("home")
		self.assertIn("(your copy is kept as %s-<time>.bak)" % tkit.side(self.home / "docs/open-tasks.md", ".hand-edit", self.env), self.run_kit("t-status", "3", "doing: y"))
		os.remove(tkit.side(self.home / "docs/ledger.jsonl", ".views.json", self.env))
		self.edit("home")
		self.assertNotIn("was there before", self.run_kit("t-status", "3", "doing: z"))
		self.assertEqual(list((self.home / "docs").glob("*.bak")), [])

	def test_warnings_of_one_project(self):
		"""Every file that stays is named, and the reason why another list was not written is not hidden by it."""
		tasks, questions = (self.folder("one") / ("open-%s.md" % name) for name in ("tasks", "questions"))
		former = tasks.read_text().replace("### T1 |", "### T90 |")
		tasks.write_text("own")
		questions.write_text("own")
		out = self.run_kit("ledger-copies", code=1)
		self.assertEqual([out.count(str(path)) for path in (tasks, questions)], [1, 1], out)
		self.start()
		tasks.write_text("own")
		text = FIXTURE.LOAD + """L = M.flat.submod('ledger')
from smk.ledger import project_history, store
write = store._atomic_write_bytes
def full(path, data):
	if path == sys.argv[2]:
		raise OSError('disk full')
	write(path, data)
store._atomic_write_bytes = full
print('EXIT', project_history.ledger_copies())
"""
		questions.unlink()
		out = self.script("full.py", text, str(questions))
		self.assertEqual((out.count("WARNING: Project lists: one"), out.count(str(tasks)), out.count("disk full")), (2, 1, 1), out)
		self.start()
		questions.unlink()
		out = self.script("full.py", text, str(questions))	# only the list that cannot be written
		self.assertIn("PROJECT LISTS: not complete", out)
		self.assertIn("EXIT 1", out)
		self.start()
		tasks.write_text(former)
		os.remove(tkit.side(self.home / "docs/ledger.jsonl", ".views.json", self.env))	# this home never wrote it
		self.assertIn(str(self.root / "state/hand-edits/one-open-tasks.md.hand-edit.bak"), self.run_kit("t-status", "1", "doing: x"))

	def test_lists_after_a_failed_compare(self):
		"""When the copies could not be compared, `ledger-copies` ends with 1 and writes no list."""
		path = self.folder("one") / "open-tasks.md"
		path.unlink()
		out = self.script("busy.py", FIXTURE.LOAD + "M.flat.submod('ledger')\nfrom smk.ledger import project_history as H\n"
		                  "def busy(*a, **kw):\n\traise OSError('busy')\nH.compare = busy\nprint('EXIT', H.ledger_copies())\n")
		self.assertIn("EXIT 1", out)
		self.assertFalse(path.exists())

	def test_guard_single_project(self):
		"""Without added projects the home's lists and history copy are master-only too."""
		self.configure(projects=None, protected_files=[])
		found = self.blocked(self.home / "docs/open-tasks.md", self.home / "docs/history/history-0001.jsonl", "echo x >> docs/history/history-0001.jsonl",
		                     "sed -i s/a/b/ docs/history/*.jsonl", "sed -i s/a/b/ docs/open-*.md", "cd docs/history && echo x >> history-0001.jsonl",
		                     "cd docs && cp /tmp/x history/history-0001.jsonl", "echo x >> docs//history/history-0001.jsonl", "echo x >> docs/./history/history-0001.jsonl",
		                     "sed -i s/a/b/ docs/x/../history/history-0001.jsonl", "cd docs/history && sed -i s/a/b/ history-0001.jsonl", "cp /tmp/history-0001.jsonl docs/history",
		                     "cd docs && mv /tmp/history-0001.jsonl history/", "cd docs/history && echo x > .gitattributes", "cp x docs/op*n-tasks.md", "echo x > docs/open-t*.md",
		                     "cd docs && tee open-*.md < /tmp/x", "true & sed -i s/a/b/ docs/open-*.md", "cp x docs/open-t*.md &>/dev/null", project=None)
		self.assertEqual([call for call, hit in found.items() if not hit], [])
		found = self.blocked("echo x >> docs/history/handover.md", "sed -i s/a/b/ docs/history/hand*.md", "cat docs/history/*.jsonl", "ls docs/history; sed -i s/a/b/ docs/x.md",
		                     "sed -n 1p docs/open-*.md", "cp docs/history/history-0001.jsonl /tmp/x", "ls docs/history > /tmp/x", "cp docs/open-*.md /tmp", "rm docs/x/*.md && sed -i s/a/b/ docs/x.md",
		                     "sed -n 1p docs/open-*.md 2>&1", "sed -i s/a/b/ docs/x.md 2>&1 & cat docs/open-*.md",
		                     "rm docs/open-tasks.md", "rm docs/open-t*.md",	# without added projects this check never looked at rm
		                     *FIXTURE.TEXTS, "cd docs && " + FIXTURE.TEXTS[-1], project=None)
		self.assertEqual([call for call, hit in found.items() if hit], [])
		for wrong in (["x"], {"tasks": 5}):	# a setting that cannot be used takes no protection away
			self.configure(projects=None, protected_files=[], folders=wrong)
			self.assertTrue(all(self.blocked(self.home / "docs/open-tasks.md", self.home / "docs/history/history-0001.jsonl", project=None).values()))

	def test_search(self):
		"""Document search finds neither the lists nor anything in the history copy, also with an own "exclude"."""
		self.configure(doc_search={"exclude": ["docs/agent-status/"], "globs": ["**/*.md", "**/*.jsonl"]})
		for key in ("home", "one"):
			root = self.home if key == "home" else self.one
			(self.folder(key) / "history").mkdir(exist_ok=True)
			for name in ("handover-1.md", "history-overview.md", "history-1998.md", "history-0002.jsonl.md"):
				(self.folder(key) / "history" / name).write_text("# Kept\n\nhandoverword\n")
			self.run_kit("--project", key, "index", script="doc-search.py")
			found = self.run_kit("--project", key, "q", "question of " + key, script="doc-search.py", code=None)
			self.assertNotRegex(found, r"open-questions\.md|history-0001")
			found = self.run_kit("--project", key, "q", "handoverword", "-k", "9", script="doc-search.py")
			for name in ("handover-1.md", "history-overview.md", "history-1998.md", "history-0002.jsonl.md"):
				self.assertIn(name, found, str(root))
		self.configure()	# what is left out without an own "exclude" stays out
		(self.home / "docs/agent-status").mkdir()
		(self.home / "docs/agent-status/a.md").write_text("# A\n\nhandoverword\n")
		self.run_kit("index", script="doc-search.py")
		self.assertNotIn("agent-status", self.run_kit("q", "handoverword", "-k", "9", script="doc-search.py"))
		for history in (False, True):	# switched on, the setting rebuilds an index that was made with own --glob patterns
			self.configure(history=history, doc_search={"exclude": []})
			self.run_kit("index", *([] if history else ["--glob", "docs/*.md"]), script="doc-search.py")
			self.assertEqual("open-questions.md" in self.run_kit("q", "question of home", "-k", "9", script="doc-search.py", code=None), not history)

	def test_code_search(self):
		"""Code search leaves out the parts of the history copy, also with an own selection, and nothing else in that folder."""
		search = {"include_patterns": [r"\.(jsonl|md)$"], "exclude_patterns": []}
		self.configure(code_search=search, projects={k: dict(v, code_search=search) for k, v in self.config["projects"].items()})	# each its own
		for key in ("home", "one", "two"):
			folder = self.folder(key) / "history"
			self.assertTrue((folder / "history-0001.jsonl").is_file())
			deeper = folder / "part" / folder.relative_to(self.root / ("local" if key == "home" else key))
			deeper.mkdir(parents=True)
			for path in (folder / "other.jsonl", folder / "history-notes.jsonl", folder / "history-2026-plan.jsonl", deeper / "history-0001.jsonl"):
				path.write_text('{"plainword": 1}\n')
			self.run_kit("--project", key, "index", script="code-search.py")
			found = self.run_kit("--project", key, "q", "plainword", script="code-search.py", code=None)
			self.assertIn("other.jsonl", found)
			self.assertIn("history-notes.jsonl", found)
			self.assertIn("history-2026-plan.jsonl", found)
			self.assertIn(deeper.relative_to(self.root / ("local" if key == "home" else key)).as_posix() + "/history-0001.jsonl", found)
			found = self.run_kit("--project", key, "q", "question of " + key, script="code-search.py", code=None)
			self.assertNotIn("history-0001", found)
			self.assertIn("open-questions.md", found)
		self.configure(code_search=search, projects={"one": {"folder": "../one", "folders": {"tasks": "docs/c++"}, "code_search": search}})
		self.run_kit("ledger-copies", code=None)
		self.assertTrue((self.one / "docs/c++/history/history-0001.jsonl").is_file())
		self.run_kit("--project", "one", "index", script="code-search.py")
		self.assertNotIn("c++/history", self.run_kit("--project", "one", "q", "question of one", script="code-search.py", code=None))

	@unittest.skipIf(os.name == "nt", "needs symbolic links")
	def test_search_linked_folder(self):
		"""A tasks folder that is a link inside its project: neither search finds the lists or the history copy by the other path."""
		one = self.folder("one")
		one.rename(self.one / "docs/records")
		one.symlink_to("records")
		own = dict(code_search={"include_patterns": [r"\.(jsonl|md)$"], "exclude_patterns": []}, doc_search={"globs": ["**/*.md", "**/*.jsonl"]})
		self.configure(projects={k: dict(v, **own) for k, v in self.config["projects"].items()}, **own)	# each project its own
		(self.one / "docs/records/note.md").write_text("# Note\n\nplainword\n")
		for script, lists in (("doc-search.py", True), ("code-search.py", False)):
			self.run_kit("--project", "one", "index", script=script)
			found = self.run_kit("--project", "one", "q", "question of one", script=script, code=None)
			self.assertNotIn("history-0001", found, script)
			self.assertEqual("open-questions.md" in found, not lists, script)	# code search leaves out the copy only
			self.assertIn("note.md", self.run_kit("--project", "one", "q", "plainword", script=script))

	def test_embedding_sources(self):
		"""The dashboard's background embedding does not read the lists, also with an own "exclude". A document in the history folder is
		read: the copy itself is no Markdown."""
		self.configure(doc_search={"exclude": []})
		(self.home / "docs/note.md").write_text("# Note\n\nplainword\n")
		(self.home / "docs/history/history-1998.md").write_text("# Old\n\noldword\n")
		(self.kit / "texts.py").write_text("import sys\nsys.path.insert(0, sys.argv[1])\nimport kit_loader\nkit_loader.install()\n"
		                                   "kit_loader.load('d', sys.argv[1] + '/dashboard.py')\n"
		                                   "from smk.dashboard import embedding_sources\nprint(list(embedding_sources.doc_texts()))\n")
		out = self.run_kit(str(self.kit), script="texts.py")
		self.assertIn("plainword", out)
		self.assertIn("oldword", out)
		self.assertNotIn("task of home", out)


def check_lists():
	"""Run every case of Slow."""
	out = io.StringIO()
	result = unittest.TextTestRunner(out, verbosity=0).run(unittest.defaultTestLoader.loadTestsFromTestCase(Slow))
	return ("PASS", "%d cases" % result.testsRun) if result.wasSuccessful() else ("FAIL", out.getvalue()[-4000:])


CHECKS = [("project_lists", check_lists)]

if __name__ == "__main__":
	unittest.main()
