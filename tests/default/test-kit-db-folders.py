"""The databases of a project lie in its .smk/db/ and its temporary files in .smk/tmp/: each project key opens its own, an explicit
setting or the environment wins, a project whose folder cannot be used falls back, and agents open the same databases as the master."""
import contextlib
import glob
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
tkit.load("master")	# puts the package smk of this checkout on the path
from smk.base import platform_compat as PC  # noqa: E402
from smk.project import folders, registry  # noqa: E402
from smk.search import paths  # noqa: E402

POSIX = os.name == "posix"
LOCKABLE = POSIX and os.geteuid() != 0	# a read-only folder stops this user


def write(path, text="x"):
	"""Write TEXT to PATH, creating its folders; returns the path."""
	path = Path(path)
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text)
	return path


class Case(unittest.TestCase):
	"""A temporary folder with a home and the projects `one` and `two`."""

	def setUp(self):
		"""Make the folders; the environment names no index."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		self.home, self.one, self.two, self.state = (self.root / n for n in ("home", "one", "two", "state"))
		for folder in (self.home, self.one, self.two, self.state):
			folder.mkdir()
		env = mock.patch.dict(os.environ)
		env.start()
		self.addCleanup(env.stop)
		for name in list(os.environ):
			if name.startswith(("SESSION_MASTER_", "CLAUDE_", "CODE_SEARCH")):
				del os.environ[name]

	def db(self, project):
		"""The database folder of PROJECT."""
		return str(project / ".smk" / "db")

	def lock(self, folder):
		"""Make FOLDER read-only until the test ends."""
		folder.chmod(0o500)
		self.addCleanup(folder.chmod, 0o700)


class Folders(Case):
	"""The one function that decides, and the temporary folders."""

	def test_database_folder(self):
		"""Made with its own .gitignore; a missing project is not created; a file or a link in its place gives the fallback."""
		self.assertEqual(folders.database_folder(str(self.one), "old"), self.db(self.one))
		self.assertEqual((self.one / ".smk" / ".gitignore").read_text(), "*\n")
		self.assertEqual(folders.database_folder(str(self.root / "gone"), "old"), "old")
		self.assertFalse((self.root / "gone").exists())
		write(self.two / ".smk")
		self.assertEqual(folders.database_folder(str(self.two), "old"), "old")
		if POSIX:
			(self.home / ".smk").mkdir()
			os.symlink(self.state, self.home / ".smk" / "db")
			self.assertEqual(folders.database_folder(str(self.home), "old"), "old")

	@unittest.skipUnless(LOCKABLE, "needs a folder that this user cannot write")
	def test_read_only_databases_in_a_path_with_pattern_characters(self):
		"""Brackets in the project path are no pattern: a read-only folder with databases is still found."""
		project = self.root / "a[1]"
		project.mkdir()
		write(Path(folders.project_db(str(project))) / "a.sqlite")
		self.lock(project / ".smk" / "db")
		self.assertEqual(folders.database_folder(str(project), "old"), self.db(project))

	@unittest.skipUnless(LOCKABLE, "needs a folder that this user cannot write")
	def test_read_only(self):
		"""A database folder that cannot be written, or a repository in which none can be made, gives the fallback."""
		folders.project_db(str(self.one))
		self.lock(self.one / ".smk" / "db")
		self.assertEqual(folders.database_folder(str(self.one), "old"), "old")
		self.lock(self.two)
		self.assertEqual(folders.database_folder(str(self.two), "old"), "old")

	def test_index_folder(self):
		"""The environment wins; a git worktree shares the folder of its main checkout; else the old place in the state folder."""
		self.assertEqual(folders.index_folder(str(self.one), str(self.state)), self.db(self.one))
		write(self.two / ".git", "gitdir: %s/.git/worktrees/w\n" % self.one.as_posix())
		self.assertEqual(folders.index_folder(str(self.two), str(self.state)), self.db(self.one))
		self.assertEqual(folders.index_folder(str(self.root / "gone"), str(self.state)), str(self.state / "rag"))
		os.environ["SESSION_MASTER_RAG_DIR"] = "/named"
		self.assertEqual(folders.index_folder(str(self.one), str(self.state)), "/named")

	def test_temp_folder(self):
		"""Without a folder of its own in .smk/tmp, else in the system temp folder; a named folder is kept."""
		made = Path(folders.temp_folder(str(self.one), "check"))
		self.assertEqual(made.parent, self.one / ".smk" / "tmp")
		named = Path(folders.temp_folder(str(self.one), "check", dir=str(self.state)))
		self.assertEqual(named.parent, self.state)
		system = Path(tempfile.gettempdir()).resolve()
		for project in (self.root / "gone", self.two):
			if project == self.two:
				write(self.two / ".smk")
			made = Path(folders.temp_folder(str(project), "check"))
			self.addCleanup(made.rmdir)
			self.assertEqual(made.parent.resolve(), system)
		self.assertFalse((self.root / "gone").exists())


class Dry(Case):
	"""A dry run uses the folders that exist and makes none."""

	def test_existing_folders_only(self):
		"""Nothing is made in a project, not even the .gitignore; an existing folder is used, a link in its place is not."""
		with mock.patch.object(folders, "MAKE", False):
			self.assertEqual(folders.database_folder(str(self.one), "old"), "old")
			self.assertFalse((self.one / ".smk").exists())
			(self.one / ".smk" / "db").mkdir(parents=True)
			self.assertEqual(folders.database_folder(str(self.one), "old"), self.db(self.one))
			self.assertEqual(sorted(os.listdir(self.one / ".smk")), ["db"])
			if POSIX:
				(self.two / ".smk").mkdir()
				os.symlink(self.state, self.two / ".smk" / "db")
				self.assertEqual(folders.database_folder(str(self.two), "old"), "old")


class JobsAndHelpers(Case):
	"""The temporary folder of a job, the clean-up of it, and where a helper AI CLI runs."""

	def test_job_temp_name(self):
		"""The job name while a socket fits below it, else a short stable name, also when nothing fits."""
		long = "t1428-" + "x" * 60
		short = folders.short_job_name(long)
		self.assertEqual((len(short), short), (8, folders.short_job_name(long)))
		limit = 108 if sys.platform.startswith("linux") else 104
		place = "/" + "p" * (limit - 32 - 3 - len("job"))
		if os.name == "nt":
			self.assertEqual(folders.job_temp_name(place, long), long)
			return
		self.assertEqual(folders.job_temp_name(place, "job"), "job")	# the longest path that fits, with its closing zero
		self.assertEqual(folders.job_temp_name(place + "pp", "job"), "job")	# nothing shorter to take
		self.assertEqual(folders.job_temp_name(place + "p", long), short)
		self.assertEqual(folders.job_temp_name("/" + "p" * 200, long), short)
		nine, place = "j" * 9, "/" + "p" * (limit - 44)	# the last path that leaves room, then one byte more
		self.assertEqual([folders.job_temp_name(p, nine) for p in (place, place + "p")], [nine, folders.short_job_name(nine)])

	@unittest.skipUnless(POSIX, "file names are bytes")
	def test_job_name_in_bytes(self):
		"""The socket limit counts the bytes of the path; a job name with an undecodable byte has a name too."""
		limit = PC.socket_path_limit()
		place = "/" + "\u00e9" * 20 + "p" * (limit - 32 - 2 - 40 - len("job-123456"))
		job = "job-123456"
		self.assertEqual(len(os.fsencode(os.path.join(place, job))), limit - 32)	# one byte too long, fewer characters
		self.assertEqual(folders.job_temp_name(place, job), folders.short_job_name(job))
		self.assertEqual(folders.job_temp_name(place[:-1], job), job)
		odd = "job-\udcff"
		self.assertRegex(folders.short_job_name(odd), "^[0-9a-f]{8}$")
		self.assertEqual(folders.job_temp_name("/p", odd), odd)

	def test_platforms(self):
		"""The socket limit and the shared temporary folder of each system."""
		got = []
		for name in ("linux", "darwin", "win32"):
			with mock.patch.object(PC, "PLATFORM", name), mock.patch.dict(os.environ, LOCALAPPDATA="local"):
				got.append((PC.socket_path_limit(), PC.system_temp()))
		self.assertEqual(got, [(108, "/tmp"), (104, "/tmp"), (None, os.path.join("local", "Temp"))])

	@unittest.skipUnless(POSIX, "Unix sockets")
	def test_socket_below_a_long_job(self):
		"""Python's multiprocessing can listen on a socket below the folder of a job with a long name."""
		with tempfile.TemporaryDirectory(dir="/tmp") as top:
			place = folders.project_temp(top)
			temp = os.path.join(place, folders.job_temp_name(place, "job-" + "x" * 60))
			os.mkdir(temp)
			code = "from multiprocessing.connection import Listener\nListener(family='AF_UNIX').close()\n"
			r = subprocess.run([sys.executable, "-I", "-c", code], env=dict(os.environ, TMPDIR=temp), capture_output=True, text=True, timeout=60)
			self.assertEqual((r.returncode, r.stderr), (0, ""))

	def test_clean_up_knows_short_names(self):
		"""The folder of a running job with a short name stays whole, that of a closed one is removed."""
		master = tkit.load("master")
		files = master._submod("maintenance_files")
		running, closed = "run-" + "r" * 60, "old-" + "c" * 60
		made = {job: write(Path(folders.project_temp(str(self.home))) / folders.short_job_name(job) / "f") for job in (running, closed)}
		os.utime(made[running], (0, 0))	# old, and still the running job's
		rows = {"PROJECTS": None, "PROJECT": str(self.home)}
		with mock.patch.multiple(files.home, **rows), mock.patch.object(files, "_jobs", lambda now: ({running: time.time() + 100 * files.PROJECT_TEMP_S}, {closed})):
			for later in (1, 10 * files.PROJECT_TEMP_S):	# fresh files go only as a closed job's; in days only a running job's stay
				files._project_temps(False, time.time() + later, time.monotonic() + 60)
				self.assertEqual([made[job].exists() for job in (running, closed)], [True, False])

	def test_temporary_files_live_14_days(self):
		"""A file 13 days old stays, one 15 days old goes."""
		files = tkit.load("master")._submod("maintenance_files")
		made = write(Path(folders.project_temp(str(self.home))) / "left")
		with mock.patch.multiple(files.home, PROJECTS=None, PROJECT=str(self.home)), mock.patch.object(files, "_jobs", lambda now: ({}, set())):
			for days, stays in ((13, True), (15, False)):
				files._project_temps(False, time.time() + days * 86400, time.monotonic() + 60)
				self.assertEqual(made.exists(), stays, days)

	def test_helper_runs_outside_every_repository(self):
		"""Also for a caller whose TMPDIR lies in a project, as an agent's does."""
		from smk.search import helper_llm
		temp = self.one / ".smk" / "tmp" / "job"
		temp.mkdir(parents=True)
		seen = []

		def popen(argv, **kw):
			"""Record the working folder and fail the start."""
			seen.append(Path(kw["cwd"]).resolve())
			raise OSError("no start")

		for base, outside in ((str(temp), False), (str(self.state), True)):
			with mock.patch.object(tempfile, "tempdir", base), mock.patch.object(helper_llm, "cli_path", lambda name: "x"), \
			     mock.patch.object(helper_llm.subprocess, "Popen", popen), self.assertRaises(helper_llm.HelperError):
				helper_llm.cli_chat("claude", "hi", model="m")
			if outside:
				self.assertEqual(seen[-1].parent, self.state)	# the system's own temp folder is kept
			else:
				self.assertNotIn(".smk", seen[-1].parts)

	@unittest.skipUnless(LOCKABLE, "needs a folder that this user cannot write")
	def test_read_only_databases_are_still_used(self):
		"""A process that may only read .smk/db keeps to the databases in it."""
		write(Path(folders.project_db(str(self.one))) / "a.sqlite")
		self.lock(self.one / ".smk" / "db")
		self.lock(self.one / ".smk")
		self.assertEqual(folders.database_folder(str(self.one), "old"), self.db(self.one))


