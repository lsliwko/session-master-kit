"""agent-run with stand-in commands for jobs of a home and two added projects (the status file, the restart line, the collected report), and a
single home whose files and output stay as they were."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases  # noqa: E402  (shared test helper)
sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import fixture_cli  # noqa: E402  (shared test helper)
sys.path.pop(0)

FIXTURE = cases.fixture("test-kit-project-status-files")
KIT, SKIP, REL, row, write, fake_claude = FIXTURE.KIT, FIXTURE.SKIP, FIXTURE.REL, FIXTURE.row, FIXTURE.write, FIXTURE.fake_claude
FAKE_AGENT = r'''#!/usr/bin/env python3
import os, pathlib, sys
work = pathlib.Path(sys.argv[sys.argv.index("-o") + 1]).parent
sys.stdin.buffer.read()
print("OpenAI Codex v0.0.0\n--------\nmodel: actual-model\nreasoning effort: high\nsession id: 12ab3456-1234-4567-89ab-0123456789ab\n--------\nuser", flush=True)
with open(os.environ["FAKE_STATUS"], "a", encoding="utf-8") as status:
	status.write("STATUS: DONE\n")
print("tokens used\n1,234", file=sys.stderr)
(work / "report.md").write_text("final answer\n", encoding="utf-8")
'''


class Launches(FIXTURE.Projects):
	"""agent-run in the fixture of three repositories."""

	def test_launcher(self):
		"""agent-run writes to the status file of the project of the task; an old entry of the home runs on in its new project."""
		tool = write(self.root / "bin" / "codex", FAKE_AGENT)
		tool.chmod(0o755)
		tool.with_suffix(".cmd").write_text('@"%s" -I "%%~dp0codex" %%*\r\n' % sys.executable, encoding="utf-8")
		brief = write(self.root / "job.md", "Do the job.\n")
		for agent, rows in (("t2-start", []), ("t2-again", [row("t2-again", tasks=[2], done=True)])):
			with self.subTest(agent):
				path = write(self.places["alpha"] / (agent + ".md"), "- earlier\n") if rows else self.places["alpha"] / (agent + ".md")
				self.procs(*rows)
				env = dict(PATH=str(tool.parent) + os.pathsep + str(Path(sys.executable).parent) + os.pathsep + self.env["PATH"], FAKE_STATUS=str(path))
				path.parent.mkdir(parents=True, exist_ok=True)
				self.run_kit("agent-run", agent, brief, "--provider", "codex", "--task", 2, "--status", path, env=env)
				entry = self.registered(agent)
				self.assertEqual(self.sf.status_abspath(entry), str(path))
				self.assertEqual((self.sf.entry_key(entry), entry["outcome"]), ("alpha", "DONE"))
				runs = (self.state / "agent-runs.jsonl").read_text(encoding="utf-8").splitlines()
				self.assertEqual((json.loads(runs[-1])["job"], json.loads(runs[-1])["project_id"]), (agent, "alpha"))
		self.procs(row("t2-other", "beta", tasks=[2]))
		_, err = self.run_kit("agent-run", "t2-other", brief, "--provider", "codex", "--task", 2, env=env, ok=False)
		self.assertIn("conflicts with registered project", err)

	def test_launch_details(self):
		"""The launcher takes the status file from the entry, --status or the brief, in the project of the job, and tells the agent its full path."""
		entry, path = self.decoy("t3-old", "- half\n", tasks=[3])
		for text, extra, before, restarts in (("Status file: %s\n" % path.as_posix(), (), "- half\n", 0), ("Do it.\n", (), "STATUS: DONE\n", 1),
		                                      ("Status file: %s\n" % path.as_posix(), ("--status", path), "STATUS: DONE\n", 1)):
			with self.subTest(before=before, extra=extra):
				self.procs(entry)
				path.write_text(before, encoding="utf-8")
				args, err = self.launch("t3-old", text, *extra, status=path)
				self.assertIn("The job status file is %s." % path, " ".join(args))
				self.assertEqual(path.read_text(encoding="utf-8").count("Follow-up started."), restarts, "a restart is noted in its own file")
				self.assertEqual((self.registered("t3-old")["outcome"], self.registered("t3-old")["done_by"]), ("DONE", "status file"))
				self.assertNotIn("is in the projects", err)
		other = self.places["alpha"] / "t3-old.md"
		self.procs(entry)
		for text, extra in (("Status file: %s\n" % other.as_posix(), ()), ("Do it.\n", ("--status", other))):
			self.assertIn("conflicts with registered job", self.launch("t3-old", text, *extra, ok=False)[1])
		self.assertEqual(other.read_text(encoding="utf-8"), "- another job\n")
		# a new job, named only by its brief: the status folder of the project is made
		new = self.places["beta"] / "t3-new.md"
		shutil.rmtree(self.places["beta"])
		self.launch("t3-new", "Status file: %s\n" % new.as_posix(), status=new)
		self.assertEqual((self.registered("t3-new")["status"], self.registered("t3-new")["outcome"]), (new.as_posix(), "DONE"))
		# a job of the home in a working copy writes its report there
		root = self.root / "copy-run"
		self.addCleanup(shutil.rmtree, root, True)
		root.mkdir()
		inside = root / "docs" / "agent-status" / "t1-copy.md"
		args, _ = self.launch("t1-copy", "Do the job.\n", "--root", root, status=inside, task=1)
		self.assertIn("The job status file is %s." % inside, " ".join(args))
		self.assertEqual((self.places["home"] / "t1-copy.md").read_text(encoding="utf-8"), "STATUS: DONE\n", "and brought to the home at the end")

	def test_home_job(self):
		"""A job of the home starts and writes at the home, whatever file of that name an added project or the home's archive has."""
		text = "- alpha's job\nSTATUS: DONE\n"
		others = [write(self.places["alpha"] / "t1-same.md", text), write(self.places["home"] / "archive" / "2026-10" / "t1-same.md", text)]
		mine = self.places["home"] / "t1-same.md"
		for rows, brief, more in (((), "Status file: %st1-same.md\n" % REL, ()), ((), "Do it.\n", ("--status", mine)), ((row("t1-same", tasks=[1], done=True),), "Status file: %st1-same.md\n" % REL, ())):
			with self.subTest(rows=len(rows), brief=brief):
				self.procs(*rows)
				mine.unlink(missing_ok=True)
				args, _ = self.launch("t1-same", brief, *more, status=mine, task=1)
				self.assertIn("The job status file is %s." % mine, " ".join(args))
				self.assertEqual([p.read_text(encoding="utf-8") for p in others], [text] * 2)

	def test_paths_of_a_brief(self):
		"""The status path of a brief: the old relative one means the file of the job's project; another folder is refused."""
		new = self.places["beta"] / "t3-new.md"
		self.assertIn("The job status file is %s." % new, " ".join(self.launch("t3-new", "Status file: %st3-new.md\n" % REL)[0]))
		self.procs(row("t3-none", tasks=[3]))
		none = self.places["beta"] / "t3-none.md"
		shutil.rmtree(self.places["beta"], ignore_errors=True)
		self.assertIn("The job status file is %s." % none, " ".join(self.launch("t3-none", "Do it.\n")[0]), "recorded for the home, no file yet")
		self.assertTrue(none.parent.is_dir(), "ready for the first line")
		entry, path = self.decoy("t3-old", "- half\n", tasks=[3])
		self.procs(entry)
		self.assertIn("The job status file is %s." % path, " ".join(self.launch("t3-old", "Status file: %st3-old.md\n" % REL, status=path)[0]))
		mine = write(self.places["home"] / "t2-far.md", "- half\n")
		self.procs(row("t2-far", "alpha", tasks=[2]))
		self.assertIn("The job status file is %s." % mine, " ".join(self.launch("t2-far", "Do it.\n", status=mine, task=2)[0]), "started before the project was added")
		self.procs(entry)
		self.assertIn("brief file conflicts with a job output", self.run_kit("agent-run", "t3-old", path, "--provider", "claude", "--model", "haiku", "--task", 3,
		              env=fake_claude(self.root / "bin2", self.env["PATH"], self.root / "argv.json", None), ok=False)[1])
		for key in ("alpha", "beta"):
			write(self.places[key] / "t9-two.md", "- half\n")
		self.procs(row("t9-two"))
		self.assertIn("name the project of the job with --task N", self.run_kit("agent-run", "t9-two", write(self.root / "job.md", "Do it.\n"), "--provider", "claude", "--model", "haiku",
		              env=fake_claude(self.root / "bin2", self.env["PATH"], self.root / "argv.json", None), ok=False)[1])
		self.launch("t9-two", "Do it.\n", status=self.places["beta"] / "t9-two.md")
		self.assertEqual(self.registered("t9-two")["outcome"], "DONE", "the way that the message names")
		for task, folder in ((3, self.beta), (1, self.home)):
			_, err = self.launch("t%d-deep" % task, "Status file: %s/deep/docs/agent-status/t%d-deep.md\n" % (folder.as_posix(), task), task=task, ok=False)
			self.assertIn("outside the configured status directory", err)
		here, home = os.getcwd(), type(self).home
		brief = write(self.root / "job.md", "Status file: %st1-n.md\n" % REL)
		seen = self.root / "argv.json"
		seen.unlink(missing_ok=True)
		env = dict(self.env, **fake_claude(self.root / "bin2", self.env["PATH"], seen, None))
		subprocess.run([sys.executable, "-I", str(self.kit / "master.py"), "agent-run", "t1-n", str(brief), "--provider", "claude", "--model", "haiku", "--task", "1"],
		                       cwd=str(self.root), env=env, capture_output=True, text=True, timeout=120)
		self.assertIn("The job status file is %s." % (home / REL / "t1-n.md"), " ".join(json.loads(seen.read_text(encoding="utf-8"))), "started in another folder")
		self.assertEqual(os.getcwd(), here)

	def test_follow_up_after_the_move(self):
		"""The follow-up of a job whose task has moved into an added project since is a run of that project: its folder, its registry entry and
		its ledger run."""
		first_file, path = self.places["home"] / "t2-moved.md", self.places["alpha"] / "t2-moved.md"
		self.launch("t2-moved", "Status file: %st2-moved.md\n" % REL, status=write(first_file), task=1)
		first = self.registered("t2-moved")
		self.assertEqual((first["project_id"], first["agent_run"]["root"]), ("home", str(self.home)))
		path.parent.mkdir(parents=True, exist_ok=True)
		first_file.rename(path)
		first.pop("status_base")
		self.procs(dict(first, tasks=[2]))
		env = fake_claude(self.root / "bin2", self.env["PATH"], self.root / "argv.json", path)
		self.run_kit("agent-run", "t2-moved", write(self.root / "job.md", "Go on.\n"), "--follow-up", env=env)
		entry = self.registered("t2-moved")
		self.assertIn("The job status file is %s." % path, " ".join(json.loads((self.root / "argv.json").read_text(encoding="utf-8"))))
		self.assertNotEqual(entry["run_id"], first["run_id"])
		self.assertEqual((entry["project_id"], entry["agent_run"]["root"], entry["outcome"]), ("alpha", str(self.alpha), "DONE"))
		runs = [json.loads(line) for line in (self.home / "docs" / "ledger.jsonl").read_text(encoding="utf-8").splitlines() if entry["run_id"] in line]
		self.assertEqual({(run["op"], run["project"]) for run in runs}, {("start", "alpha"), ("finish", "alpha")})

	def test_linked_project(self):
		"""A project whose docs folder leads out of its repo does not stop the start of a job of the home."""
		shared, docs = self.folder("shared"), self.alpha / "docs"
		shutil.rmtree(docs, ignore_errors=True)
		docs.symlink_to(shared)
		self.addCleanup(docs.unlink)
		mine = self.places["home"] / "t1-go.md"
		self.launch("t1-go", "Do it.\n", "--status", mine, status=mine, task=1)
		self.assertEqual(self.registered("t1-go")["outcome"], "DONE")


