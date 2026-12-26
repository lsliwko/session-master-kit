"""Status files and briefs of a home and two added projects: every finder looks in all projects, a new file goes to the project of its task.

The registry still holds relative paths from the time before a project was added; such a path names the same file as before. A name that
two projects have is never guessed, and a project whose folder is missing stops no command. No live providers."""
import contextlib
import copy
import importlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
SKIP = shutil.ignore_patterns("plugins", "briefs", "__pycache__", ".state", "session-master*.json")
REL = "docs/agent-status/"	# the status folder as the home configures it and as old entries name it
NO_PID = 99999999	# of no process: a real one can be judged by its working folder
FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
if "/usage" in sys.argv:
	sys.exit(1)
with open(os.environ["FAKE_SEEN"], "w", encoding="utf-8") as seen:
	json.dump(sys.argv[1:], seen)
if os.environ["FAKE_STATUS"]:
	with open(os.environ["FAKE_STATUS"], "a", encoding="utf-8") as status:
		status.write("STATUS: DONE\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "report", "session_id": "0211a7af-e029-41ed-9da0-61a4cbf524e3",
                  "usage": {"input_tokens": 2, "output_tokens": 4}, "modelUsage": {"claude-haiku-5-5": {}}}))
'''


def write(path, text="- started\n", age=0):
	"""Write TEXT to PATH, creating its folders; AGE = seconds since its last change. Returns the path."""
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")
	if age:
		os.utime(path, (time.time() - age,) * 2)
	return path


def row(agent, project="home", status=None, **fields):
	"""One registry entry; the default status path is the relative one of an old entry."""
	return dict(dict(kind="agent", agent=agent, status=status or REL + agent + ".md", project_id=project, owner="fixture", what=agent,
	                 added=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 90000))), **fields)


def fake_claude(folder, path, seen, status):
	"""Write FAKE_CLAUDE into FOLDER; returns the environment to start it: its arguments go to the file SEEN, STATUS: DONE to the file STATUS."""
	tool = write(folder / "claude", FAKE_CLAUDE)
	tool.chmod(0o755)
	tool.with_suffix(".cmd").write_text('@"%s" -I "%%~dp0claude" %%*\r\n' % sys.executable, encoding="utf-8")
	return dict(PATH=os.pathsep.join((str(folder), str(Path(sys.executable).parent), path)), FAKE_STATUS=str(status or ""), FAKE_SEEN=str(seen),
	            CLAUDE_CODE_OAUTH_TOKEN="subscription")


class Projects(unittest.TestCase):
	"""One home, alpha (default folders) and beta (docs in `handbook`, briefs in `work/briefs`); task 1 = home, 2 = alpha, 3 = beta."""

	@classmethod
	def setUpClass(cls):
		"""Create the three repositories, their state folder and the tasks, and load the kit of the fixture."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		cls.root = root = Path(tmp.name).resolve()
		cls.home, cls.alpha, cls.beta, cls.state, cls.user = (root / n for n in ("home", "alpha", "beta", "state", "user"))
		for folder in (cls.home, cls.alpha, cls.beta, cls.state, cls.user):
			folder.mkdir()
		cls.kit = cls.home / "session-master-kit"
		shutil.copytree(KIT, cls.kit, ignore=SKIP)
		write(cls.home / "docs" / "hard-rules.md", "# Rules\n\n1. HOME RULE.\n")
		write(cls.beta / "handbook" / "hard-rules.md", "# Rules\n\n1. BETA RULE.\n")
		cls.config = {"project_name": "Home", "task_loop": {"wake_batch_seconds": 0}, "providers": {"codex": {"sandbox": "off"}}, "projects": {
			"alpha": {"folder": str(cls.alpha)},
			"beta": {"folder": str(cls.beta), "docs": "handbook", "hard_rules": "handbook/hard-rules.md", "folders": {"briefs": "work/briefs"}}}}
		write(cls.kit / "session-master-config.json", json.dumps(cls.config))
		cls.env = {k: v for k, v in os.environ.items() if not any(
			part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_", "CLAUDE", "AGENT_ROOT"))}
		cls.env.update(HOME=str(cls.user), USERPROFILE=str(cls.user), SESSION_MASTER_DIR=str(cls.state), SESSION_MASTER_PID=str(os.getppid()),
		               SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1")
		patch = mock.patch.dict(os.environ, cls.env, clear=True)
		patch.start()
		cls.addClassCleanup(patch.stop)
		cls.m = tkit.load_path("fixture_status_dashboard", cls.kit / "dashboard.py").M
		cls.sf, cls.locking = sys.modules["smk.agents.status_files"], sys.modules["smk.session.locking"]
		cls.run_kit("claim", "fixture")
		cls.run_kit("t-add", "--title", "Home job", "Change home")
		for key in ("alpha", "beta"):
			cls.run_kit("t-add", "--project", key, "--title", key + " job", "Change " + key)
		cls.places = {"home": cls.home / "docs" / "agent-status", "alpha": cls.alpha / "docs" / "agent-status",
		              "beta": cls.beta / "handbook" / "agent-status"}
		cls.briefs = {"home": cls.kit / "briefs", "alpha": cls.alpha / "docs" / "agent-status" / "briefs", "beta": cls.beta / "work" / "briefs"}

	@classmethod
	def run_kit(cls, *args, ok=True, stdin=None, env=None):
		"""master.py ARGS in the fixture. Returns (stdout, stderr); OK = the expected success. It runs in this process, because starting a
		program for every command takes most of the time; `agent-run` and a command with its own ENV get a real one."""
		if env or args[0] == "agent-run":
			r = subprocess.run([sys.executable, "-I", str(cls.kit / "master.py"), *map(str, args)], cwd=str(cls.home), env=dict(cls.env, **(env or {})),
			                   input=stdin, capture_output=True, text=True, timeout=120)
			rc, out, err = r.returncode, r.stdout, r.stderr
		else:
			rc, out, err = cls.in_process(args, stdin or "")
		if (rc == 0) != ok:
			raise AssertionError("%s: rc %d\n%s\n%s" % (args, rc, out, err))
		return out, err

	@classmethod
	def in_process(cls, args, stdin):
		"""(exit code, stdout, stderr) of a command run by the loaded kit as a new process would run it."""
		cls.sf._WARNED.clear()
		out, err = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True) for _ in range(2))
		registry, wait, here, rc = cls.sf.home.PROJECTS, cls.locking.LOCK_WAIT, os.getcwd(), 0
		selected = registry.selected
		os.chdir(cls.home)
		try:
			with mock.patch.multiple(sys, argv=["master.py", *map(str, args)], stdin=io.TextIOWrapper(io.BytesIO(stdin.encode()), encoding="utf-8"), stdout=out, stderr=err):
				cls.m._run()
		except SystemExit as ex:
			rc = ex.code if isinstance(ex.code, int) else int(ex.code is not None)
			print(ex.code if isinstance(ex.code, str) else "", file=err)
		finally:
			os.chdir(here)
			registry.selected, cls.locking.LOCK_WAIT = selected, wait
		return rc, out.buffer.getvalue().decode(), err.buffer.getvalue().decode()

	def setUp(self):
		"""Start every test without status files, briefs and agents."""
		for folder in (*self.places.values(), *self.briefs.values(), self.state / "agents"):
			shutil.rmtree(folder, ignore_errors=True)
		self.procs()
		self.sf._OWNERS = None
		for memory in (self.sf._WARNED, self.sf._PLACES):
			memory.clear()

	def procs(self, *rows):
		"""Replace the agent registry; returns its rows."""
		write(self.state / "procs.json", json.dumps(rows))
		return rows

	def registered(self, agent):
		"""The registry entry of AGENT."""
		return next(e for e in json.loads((self.state / "procs.json").read_text(encoding="utf-8")) if e["agent"] == agent)

	def tooling(self, **kw):
		"""Other `tooling` settings of the home for a while."""
		return mock.patch.dict(self.sf.home.TOOLING, kw)

	def folder(self, name):
		"""An empty folder NAME beside the projects, removed after the test."""
		path = self.root / name
		path.mkdir(parents=True)
		self.addCleanup(shutil.rmtree, path, True)
		return path

	def quietly(self, call, *args, **kw):
		"""(result, stderr) of a call in this process."""
		err = io.StringIO()
		with contextlib.redirect_stderr(err):
			return call(*args, **kw), err.getvalue()

	# ---- the file of a registered path ----
	def test_relative_path_order(self):
		"""A relative path: the live file at the home, then the project of the entry; only an unknown project is searched for."""
		def found(project, **kw):
			return self.quietly(self.sf.status_abspath, row("t9-job", project, **kw))[0]
		home, alpha, beta = (str(self.places[key] / "t9-job.md") for key in ("home", "alpha", "beta"))
		self.assertEqual((found("home"), found("beta"), found("gone")), (home, beta, home), "found nowhere: the place in its project")
		write(self.places["beta"] / "t9-job.md")
		self.assertEqual((found("home"), found("beta")), (beta, beta))
		self.assertEqual((found("home", tasks=[1]), found("home", tasks=[2]), found("home", tasks=[3])), (home, alpha, beta), "its task tells the project")
		self.assertEqual((found("alpha"), found("gone"), self.sf.status_abspath(REL + "t9-job.md")), (alpha, home, home), "never the file of another project")
		own = write(self.places["alpha"] / "t9-job.md")
		self.assertEqual((found("alpha"), found("home", tasks=[2])), (str(own),) * 2)
		write(self.places["home"] / "t9-job.md")
		for project in ("home", "alpha", "beta"):
			self.assertEqual(found(project), home, "the home comes first")

	def test_archived_path(self):
		"""An archived file is read for an ended entry only: its own project first, then the home; never for a job that writes."""
		def found(project="home", ended="done", **kw):
			return self.sf.status_abspath(row("t9-job", project, tasks=[1] if project == "home" else None, **{ended: "2026-12-01 10:00:00"}), **kw)
		live = {key: str(folder / "t9-job.md") for key, folder in self.places.items()}
		at_home = str(write(self.places["home"] / "archive" / "2026-11" / "t9-job.md"))
		self.assertEqual([found(ended=field) for field in ("done", "archived", "ended", "added")], [at_home] * 3 + [live["home"]])
		self.assertEqual((found(strict=True), found("beta", strict=True)), (live["home"], live["beta"]))
		self.assertEqual(found("alpha"), at_home, "ended before the project was added")
		write(self.places["alpha"] / "archive" / "2026-10" / "t9-job.md")
		kept = str(write(self.places["alpha"] / "archive" / "2026-11" / "t9-job.md"))
		self.assertEqual((found("alpha"), found("alpha", "added")), (kept, live["alpha"]), "newest month first")
		write(self.places["beta"] / "t9-job.md")
		self.assertEqual(self.sf.status_abspath(row("t9-job", done=True)), at_home, "its own archive before the other projects")
		self.assertEqual(self.sf.status_abspath(row("t9-job")), live["beta"])
		self.assertEqual(self.sf.entry_key(row("t9-job", done=True)), "home")
		write(self.places["alpha"] / "t9-job.md")
		self.assertEqual((found("alpha"), self.sf.status_abspath(row("t9-job", tasks=[2], done=True))), (live["alpha"],) * 2, "the live file before both archives")

	def test_path_spellings(self):
		"""Absolute paths are final; folders in another spelling, outside the status folder or outside the home are found too."""
		live = str(write(self.places["beta"] / "t9-job.md"))
		self.assertEqual(self.sf.status_abspath(row("x", "alpha", live)), live)
		self.assertEqual(self.sf._norm_status(REL + "./x.md"), str(self.places["home"] / "x.md"))
		self.assertIsNone(self.sf.status_abspath(dict(kind="agent", agent="x")))
		self.assertEqual(self.sf.status_abspath(row("t9-job", "beta", "docs//agent-status/t9-job.md")), live)
		with self.tooling(status_dir="docs/agent-status/"):
			self.assertEqual(self.sf.status_abspath(row("t9-job", "beta")), live)
		write(self.places["alpha"] / "x.md")
		self.assertEqual(self.sf.status_abspath(row("x", "alpha", "notes/x.md")), str(self.alpha / "notes" / "x.md"), "not the file of that name in the status folder")
		loose = write(self.alpha / "notes" / "x.md")
		self.addCleanup(shutil.rmtree, loose.parent)
		self.assertEqual(self.sf.status_abspath(row("x", "home", "notes/x.md")), str(loose))
		outside = str(self.root / "ext" / "x.md")
		with self.tooling(status_dir=os.path.dirname(outside)):
			self.assertEqual(self.sf.status_abspath(row("x", "beta", outside)), outside)

	def test_registered_folder(self):
		"""An entry with a relative path notes the folder it starts from: the path stays certain when another project has the name or the home moves."""
		write(self.places["beta"] / "job.md", "STATUS: DONE\n")
		self.run_kit("agent-add", "--from", "fixture", "job", "work", "--status", REL + "job.md")
		entry = self.registered("job")
		self.assertEqual((entry["status"], entry["status_base"]), (REL + "job.md", str(self.home)))
		self.assertEqual((self.sf.status_abspath(entry), self.sf.entry_key(entry)), (str(self.places["home"] / "job.md"), "home"))
		self.run_kit("status-all")
		self.assertFalse(self.registered("job").get("done"), "beta's report is not its own")
		moved = dict(entry, status_base=str(self.alpha))
		self.assertEqual((self.sf.status_abspath(moved), self.sf.entry_key(moved)), (str(self.places["alpha"] / "job.md"), "alpha"))
		self.assertEqual(self.sf.entry_key(dict(entry, status_base=str(self.root / "gone"))), "beta", "an unknown folder tells nothing")
		theirs = dict(moved, tasks=[1])
		self.assertEqual((self.sf.status_abspath(theirs), self.sf.entry_key(theirs)), (str(self.places["alpha"] / "job.md"), "home"), "the file lies in the old home, the job belongs to its task")
		self.run_kit("agent-add", "--from", "fixture", "t2-new", "work", "--status", REL + "t2-new.md", "--task", 2)
		self.assertNotIn("status_base", self.registered("t2-new"), "a full path needs none")
		self.procs(row("old"))
		self.run_kit("agent-add", "--from", "fixture", "old", "again", "--status", REL + "old.md")
		self.assertNotIn("status_base", self.registered("old"), "nobody noted it for the old path")
		self.run_kit("agent-add", "--from", "fixture", "old", "again", "--status", REL + "old-20261222.md")
		self.assertEqual(self.registered("old")["status_base"], str(self.home), "a new path")

	def test_ambiguous_path(self):
		"""A file that two projects have is not guessed: an error, or one warning and the path at the home."""
		for key in ("alpha", "beta"):
			write(self.places[key] / "t9-job.md", "STATUS: DONE\n")
		entry = row("t9-job")
		with self.assertRaisesRegex(self.m.KitError, "is in the projects alpha, beta: name the project of the job with --task N"):
			self.sf.status_abspath(entry, strict=True)
		path, err = self.quietly(self.sf.status_abspath, entry)
		self.assertEqual((path, err.count("WARNING")), (str(self.home / REL / "t9-job.md"), 1))
		self.assertEqual(self.quietly(self.sf.status_abspath, entry)[1], "", "warned once")
		self.assertIsNone(self.sf.status_final(entry))
		self.assertEqual(self.sf.entry_key(entry), "home")
		for args in (("brief", "t9-job", "--continue"), ("close-status", "t9-job", "over"), ("brief", "new", "--continues", "t9-job", "--task", 2)):
			_, err = self.run_kit(*args, ok=False)
			self.assertIn("several projects", err, args)
		self.assertIn("with --task N", self.run_kit("brief", "t9-job", "--continue", ok=False)[1])
		for key in ("alpha", "beta"):
			write(self.places[key] / "t9-job.md", "STATUS: HANDOFF\n")
		write(self.places["beta"] / "t9-job.md", "STATUS: DONE\n")
		self.procs(entry)
		self.run_kit("agent-add", "--from", "fixture", "t9-job", "work", "--status", REL + "t9-job.md", "--task", 3)
		self.assertIn("Follow-up", (self.places["beta"] / "t9-job.md").read_text(encoding="utf-8"), "a finished one starts again")
		for key in ("alpha", "beta"):
			write(self.places[key] / "t9-job.md", "STATUS: HANDOFF\n")
		self.procs(entry)
		self.assertIn("in the projects alpha, beta: name the project", self.run_kit("brief", "t9-job", "--continue", ok=False)[1])
		for known in (entry, dict(entry, agent_run=True, run_id="run-8")):
			self.procs(known)
			self.run_kit("agent-add", "--from", "fixture", "t9-job", "work", "--status", REL + "t9-job.md", "--task", 3)
			self.assertEqual(self.sf.status_abspath(self.registered("t9-job")), str(self.places["beta"] / "t9-job.md"))
		for rows in ((), (entry,)):
			self.procs(*rows)
			self.run_kit("brief", "t9-job", "--continue", "--task", 3)
			self.assertEqual((self.registered("t9-job")["project_id"], self.registered("t9-job")["status"]),
			                 ("beta", (self.places["beta"] / "t9-job.md").as_posix() if not rows else REL + "t9-job.md"), "the way that the message names")
			self.assertIn("Follow-up", (self.places["beta"] / "t9-job.md").read_text(encoding="utf-8"))
			write(self.places["beta"] / "t9-job.md", "STATUS: HANDOFF\n")
		self.assertNotIn("Follow-up", (self.places["alpha"] / "t9-job.md").read_text(encoding="utf-8"))

	def test_find_status(self):
		"""A name means the file of the registered job, else that of the one project that has it; a full path is one file."""
		alpha, beta = (str(self.places[key] / "t9-job.md") for key in ("alpha", "beta"))
		find = self.sf.find_status
		self.assertEqual((find("t9-job"), find("t9-job", "beta"), find(beta), find(beta[:-3])), (str(self.places["home"] / "t9-job.md"), beta, beta, beta))
		write(self.places["beta"] / "t9-job.md")
		self.assertEqual((find("t9-job"), find("t9-job.md"), find("t9-job", "alpha")), (beta, beta, alpha))
		self.procs(row("t9-job", "alpha", alpha))
		self.assertEqual(find("t9-job"), alpha, "its file is missing: never the one of another project")
		self.procs(row("t9-job", "alpha"))
		self.assertEqual(find("t9-job"), alpha, "registered with a relative path")
		self.assertIn("no status file %s" % alpha, self.run_kit("close-status", "t9-job", "over", ok=False)[1])
		self.assertIn("no status file %s" % alpha, self.run_kit("brief", "t2-next", "--task", 2, "--continues", "t9-job", ok=False)[1])
		self.assertNotIn("DONE", Path(beta).read_text(encoding="utf-8"))
		self.assertEqual(find("t9-job", "beta"), beta, "of the project that is asked for")
		write(Path(alpha))
		self.procs()
		with self.assertRaisesRegex(self.m.KitError, re.escape("%s, %s: name its full path" % (alpha, beta))):
			find("t9-job")
		noise = [dict(row("p", "alpha", alpha), kind="proc"), dict(row("n"), status=None)]
		for rows in ([row("t9-job", "beta")], [row("t9-job", "beta", archived="2026-12-01 10:00:00")],
		             [row("t9-job", "alpha", archived="2026-12-01 10:00:00"), row("t9-again", "beta", beta)]):
			self.procs(*rows, *noise)
			self.assertEqual(find("t9-job"), beta, rows)
		self.procs(row("t2-one", "alpha", alpha), row("t3-one", "beta", beta))
		_, err = self.run_kit("close-status", "t9-job", "over", ok=False)
		self.assertIn("%s, %s" % (alpha, beta), err)
		self.procs(row("t9-job"))
		with self.assertRaisesRegex(self.m.KitError, "several projects"):
			find("t9-job")
		self.procs(row("t9-job", "beta", str(self.root / "copy" / "handbook" / "agent-status" / "t9-job.md"), status_root=str(self.root / "copy")))
		self.assertEqual(find("t9-job"), beta, "the file in the project, not the one in its copy")

	def test_entry_project(self):
		"""An entry recorded for the home belongs to the project of its tasks, else to the project that holds its file."""
		key = self.sf.entry_key
		write(self.places["alpha"] / "t9-job.md")
		self.assertEqual((key(row("t9-job")), key(row("t9-job", tasks=[2, 3])), key(row("t9-job", tasks=[99]))), ("alpha",) * 3)
		self.assertEqual((key(row("t9-job", tasks=[3])), key(row("t9-job", tasks=[3, 99])), key(row("t9-job", tasks=[1]))), ("beta", "beta", "home"), "the task counts before the file")
		self.assertEqual((key(row("t8-none", tasks=[2, 3])), key(row("t8-none")), key(dict(kind="agent", agent="x", status=REL + "x.md"))), ("home",) * 3)
		self.assertEqual(key(row("t9-job", "beta", tasks=[2])), "beta", "a recorded project is kept")
		with mock.patch.object(self.sf.home, "PROJECTS", None):
			self.assertEqual((key(row("x", "beta")), key({})), ("beta", "home"), "also after the last project was removed")
		self.assertEqual(key(row("x", "home", str(write(self.folder("copy") / "x.md")))), "home", "a file outside every project tells nothing")
		self.assertIsNone(self.sf.file_project(str(self.root / "copy" / "x.md")))
		facts = lambda *rows: mock.patch.object(self.m._submod("ledger"), "ledger_events", lambda *_: list(rows))  # noqa: E731
		self.assertEqual(key(row("t8-none", tasks=[4])), "home", "no such task yet")
		self.run_kit("t-add", "--project", "beta", "--title", "Late job", "Change beta")
		self.assertEqual(key(row("t8-none", tasks=[4])), "beta", "the ledger is read again after a change")
		for events, want in ((({"kind": "q", "id": 3, "project_id": "alpha"}, {"kind": "t", "id": 3, "project_id": "beta"}, {"kind": "q", "id": 3, "project_id": "alpha"}), "beta"),
		                     (({"kind": "t", "id": 3, "project_id": "gone"},), "home")):
			self.sf._OWNERS = None
			with facts(*events):
				self.assertEqual(key(row("t8-none", tasks=[3])), want)

	def test_same_file_and_names(self):
		"""Two entries that name one file in different ways are the same job; an added project's file has its short name too."""
		path = write(self.places["alpha"] / "t9-job.md")
		old, new = row("t9-job"), row("t9-job", "alpha", str(path))
		self.assertTrue(self.sf.same_status(old, new))
		self.assertFalse(self.sf.same_status(row("t9-job", "beta"), new))
		self.assertFalse(self.sf.same_status(dict(old, status=None), dict(new, status=None)))
		self.assertEqual(self.sf.status_names(new), [str(path), REL + "t9-job.md"])
		self.assertEqual(self.sf.status_names(old), [REL + "t9-job.md"])
		self.assertEqual(self.sf.status_names(dict(kind="agent", agent="x")), [])
		outside, inside = str(self.root / "copy" / "x.md"), str(self.places["home"] / "x.md")
		self.assertEqual((self.sf.status_names(row("x", "alpha", outside)), self.sf.status_names(row("x", "home", inside))), ([outside], [inside]))
		self.assertEqual((self.sf.project_tag(str(path)), self.sf.project_tag(inside)), ("[alpha] ", ""))
		with mock.patch.object(self.sf.home, "PROJECTS", None):
			self.assertTrue(self.sf.same_status(row("x"), dict(kind="proc", status=REL + "x.md")))
			self.assertEqual(self.sf.status_names(row("x", "home", inside)), [inside])
			self.assertFalse(self.sf.same_status(row("x"), row("x", status=inside)), "a single home compares the registered paths, as before")

	def test_registered_status(self):
		"""Only the registered file is written, and never through a link."""
		entry, path = row("t9-job"), self.places["home"] / "t9-job.md"
		self.assertEqual(self.sf.registered_status(str(path), entry), str(path))
		for wrong in ({}, row("t9-other"), row("t9-job", "beta")):
			with self.assertRaisesRegex(self.m.KitError, "conflicts with registered job"):
				self.sf.registered_status(str(path), wrong)
		path.parent.mkdir(parents=True)
		path.symlink_to(write(self.root / "outside.md"))
		with self.assertRaises(OSError):
			self.sf.registered_status(str(path), entry)

	def test_places(self):
		"""The home's own settings name its folders, a changed registry changes those of a project, and brackets in a folder name are no pattern."""
		with self.tooling(status_dir="notes/st", briefs_dir="notes/br"):
			self.assertEqual((self.sf.status_dir(), self.sf.briefs_folder(), self.sf.default_status("x")),
			                 (str(self.home / "notes" / "st"), str(self.home / "notes" / "br"), "notes/st/x.md"))
		self.assertEqual(self.sf.default_status("x", "beta"), (self.places["beta"] / "x.md").as_posix())
		self.sf.status_dir("alpha")
		home, other = self.sf.home, copy.copy(self.sf.home.PROJECTS)
		other.rows = dict(other.rows, alpha=dict(other.rows["alpha"], folder=str(self.beta)))
		record = types.SimpleNamespace(registry=other, path=home.PROJECT_RECORD.path, config=home.PROJECT_RECORD.config)
		with mock.patch.object(home, "PROJECTS", other), mock.patch.object(home, "PROJECT_RECORD", record):
			self.assertEqual(self.sf.status_dir("alpha"), str(self.beta / "docs" / "agent-status"))
		odd = self.folder("a[1]")
		path = str(write(odd / "x.md"))
		with mock.patch.object(self.sf, "status_dirs", lambda: [("home", str(odd))]), mock.patch.object(self.sf, "status_dir", lambda key="home": str(odd)):
			self.assertEqual((self.sf.status_globs(), self.sf.project_files("home")), ([path], [path]))

	def test_project_files(self):
		"""The earlier files of a project: its folder and what its own registered jobs have elsewhere, each once."""
		own, at_home = write(self.places["beta"] / "t3-own.md"), write(self.home / REL / "t3-old.md")
		theirs, log = write(self.places["alpha"] / "t2-x.md"), write(self.beta / "log.md")
		self.addCleanup(log.unlink)
		self.procs(row("t3-own", "beta"), row("t3-old", tasks=[3]), row("t3-gone", "beta"), row("t2-x", "alpha"), dict(row("p", "beta", str(log)), kind="proc"))
		self.assertEqual(sorted(self.sf.project_files("beta")), sorted([str(own), str(at_home)]))
		self.procs(row("h", "home", str(theirs)), row("t1-far", "home", str(write(self.home / "notes" / "t1-far.md")), tasks=[1]))
		self.addCleanup(shutil.rmtree, self.home / "notes")
		self.assertEqual(self.sf.project_files("home"), [str(at_home)], "the home's own folder only")

	def test_find_brief(self):
		"""The brief of a job: its own project, then the home; another project's only while the project is unknown and no second one has it."""
		found = lambda key=None: self.quietly(self.sf.find_brief, "t9-job", key)  # noqa: E731
		self.assertIsNone(found("alpha")[0])
		beta = str(write(self.briefs["beta"] / "t9-job.md"))
		self.assertEqual([found(key)[0] for key in ("beta", "home", "alpha", None)], [beta, None, None, beta])
		alpha = str(write(self.briefs["alpha"] / "t9-job.md"))
		self.assertEqual((found("alpha"), found("beta"), found("home")), ((alpha, ""), (beta, ""), (None, "")))
		path, err = found()
		self.assertEqual((path, err.count("is in several projects")), (None, 1))
		Path(alpha).unlink()
		first = str(write(self.briefs["home"] / "t9-job.md"))
		self.assertEqual((found("alpha")[0], found("beta")[0]), (first, beta), "written before the project was added")

	# ---- lists over all projects ----
	def test_status_all(self):
		"""status-all shows running, handed-off and unregistered agents of every project, those of an added one with its key."""
		for key, folder in self.places.items():
			write(folder / ("t9-loose-%s.md" % key), "- loose line of %s\n" % key)
			write(folder / ("t9-reg-%s.md" % key), "- registered line of %s\nSTATUS: HANDOFF\n" % key)
		self.procs(row("t9-reg-home"), row("t9-reg-alpha", "alpha", str(self.places["alpha"] / "t9-reg-alpha.md")), row("t9-reg-beta", "beta"))
		out, err = self.run_kit("status-all", "--full")
		for key, tag in (("home", ""), ("alpha", "[alpha] "), ("beta", "[beta] ")):
			self.assertIn("\n%st9-loose-%s UNREGISTERED" % (tag, key), "\n" + out)
			self.assertIn("t9-reg-%s HANDOFF" % key, out)
			self.assertIn("brief t9-reg-%s --continue" % key, out)
		self.assertNotIn("WARNING", err)
		names = {os.path.basename(p) for p, *_ in self.sf.unregistered_status_files()}
		self.assertEqual(names, {"t9-loose-%s.md" % key for key in self.places})

	def test_helper_files(self):
		"""A helper file or a copy of a registered job is no agent of its own; a file that only shares its name with a job of the home is one."""
		loose = lambda: sorted((self.sf.file_project(p), os.path.basename(p)) for p, *_ in self.sf.unregistered_status_files())  # noqa: E731
		write(self.places["alpha"] / "t9-job.md", "STATUS: DONE\n")
		write(self.places["alpha"] / "t9-job-notes.md")
		write(self.places["beta"] / "t3-gone-notes.md")
		for key in ("home", "alpha"):
			write(self.places[key] / "t2-both.md", "- half\n" if key == "alpha" else "STATUS: DONE\n")
			write(self.places[key] / "t2-both-notes.md")
		self.procs(row("t9-job"), row("t3-gone", tasks=[3]), row("t2-both", tasks=[2]))
		self.assertEqual(loose(), [])
		self.procs(row("t9-job"), row("t3-gone"), row("t2-both", tasks=[1]))
		self.assertEqual(loose(), [("alpha", "t2-both-notes.md"), ("alpha", "t2-both.md"), ("beta", "t3-gone-notes.md")])
		self.assertIn("\n[alpha] t2-both UNREGISTERED", "\n" + self.run_kit("status-all", "--full")[0], "not hidden by the home's job of that name")
		self.procs()
		self.assertEqual(len(loose()), 5)

	# ---- a job of the home and a file of the same name in an added project ----
	def test_home_job(self):
		"""No command takes the file of an added project for a job of the home: not registered or registered, with a task or without one."""
		for agent, task in (("t1-same", ("--task", 1)), ("same", ())):
			with self.subTest(agent):
				self.procs()
				text = "- alpha's job\nSTATUS: DONE\n"
				other = write(self.places["alpha"] / (agent + ".md"), text)
				self.run_kit("agent-add", "--from", "fixture", agent, "work", "--status", REL + agent + ".md", *task)
				self.run_kit("status-all", "--full")
				self.assertFalse(self.registered(agent).get("done"), "alpha's report")
				self.assertEqual(self.registered(agent)["project_id"], "home")
				write(other, "- alpha's job\nSTATUS: HANDOFF\n")
				self.assertIn("no status file %s%s.md" % (REL, agent), self.run_kit("brief", agent, "--continue", *task, ok=False)[1])
				self.procs()
				for more in (task, ()) if task else ():
					self.assertIn("no status file %s%s.md" % (REL, agent), self.run_kit("brief", agent, "--continue", *more, ok=False)[1])
				self.assertEqual(other.read_text(encoding="utf-8"), "- alpha's job\nSTATUS: HANDOFF\n")
				self.assertFalse(self.briefs["home"].exists() and list(self.briefs["home"].iterdir()))
				self.assertFalse((self.places["home"] / (agent + ".md")).exists())
		dated = write(self.places["alpha"] / "t1-same-20261222.md", text)
		self.run_kit("brief", "t1-same-20261222", "--task", 1)
		self.assertEqual((self.registered("t1-same-20261222")["status"], dated.read_text(encoding="utf-8")), (REL + "t1-same-20261222.md", text))
		self.procs(row("t2-review", "alpha", str(write(self.places["alpha"] / "review.md")), tasks=[2]))
		self.run_kit("agent-add", "--from", "fixture", "t1-review", "work", "--status", REL + "review.md", "--task", 1)
		self.assertEqual(self.registered("t1-review")["status"], REL + "review.md", "not the job of alpha")

	def test_home_report(self):
		"""The report of a home's copy job comes to the home and never replaces the file of an added project."""
		from smk.agents import results
		root, text = self.folder("copy"), "- alpha's job\nSTATUS: DONE\n"
		report = write(root / REL / "t1-same.md", "- the home's report\nSTATUS: DONE\n")
		other = write(self.places["alpha"] / "t1-same.md", text)
		for force in (False, True):
			self.procs(row("t1-same", status=str(report), status_root=str(root), tasks=[1]))
			results.finish_agent("t1-same", "agent-done", force=force)
			self.assertEqual((self.places["home"] / "t1-same.md").read_text(encoding="utf-8"), report.read_text(encoding="utf-8"))
			(self.places["home"] / "t1-same.md").unlink()
		self.assertEqual({p.name: p.read_text(encoding="utf-8") for p in other.parent.iterdir()}, {"t1-same.md": text})

	def test_archived_namesake(self):
		"""The archived file of an earlier job is not the file of a new or running job of that name, and nothing is written into it."""
		old = write(self.places["home"] / "archive" / "2026-10" / "t1-again.md", "- October\nSTATUS: DONE\n")
		self.run_kit("agent-add", "--from", "fixture", "t1-again", "work", "--status", REL + "t1-again.md", "--task", 1)
		self.run_kit("status-all", "--full")
		self.assertFalse(self.registered("t1-again").get("done"))
		self.procs(row("t1-again", tasks=[1], done=True))
		self.run_kit("agent-add", "--from", "fixture", "t1-again", "work", "--status", REL + "t1-again.md", "--task", 1)
		self.assertEqual(self.sf.status_abspath(self.registered("t1-again")), str(self.places["home"] / "t1-again.md"))
		self.procs(row("t1-again", tasks=[1], done=True, final="STATUS: FAILED"))
		self.assertIn("no status file", self.run_kit("brief", "t1-again", "--continue", ok=False)[1])
		self.procs()
		self.hook("T1 again", REL + "t1-again.md")
		self.assertFalse(self.registered("t1-again").get("done"), "registered by the hook")
		self.assertEqual(old.read_text(encoding="utf-8"), "- October\nSTATUS: DONE\n")

	# ---- a project that cannot be used ----
	def test_linked_folder(self):
		"""A project whose docs folder is a link to a place outside its repo costs one warning; only a command for that project is refused."""
		shared, docs = self.folder("shared"), self.alpha / "docs"
		shutil.rmtree(docs, ignore_errors=True)
		docs.symlink_to(shared)
		self.addCleanup(docs.unlink)
		for args in (("status-all",), ("claim", "fixture"), ("procs",), ("keep-list",), ("archive-state", "--dry-run"), ("close-status", "--all", "over", "--dry"),
		             ("agent-add", "--from", "fixture", "t1-x", "work", "--status", REL + "t1-x.md", "--task", 1), ("brief", "t1-y", "--task", 1),
		             ("agent-done", "t1-x"), ("status-all", "--full")):
			with self.subTest(args[0]):
				self.sf._PLACES.clear()
				self.assertLessEqual(self.run_kit(*args)[1].count("project alpha: the agent-status folder of alpha must lie inside its project"), 1)
		self.procs(row("t2-old", "alpha", tasks=[2]), row("t2-copy", "alpha", str(write(self.folder("copy") / REL / "t2-copy.md", "STATUS: DONE\n")),
		                                                  status_root=str(self.root / "copy"), tasks=[2]))
		out, err = self.run_kit("status-all", "--full")
		self.assertIn("t2-old", out)
		self.assertEqual(err.count("WARNING: project alpha"), 1, err)
		self.assertIn("t2-copy status left in the copy", err)
		self.assertIn("status left in the copy (project alpha", self.m._submod("work_sweep")._status_reason([self.registered("t2-copy")]))
		self.hook("T1 nat", REL + "t1-nat.md")
		self.assertEqual(self.registered("t1-nat")["status"], REL + "t1-nat.md")
		with mock.patch.dict(sys.modules):
			from smk.hooks import agent_brief
			self.assertEqual(agent_brief._brief_job("Status file: %s/t3-x.md" % self.places["beta"].as_posix()), "t3-x")
		_, err = self.run_kit("agent-add", "--from", "fixture", "t2-x", "work", "--status", REL + "t2-x.md", "--task", 2, ok=False)
		self.assertIn("project alpha: the agent-status folder", err)
		self.assertFalse(list(shared.rglob("*")))

	def test_archive_unusable_folder(self):
		"""A status folder that cannot be read or written costs one warning; the other projects and all briefs are archived."""
		archive, listdir = self.m._submod("archiver")._archive_files, os.listdir

		def refuse(path):
			"""alpha's folder cannot be read."""
			if str(path) == str(self.places["alpha"]):
				raise PermissionError("no access")
			return listdir(path)

		@contextlib.contextmanager
		def mode(bits):
			"""alpha's folder with the access rights BITS."""
			self.places["alpha"].chmod(bits)
			try:
				yield
			finally:
				self.places["alpha"].chmod(0o755)

		write(self.places["alpha"] / "t9-alpha.md", "STATUS: DONE\n", age=90 * 86400)
		write(self.places["alpha"] / "t9-alpha-2.md", "STATUS: DONE\n", age=90 * 86400)
		write(self.briefs["alpha"] / "t9-alpha.md")
		cases = [mock.patch("os.listdir", refuse), mock.patch("os.access", lambda path, mode: str(path) != str(self.places["alpha"]))]
		if hasattr(os, "geteuid") and os.geteuid():	# root may write everywhere
			cases += [mode(0o555), mode(0o000)]
		for case in cases:
			for key in ("home", "beta"):
				for place in (self.places[key], self.briefs[key]):
					write(place / ("t9-%s.md" % key), "STATUS: DONE\n", age=90 * 86400)
			with case:
				result, err = self.quietly(archive, time.time() - 86400)
			self.assertEqual(sorted(Path(p).name for p in result["files"]), ["t9-beta.md"] * 2 + ["t9-home.md"] * 2)
			self.assertEqual(err.count("skipped"), 1, err)
			self.assertEqual(len(list(self.places["alpha"].rglob("t9-alpha.md"))), 2, "its file and its brief stay")

	def test_missing_project(self):
		"""A project whose folder is missing costs one warning line; every command works and never creates the folder."""
		for key, folder in self.places.items():
			write(folder / ("t9-%s.md" % key), "- line of %s\n" % key)
			write(folder / ("t8-%s.md" % key), "STATUS: DONE\n", age=90 * 86400)
		self.procs(row("t9-beta", "beta"), row("t7-beta", "beta", str(self.places["beta"] / "t7-beta.md")))
		away = self.root / "beta-away"
		self.beta.rename(away)
		try:
			out, err = self.run_kit("status-all", "--full")
			self.assertEqual(err.count("WARNING: project beta: no folder"), 1, err)
			for name in ("t9-home UNREGISTERED", "[alpha] t9-alpha UNREGISTERED", "t9-beta"):
				self.assertIn(name, out)
			for args in (("keep-list",), ("procs",), ("close-status", "--all", "over", "--dry"), ("results",), ("sweep-work", "--dry-run"),
			             ("archive-state", "--dry-run"), ("claim", "fixture")):
				rc, _, err = self.in_process(args, "")
				self.assertEqual(rc, 0, (args, err))
				self.assertLessEqual(err.count("project beta: no folder"), 1, args)
			moved = sorted(Path(p).name for p in self.quietly(self.m._submod("archiver")._archive_files, time.time() - 86400)[0]["files"])
			self.assertEqual(moved, ["t8-alpha.md", "t8-home.md"])
			self.assertFalse(self.beta.exists(), "a missing project is not created")
		finally:
			away.rename(self.beta)

	def test_archive(self):
		"""Finished files and their briefs move to archive/YYYY-MM of their own project; held and open ones stay."""
		month = time.strftime("%Y-%m", time.localtime(time.time() - 90 * 86400))
		expected = set()
		for key, folder in self.places.items():
			for place in (folder, self.briefs[key]):
				write(place / ("t9-%s.md" % key), "STATUS: DONE\n", age=90 * 86400)
				expected.add(place / "archive" / month / ("t9-%s.md" % key))
			write(folder / ("t8-open-%s.md" % key), "- open\n", age=90 * 86400)
			write(folder / ("t7-new-%s.md" % key), "STATUS: DONE\n")
		archive = self.m._submod("archiver")._archive_files
		dry = archive(time.time() - 86400, dry_run=True)
		self.assertTrue((self.places["alpha"] / "t9-alpha.md").is_file(), "a dry run moves nothing")
		result = archive(time.time() - 86400)
		self.assertEqual({Path(p) for p in result["files"]}, expected)
		self.assertEqual(sorted(dry["files"]), sorted(result["files"]))
		for path in expected:
			self.assertTrue(path.is_file(), path)
			self.assertFalse((path.parents[2] / path.name).exists(), path)
		for key, folder in self.places.items():
			self.assertTrue((folder / ("t8-open-%s.md" % key)).is_file() and (folder / ("t7-new-%s.md" % key)).is_file())
			self.assertEqual({p.name for p in folder.rglob("t9-*.md")}, {"t9-%s.md" % key}, "no file of another project")
		self.assertEqual(self.sf.status_final(row("t9-alpha", done=True)), "STATUS: DONE", "an ended entry finds its archived file")

	def test_archived_briefs(self):
		"""The brief of a finished job is archived from its own project, or from the home when the job of that name there is this one."""
		archive = lambda: sorted(Path(p).relative_to(self.root).parts[0] for p in self.m._submod("archiver")._archive_files(time.time() - 86400)["files"] if "briefs" in p)  # noqa: E731
		done = lambda key, name: write(self.places[key] / (name + ".md"), "STATUS: DONE\n", age=90 * 86400)  # noqa: E731
		done("alpha", "t2-same")
		write(self.places["beta"] / "t2-same.md", "- open\nSTATUS: HANDOFF\n")
		other = write(self.briefs["beta"] / "t2-same.md")
		self.assertEqual(archive(), [])
		self.assertTrue(other.is_file(), "the brief of beta's open job")
		cases = {"task in the name": ("t2-job", None), "its entry": ("job", row("job", "alpha", done=True)), "entry with another name": ("job", row("agent", tasks=[2], status=REL + "job.md")),
		         "a job of the home": ("t2-job", row("t2-job", tasks=[1])), "nobody knows": ("job", None), "two jobs": ("t2-job", None)}
		for case, (name, entry) in cases.items():
			with self.subTest(case):
				done("alpha", name)
				first = write(self.briefs["home"] / (name + ".md"))
				self.procs(dict(kind="proc", pid=1, status=REL + "job.md", project_id="home"), *[entry] if entry else ())
				if case == "two jobs":
					write(self.places["home"] / (name + ".md"), "- open\n")
				known = case in ("task in the name", "its entry", "entry with another name")
				self.assertEqual(archive(), ["home"] if known else [])
				self.assertEqual(first.is_file(), not known)

	def test_archive_without_home_folder(self):
		"""The files of the added projects are archived also when the home has no status folder."""
		path = write(self.places["beta"] / "t9-x.md", "STATUS: DONE\n", age=90 * 86400)
		result, err = self.quietly(self.m._submod("archiver")._archive_files, time.time() - 86400)
		self.assertEqual((result["archived"], err), (1, ""))
		self.assertFalse(path.exists())

	def test_close_list(self):
		"""close-status --list and status-all print commands that do what they say, and mark the files of an added project."""
		files = [write(self.places[key] / "t9-dup.md", "- %s\nCOST: 1\n" % key, age=3 * 86400) for key in ("alpha", "beta")] + [
			write(self.places["alpha"] / "t9-one.md", "- one\nCOST: 1\n", age=3 * 86400)]
		out, _ = self.run_kit("close-status", "--list")
		self.assertEqual(sorted(line.split(" NO STATUS")[0] for line in out.splitlines()), ["[alpha] t9-dup", "[alpha] t9-one", "[beta] t9-dup"])
		self.assertIn("would close [beta] t9-dup", self.run_kit("close-status", "--all", "over", "--dry")[0])
		self.assertIn("would close [beta] t9-dup", self.run_kit("close-status", "--auto", "--dry")[0])
		from smk.agents import closing
		shown = io.StringIO()
		with contextlib.redirect_stdout(shown):
			closing.close_lines(claim_view=True)
		self.assertIn('close-status %s "why"' % files[0].as_posix(), shown.getvalue())
		self.assertIn('close-status t9-one "why"', shown.getvalue())
		for name in re.findall(r"close-status (\S+) \"reason\"", out):
			self.run_kit("close-status", name, "over")
		self.assertEqual([p.read_text(encoding="utf-8").count("STATUS: DONE") for p in files], [1] * 3)

	def test_unregistered_advice(self):
		"""The agent-add command that status-all prints registers exactly the listed file, also one that an agent of an added project writes at the home."""
		for key, name in (("home", "t2-loose"), ("alpha", "t2-own"), ("alpha", "t9-loose"), ("home", "t1-loose")):
			with self.subTest(name):
				path = write(self.places[key] / (name + ".md"), "- working\n")
				line = next(line for line in self.run_kit("status-all", "--full")[0].splitlines() if name + " UNREGISTERED" in line)
				given = re.search(r"--status (\S+)`", line).group(1)
				self.assertEqual(given, path.as_posix() if key == "alpha" else REL + name + ".md")
				self.run_kit("agent-add", "--from", "fixture", name, "work", "--status", given)
				self.assertEqual(self.sf.status_abspath(self.registered(name)), str(path))
				self.assertEqual(self.registered(name)["project_id"], "home" if name == "t1-loose" else "alpha")
				self.assertNotIn(name + " UNREGISTERED", self.run_kit("status-all", "--full")[0])
				self.assertEqual(path.read_text(encoding="utf-8"), "- working\n")
		for text, own in (("STATUS: DONE\n", False), ("- working\n", True)):	# finished: an earlier job's; a file in the project: its own
			self.procs()
			write(self.places["home"] / "t2-new.md", text)
			if own:
				write(self.places["alpha"] / "t2-new.md")
			self.run_kit("agent-add", "--from", "fixture", "t2-new", "work", "--status", REL + "t2-new.md")
			self.assertEqual(self.registered("t2-new")["status"], (self.places["alpha"] / "t2-new.md").as_posix())
		write(self.home / "notes" / "t2-note.md")
		self.addCleanup(shutil.rmtree, self.home / "notes")
		self.run_kit("agent-add", "--from", "fixture", "t2-note", "work", "--status", "notes/t2-note.md")
		self.assertEqual(self.registered("t2-note")["status"], (self.alpha / "notes" / "t2-note.md").as_posix(), "only the status folder counts")

	def test_close_status(self):
		"""close-status finds a job by name in any project; --all closes the quiet files of every project."""
		for key, folder in self.places.items():
			write(folder / ("t9-%s.md" % key), "- line\n", age=3 * 86400)
		one = self.places["beta"] / "t9-beta.md"
		out, _ = self.run_kit("close-status", "t9-beta", "over")
		self.assertIn("closed %s (STATUS: DONE)" % one.as_posix(), out)
		self.assertIn("STATUS: DONE", one.read_text(encoding="utf-8"))
		self.run_kit("close-status", "--all", "over")
		for key in ("home", "alpha"):
			self.assertIn("STATUS: DONE", (self.places[key] / ("t9-%s.md" % key)).read_text(encoding="utf-8"), key)
		self.assertEqual(one.read_text(encoding="utf-8").count("STATUS: DONE"), 1)
		loose = write(self.alpha / "notes.md")
		self.assertIn("not inside the status folder", self.run_kit("close-status", loose, "over", ok=False)[1])
		near = write(self.places["alpha"] / "t9-near.md")
		self.run_kit("close-status", os.path.relpath(near, self.home), "over")
		self.assertIn("STATUS: DONE", near.read_text(encoding="utf-8"), "a path from the working folder")

	# ---- registration, briefs, launch ----
	def test_add_without_a_status_file(self):
		"""An entry that is added again without a status file keeps its project."""
		from smk.agents import registry
		self.procs(row("plain", "alpha", str(self.places["alpha"] / "plain.md")))
		self.quietly(registry.agent_add, "fixture", "plain", "work", None, me=self.m.session_pid(), quiet=True)
		self.assertEqual(self.registered("plain")["project_id"], "alpha")

	def test_agent_add(self):
		"""A job is registered with the file in the project of its task; a path in another project is refused."""
		self.run_kit("agent-add", "--from", "fixture", "t2-add", "work", "--status", REL + "t2-add.md", "--task", 2)
		self.assertEqual((self.registered("t2-add")["status"], self.registered("t2-add")["project_id"]), ((self.places["alpha"] / "t2-add.md").as_posix(), "alpha"))
		self.run_kit("agent-add", "--from", "fixture", "t3-add", "work", "--status", self.places["beta"] / "t3-add.md", "--task", 3)
		self.assertEqual(self.registered("t3-add")["status"], (self.places["beta"] / "t3-add.md").as_posix())
		self.run_kit("agent-add", "--from", "fixture", "t1-add", "work", "--status", REL + "t1-add.md", "--task", 1)
		self.assertEqual(self.registered("t1-add")["status"], REL + "t1-add.md", "relative at the home, as before")
		for task, folder in ((2, self.places["beta"]), (2, self.places["home"]), (1, self.places["alpha"])):
			_, err = self.run_kit("agent-add", "--from", "fixture", "t9-bad", "work", "--status", folder / "t9-bad.md", "--task", task, ok=False)
			self.assertIn("agent status must be a file inside the project", err)
		self.run_kit("agent-add", "--from", "fixture", "t3-old", "work", "--status", REL + "t3-old.md", "--task", 3)
		self.assertEqual(self.registered("t3-old")["status"], (self.places["beta"] / "t3-old.md").as_posix(), "where every finder looks")
		self.run_kit("agent-add", "--from", "fixture", "plain", "work", "--status", self.places["beta"] / "plain.md", "--task", 3)
		self.run_kit("agent-add", "--from", "fixture", "t2-named", "work", "--status", self.places["alpha"] / "t2-named.md")
		self.assertEqual([self.registered(name)["project_id"] for name in ("plain", "t2-named")], ["beta", "alpha"], "--task, else the name")
		write(self.places["alpha"] / "t2-add.md", "- work\nSTATUS: DONE\n")
		out, _ = self.run_kit("status-all", "--full")
		self.assertIn("t2-add DONE", out)
		self.run_kit("agent-done", "t2-add")
		self.assertTrue(self.registered("t2-add")["done"])
		self.assertFalse(list(self.home.rglob("t2-add*")))

	def test_running_job_keeps_its_path(self):
		"""A job registered before its project was added keeps the registered path until it ends."""
		path = write(self.places["alpha"] / "t2-run.md")
		self.procs(row("t2-run", tasks=[2], pid=os.getpid()))
		for given in (REL + "t2-run.md", path):
			self.run_kit("agent-add", "--from", "fixture", "t2-run", "work", "--status", given, "--task", 2)
			self.assertEqual(self.registered("t2-run")["status"], REL + "t2-run.md")
		self.assertIn("t2-run", self.run_kit("status-all")[0])
		path.write_text("- work\nSTATUS: DONE\n", encoding="utf-8")
		self.run_kit("agent-done", "t2-run")
		self.assertTrue(self.registered("t2-run")["done"])

	def test_registered_again(self):
		"""An entry of the job tells the project of a later registration; a live file at the home and a report in a copy keep their paths."""
		from smk.agents import registry
		alpha, beta = self.places["alpha"], self.places["beta"]
		add = lambda name, status, **kw: self.quietly(registry.agent_add, "fixture", name, "work", str(status), me=self.m.session_pid(), quiet=True, **kw)  # noqa: E731
		cli = lambda name, status, *more, **kw: self.run_kit("agent-add", "--from", "fixture", name, "work", "--status", status, *more, **kw)  # noqa: E731
		for call in (add, cli):
			for before, given, want in ((row("job", "alpha", str(alpha / "job.md"), tasks=[3]), beta / "job.md", "beta"), (row("job", "alpha", str(alpha / "job.md")), alpha / "job-20261222.md", "alpha"),
			                            (row("job"), alpha / "job-20261222.md", "alpha")):
				write(alpha / "job.md")
				self.procs(before)
				call("job", given)
				self.assertEqual((self.registered("job")["project_id"], self.registered("job")["status"]), (want, given.as_posix()))
			entry, _ = self.decoy("t3-job", "- half\n", tasks=[3])
			self.procs(entry)
			call("t3-job", REL + "t3-job.md")
			self.assertEqual(self.registered("t3-job")["status"], REL + "t3-job.md", "its own registered path, not alpha's file")
			self.procs(row("job", "alpha", str(alpha / "job.md")))
			call("job", REL + "job-20261222.md")
			self.assertEqual(self.registered("job")["status"], (alpha / "job-20261222.md").as_posix(), "a relative path in the project of the entry")
			write(self.places["home"] / "t2-run.md")
			self.procs(row("t2-run", "alpha", tasks=[2]))
			call("t2-run", REL + "t2-run.md")
			self.assertEqual(self.registered("t2-run")["status"], REL + "t2-run.md")
			done = write(self.places["home"] / "t2-run.md", "STATUS: DONE\n")
			self.procs(row("t2-run", "alpha", tasks=[2], done=True))
			call("t2-run", REL + "t2-run.md")
			self.assertEqual((self.registered("t2-run")["status"], "Follow-up" in done.read_text(encoding="utf-8")), (REL + "t2-run.md", True))
		self.procs(row("job", "beta", str(beta / "job.md"), brief_path=str(self.briefs["beta"] / "job.md"), pid=self.m.session_pid()))
		add("renamed", beta / "job.md", by="agent-hook")
		self.assertEqual(self.registered("job")["project_id"], "beta")
		root = self.folder("copy")
		report = write(root / REL / "t3-job.md")
		self.procs(row("t3-job", "beta", str(report), status_root=str(root), tasks=[3], brief_path=str(self.briefs["beta"] / "t3-job.md"), pid=self.m.session_pid()))
		add("t3-renamed", report, by="agent-hook")
		self.assertEqual((self.registered("t3-job")["status"], self.registered("t3-job")["status_root"]), (report.as_posix(), str(root)), "found by its file")
		report.unlink()
		report.parent.rmdir()
		for rel in ("handbook/agent-status", "docs/agent-status"):	# the second one: registered by an earlier kit
			report = root / rel / "t3-c.md"
			report.parent.mkdir(parents=True)
			self.procs(*[row("t3-c", "beta", str(report), status_root=str(root), tasks=[3], done=True)] if rel.startswith("docs") else ())
			add("t3-c", report, tasks=[3], **({} if rel.startswith("docs") else dict(status_root=str(root))))
			self.assertEqual((self.registered("t3-c")["status"], self.registered("t3-c")["status_root"]), (report.as_posix(), str(root)))
			self.assertEqual(self.sf.registered_copy_status(str(report)), str(report))
		self.procs()
		add("t3-c", "handbook/agent-status/t3-c.md", tasks=[3], status_root=str(root))
		self.assertEqual(self.registered("t3-c")["status"], (root / "handbook" / "agent-status" / "t3-c.md").as_posix())
		self.procs()
		cli("t3-c", root / "handbook" / "agent-status" / "t3-c.md", "--task", 3, env={"AGENT_ROOT": str(root)})
		self.assertEqual(self.registered("t3-c")["status_root"], str(root))
		with self.assertRaisesRegex(self.m.KitError, "conflicts with registered job"):
			add("t3-d", self.beta / "deep" / "t3-d.md", tasks=[3], brief_path=str(self.briefs["beta"] / "t3-d.md"))
		for key in ("home", "alpha"):
			self.assertTrue(registry.set_status_path(row("x", key), str(write(self.places[key] / "x-new.md")), []), key)

	def test_external_run(self):
		"""An external run that was recorded for the home before its project was added is observed on."""
		from smk.agents import registry
		path = write(self.places["alpha"] / "t2-ext.md", "- half\n")
		registry.token_ledger_append("t2-ext", dict(project_id="home", kind="code"), [2], run_id="run-7", start=True)
		self.procs(row("t2-ext", tasks=[2], external=True, run_id="run-7", pid=self.m.session_pid()))
		self.quietly(registry.agent_add, "fixture", "t2-ext", "work", str(path), me=self.m.session_pid(), quiet=True, tasks=[2])
		entry = self.registered("t2-ext")
		self.assertEqual((entry["run_id"], self.sf.entry_key(entry), self.sf.status_abspath(entry)), ("run-7", "alpha", str(path)))
		write(self.places["alpha"] / "archive" / "2026-10" / "t2-ext.md")
		path.unlink()
		self.procs(dict(entry, agent_run=True, external=False, archived="2026-12-01 10:00:00"))
		self.quietly(registry.agent_add, "fixture", "t2-ext", "work", str(path), me=self.m.session_pid(), quiet=True, tasks=[2])
		self.assertEqual(self.sf.status_abspath(self.registered("t2-ext")), str(path), "an archived namesake is no other file")

	def test_validate_status_path(self):
		"""A path for a job of an added project becomes a full path there; the home and an unregistered project keep the relative one."""
		check = self.sf.validate_status_path
		beta = self.places["beta"]
		self.assertEqual((check(REL + "x.md", "beta"), check("handbook/agent-status/x.md", "beta"), check("notes/x.md", "beta")),
		                 ((beta / "x.md").as_posix(),) * 2 + ((self.beta / "notes" / "x.md").as_posix(),))
		self.assertEqual((check(REL + "x.md"), check(REL + "x.md", "gone"), check("notes/x.md")), (REL + "x.md",) * 2 + ("notes/x.md",))
		outside = self.root / "ext"
		with self.tooling(status_dir=str(outside)):
			self.assertEqual(check(str(outside / "x.md")), (outside / "x.md").as_posix())
		with self.assertRaisesRegex(self.m.KitError, "expected in"):
			check(str(outside / "x.md"), "beta")

	def test_brief(self):
		"""A brief names the absolute status file of its project, lies in that project's briefs folder and lists only its files."""
		write(self.places["home"] / "t9-board-home.md", "STATUS: DONE\n")
		write(self.places["beta"] / "t9-board-beta.md", "STATUS: DONE\n")
		self.run_kit("brief", "t3-board", "--task", 3, "--board", "board")
		text = (self.briefs["beta"] / "t3-board.md").read_text(encoding="utf-8")
		self.assertIn("Status file: %s/" % self.places["beta"].as_posix(), text)
		self.assertIn("t9-board-beta.md", text)
		self.assertNotIn("t9-board-home.md", text)
		entry = self.registered("t3-board")
		self.assertEqual((Path(entry["status"]).parent, entry["project_id"]), (self.places["beta"], "beta"))
		out, _ = self.run_kit("brief-check", "t3-board", ok=False)
		self.assertIn("work/briefs/t3-board.md: ", out, "it checks this brief: the template's placeholders are left")
		self.assertFalse([p for p in self.home.rglob("*t3-board*") if self.state not in p.parents])

	def test_continue(self):
		"""`--continue` finds the brief and the status file of a job in its project: a new entry, an old relative one and none at all."""
		for agent, rows in (("t2-new", [row("t2-new", "alpha", str(self.places["alpha"] / "t2-new.md"), tasks=[2])]),
		                    ("t2-old", [row("t2-old", tasks=[2])]), ("t2-none", [])):
			with self.subTest(agent):
				path = write(self.places["alpha"] / (agent + ".md"), "- half\nSTATUS: HANDOFF\n")
				first = write(self.briefs["alpha"] / (agent + ".md"), "# Brief\n1. MODEL: sonnet\n")
				self.procs(*rows)
				self.run_kit("brief", agent, "--continue", "--task", 2)
				text = (self.briefs["alpha"] / (agent + "-continue.md")).read_text(encoding="utf-8")
				self.assertIn(path.as_posix(), text)
				self.assertIn(first.as_posix(), text)
				self.assertIn("in %s" % self.alpha, text)
				entry = self.registered(agent)
				self.assertEqual(self.sf.status_abspath(entry), str(path))
				self.assertEqual(entry["project_id"], "alpha")
				self.assertFalse(self.sf.status_handoff(entry), "the hand-off is over")
				self.assertFalse(self.sf.status_abspath(row(agent, "beta")) == str(path))
		self.assertFalse(self.briefs["home"].exists() and list(self.briefs["home"].iterdir()))
		self.assertFalse(self.places["home"].exists() and list(self.places["home"].iterdir()))



	def test_continue_project(self):
		"""The project of a continued job: its task, the selected project, else its file; the brief and the status file named are its own."""
		hand = lambda key, name, text="STATUS: HANDOFF\n": write(self.places[key] / (name + ".md"), text)  # noqa: E731
		more = lambda key, name: (self.briefs[key] / (name + "-continue.md")).read_text(encoding="utf-8")  # noqa: E731
		path = hand("alpha", "t9-lost")
		self.run_kit("brief", "t9-lost", "--continue")
		self.assertIn(path.as_posix(), more("alpha", "t9-lost"))
		self.assertFalse(list(self.home.rglob("*t9-lost*")), "nothing of alpha's job at the home")
		path = hand("alpha", "t9-chosen")
		hand("beta", "t9-chosen")
		self.run_kit("brief", "t9-chosen", "--continue", env={"SESSION_MASTER_PROJECT_ID": "alpha"})
		self.assertIn(path.as_posix(), more("alpha", "t9-chosen"))
		hand("alpha", "moved")
		self.procs(row("moved", "alpha", str(self.places["alpha"] / "moved.md"), tasks=[3]))
		self.run_kit("brief", "moved", "--continue")
		self.assertTrue((self.briefs["beta"] / "moved-continue.md").is_file(), "the task of the entry decides")
		far = hand("home", "t9-far")
		self.procs(row("t9-far", "alpha"))
		self.run_kit("brief", "t9-far", "--continue")
		self.assertIn(str(far), more("alpha", "t9-far"), "started at the home before the project was added")
		hand("alpha", "t3-j")
		own = hand("beta", "t3-j")
		first = write(self.briefs["beta"] / "t3-j.md", "# b\n1. MODEL: haiku\n")
		other = write(self.briefs["alpha"] / "t3-j.md", "# a\n1. MODEL: haiku\n")
		self.procs(row("t3-j", "beta", tasks=[3]))
		foreign, draft = self.alpha / "d.md", self.beta / "work" / "d.md"
		self.assertIn("another project", self.run_kit("brief", "t3-j", "--continue", "--write", foreign, ok=False)[1])
		self.assertFalse(foreign.exists())
		self.run_kit("brief", "t3-j", "--continue", "--write", draft)
		text = draft.read_text(encoding="utf-8")
		draft.unlink()
		self.assertEqual((first.as_posix() in text, own.as_posix() in text, other.as_posix() in text), (True, True, False))
		first.unlink()
		write(own, "STATUS: HANDOFF\n")
		self.run_kit("brief", "t3-j", "--continue")
		self.assertNotIn(other.as_posix(), more("beta", "t3-j"), "never the brief of another project")
		write(own, "STATUS: DONE\n")
		self.assertIn("ends with `STATUS: DONE`", self.run_kit("brief", "t3-j", "--continue", ok=False)[1], "its own file, not alpha's")
		report = write(self.folder("copy") / REL / "t1-j.md", "STATUS: HANDOFF\n")
		self.procs(row("t1-j", "home", str(report), tasks=[1]))
		self.run_kit("brief", "t1-j", "--continue")
		self.assertIn(str(report), more("home", "t1-j"))

	def test_continues_full_path(self):
		"""`--continues` takes a full path, also when other projects have the name, with one added project as with two."""
		paths = [write(self.places[key] / "t9-first.md", "STATUS: DONE\n") for key in self.places]
		registry = self.sf.home.PROJECTS
		for rows in (registry.rows, {key: registry.rows[key] for key in ("home", "alpha")}):
			with mock.patch.object(registry, "rows", rows):
				for path in paths[:len(rows)]:
					self.procs()
					shutil.rmtree(self.briefs["home"], ignore_errors=True)
					self.run_kit("brief", "t1-next", "--task", 1, "--continues", path)
					given = REL + "t9-first.md" if path == paths[0] else path.as_posix()
					self.assertEqual(self.registered("t1-next")["continues"], [given])
					self.assertIn(given, (self.briefs["home"] / "t1-next.md").read_text(encoding="utf-8"))

	def test_brief_of_a_removed_project(self):
		"""brief-check of a job whose project is no longer registered, or has no brief, says which file is missing."""
		self.procs(row("t3-gone", "gone", tasks=[3]), row("t3-none", "beta", tasks=[3]))
		self.assertIn("briefs/t3-gone.md", self.run_kit("brief-check", "t3-gone", ok=False)[1])
		self.assertIn("work/briefs/t3-none.md", self.run_kit("brief-check", "t3-none", ok=False)[1])

	def test_successor(self):
		"""A successor in the project closes the hand-off of an entry that was recorded for the home."""
		path = write(self.places["alpha"] / "t2-first.md", "STATUS: HANDOFF\n")
		write(self.places["alpha"] / "t2-second.md", "- goes on\nSTATUS: DONE\n")
		first = row("t2-first", tasks=[2])
		from smk.upkeep import agent_completion as completion
		for continues in (REL + "t2-first.md", str(path)):
			second = row("t2-second", "alpha", str(self.places["alpha"] / "t2-second.md"), tasks=[2], continues=[continues], pid=os.getpid())
			self.assertEqual(completion.successors(first, [first, second]), [second])
			self.assertEqual(completion.successors(first, [first, dict(second, project_id="beta")]), [])
			self.procs(first, second)
			self.assertNotIn("brief t2-first --continue", self.run_kit("status-all")[0])
		self.procs(first)
		self.assertIn("brief t2-first --continue", self.run_kit("status-all")[0])

	# ---- hooks ----
	def hook(self, description, status, cwd=None):
		"""The Agent hook after a native agent was started with a brief that names the path STATUS."""
		prompt = "Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md`.\nStatus file: %s\nSTOP AFTER: report.\n" % status
		payload = {"hook_event_name": "PostToolUse", "tool_name": "Agent", "cwd": str(cwd or self.home), "tool_response": {"agentId": "native-1"},
		           "tool_input": {"description": description, "prompt": prompt, "model": "sonnet"}}
		return self.run_kit("agent-hook", stdin=json.dumps(payload))

	def test_native_relative_path(self):
		"""The Agent hook registers the file that the agent was told: a relative path starts at its working folder."""
		self.hook("T2 nat", REL + "t2-nat.md")
		self.assertEqual((self.registered("t2-nat")["status"], self.registered("t2-nat")["project_id"]), (REL + "t2-nat.md", "alpha"))
		write(self.places["home"] / "t2-nat.md", "- work\nSTATUS: DONE\n")
		self.assertIn("t2-nat DONE", self.run_kit("status-all", "--full")[0])
		self.procs()
		self.hook("T2 nat", REL + "t2-nat.md", self.alpha)
		self.assertEqual(self.registered("t2-nat")["status"], (self.places["alpha"] / "t2-nat.md").as_posix())
		self.procs(row("t3-told", "beta", (self.places["beta"] / "t3-told.md").as_posix(), tasks=[3], pid=self.m.session_pid(), lstart=self.m.proc_start_time(self.m.session_pid())))
		known = self.registered("t3-told")
		for cwd, at_home in ((self.home, False), (self.alpha, False), (self.home, True)):
			self.procs(known)
			if at_home:
				write(self.places["home"] / "t3-told.md", "STATUS: DONE\n")
			self.hook("T3 told", REL + "t3-told.md", cwd)
			entry = self.registered("t3-told")
			self.assertEqual((entry["status"], entry.get("agent_id")), ((self.places["beta"] / "t3-told.md").as_posix(), "native-1"), "a registered job keeps its file")

	def test_hooks(self):
		"""The Agent hook registers a job of an added project; the brief hook reads its job; its status lines are no draft."""
		status = (self.places["beta"] / "t3-hook.md").as_posix()
		self.hook("T3 hook", status)
		entry = self.registered("t3-hook")
		self.assertEqual((entry["status"], entry["project_id"]), (status, "beta"))
		from smk.hooks import after_tool
		_, data = self.m.P.normalize_hook_payload({"hook_event_name": "PostToolUse", "session_id": "s", "agent_id": "a", "cwd": str(self.home),
		                                           "tool_name": "Write", "tool_input": {"file_path": status, "content": "x"}})
		read = dict(data, tool_name="Read", tool_input={"file_path": "x"}, tool_response="x" * 90000)
		self.assertIsNone(after_tool._agent_draft_nudge(data, data))
		self.assertIn("SAVE AN EARLY DRAFT", after_tool._agent_draft_nudge(read, read) or "", "a status line is no draft")

	def test_brief_hook_job(self):
		"""The brief hook takes the job name from the path after "Status file:", else from the first status path of any project."""
		beta, alpha = (self.places[key].as_posix() + "/" for key in ("beta", "alpha"))
		cases = {"Status file: %st9-rel.md" % REL: "t9-rel", "Status file: %s/t9-home.md" % self.places["home"].as_posix(): "t9-home",
		         "Status file: %st9-alpha.md" % alpha: "t9-alpha", "Status file: `%st9-beta.md`" % beta: "t9-beta",
		         "Status file: %st1-mine.md\nThen read: earlier status files: %st2-old.md, %st3-old.md." % (REL, alpha, beta): "t1-mine",
		         "Read %st0-first.md\nStatus file: %st3-job.md" % (REL, beta): "t3-job", "Read %st2-old.md\nStatus file: %st3-job.md" % (alpha, beta): "t3-job",
		         "Then read: earlier status files: %st2-old.md.\nStatus file: %st3-job.md" % (alpha, beta): "t3-job",
		         "Write to %st3-job.md. See also %st2-old.md and %st1-x.md" % (beta, alpha, REL): "t3-job"}
		with mock.patch.dict(sys.modules):
			from smk.hooks import agent_brief
			self.assertEqual({text: agent_brief._brief_job(text) for text in cases}, cases)
			# a brief that the kit wrote with --continues: the rules and the task of the new job count, not those of the earlier one
			self.procs(row("t2-old", "alpha", str(write(self.places["alpha"] / "t2-old.md", "STATUS: DONE\n")), tasks=[2], done=True))
			for agent, key, hint in (("t3-mine", "beta", "T3"), ("t1-mine", "home", "T1")):
				self.run_kit("brief", agent, "--task", hint[1:], "--kind", "docs", "--continues", "t2-old", "--model", "sonnet")
				text = (self.briefs[key] / (agent + ".md")).read_text(encoding="utf-8").replace(str(self.beta / "handbook" / "hard-rules.md"), "RULES").replace("--project beta", "")
				self.assertIn("(missing %s)" % hint, agent_brief.task_name_hint(dict(prompt=text, description="work")))
				self.assertEqual("works in project beta" in agent_brief.project_rules_block(dict(prompt=text)), key == "beta")

	def test_brief_hook_folder(self):
		"""The brief hook takes the status folder from the home's `folders`, else from its older tooling setting, and the job from the line that
		names the status file, wherever the brief names other files."""
		hook = tkit.load_path("fixture_agent_brief", self.kit / "smk" / "hooks" / "agent_brief.py")
		other = (self.places["alpha"] / "t2-other.md").as_posix()
		with self.tooling(status_dir="notes/st"):
			self.assertEqual(hook._brief_job("read `notes/st/t1-a.md`"), "t1-a")
			with mock.patch.dict(self.sf.home.CONFIG, folders={"agent-status": "notes/own"}):
				self.assertEqual(hook._brief_job("read notes/st/t1-a.md, notes/own/t1-b.md"), "t1-b")
		for text in ("Write it at the top of your status file. Earlier: %s\n   Status file: %st1-b.md\n", "The earlier status file of this area is %s.\nStatus file: `%st1-b.md`"):
			self.assertEqual(hook._brief_job(text % (other, REL)), "t1-b")

	def test_draft_nudge(self):
		"""Only an edit inside the status folders is no draft, whatever link leads there."""
		from smk.hooks import after_tool

		def draft(*paths, folders=None):
			"""True when the agent's edit of PATHS counts as an early draft."""
			_, data = self.m.P.normalize_hook_payload({"hook_event_name": "PostToolUse", "session_id": os.urandom(4).hex(), "agent_id": "a", "cwd": str(self.home),
			                                           "tool_name": "Write", "tool_input": {"file_path": str(paths[0]), "content": "x"}})
			read = dict(data, tool_name="Read", tool_input={"file_path": "x"}, tool_response="x" * 90000)
			with mock.patch.object(after_tool.common, "_edit_paths", lambda _: [os.path.realpath(p) for p in paths]), \
			     mock.patch.object(after_tool.status_files, "status_dirs", folders or self.sf.status_dirs):
				after_tool._agent_draft_nudge(data, data)
				return "SAVE AN EARLY DRAFT" not in (after_tool._agent_draft_nudge(read, read) or "")

		self.assertEqual([draft(self.places[key] / "x.md") for key in self.places], [False] * 3)
		self.assertTrue(draft(self.beta / "handbook" / "agent-status-old" / "x.md"))
		self.assertTrue(draft(self.places["beta"] / "x.md", self.beta / "src" / "a.py"), "code as well")
		real, link = self.folder("real"), self.root / "link"
		link.symlink_to(real)
		self.addCleanup(link.unlink)
		self.assertFalse(draft(link / "x.md", folders=lambda: [("home", str(link))]))

	# ---- copies, reports, times ----
	def test_collect(self):
		"""The report written in a copy goes to the project of the job; a relative path of its entry names where the job has its file already."""
		root = self.folder("copy")
		for key, rel in (("home", "docs/agent-status"), ("alpha", "docs/agent-status"), ("beta", "handbook/agent-status"), ("beta", "docs/agent-status")):
			with self.subTest(key=key, rel=rel):
				report = write(root / rel / "t9-job.md", "STATUS: DONE\n")
				for other in self.places:
					write(self.places[other] / "t9-job.md", "- of %s\n" % other)
				(self.places[key] / "t9-job.md").unlink()
				self.assertTrue(self.sf.collect_status("t9-job", str(root), str(report), key=key, force=True))
				texts = {k: (folder / "t9-job.md").read_text(encoding="utf-8") for k, folder in self.places.items()}
				self.assertEqual(texts, dict({k: "- of %s\n" % k for k in self.places}, **{key: "STATUS: DONE\n"}))
				self.assertFalse(self.sf.collect_status("t9-job", str(root), str(report), key=key), "the same report is there")
				report.unlink()
		report = write(root / REL / "t9-job.md", "STATUS: DONE\n")
		for key, at in (("home", "home"), ("alpha", "home"), ("alpha", "alpha")):	# registered with a relative path: the live file at the home comes first
			for place in self.places.values():
				shutil.rmtree(place, ignore_errors=True)
			old = write(self.places[at] / "t9-job.md", "- started\n")
			write(self.places["beta"] / "t9-job.md", "- another job\n")
			with self.assertRaises(FileExistsError):
				self.sf.collect_status("t9-job", str(root), REL + "t9-job.md", key=key)
			self.assertTrue(self.sf.collect_status("t9-job", str(root), REL + "t9-job.md", key=key, force=True))
			self.assertEqual(old.read_text(encoding="utf-8"), "STATUS: DONE\n")
			self.assertEqual((self.places["beta"] / "t9-job.md").read_text(encoding="utf-8"), "- another job\n")
		for key in ("home", "alpha"):
			shutil.rmtree(self.places[key], ignore_errors=True)
		self.assertTrue(self.sf.collect_status("t9-job", str(root), REL + "t9-job.md"), "the home has no file yet: another project's is none")
		shutil.rmtree(self.places["home"])
		self.assertTrue(self.sf.collect_status("t9-job", str(root), str(report), key="gone"))
		self.assertTrue((self.places["home"] / "t9-job.md").is_file(), "a project that is no longer registered")
		outside = self.root / "outside.md"
		for place, given in ((self.places["home"], str(report)), (root / REL, str(root / REL / "t9-link.md"))):
			link = place / ("t9-job.md" if place != root / REL else "t9-link.md")
			link.unlink(missing_ok=True)
			link.symlink_to(write(outside, "STATUS: DONE\n- not touched\n"))
			with self.assertRaises(OSError):
				self.sf.collect_status("t9-job", str(root), given, force=True)
			link.unlink()
		self.assertIn("not touched", outside.read_text(encoding="utf-8"))

	def test_collect_settings(self):
		"""The home's other status folder, also one outside the home, changes nothing for the report of an added project."""
		root = self.folder("copy")
		report = write(root / "handbook" / "agent-status" / "t9-job.md", "STATUS: DONE\n")
		with self.tooling(status_dir=str(self.root / "ext")):
			self.assertTrue(self.sf.collect_status("t9-job", str(root), str(report), key="beta"))
		self.assertTrue((self.places["beta"] / "t9-job.md").is_file())
		report = write(root / "notes" / "st" / "t9-job.md", "STATUS: DONE\n")
		old = write(self.home / "notes" / "st" / "t9-job.md", "STATUS: HANDOFF\n")
		self.addCleanup(shutil.rmtree, self.home / "notes")
		with self.tooling(status_dir="./notes/st"):
			self.assertEqual(self.sf.copy_status_path("t9-job", str(root), "notes/st/t9-job.md"), str(report))
			self.sf.collect_status("t9-job", str(root), str(report), force=True)
		self.assertEqual(old.read_text(encoding="utf-8"), "STATUS: DONE\n")

	def test_report_never_lost(self):
		"""A report in a folder of the copy that an earlier kit used is collected; one that nothing names keeps the work folder and is told."""
		from smk.agents import results
		sweep, root = self.m._submod("work_sweep"), self.folder("copy")
		report = write(root / REL / "t3-cp.md", "- found it\nSTATUS: DONE\n")
		entry = row("t3-cp", "beta", str(report), status_root=str(root), tasks=[3])
		self.assertEqual(sweep._status_reason([entry]), "status not copied to project")
		self.procs(entry)
		results.finish_agent("t3-cp", "agent-done")
		self.assertEqual((self.places["beta"] / "t3-cp.md").read_text(encoding="utf-8"), "- found it\nSTATUS: DONE\n")
		self.assertIsNone(sweep._status_reason([entry]))
		(self.places["beta"] / "t3-cp.md").unlink()
		for status in (str(root / "handbook" / "agent-status" / "t3-cp.md"), str(self.places["beta"] / "t3-cp.md")):
			lost = dict(entry, status=status, final="STATUS: DONE")
			self.assertIn("status left in the copy (%s is not the registered status file" % report, sweep._status_reason([lost]) or "", status)
			self.procs(lost)
			with mock.patch.object(self.sf, "status_final", side_effect=lambda p, *a, **kw: "STATUS: DONE"):
				_, err = self.quietly(results.finish_agent, "t3-cp", "agent-done")
			self.assertIn("t3-cp status left in the copy", err)
		write(report, "- half\n")
		self.assertFalse(self.sf.collect_status("t3-cp", str(root), str(self.places["beta"] / "t3-cp.md"), key="beta"), "a report that is not finished holds nothing")
		write(report, "STATUS: DONE\n")
		write(self.places["beta"] / "t3-cp.md", "STATUS: DONE\n")
		self.assertIsNone(sweep._status_reason([lost]), "its registered file is in the project")
		far = write(self.places["home"] / "t2-far.md", "STATUS: DONE\n")
		for top in (root, self.home):
			self.assertFalse(self.sf.collect_status("t2-far", str(top), str(far), key="alpha"), "no report of a copy")
			self.procs(row("t2-far", "alpha", str(far), status_root=str(top)))
			self.assertIsNone(self.sf.registered_copy_status(str(far)))
		self.assertFalse((self.places["alpha"] / "t2-far.md").exists())
		moved = row("t9-job", status=str(write(root / REL / "t9-job.md", "STATUS: DONE\n")), status_root=str(root), tasks=[2])
		self.procs(moved)
		results.finish_agent("t9-job", "agent-done")
		self.assertTrue((self.places["alpha"] / "t9-job.md").is_file(), "recorded for the home before the project was added")
		self.assertIsNone(sweep._status_reason([moved]))

	def test_copy_leaves_out(self):
		"""A copy leaves out the status folder of its own project only, not a folder of that name somewhere else."""
		copies = self.m._submod("copies")
		names = lambda top, source=None: sorted(rel for rel, _ in copies._walk(str(top), source=source and str(source)) if rel.startswith("src/") or "agent-status" in rel and not rel.startswith("session-master-kit/"))  # noqa: E731
		for repo in (self.home, self.alpha, self.beta):
			self.addCleanup(shutil.rmtree, repo / "src", True)
			for rel in ("src/docs/agent-status/a.py", "src/agent-status/b.py", "docs/agent-status/x.md", "docs/agent-status-old/x.md", "handbook/agent-status/x.md"):
				write(repo / rel)
		self.addCleanup(shutil.rmtree, self.home / "handbook", True)
		self.addCleanup(shutil.rmtree, self.alpha / "handbook", True)
		code = ["src/agent-status/b.py", "src/docs/agent-status/a.py"]
		self.assertEqual([names(repo) for repo in (self.home, self.alpha)], [["docs/agent-status-old/x.md", "handbook/agent-status/x.md"] + code] * 2)
		self.assertEqual(names(self.beta), ["docs/agent-status-old/x.md", "docs/agent-status/x.md"] + code)
		self.assertEqual(names(self.home, self.beta), ["docs/agent-status-old/x.md", "docs/agent-status/x.md"] + code, "a copy is walked with the rule of its source")
		for repo in (self.home, self.alpha, self.beta):
			shutil.rmtree(repo / "docs" / "agent-status-old")
		files = {rel: ["", 0, 0, 0] for rel in ("handbook/agent-status/gone.md", "docs/agent-status/gone.md")}
		write(self.folder("a-copy") / "handbook" / "agent-status" / "t3-new.md")
		changes = copies.scan_changes(dict(job="t3-x", path=str(self.root / "a-copy"), source=str(self.beta), manifest=dict(files=files)))
		self.assertEqual([c["path"] for c in changes], ["docs/agent-status/gone.md"])

	def test_trace_timing_metadata(self):
		"""The task trace, the work times and the model lookup read the status file and the brief of any project."""
		text = "MODEL: claude-sonnet-5\n- 2026-12-01 10:00 start\n- 2026-12-01 10:05 more\nSTATUS: DONE\n"
		live = write(self.places["beta"] / "t9-live.md", text)
		kept = write(self.places["alpha"] / "archive" / "2026-11" / "t9-kept.md", text)
		self.procs(row("t9-live", "beta"), row("t9-kept", "alpha", done=True))
		trace = self.m._submod("task_trace")
		self.assertEqual(trace._status_last_line("t9-live", None), (str(live), "STATUS: DONE"))
		self.assertEqual(trace._status_last_line("t9-kept", row("t9-kept", "alpha", done=True)), (str(kept), "STATUS: DONE"))
		self.assertEqual(trace._status_last_line("t9-kept", None), (str(kept), "STATUS: DONE"))
		from smk.ledger import timing
		timing._STATUS_PATHS.clear()
		self.assertEqual([len(timing.status_activity(job)) for job in ("t9-live", "t9-kept")], [2, 2])
		self.procs()
		timing._STATUS_PATHS.clear()
		self.assertEqual(len(timing.status_activity("t9-live")), 2, "found by name without an entry")
		from smk.ledger import host
		other = self.root / "installed"
		for name in ("t9-live", "t9-named"):
			write(other / "notes" / (name + ".md"), "- 2026-01-01 00:01 mark\n")
		rows = [{"kind": "agent", "agent": "t9-moved", "status": "notes/t9-live.md"}, {"kind": "agent", "agent": "t9-named", "status": "notes/t9-gone.md"}]
		timing._STATUS_PATHS.clear()
		with host.read_scope(REPO=str(other), TOOLING={"status_dir": "notes"}, read_procs=lambda: rows):
			self.assertEqual([len(timing.status_activity(job)) for job in ("t9-moved", "t9-named", "t9-kept")], [1, 1, 0], "another installation: only its own files")
		timing._STATUS_PATHS.clear()
		write(self.briefs["beta"] / "t9-brief.md", "1. MODEL: claude-opus-5\n")
		notes = self.m._submod("agent_metadata").Sources()._notes
		self.assertEqual(notes("t9-brief", row("t9-brief", "beta")).get("model"), "claude-opus-5")
		self.assertEqual(notes("t9-kept", row("t9-kept", "alpha", done=True)).get("model"), "claude-sonnet-5")

	def test_own_file_by_name(self):
		"""The task trace and the work times of a registered job never read the file of that name in another project."""
		from smk.ledger import timing
		trace = self.m._submod("task_trace")
		text = "- 2026-12-01 10:00 start\n- 2026-12-01 10:05 more\nSTATUS: FAILED alpha's disk\n"
		other = write(self.places["alpha"] / "t3-same.md", text)

		def seen(agent, *rows):
			"""(file of the trace, number of work times) of AGENT with the registry ROWS."""
			self.procs(*rows)
			timing._STATUS_PATHS.clear()
			return trace._status_last_line(agent, next((e for e in rows if e["agent"] == agent), None))[0], len(timing.status_activity(agent))

		self.assertEqual(seen("t3-same", row("t3-same", "beta", str(self.places["beta"] / "t3-same.md"), tasks=[3])), (str(self.places["beta"] / "t3-same.md"), 0))
		self.assertEqual(seen("t3-same", dict(row("t3-same", "beta", tasks=[3]), status=None)), (str(self.places["beta"] / "t3-same.md"), 2), "no path noted: the times go by the name")
		self.assertNotIn("alpha's disk", self.run_kit("t-trace", 3)[0])
		self.assertEqual(seen("t3-same"), (str(other), 2), "without an entry the one project that has it")
		dated = row("t3-same", "beta", str(self.places["beta"] / "t3-same-20261222.md"), tasks=[3])
		own = write(self.places["beta"] / "t3-same.md", text)
		self.assertEqual(seen("t3-same", dated), (str(own), 2), "by its name in its own project")
		self.assertEqual(seen("t3-same"), ("", 0), "two projects have it")
		report = write(self.places["beta"] / "t3-same-20261222.md", "STATUS: DONE\n")
		self.assertEqual(seen("t3-same", dated), (str(report), 0), "the registered file first")

	def test_entries_from_before(self):
		"""An entry recorded for the home before its project was added is shown and compared as one of its project."""
		from smk.agents import overview, state
		from smk.dashboard import snapshot_live, snapshot_parts, task_dialog
		from smk.session import processes
		alive = dict(worker_pid=os.getpid(), worker_lstart=processes.proc_start_time(os.getpid()))
		write(self.places["beta"] / "t3-job.md", "changed src/new.py\n")
		write(self.beta / "src" / "new.py", "x\n")
		self.addCleanup(shutil.rmtree, self.beta / "src", True)
		seen = []
		for entry in (row("t3-job", "beta", tasks=[3], **alive), row("t3-job", tasks=[3], **alive)):
			self.procs(entry)
			facts = state.resolve(entry, str(self.home), str(self.state), locate=self.sf.status_abspath)
			with mock.patch.object(snapshot_live, "_observe_agents", return_value=[]):
				live = snapshot_live._collect_live()
			context = snapshot_parts._context_part({"_lock": {"provider": "claude"}, "_agents": {"t3-job": entry}, "_inbox": ([], 0)}, [], [], quick=True)
			seen.append(dict(dialog=len(task_dialog._detail(task_dialog._current(), 3, {})[0]["live_workers"]),
			                 panel=[len(t["live_workers"]) for t in live["tasks_detail"] if t["id"] == 3], shown=[p["project_id"] for p in live["procs"] if p.get("name") == "t3-job"],
			                 contexts=re.findall(r"'project_id': '(\w+)', 'name': 't3-job'", str(context)),
			                 drift=state.reconcile([(entry, facts)], [], {3: dict(open=True, project_id="beta")}, 0, 0)["drift"],
			                 files=[p for _, p in self.sf.recent_files(entry)], signs=bool(overview.agent_live_signs(entry, 600)),
			                 listed=[line for line in self.run_kit("procs")[0].splitlines() if "t3-job" in line]))
			with mock.patch.object(snapshot_parts.shared.P.get_provider("gpt"), "_session_transcript", return_value=None) as transcript:
				snapshot_parts._live_codex_stats(dict(entry, agent_id="native-1"))
			self.assertEqual(transcript.call_args[0][1][0], str(self.beta), "where its transcript is looked for")
		self.assertEqual(seen[0], seen[1])
		self.assertEqual((seen[1]["dialog"], seen[1]["panel"], seen[1]["shown"], seen[1]["contexts"], seen[1]["drift"], len(seen[1]["files"])), (1, [1], ["beta"], ["beta"], [], 1))
		self.assertTrue(seen[1]["listed"][0].startswith("[beta] agent t3-job"), seen[1]["listed"])
		self.assertIn("status file: %s" % (self.places["beta"] / "t3-job.md").as_posix(), "\n".join(seen[1]["listed"]))
		self.addCleanup(write(self.home / "half.md", "STATUS: HANDOFF\n").unlink)
		self.assertEqual(state.resolve(row("x", status="half.md"), str(self.home), str(self.state))["state"], "HANDOFF", "without a locator below the project")

	def test_recent_files(self):
		"""The newest work files of an agent are looked for in the project it works in."""
		write(self.beta / "src" / "new.py", "x\n")
		write(self.home / "src" / "new.py", "x\n", age=5)
		self.addCleanup(shutil.rmtree, self.home / "src", True)
		write(self.places["beta"] / "t9-job.md", "changed src/new.py\n")
		self.assertEqual([os.path.normpath(os.path.join(str(self.home), p)) for _, p in self.sf.recent_files(row("t9-job", "beta"))], [str(self.beta / "src" / "new.py")])
		self.sf.recent_files(row("x", "gone"))	# a project that is no longer registered

	# ---- an old relative entry whose name another project has too: only the entry leads to its file ----
	def decoy(self, agent, text="STATUS: DONE\n", age=0, other="- another job\n", **fields):
		"""(old relative entry of beta's AGENT, its file with TEXT); alpha has a file of the same name with the text OTHER."""
		write(self.places["alpha"] / (agent + ".md"), other)
		return row(agent, "beta", **fields), write(self.places["beta"] / (agent + ".md"), text, age)

	def test_readers(self):
		"""Every reader of one entry opens the file of its own project."""
		text = "- half\nMODEL: claude-opus-5\nlook at src/tool.py and handbook/agent-status/t9-job.md\nSTATUS: DONE all of it\n"
		entry, path = self.decoy("t9-job", text, age=600)
		self.addCleanup(shutil.rmtree, self.beta / "src", True)
		self.addCleanup(shutil.rmtree, self.beta / "tools", True)
		write(self.beta / "src" / "tool.py")
		write(self.beta / "tools" / "t9-job" / "run.py")
		self.assertAlmostEqual(self.sf._status_mtime(entry), path.stat().st_mtime, delta=1)
		self.assertIn("STATUS: DONE all of it", self.sf.done_report_text(entry))
		self.assertEqual(self.sf.status_last(entry), "STATUS: DONE all of it")
		self.assertEqual({os.path.basename(p) for _, p in self.sf.recent_files(entry, 9)}, {"tool.py", "run.py"}, "its own status file is no work file")
		self.assertEqual(list(self.sf._status_entries([entry])), [str(path)])
		self.assertIn("src/tool.py", sys.modules["smk.agents.hints"]._agent_texts(entry))
		self.assertEqual(self.m._submod("agent_metadata").Sources()._notes("t9-job", entry).get("model"), "claude-opus-5")
		self.procs(dict(entry, tasks=[3]))
		traced = self.m._submod("task_trace").trace(3)["agents"][0]
		self.assertEqual((traced["status_file"], traced["last_line"]), (str(path), "STATUS: DONE all of it"))
		from smk.ledger import replay
		self.assertEqual(replay._finished_jobs({"t9-job"}), {"t9-job"})

	def test_briefs_of_readers(self):
		"""The readers of a brief take the one of the job's own project, also for an entry recorded for the home."""
		texts, notes = sys.modules["smk.agents.hints"]._agent_texts, self.m._submod("agent_metadata").Sources()._notes
		write(self.briefs["alpha"] / "t9-job.md", "see src/alpha.py\n1. MODEL: claude-haiku-5-5\n")
		for entry in (row("t9-job", "beta"), row("t9-job", tasks=[3])):
			self.assertEqual((texts(entry), notes("t9-job", entry)), ("", {}), "never alpha's brief")
		self.assertEqual(notes("t9-job", {}).get("model"), "claude-haiku-5-5", "a job without an entry: the one brief of that name")
		write(self.briefs["beta"] / "t9-job.md", "see src/beta.py\n1. MODEL: claude-opus-5\n")
		for entry in (row("t9-job", "beta"), row("t9-job", tasks=[3])):
			self.assertIn("src/beta.py", str(texts(entry)))
			self.assertEqual(notes("t9-job", entry).get("model"), "claude-opus-5")
		self.assertEqual(texts(dict(kind="agent", status=REL + "x.md")), "", "an entry without a name")

	def test_keep_list(self):
		"""The jobs of added projects that an open question names or whose file says "ready to install" are kept."""
		workdirs, ledger = sys.modules["smk.agents.workdirs"], self.m._submod("ledger")
		write(self.places["beta"] / "t3-boardjob.md")
		self.assertNotIn("t3-boardjob", workdirs.keep_jobs(strict=True))
		with mock.patch.object(ledger, "q_load", lambda *_, **__: ("", ["### Q7 | What about t3-boardjob ?\n"], [])), \
		     mock.patch.object(ledger, "conversations", lambda: ({}, {})), mock.patch.object(ledger, "q_num", lambda _: 7):
			self.assertIn("t3-boardjob", workdirs.keep_jobs(strict=True))
		write(self.places["beta"] / "t3-boardjob.md", "ready to install\n")
		self.assertIn("t3-boardjob", workdirs.keep_jobs(strict=True))

	def test_task_loop(self):
		"""The task loop finds the file of an old relative entry as status-all does: hand-off, final state, activity, report, successor."""
		loop = tkit.load_path("fixture_task_progress", KIT.parent / "examples" / "plugins" / "task_progress.py")
		titles = {3: dict(open=True, project_id="beta", ledger_status="in_progress")}
		lines = lambda *rows: loop._handoff_lines(list(rows), titles, str(self.home), self.m)  # noqa: E731
		report = "DONE: built\nCHECKS: ok\nJUDGEMENT CALLS: none\nRULES: none\nQUESTIONS: none\nCOST: 1\n"
		for project in ("beta", "home"):
			with self.subTest(project):
				half, half_path = self.decoy("t3-half", "- half\nSTATUS: HANDOFF\n", tasks=[3])
				ended, path = self.decoy("t3-end", report + "STATUS: DONE\n", tasks=[3], worker_exit=1, worker_rc=0)
				half, ended = dict(half, project_id=project), dict(ended, project_id=project)
				self.assertTrue(any(l.startswith("t3-half handed off") for l in lines(half)))
				self.assertEqual((loop._agent_final(ended, str(self.home)), loop._completion_text(ended, str(self.home), self.sf._ends_with_report)), ("STATUS: DONE", True))
				self.assertAlmostEqual(loop._agent_activity(dict(ended, added=None), str(self.home)), path.stat().st_mtime, delta=1)
				self.assertIsNotNone(loop._clean_worker_report(ended, str(self.home)))
				path.write_text("- busy\n" + report, encoding="utf-8")
				self.assertTrue(loop._completion_text(ended, str(self.home), self.sf._ends_with_report))
				path.write_text("- goes on\nSTATUS: DONE\n", encoding="utf-8")
				for continues in (REL + "t3-half.md", str(half_path)):
					self.assertNotIn("--continue", str(lines(half, dict(ended, project_id="beta", continues=[continues]))))
				self.assertIn("--continue", str(lines(half, dict(ended, project_id="alpha", tasks=[2], continues=[str(half_path)]))))
				self.assertIn("--continue", str(lines(half, dict(ended, continues=[REL + "t3-end.md"]))), "a job does not continue its own file")
		from smk.session import processes
		again = dict(half, agent="t3-again", worker_pid=os.getpid(), worker_lstart=processes.proc_start_time(os.getpid()), continues=[REL + "t3-half.md"])
		self.assertIn("brief t3-half --continue", str(lines(half, again)), "the file of a running job itself")
		self.assertIsNone(loop._agent_activity(dict(status=5), str(self.home)), "a damaged entry")
		other = self.folder("another-kit")
		write(other / REL / "t3-end.md", "STATUS: FAILED\n")
		self.assertEqual(loop._agent_final(ended, str(other)), "STATUS: FAILED", "another installation: its own files")
		self.assertIsNone(loop._agent_final(dict(ended, status=None), str(self.home)))

	def test_other_installation(self):
		"""The panel of another installation reads the status files of its jobs below that installation."""
		from smk.dashboard import machine
		from smk.ledger import replay
		other, state, seen = self.root / "other", self.root / "other-state", []
		for folder in (other, state):
			self.addCleanup(shutil.rmtree, folder, True)
		write(other / REL / "t9-job.md", "STATUS: DONE\n")
		write(other / REL / "t9-half.md")
		write(other / "docs" / "ledger.jsonl", "")
		write(state / "procs.json", json.dumps([row("t9-job"), row("t9-half")]))
		replayed = lambda *_, **__: (seen.append(replay._finished_jobs({"t9-job", "t9-half"})), ([], []))[1]  # noqa: E731
		with mock.patch.object(replay, "ledger_replay", replayed):
			machine._work(str(other), str(state), {})
		self.assertEqual(seen, [{"t9-job"}] * 2)

	def test_finish_and_report(self):
		"""A finished job is marked from its own file and its report goes to the master once."""
		from smk.agents import results, unregistered
		from smk.session import inbox
		entry, path = self.decoy("t9-job", "- half\nlast finding\nSTATUS: DONE\n", owner="another")
		self.procs(entry)
		with mock.patch.object(inbox, "post", return_value=1) as post:
			self.assertEqual([e["agent"] for e in unregistered.sync_status_done()], ["t9-job"])
		self.assertEqual(post.call_count, 1)
		self.assertIn("AGENT t9-job DONE", post.call_args[0][1])
		self.assertIn("last finding", post.call_args[0][1])
		self.assertEqual((self.registered("t9-job")["final"], self.registered("t9-job")["outcome"]), ("STATUS: DONE", "DONE"))
		path.write_text("STATUS: FAILED no disk\n", encoding="utf-8")
		self.procs(dict(entry, owner="another"))
		with mock.patch.object(inbox, "post", return_value=1) as post:
			unregistered.forward_done_reports(decorated=True)
		self.assertIn("AGENT t9-job FAILED no disk", post.call_args[0][1])
		path.unlink()
		root = self.root / "copy"
		self.addCleanup(shutil.rmtree, root, True)
		report = write(root / "handbook" / "agent-status" / "t9-job.md", "from the copy\nSTATUS: DONE\n")
		copied = row("t9-job", "beta", str(report), status_root=str(root))
		self.assertEqual(self.sf.registered_copy_status(str(report)), None)
		self.procs(copied)
		self.assertEqual(self.sf.registered_copy_status(str(report)), str(report))
		sweep = self.m._submod("work_sweep")
		self.assertEqual(sweep._status_reason([copied]), "status not copied to project")
		self.assertIsNone(self.sf.registered_copy_status(str(path)))
		results.finish_agent("t9-job", "agent-done")
		self.assertEqual(path.read_text(encoding="utf-8"), "from the copy\nSTATUS: DONE\n")
		self.assertIsNone(sweep._status_reason([copied]))

	def test_upkeep(self):
		"""The sweep, the completion check, the registry archive and the orphan report look at the job's own file."""
		from smk.upkeep import agent_completion
		sweep, archiver, orphans, now = (*(self.m._submod(name) for name in ("work_sweep", "archiver", "maintenance_files")), time.time())
		entry, path = self.decoy("t9-job", "- half\nSTATUS: HANDOFF\n", age=7200)
		self.assertAlmostEqual(sweep._ended([entry]), path.stat().st_mtime, delta=1)
		self.assertIn("last status is not DONE (STATUS: HANDOFF", sweep._status_reason([entry]))
		held = dict(entry, held="failed", held_status="STATUS: HANDOFF", archived=entry["added"])
		ctx = types.SimpleNamespace(agents={}, closed_tasks=set(), commands="")
		self.assertEqual(sweep._reference_reason(ctx, held, set()), "held for review")
		self.assertEqual(sweep._reference_reason(ctx, dict(held, held_status="STATUS: FAILED"), set()), "held status changed")
		self.assertTrue(agent_completion.active(entry, "python3 tool.py %s" % path))
		self.assertFalse(agent_completion.active(entry, "python3 tool.py %s" % (self.places["alpha"] / "t9-job.md")))
		path.write_text("STATUS: DONE\n", encoding="utf-8")
		os.utime(path, (now - 8000,) * 2)
		self.assertEqual(agent_completion.reason(entry, [entry], set(), now), "done")
		# the archive of the registry keeps an ended job whose file is neither closed nor finished
		path.write_text("- busy\n", encoding="utf-8")
		self.procs(dict(entry, done=True, ended=entry["added"]))
		self.assertEqual(archiver._archive_procs(now, True, set())["archived"], 0)
		self.assertEqual(archiver._archive_procs(now, True, {str(path)})["archived"], 1)
		dead = dict(entry, pid=99999999, lstart="Mon Jan  1 00:00:00 2001")
		self.procs(dead)
		self.assertEqual(orphans._orphan_agents(now), [], "its file changed a moment ago")
		os.utime(path, (now - 90000,) * 2)
		self.assertEqual(orphans._orphan_agents(now), ["t9-job"])

	def test_completion_run(self):
		"""An abandoned job is archived with the last line of its own file; a program registered with the same file keeps it."""
		from smk.agents import results
		from smk.session import inbox, processes
		from smk.upkeep import agent_completion
		master = self.m
		entry, path = self.decoy("t9-job", "STATUS: FAILED no disk\n", age=90000)
		program = dict(kind="proc", pid=os.getpid(), lstart=processes.proc_start_time(os.getpid()), owner="fixture", what="build", status=str(path),
		               added=entry["added"], project_id="beta")
		with mock.patch.object(inbox, "post", return_value=1):
			self.procs(entry, program)
			self.assertEqual(agent_completion.run(master, True, time.time()), ([], []))
			self.procs(entry)
			self.assertEqual(agent_completion.run(master, False, time.time())[0], ["close t9-job (failed)"])
		done = self.registered("t9-job")
		self.assertEqual((done["held"], done["held_status"]), ("failed", "STATUS: FAILED no disk"))

	def test_lists(self):
		"""agent-list, status-all and the watchdog read the age and the last line of the job's own file."""
		from smk.agents import overview
		from smk.session import processes
		entry, path = self.decoy("t9-job", "- counting lines\n", age=7200, tasks=[3],
		                         worker_pid=os.getpid(), worker_lstart=processes.proc_start_time(os.getpid()))
		self.procs(entry)
		out, _ = self.run_kit("procs")
		self.assertIn("status file updated 120 min ago", out)
		self.assertIn("QUIET > 1 h", out)
		out, _ = self.run_kit("status-all", "--full")
		self.assertRegex(out, r"(?m)^t9-job QUIET.*, status \S+ \S+ old \| - counting lines")
		self.assertNotIn("[beta] t9-job", out, "a registered file is not listed as unregistered")
		with mock.patch.object(overview, "agent_live_signs", return_value=[]):
			self.assertEqual([(a, w.split(" for ")[0]) for a, w, _ in overview.agents_stalled(20)], [("t9-job", "status file has no new line")])
			path.write_text("- counting lines\n- more\n", encoding="utf-8")
			self.assertEqual(overview.agents_stalled(20), [])
		program = dict(kind="proc", pid=os.getpid(), lstart=entry["worker_lstart"], owner="fixture", what="build", status=str(path))
		self.procs(entry, program)
		self.assertIn("registered process pid %d" % os.getpid(), overview.agent_live_signs(entry, 1))
		self.procs(entry)
		with mock.patch.object(processes, "command_rows", return_value=[dict(cmd="python3 count.py %s" % path, pid=NO_PID)]):
			moved = dict(entry, agent="other-name", status=str(path))
			self.assertTrue([s for s in overview.agent_live_signs(moved, 1) if s.startswith("running command")])
		with mock.patch.object(processes, "command_rows", return_value=[dict(cmd="tail handbook/agent-status/t9-job.md", pid=NO_PID)]):
			self.assertTrue([s for s in overview.agent_live_signs(moved, 1) if s.startswith("running command")], "named from the project's folder")
		with mock.patch.object(processes, "command_rows", return_value=[dict(cmd="python3 count.py %s" % path, pid=NO_PID)]):
			moved["status"] = str(path.parent / "else.md")
			self.assertFalse([s for s in overview.agent_live_signs(moved, 1) if s.startswith("running command")])

	def test_successor_same_names(self):
		"""A hand-off counts as continued only by a job that names its file, whatever other projects hold."""
		first, _ = self.decoy("t3-first", "STATUS: HANDOFF\n", tasks=[3])
		second, _ = self.decoy("t3-second", "STATUS: DONE\n", tasks=[3], continues=[REL + "t3-first.md"], pid=os.getpid())
		self.procs(first)
		self.assertIn("brief t3-first --continue", self.run_kit("status-all")[0])
		self.procs(first, second)
		self.assertNotIn("brief t3-first --continue", self.run_kit("status-all")[0])
		from smk.upkeep import agent_completion
		self.assertEqual(agent_completion.successors(first, [dict(first, continues=[REL + "t3-first.md"])]), [], "not its own successor")
		self.assertEqual([e["agent"] for e in agent_completion.successors(first, [first, second])], ["t3-second"])
		shutil.rmtree(self.places["alpha"])
		moved = [dict(entry, project_id="home") for entry in (first, second)]
		self.procs(*moved)
		self.assertNotIn("brief t3-first --continue", self.run_kit("status-all")[0], "both recorded before the project was added")
		write(self.places["alpha"] / "t3-first.md", "- another job\n")
		again = dict(first, agent="t3-again", continues=[REL + "t3-first.md"])
		facts = {"t3-first": "HANDOFF", "t3-again": "RUNNING"}
		from smk.agents import overview
		resolve = lambda e, *a, **kw: dict(state=facts[e["agent"]], active=facts[e["agent"]] == "RUNNING", source="status", line="", reason="")  # noqa: E731
		self.procs(first, again)
		out = io.StringIO()
		with mock.patch.object(overview.registry.execution, "resolve", resolve), contextlib.redirect_stdout(out):
			overview.status_all()
		self.assertIn("brief t3-first --continue", out.getvalue(), "a job does not continue its own file")

	def test_closing(self):
		"""close-status --auto, --all and the archive's proof close the file of each project by its path and keep a live or held job."""
		from smk.agents import closing
		from smk.session import processes
		both = [write(self.places[key] / "t9-job.md", "- half\nCOST: 1\n", age=3 * 86400) for key in ("alpha", "beta")]
		with contextlib.redirect_stdout(io.StringIO()):
			self.assertEqual(closing.close_auto(), 2)
		self.assertEqual([p.read_text(encoding="utf-8").count("STATUS: DONE") for p in both], [1, 1])
		for path in both:
			write(path, "- half\n", age=3 * 86400)
		with contextlib.redirect_stdout(io.StringIO()):
			self.assertEqual(closing.close_all("over"), 2)
		self.assertEqual([p.read_text(encoding="utf-8").count("STATUS: DONE") for p in both], [1, 1])
		entry, path = self.decoy("t9-job", "- half\n", done=True, tasks=[3], result="good")
		report = (str(path), 0, "", "NO STATUS LINE")
		self.assertEqual(closing.unregistered.finished_without_status([entry], {3}, [report]), {str(path): entry})
		live = row("t8-live", "beta", REL + "t9-job.md", pid=os.getpid(), lstart=processes.proc_start_time(os.getpid()))
		with mock.patch.object(closing.unregistered, "finished_without_status", return_value={str(path): entry}), \
		     mock.patch.object(closing.workdirs, "keep_jobs", return_value={}) as keep:
			self.procs(entry, live)
			self.assertEqual(closing.close_proven_statuses(True), (set(), []), "a live process has the same file")
			self.procs(entry)
			keep.return_value = {"t9-job-notes": ["held"]}
			self.assertEqual(closing.close_proven_statuses(True), (set(), []), "a held helper keeps its job")
			keep.return_value = {}
			with mock.patch.object(closing, "close_status", side_effect=OSError("read only")):
				self.assertEqual(closing.close_proven_statuses(False), (set(), ["could not close %s: read only" % path.as_posix()]))
			self.assertEqual(closing.close_proven_statuses(False), ({str(path)}, []))
		self.assertIn("STATUS: DONE", path.read_text(encoding="utf-8"))
		self.assertIn("close-status: %s already ends" % path.as_posix(), self.run_kit("close-status", path, "over")[0])
		loose, none = write(self.alpha / "notes.md"), self.places["beta"] / "none.md"
		self.assertIn("close-status: %s is not inside the status folder docs/agent-status" % loose.as_posix(),
		              self.run_kit("close-status", loose, "over", ok=False)[1])
		self.assertIn("no status file %s" % none.as_posix(), self.run_kit("close-status", none, "over", ok=False)[1])
		nested = write(self.places["beta"] / "real.txt")
		link = self.places["beta"] / "link.md"
		link.symlink_to(self.alpha / "notes.md")
		self.assertIn("%s is not inside the status folder %s" % (link.as_posix(), nested.parent.as_posix()), self.run_kit("close-status", link, "over", ok=False)[1])

	def test_closing_through_a_link(self):
		"""The proof of a finished job closes a file in a status folder that is itself reached through a link."""
		from smk.agents import closing
		real, link = self.folder("beta/real"), self.places["beta"]
		link.symlink_to(real)
		self.addCleanup(link.unlink)
		path = str(link / "t9-x.md")
		write(real / "t9-x.md")
		with mock.patch.object(closing.unregistered, "finished_without_status", return_value={path: row("t9-x", "beta")}), \
		     mock.patch.object(closing.workdirs, "keep_jobs", return_value={}):
			self.assertEqual(closing.close_proven_statuses(True), ({path}, []))

	def test_registration_of_an_old_entry(self):
		"""Registering a job again finds its old relative entry by the file, checks it before any side effect and marks the restart there."""
		from smk.agents import registry
		entry, path = self.decoy("t3-job", "- half\n", tasks=[3])
		self.assertTrue(registry._same_agent(entry, "other", str(path)))
		self.assertFalse(registry._same_agent(entry, "other", str(self.places["alpha"] / "t3-job.md")))
		rows = [entry, row("t8-job", "beta", REL + "t8-job.md")]
		self.assertTrue(registry.set_status_path(dict(entry), str(path), []))
		self.assertTrue(registry.set_status_path(dict(entry), REL + "t3-job.md", []))
		self.assertFalse(registry.set_status_path(rows[1], str(path), rows), "the file of another job")
		self.assertFalse(registry.set_status_path(dict(entry), str(write(self.beta / "notes.md")), []))
		add = lambda status, **kw: registry.agent_add("fixture", "t3-job", "work", status, me=os.getpid(), quiet=True, tasks=[3], **kw)  # noqa: E731
		self.procs(dict(entry, external=True, run_id="run-1"))
		self.assertNotIn("is in the projects", self.quietly(add, str(path))[1])
		self.assertEqual(self.registered("t3-job")["status"], REL + "t3-job.md", "the running job keeps its path")
		for text, before in (("STATUS: DONE\n", dict(done=True)), ("STATUS: DONE\n", {}), ("STATUS: HANDOFF\n", None)):
			with self.subTest(text=text, before=before):
				path.write_text(text, encoding="utf-8")
				self.procs(*([dict(entry, **before)] if before is not None else [entry]))
				add(str(path), fresh=before is None)
				self.assertIn("Follow-up started.", path.read_text(encoding="utf-8"))
		self.assertNotIn("Follow-up", (self.places["alpha"] / "t3-job.md").read_text(encoding="utf-8"))
		self.procs(dict(entry, brief_path=str(self.briefs["beta"] / "t3-job.md"), pid=os.getpid()))
		rename = lambda **kw: registry.agent_add("fixture", "t3-renamed", "work", str(path), me=os.getpid(), quiet=True, tasks=[3], **kw)  # noqa: E731
		with self.assertRaisesRegex(self.m.KitError, "ambiguous job or status file"):
			rename()
		rename(by="agent-hook")
		names = [e["agent"] for e in json.loads((self.state / "procs.json").read_text(encoding="utf-8")) if e["kind"] == "agent"]
		self.assertEqual(names, ["t3-job"], "the same file is the same job")
		self.procs(row("known", "beta", str(self.places["beta"] / "known.md")))
		for name, task in (("bad", ("--task", 3)), ("t3-bad", ()), ("known", ())):	# --task, the name and the earlier entry tell the project
			_, err = self.run_kit("agent-add", "--from", "fixture", name, "work", "--status", self.places["alpha"] / (name + ".md"), *task,
				"--work-dir", self.state / "agents" / name, ok=False)
			self.assertIn("status directory: expected in %s" % self.places["beta"], err)
			self.assertFalse((self.state / "agents" / name).exists(), "refused before the work folder is made")

	def test_dashboard(self):
		"""The dashboard shows the state and the file of an old entry from its own project."""
		from smk.dashboard import snapshot_live, snapshot_parts, task_dialog
		from smk.session import processes
		entry, path = self.decoy("t3-job", "STATUS: HANDOFF\n", tasks=[3])
		self.procs(entry)
		with mock.patch.object(snapshot_live, "_observe_agents", return_value=[]):
			live = snapshot_live._collect_live()
		shown = next(p for p in live["procs"] if p.get("agent") == "t3-job" or "t3-job" in json.dumps(p))
		self.assertIn("HANDOFF", json.dumps(shown))
		live = {"_lock": {"provider": "claude"}, "_agents": {"t3-job": entry}, "_inbox": ([], 0)}
		self.assertEqual(snapshot_parts._context_part(live, [], [], quick=True)[2]["t3-job"]["status"], str(path))
		worker = dict(entry, worker_pid=os.getpid(), worker_lstart=processes.proc_start_time(os.getpid()))
		self.procs(worker)
		workers = lambda: [w["state"] for w in task_dialog._detail(task_dialog._current(), 3, {})[0]["live_workers"]]  # noqa: E731
		self.assertEqual(workers(), ["FINISHING"])
		path.write_text("STATUS: WAITING for the build\n", encoding="utf-8")
		self.assertEqual(workers(), ["WAITING"])

	def test_brief_hook_checks(self):
		"""The brief hook finds the registered agent of a brief that names a status file of an added project."""
		rules = self.beta / "handbook" / "hard-rules.md"
		path = self.places["beta"] / "t3-job.md"
		self.procs(row("t3-job", "beta", str(path), tasks=[3]))
		call = dict(prompt="Status file: %s\n" % path.as_posix(), description="work")
		with mock.patch.dict(sys.modules):
			from smk.hooks import agent_brief
			self.assertIn("(missing T3)", agent_brief.task_name_hint(call))
			block = agent_brief.project_rules_block(call)
			self.assertIn("works in project beta", block)
			self.assertEqual(agent_brief.project_rules_block(dict(call, prompt=call["prompt"] + "Read %s first." % rules)), "")
			with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "T3 is BLOCKED")) as run:
				self.assertEqual(agent_brief.task_provider_block(call, "claude"), "Blocked: T3 is BLOCKED")
			self.assertEqual(run.call_args[0][0][-1], "3")

	def test_merge_copies(self):
		"""merge-copies brings the report of a copy into the status folder of the job's project, without an entry of the copy's source."""
		copies, beta, old = self.m._submod("copies"), "handbook/agent-status", "docs/agent-status"
		root = self.folder("copy")
		entry = lambda agent, rel, name=None, **kw: row(agent, status=str(root / rel / ((name or agent) + ".md")), **kw)  # noqa: E731
		for agent, rows, source, rel, name in (
				("t3-new", [entry("t3-new", beta, project="beta", tasks=[3])], self.beta, beta, "t3-new"), ("t3-bare", [dict(row("t3-bare", "beta", tasks=[3]), status=None)], self.beta, beta, "t3-bare"),
				("t3-moved", [dict(row("t3-moved", tasks=[3]), status=None)], self.beta, beta, "t3-moved"), ("t3-dated", [entry("t3-dated", beta, "t3-dated-20261222", project="beta")], self.beta, beta, "t3-dated-20261222"),
				("t3-none", [], self.beta, beta, "t3-none"), ("t3-old", [], self.beta, old, "t3-old"), ("t2-none", [], self.alpha, old, "t2-none"), ("t1-home", [], self.home, old, "t1-home"),
				("t1-far", [], self.root / "else", old, "t1-far")):
			with self.subTest(agent):
				report = write(root / rel / (name + ".md"), "STATUS: DONE\n")
				if agent == "t3-none":
					write(root / old / "t3-none.md", "STATUS: FAILED an older one\n")
				self.procs(*rows)
				out, run = [], copies.merge_copies
				reg = {agent: dict(path=str(root), source=str(source))}
				stubs = dict(read_registry=lambda: reg, merge_one=lambda *_: {})
				with mock.patch.dict(run.__globals__, stubs), mock.patch.object(copies, "_copy_lock", contextlib.nullcontext):
					self.assertEqual(run([agent], target=str(self.beta), no_test=True, out=out.append), 0, out)
				key = {"t3": "beta", "t2": "alpha", "t1": "home"}[agent[:2]]
				self.assertEqual({k: (folder / report.name).read_text(encoding="utf-8") for k, folder in self.places.items() if (folder / report.name).is_file()}, {key: "STATUS: DONE\n"}, out)

	def test_brief_details(self):
		"""A brief finds the earlier files and briefs of its job wherever they are and names files of an added project in full."""
		earlier = write(self.places["beta"] / "t3-one.md", "STATUS: DONE\n").as_posix()
		self.run_kit("brief", "t3-two", "--task", 3, "--continues", "t3-one", "--repo", self.beta)
		text = (self.briefs["beta"] / "t3-two.md").read_text(encoding="utf-8")
		self.assertIn(earlier, text)
		self.assertIn("coordination project %s holds the registry)" % self.home, text)
		self.assertEqual(self.registered("t3-two")["continues"], [earlier])
		none = self.places["beta"] / "none.md"
		self.assertIn("no status file %s" % none.as_posix(), self.run_kit("brief", "t3-four", "--task", 3, "--continues", none, ok=False)[1])
		self.run_kit("brief", "t2-two", "--task", 2)
		self.assertIn("holds the registry and hard rules", (self.briefs["alpha"] / "t2-two.md").read_text(encoding="utf-8"))
		self.run_kit("brief", "t3-one-text", "--task", 3, "--kind", "docs", "--continues", "t3-one")
		self.assertIn("; earlier status files: %s" % earlier, (self.briefs["beta"] / "t3-one-text.md").read_text(encoding="utf-8"))
		draft = self.beta / "work" / "draft.md"
		self.run_kit("brief", "t3-draft", "--task", 3, "--write", draft)
		self.assertTrue(draft.is_file(), "a brief may be written into the project of the job")
		draft.unlink()
		self.assertIn("inside added project", self.run_kit("brief", "t3-draft2", "--task", 3, "--write", self.alpha / "x.md", ok=False)[1])
		self.procs()
		out, _ = self.run_kit("brief-check", "t3-two", ok=False)
		self.assertIn("work/briefs/t3-two.md: ", out, "found without an entry")
		first = write(self.briefs["home"] / "t2-moved.md", "# Brief\n1. MODEL: haiku\n")
		write(self.places["alpha"] / "t2-moved.md", "STATUS: HANDOFF\n")
		self.procs(row("t2-moved", tasks=[2]))
		self.run_kit("brief", "t2-moved", "--continue")
		self.assertIn(os.path.relpath(first, self.home), (self.briefs["alpha"] / "t2-moved-continue.md").read_text(encoding="utf-8").replace("/", os.sep),
		              "the brief written before the project was added")
		plain = write(self.places["alpha"] / "t9-plain.md", "STATUS: HANDOFF\n")
		self.procs(row("t9-plain"))
		self.run_kit("brief", "t9-plain", "--continue")
		text = (self.briefs["alpha"] / "t9-plain-continue.md").read_text(encoding="utf-8")
		self.assertIn(str(plain), text)
		self.assertIn(self.sf.home.PROJECTS.instructions("alpha").strip(), text, "without a task the file tells the project")
		from smk.agents import briefs
		a = types.SimpleNamespace(text="no status line", effort=None, job="t3-plain", kind=None, kinds=[], limit=None, model="sonnet", owner="fixture",
		                          prior_statuses=[], provider="claude", register=True, tasks=[3], wdir=None, wpath="x", reservation={}, reasons=[], key="beta")
		with mock.patch.object(briefs.registry, "agent_add") as add, contextlib.redirect_stderr(io.StringIO()):
			briefs._brief_register(a)
		self.assertEqual(add.call_args[0][3], (self.places["beta"] / "t3-plain.md").as_posix())

	def launch(self, agent, text="Do the job.\n", *args, status=None, task=3, ok=True):
		"""agent-run AGENT with a fake Claude command that appends STATUS: DONE to the file STATUS; returns (its arguments, stderr)."""
		brief = write(self.root / "job.md", text)
		seen = self.root / "argv.json"
		seen.unlink(missing_ok=True)
		env = fake_claude(self.root / "bin2", self.env["PATH"], seen, status)
		_, err = self.run_kit("agent-run", agent, brief, "--provider", "claude", "--model", "haiku", "--task", task, *args, env=env, ok=ok)
		return json.loads(seen.read_text(encoding="utf-8")) if seen.is_file() else [], err

	def test_status_file_named_by_a_brief(self):
		"""A brief that names a status file: one outside the job's status folder is refused; a relative name means the registered file."""
		for task, other, message in ((1, "alpha", "brief status file is outside the configured status directory"), (3, "alpha", "agent status must be a file inside the project or configured status directory")):
			with self.subTest(task=task):
				self.procs()
				args, err = self.launch("t%d-named" % task, "Status file: %s\n" % (self.places[other] / ("t%d-named.md" % task)).as_posix(), task=task, ok=False)
				self.assertEqual(args, [])
				self.assertIn(message, err)
		mine = self.places["alpha"] / "t2-named.md"
		self.procs(row("t2-named", "alpha", mine.as_posix(), tasks=[2]))
		self.launch("t2-named", "Status file: docs/agent-status/t2-named.md\n", task=2, status=mine)
		self.assertEqual(mine.read_text(encoding="utf-8"), "STATUS: DONE\n")

	def test_working_copy(self):
		"""A job of an added project may work in a copy inside its own work folder; no other folder outside the project is accepted."""
		agents = self.state / "agents"
		root = agents / "t3-copy" / "copy"
		write(root / "handbook" / "x.md", "x\n")
		inside = root / "handbook" / "agent-status" / "t3-copy.md"
		inside.parent.mkdir()
		args, _ = self.launch("t3-copy", "Do the job.\n", "--root", root, status=inside)
		self.assertIn("The job status file is %s." % inside, " ".join(args))
		self.assertEqual((self.places["beta"] / "t3-copy.md").read_text(encoding="utf-8"), "STATUS: DONE\n", "brought to the project at the end")
		self.assertEqual((self.registered("t3-copy")["project_id"], self.registered("t3-copy")["agent_run"]["root"]), ("beta", str(root)))
		prompt = (agents / "t3-copy" / "prompt.md").read_text(encoding="utf-8")
		self.assertIn("Project beta. Work in %s. Use the shared kit at %s only." % (root, self.kit), prompt)
		self.assertIn("Read %s before starting.\nDocs: %s. Tools: %s." % (root / "AGENTS.md", root / "handbook", root / "tools"), prompt)
		self.assertNotIn(str(self.beta), prompt)
		self.launch("t3-copy", "Go on.\n", "--root", root, status=inside)	# a second start in the same place
		self.run_kit("copy", "t3-repo", "--source", self.beta)
		self.addCleanup((self.state / "copies.json").unlink)
		self.launch("t3-repo", "Do the job.\n", "--root", self.state / "copies" / "t3-repo" / "repo")
		# refused: every other place, and a text that leads back into the project
		link = agents / "t3-link"
		link.symlink_to(self.root / "copy-out", target_is_directory=True)
		self.addCleanup(link.unlink)
		for agent, place in (("t3-other", root), ("t3-own", agents / "t3-own"), ("t3-out", self.root / "copy-out" / "in"), ("t3-link", link / "in"), ("t3-home", self.home / "docs"), ("t3-alpha", self.alpha), ("t3-copy2", agents / "t3-copy2" / ".." / "t3-copy" / "copy")):
			place.mkdir(parents=True, exist_ok=True)
			_, err = self.launch(agent, "Do the job.\n", "--root", place, ok=False)
			self.assertIn("working directory conflicts with registered project", err, agent)
		(agents / "t3-in").mkdir()
		(agents / "t3-in" / "copy").symlink_to(self.alpha, target_is_directory=True)
		self.assertIn("conflicts with registered project", self.launch("t3-in", "Do the job.\n", "--root", agents / "t3-in" / "copy", ok=False)[1])
		for text in ("Change %s/handbook/x.md\n" % self.beta, "Read %s/x.txt\n" % self.places["beta"], "Look at beta repo %s\n" % self.beta):
			self.procs()
			self.assertIn("absolute path into the original project", self.launch("t3-copy", text, "--root", root, ok=False)[1], text)

	def test_working_copy_of_a_brief(self):
		"""The brief that `brief --copy` writes for an added project starts in its copy; the report goes to the registered file."""
		write(self.beta / "handbook" / "x.md", "x\n")
		write(self.places["beta"] / "t3-full-20260101.md", "- an earlier report\n")
		self.run_kit("brief", "t3-full", "--task", 3, "--kind", "docs", "--model", "haiku", "--provider", "claude", "--copy", self.beta)
		self.addCleanup((self.state / "copies.json").unlink)
		text, entry = (self.briefs["beta"] / "t3-full.md").read_text(encoding="utf-8"), self.registered("t3-full")
		self.assertIn("t3-full-20260101.md", text)
		copy = self.state / "agents" / "t3-full" / "copy"
		self.assertTrue((copy / "handbook" / "x.md").is_file())
		args, _ = self.launch("t3-full", text, "--root", copy, status=entry["status"])
		self.assertIn("The job status file is %s." % entry["status"], " ".join(args))
		prompt = (self.state / "agents" / "t3-full" / "prompt.md").read_text(encoding="utf-8")
		self.assertIn("Project beta. Work in %s." % copy, prompt)
		self.assertNotIn("Work in %s." % self.beta, prompt)
		self.assertEqual(self.registered("t3-full")["outcome"], "DONE")

	def test_follow_up_of_a_stopped_job(self):
		"""A queued message is not sent on when the job's own file says that it was stopped."""
		runner = self.m._submod("agent_run")
		entry, _ = self.decoy("t9-job", "STATUS: STOPPED by the master\n", run_id="run-1", agent_id="native-1")
		sent = []
		messages = types.SimpleNamespace(finish_followups=lambda rows, reason="": sent.append((rows, reason)), followups=lambda job, run, work: ["message"],
		                                 followup_refusal=self.m._submod("agent_messages").followup_refusal, _entry=lambda job: {})
		opts = types.SimpleNamespace(job="t9-job", claim=None, stop=lambda: None)
		stubs = dict(_run=mock.Mock(side_effect=[(0, entry)]))	# a second run is an error
		real = runner.M._submod
		with mock.patch.dict(runner._run_chain.__globals__, stubs), mock.patch.object(
			runner.M, "_submod", lambda name: messages if name == "agent_messages" else real(name)), contextlib.redirect_stderr(io.StringIO()):
			self.assertEqual(runner._run_chain(opts), 0)
		self.assertEqual(sent[-1], (["message"], "The agent was stopped or archived."))

	# ---- one job, one file ----
	@contextlib.contextmanager
	def away(self, repo):
		"""The repository of a project is not there for a while; nobody may create it."""
		repo.rename(self.root / "away")
		try:
			yield
			self.assertFalse(repo.exists(), "a missing project is not created")
		finally:
			shutil.rmtree(repo, ignore_errors=True)
			(self.root / "away").rename(repo)

	def test_job_with_a_dated_file(self):
		"""A job name means the registered file of that job, whatever it is called, never the running file of that name in another project."""
		for key, task, other in (("alpha", 2, "beta"), ("home", 1, "alpha")):
			for name in ("t9-same", "native-7"):
				with self.subTest(key, name=name):
					theirs = write(self.places[other] / "t9-same.md", "- runs\n")
					mine = write(self.places[key] / "t9-same-20261201.md", "- half\nSTATUS: HANDOFF\n")
					status = REL + mine.name if key == "home" else mine.as_posix()
					self.procs(row("t9-same", key, status, tasks=[task], agent_id="native-7"))
					self.run_kit("brief", "t%d-next" % task, "--task", task, "--continues", name, "--write", self.root / "next.md")
					text = (self.root / "next.md").read_text(encoding="utf-8")
					(self.root / "next.md").unlink()
					self.assertEqual((status in text, theirs.as_posix() in text), (True, False))
					self.procs(row("t9-same", key, status, tasks=[task], agent_id="native-7"))
					self.run_kit("close-status", name, "over")
					self.assertEqual((theirs.read_text(encoding="utf-8"), "STATUS: DONE" in mine.read_text(encoding="utf-8")), ("- runs\n", True))

	def test_successor_of_an_archived_job(self):
		"""The work folder of an ended job stays while its successor runs, also after its status file was archived."""
		from smk.upkeep import agent_completion
		at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 30 * 86400))
		for key, project in (("home", "home"), ("alpha", "alpha"), ("alpha", "home")):
			with self.subTest(key, project=project), self.tooling(agent_cache_dir=str(self.state / "agents")):
				write(self.places[key] / "archive" / "2026-11" / "t9-first.md", "STATUS: DONE\n", age=30 * 86400)
				write(self.places[key] / "t9-second.md")
				data = write(self.state / "agents" / "t9-first" / "data.bin", "input of the successor", age=30 * 86400)
				tasks = [1 if key == "home" else 2]
				first = row("t9-first", project, tasks=tasks, done=True, done_at=at, ended=at, added=at, work_dir=str(data.parent), result="good", outcome="DONE")
				second = row("t9-second", project, tasks=tasks, continues=[REL + "t9-first.md"], pid=os.getpid())
				self.assertEqual(agent_completion.successors(first, [first, second]), [second])
				self.procs(first, second)
				self.run_kit("sweep-work", "--grace-hours", 0)
				self.assertTrue(data.is_file(), "the successor still runs")

	def test_helper_of_an_archived_job(self):
		"""A helper file stays a helper file when the report of its job is archived: no agent of its own, never closed."""
		for key, task in (("home", 1), ("beta", 3)):
			write(self.places[key] / "archive" / "2026-12" / "t9-job.md", "STATUS: DONE\n")
			helper = write(self.places[key] / "t9-job-notes.md", "- numbers\n", age=2 * 86400)
			self.procs(row("t9-job", key, REL + "t9-job.md", done=True, tasks=[task]))
			self.assertNotIn("t9-job-notes UNREGISTERED", self.run_kit("status-all", "--full")[0], key)
			self.run_kit("close-status", "--all", "over")
			self.assertEqual(helper.read_text(encoding="utf-8"), "- numbers\n", key)
			helper.unlink()

	def test_archived_job_has_no_live_file(self):
		"""A command that wants the live file of an archived job says that there is none and changes nothing."""
		for key, task in (("home", 1), ("alpha", 2)):
			archived = write(self.places[key] / "archive" / "2026-11" / "t9-old.md", "STATUS: FAILED\n")
			for args in (("close-status", "t9-old", "over"), ("brief", "t9-old", "--continue"), ("brief", "t%d-next" % task, "--task", task, "--continues", "t9-old")):
				self.procs(row("t9-old", key, REL + "t9-old.md", done=True, tasks=[task]))
				self.assertIn("no status file", self.run_kit(*args, ok=False)[1], (key, args))
			self.assertEqual(archived.read_text(encoding="utf-8"), "STATUS: FAILED\n")

	def test_report_for_a_missing_project(self):
		"""The report of a copy waits in the copy while the folder of its project is missing, and the sweep keeps the copy."""
		report = write(self.state / "agents" / "t2-copy" / "copy" / REL / "t2-copy.md", "STATUS: DONE\n", age=30 * 86400)
		root = report.parents[2]
		entry = row("t2-copy", "alpha", report.as_posix(), status_root=str(root), work_dir=str(root.parent), tasks=[2])
		copies, reg = self.m._submod("copies"), {"t2-copy": dict(path=str(root), source=str(self.alpha))}
		with self.tooling(agent_cache_dir=str(self.state / "agents")), self.away(self.alpha):
			for args in (("status-all",), ("agent-done", "t2-copy"), ("sweep-work", "--grace-hours", 0)):
				self.procs(dict(entry, done=args[0] == "sweep-work", ended=entry["added"] if args[0] == "sweep-work" else None))
				rc, out, err = self.in_process(args, "")
				self.assertEqual((rc, report.is_file(), self.alpha.exists()), (0, True, False), (args, out, err))
			out, run = [], copies.merge_copies
			with mock.patch.dict(run.__globals__, dict(read_registry=lambda: reg, merge_one=lambda *_: {})), mock.patch.object(copies, "_copy_lock", contextlib.nullcontext):
				self.quietly(run, ["t2-copy"], target=str(self.folder("else")), no_test=True, out=out.append)
			self.assertTrue(report.is_file(), out)

	def test_report_in_a_copy_of_other_folders(self):
		"""beta has its docs elsewhere. A relative path of an agent in a copy of beta lies in the copy, also below the home's folder name; its
		report comes to beta's status folder and is no file of the project."""
		write(self.beta / "src" / "a.py", "x = 1\n")
		self.addCleanup(shutil.rmtree, self.beta / "src")
		old = self.folder("old-copy")
		for i, rel in enumerate((REL, "handbook/agent-status/", None)):	# None: registered by an older kit
			job, dest = "t3-r%d" % i, self.folder("copy-%d" % i) if i < 2 else old
			with self.subTest(rel):
				dest.rmdir()
				self.run_kit("copy", job, "--source", self.beta, "--dest", dest)
				write(dest / (rel or REL) / (job + ".md"), "- found\nSTATUS: DONE\n")
				write(dest / "src" / ("b%d.py" % i), "y = 1\n")
				if rel:
					self.run_kit("agent-add", "--from", "fixture", job, "work", "--status", rel + job + ".md", "--task", 3)
					write(dest / rel / (job + ".md"), "- found\nSTATUS: DONE\n")
				else:
					self.procs(row(job, "beta", (dest / REL / (job + ".md")).as_posix(), status_root=str(dest), tasks=[3]))
				self.assertEqual(Path(self.registered(job)["status"]), dest / (rel or REL) / (job + ".md"))
				self.run_kit("merge-copies", job, "--no-test")
				self.assertEqual([p.relative_to(self.beta).as_posix() for p in self.beta.rglob(job + ".md")], ["handbook/agent-status/%s.md" % job])
				self.assertTrue((self.beta / "src" / ("b%d.py" % i)).is_file())

	def test_list_of_copies(self):
		"""One project that cannot be used does not end the list of all copies."""
		for job, repo in (("t2-a", self.alpha), ("t3-h", self.home)):
			write(repo / "src" / "a.py", "x = 1\n")
			self.addCleanup(shutil.rmtree, repo / "src")
			dest = self.folder("copy-" + job)
			dest.rmdir()
			self.run_kit("copy", job, "--source", repo, "--dest", dest)
		shutil.rmtree(self.alpha / "docs", ignore_errors=True)
		(self.alpha / "docs").symlink_to(self.folder("shared"))
		self.addCleanup((self.alpha / "docs").unlink)
		self.sf._PLACES.clear()
		out, err = self.run_kit("copies")
		self.assertRegex(out, r"(?s)t2-a.*status unknown.*t3-h")
		self.assertIn("project alpha: the agent-status folder of alpha must lie inside its project", err)

	@unittest.skipIf(not hasattr(os, "geteuid") or not os.geteuid(), "every file can be written")
	def test_close_a_file_without_write_access(self):
		"""A file that cannot be written costs one warning; the files after it are closed."""
		for args in (("--all", "over"), ("--auto",)):
			locked = write(self.places["home"] / "t1-locked.md", "- x\nCOST: 1\n", age=9 * 86400)
			locked.chmod(0o444)
			others = [write(self.places[key] / "t9-ok.md", "- x\nCOST: 1\n", age=3 * 86400) for key in ("alpha", "beta")]
			_, err = self.run_kit("close-status", *args)
			self.assertEqual((err.count("WARNING: could not close"), locked.read_text(encoding="utf-8")), (1, "- x\nCOST: 1\n"), err)
			self.assertEqual(["STATUS: DONE" in p.read_text(encoding="utf-8") for p in others], [True, True])
			locked.unlink()

	def test_task_owner_between_threads(self):
		"""Another thread that reads a newer ledger at any moment never breaks the answer of this one."""
		def other_thread(frame, _event, _arg):
			"""Before every line of the function the memory is replaced."""
			if frame.f_code is self.sf._task_owner.__code__:
				self.sf._OWNERS = next(others)
				return other_thread
			return None
		before = sys.gettrace()
		for others in (iter(lambda: None, 0), iter(lambda: (None, {}), 0)):
			sys.settrace(other_thread)
			try:
				owner = self.sf._task_owner([3])
			finally:
				sys.settrace(before)
			self.assertEqual(owner, "beta")

	def test_native_agent_in_a_project_with_other_folders(self):
		"""The Agent hook registers the file that the agent writes: the relative path of the brief below its working folder. A place that no
		command would look at is refused before the start, with the path to name."""
		brief = "Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md`.\nStatus file: %s\nSTOP AFTER: report.\n"
		written = write(self.beta / REL / "t3-nat.md", "STATUS: DONE\n")
		self.addCleanup(shutil.rmtree, self.beta / "docs")
		self.hook("T3 nat", REL + "t3-nat.md", self.beta)
		self.assertEqual((self.registered("t3-nat")["status"], self.registered("t3-nat")["project_id"]), (written.as_posix(), "beta"))
		self.assertIn("t3-nat DONE", self.run_kit("status-all", "--full")[0])
		deep = self.folder("beta/src/deep")
		self.addCleanup(shutil.rmtree, self.beta / "src")
		self.procs()
		self.hook("T3 deep", REL + "t3-deep.md", deep)
		self.assertEqual(json.loads((self.state / "procs.json").read_text(encoding="utf-8")), [], "not registered with a file that it does not write")
		with mock.patch.dict(sys.modules):
			from smk.hooks import agent_brief
			text = agent_brief.status_place_block(dict(prompt=brief % (REL + "t3-deep.md")), str(deep))
			self.assertIn("name the full path %s in the brief" % (self.places["beta"] / "t3-deep.md").as_posix(), text)
			for status, cwd in ((REL + "t3-deep.md", self.beta), (REL + "t3-deep.md", self.home), (self.places["beta"].as_posix() + "/t3-deep.md", deep),
			                    (REL + "t3-deep.md", self.root), (REL + "t3-deep.md", None), ("no file", deep)):
				self.assertEqual(agent_brief.status_place_block(dict(prompt=brief % status), cwd and str(cwd)), "", (status, cwd))
			payload = dict(hook_event_name="PreToolUse", tool_name="Agent", cwd=str(deep), tool_input=dict(description="T3 deep", model="sonnet", prompt=brief % (REL + "t3-deep.md")))
		r = subprocess.run([sys.executable, "-I", str(self.kit / "agent-brief-hook.py")], cwd=str(self.home), env=self.env, input=json.dumps(payload),
		                   capture_output=True, text=True, timeout=60)	# as the host starts it: nothing of the kit is loaded
		self.assertIn("so its status file %st3-deep.md would be" % REL, r.stdout + r.stderr)

	def test_close_list_beside_a_finished_file(self):
		"""close-status --list prints the full path when the plain name would not lead to exactly this file."""
		quiet = write(self.places["alpha"] / "t9-dup.md", "- x\nCOST: 1\n", age=3 * 86400)
		write(self.places["beta"] / "t9-dup.md", "STATUS: DONE\n")
		self.assertIn('close-status %s "reason"' % quiet.as_posix(), self.run_kit("close-status", "--list")[0])
		self.run_kit("close-status", quiet, "over")
		self.assertIn("STATUS: DONE", quiet.read_text(encoding="utf-8"))

	def test_full_path_of_a_brief(self):
		"""`brief` names the files of an added project by their full path, in what it prints and in the status file; those of the home stay relative."""
		for key, task in (("beta", 3), ("home", 1)):
			job = "t%d-shown" % task
			name = lambda path: path.as_posix() if key == "beta" else path.relative_to(self.home).as_posix()  # noqa: B023, E731
			self.assertIn("written to %s\n" % name(self.briefs[key] / (job + ".md")), "".join(self.run_kit("brief", job, "--task", task)))
			status = write(self.places[key] / (job + ".md"), "STATUS: HANDOFF\n")
			self.procs(row(job, key, name(status), tasks=[task]))
			brief = name(self.briefs[key] / (job + "-continue.md"))
			self.assertIn("written to %s\n" % brief, "".join(self.run_kit("brief", job, "--continue")))
			self.assertIn("successor briefed: %s\n" % brief, status.read_text(encoding="utf-8"))

	def test_keep_list_reads_the_archives(self):
		"""An archived status file still protects its job: its name in an open question, its last lines."""
		workdirs, ledger = sys.modules["smk.agents.workdirs"], self.m._submod("ledger")
		for key in self.places:
			archive = self.places[key] / "archive" / "2026-12"
			write(archive / ("t9-asked-%s.md" % key), "STATUS: DONE\n")
			write(archive / ("t9-ready-%s.md" % key), "ready to install\nSTATUS: DONE\n")
			write(archive / ("t9-long-ago-%s.md" % key), "ready to install\n", age=90 * 86400)
		asked = ["### Q7 | What about %s ?\n" % " and ".join("t9-asked-" + key for key in self.places)]
		with mock.patch.object(ledger, "q_load", lambda *_, **__: ("", asked, [])), mock.patch.object(ledger, "conversations", lambda: ({}, {})), \
		     mock.patch.object(ledger, "q_num", lambda _: 7):
			keep = workdirs.keep_jobs(strict=True)
		self.assertEqual(sorted(keep), sorted("t9-%s-%s" % (what, key) for what in ("asked", "ready") for key in self.places))

	def test_full_path_after_archive(self):
		"""An entry with a full path finds its archived file as one with a relative path does: the sweep keeps the folder of a job that is not done."""
		sweep = sys.modules.get("smk.upkeep.work_sweep") or importlib.import_module("smk.upkeep.work_sweep")
		for key, folder in self.places.items():
			live, old = folder / "t9-moved.md", write(folder / "archive" / "2026-12" / "t9-moved.md", "STATUS: HANDOFF\n")
			write(folder / "archive" / "2026-11" / "t9-moved.md", "STATUS: DONE\n")
			entry = row("t9-moved", key, live.as_posix(), done=True)
			with self.subTest(key):
				self.assertEqual(Path(self.sf.status_abspath(entry)), old)
				self.assertIn("not DONE", sweep._status_reason([entry]) or "")
				self.assertEqual([Path(p) for p in (self.sf.status_abspath(entry, strict=True), self.sf._norm_status(entry), self.sf.status_abspath(dict(entry, done=False)),
				                                    self.sf.status_abspath(live.as_posix()))], [live] * 4)
				write(live, "STATUS: DONE\n")
				self.assertEqual(Path(self.sf.status_abspath(entry)), live)
		outside = write(self.root / "else" / "archive" / "2026-12" / "x.md").parents[2] / "x.md"
		self.addCleanup(shutil.rmtree, self.root / "else")
		self.assertEqual(Path(self.sf.status_abspath(row("x", status=outside.as_posix(), done=True))), outside)

	def test_task_loop_after_archive(self):
		"""A hand-off that a finished successor took over stays settled when the files of both are archived."""
		loop = tkit.load_path("fixture_task_progress", KIT.parent / "examples" / "plugins" / "task_progress.py")
		titles = {3: dict(open=True, project_id="beta", ledger_status="in_progress")}
		write(self.places["beta"] / "t3-half.md", "STATUS: HANDOFF\n")
		write(self.places["beta"] / "archive" / "2026-12" / "t3-half.md", "STATUS: HANDOFF\n")
		write(self.places["beta"] / "archive" / "2026-12" / "t3-end.md", "STATUS: DONE\n")
		half, ended = row("t3-half", tasks=[3]), row("t3-end", tasks=[3], done=True, continues=[REL + "t3-half.md"])
		self.assertIn("--continue", str(loop._handoff_lines([half], titles, str(self.home), self.m)))
		self.assertNotIn("--continue", str(loop._handoff_lines([half, ended], titles, str(self.home), self.m)))
		(self.places["beta"] / "t3-half.md").unlink()
		with mock.patch.object(loop, "_agent_handoff", lambda *_: True):
			self.assertNotIn("brief t3-half --continue", str(loop._handoff_lines([half, ended], titles, str(self.home), self.m)), "its file is archived, its entry has not ended")


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
