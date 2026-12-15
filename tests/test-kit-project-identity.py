#!/usr/bin/env python3
"""Two projects with the same folder name on one machine: each one has its own state folder, its own temp folders and its own processes.
State folder: owner file, moved project, damaged owner file, parallel claims, shared configured folder, git worktree. Processes: jobs, busy
rules, sessions, keep-awake and the index watcher of the other project are left alone.
Usage: python3 test-kit-project-identity.py [KIT_PROJECT_ROOT] (any OS, Python 3.8+, stdlib only)"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SRC = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitident-"))
HOME, ROOT = os.path.join(T, "home"), os.path.join(T, "home", ".cache", "claude-master")
A, B = os.path.join(T, "work", "app"), os.path.join(T, "clients", "app")
WIN = os.name == "nt"
DROP = ("SESSION_MASTER", "MASTER_", "CLAUDE", "GEMINI", "CODEX", "AFTER_DEMO", "SMK_")
KIDS = []


def load(name, path):
	"""Load the module file PATH as NAME."""
	spec = importlib.util.spec_from_file_location(name, path)
	mod = importlib.util.module_from_spec(spec)
	sys.modules[name] = mod
	spec.loader.exec_module(mod)
	return mod


def put(path, data):
	"""Write DATA (text, or JSON for another type) to PATH."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(data if isinstance(data, str) else json.dumps(data))


def get(path):
	"""Return the JSON of PATH, or None."""
	try:
		with open(path, encoding="utf-8") as f:
			return json.load(f)
	except (OSError, ValueError):
		return None


def kit(project):
	"""Copy the kit into PROJECT and return PROJECT."""
	shutil.copytree(os.path.join(SRC, "session-master-kit"), os.path.join(project, "session-master-kit"),
	                ignore=shutil.ignore_patterns(".state", "__pycache__", ".DS_Store"))
	return project


def env(**extra):
	"""Return the environment of a kit command: fake home folder, no kit variables of the caller, this process as the session."""
	e = {k: v for k, v in os.environ.items() if not k.startswith(DROP)}
	e.update(HOME=HOME, USERPROFILE=HOME, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", SESSION_MASTER_PID=str(os.getpid()),
	         PYTHONIOENCODING="utf-8")
	e.update(extra)
	return e