class Keys(Case):
	"""Every project key has the index of its own repository."""

	def registry(self, rag=None):
		"""The registry of the home with the projects one and two."""
		config = {"projects": {"one": {"folder": "../one"}, "two": {"folder": "../two"}}}
		return registry.Registry(str(self.home), str(self.state), config, rag)

	def test_each_key(self):
		"""Home and each project open their own .smk/db."""
		r = self.registry()
		for key, folder in (("home", self.home), ("one", self.one), ("two", self.two)):
			self.assertEqual(r.index(key), self.db(folder))
			self.assertEqual(paths.indexes(str(self.home), {}, r.rag, r, key),
			                 {"code": os.path.join(self.db(folder), "code.sqlite"), "doc": os.path.join(self.db(folder), "docs.sqlite")})

	def test_named_index_wins(self):
		"""An index folder named by the environment holds every index, as before."""
		named = str(self.root / "named")
		r = self.registry(named)
		self.assertEqual(r.index("home"), named)
		self.assertEqual(r.index("one"), os.path.join(named, "projects", "one"))
		self.assertFalse((self.one / ".smk").exists())

	def test_fallback(self):
		"""A missing project, and one whose .smk cannot be used, keep the old place."""
		r = self.registry()
		shutil.rmtree(self.one)
		write(self.two / ".smk")
		self.assertEqual(r.index("one"), str(self.state / "rag" / "projects" / "one"))
		self.assertEqual(r.index("two"), str(self.state / "rag" / "projects" / "two"))
		self.assertFalse(self.one.exists())
		write(self.home / ".smk")
		self.assertEqual(r.index("home"), str(self.state / "rag"))

	def test_worktrees(self):
		"""In a git worktree the home's indexes and the embedding cache are those of the main checkout; an added project keeps its own."""
		for folder in (self.home, self.two):
			write(folder / ".git", "gitdir: %s/.git/worktrees/w\n" % self.one.as_posix())
		r = self.registry()
		self.assertEqual(r.index("home"), self.db(self.one))
		self.assertEqual(r.index("two"), self.db(self.two))
		self.assertEqual(paths.embedding(str(self.home), {}, str(self.state)), os.path.join(self.db(self.one), "helper-embed.sqlite"))

	def test_embedding_cache(self):
		"""The embedding cache lies beside the indexes of the home; a configured file wins."""
		home, state = str(self.home), str(self.state)
		self.assertEqual(paths.embedding(home, {}, state), os.path.join(self.db(self.home), "helper-embed.sqlite"))
		config = {"helper_llm": {"embed_db": "cache/e.sqlite"}}
		self.assertEqual(paths.embedding(str(self.two), config, state), str(self.two / "cache" / "e.sqlite"))
		self.assertFalse((self.two / ".smk").exists())
		write(self.one / ".smk")
		self.assertEqual(paths.embedding(str(self.one), {}, state), os.path.join(state, "helper-embed.sqlite"))


