"""`master.py git-commit`: the setting "git": "commit", the checks, the git calls (a fake git program records them) and, where git
writes are possible, the same on throwaway repositories in a temp folder."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

AGENT_VARIABLES = ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SESSION_MASTER_PROJECT_ID")
STARTED_AS_AGENT = any(os.environ.get(k) for k in AGENT_VARIABLES)	# read before any test changes the environment
ORIGINAL_PATH = os.environ.get("PATH", "")
VARIABLES = ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE"]

FAKE = r'''import hashlib, json, os, stat, sys, time
with open(os.environ["FAKE_GIT"], encoding="utf-8") as f:
	state = json.load(f)
args = sys.argv[1:]
assert args[:4] == ["-c", "core.fsmonitor=false", "-c", "safe.bareRepository=explicit"], args
args = args[4:]
data = sys.stdin.buffer.read().decode("utf-8").split("\0")[:-1]
with open(os.environ["FAKE_GIT"] + ".log", "a", encoding="utf-8") as f:
	f.write(json.dumps(dict(args=args, paths=data, cwd=os.getcwd(), alone=os.getsid(0) == os.getpid(),
	                        env={k: v for k, v in os.environ.items() if k.startswith("GIT_")})) + "\n")
def out(text):
	sys.stdout.write(text)
	sys.exit(0)
def fail(code=1, text="fake failure"):
	sys.stderr.write(text)
	sys.exit(code)
def entry(name, content=None, mode="100644"):
	if content is None:
		if not os.path.lexists(name):
			return ["000000", "0" * 40]
		if os.path.islink(name):
			content, mode = os.readlink(name), "120000"
		else:
			with open(name, "rb") as f:
				content = f.read().decode("latin-1")
	oid = hashlib.sha1(content.encode("latin-1")).hexdigest()
	run["blobs"][oid] = content
	return [mode, oid]
def plain(names):
	assert all(n.startswith(":(literal)") for n in names), names
	return [n[10:] for n in names]
if args[0] == "config":	# also read before git_check: the repository starts after it
	out(state["config"][args[2]] + "\n") if args[2] in state["config"] else fail()
index = os.environ.get("GIT_INDEX_FILE") or os.path.join(state["git_dir"], "index")
def keep():
	with open(os.environ["FAKE_GIT"] + ".run", "w", encoding="utf-8") as f:
		json.dump(run, f)
	os.makedirs(os.path.dirname(index), exist_ok=True)
	with open(index, "w", encoding="utf-8") as f:
		json.dump(run["index"], f)
try:
	with open(os.environ["FAKE_GIT"] + ".run", encoding="utf-8") as f:
		run = json.load(f)
	with open(index, encoding="utf-8") as f:
		run["index"] = json.load(f)
except FileNotFoundError:
	run = dict(index={}, committed={}, blobs={}, head=state["before"], branch=state["branch"], parent=None)
	for row in state["status"]:
		if row[0] not in " ?":
			run["index"][row[3:]] = entry(row[3:])
	run["first"] = dict(run["index"])
	keep()
cmd = args[0]
if cmd == "rev-parse":
	if args[1] == "--show-toplevel":
		out(state["top"] + "\n")
	if args[1] == "--git-dir":
		out(state["git_dir"] + "\n")
	if args[1] == "--git-path":
		out(os.path.join(state["git_dir"], args[2]) + "\n") if state["index_rc"] == 0 else fail()
	if args[1] == "--quiet":
		sys.exit(state["name_rc"])
	out(run["head"] + "\n")
if cmd == "symbolic-ref":
	out(run["branch"] + "\n") if run["branch"] else fail()
if cmd == "log":
	out("".join(row + "\n" for row in state["ahead"])) if state["log_rc"] == 0 else fail()
if cmd == "status":
	out("".join(row + "\0" for row in state["status"])) if state["status_rc"] == 0 else fail()
if cmd == "check-ignore":
	sys.exit(0 if args[-1][2:] in state["ignored"] else 1)
if cmd == "cat-file":
	if args[1] == "-s":
		fail() if state["size_rc"] else out("%d\n" % len(run["blobs"][args[2]]))
	if ":" in args[2]:
		name = args[2].split(":", 1)[1]
		out(state["head"][name]) if name in state["head"] else fail(128)
	if state["cat_rc"]:
		fail(1, "blob is lost")
	sys.stdout.buffer.write(run["blobs"][args[2]].encode("latin-1"))
	sys.exit(0)
if cmd in ("diff-index", "diff-tree"):
	if state[cmd + "_rc"]:
		fail(1, "no diff")
	if "--quiet" in args:
		sys.exit(1 if run["index"] else 0)
	for name, (mode, oid) in sorted((run["committed"] if cmd == "diff-tree" else run["index"]).items()):
		sys.stdout.write(":100644 %s %s %s M\0%s\0" % (mode, "1" * 40, oid, name))
	sys.exit(0)
if cmd == "rev-list":
	out("%s %s\n" % (args[-1], run["parent"]))
if cmd == "update-ref":
	if state["update_rc"] or run["head"] != args[3]:
		fail(1, "cannot lock ref")
	run["head"] = args[2]
	keep()
	sys.exit(0)
if cmd == state["kill"]:
	os.kill(os.getpid(), 9)
if cmd == "add":
	for name, content in state["late"].items():
		with open(name, "w", encoding="utf-8") as f:
			f.write(content)
	for name in plain(data):
		run["index"][name] = entry(name)
	for name, content in state["late_add"].items():
		run["index"][name] = entry(name, content)
	if state["moves"]:
		run["head"] = state["sha"]
	for name, mode in state["late_mode"].items():
		run["index"][name][0] = mode
	for name in state["late_drop"]:
		run["index"].pop(name)
	keep()
	if state["add_rc"]:
		fail(state["add_rc"], "add was rejected")
	sys.exit(0)
if cmd == "commit":
	for name, content in state["hook"].items():
		run["index"][name] = entry(name, content)
	if state["commit_rc"]:
		keep()
		fail(state["commit_rc"], "commit was rejected")
	run["committed"] = dict(run["index"])
	for name, content in state["post"].items():
		run["committed"][name] = entry(name, content)
	run["parent"], run["head"], run["index"] = state["parent"] or run["head"], state["sha"], {}
	run["branch"] = state["branch_after"] or run["branch"]
	keep()
	sys.exit(0)
if cmd == "push":
	time.sleep(state["push_seconds"])
	if state["push_rc"]:
		fail(state["push_rc"], "push was rejected")
	sys.exit(0)
fail(2, "unexpected " + cmd)
'''


class Base(unittest.TestCase):
	"""A home with "git": "commit", an added project with it, one without it, three tasks and a claimed master."""

	@classmethod
	def setUpClass(cls):
		"""Load a copy of the kit in a temporary home."""
		project = tkit.temp_project()
		cls.home = Path(project.proj).resolve()
		cls.extra = Path(tkit.temp_dir("commit-extra-")).resolve()
		cls.plain = Path(tkit.temp_dir("commit-plain-")).resolve()
		kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
		config = {"git": "commit", "projects": {"extra": {"folder": str(cls.extra), "git": "commit", "name": "Other Sources"}, "plain": {"folder": str(cls.plain)}}}
		(kit / "session-master-config.json").write_text(json.dumps(config), encoding="utf-8")
		env = mock.patch.dict(os.environ, dict(project.env, PATH=ORIGINAL_PATH, SESSION_MASTER_SERVER="off"), clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		for label, title in (("", "home work"), ("extra", "other work"), ("plain", "plain work")):
			extra = {"MASTER_TASK_PROJECT": label} if label else {}
			code, out, err = tkit.run_script(kit / "master.py", "t-add", "--title", title, "text of " + title,
			                                 env=dict(os.environ, **extra), cwd=str(cls.home))
			assert code == 0, (out, err)
		for args in (("t-add", "--title", "old work", "text of old work"), ("t-done", "4", "finished")):
			code, out, err = tkit.run_script(kit / "master.py", *args, env=dict(os.environ), cwd=str(cls.home))
			assert code == 0, (out, err)
		cls.script = kit / "master.py"
		cls.m = tkit.load_path("commit_master", kit / "master.py")
		cls.command = next(c for c in cls.m.COMMANDS if c.name == "git-commit")
		cls.module = sys.modules["smk.session.git_commit"] if "smk.session.git_commit" in sys.modules else None

	def setUp(self):
		"""A fresh state of the claim and of the log; the ledger stays."""
		self.stack = contextlib.ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(mock.patch.object(self.m, "session_pid", return_value=123))
		self.stack.enter_context(mock.patch.object(self.m, "owner_state", return_value="alive"))
		self.m.write_lock(dict(name="master", pid=123, session_id="owner", fence_token=1))
		self.log = Path(self.m.STATE) / "git-commit.jsonl"
		self.log.unlink(missing_ok=True)

	def commit(self, *args):
		"""Run the command; return (error text or None, printed text)."""
		printed = io.StringIO()
		with contextlib.redirect_stdout(printed):
			try:
				result = self.command.handler("git-commit", list(args))
			except self.m.KitError as error:
				return str(error), printed.getvalue()
		return ("usage" if result is not None else None), printed.getvalue()

	@contextlib.contextmanager
	def input_waiting(self):
		"""Put text on standard input: no program that the command runs may read it."""
		read, write = os.pipe()
		os.write(write, b"typed\0")
		os.close(write)
		before = os.dup(0)
		os.dup2(read, 0)
		try:
			yield
		finally:
			os.dup2(before, 0)
			os.close(before)
			os.close(read)

	def rows(self):
		"""The rows of the log."""
		return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


@unittest.skipIf(os.name == "nt", "the fake git program is a script with a #! line")
class FakeGit(Base):
	"""Every check and every git call, without git."""

	def setUp(self):
		"""Put the fake program first on PATH, with a repository of one new file."""
		super().setUp()
		folder = Path(tkit.temp_dir("fake-git-"))
		program = folder / "git"
		program.write_text("#!%s\n%s" % (sys.executable, FAKE), encoding="utf-8")
		program.chmod(0o755)
		self.state_file = folder / "state.json"
		self.stack.enter_context(mock.patch.dict(os.environ, PATH=str(folder) + os.pathsep + ORIGINAL_PATH, FAKE_GIT=str(self.state_file)))
		for root in (self.home, self.extra):
			for name in ("src", ".git", ".hidden", "new.txt", "gone.txt"):
				path = root / name
				if path.is_symlink() or path.is_file():
					path.unlink()
				elif path.is_dir():
					shutil.rmtree(path)
		self.write("new.txt", "one\n")
		self.state = dict(top=str(self.home), branch="main", config={"branch.main.remote": "origin", "branch.main.merge": "refs/heads/main"},
		                  ahead=[], log_rc=0, status=["?? new.txt"], status_rc=0, ignored=[], head={}, sha="a" * 40, add_rc=0, commit_rc=0,
		                  push_rc=0, git_dir=".git", push_seconds=0, before="b" * 40, index_rc=0, name_rc=1, late={}, late_add={}, late_mode={},
		                  late_drop=[], hook={}, post={}, parent=None, branch_after="", moves=False, kill="", size_rc=0, cat_rc=0, update_rc=0,
		                  **{"diff-index_rc": 0, "diff-tree_rc": 0})
		self.save()

	def save(self, **change):
		"""Write the answers of the fake program; its repository starts anew."""
		Path(str(self.state_file) + ".run").unlink(missing_ok=True)
		self.state.update(change)
		self.state_file.write_text(json.dumps(self.state), encoding="utf-8")

	def write(self, name, text, root=None):
		"""Write a file of the repository."""
		path = (root or self.home) / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(text if isinstance(text, bytes) else text.encode())
		return path

	def calls(self, *names):
		"""The recorded calls, only those of the commands NAMES when given."""
		log = Path(str(self.state_file) + ".log")
		rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
		return [r for r in rows if not names or r["args"][0] in names]

	def writes(self):
		"""The calls that change something."""
		return self.calls("add", "commit", "push", "update-ref")

	def kinds(self):
		"""The names of the calls that change something."""
		return [r["args"][0] for r in self.writes()]

	def repository(self):
		"""The index, head and branch that the fake program holds; the command left no lock and no copy of the index."""
		self.assertEqual([p.name for p in (self.home / ".git").glob("index*")], ["index"])
		return dict(json.loads(Path(str(self.state_file) + ".run").read_text(encoding="utf-8")),
		            index=json.loads((self.home / ".git" / "index").read_text(encoding="utf-8")))

	def clear(self):
		"""Forget the recorded calls."""
		Path(str(self.state_file) + ".log").unlink(missing_ok=True)

	def refused(self, text, *args, task="1"):
		"""Assert that the command stops with TEXT before it stages."""
		error, printed = self.commit("--task", task, *(args or ("--", "new.txt")))
		self.assertIn(text, error or "(no error)")
		self.assertEqual(self.writes(), [], error)
		return error, printed

	def test_commit_and_push(self):
		"""Stage, commit what is staged and push that commit, with the task's title, and log the run without the message."""
		with self.input_waiting():
			error, printed = self.commit("--task", "T1", "--", "new.txt")
		self.assertIsNone(error)
		add, commit, push = self.writes()
		self.assertEqual(add["args"], ["add", "-A", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"])
		self.assertEqual(add["paths"], [":(literal)new.txt"])
		self.assertEqual((commit["args"], commit["paths"]), (["commit", "-q", "-m", "T1: home work"], []))
		self.assertEqual(push["args"], ["push", "--no-follow-tags", "origin", "a" * 40 + ":refs/heads/main"])
		self.assertEqual(add["cwd"], str(self.home))
		self.assertTrue(all(r["alone"] for r in self.calls()), "no terminal to prompt on")
		self.assertEqual({tuple(r["paths"]) for r in self.calls("rev-parse", "symbolic-ref", "status", "push")}, {()})
		self.assertEqual(self.calls("status")[0]["args"], ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"])
		self.assertEqual(self.calls("log")[0]["args"], ["log", "--format=%h %s", "@{u}.." + "b" * 40])
		self.assertEqual([r["args"] for r in self.calls("diff-index")],
		                 [["diff-index", "--cached", "-z", "--no-renames", "--no-abbrev", "--ignore-submodules=none", "b" * 40]] * 2)
		self.assertEqual(self.calls("diff-tree")[0]["args"],
		                 ["diff-tree", "-r", "-z", "--no-renames", "--no-abbrev", "--ignore-submodules=none", "b" * 40, "a" * 40])
		self.assertIn("pushed to origin refs/heads/main", printed)
		row, = self.rows()
		self.assertEqual((row["task"], row["project"], row["commit"], row["files"], row["result"]), (1, "home", "a" * 40, 1, "pushed"))
		self.assertNotIn("home work", self.log.read_text(encoding="utf-8"))

	def test_environment(self):
		"""Git, its hooks and git_check see no GIT_ variable but the user's transport, configuration files and identity."""
		from smk.session import git_commit
		kept = {name: "mine" for name in ("GIT_SSH", "GIT_SSH_COMMAND", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM",
		                                  "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}
		self.assertEqual(set(git_commit._USER_VARIABLES), set(kept))
		dropped = {name: "1" for name in [*VARIABLES, "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_PAGER", "GIT_TERMINAL_PROMPT",
		                                  "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_EXTERNAL_DIFF"]}
		out = self.home / "seen.json"
		check = [sys.executable, "-c", "import json, os; json.dump([k for k in os.environ if k.startswith('GIT_')], open('seen.json', 'w'))"]
		with mock.patch.dict(os.environ, {**kept, **dropped}), mock.patch.dict(self.m.CONFIG, git_check=check):
			self.assertIsNone(self.commit("--task", "1", "--", "new.txt")[0])
		self.assertEqual(json.loads(out.read_text()), [])
		out.unlink()
		for call in self.calls("add", "commit", "push", "status"):
			index = call["env"].pop("GIT_INDEX_FILE", None)	# the copy of the index
			self.assertEqual((call["env"], bool(index)), (kept, call["args"][0] in ("add", "commit")), call["args"])

	def test_message_and_project(self):
		"""--message replaces the title; an added project runs in its own folder."""
		self.write("new.txt", "x\n", self.extra)
		self.save(top=str(self.extra))
		error, _ = self.commit("--task", "2", "--project", "extra", "--message", "my words", "--", str(self.extra / "new.txt"))
		self.assertIsNone(error)
		self.assertEqual(self.calls("commit")[0]["args"][3], "my words")
		self.assertEqual(self.calls("commit")[0]["cwd"], str(self.extra))
		self.assertEqual(self.rows()[0]["project"], "extra")

	def test_further_repository(self):
		"""A real folder name selects one independent policy and keeps the project's task."""
		root = Path(tkit.temp_dir("further-")).resolve()
		self.write("new.txt", "x\n", root)
		self.save(top=str(root))
		entry = {"path": "$MORE"}
		args = ("--project", "extra", "--repo", root.name, "--", "new.txt")
		with mock.patch.dict(self.m.PROJECTS.rows["extra"], repos=[entry], git_check=["missing-check"]), mock.patch.dict(os.environ, MORE=str(root)):
			self.refused('not "commit"', *args, task="2")
			entry["git"] = "commit"
			self.refused(root.name, "--project", "extra", "--repo", "unknown", "--", "new.txt", task="2")
			with mock.patch.dict(self.m.PROJECTS.rows["extra"], repos=[entry, entry]):
				self.refused("ambiguous", *args, task="2")
			del os.environ["MORE"]
			self.refused("MORE", *args, task="2")
			os.environ["MORE"] = str(root)
			with mock.patch.dict(self.m.PROJECTS.rows["extra"], git="read-only"):
				self.assertIsNone(self.commit("--task", "2", *args)[0])
			self.assertEqual((self.kinds(), {r["cwd"] for r in self.calls()}), (["add", "commit", "push"], {str(root)}))
			self.assertEqual(self.rows()[-1]["repo"], root.name)

	def test_name_of_the_project_and_done_task(self):
		"""--project takes the listed name; a finished task counts; "t" before the number is accepted."""
		self.write("new.txt", "x\n", self.extra)
		self.save(top=str(self.extra))
		self.assertIsNone(self.commit("--task", "t2", "--project", "Other Sources", "--", "new.txt")[0])
		self.save(top=str(self.home))
		self.assertIsNone(self.commit("--task", "4", "--", "new.txt")[0])
		self.assertEqual(self.calls("commit")[-1]["args"][3], "T4: old work")

	def test_without_added_projects(self):
		"""A home without "projects" commits; every other key is unknown."""
		with mock.patch.object(self.m, "PROJECTS", None):
			self.refused("unknown project: extra", "--project", "extra", "--", "new.txt")
			self.assertIsNone(self.commit("--task", "1", "--", "new.txt")[0])

	def test_alias_without_projects(self):
		"""Aliases of the home are known also without added projects."""
		with mock.patch.dict(self.m.CONFIG, project_aliases=["Mine"]):
			del self.m.CONFIG["projects"]
			self.assertIsNone(self.commit("--task", "1", "--project", "Mine", "--", "new.txt")[0])
		self.assertEqual(self.rows()[0]["project"], "home")

	def test_only_staged_files(self):
		"""Nothing to add: the staged deletion is committed as it is."""
		self.save(status=["D  gone.txt"])
		self.assertIsNone(self.commit("--task", "1", "--", "gone.txt")[0])
		self.assertEqual([r["args"][0] for r in self.writes()], ["commit", "push"])

	def test_interrupted_commit(self):
		"""An interrupt leaves the index as it was."""
		repository = self.module_of()._Repository
		real = repository.run

		def run(repo, *args, **kw):
			"""Interrupt at the commit and pass other calls on."""
			if args[0] == "commit":
				raise KeyboardInterrupt
			return real(repo, *args, **kw)

		with mock.patch.object(repository, "run", run), self.assertRaises(KeyboardInterrupt):
			self.commit("--task", "1", "--", "new.txt")
		self.assertEqual((self.kinds(), self.repository()["index"]), (["add"], {}))
		self.assertEqual(self.rows()[-1]["result"], "commit-failed")

	def test_slow_push(self):
		"""A push has a time limit of its own."""
		module = self.module_of()
		self.assertEqual((module.GIT_SECONDS, module.PUSH_SECONDS, module.CHECK_SECONDS), (600, 1800, 600))
		self.save(push_seconds=30)
		with mock.patch.object(module, "PUSH_SECONDS", 2):
			error, _ = self.commit("--task", "1", "--", "new.txt")
		self.assertIn("PUSH FAILED", error)
		self.assertIn("timed out", error)

	def test_git_cannot_start(self):
		"""A git program that cannot run is a refusal, not a crash."""
		Path(os.environ["PATH"].split(os.pathsep)[0], "git").write_text("#!/no/such/interpreter\n", encoding="utf-8")
		self.refused("cannot read the setting light.history")

	def test_log_and_state_folder(self):
		"""A log that cannot be written is a warning; a missing state folder is made."""
		self.log.mkdir()
		error, printed = self.commit("--task", "1", "--", "new.txt")
		self.log.rmdir()
		self.assertIsNone(error)
		self.assertIn("the run is not in the log", printed)
		state = os.path.join(tkit.temp_dir("commit-state-"), "new")
		with mock.patch.object(self.m, "STATE", state):
			self.assertIsNone(self.commit("--task", "1", "--", "new.txt")[0])
		self.assertTrue(os.path.isfile(os.path.join(state, "git-commit.jsonl")))

	def test_git_folder_elsewhere(self):
		"""The markers are looked for where git keeps its files (a working tree of another repository)."""
		elsewhere = Path(tkit.temp_dir("git-dir-"))
		(elsewhere / "MERGE_HEAD").write_text("x", encoding="utf-8")
		self.save(git_dir=str(elsewhere))
		self.refused("in the middle of: merge")

	def test_named_paths(self):
		"""A folder means its changed files, also dot files and deleted ones; other changes stay out."""
		for name in ("src/a.py", "src/.env_notes", "src/sub/b.py", "srcx.txt", ".hidden"):
			self.write(name, "text\n")
		self.save(status=["?? src/a.py", "?? src/.env_notes", " M src/sub/b.py", " D src/gone.py", "?? srcx.txt", "?? new.txt", "?? .hidden"])
		error, _ = self.commit("--task", "1", "--", "src/", ".hidden")
		self.assertIsNone(error)
		expected = [".hidden", "src/.env_notes", "src/a.py", "src/gone.py", "src/sub/b.py"]
		self.assertEqual(self.calls("add")[0]["paths"], [":(literal)" + p for p in expected])
		self.assertEqual(sorted(self.repository()["committed"]), expected)

	def test_dot_names_the_repository(self):
		"""`.` means every changed file of the repository."""
		self.write("b.txt", "b\n")
		self.save(status=["?? new.txt", "?? b.txt"])
		self.assertIsNone(self.commit("--task", "1", "--", ".")[0])
		self.assertEqual(self.calls("add")[0]["paths"], [":(literal)b.txt", ":(literal)new.txt"])

	def test_staged_before(self):
		"""A file that is staged completely is committed without a second add; nothing is unstaged that was staged before."""
		self.write("b.txt", "b\n")
		self.save(status=["D  gone.txt", " M b.txt", "A  new.txt"], commit_rc=1)
		error, _ = self.commit("--task", "1", "--", "gone.txt", "b.txt", "new.txt")
		self.assertIn("the commit failed", error)
		self.assertEqual(self.calls("add")[0]["paths"], [":(literal)b.txt"])
		self.assertEqual(self.repository()["index"], self.repository()["first"])

	def test_partly_staged(self):
		"""A file staged by hand and changed again is refused by name before anything is staged."""
		for codes in (["MM new.txt"], ["AM new.txt"], ["D  new.txt", "?? new.txt"]):
			self.save(status=codes)
			self.refused("staged by hand and changed again, stage or unstage first: new.txt")

	def test_failures_unstage(self):
		"""A failed add or commit leaves the index as it was, also what a hook added to it; an index in use stops the run."""
		for change, message in ((dict(commit_rc=1, hook={"other.txt": "from the hook"}), "commit was rejected\nA hook changed the index, that is not kept: other.txt"), (dict(add_rc=1), "staging failed")):
			self.save(**change)
			error, printed = self.commit("--task", "1", "--", "new.txt")
			self.assertIn(message, error)
			self.assertNotIn("WARNING", printed)
			self.assertEqual((self.repository()["index"], self.calls("push")), ({}, []))
			self.assertEqual((self.rows()[-1]["result"], self.rows()[-1]["commit"]), ("commit-failed", None))
		self.save(moves=True)
		self.assertIn("the last commit changed during the run", self.commit("--task", "1", "--", "new.txt")[1])
		self.assertEqual(self.repository()["index"], {})
		self.clear()
		lock = self.write(".git/index.lock", "of another program")
		self.refused("the index is in use; nothing is staged")
		self.assertEqual(lock.read_text(), "of another program")
		self.save(index_rc=1)
		self.refused("cannot find the index; nothing is staged")
		self.write(".git/smk-index-x-y/index", "of a killed run")
		self.refused("index.lock beside it. Nothing else: the index is right")

	def test_claim_lost(self):
		"""The claim is read again after git_check and the lock, and before the push."""
		from smk.session import locking
		module = self.module_of()
		mine = dict(name="master", pid=123, session_id="owner", fence_token=1)
		lose = lambda: self.m.write_lock(dict(mine, name="other", pid=999, fence_token=2))
		real_lock, real_check, real_run = locking.lock_ex, module._project_check, module._Repository.run

		def lock(stream, *args, **kw):
			"""Lose the state before the kit's lock is taken."""
			if str(getattr(stream, "name", "")).endswith(module.LOCK):
				lose()
			return real_lock(stream, *args, **kw)

		for patch in (mock.patch.object(module, "_project_check", lambda *a: (real_check(*a), lose())), mock.patch.object(locking, "lock_ex", lock)):
			self.m.write_lock(mine)
			with patch:
				self.refused("requires a live master claim")

		def run(repo, *args, **kw):
			"""Lose the state before the commit runs."""
			if args[0] == "commit":
				lose()
			return real_run(repo, *args, **kw)

		self.m.write_lock(mine)
		with mock.patch.object(module._Repository, "run", run):
			error, _ = self.commit("--task", "1", "--", "new.txt")
		self.assertIn("requires a live master claim", error)
		self.assertIn("nothing pushed; commit %s stays in the local repository." % ("a" * 12), error)
		self.assertEqual(self.kinds(), ["add", "commit"])
		self.assertEqual((self.rows()[-1]["result"], self.rows()[-1]["commit"]), ("push-failed", "a" * 40))

	def test_git_ended(self):
		"""After a time limit or a kill the lock file of git is mentioned; after a plain failure it is not."""
		note = ".git/index.lock may be left: look at it, this command does not delete it."
		self.save(add_rc=1)
		self.assertNotIn(note, self.commit("--task", "1", "--", "new.txt")[1])
		self.save(add_rc=0, kill="add")
		self.assertIn(note, self.commit("--task", "1", "--", "new.txt")[1])
		self.save(kill="", push_seconds=30)
		with mock.patch.object(self.module_of(), "PUSH_SECONDS", 2):
			self.assertIn(note, self.commit("--task", "1", "--", "new.txt")[1])
		Path(os.environ["PATH"].split(os.pathsep)[0], "git").write_text("#!/no/such/interpreter\n", encoding="utf-8")
		self.assertNotIn(note, self.commit("--task", "1", "--", "new.txt")[1])

	def test_staged_content_is_checked(self):
		"""What changes between the check and the staging is refused; the index is put back."""
		key = "AKIA" + "ABCDEFGHIJKLMNOP"
		for change, message in (
				(dict(late={"new.txt": key}), "likely cloud access key in the added lines of new.txt"),
				(dict(late_add={"extra.txt": "x"}), "what is staged is not what was checked: extra.txt"),
				(dict(late_drop=["new.txt"]), "what is staged is not what was checked: new.txt"),
				(dict(late_mode={"new.txt": "160000"}), "a repository of its own, not committed: new.txt"),
				(dict(size_rc=1), "cannot read what is staged of new.txt"),
				(dict(cat_rc=1), "cannot read what is staged of new.txt:\nblob is lost"),
				(dict(**{"diff-index_rc": 1}), "cannot compare what is committed:\nno diff"),
		):
			self.write("new.txt", "one\n")
			self.clear()
			before = dict(self.state)
			self.save(**change)
			error, _ = self.commit("--task", "1", "--", "new.txt")
			self.assertIn(message, error or "", change)
			self.assertEqual(self.calls("commit", "push"), [], change)
			self.assertEqual(self.repository()["index"], {}, change)
			self.state = before
		self.write("new.txt", "1\n")
		self.save(late={"new.txt": "123456789"})
		with mock.patch.object(self.module_of(), "MAX_BYTES", 4):
			self.assertIn("new.txt has 0 MB", self.commit("--task", "1", "--", "new.txt")[0])
		self.clear()
		self.save(late={}, name_rc=128)
		self.refused("cannot look for new.txt in the last commit")

	def test_commit_differs(self):
		"""A commit that is not what was checked is not pushed; it is undone when it is the only new commit on main."""
		self.save(status=["A  new.txt"], post={"new.txt": "rewritten"})
		error, _ = self.commit("--task", "1", "--", "new.txt")
		self.assertIn("NOTHING PUSHED, the commit differs in: new.txt. The commit is undone", error)
		self.assertEqual(self.calls("update-ref")[0]["args"], ["update-ref", "refs/heads/main", "b" * 40, "a" * 40])
		self.assertEqual(self.calls("push"), [])
		run = self.repository()
		self.assertEqual((run["head"], run["index"]), ("b" * 40, run["first"]))
		self.assertEqual((self.rows()[-1]["result"], self.rows()[-1]["commit"]), ("commit-failed", None))
		self.save(status=["?? new.txt"], post={"hooked.txt": "added by a hook"})
		error, _ = self.commit("--task", "1", "--", "new.txt")
		self.assertIn("the commit differs in: hooked.txt", error)
		self.assertEqual(self.repository()["index"], {})
		for change, message in ((dict(update_rc=1), "the commit differs in: hooked.txt"),
		                        (dict(update_rc=0, parent="c" * 40), "another commit or branch came in between"),
		                        (dict(parent="b" * 40 + " " + "c" * 40), "another commit or branch came in between"),
		                        (dict(parent=None, branch_after="side"), "another commit or branch came in between"),
		                        (dict(branch_after="", **{"diff-tree_rc": 1}), "cannot compare")):
			self.clear()
			self.save(**change)
			error, _ = self.commit("--task", "1", "--", "new.txt")
			self.assertIn(message, error)
			if "diff-tree_rc" not in change:
				self.assertIn("Commit %s STAYS in the local repository" % ("a" * 12), error)
			self.assertEqual(self.calls("push"), [], change)
			self.assertEqual((self.repository()["head"], self.rows()[-1]["commit"]), ("a" * 40, "a" * 40), change)

	def test_refused_push(self):
		"""The commit stays; no retry, pull, reset or force. The next call with --with-earlier pushes it."""
		self.save(push_rc=1)
		error, _ = self.commit("--task", "1", "--", "new.txt")
		self.assertIn("PUSH FAILED. Commit " + "a" * 12 + " stays", error)
		self.assertIn("--with-earlier pushes it", error)
		self.assertIn("push was rejected", error)
		self.assertEqual(self.kinds(), ["add", "commit", "push"])
		self.assertEqual((self.rows()[0]["result"], self.rows()[0]["commit"]), ("push-failed", "a" * 40))
		self.clear()
		self.save(push_rc=0, status=[], before="a" * 40, ahead=["aaaaaaa T1: home work", "ccccccc more"])
		for path in ("new.txt", "."):
			error, _ = self.refused("nothing changed at: " + path, "--", path)
			self.assertIn("\n2 commit(s) are not pushed yet; --with-earlier pushes them:\naaaaaaa T1: home work\nccccccc more", error)
		for path in ("new.txt", "."):
			self.clear()
			self.save()
			error, printed = self.commit("--task", "1", "--with-earlier", "--", path)
			self.assertIsNone(error)
			self.assertIn("Nothing to commit; pushed 2 earlier commit(s) to origin refs/heads/main.", printed)
			self.assertEqual(self.kinds(), ["push"])
			self.assertEqual(self.writes()[0]["args"][-1], "a" * 40 + ":refs/heads/main")
			self.assertEqual((self.rows()[-1]["result"], self.rows()[-1]["commit"], self.rows()[-1]["files"]), ("pushed", "a" * 40, 0))
		self.clear()
		error, printed = self.commit("--task", "1", "--dry-run", "--with-earlier", "--", ".")
		self.assertIsNone(error)
		self.assertIn("0 file(s)", printed)
		self.assertNotIn("needs --with-earlier", printed)
		self.save(status=["?? new.txt"])
		self.refused("nothing changed at: same.txt", "--with-earlier", "--", "new.txt", "same.txt")
		self.refused("nothing changed at: same.txt", "--with-earlier", "--", "same.txt", "new.txt")
		self.assertNotIn("not pushed", self.refused("nothing changed at: same.txt", "--with-earlier", "--", "new.txt", "same.txt")[0])
		self.save(status=[], ahead=[])
		self.refused("nothing changed at: new.txt", "--with-earlier", "--", "new.txt")
		self.assertNotIn("not pushed", self.refused("nothing changed at: new.txt")[0])

	def test_state_after_git_check(self):
		"""What git_check changes in the repository counts: branch, unfinished operation, unpushed commits."""
		change = ("import json, sys; p = sys.argv[1]; s = json.load(open(p)); s.update(json.loads(sys.argv[2])); json.dump(s, open(p, 'w'))")
		for new, message in ((dict(branch="other"), "is on other, not on main"), (dict(ahead=["abc1234 late"]), "--with-earlier"),
		                     (dict(status=[]), "nothing changed")):
			before = dict(self.state)
			with mock.patch.dict(self.m.CONFIG, git_check=[sys.executable, "-c", change, str(self.state_file), json.dumps(new)]):
				self.refused(message)
			self.state = before
			self.save()
		marker = self.home / ".git" / "MERGE_HEAD"
		make = "import os; os.makedirs('.git', exist_ok=True); open('.git/MERGE_HEAD', 'w')"
		with mock.patch.dict(self.m.CONFIG, git_check=[sys.executable, "-c", make]):
			self.refused("in the middle of: merge")
		marker.unlink()

	def test_no_commit_id(self):
		"""Without the id of the new commit nothing is pushed."""
		self.save(sha="")
		error, _ = self.commit("--task", "1", "--", "new.txt")
		self.assertIn("committed, but the commit cannot be read; nothing pushed", error)
		self.assertEqual(self.calls("push"), [])

	def test_earlier_commits(self):
		"""Commits that are not pushed are listed and need --with-earlier."""
		self.save(ahead=["abc1234 older work"])
		_, printed = self.refused("--with-earlier")
		self.assertIn("Not pushed yet: abc1234 older work", printed)
		error, printed = self.commit("--task", "1", "--with-earlier", "--", "new.txt")
		self.assertIsNone(error)
		self.assertIn("older work", printed)
		self.assertEqual(len(self.calls("push")), 1)

	def test_no_first_commit(self):
		"""Without a commit to compare with there is no run."""
		self.save(before="")
		self.refused("has no upstream")

	def test_dry_run(self):
		"""Files, sizes, message and target; no write and no git_check."""
		self.save(status=["?? new.txt", " D gone.txt"], ahead=["abc1234 older"])
		with mock.patch.dict(self.m.CONFIG, git_check=[sys.executable, "-c", "open('checked', 'w')"]):
			error, printed = self.commit("--task", "1", "--dry-run", "--", "new.txt", "gone.txt")
		self.assertIsNone(error)
		for text in ("4 bytes  new.txt", "deleted  gone.txt", "Message: T1: home work", "Target: origin refs/heads/main, 2 file(s)",
		             "needs --with-earlier", "abc1234 older"):
			self.assertIn(text, printed)
		self.assertEqual(self.writes(), [])
		self.assertFalse((self.home / "checked").exists())
		self.assertEqual(self.rows()[0]["result"], "dry-run")
		self.save(ahead=[])
		self.assertNotIn("needs --with-earlier", self.commit("--task", "1", "--dry-run", "--", "new.txt")[1])

	def test_setting(self):
		"""Only "commit" allows; a wrong value counts as read-only and is named."""
		for value in (None, "read-only", "deny", "Commit", True):
			with mock.patch.dict(self.m.CONFIG, git=value):
				self.refused('"git" setting of home is not "commit"')
		self.refused('"git" setting of plain is not "commit"', "--project", "plain", "--", "new.txt", task="3")
		from smk.project import settings
		with mock.patch.object(sys, "stderr", io.StringIO()) as err, mock.patch.object(settings, "_WARNED", set()):
			with mock.patch.dict(self.m.CONFIG, git="yes"):
				self.commit("--task", "1", "--", "new.txt")
			with mock.patch.dict(self.m.PROJECTS.rows["extra"], git="always"):
				self.refused('setting of extra is not "commit"', "--project", "extra", "--", "new.txt", task="2")
		self.assertIn('session-master: git: expected "read-only", "deny" or "commit"', err.getvalue())
		self.assertIn("session-master: projects.extra.git: expected", err.getvalue())

	def test_task_and_project(self):
		"""The task has to exist and to belong to the project."""
		self.refused("task T99 does not exist", task="99")
		self.refused("T2 belongs to project extra, not home", task="2")
		self.refused("T1 belongs to project home, not extra", "--project", "extra", "--", "new.txt")
		self.refused("unknown project: nope", "--project", "nope", "--", "new.txt")

	def test_arguments(self):
		"""A missing task, no "--" and an unknown option are usage errors; no path and an empty message are refused."""
		for args in (["--", "new.txt"], ["--task", "1", "new.txt"], ["--task", "1"], ["--task", "x", "--", "new.txt"],
		             ["--task", "1", "--allow-secret", "new.txt", "--", "new.txt"], ["--task", "1", "new.txt", "--", "new.txt"],
		             ["--task", "1", "--message", "--dry-run", "--", "new.txt"], ["--task", "1", "--project", "--dry-run", "--", "new.txt"],
		             ["--task", "--dry-run", "--", "new.txt"]):
			self.assertEqual(self.commit(*args)[0], "usage", args)
		self.assertFalse(self.log.exists())
		self.refused("name at least one path", "--")
		self.refused("an empty path", "--", "")
		self.refused("the message is empty", "--message", "  ", "--", "new.txt")

	def test_paths(self):
		"""Outside the repository, in .git, ignored and unchanged paths are refused."""
		self.refused("outside the repository: ../x", "--", "../x")
		self.refused("outside the repository", "--", str(self.extra / "new.txt"))
		self.refused("outside the repository: .git/config", "--", ".git/config")
		self.refused("outside the repository: .GIT", "--", ".GIT")
		with mock.patch("os.path.relpath", side_effect=ValueError):	# Windows: another drive
			self.refused("outside the repository: new.txt")
		self.save(ignored=["out.log"])
		self.refused("ignored by git, not committed: out.log", "--", "out.log")
		call = self.calls("check-ignore")[-1]
		self.assertEqual(call["args"], ["check-ignore", "-q", "--", "./out.log"])
		self.refused("nothing changed at: same.txt", "--", "same.txt")
		self.save(status=[])
		self.refused("nothing changed at: .", "--", ".")

	@unittest.skipUnless(hasattr(os, "symlink"), "no links")
	def test_link(self):
		"""A link is committed as a link, its target is not followed; a linked folder that leaves the repository is outside."""
		(self.home / "docs").mkdir(exist_ok=True)
		link = self.home / "docs" / "link"
		link.unlink(missing_ok=True)
		link.symlink_to(self.extra)
		self.save(status=["?? docs/link"])
		self.assertIsNone(self.commit("--task", "1", "--", "docs/link")[0])
		self.assertEqual(self.calls("add")[0]["paths"], [":(literal)docs/link"])
		Path(str(self.state_file) + ".log").unlink()
		self.refused("outside the repository", "--", "docs/link/x")

	def test_repository_state(self):
		"""Only the top folder of a repository on main with an upstream and without an unfinished operation."""
		self.save(top=str(self.extra))
		self.refused("is not the top folder")
		self.save(top="")
		self.refused("is not the top folder")
		self.save(top=str(self.home), branch="feature")
		self.refused("is on feature, not on main")
		self.save(branch="")
		self.refused("is on no branch")
		self.save(branch="main")
		for name, label in (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
			marker = self.write(".git/" + name, "x")
			self.refused("in the middle of: " + label)
			marker.unlink()
		for change in (dict(config={"branch.main.merge": "refs/heads/main"}), dict(config={"branch.main.remote": "origin"}), dict(log_rc=128)):
			before = {k: self.state[k] for k in change}
			self.save(**change)
			self.refused("has no upstream")
			self.save(**before)
		self.save(status_rc=1)
		self.refused("cannot read the repository")

	def test_index(self):
		"""Staged changes that are not named and conflicts stop the commit."""
		for code in ("M ", "A ", "D "):
			self.save(status=["?? new.txt", code + " other.txt"])
			self.refused("already staged but not named: other.txt")
		for code in ("UU", "AA", "DD", "AU"):
			self.save(status=["?? new.txt", code + " other.txt"])
			self.refused("unresolved conflict in: other.txt")
		self.save(status=["?? new.txt", " M other.txt", " D gone.txt"])
		self.assertIsNone(self.commit("--task", "1", "--", "new.txt")[0])

	def test_large_file_and_repository(self):
		"""Over the limit and a repository of its own are named and stop the commit."""
		self.assertEqual(self.module_of().MAX_BYTES, 95 * 1024 * 1024)
		with mock.patch.object(self.module_of(), "MAX_BYTES", 4):
			self.assertIsNone(self.commit("--task", "1", "--dry-run", "--", "new.txt")[0])
			self.write("new.txt", "12345")
			self.refused("new.txt has 0 MB, more than 0 MB")
		(self.home / "src").mkdir(exist_ok=True)
		self.save(status=["?? src/"])
		self.refused("a repository of its own, not committed: src/", "--", "src")
		self.save(status=[" M src"])
		self.refused("a repository of its own", "--", "src")

	def module_of(self):
		"""The module of the command as this kit copy loaded it."""
		self.commit("--task", "1", "--")
		return sys.modules["smk.session.git_commit"]

	def test_login_files(self):
		"""Files with the name of a login or key file are refused in every folder; deleting one is allowed."""
		for name in (".env", ".env.local", "auth.json", "my-OAuth-client.json", "credentials.txt", "id_rsa", "id_dsa", "id_ecdsa",
		             "id_ed25519", "x.pem", "x.key", "x.p12", "x.pfx", "x.ppk"):
			path = self.write("src/" + name, "x\n")
			self.save(status=["?? src/" + name])
			self.refused("src/%s has the name of a login or key file" % name, "--", "src")
			path.unlink()
		self.save(status=[" D src/.env"])
		self.assertIsNone(self.commit("--task", "1", "--", "src")[0])

	def test_secrets(self):
		"""Keys and tokens in added lines stop the commit; the built texts keep this file itself committable."""
		found = {
			"private key block": "-----BEGIN " + "RSA PRIVATE KEY-----",
			"cloud access key": "k = " + "AKIA" + "ABCDEFGHIJKLMNOP",
			"cloud API key": "AIza" + "a" * 35,
			"cloud storage key": "AccountKey=" + "a" * 44,
			"access token": "ghp_" + "a" * 36,
			"API key": "sk-" + "a" * 40,
		}
		for prefix in ("gho_", "ghu_", "ghs_", "ghr_"):
			found_more = prefix + "a" * 36
			self.write("new.txt", found_more)
			self.refused("likely access token")
		for prefix in ("xoxa-", "xoxp-", "xoxr-", "xoxs-"):
			self.write("new.txt", prefix + "1" * 12)
			self.refused("likely access token")
		for label, text in found.items():
			self.write("new.txt", "fine\n" + text + "\n")
			self.refused("likely %s in the added lines of new.txt" % label)
		for text in ("ASIA" + "ABCDEFGHIJKLMNOP", "github_pat_" + "a" * 50, "glpat-" + "a" * 20, "xoxb-" + "1" * 12,
		             "sk-" + "proj-" + "a" * 32, "sk-" + "ant-api03-" + "a" * 32):
			self.write("new.txt", text)
			self.refused("likely ")
		near = ["task-" + "a" * 40, "AKIA short", "ghp_short", "X" + "AKIA" + "A" * 16, "AKIA" + "A" * 17, "X" + "AIza" + "a" * 35,
		        "X" + "ghp_" + "a" * 36]
		self.write("new.txt", "\n".join(near))
		self.assertIsNone(self.commit("--task", "1", "--dry-run", "--", "new.txt")[0])

	def test_only_added_lines(self):
		"""A line that the last commit has already is not added; a second copy of it is."""
		key = "AKIA" + "ABCDEFGHIJKLMNOP"
		self.write("new.txt", key + "\r\nmore\n")
		self.save(status=[" M new.txt"], head={"new.txt": key + "\n"})
		self.assertIsNone(self.commit("--task", "1", "--dry-run", "--", "new.txt")[0])
		self.save(head={"new.txt": key + "\r\n"})
		self.write("new.txt", key + "\nmore\n")
		self.assertIsNone(self.commit("--task", "1", "--dry-run", "--", "new.txt")[0])
		self.write("new.txt", key + "\n" + key + "\n")
		self.refused("cloud access key")

	@unittest.skipUnless(hasattr(os, "symlink"), "no links")
	def test_secret_in_link_target(self):
		"""The text of a link is checked, not the file behind it."""
		link = self.home / "gone.txt"
		link.symlink_to("AKIA" + "ABCDEFGHIJKLMNOP")
		self.save(status=["?? gone.txt"])
		self.refused("cloud access key", "--", "gone.txt")

	def test_git_check(self):
		"""The command of the project runs in its folder before staging; a failure shows its output."""
		ok = [sys.executable, "-c", "import os, sys; assert not sys.stdin.read(); open('checked', 'w').write(os.getcwd())"]
		with mock.patch.dict(self.m.CONFIG, git_check=ok), self.input_waiting():
			self.assertIsNone(self.commit("--task", "1", "--", "new.txt")[0])
		self.assertEqual((self.home / "checked").read_text(), str(self.home))
		(self.home / "checked").unlink()
		Path(str(self.state_file) + ".log").unlink()
		bad = [sys.executable, "-c", "import sys; print('x' * 9000); sys.stderr.write('release check says no'); raise SystemExit(3)"]
		with mock.patch.dict(self.m.CONFIG, git_check=bad):
			error, _ = self.refused("git_check failed with exit code 3")
		self.assertIn("release check says no", error)
		self.assertLess(len(error), 4200)
		with mock.patch.dict(self.m.PROJECTS.rows["extra"], git_check=bad):
			self.write("new.txt", "x\n", self.extra)
			self.save(top=str(self.extra))
			self.refused("git_check failed", "--project", "extra", "--", "new.txt", task="2")
		self.save(top=str(self.home))
		for wrong in ("make", [1], [" "]):
			with mock.patch.dict(self.m.CONFIG, git_check=wrong):
				self.refused("is not a list of words")
		with mock.patch.dict(self.m.CONFIG, git_check=["no-such-program-here"]):
			self.refused("git_check cannot run")
		module = self.module_of()
		with mock.patch.dict(self.m.CONFIG, git_check=[sys.executable, "-c", "import time; time.sleep(30)"]):
			with mock.patch.object(module, "CHECK_SECONDS", 1):
				self.refused("did not end within 1 seconds")
		with mock.patch.dict(self.m.CONFIG, git_check=[]):
			self.assertIsNone(self.commit("--task", "1", "--", "new.txt")[0])

	def test_no_git(self):
		"""Without a git program the command says so."""
		with mock.patch.dict(os.environ, PATH=str(self.plain)):
			self.refused("no git program on PATH")

	def test_master_only(self):
		"""A started agent and a session without the claim are refused, also when the command is hidden in a shell."""
		for variable in AGENT_VARIABLES[:3]:
			with mock.patch.dict(os.environ, {variable: "x"}):
				self.refused("git-commit is master-only")
		with mock.patch.object(self.m, "session_pid", return_value=999):
			self.refused("requires a live master claim")
		self.assertEqual((self.rows()[-1]["result"], self.rows()[-1]["project"]), ("refused", "home"))
		check = [sys.executable, "-c", "open('checked', 'w')"]
		for args in (("--dry-run", "--", "new.txt"), ("--", "new.txt")):
			with mock.patch.dict(self.m.CONFIG, git_check=check):
				for variable in AGENT_VARIABLES[:3]:
					with mock.patch.dict(os.environ, {variable: "x"}):
						self.refused("git-commit is master-only", *args)
				with mock.patch.object(self.m, "session_pid", return_value=999):
					self.refused("requires a live master claim", *args)
			self.assertFalse((self.home / "checked").exists(), args)
		for value in (None, "read-only", "deny"):
			with mock.patch.dict(self.m.CONFIG, git=value):
				self.refused('"git" setting of home is not "commit"', "--dry-run", "--", "new.txt")
		self.refused('"git" setting of plain is not "commit"', "--project", "plain", "--dry-run", "--", "new.txt", task="3")

	def test_command_line(self):
		"""The command runs in the calling process and ends with an error without a claim of this process."""
		env = dict(os.environ, SMK_AGENT_JOB="x")
		code, out, err = tkit.run_script(self.script, "git-commit", "--task", "1", "--", "new.txt", env=env, cwd=str(self.home))
		self.assertEqual(code, 1, (out, err))
		self.assertIn("git-commit is master-only", out + err)

	def test_one_at_a_time(self):
		"""A run waits for the lock of the one that is going on."""
		module = self.module_of()
		from smk.session import locking
		from smk.base import platform_compat as PC
		with open(os.path.join(self.m.STATE, module.LOCK), "a+") as held:
			locking.lock_ex(held)
			check = [sys.executable, "-c", "open('checked', 'w')"]
			with mock.patch.object(locking, "LOCK_WAIT", 0.2), self.assertRaises(PC.state_files().LockTimeout):
				with mock.patch.dict(self.m.CONFIG, git_check=check):
					self.commit("--task", "1", "--", "new.txt")
		self.assertEqual({r["args"][0] for r in self.calls()}, {"config"}, "the repository is read inside the lock, only its setting before")
		self.assertTrue((self.home / "checked").exists(), "git_check runs before the lock")
		(self.home / "checked").unlink()


class Guard(Base):
	"""Direct git stays blocked and agents cannot reach the command."""

	def reason(self, command, **extra):
		"""The hook's decision for a shell command."""
		return self.m._hook_builtin_reason(dict(tool_name="Bash", tool_input={"command": command}, cwd=str(self.home), **extra))

	def test_direct_git_stays_blocked(self):
		"""With "commit" the home is guarded and an added project stays read-only for direct git."""
		for command in ("git add .", "git commit -m x", "git push", 'git -C "%s" commit' % self.extra.as_posix()):
			self.assertTrue(self.reason(command), command)
		for command in ("git status", 'git -C "%s" log' % self.extra.as_posix()):
			self.assertFalse(self.reason(command), command)
		with mock.patch.dict(self.m.PROJECTS.rows["extra"], git="commit"), mock.patch.dict(self.m.CONFIG, git=None):
			self.assertTrue(self.reason('git -C "%s" commit' % self.extra.as_posix()))

	def test_wrong_value_is_named(self):
		"""The guard and the registry report a wrong value and go on; without a value the policy is read-only."""
		from smk.project import settings
		from smk.project.registry import Registry
		self.command.handler	# loads the command's module
		module = sys.modules["smk.session.git_commit"]
		with mock.patch.object(sys, "stderr", io.StringIO()) as err, mock.patch.object(settings, "_WARNED", set()):
			with mock.patch.dict(self.m.CONFIG, git="yes", git_guard=False):
				self.assertFalse(self.reason("git commit"))
			other = str(self.home.parent / "bad-value")
			Registry(str(self.home), self.m.STATE, {"projects": {"bad": {"folder": other, "git": "write"}}})
		self.assertIn('session-master: git: expected', err.getvalue())
		self.assertIn('session-master: projects.bad.git: expected', err.getvalue())
		self.assertEqual(module.policy("plain"), "read-only")

	def test_master_runs_the_command(self):
		"""The master's own call passes the hook."""
		self.assertFalse(self.reason("python3 -I session-master-kit/master.py git-commit --task 1 -- a"))

	def test_agents(self):
		"""Plain and hidden forms of the command are blocked for agents, also without a guarded home; reading about it is not."""
		forms = ("python3 -I session-master-kit/master.py git-commit --task 1 -- a",
		         "sh -c 'python3 session-master-kit/master.py git-commit --task 1 -- a'",
		         "env -u SMK_AGENT_JOB python3 session-master-kit/master.py git-commit --task 1 -- a",
		         "python3 session-master-kit/master.py \"git-\"commit --task 1 -- a",
		         "C=git-commit; python3 session-master-kit/master.py $C --task 1 -- a")
		for guard in ("commit", None):
			with mock.patch.dict(self.m.CONFIG, git=guard):
				for command in forms:
					self.assertEqual(self.reason(command, agent_id="a1"), "BLOCKED (agent): only the master can commit and push. Ask it with master.py post.", command)
				self.assertFalse(self.reason("grep git-commit session-master-kit/master.py", agent_id="a1"))

	def test_agents_and_the_module(self):
		"""An agent's command that names the module is blocked; searching for it and the master are not."""
		forms = ('python3 -c "from smk.session import git_commit; git_commit.run(1, None, None, [1])"',
		         "python3 -c \"import runpy; runpy.run_path('session-master-kit/smk/session/git_commit.py')['run']\"",
		         'python3 -c "import smk.session.git_""commit"')
		for command in forms:
			self.assertEqual(self.reason(command, agent_id="a1"), "BLOCKED (agent): only the master can commit and push. Ask it with master.py post.", command)
			self.assertFalse(self.reason(command), command)
		self.assertFalse(self.reason("grep git_commit session-master-kit/smk/session/git_commit.py", agent_id="a1"))

	def test_agents_start_the_command_indirectly(self):
		"""The command as a text that a here-string, Python, a variable of git or rg --pre starts is blocked for agents."""
		inner = 'python3 session-master-kit/master.py \\"git-\\"commit --task 1 -- a'
		plain = "python3 session-master-kit/master.py git-commit --task 1 -- a"
		forms = ("bash <<< '%s'" % plain,
		         'bash <<< "%s"' % inner,
		         "python3 -c 'import os; os.system(\"%s\")'" % plain,
		         "python3 -c 'import subprocess; subprocess.run([\"bash\", \"-c\", \"%s\"])'" % plain,
		         "GIT_EXTERNAL_DIFF='%s' git diff" % plain,
		         "rg --pre 'session-master-kit/master.py git-commit' x .",
		         "rg --pre='session-master-kit/master.py git-commit' x .")
		for command in forms:
			self.assertEqual(self.reason(command, agent_id="a1"), "BLOCKED (agent): only the master can commit and push. Ask it with master.py post.", command)

	def test_agents_and_the_git_setting(self):
		"""An agent's command that names the panel's write or its module is blocked; searching for them and the master are not."""
		forms = ("curl -X POST http://127.0.0.1:8765/api/v2/git-setting -d @body.json",
		         "curl http://127.0.0.1:8765/api/v2/git-\"\"setting",
		         'python3 -c "from smk.dashboard import projects_panel; projects_panel.with_git(1, 2, 3)"')
		for command in forms:
			self.assertEqual(self.reason(command, agent_id="a1"), "BLOCKED (agent): only the user can change the git setting, in the dashboard. Ask for it with master.py post.", command)
			self.assertFalse(self.reason(command), command)
		self.assertFalse(self.reason("grep -r git-setting session-master-kit", agent_id="a1"))

	def test_agent_instructions(self):
		"""An agent is not told that it may commit."""
		registry = self.m.PROJECTS
		for value, shown in (("commit", "read-only"), ("deny", "deny"), ("read-only", "read-only"), ("x", "read-only")):
			with mock.patch.dict(registry.rows["extra"], git=value):
				self.assertIn("Git policy: %s.\n" % shown, registry.instructions("extra"))

	def test_help_and_usage(self):
		"""The command is listed with its arguments."""
		self.assertIn("git-commit --task N", self.command.usage)
		printed = io.StringIO()
		with contextlib.redirect_stdout(printed):
			self.m.help_command("git-commit")
		self.assertIn("--with-earlier", printed.getvalue())


def _writes_possible():
	"""Why the tests on real repositories cannot run here, else None."""
	if STARTED_AS_AGENT:
		return "agent run: agents run no git writes"
	if not shutil.which("git"):
		return "no git on PATH"
	try:
		done = subprocess.run(["git", "init", "-q", tkit.temp_dir("git-probe-")], capture_output=True, timeout=300)
	except (OSError, subprocess.TimeoutExpired) as error:
		return "git init failed: %s" % error
	return None if done.returncode == 0 else "git writes are blocked: " + done.stderr.decode("utf-8", "replace").strip()


class RealGit(Base):
	"""The same on a repository with a local bare remote, both in temp folders."""

	@classmethod
	def setUpClass(cls):
		"""No GIT_ variable of the caller reaches any git of these tests, and no temporary folder belongs to another repository."""
		clean = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, clear=True)
		clean.start()
		cls.addClassCleanup(clean.stop)
		folder = Path(tempfile.gettempdir()).resolve()
		for above in (folder, *folder.parents):
			if (above / ".git").exists():
				raise RuntimeError("these tests write with git and the temporary folder %s lies inside the repository %s: set TMPDIR to another folder"
				                   % (folder, above))
		super().setUpClass()

	def setUp(self):
		"""A repository with one pushed commit in the added project's folder."""
		if why := _writes_possible():
			self.skipTest(why)
		super().setUp()
		shutil.rmtree(self.extra)
		self.extra.mkdir()
		self.remote = Path(tkit.temp_dir("git-remote-"))
		self.stack.enter_context(mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
		                                         GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t"))
		self.git("init", "-q", "--bare", "-b", "main", cwd=self.remote)
		self.git("init", "-q", "-b", "main")
		self.write(".gitignore", "*.log\n")
		self.write("old.txt", "old\n")
		self.write("gone.txt", "gone\n")
		self.git("add", ".")
		self.git("commit", "-qm", "first")
		self.git("remote", "add", "origin", str(self.remote))
		self.git("push", "-q", "-u", "origin", "main")

	def git(self, *args, cwd=None):
		"""Run git in the repository."""
		return subprocess.run(["git", *args], cwd=cwd or self.extra, check=True, capture_output=True, text=True, timeout=300).stdout

	def write(self, name, text):
		"""Write a file of the repository."""
		path = self.extra / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")

	def run_command(self, *paths):
		"""Commit PATHS for task 2."""
		return self.commit("--task", "2", "--project", "extra", "--", *paths)

	def hook(self, name, body):
		"""Install a hook of the repository."""
		hook = self.extra / ".git" / "hooks" / name
		hook.write_text("#!/bin/sh\n" + body, encoding="utf-8")
		hook.chmod(0o755)

	def remote_head(self):
		"""The subject of the last commit on the remote."""
		return self.git("log", "-1", "--format=%s", "main", cwd=self.remote).strip()

	def test_hook_that_changes_a_file(self):
		"""A pre-commit hook that rewrites the file and stages it: nothing is pushed, the commit is undone, the index is as before."""
		self.hook("pre-commit", "echo rewritten > new.txt\ngit add new.txt\n")
		self.write("new.txt", "x\n")
		error = self.run_command("new.txt")[0]
		self.assertIn("NOTHING PUSHED", error)
		self.assertIn("undone", error)
		self.assertEqual(self.remote_head(), "first")
		self.assertEqual(self.git("log", "-1", "--format=%s"), "first\n")
		self.assertEqual(self.git("status", "--porcelain"), "?? new.txt\n")

	def test_hooks_see_no_variables_of_the_command(self):
		"""A hook sees neither literal pathspecs nor other variables that the command or the caller set."""
		self.hook("pre-commit", 'test -z "$GIT_LITERAL_PATHSPECS$GIT_TERMINAL_PROMPT" && git diff --cached --name-only -- "*.py" | grep -q . && exit 1\nexit 0\n')
		self.write("a.py", "x\n")
		with mock.patch.dict(os.environ, GIT_LITERAL_PATHSPECS="1"):
			self.assertIn("the commit failed", self.run_command("a.py")[0])

	def test_push_of_an_earlier_commit(self):
		"""After a refused push the same command with --with-earlier pushes."""
		self.hook("pre-push", "exit 1\n")
		self.write("new.txt", "x\n")
		self.assertIn("PUSH FAILED", self.run_command("new.txt")[0])
		(self.extra / ".git" / "hooks" / "pre-push").unlink()
		error, printed = self.commit("--task", "2", "--project", "extra", "--with-earlier", "--", "new.txt")
		self.assertIsNone(error)
		self.assertIn("pushed 1 earlier commit(s)", printed)
		self.assertEqual(self.remote_head(), "T2: other work")

	def test_partly_staged(self):
		"""The version staged by hand stays in the index."""
		self.write("old.txt", "v1\n")
		self.git("add", "old.txt")
		self.write("old.txt", "v2\n")
		self.assertIn("staged by hand and changed again", self.run_command("old.txt")[0])
		self.assertEqual(self.git("show", ":old.txt"), "v1\n")

	def test_detached_head_merge_and_upstream(self):
		"""Each of the three states is refused."""
		self.write("new.txt", "x\n")
		(self.extra / ".git" / "MERGE_HEAD").write_text(self.git("rev-parse", "HEAD"), encoding="utf-8")
		self.assertIn("in the middle of: merge", self.run_command("new.txt")[0])
		(self.extra / ".git" / "MERGE_HEAD").unlink()
		self.git("branch", "--unset-upstream")
		self.assertIn("has no upstream", self.run_command("new.txt")[0])
		self.git("checkout", "-q", "--detach")
		self.assertIn("is on no branch", self.run_command("new.txt")[0])

	def test_ssh_command_of_the_repository(self):
		"""The push runs the command of core.sshCommand."""
		marker = Path(tkit.temp_dir("git-ssh-")) / "used"
		self.git("config", "core.sshCommand", "touch '%s'; false" % marker)
		self.git("remote", "set-url", "origin", "ssh://nobody@localhost.invalid/repo")
		self.write("new.txt", "x\n")
		with mock.patch.dict(os.environ):
			for name in ("GIT_SSH", "GIT_SSH_COMMAND"):
				os.environ.pop(name, None)
			self.assertIn("PUSH FAILED", self.run_command("new.txt")[0])
		self.assertTrue(marker.exists())

	def test_tracked_file_in_an_ignored_folder(self):
		"""A change of it is committed."""
		self.write("kept/a.txt", "one\n")
		self.git("add", "kept/a.txt")
		self.write(".gitignore", "*.log\nkept/\n")
		self.git("add", ".gitignore")
		self.git("commit", "-qm", "kept")
		self.git("push", "-q")
		self.write("kept/a.txt", "two\n")
		self.assertIsNone(self.run_command("kept/a.txt")[0])
		self.assertEqual(self.pushed(), ["M\tkept/a.txt"])

	def pushed(self):
		"""Files of the last commit on the remote."""
		return sorted(self.git("show", "--name-status", "--format=%s", "main", cwd=self.remote).split("\n")[2:-1])

	def test_light_history(self):
		"""light.history=true in a clone without file contents: exactly the named changes are committed, nothing is downloaded."""
		self.git("config", "uploadpack.allowFilter", "true", cwd=self.remote)
		self.extra = Path(tkit.temp_dir("light-")).resolve()	# leave the project's own repository in place
		self.stack.enter_context(mock.patch.dict(os.environ, LIGHT_ROOT=str(self.extra)))
		self.stack.enter_context(mock.patch.dict(self.m.PROJECTS.rows["extra"], repos=[{"path": "$LIGHT_ROOT", "git": "commit"}]))
		args = ("--task", "2", "--project", "extra", "--repo", self.extra.name, "--")
		self.git("clone", "-q", "--filter=blob:none", "--no-checkout", self.remote.as_uri(), str(self.extra), cwd=self.remote)
		self.git("reset", "-q", "--no-refresh")
		self.git("config", "light.history", "true")
		self.write(".gitignore", "*.log\n")	# there, unchanged, and its content not in the repository
		self.git("config", "core.autocrlf", "input")
		self.write("old.txt", "changed\r\n")
		self.assertIn("would change the line ends of old.txt; its last version is not in this repository", self.commit(*args, "old.txt")[0])
		self.write("old.txt", "changed\n")
		self.write("new.txt", "new\n")
		self.hook("post-commit", "cp new.txt late.txt; git add late.txt; git rm -q --cached new.txt\n")
		self.hook("pre-push", 'case "$GIT_CONFIG_PARAMETERS" in *pack.window*) ;; *) exit 1 ;; esac\n')	# --no-thin is not enough for https
		missing = lambda: sorted(r for r in self.git("rev-list", "--objects", "--all", "--missing=print").split() if r.startswith("?"))
		self.assertEqual(len(absent := missing()), 3)
		self.assertIsNone(self.commit(*args, "gone.txt", "old.txt", "new.txt")[0])
		self.assertEqual((missing(), self.pushed()), (absent, ["A\tnew.txt", "D\tgone.txt", "M\told.txt"]))
		self.assertEqual(self.git("status", "--porcelain") + self.git("ls-files", "-v"), "R  new.txt -> late.txt\n?? new.txt\nH .gitignore\nH late.txt\nH old.txt\n")

	def test_commit_reaches_the_remote(self):
		"""New, changed, deleted and dot files with strange names; other changes stay."""
		(self.extra / "gone.txt").unlink()
		self.write("old.txt", "changed\n")
		self.write("d/[x] .dot", "new\n")
		self.write("d/.cfg", "new\n")
		self.write("left.txt", "left\n")
		error, _ = self.run_command("gone.txt", "old.txt", "d")
		self.assertIsNone(error)
		self.assertEqual(self.pushed(), ["A\td/.cfg", "A\td/[x] .dot", "D\tgone.txt", "M\told.txt"])
		self.assertEqual(self.git("status", "--porcelain"), "?? left.txt\n")

	def test_staged_deletion(self):
		"""A deletion staged by hand is committed when named."""
		self.git("rm", "-q", "gone.txt")
		self.assertIsNone(self.run_command("gone.txt")[0])
		self.assertEqual(self.pushed(), ["D\tgone.txt"])

	def test_ignored(self):
		"""An ignored file is not forced."""
		self.write("a.log", "x\n")
		self.assertIn("ignored by git", self.run_command("a.log")[0])

	def test_failed_commit_unstages(self):
		"""A hook that refuses the commit leaves the index as before."""
		hook = self.extra / ".git" / "hooks" / "pre-commit"
		hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
		hook.chmod(0o755)
		self.write("new.txt", "x\n")
		self.assertIn("the commit failed", self.run_command("new.txt")[0])
		self.assertEqual(self.git("status", "--porcelain"), "?? new.txt\n")

	def test_refused_push(self):
		"""A remote that went on: the commit stays here, the remote is not forced."""
		other = Path(tkit.temp_dir("git-other-"))
		self.git("clone", "-q", str(self.remote), str(other), cwd=other)
		(other / "theirs.txt").write_text("t\n", encoding="utf-8")
		self.git("add", ".", cwd=other)
		self.git("commit", "-qm", "theirs", cwd=other)
		self.git("push", "-q", cwd=other)
		self.write("new.txt", "x\n")
		self.assertIn("PUSH FAILED", self.run_command("new.txt")[0])
		self.assertEqual(self.git("log", "-1", "--format=%s"), "T2: other work\n")
		self.assertEqual(self.git("log", "-1", "--format=%s", "main", cwd=self.remote), "theirs\n")


class RealGitSetUp(unittest.TestCase):
	"""What protects other repositories from the tests with real git; this needs no git."""

	def test_variables_and_temporary_folder(self):
		"""The GIT_ variables are gone during the class and back after it; a temporary folder inside a repository stops it."""
		probe = type("Probe", (RealGit,), {})
		with mock.patch.dict(os.environ, GIT_DIR="/elsewhere", GIT_INDEX_FILE="/elsewhere/index"):
			try:
				probe.setUpClass()
				self.assertEqual([k for k in os.environ if k.startswith("GIT_")], [])
			finally:
				probe.doClassCleanups()
			self.assertEqual(os.environ["GIT_DIR"], "/elsewhere")
		folder = Path(tkit.temp_dir("inside-")).resolve()
		(folder / ".git").mkdir()
		(folder / "tmp").mkdir()
		with mock.patch.object(tempfile, "gettempdir", return_value=str(folder / "tmp")):
			try:
				with self.assertRaisesRegex(RuntimeError, "lies inside the repository"):
					probe.setUpClass()
			finally:
				probe.doClassCleanups()


if __name__ == "__main__":
	unittest.main()