def run(project, *args, **extra):
	"""Run master.py of PROJECT with ARGS; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(project, "session-master-kit", "master.py")] + list(args), cwd=project, env=env(**extra),
	                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def child(cwd, *words):
	"""Start a sleeping process in CWD whose command line ends with WORDS; return it when its row is in the process table."""
	p = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(90)"] + list(words), cwd=cwd, stdin=subprocess.DEVNULL,
	                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	KIDS.append(p)
	end = time.time() + 15
	while time.time() < end:
		if WIN:
			M.PC._WIN_CACHE[0] = 0
		if any(w in (M.PC.command_line_of(p.pid) or "") for w in words):
			break
		time.sleep(0.05)
	return p


def start_of(pid):
	"""Start time of PID in the process table, read now."""
	if WIN:
		M.PC._WIN_CACHE[0] = 0
	return M.proc_start_time(pid)


def setUpModule():
	"""Two projects of the same name, and the kit of the first one loaded into this process."""
	global M, P, SAVED
	for p in (A, B):
		kit(p)
	SAVED = dict(os.environ)
	os.environ.clear()
	os.environ.update(env(SESSION_MASTER_DIR=os.path.join(T, "state-a")))
	M = load("identity_master", os.path.join(A, "session-master-kit", "master.py"))
	P = M.P
	del os.environ["SESSION_MASTER_DIR"]


def tearDownModule():
	"""End the helper processes and remove the folder of this test."""
	for p in KIDS:
		if p.poll() is None:
			p.kill()
		p.wait()
	os.environ.clear()
	os.environ.update(SAVED)
	shutil.rmtree(T, ignore_errors=True)


def state_folders():
	"""Sorted names in the default root without the folder all projects share."""
	return sorted(n for n in (os.listdir(ROOT) if os.path.isdir(ROOT) else []) if n != P.MACHINE_FOLDER)


class Identifier(unittest.TestCase):
	"""project_id(), temp_folder(), names_path()."""

	def test_project_id(self):
		"""Stable, different for the same name under another parent, safe characters only, short."""
		self.assertEqual(P.project_id(A), P.project_id(os.path.join(A, "..", "app") + os.sep))
		self.assertNotEqual(P.project_id(A), P.project_id(B))
		self.assertRegex(P.project_id(A), r"^app-[0-9a-f]{8}$")
		self.assertRegex(P.project_id(os.path.join(T, "My project (1) " + "x" * 80)), r"(?i)^my-project-1-x+-[0-9a-f]{8}$")
		self.assertLessEqual(len(P.project_id(os.path.join(T, "n" * 100))), 33)
		self.assertRegex(P.project_id(os.sep), r"^[A-Za-z]+-?[0-9a-f]{8}$")

	def test_temp_folder(self):
		"""The name carries the project and the purpose."""
		d = P.temp_folder(A, "check")
		try:
			self.assertRegex(os.path.basename(d), "^smk-%s-check-" % P.project_id(A))
		finally:
			os.rmdir(d)

	def test_names_path(self):
		"""Whole folder names only, either separator."""
		for text, want in (("x --dir=%s" % A, True), ('"%s" run' % A, True), ("%s/tools/x.py" % A, True), ("%s\\tools\\x.py" % A, True), (A + "-2/x.py", False),
		                   (A + "2", False), (B, False), ("", False), ("python x.py", False)):
			self.assertEqual(M.PC.names_path(text, A), want, text)
		self.assertFalse(M.PC.names_path("ls / x", "/"))
		self.assertFalse(P.cmd_mentions_repo("claude --add-dir=" + A + "-old", A))
		self.assertTrue(P.cmd_mentions_repo("claude --add-dir=" + A, A))


class StateFolder(unittest.TestCase):
	"""The owner file decides which project uses ~/.cache/claude-master/<name>."""

	def setUp(self):
		"""No state folder exists."""
		shutil.rmtree(ROOT, ignore_errors=True)
		self.base, self.own_b = os.path.join(ROOT, "app"), os.path.join(ROOT, P.project_id(B))

	def test_two_projects_of_one_name(self):
		"""The first project keeps its folder with all its data; the second gets its own lock, inbox and process list."""
		put(os.path.join(self.base, "note.txt"), "kept")
		self.assertEqual(P.state_dir(A), self.base)
		self.assertEqual(P.state_dir(B), self.base)
		self.assertFalse(os.path.exists(os.path.join(self.base, P.OWNER_FILE)), "reading wrote the owner file")
		rc, out, err = run(A, "claim", "first")
		self.assertEqual(rc, 0, out + err)
		self.assertTrue(os.path.samefile(get(os.path.join(self.base, P.OWNER_FILE))["path"], A))
		rc, out, err = run(B, "claim", "second")
		self.assertEqual(rc, 0, out + err)
		self.assertEqual([get(os.path.join(d, "master.json"))["name"] for d in (self.base, self.own_b)], ["first", "second"])
		self.assertEqual(run(B, "post", "--from", "helper", "only for the second")[0], 0)
		self.assertEqual(run(B, "agent-add", "--from", "second", "job-b", "work", "--status", "docs/agent-status/job-b.md")[0], 0)
		self.assertIn("only for the second", run(B, "inbox")[1])
		self.assertNotIn("only for the second", run(A, "inbox")[1])
		self.assertIn("job-b", run(B, "procs")[1])
		self.assertNotIn("job-b", run(A, "procs")[1])
		self.assertIn("first", run(A, "who")[1])
		with open(os.path.join(self.base, "note.txt")) as f:
			self.assertEqual(f.read(), "kept")
		self.assertEqual(state_folders(), sorted(["app", P.project_id(B)]))
		shutil.rmtree(self.base)	# the answer for the second project stays when the first folder is gone
		self.assertEqual(P.state_dir(B), self.own_b)

	def test_moved_project(self):
		"""The folder of a project that was moved is taken over by it, unless a master session runs in that folder."""
		put(os.path.join(self.base, P.OWNER_FILE), {"path": os.path.join(T, "gone", "app")})
		self.assertEqual(P.state_dir(B), self.base)
		put(os.path.join(self.base, "master.json"), {"pid": os.getpid()})
		self.assertEqual(P.state_dir(B), self.own_b)
		put(os.path.join(self.base, "master.json"), {"pid": None})
		self.assertEqual(P.claim_state_dir(B), (self.base, None))
		self.assertEqual(P.state_dir(A), os.path.join(ROOT, P.project_id(A)))

	def test_damaged_owner_file(self):
		"""Any damaged owner file counts as no owner and is replaced by the next claim."""
		path = os.path.join(self.base, P.OWNER_FILE)
		for text in ("", "{", "[]", "null", '{"path": 5}', '{"path": ""}', "[" * 100000, "\x00\xff"):
			put(path, text)
			self.assertIsNone(P.state_owner(self.base), text[:10])
			self.assertEqual(P.state_dir(A), self.base)
		self.assertEqual(P.claim_state_dir(A), (self.base, None))
		self.assertTrue(os.path.samefile(get(path)["path"], A))

	def test_parallel_claims(self):
		"""Projects that claim one unowned folder at the same moment: one gets it, the others get their own."""
		code = ("import sys,importlib.util as u;s=u.spec_from_file_location('p',sys.argv[1]);p=u.module_from_spec(s);s.loader.exec_module(p);"
		        "sys.stdin.read();print(p.claim_state_dir(sys.argv[2])[0])")
		prov = os.path.join(A, "session-master-kit", "providers", "__init__.py")
		homes = [A, B] + [os.path.join(T, "more%d" % i, "app") for i in range(3)]
		for h in homes:
			os.makedirs(h, exist_ok=True)
		procs = [subprocess.Popen([sys.executable, "-I", "-c", code, prov, h], env=env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE) for h in homes]
		for p in procs:
			p.stdin.close()
		got = []
		for p in procs:
			got.append(p.stdout.read().decode().strip())
			p.stdout.close()
			p.wait()
		self.assertEqual(len(set(got)), len(homes), got)
		self.assertEqual(got.count(self.base), 1, got)
		for h, folder in zip(homes, got):
			self.assertTrue(os.path.samefile(get(os.path.join(folder, P.OWNER_FILE))["path"], h))
			self.assertEqual(P.state_dir(h), folder)

	def test_running_master_of_the_other_project(self):
		"""An unowned folder whose master session works in the other project is given to that project."""
		other = child(B, "agent")
		put(os.path.join(self.base, "master.json"), {"pid": other.pid})
		folder, _ = P.claim_state_dir(A)
		if M.PC.cwd_known():
			self.assertEqual(folder, os.path.join(ROOT, P.project_id(A)))
			self.assertEqual(P.state_dir(B), self.base)
		else:
			self.assertEqual(folder, self.base)

	def test_claim_changes_to_the_own_folder(self):
		"""`claim` that finds the folder taken after its start runs again with the folder of its project."""
		with mock.patch.object(M, "STATE", self.base), mock.patch.object(M, "PROJECT", A), mock.patch.object(M.subprocess, "call", return_value=7) as call:
			put(os.path.join(self.base, P.OWNER_FILE), {"path": B})
			with self.assertRaises(SystemExit) as end:
				M._claim_state()
			self.assertEqual(end.exception.code, 7)
			self.assertIn(os.path.join(A, "session-master-kit", "master.py"), call.call_args[0][0])

	def test_shared_configured_folder(self):
		"""A state folder set by the configuration stays, and `claim` and `install` name both projects in one warning."""
		shared = os.path.join(T, "shared")
		conf = [os.path.join(p, "session-master-kit", "session-master-config.json") for p in (A, B)]
		self.assertFalse(any(map(os.path.exists, conf)))
		try:
			for c in conf:
				put(c, {"state_dir": shared})
			self.assertNotIn("belongs to the project", run(A, "claim", "first")[2])
			err = run(B, "claim", "second")[2]
			self.assertEqual(err.count("belongs to the project"), 1, err)
			for part in (shared, A, B):
				self.assertIn(part, err)
			err = run(A, "install", B)[2]
			self.assertEqual(err.count("belongs to the project"), 1, err)
			self.assertFalse(state_folders(), "a configured state_dir leaves the default root empty")
		finally:
			for c in conf:
				os.remove(c)

	def test_configured_folder_with_a_linked_kit(self):
		"""A kit started from a folder with another name uses the project's configuration: nothing appears below the default root."""
		proj, tool = os.path.join(T, "linked", "proj"), os.path.join(T, "linked", "kit-copy")
		put(os.path.join(proj, "session-master-kit", "session-master-config.json"), {"state_dir": os.path.join(T, "linked", "state")})
		shutil.copytree(os.path.join(A, "session-master-kit"), tool, ignore=shutil.ignore_patterns("session-master-config.json", ".state"))
		r = subprocess.run([sys.executable, "-I", os.path.join(tool, "master.py"), "claim", "linked"], cwd=proj, env=env(SESSION_MASTER_PROJECT_DIR=proj),
		                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
		self.assertEqual(r.returncode, 0, r.stdout[-500:])
		self.assertEqual(get(os.path.join(T, "linked", "state", "master.json"))["name"], "linked")
		self.assertEqual(state_folders(), [])

	def test_install_claims(self):
		"""`install` records the target as the owner; --dry-run writes nothing; the second project of the name gets its own folder."""
		one, two = os.path.join(T, "inst1", "site"), os.path.join(T, "inst2", "site")
		for p in (one, two):
			os.makedirs(p)
		self.assertEqual(run(A, "install", one, "--dry-run")[0], 0)
		self.assertFalse(os.path.exists(os.path.join(ROOT, "site")))
		for p in (one, two):
			rc, out, err = run(A, "install", p)
			self.assertEqual(rc, 0, out + err)
		self.assertTrue(os.path.samefile(P.state_owner(os.path.join(ROOT, "site")), one))
		self.assertTrue(os.path.samefile(P.state_owner(os.path.join(ROOT, P.project_id(two))), two))

	def test_state_root_variable(self):
		"""SESSION_MASTER_STATE_ROOT replaces the root only."""
		with mock.patch.dict(os.environ, {"SESSION_MASTER_STATE_ROOT": os.path.join(T, "other-root")}):
			self.assertEqual(P.state_dir(A), os.path.join(T, "other-root", "app"))

	def test_project_named_machine(self):
		"""The folder that all masters share is never the state folder of a project."""
		self.assertEqual(os.path.basename(P.state_dir(os.path.join(T, "machine"))), P.project_id(os.path.join(T, "machine")))

	def test_worktree_warning(self):
		"""`claim` in a git worktree names the main checkout; a submodule and a plain folder give no warning."""
		tree = kit(os.path.join(T, "trees", "feature"))
		put(os.path.join(tree, ".git"), "gitdir: %s\n" % os.path.join(A, ".git", "worktrees", "feature"))
		self.assertTrue(M.PC.path_key(P.main_checkout(tree)) == M.PC.path_key(A))
		rc, out, err = run(tree, "claim", "tree")
		self.assertEqual((rc, err.count("is a git worktree")), (0, 1), err)
		self.assertIn("has its own master lock and inbox", err)
		put(os.path.join(tree, ".git"), "gitdir: ../.git/modules/feature\n")
		self.assertIsNone(P.main_checkout(tree))
		self.assertIsNone(P.main_checkout(A))


@unittest.skipIf(WIN, "Windows does not tell the working folder of a process: every match counts there")
class OtherProcesses(unittest.TestCase):
	"""Processes of the second project with the same job name, pattern or kind."""

	def test_live_signs(self):
		"""A job of the same name in the other project is no sign of life of this project's agent."""
		e = {"agent": "job-x", "status": "docs/agent-status/job-x.md"}
		child(B, "tools/job-x/run.py")
		self.assertEqual(M.agent_live_signs(e, 60), [])
		child(A, "tools/job-x/run.py")
		self.assertEqual(len(M.agent_live_signs(e, 60)), 1)

	def test_live_sign_from_the_work_folder(self):
		"""A process in the work folder of the agent counts."""
		work = os.path.join(T, "agents-elsewhere", "job-y")
		os.makedirs(work)
		child(work, "tools/job-y/run.py")
		self.assertEqual(M.agent_live_signs({"agent": "job-y"}, 60), [])
		self.assertTrue(any("running command" in s for s in M.agent_live_signs({"agent": "job-y", "work_dir": work}, 60)))

	def test_busy_rules(self):
		"""A rule counts this project's processes, with "scope": "machine" those of every project; an unreadable working folder counts."""
		other = child(B, "demo-window-z")
		rule = {"regex": "demo-window-z"}
		with mock.patch.object(M, "BUSY_RULES", [rule]):
			self.assertEqual(M.busy_matches(), [])
			with mock.patch.object(M.PC, "process_cwds", return_value=[]):
				self.assertEqual([p for p, _ in M.busy_matches()], [other.pid])
			own = child(A, "demo-window-z")
			self.assertEqual([p for p, _ in M.busy_matches()], [own.pid])
		with mock.patch.object(M, "BUSY_RULES", [dict(rule, scope="machine")]):
			self.assertEqual({p for p, _ in M.busy_matches()}, {own.pid, other.pid})

	def test_own_folders(self):
		"""Working copies and extra folders belong to the project; a damaged registry does not matter."""
		with mock.patch.object(M._submod("copies"), "read_registry", return_value={"j": {"path": "/copies/j"}, "bad": 5}):
			self.assertIn("/copies/j", M.own_folders())
		with mock.patch.object(M._submod("copies"), "read_registry", side_effect=OSError):
			self.assertEqual(M.own_folders(["/x"])[-1], "/x")

	def test_sessions(self):
		"""A session in a nested project with its own kit is not a session of this project."""
		nested = kit(os.path.join(A, "trees", "nested"))
		rows = [{"pid": 1, "ppid": 0, "cmd": "claude", "start": "x", "age": 5}, {"pid": 2, "ppid": 0, "cmd": "claude", "start": "x", "age": 9},
		        {"pid": 3, "ppid": 0, "cmd": "claude", "start": "x", "age": 1}]
		cwds = {1: os.path.join(nested, "src"), 2: os.path.join(A, "docs"), 3: B}
		with mock.patch.object(M, "proc_rows", return_value=rows), mock.patch.object(M, "proc_cwd", cwds.get), \
		     mock.patch.object(M, "is_agent_session_cmd", return_value=True):
			self.assertEqual(M.repo_sessions(), [(9, 2)])
		self.assertIsNone(M.kit_project(os.path.join(T, "home")))


class RecordedProcesses(unittest.TestCase):
	"""A recorded process id that the system gave to another process."""

	def test_index_watcher(self):
		"""The watcher of the other project is not this project's watcher; `stop` leaves it running."""
		with mock.patch.dict(os.environ, {"SESSION_MASTER_DIR": os.path.join(T, "state-watch"), "SESSION_MASTER_PROJECT_DIR": A}):
			watch = load("identity_watch", os.path.join(A, "session-master-kit", "index-watch.py"))
		other = child(T, os.path.join(B, "session-master-kit", "index-watch.py"), "run")
		own = child(T, os.path.join(A, "session-master-kit", "index-watch.py"), "run")
		self.assertEqual([watch.alive(p.pid) for p in (other, own)], [False, True])
		put(watch.STATE, {"pid": other.pid})
		with contextlib.redirect_stdout(io.StringIO()) as out:
			watch.cmd_stop(type("A", (), {"restart": False}))
		self.assertIn("not running", out.getvalue())
		self.assertIsNone(other.poll())

	def test_caffeine(self):
		"""`caffeine stop` ends the recorded process only; an old record without a start time is compared by its command line."""
		tool = mock.patch.object(M, "keepawake_argv", return_value=["unused"])	# a system without a keep-awake tool does nothing
		tool.start()
		self.addCleanup(tool.stop)
		other = child(B, M.KEEPAWAKE_MARKER)
		start = start_of(other.pid)
		self.assertTrue(start)
		put(M.CAFFEINE, {"pid": other.pid, "lstart": "Mon Jan  1 00:00:00 2001" if not start.isdigit() else "1", "until": time.time() + 9999})
		M.caffeine(0, quiet=True)
		time.sleep(0.3)
		self.assertIsNone(other.poll(), "the process of another project was ended")
		self.assertTrue(M.keepawake_alive(other.pid, start))
		for rec in ({"pid": other.pid, "lstart": start}, {"pid": child(A, M.KEEPAWAKE_MARKER).pid}):
			put(M.CAFFEINE, dict(rec, until=time.time() + 9999))
			M.caffeine(0, quiet=True)
			proc = next(p for p in KIDS if p.pid == rec["pid"])
			proc.wait(timeout=15)

	def test_caffeine_record(self):
		"""A start records the start time, and a Python child names the project on its command line."""
		argv = [sys.executable, "-c", "import time;time.sleep(60)  # " + M.KEEPAWAKE_MARKER]
		with mock.patch.object(M, "keepawake_argv", return_value=argv):
			M.caffeine(5, quiet=True)
		rec = get(M.CAFFEINE)
		try:
			time.sleep(0.5)
			self.assertTrue(M.PC.names_path(M.PC.command_line_of(rec["pid"]), A))
			if not WIN:	# the process table of Windows may be one second old
				self.assertTrue(M.same_start(rec["lstart"], start_of(rec["pid"])))
		finally:
			M.PC.stop_process(rec["pid"])

	def test_stale_keep_awake_records(self):
		"""The maintenance removes the record of a reused process id and keeps the record of the running process."""
		F = M._submod("maintenance_files")
		proc = child(A, M.KEEPAWAKE_MARKER)
		start = start_of(proc.pid)
		for lstart, kept in ((start, True), ("Mon Jan  1 00:00:00 2001" if not start.isdigit() else "1", False)):
			put(M.CAFFEINE, {"pid": proc.pid, "lstart": lstart, "until": 1})
			F._stale_records(False, time.time())
			self.assertEqual(os.path.exists(M.CAFFEINE), kept, lstart)

	def test_plugin(self):
		"""Parallel starts of the keep-awake plugin leave one process; a reused process id is not stopped."""
		state = os.path.join(T, "state-plugin")
		os.makedirs(state, exist_ok=True)
		code = """import importlib.util as u,json,os,sys
def load(n,p):
	s=u.spec_from_file_location(n,p);m=u.module_from_spec(s);sys.modules[n]=m;s.loader.exec_module(m);return m
pc=load("smk_platform_compat",os.path.join(sys.argv[1],"platform_compat.py"))
pc.keepawake_python_argv=lambda s:[sys.executable,"-c","import time;time.sleep(60)  # "+pc.KEEPAWAKE_MARKER]
cmds={}
class Api:
	project_dir=sys.argv[3]
	config=staticmethod(lambda:{})
	state_path=staticmethod(lambda n:os.path.join(sys.argv[4],n))
	command=staticmethod(lambda n,f,**k:cmds.update({n:f}))
	log=on_claim=on_status=on=staticmethod(lambda *a:None)
load("ka",sys.argv[2]).register(Api)
sys.stdin.read()
sys.exit(cmds["keep-awake"](sys.argv[5:]))"""
		args = [sys.executable, "-I", "-c", code, os.path.join(A, "session-master-kit"), os.path.join(SRC, "examples", "plugins", "keep_awake.py"), A, state]

		def plugin(*words, count=1):
			"""Run the plugin command WORDS in COUNT processes at the same time; return the outputs."""
			procs = [subprocess.Popen(args + list(words), env=env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(count)]
			for p in procs:
				p.stdin.close()
			out = [p.stdout.read().decode() for p in procs]
			for p in procs:
				p.stdout.close()
				self.assertEqual(p.wait(), 0)
			return out
		out = plugin("30", count=8)
		rec = get(os.path.join(state, "keep-awake.json"))
		self.assertEqual(len([o for o in out if "already on" in o]), 7, out)
		self.assertTrue(all("pid %d" % rec["pid"] in o for o in out), out)
		self.assertIn("pid %d" % rec["pid"], plugin("status")[0])
		self.assertTrue(M.PC.names_path(M.PC.command_line_of(rec["pid"]), A))
		other = child(B, M.KEEPAWAKE_MARKER)
		put(os.path.join(state, "keep-awake.json"), {"pid": other.pid, "lstart": "1", "until": time.time() + 999})
		plugin("stop")
		time.sleep(0.3)
		self.assertIsNone(other.poll(), "the process of another project was ended")
		put(os.path.join(state, "keep-awake.json"), rec)
		plugin("stop")
		end = time.time() + 15
		while M.PC.pid_running(rec["pid"]) and time.time() < end:
			time.sleep(0.1)
		self.assertFalse(M.PC.pid_running(rec["pid"]))


if __name__ == "__main__":
	unittest.main(verbosity=1)