# Run in the installed kit: loads master.py and prints what the code after it prints.
LOAD = """import json, os, sys
kit = os.path.join(os.getcwd(), "session-master-kit")
sys.path.insert(0, kit)
import importlib.util
spec = importlib.util.spec_from_file_location("master", os.path.join(kit, "master.py"))
m = importlib.util.module_from_spec(spec)
sys.modules["master"] = m
spec.loader.exec_module(m)
"""

FAKE = """#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
kit = os.environ["FAKE_KIT"]
seen = {k: os.environ.get(k) for k in ("TMPDIR", "TMP", "TEMP", "SESSION_MASTER_RAG_DIR")}
for key in os.environ["FAKE_PROJECTS"].split():
	args = ["--project", key] if key != "-" else []
	for tool, words in (("code-search.py", ["def", "only_" + ("home" if key == "-" else key)]), ("doc-search.py", ["q", "note"])):
		subprocess.run([sys.executable, "-I", os.path.join(kit, tool), "index", *args], check=True, capture_output=True)
		seen[tool + " " + key] = subprocess.run([sys.executable, "-I", os.path.join(kit, tool), *words, *args], check=True, capture_output=True, text=True).stdout
pathlib.Path(os.environ["FAKE_OUT"]).write_text(json.dumps(seen))
print("session id: 12ab3456-1234-4567-89ab-0123456789ab")
"""