class OneProject(unittest.TestCase):
	"""Without added projects every path is the relative one of the home."""

	def fixture(self, config=None):
		"""(home, state folder, function that runs master.py there) of a single home with the kit and one task."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		root = Path(tmp.name).resolve()
		home, state, user = root / "home", root / "state", root / "user"
		for path in (state, user):
			path.mkdir()
		kit = home / "session-master-kit"
		shutil.copytree(KIT, kit, ignore=SKIP)
		write(home / "docs" / "hard-rules.md", "# Rules\n\n1. ONLY RULE.\n")
		if config:
			write(kit / "session-master-config.json", json.dumps(config))
		env = {k: v for k, v in os.environ.items() if not any(
			part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_", "CLAUDE", "AGENT_ROOT"))}
		env.update(HOME=str(user), USERPROFILE=str(user), SESSION_MASTER_DIR=str(state), SESSION_MASTER_PID=str(os.getppid()),
		           SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1")

		def run(*args, script="master.py", more=None):
			"""Run a kit script in the single home, in this process unless MORE environment is given; returns its output."""
			start = subprocess.run if more else fixture_cli.run
			with mock.patch.dict(sys.modules):
				for name in [n for n in sys.modules if n.split(".")[0] == "smk" or n.startswith("smk_")]:	# of another fixture's kit
					del sys.modules[name]
				r = start([sys.executable, "-I", str(kit / script), *map(str, args)], cwd=str(home), env=dict(env, **(more or {})),
				          capture_output=True, text=True, timeout=120)
			self.assertEqual(r.returncode, 0, r.stderr)
			self.assertNotIn("WARNING: project", r.stderr)
			return r.stdout

		run("t-add", "--title", "Job", "Change")
		return home, state, run

	def test_single_home(self):
		"""Registration, brief, hand-off, status-all and the archive name and use the files as before."""
		home, state, run = self.fixture()
		run("agent-add", "--from", "fixture", "t1-job", "work", "--status", REL + "t1-job.md", "--task", 1)
		entry = json.loads((state / "procs.json").read_text(encoding="utf-8"))[-1]
		self.assertEqual((entry["status"], entry["project_id"]), (REL + "t1-job.md", "home"))
		write(home / REL / "t1-job.md", "- half\nSTATUS: HANDOFF\n")
		write(home / REL / "t9-loose.md", "- loose\n")
		out = run("status-all", "--full")
		self.assertIn("t1-job HANDOFF", out)
		self.assertIn("\nt9-loose UNREGISTERED", "\n" + out)
		run("brief", "t1-job", "--continue", "--task", 1)
		text = (home / "session-master-kit" / "briefs" / "t1-job-continue.md").read_text(encoding="utf-8")
		self.assertIn(REL + "t1-job.md", text)
		self.assertNotIn(str(home / REL), text)
		self.assertIn("closed %st9-loose.md (STATUS: DONE)" % REL, run("close-status", "t9-loose", "over"))

	def test_folders_of_the_home(self):
		"""The setting "folders" of the home moves its status files and briefs; paths stay relative to the home."""
		home, state, run = self.fixture({"folders": {"agent-status": "notes/agents", "briefs": "notes/briefs"}})
		run("brief", "t1-text-20261222", "--task", 1, "--kind", "docs", "--model", "haiku")
		entry = json.loads((state / "procs.json").read_text(encoding="utf-8"))[-1]
		self.assertEqual(entry["status"], "notes/agents/t1-text-20261222.md")
		self.assertIn("Status file: notes/agents/t1-text-20261222.md", (home / "notes" / "briefs" / "t1-text-20261222.md").read_text(encoding="utf-8"))
		write(home / "notes" / "agents" / "t1-text-20261222.md", "- half\nMODEL: claude-opus-5\nSTATUS: HANDOFF\n")
		write(home / "notes" / "agents" / "t9-loose.md", "- loose\n")
		out = run("status-all", "--full")
		self.assertIn("t1-text-20261222 HANDOFF", out)
		self.assertIn("\nt9-loose UNREGISTERED", "\n" + out)
		self.assertIn("closed notes/agents/t9-loose.md", run("close-status", "t9-loose", "over"))
		self.assertFalse((home / "docs" / "agent-status").exists())
		probe = write(home / "probe.py", "\n".join((
			"import importlib.util, sys", "sys.path.insert(0, sys.argv[1])",
			"spec = importlib.util.spec_from_file_location('board', sys.argv[1] + '/dashboard.py')", "board = importlib.util.module_from_spec(spec)",
			"spec.loader.exec_module(board)", "job = 't1-text-20261222'", "from smk.hooks import agent_brief",
			"print(board.M.status_rel(), board.M._submod('agent_metadata').Sources()._notes(job, {}).get('model'))",
			"print(agent_brief._brief_job('Status file: notes/agents/' + job + '.md'))")))
		self.assertEqual(run(home / "session-master-kit", script=probe).splitlines(), ["notes/agents claude-opus-5", "t1-text-20261222"])

	def test_report_of_a_copy(self):
		"""With the setting "folders" the report written in a copy comes to that folder of the home."""
		home, _, run = self.fixture({"folders": {"agent-status": "notes/agents"}})
		copy = home.parent / "copy"
		copy.mkdir()
		more = fake_claude(home.parent / "bin", os.environ["PATH"], home.parent / "argv.json", copy / "notes" / "agents" / "t1-run.md")
		run("agent-run", "t1-run", write(home.parent / "job.md", "Do the job.\n"), "--provider", "claude", "--model", "haiku", "--task", 1, "--root", copy,
		    more=more)
		self.assertEqual((home / "notes" / "agents" / "t1-run.md").read_text(encoding="utf-8"), "STATUS: DONE\n", "written in the copy, brought to the home")
		self.assertFalse((home / "docs" / "agent-status").exists())


if __name__ == "__main__":
	cases.run(Launches, OneProject)
