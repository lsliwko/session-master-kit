"""Every project has its own task and question lists: what each holds, moves, hand edits, foreign files, missing projects and the write
guard. The slower cases (search, settings, a single project) are in tests/integration/check_project_lists.py."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

OLD = "# Old tasks\n\n## Open\n\n### T90 | from another kit\n"
LOAD = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport kit_loader\nkit_loader.install()\n"
        "M = kit_loader.load('m', sys.argv[1] + '/master.py')\n")
TEXTS = ("cat > tools/Input.java <<'EOF'\n/** Handles touch input. */\nclass Input {}\nEOF", "cat > tools/calc.py <<'EOF'\nout.write(str(a ** b))\nEOF",
         "python3 - <<'EOF'\nprint(2 ** 8)\nEOF", "sed -i 's/a ** b/pow(a, b)/' src/calc.py", "cat > docs/a.md <<'EOF'\n* rm the old file\nEOF")	# no wildcards
HOOKS = LOAD + """import contextlib, io, json
from smk.hooks import before_tool
out = []
for data in json.load(sys.stdin):
	sys.stdin = io.StringIO(json.dumps(data))
	with io.StringIO() as text, contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
		before_tool.hook()
		out.append("BLOCKED" in text.getvalue())
print(json.dumps(out))
"""


KEPT = ("local/docs", "local/.smk", "one", "two", "state", ".cache/claude-master/machine/files")	# the last one: the side folders, with the hashes of the lists


class Fixture(unittest.TestCase):
	"""A home and two added projects with an installed kit; the commands and hooks run as real processes. The folders are built once
	and put back before every test."""

	@classmethod
	def setUpClass(cls):
		"""Build the folders, claim the master lock and add the entries; keep a copy of both states."""
		cls.tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(cls.tmp.cleanup)
		cls.root = Path(cls.tmp.name).resolve()
		cls.home, cls.one, cls.two = cls.root / "local", cls.root / "one", cls.root / "two"
		for folder in (cls.home / "docs", cls.one / "docs", cls.two, cls.root / "state"):
			folder.mkdir(parents=True)
		(cls.one / "docs/open-tasks.md").write_text(OLD)
		cls.kit = cls.home / "session-master-kit"
		tkit.copy_kit(cls.kit)
		cls.env = tkit.clean_env(HOME=str(cls.root), USERPROFILE=str(cls.root), SESSION_MASTER_DIR=str(cls.root / "state"),
		                         SESSION_MASTER_PID=str(os.getpid()), SESSION_MASTER_SESSION_ID="session-a", SESSION_MASTER_SERVER="off",
		                         MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		for name in [n for n in cls.env if n.endswith(("RAG_DIR", "PROJECT_ID", "PROJECT_DIR"))]:
			del cls.env[name]
		case = cls()
		case.configure()
		case.run_kit("claim", "tester")
		cls.keep("claimed")
		case.add()
		cls.keep("added")

	@classmethod
	def keep(cls, name):
		"""Copy the folders that the commands change."""
		for folder in KEPT:
			if (cls.root / folder).is_dir():
				shutil.copytree(cls.root / folder, cls.root / "kept" / name / folder)

	def start(self, name="added"):
		"""Put the folders back to the state NAME: "claimed" = no entry yet, "added" = those of add()."""
		for folder in KEPT:
			shutil.rmtree(self.root / folder, ignore_errors=True)
			if (self.root / "kept" / name / folder).is_dir():
				shutil.copytree(self.root / "kept" / name / folder, self.root / folder)

	def setUp(self):
		"""Begin with one task and one question in every project."""
		self.start()
		self.configure()

	def configure(self, history=True, **config):
		"""Write the configuration of the home; CONFIG adds or replaces settings, None takes one away."""
		self.config = {"projects": {"one": {"folder": "../one"}, "two": {"folder": "../two", "folders": {"tasks": "records"}}},
		               "tooling": {"project_history": history}, **config}
		(self.kit / "session-master-config.json").write_text(json.dumps({k: v for k, v in self.config.items() if v is not None}))

	def script(self, name, text, *args, **kw):
		"""Run TEXT as a script beside the installed kit."""
		(self.kit / name).write_text(text)
		return self.run_kit(str(self.kit), *args, script=name, **kw)

	def run_kit(self, *args, script="master.py", stdin=None, code=0, env=None):
		"""Run a kit command in the home; returns stdout and stderr."""
		got, out, err = tkit.run_script(self.kit / script, *args, env=dict(self.env, **(env or {})), cwd=str(self.home), stdin=stdin)
		if code is not None:
			self.assertEqual(got, code, out + err)
		return out + err

	def add(self):
		"""One task and one question of every project: T1/Q1 of one, T2/Q2 of two, T3/Q3 of the home."""
		for key in ("one", "two", "home"):
			self.run_kit("t-add", "--project", key, "--title", "task of " + key, "text")
			self.run_kit("q-add", "--project", key, "--title", "question of " + key, "text")

	def folder(self, key):
		"""The tasks folder of KEY."""
		return {"home": self.home / "docs", "one": self.one / "docs/tasks", "two": self.two / "records"}[key]

	def ids(self, key, name):
		"""The numbers of the entries in the list NAME (tasks, questions) of KEY."""
		return re.findall(r"(?m)^### ([TQ]\d+) ", (self.folder(key) / ("open-%s.md" % name)).read_text())

	def every(self, name):
		"""{project: numbers} of the list NAME."""
		return {key: self.ids(key, name) for key in ("home", "one", "two")}

	def blocked(self, *calls, project="one"):
		"""For every path to edit or command to run (a str): may an agent (of PROJECT) not do it? One process asks for all."""
		data = [{"hook_event_name": "PreToolUse", "session_id": "other", "agent_id": "agent-1", "cwd": str(self.home),
		         "tool_name": "Bash" if isinstance(c, str) else "Write",
		         "tool_input": {"command": c} if isinstance(c, str) else {"file_path": str(c)}} for c in calls]
		env = {"SESSION_MASTER_PID": "1", "SESSION_MASTER_SESSION_ID": "other", **({"SESSION_MASTER_PROJECT_ID": project} if project else {})}
		return dict(zip(map(str, calls), json.loads(self.script("hooks.py", HOOKS, stdin=json.dumps(data), env=env).splitlines()[0])))


class Lists(Fixture):
	"""What the commands and the hook do."""

	def test_each_project_its_own(self):
		"""Open and closed entries stand in the list of their project only, rendered as the single list renders them."""
		self.assertEqual(self.every("tasks"), {"one": ["T1"], "two": ["T2"], "home": ["T3"]})
		self.assertEqual(self.every("questions"), {"one": ["Q1"], "two": ["Q2"], "home": ["Q3"]})
		block = (self.folder("one") / "open-tasks.md").read_text().split("## Open\n")[1]
		self.run_kit("t-done", "1", "finished")
		self.run_kit("q-answer", "2", "yes")
		done = (self.folder("one") / "open-tasks.md").read_text().split("## Done\n")
		self.assertIn("### T1 ", done[1])
		self.assertNotIn("### T1 ", done[0])
		self.assertIn("- Project ID: one", block)
		self.assertEqual(self.ids("two", "questions"), ["Q2"])
		self.assertIn("## Answered\n\n### Q2 ", (self.folder("two") / "open-questions.md").read_text())
		self.assertEqual((self.one / "docs/open-tasks.md").read_text(), OLD)

	def test_move(self):
		"""A moved entry leaves the old list and appears in the new one with the same command."""
		self.run_kit("t-set", "1", "--project", "two")
		self.assertEqual(self.every("tasks"), {"one": [], "two": ["T1", "T2"], "home": ["T3"]})
		self.run_kit("t-set", "1", "--project", "home")
		self.assertEqual(self.every("tasks"), {"one": [], "two": ["T2"], "home": ["T1", "T3"]})

	def test_temp_that_stays(self):
		"""A folder with the name of a temp file, which cannot be removed, does not stop the list."""
		(self.folder("one") / "open-tasks.md.tmp.1.2.3").mkdir()
		out = self.run_kit("t-add", "--project", "one", "--title", "next", "text")
		self.assertNotIn("not written", out)
		self.assertIn("T4", self.ids("one", "tasks"))

	def test_lost_ledger_with_the_questions_list_only(self):
		"""The home's list of questions alone, without ledger and history copy, stops a new ledger."""
		ledger = self.home / "docs/ledger.jsonl"
		ledger.unlink()
		shutil.rmtree(str(ledger) + ".history", ignore_errors=True)
		for key in ("home", "one", "two"):
			shutil.rmtree(self.folder(key) / "history", ignore_errors=True)
			(self.folder(key) / "open-tasks.md").unlink()
			if key != "home":
				(self.folder(key) / "open-questions.md").unlink()
		self.assertIn("Missing project ledger", self.run_kit("t-add", "--title", "new", "text", code=None))
		self.assertFalse(ledger.exists())

	def test_notes_that_quote_the_head(self):
		"""Own notes that quote the head of the kit's list further down stay as they are."""
		path = self.folder("one") / "open-tasks.md"
		own = "# My notes\n\n## Open\n\nAnother list begins with\n\n%s\n" % path.read_text().partition("\n## Open\n")[0]
		path.write_text(own)
		self.run_kit("t-status", "1", "doing: x")
		self.assertEqual(path.read_text(), own)

	@unittest.skipIf(os.name == "nt", "needs symbolic links")
	def test_temp_of_the_other_list(self):
		"""Only the temp files of the list that is written are removed."""
		other = self.folder("one") / "open-notes.md.tmp.1.2.3"
		other.write_text("x")
		self.run_kit("t-status", "1", "doing: x")
		self.assertTrue(other.exists())

	def test_tooling_set_to_null(self):
		"""A "tooling" setting of null does not stop the document index."""
		(self.kit / "session-master-config.json").write_text(json.dumps(dict(self.config, tooling=None)))
		self.run_kit("index", script="doc-search.py")

	def test_project_with_its_own_docs_folder(self):
		"""Lists, history copy and guard agree on the place of a project that names its docs folder."""
		self.configure(projects={"one": {"folder": "../one", "docs": "documents"}, "two": {"folder": "../two"}})
		self.run_kit("ledger-copies", code=None)
		place = self.one / "documents/tasks"
		self.assertTrue((place / "open-tasks.md").is_file() and (place / "history/history-0001.jsonl").is_file())
		found = self.blocked(place / "open-tasks.md", place / "history/history-0001.jsonl", f"rm {place}/open-*.md")
		self.assertEqual([command for command, hit in found.items() if not hit], [])

	def test_tasks_file_elsewhere(self):
		"""With `tooling.tasks_file` in another folder the history copy stands beside it and is protected."""
		self.configure(projects=None, tooling={"project_history": True, "tasks_file": "plans/open-tasks.md"})
		self.addCleanup(shutil.rmtree, self.home / "plans", True)
		self.run_kit("t-status", "3", "doing: x")
		self.run_kit("ledger-copies", code=None)
		part = self.home / "plans/history/history-0001.jsonl"
		self.assertTrue(part.is_file())
		found = self.blocked(part, "echo x >> plans/history/history-0001.jsonl", project=None)
		self.assertEqual([command for command, hit in found.items() if not hit], [])

	def test_folders_set_to_null(self):
		"""A "folders" setting of null is no setting."""
		self.configure()
		(self.kit / "session-master-config.json").write_text(json.dumps(dict(self.config, folders=None)))
		self.run_kit("t-status", "1", "doing: x")
		self.assertIn("doing: x", (self.folder("one") / "open-tasks.md").read_text())

	def test_hand_edit(self):
		"""Every hand edit is kept in the state folder, not in the repo, and reported; a second one does not replace the first."""
		for number, word in ((".bak", "first"), ("-2.bak", "second")):
			for key in ("home", "one"):
				with open(self.folder(key) / "open-tasks.md", "a") as f:
					f.write("my %s note %s\n" % (word, key))
			out = self.run_kit("t-add", "--title", "next", "text")
			self.assertIn("edited by hand", out)
			for key in ("home", "one"):
				backup = self.root / "state/hand-edits" / (key + "-open-tasks.md.hand-edit" + number)
				self.assertIn("my %s note %s" % (word, key), backup.read_text())
				self.assertIn(str(backup), out)
				self.assertNotIn("note", (self.folder(key) / "open-tasks.md").read_text())
		self.assertIn("my first note one", (self.root / "state/hand-edits/one-open-tasks.md.hand-edit.bak").read_text())
		self.assertEqual(list(self.root.glob("local/docs/**/*.bak")) + list(self.root.glob("one/**/*.bak")), [])

	def test_foreign_file(self):
		"""A file at the place of a list that is not the kit's stays, with one warning that names it; the other lists are written. After
		it is moved away the list comes."""
		tasks, questions = (self.folder("one") / ("open-%s.md" % name) for name in ("tasks", "questions"))
		self.start("claimed")
		self.folder("one").mkdir(exist_ok=True)
		tasks.write_text(OLD)
		out = self.run_kit("t-add", "--project", "one", "--title", "t", "text")
		self.assertEqual((out.count("Project lists:"), out.count(str(tasks))), (1, 1), out)
		self.assertEqual(tasks.read_text(), OLD)
		self.assertEqual(self.ids("two", "tasks"), [])
		out = self.run_kit("ledger-copies", code=1)
		self.assertIn("PROJECT LISTS: not complete", out)
		self.assertEqual((tasks.read_text(), self.ids("one", "questions")), (OLD, []))
		questions.write_bytes(b"\xff\xfe own notes")	# also in place of a list the kit wrote before
		out = self.run_kit("q-add", "--project", "one", "--title", "q", "text")
		self.assertEqual((out.count(str(questions)), questions.read_bytes()), (1, b"\xff\xfe own notes"), out)
		self.assertFalse((self.root / "state/hand-edits").exists())
		tasks.unlink()
		self.run_kit("t-status", "1", "doing: x")
		self.assertEqual(self.ids("one", "tasks"), ["T1"])

	def test_list_of_another_kit(self):
		"""A list with the head of the kit that was there before is replaced after a copy in the state folder, which no later one replaces."""
		path = self.folder("one") / "open-tasks.md"
		former = path.read_text().replace("### T1 |", "### T90 |")
		path.write_text(former)
		os.remove(tkit.side(self.home / "docs/ledger.jsonl", ".views.json", self.env))	# this home never wrote it
		self.assertIn("was there before", self.run_kit("t-status", "1", "doing: w"))
		self.assertEqual(self.ids("one", "tasks"), ["T1"])
		path.write_text(path.read_text() + "note\n")
		self.run_kit("t-status", "1", "doing: x")
		self.assertEqual((self.root / "state/hand-edits/one-open-tasks.md.hand-edit.bak").read_text(), former)

	def test_ledger_copies(self):
		"""`ledger-copies` alone leaves the complete lists of every project, also when all entries were added with the setting off."""
		self.start("claimed")
		self.configure(history=False)
		self.add()
		self.assertEqual(self.ids("home", "tasks"), ["T1", "T2", "T3"])
		self.assertFalse(self.folder("one").exists() or self.folder("two").exists())
		self.assertFalse(any(self.blocked("rm %s/x*.md" % self.folder("one")).values()))
		with open(self.home / "docs/open-tasks.md", "a") as f:
			f.write("note\n")
		self.run_kit("t-status", "3", "doing: x")
		self.assertTrue(tkit.kept(self.home / "docs/open-tasks.md", env=self.env))
		self.configure()
		self.run_kit("ledger-copies")
		self.assertEqual(self.every("tasks"), {"one": ["T1"], "two": ["T2"], "home": ["T3"]})
		self.assertEqual(self.every("questions"), {"one": ["Q1"], "two": ["Q2"], "home": ["Q3"]})

	def test_lost_ledger(self):
		"""Without the common ledger every write and `ledger-import` stop and name the command that builds it from the history copies, also
		after the hashes and the state are lost. No list changes, and that command brings everything back."""
		ledger = self.home / "docs/ledger.jsonl"
		before = [(self.folder(key) / name, (self.folder(key) / name).read_bytes()) for key in ("home", "one", "two") for name in ("open-tasks.md", "open-questions.md")]
		for fresh in (False, True):
			self.start()
			ledger.unlink()
			if fresh:
				os.remove(tkit.side(ledger, ".views.json", self.env))
				shutil.rmtree(self.root / "state")
				shutil.copytree(self.root / "kept/claimed/state", self.root / "state")
				shutil.rmtree(self.root / "local/.smk/db")
			out = [self.run_kit(*command, code=None) for command in (("t-add", "--title", "t", "text"), ("t-list",), ("ledger-import",))]
			self.assertIn("ledger-copies --restore " + str(ledger), out[0])
			if fresh:	# else the saved state tells it first
				self.assertTrue(all("ledger-copies --restore " + str(ledger) in text for text in out), out)
			self.assertEqual([(path, path.read_bytes()) for path, _ in before], before)
			self.assertFalse(ledger.exists() or list(self.root.glob("local/docs/**/*.bak")) or (self.root / "state/hand-edits").exists())
			self.run_kit("ledger-copies", "--restore", str(ledger))
			self.run_kit("t-add", "--project", "one", "--title", "t", "text")
			self.assertEqual(self.every("tasks"), {"one": ["T1", "T4"], "two": ["T2"], "home": ["T3"]})
			self.assertEqual(self.every("questions"), {"one": ["Q1"], "two": ["Q2"], "home": ["Q3"]})

	def test_lost_ledger_stops_the_installer(self):
		"""The installer stops on a lost common ledger with the command that restores it, also when added projects have lists."""
		ledger = self.home / "docs/ledger.jsonl"
		ledger.unlink()
		shutil.rmtree(self.root / "local/.smk/db", ignore_errors=True)
		got, out, err = tkit.run_script(Path(tkit.KIT) / "installer.py", "install", str(self.home), "--no-self-test",
		                                env=self.env, cwd=str(self.home))
		self.assertNotEqual(got, 0, out + err)
		self.assertIn("ledger-copies --restore " + str(ledger), out + err)
		self.assertFalse(ledger.exists())

	def test_export_heading_is_the_project_name(self):
		"""A decision export of the home and of an added project is headed with the name of the project, not with its ID."""
		self.configure(project_name="Home Name")
		export = LOAD + "print(M._submod('question_topics').export(int(sys.argv[2]))['path'])\n"
		for number, key, name in ((4, "home", "Home Name"), (5, "one", "one")):
			self.run_kit("q-add", "--project", key, "--topic", "Heading " + key, "--title", "t", "text")
			self.run_kit("q-answer", str(number), "yes")
			path = self.script("export.py", export, str(number)).strip().splitlines()[-1]
			folder = self.home if key == "home" else self.one
			self.assertIn("\nProject %s\n" % name, (folder / path).read_text())

	def test_missing_project(self):
		"""A missing project gets one warning, is not created, and the command succeeds; its lists come back with it."""
		self.two.rename(self.root / "away")
		self.addCleanup(shutil.rmtree, self.root / "away", ignore_errors=True)
		both = self.run_kit("q-add", "--title", "waits", "--blocks", "3", "text")	# writes both lists
		self.assertEqual(both.count("Project lists: two:"), 1, both)
		self.assertFalse(self.two.exists())
		(self.root / "away").rename(self.two)
		self.run_kit("t-status", "2", "doing: back")
		self.assertIn("doing: back", (self.folder("two") / "open-tasks.md").read_text())

	@unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "needs folder permissions")
	def test_read_only_project(self):
		"""A read-only tasks folder warns and stops nothing; the other lists are written."""
		os.chmod(self.folder("one"), 0o500)
		self.addCleanup(os.chmod, self.folder("one"), 0o700)
		out = self.run_kit("t-set", "1", "--project", "two")
		self.assertIn("Project lists: one: not written", out)
		self.assertEqual(self.ids("two", "tasks"), ["T1", "T2"])
		copies = self.folder("two") / "history"
		os.chmod(copies, 0)
		self.addCleanup(os.chmod, copies, 0o700)
		self.assertTrue(all(self.blocked(f"rm {copies}/*.jsonl", project="two").values()))

	def test_event_paths(self):
		"""Plugins get the path of the list with the entry: that of its project."""
		out = self.script("events.py", LOAD + """L = M.flat.submod('ledger')
from smk.ledger import host
seen = []
with host.read_scope(plugin_event=lambda name, **kw: seen.append([name, kw.get('id'), kw.get('tasks_path') or kw.get('questions_path')])):
	L.t_add('n', 't', project='two')
	L.t_amend(1, 'more')
	L.t_status(1, 'doing: x')
	L.t_status(3, 'doing: x')
	L.q_asked(2)
	L.t_done(2, 'ok')
	L.q_answer(1, 'yes')
	L.q_add('why', project='one')
	L.task_tokens_add([2], 5)
	L.item_reopen('t', 2)
	L.chat_write('ask', None, 'why?', 'two', None)
import json
print('SEEN' + json.dumps(seen))
""")
		seen = json.loads(out.split("SEEN")[1].splitlines()[0])
		tasks, questions = "open-tasks.md", "open-questions.md"
		for event, n, key, name in (("t_add", 4, "two", tasks), ("t_status", 1, "one", tasks), ("t_status", 3, "home", tasks), ("ledger_event", 1, "one", tasks),
		                            ("q_asked", 2, "two", questions), ("t_done", 2, "two", tasks), ("q_answer", 1, "one", questions),
		                            ("q_add", 4, "one", questions), ("t_tokens", 2, "two", tasks), ("ledger_event", 2, "two", tasks),
		                            ("ledger_event", 5, "two", questions)):
			self.assertIn([event, n, str(self.folder(key) / name)], seen)

	def test_brief_of_the_selected_project(self):
		"""A new job that names no task gets its brief in the selected project."""
		self.run_kit("brief", "new-job", "--kind", "docs", env={"SESSION_MASTER_PROJECT_ID": "one"})
		self.assertEqual(len(list(self.one.rglob("*new-job*.md"))), 1)

	def test_message_names_the_first_target(self):
		"""Of several protected files that a command writes, the refusal names the first."""
		self.configure(messages={"blocked_protected": "refused: {file}"}, projects={"one": {"folder": "../one", "messages": {"blocked_protected": "refused: {file}"}}, "two": {"folder": "../two", "folders": {"tasks": "records"}}})
		one = self.folder("one")
		data = [{"hook_event_name": "PreToolUse", "session_id": "session-a", "cwd": str(self.home), "tool_name": "Bash",
		         "tool_input": {"command": f"perl -e 'unlink @ARGV' {one}/open-tasks.md {one}/open-questions.md"}}]
		env = {"SESSION_MASTER_PID": str(os.getpid()), "SESSION_MASTER_SESSION_ID": "session-a", "SESSION_MASTER_PROJECT_ID": "one"}
		text = json.loads(self.script("hooks.py", HOOKS.replace('"BLOCKED" in text.getvalue()', "text.getvalue()"),
		                              stdin=json.dumps(data), env=env).splitlines()[0])[0]
		self.assertIn("open-tasks.md", text)
		self.assertNotIn("open-questions.md", text)

	def test_list_named_by_a_variable(self):
		"""While a variable names a list, no list is called a former one."""
		self.configure(history=False)
		out = self.run_kit("t-status", "3", "doing: x", env={"MASTER_QUESTIONS_FILE": str(self.home / "docs/a.md")})
		self.assertNotIn("former list", out)

	def test_brief_task_of_another_project(self):
		"""An open task of a brief is reused only in its own project, whatever its label says."""
		probe = LOAD + """M._submod("ledger")
from smk.ledger import append
block = "### T9 | Title\\n- Source: brief\\n- Project: one\\n- Project ID: %s\\n"
print([append._brief_task_number([block % key], "Title", "one") for key in ("one", "two")])
"""
		self.assertEqual(self.script("probe.py", probe).splitlines()[-1], "[9, None]")

	def test_own_files_are_no_reason_to_ask_for_the_ledger(self):
		"""With "folders" moving the lists of the home, a file of its own at the former place does not count as a list."""
		self.configure(folders={"tasks": "docs/elsewhere"})
		(self.home / "docs/ledger.jsonl").unlink()
		for name in ("open-tasks.md", "open-questions.md"):
			(self.home / "docs" / name).write_text("my own notes\n")
		probe = LOAD + """M._submod("ledger")
from smk.ledger import places
places.lost_ledger = lambda: None	# the history copies would answer first
print(places.missing_ledger())
"""
		self.assertEqual(self.script("probe.py", probe).splitlines()[-1], "None")

	def test_written_words(self):
		"""Which words of a statement it writes: behind an assignment, a shell word or a path, `>>`, sed in place, the removing commands;
		options are no operands. How a wildcard names a file: `**` also stands for no folder, `.x*` for a hidden file, `[..]` for a letter."""
		probe = LOAD + """import json
from smk.session import guarded
print(json.dumps([sorted(guarded.written_words(*case)) for case in json.loads(sys.stdin.read())]))
guarded.HISTORY_DIRS, guarded._LIST_KEYS = set(), {"x/open-tasks.md"}
print(guarded._expands_to("a/**/b", "a/b"), guarded._expands_to("a/.git*", "a/.gitattributes"), guarded.protected_glob("x/open-task[s].md"))
"""
		cases = [((words,), found) for words, found in (
			(["X=1", "sed", "-i", "s", "f"], [3, 4]), (["{", "sed", "-i", "s", "f"], [3, 4]), (["/bin/sed", "-i", "s", "f"], [2, 3]),
			(["echo", "x", ">>", "f"], [3]), (["sed", "--in-place", "s", "f"], [2, 3]), (["tee", "-a", "f"], [2]))]
		cases += [((words, True), [len(words) - 1]) for words in (["unlink", "f"], ["truncate", "f"], ["touch", "f"], ["chmod", "f"])]
		out = self.script("probe.py", probe, stdin=json.dumps([case for case, _ in cases])).splitlines()
		self.assertEqual(json.loads(out[-2]), [found for _, found in cases])
		self.assertEqual(out[-1], "True True True")

	def test_which_files_are_lists_and_temps(self):
		"""A head quoted inside a longer line makes no list; only the temps of the list itself are removed; the excluded lists of a search
		are named from the root of the project, also when the search starts below it."""
		probe = LOAD + """import os, re, types
M._submod("ledger")
from smk.ledger import views
from smk.search import doc_search
os.chdir(sys.argv[2])
open("quote.md", "w").write("> " + views.HEADS["t"][0].strip() + "\\n\\n## Open\\n")
for name in ("open-tasks.md.tmp.1.2.3", "other.md.tmp.1.2.3", "open-tasks.md", "notes.md"):
	open(name, "w").write("x")
views._clean_temps(os.path.abspath("open-tasks.md"))
doc_search.COPY = types.SimpleNamespace(lead="sub/", rebase=lambda globs: globs)
doc_search.EXCLUDE, doc_search.LISTS = ("none/",), "^sub/open-tasks"
print(views.is_list("t", "quote.md"), os.path.exists("open-tasks.md.tmp.1.2.3"), os.path.exists("other.md.tmp.1.2.3"),
      doc_search.find_files(os.getcwd(), ["*.md"]))
"""
		folder = self.root / "state/probe"
		folder.mkdir()
		self.assertEqual(self.script("probe.py", probe, str(folder)).splitlines()[-1], "False False True ['notes.md', 'quote.md']")

	def test_guard_wildcard_spellings(self):
		"""Wildcards behind a launcher, after a quote that does not close and on a later line; a pattern of a search is text."""
		one = self.folder("one")
		found = self.blocked(*("%s rm %s/open-*.md" % (start, one) for start in ("env", "doas", "nohup", "exec", "command", "builtin", "time", "timeout 5")))
		self.assertEqual([command for command, hit in found.items() if not hit], [])
		found = self.blocked(f"cd {one} && grep -n 'open-*.md' rm-notes.txt")
		self.assertEqual([command for command, hit in found.items() if hit], [])
		self.configure(projects=None)
		found = self.blocked("sed -i s/a/b/ docs/open-*.md # don't", "ls\nsed -i s/a/b/ docs/open-*.md",
		                     *("%s sed -i s/a/b/ docs/open-*.md" % start for start in ("env", "doas", "nohup", "timeout 5")), project=None)
		self.assertEqual([command for command, hit in found.items() if not hit], [])

	def test_guard_statement_forms(self):
		"""The writing command behind a shell word, an assignment or a path, and each way of writing in place."""
		one = self.folder("one")
		found = self.blocked(f"for i in 1 2; do rm {one}/open-*.md; done", f"while true; do rm {one}/open-*.md; done",
		                     f"if false; then x; else rm {one}/open-*.md; fi", f"X=1 rm {one}/open-*.md", "{ rm %s/open-*.md; }" % one, f"/bin/rm {one}/open-*.md",
		                     *("%s %s/open-*.md" % (start, one) for start in ("unlink", "truncate -s 0", "touch", "chmod 600")),
		                     f"sed --in-place s/a/b/ {one}/open-*.md",
		                     f"rm {one}/**/open-tasks.md", f"rm {one}/history/.git*")
		self.assertEqual([command for command, hit in found.items() if not hit], [])
		self.configure(projects=None)
		found = self.blocked(*("sed %s s/a/b/ docs/open-*.md" % flag for flag in ("--in-place", "-Ei")), "cp x docs/open-t*.md -f", "mv x docs/open-t*.md",
		                     "echo x >> docs/open-t*.md", "sudo sed -i s/a/b/ docs/open-*.md", "sudo tee docs/open-*.md", "sudo cp x docs/open-t*.md",
		                     "true || sed -i s/a/b/ docs/open-*.md", "ls | tee docs/open-t*.md",
		                     *("%s sed -i s/a/b/ docs/open-*.md%s" % form for form in (("for i in 1; do", "; done"), ("while true; do", "; done"), ("if x; then y; else", "; fi"),
		                                                              ("X=1", ""), ("{", "; }"))), "/bin/sed -i s/a/b/ docs/open-*.md", project=None)
		self.assertEqual([command for command, hit in found.items() if not hit], [])
		found = self.blocked("tee /tmp/x < docs/open-t*.md", project=None)	# read, not written
		self.assertEqual([command for command, hit in found.items() if hit], [])
		found = self.blocked("echo x > ~/local/docs/open-t*.md", project=None)
		self.assertEqual([command for command, hit in found.items() if not hit], [])

	def test_guard(self):
		"""Agents write neither the lists nor the history copy of any project, with no protected_files of its own for it, also when the
		command names them with wildcards."""
		self.configure(projects={"one": {"folder": "../one", "protected_files": ["other.md"]}, "two": {"folder": "../two", "folders": {"tasks": "records"}}})
		names = ("open-tasks.md", "open-questions.md", "history/history-0001.jsonl", "history/history-0002.jsonl", "history/.gitattributes")
		for key in ("home", "one", "two"):
			found = self.blocked(*(self.folder(key) / name for name in names), project=key if key != "home" else None)
			self.assertEqual([path for path, hit in found.items() if not hit], [])
		one, two = self.folder("one"), self.folder("two")
		copy = one / "history/history-0001.jsonl"
		(one / "history/handover-1.md").write_text("kept")
		found = self.blocked(
			f"echo x >> {copy}", f"rm {copy}", f"rm -r {copy.parent}", f"mv {one}/open-questions.md x",
			f"rm {one}/history/*.jsonl", f"rm {one}/history/history-000?.jsonl", f"rm {one}/hist*/history-[^a]*", f"rm -r {one}/*", f"rm -r {one}/h*",
			f"rm {self.one}/**/*.jsonl", f"rm -r {self.one}/**", f"rm {one}/open-*.md", f"rm {one}/open-task[s].md", f"rm {one}/history/history-000[1].jsonl",
			f"sudo nice -n 5 rm {one}/open-*.md", f"if true; then rm {one}/open-*.md; fi", f"(rm {one}/open-*.md x)", f"mv {one}/open-*.md x", f"echo x | tee {one}/open-t*.md",
			f"echo x >{one}/open-t*.md", f"cd {one} && sed -i -e s/a/b/ *.md", f"true & rm {one}/open-*.md", f"sleep 1 & sed -i s/a/b/ {one}/open-*.md", f"eval rm {one}/open-*.md")
		found.update(self.blocked(f"cp a {two}/open-tasks.md", f"cd {two} && rm history/history-0*", f"sed -i s/a/b/ {two}/op?n-[t]asks.md", project="two"))
		found.update(self.blocked("rm docs/hist*/*.jsonl", "rm docs/*.md", project=None))	# of the home
		self.assertEqual([command for command, hit in found.items() if not hit], [])
		found = self.blocked(f"cat {copy} > {self.root}/x.txt", f"ls {one}/history/*.jsonl", f"rm {one}/history/handover-*.md", f"rm {one}/x/*.md",
		                     f"rm {self.one}/docs/*.md", f"rm {one}/history/*/*.jsonl",
		                     f"cd {one} && ls open-*.md 2>&1", f"rm {one}/x/*.md &>/dev/null", f"cd {one} && rm x.md 2>&1 & ls {one}/open-*.md", f"echo 'a & rm' {one}/open-*.md",
		                     one / "history/handover-1.md", one / "notes.md", *(f"cd {self.one} && {text}" for text in TEXTS), f"cd {one} && {TEXTS[-1]}")
		self.assertEqual([command for command, hit in found.items() if hit], [])


if __name__ == "__main__":
	unittest.main()