class Installed(Case):
	"""The kit installed in the home, run as commands."""

	def setUp(self):
		"""Install the kit; every project has a symbol and a note that name it."""
		super().setUp()
		self.kit = self.home / "session-master-kit"
		tkit.copy_kit(self.kit)
		for folder in (self.home, self.one, self.two):
			write(folder / (folder.name + ".py"), "def only_%s():\n\tpass\n" % folder.name)
			write(folder / "docs" / "note.md", "# Note of %s\n\nnote %s\n" % (folder.name, folder.name))
		self.env = dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(self.home), SESSION_MASTER_DIR=str(self.state), MASTER_NO_CAFFEINE="1",
		                MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", SESSION_MASTER_SERVER="off", PYTHONDONTWRITEBYTECODE="1")
		for name in ("MASTER_QUESTIONS_FILE", "MASTER_TASKS_FILE"):	# the runners set them: a ledger the environment names keeps the state folder
			self.env.pop(name, None)

	def configure(self, **config):
		"""Write the home configuration."""
		(self.kit / "session-master-config.json").write_text(json.dumps(config))

	def projects(self):
		"""Register one and two."""
		self.configure(projects={"one": {"folder": "../one"}, "two": {"folder": "../two"}})

	def kit_run(self, script, *args, stdin=None, env=None):
		"""Run a command of the installed kit; returns its output."""
		code, out, err = tkit.run_script(self.kit / script, *args, env=dict(self.env, **(env or {})), cwd=str(self.home), stdin=stdin)
		self.assertEqual(code, 0, out + err)
		return out

	def python(self, body, env=None):
		"""Run BODY after LOAD in the installed kit; returns the JSON it prints last."""
		return json.loads(self.kit_run("probe.py", env=env) if body is None else self.script(body, env).splitlines()[-1])

	def script(self, body, env=None):
		"""Run BODY after LOAD; returns the output."""
		(self.kit / "probe.py").write_text(LOAD + body)
		return self.kit_run("probe.py", env=env)

	def test_metric_names(self):
		"""Without a registry the recorded search and the panel name the index of the project alike."""
		self.kit_run("code-search.py", "index")
		self.kit_run("code-search.py", "def", "only_home")
		rows = [json.loads(line) for line in (self.state / "sqlite-metrics.jsonl").read_text().splitlines()]
		self.assertEqual({r["db"] for r in rows}, {"code.sqlite"})
		found = self.python('''s = m._submod("dashboard")._collect_sqlite_stats()
print(json.dumps([[d["name"], d["path"], d["query_count"]] for d in s["dbs"] if d["name"].endswith("code.sqlite")] + s["missing_projects"]))''')
		self.assertEqual(found, [["code.sqlite", os.path.join(self.db(self.home), "code.sqlite"), len(rows)]])

	def test_panel_of_all_projects(self):
		"""The panel lists the indexes of every project with its key and names a missing repository without an error."""
		self.projects()
		for tool in ("code-search.py", "doc-search.py"):
			self.kit_run(tool, "index", "--project", "all")
		(self.state / "rag").mkdir()	# a file left in the old place has the same panel name as the home's index
		sqlite3.connect(self.state / "rag" / "code.sqlite").execute("create table old(x)").connection.close()
		body = '''d = m._submod("dashboard")
a, b = d._collect_sqlite_stats(), d._collect_sqlite_stats(project_id="one")
print(json.dumps([{x["path"]: x["project_id"] for x in a["dbs"] if x["name"].endswith(("code.sqlite", "docs.sqlite"))},
                  a["missing_projects"], b["missing_projects"]]))'''
		found, missing, _ = self.python(body)
		want = {os.path.join(self.db(f), n): k for k, f in (("home", self.home), ("one", self.one), ("two", self.two))
		        for n in ("code.sqlite", "docs.sqlite")}
		self.assertEqual((found, missing), (want, []))
		shutil.rmtree(self.two)
		found, missing, one = self.python(body)
		self.assertEqual((sorted(set(found.values())), missing, one), (["home", "one"], ["two"], []))
		self.assertIn("'Project folder missing: ' + (q().missing_projects", (self.kit / "assets" / "v2" / "index.html").read_text(encoding="utf-8"))

	def test_maintenance(self):
		"""The daily checks find the databases of every project; a damaged home index in .smk/db may be replaced."""
		self.projects()
		for tool in ("code-search.py", "doc-search.py"):
			self.kit_run(tool, "index", "--project", "all")
		body = 'print(json.dumps(m._submod("maintenance").databases()))'
		found = self.python(body)
		for folder in (self.home, self.one, self.two):
			self.assertIn(os.path.join(self.db(folder), "code.sqlite"), found)
		self.configure()
		self.assertIn(os.path.join(self.db(self.home), "docs.sqlite"), self.python(body))
		damaged = write(Path(self.db(self.home)) / "docs.sqlite", "not a database " * 100)
		for name in ("-wal", "-shm"):
			Path(str(damaged) + name).unlink(missing_ok=True)
		self.assertIsNone(self.python('''x = m._submod("maintenance_indexes")
(path, (script, link)), = [r for r in x.search_indexes().items() if r[1][0] == "doc-search.py"]
print(json.dumps(x._not_ours(path, link, script)))'''))

	def test_dry_run_of_the_maintenance(self):
		"""A dry run changes nothing in any project, registered or not; the run after it makes the folders as before."""
		self.projects()
		trees = lambda: sorted(str(p) for top in (self.one, self.two, self.home / ".smk", self.home / "docs") for p in top.rglob("*"))
		before = trees()
		self.assertIn("dry run: nothing changed", self.kit_run("master.py", "maintenance", "--dry-run"))
		self.assertEqual(trees(), before)
		self.assertEqual(self.python('''m._submod("maintenance").cli(["--dry-run"], out=lambda line: None)
print(json.dumps(m.PROJECTS.index("one")))'''), self.db(self.one))	# the process makes folders again after it

	def test_maintenance_of_a_worktree(self):
		"""The damaged index of a worktree home, in the main checkout, may be replaced."""
		self.configure()
		write(self.home / ".git", "gitdir: %s/.git/worktrees/w\n" % self.one.as_posix())
		self.kit_run("doc-search.py", "index")
		damaged = write(Path(self.db(self.one)) / "docs.sqlite", "not a database " * 100)
		self.assertIsNone(self.python('''x = m._submod("maintenance_indexes")
(path, (script, link)), = [r for r in x.search_indexes().items() if r[1][0] == "doc-search.py"]
assert ".smk" in path
print(json.dumps(x._not_ours(path, link, script)))'''))
		self.assertTrue(damaged.is_file())

	def test_notice_and_embedding_cache(self):
		"""The session notice names the indexes of the project; the cache without a named file lies in the home."""
		self.configure()
		for tool in ("code-search.py", "doc-search.py"):
			self.kit_run(tool, "index")
		out = self.kit_run("main-context-hook.py", stdin=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": str(self.home),
		                                                             "prompt": "go"}))
		self.assertIn(os.path.join(self.db(self.home), "docs.sqlite").replace("\\", "\\\\"), out)
		self.script('''from smk.search import helper_llm
os.chdir(m.STATE)
helper_llm._embed_db(m.STATE).close()''')
		self.assertTrue((Path(self.db(self.home)) / "helper-embed.sqlite").is_file())

	def test_consolidation_reads_the_project_index(self):
		"""The consolidation scan reads the docs index of the project."""
		self.configure()
		self.kit_run("doc-search.py", "index")
		files = self.script('''from smk.search import doc_consolidate
print(json.dumps(doc_consolidate.scan(m.PROJECT, {}, m.STATE).get("files")))''').splitlines()[-1]
		self.assertGreater(int(files), 0)

	def test_ledger(self):
		"""The database of the ledger lies in .smk/db of the home and is rebuilt with the same entries when deleted; a ledger that the
		environment names, and a home without a usable .smk, keep the state folder."""
		self.configure()
		self.kit_run("master.py", "t-add", "--title", "first", "text")
		made = glob.glob(os.path.join(self.db(self.home), "*.sqlite"))
		self.assertEqual(len(made), 1)
		self.assertFalse((self.state / "ledger-store").exists())
		for path in glob.glob(made[0] + "*"):
			os.unlink(path)
		self.kit_run("master.py", "t-add", "--title", "second", "text")
		with contextlib.closing(sqlite3.connect(made[0])) as db:
			saved = [row[0] for row in db.execute("select raw from events order by n")]
		text = (self.home / "docs").glob("**/*ledger*.jsonl")
		self.assertEqual(len(saved), sum(len(p.read_bytes().splitlines()) for p in text))
		before = self.kit_run("master.py", "t-list")
		self.assertIn("first", before)
		self.assertIn("second", before)
		write(self.root / "other.jsonl", "")
		self.kit_run("master.py", "t-add", "--title", "other", "text", env={"MASTER_LEDGER_FILE": str(self.root / "other.jsonl")})
		self.assertEqual(glob.glob(os.path.join(self.db(self.home), "*.sqlite")), made)
		self.assertEqual(len(glob.glob(str(self.state / "ledger-store" / "*.sqlite"))), 1)
		shutil.rmtree(self.home / ".smk")
		write(self.home / ".smk")
		self.kit_run("master.py", "t-add", "--title", "third", "text")
		self.assertEqual(len(glob.glob(str(self.state / "ledger-store" / "*.sqlite"))), 2)

	def earlier(self):
		"""A ledger with one file claim whose database lies in the state folder, as the kit before .smk/db left it: (old, new) paths."""
		self.configure()
		self.kit_run("master.py", "t-add", "--title", "first", "text")
		self.script('''from smk.ledger import database
with m._submod("ledger").claims_transaction(5) as con:
	database.write_claims(con, {"a.py": {"owner": "master"}})''')
		made, = glob.glob(os.path.join(self.db(self.home), "*.sqlite"))
		old = self.state / "ledger-store" / os.path.basename(made)
		old.parent.mkdir()
		os.replace(made, old)
		return old, Path(made)

	CLAIMS = 'print(json.dumps(sorted(m._submod("ledger").file_claims())))'

	def test_claims_are_carried_over_once(self):
		"""The first use copies the earlier database, which stays as it is; a database deleted afterwards is not copied again."""
		old, new = self.earlier()
		data = old.read_bytes()
		self.assertEqual(self.python(self.CLAIMS), ["a.py"])
		self.assertTrue(new.is_file())
		self.assertEqual(old.read_bytes(), data)
		self.assertEqual(sorted(p.name for p in old.parent.iterdir()), [old.name, old.name + ".carried"])
		self.assertEqual(glob.glob(str(new) + ".new-*"), [])
		new.unlink()
		self.assertEqual(self.python(self.CLAIMS), [])

	def test_nothing_to_carry(self):
		"""Without an earlier database there is no copy, no line about one and no marker; beside an existing database none is copied."""
		self.configure()
		(self.kit / "probe.py").write_text(LOAD + self.CLAIMS)
		code, out, err = tkit.run_script(self.kit / "probe.py", env=self.env, cwd=str(self.home))
		self.assertEqual((code, out.split(), err), (0, ["[]"], ""))
		self.assertFalse((self.state / "ledger-store").exists())
		self.kit_run("master.py", "t-add", "--title", "first", "text")
		made, = glob.glob(os.path.join(self.db(self.home), "*.sqlite"))
		old = self.state / "ledger-store" / os.path.basename(made)
		old.parent.mkdir()
		self.assertEqual(self.python(self.CLAIMS), [])
		self.assertEqual(list(old.parent.iterdir()), [])
		sqlite3.connect(old).execute("create table left_over(x)").connection.close()
		self.assertEqual(self.python(self.CLAIMS), [])
		self.assertEqual(sorted(x.name for x in old.parent.iterdir()), [old.name, old.name + ".carried"])
		marker = Path(str(old) + ".carried")
		os.utime(marker, (0, 0))
		self.assertEqual(self.python(self.CLAIMS), [])
		self.assertEqual(marker.stat().st_mtime, 0)	# written once, not at every use

	def test_claims_carried_by_two_processes(self):
		"""The database that another process made during the copy is kept, with and without hard links."""
		old, new = self.earlier()
		for error in ("FileExistsError()", "OSError(1, 'no hard links')"):
			(old.parent / (old.name + ".carried")).unlink(missing_ok=True)
			new.unlink(missing_ok=True)
			used = self.script('''def other(*a):
	with open(%r, "wb") as f:
		f.write(b"other")
	raise %s
os.link = other
m._submod("ledger")
from smk.ledger import places, store
print(store._database_for(places.ledger_path()))''' % (str(new), error)).strip()
			self.assertEqual(used, str(new), error)	# not the earlier one: the claims would be split
			self.assertEqual(new.read_bytes(), b"other", error)
			self.assertEqual(glob.glob(str(new) + ".new-*"), [])

	def test_claims_carried_without_hard_links(self):
		"""On a file system without hard links the copy is renamed into place."""
		self.earlier()
		self.assertEqual(self.python('''def none(*a):
	raise OSError(1, "no hard links")
os.link = none
''' + self.CLAIMS), ["a.py"])

	def test_claims_when_the_copy_cannot_be_published(self):
		"""No hard link and no rename: the earlier database stays in use."""
		old, new = self.earlier()
		self.assertEqual(self.python('''def none(*a):
	raise OSError(1, "refused")
os.link = os.rename = none
''' + self.CLAIMS), ["a.py"])
		self.assertFalse(new.exists())
		self.assertEqual([x.name for x in old.parent.iterdir()], [old.name])

	def released_stays_released(self, new):
		"""Release the claims, delete the new database: they do not come back from the earlier one."""
		self.script('''from smk.ledger import database
with m._submod("ledger").claims_transaction(5) as con:
	database.write_claims(con, {})''')
		new.unlink()
		self.assertEqual(self.python(self.CLAIMS), [])

	def test_marker_missing_after_a_kill(self):
		"""A process ended between the link and the marker: the next use writes the marker, a dry run does not."""
		old, new = self.earlier()
		(self.kit / "probe.py").write_text(LOAD + '''link = os.link
def ended(*a):
	link(*a)
	os._exit(0)
os.link = ended
''' + self.CLAIMS)
		self.kit_run("probe.py")
		marker = Path(str(old) + ".carried")
		self.assertEqual((new.is_file(), marker.exists()), (True, False))
		self.assertEqual(self.python('''from smk.project import folders
folders.MAKE = False
''' + self.CLAIMS), ["a.py"])
		self.assertFalse(marker.exists())
		self.assertEqual(self.python(self.CLAIMS), ["a.py"])
		self.assertTrue(marker.is_file())
		self.released_stays_released(new)

	def test_no_marker_in_the_state_folder_alone(self):
		"""While the ledger database lies in the state folder it is no earlier one: no marker, so it is carried over later."""
		self.configure()
		write(self.home / ".smk")
		self.kit_run("master.py", "t-add", "--title", "first", "text")
		self.kit_run("master.py", "t-add", "--title", "second", "text")
		self.assertEqual(glob.glob(str(self.state / "ledger-store" / "*.carried")), [])

	@unittest.skipUnless(LOCKABLE, "needs a folder that this user cannot write")
	def test_marker_missing_after_a_read_only_state_folder(self):
		"""A first use that cannot write the marker works on the new database, and a later one writes the marker."""
		old, new = self.earlier()
		old.parent.chmod(0o500)
		self.addCleanup(old.parent.chmod, 0o700)
		self.assertEqual(self.python(self.CLAIMS), ["a.py"])
		old.parent.chmod(0o700)
		self.released_stays_released(new)

	def test_damaged_earlier_database(self):
		"""One line, an empty start, no failure: for a file that is no database and for one with a damaged page."""
		old, new = self.earlier()
		data = old.read_bytes()
		size = int.from_bytes(data[16:18], "big")
		for bad in (b"not a database " * 100, data[:size] + b"\x00" * (len(data) - size)):
			old.write_bytes(bad)
			new.unlink(missing_ok=True)
			(self.kit / "probe.py").write_text(LOAD + self.CLAIMS + "\n" + self.CLAIMS)
			code, out, err = tkit.run_script(self.kit / "probe.py", env=self.env, cwd=str(self.home))
			self.assertEqual((code, out.split()), (0, ["[]", "[]"]), err)
			self.assertEqual(err.count("starting without its file claims"), 1, err)
			self.assertEqual(glob.glob(str(new) + "*"), [])

	def test_earlier_database_with_a_hot_journal(self):
		"""A database that could be read only by writing to it counts as unreadable: it and its journal stay as they are."""
		old, new = self.earlier()
		code = """import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("pragma cache_size=1")
db.execute("begin immediate")
for n in range(200):
	db.execute("insert into claims values(?, ?)", (str(n), "x" * 2000))
os._exit(0)
"""
		subprocess.run([sys.executable, "-I", "-c", code, str(old)], check=True, timeout=60)
		journal = Path(str(old) + "-journal")
		before = old.read_bytes(), journal.read_bytes()
		self.assertEqual(self.python(self.CLAIMS), [])
		self.assertEqual((old.read_bytes(), journal.read_bytes()), before)

	def test_dry_run_copies_nothing(self):
		"""A dry run reads the earlier database and leaves both places as they are."""
		old, new = self.earlier()
		self.assertEqual(self.python('''from smk.project import folders
folders.MAKE = False
''' + self.CLAIMS), ["a.py"])
		self.assertEqual((new.exists(), (old.parent / (old.name + ".carried")).exists()), (False, False))

	@unittest.skipUnless(LOCKABLE, "needs a folder that this user cannot write")
	def test_claims_of_a_reader_that_cannot_copy(self):
		"""A .smk/db that holds other databases and cannot be written: the earlier database is read."""
		old, new = self.earlier()
		write(Path(self.db(self.home)) / "code.sqlite", "")
		self.lock(Path(self.db(self.home)))
		self.assertEqual(self.python(self.CLAIMS), ["a.py"])
		self.assertFalse(new.exists())

	@unittest.skipUnless(LOCKABLE, "needs a folder that this user cannot write")
	def test_claims_when_the_marker_cannot_be_written(self):
		"""A state folder that cannot take the marker: no failure, the new database with the claims is used."""
		old, new = self.earlier()
		self.lock(old.parent)
		self.assertEqual(self.python('''m._submod("ledger")
from smk.ledger import places, store
print(json.dumps([store._database_for(places.ledger_path()), sorted(m._submod("ledger").file_claims())]))'''), [str(new), ["a.py"]])

	@unittest.skipUnless(LOCKABLE, "needs a folder that this user cannot write")
	def test_read_only_ledger_and_search(self):
		"""A reader without write access sees the claims and searches the index in .smk/db; a claim it cannot write fails."""
		self.configure()
		self.kit_run("master.py", "t-add", "--title", "first", "text")
		self.kit_run("code-search.py", "index")
		self.script('''from smk.ledger import database
with m._submod("ledger").claims_transaction(5) as con:
	database.write_claims(con, {"a.py": {"owner": "master"}})''')
		db = Path(self.db(self.home))
		for path in db.glob("*"):
			path.chmod(0o400)
			self.addCleanup(path.chmod, 0o600)
		self.lock(db)
		body = '''ledger = m._submod("ledger")
try:
	with ledger.claims_transaction(1) as con:
		con.execute("DELETE FROM claims")
	failed = None
except Exception as ex:
	failed = type(ex).__name__
print(json.dumps([sorted(ledger.file_claims()), failed]))'''
		self.assertEqual(json.loads(self.script(body).splitlines()[-1]), [["a.py"], "OperationalError"])
		self.assertIn("only_home()", self.kit_run("code-search.py", "def", "only_home"))
		self.assertFalse((self.state / "rag").exists())
		self.assertFalse((self.state / "ledger-store").exists())

	def agent(self, keys, key=None, env=None, job="job"):
		"""Run a fake agent job; returns what it saw: its variables and, per key of KEYS, the answers of its searches."""
		bin_dir = self.root / "bin"
		fake = write(bin_dir / "codex", FAKE)
		fake.chmod(0o755)
		write(bin_dir / "git", "#!/bin/sh\nexit 0\n").chmod(0o755)
		brief = write(self.root / "brief.md", "Do the job.\n")
		out = self.root / "seen.json"
		full = {"PATH": str(bin_dir) + os.pathsep + str(Path(sys.executable).parent) + os.pathsep + os.defpath, "FAKE_KIT": str(self.kit),
		        "FAKE_PROJECTS": keys, "FAKE_OUT": str(out), **({"SESSION_MASTER_PROJECT_ID": key} if key else {}), **(env or {})}
		self.kit_run("master.py", "agent-run", job, str(brief), "--provider", "gpt", env=full)
		return json.loads(out.read_text())

	@unittest.skipUnless(POSIX, "the fake agent is a script")
	def test_agent_searches_every_project(self):
		"""With a registry an agent gets no index folder: it opens each project's own databases, and its temporary folder is in the
		project of its job."""
		self.projects()
		seen = self.agent("home one two", key="one")
		temp = str(self.one / ".smk" / "tmp" / "job")
		self.assertEqual([seen[k] for k in ("TMPDIR", "TMP", "TEMP", "SESSION_MASTER_RAG_DIR")], [temp, temp, temp, None])
		self.assertTrue(os.path.isdir(temp))
		for key, folder in (("home", self.home), ("one", self.one), ("two", self.two)):
			self.assertIn("only_%s()" % key, seen["code-search.py " + key])
			self.assertIn("Note of %s" % key, seen["doc-search.py " + key])
			self.assertTrue((folder / ".smk" / "db" / "code.sqlite").is_file())
			self.assertTrue((folder / ".smk" / "db" / "docs.sqlite").is_file())
		self.assertFalse((self.state / "rag").exists())

	@unittest.skipUnless(POSIX, "the fake agent is a script")
	def test_agent_with_a_named_index(self):
		"""An index folder named by the user reaches the agent as an absolute path: the agent works in another folder."""
		self.projects()
		self.assertEqual(self.agent("", env={"SESSION_MASTER_RAG_DIR": "named"})["SESSION_MASTER_RAG_DIR"], str(self.home / "named"))

	@unittest.skipUnless(POSIX, "the fake agent is a script")
	def test_agent_without_a_registry(self):
		"""Without a registry the agent gets the index folder of the project."""
		self.configure()
		seen = self.agent("-")
		self.assertEqual(seen["SESSION_MASTER_RAG_DIR"], self.db(self.home))
		self.assertEqual(seen["TMPDIR"], str(self.home / ".smk" / "tmp" / "job"))

	@unittest.skipUnless(POSIX, "the fake agent is a script")
	def test_agent_with_a_long_job_name(self):
		"""The temporary folder of a job whose name leaves no room for a socket has the short name."""
		self.configure()
		job = "job-" + "x" * 90
		self.assertEqual(self.agent("-", job=job)["TMPDIR"], str(self.home / ".smk" / "tmp" / folders.short_job_name(job)))

	@unittest.skipUnless(POSIX, "the fake agent is a script")
	def test_agent_without_a_usable_folder(self):
		"""When .smk cannot be used the agent keeps the temporary folder it was given."""
		self.configure()
		write(self.home / ".smk")
		seen = self.agent("", env={"TMPDIR": str(self.state)})
		self.assertEqual((seen["TMPDIR"], seen["SESSION_MASTER_RAG_DIR"]), (str(self.state), str(self.state / "rag")))


@unittest.skipUnless(POSIX, "hook.sh runs on POSIX systems")
class Hook(Case):
	"""The temporary file of hook.sh."""

	def setUp(self):
		"""A home whose Python client prints the file that holds the hook input."""
		super().setUp()
		(self.home / "session-master-kit").mkdir()
		shutil.copy(os.path.join(str(tkit.KIT), "hook.sh"), self.home / "session-master-kit" / "hook.sh")
		write(self.home / "session-master-kit" / "hook_client.py", "import sys\nprint(sys.argv[3])\n")
		self.smk = self.home / ".smk"

	def used(self, script="session-master-kit/hook.sh"):
		"""The folder of the temporary file of one hook call, which writes no message."""
		env = dict(os.environ, TMPDIR=str(self.state), SESSION_MASTER_DIR=str(self.state))
		r = subprocess.run(["sh", script, "x"], cwd=self.home, env=env, input="{}", capture_output=True, text=True, timeout=60)
		self.assertEqual((r.returncode, r.stderr), (0, ""))
		self.assertFalse(os.path.exists(os.path.join(self.home, r.stdout.strip())), "the file is removed")
		return (self.home / r.stdout.strip()).resolve().parent

	def test_place(self):
		"""In .smk/tmp when the kit has made it, by a relative and an absolute path of the script; else in TMPDIR."""
		self.assertEqual(self.used(), self.state)
		self.assertFalse(self.smk.exists())
		folders.project_temp(str(self.home))
		self.assertEqual(self.used(), self.smk / "tmp")
		self.assertEqual(self.used(str(self.home / "session-master-kit" / "hook.sh")), self.smk / "tmp")
		(self.smk / ".gitignore").write_text("")
		self.assertEqual(self.used(), self.state)

	def test_links_and_read_only(self):
		"""A link in place of .smk or tmp is refused, as is a folder that cannot be written."""
		folders.project_temp(str(self.home))
		if LOCKABLE:
			self.lock(self.smk / "tmp")
			self.assertEqual(self.used(), self.state)
			(self.smk / "tmp").chmod(0o700)
		(self.smk / "tmp").rmdir()
		os.symlink(self.two, self.smk / "tmp")
		self.assertEqual(self.used(), self.state)
		os.unlink(self.smk / "tmp")
		shutil.rmtree(self.smk)
		folders.project_temp(str(self.one))
		os.symlink(self.one / ".smk", self.smk)
		self.assertEqual(self.used(), self.state)


if __name__ == "__main__":
	unittest.main()
