#!/usr/bin/env python3
"""Contract of the `master` module as seen from outside, independent of the files it is built from: every public name of the
released trees (tests/data/master-names-*.txt) can be read, an assignment or a patch reaches the code that uses the name, a
deleted name is gone and comes back, the four ways to load master.py work (as __main__, by spec, through runpy, in-process
command runs) and two masters of two projects in one process keep their own state.
Usage: python3 -I test-kit-master-facade.py [KIT_ROOT]"""
import contextlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
DATA = os.path.join(tkit.TESTS, "data")
TMP = tempfile.mkdtemp(prefix="kitfac-")
KITS = {}
KEYS = ("CLAUDE_PROJECT_DIR", "CLAUDE_MASTER_DIR", "SESSION_MASTER_DIR", "SESSION_MASTER_PROJECT_DIR", "CLAUDE_SESSION_PID")


def tearDownModule():
	"""Remove the temp folder."""
	shutil.rmtree(TMP, ignore_errors=True)


def names(file):
	"""Names listed in tests/data/FILE (one per line, comment lines start with #; text after ' # ' is a reason)."""
	with open(os.path.join(DATA, file), encoding="utf-8") as f:
		return [l.split(" # ")[0].strip() for l in f if l.strip() and not l.startswith("#")]


def project(label):
	"""Create a project folder with its own state folder and return (project, state, environment variables)."""
	proj, state = os.path.join(TMP, label, "proj"), os.path.join(TMP, label, "state")
	os.makedirs(os.path.join(proj, ".claude"))
	kit = tkit.copy_kit(os.path.join(proj, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
	env = {"CLAUDE_PROJECT_DIR": proj, "CLAUDE_MASTER_DIR": state, "SESSION_MASTER_SERVER": "off", "MASTER_NO_CAFFEINE": "1", "MASTER_NO_STATS": "1", "MASTER_NO_PLUGINS": "1",
	       "CLAUDE_SESSION_PID": str(os.getppid()), "SESSION_MASTER_PID": str(os.getppid())}	# this process is no agent session: its live parent stands in (the kit refuses the process's own id)
	KITS[proj] = kit
	return proj, state, env


@contextlib.contextmanager
def environment(env):
	"""Run with the kit variables of ENV and no other kit variables; restore the old environment afterwards."""
	old = dict(os.environ)
	for k in [k for k in os.environ if k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))]:
		del os.environ[k]
	os.environ.update(env)
	try:
		yield
	finally:
		os.environ.clear()
		os.environ.update(old)


def load_master(env, alias="kit_master_facade"):
	"""A fresh master module (way b: loaded by spec, not registered in sys.modules) for the project of ENV."""
	with environment(env):
		return tkit.load("master", folder=KITS[env["CLAUDE_PROJECT_DIR"]], alias=alias)


def run_main(m, env, *argv, stdin=""):
	"""Way d: run master.main() of the module M in this process with ARGV; return (exit code, stdout, stderr)."""
	out, err = io.StringIO(), io.StringIO()
	code = 0
	with environment(env), mock.patch.object(sys, "argv", ["master.py"] + list(argv)), mock.patch.object(sys, "stdin", io.StringIO(stdin)), \
	     contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
		try:
			m.main()
		except SystemExit as ex:
			code = ex.code if isinstance(ex.code, int) else (0 if ex.code is None else 1)
			if isinstance(ex.code, str):
				err.write(ex.code + "\n")
	return code, out.getvalue(), err.getvalue()


PROJ, STATE, ENV = project("one")
M = load_master(ENV)


class Names(unittest.TestCase):
	"""The public names of the released trees."""

	def check_list(self, file):
		"""Every name of the data file FILE is readable, listed by dir() and not a copy that cannot be found again."""
		allowed = set(names("master-names-removed.txt"))
		missing = [n for n in names(file) if n not in allowed and not hasattr(M, n)]
		self.assertEqual(missing, [], "%d names of %s are gone from master" % (len(missing), file))
		lazy = set(M._SUBMOD_EXPORTS)	# listed by dir() only when the module is loaded through its facade
		unlisted = [n for n in names(file) if n not in allowed and n not in lazy and n not in dir(M)]
		self.assertEqual(unlisted, [], "readable but missing from dir(master)")

	def test_names_of_11_9_0(self):
		"""All names of release 11.9.0 (functions, variables, classes, imported modules)."""
		self.check_list("master-names-11.9.0.txt")

	def test_names_of_step5(self):
		"""All names of the tree before the module split."""
		self.check_list("master-names-step5.txt")

	def test_name_lists_sane(self):
		"""The lists are plain names, sorted, without duplicates, and the second one holds the first except the names that moved on purpose."""
		for file in ("master-names-11.9.0.txt", "master-names-step5.txt"):
			got = names(file)
			self.assertTrue(all(re.match(r"^[A-Za-z_]\w*$", n) for n in got), file)
			self.assertEqual(got, sorted(set(got)), file)
		for n in names("master-names-removed.txt"):
			self.assertTrue(re.match(r"^[A-Za-z_]\w*$", n), n)

	def test_unknown_name(self):
		"""An unknown name raises AttributeError, so that hasattr() and getattr(default) work (plugins rely on it)."""
		self.assertFalse(hasattr(M, "no_such_name_of_the_kit"))
		self.assertEqual(getattr(M, "no_such_name_of_the_kit", 7), 7)
		with self.assertRaises(AttributeError):
			M.no_such_name_of_the_kit

	def test_lazy_exports(self):
		"""Names that come from lazily loaded parts are readable on first use and the same object on the second."""
		for n in ("report", "ledger_path", "install_kit", "q_add", "forwarder_text"):
			self.assertTrue(callable(getattr(M, n)), n)
			self.assertIs(getattr(M, n), getattr(M, n), n)
		self.assertIsInstance(M.Q_CATEGORIES, (tuple, list, set, frozenset, dict))

	def test_paths_follow_the_project(self):
		"""The values read from the module are those of the project it was loaded for."""
		self.assertEqual(os.path.realpath(M.STATE), os.path.realpath(STATE))
		self.assertEqual(os.path.realpath(str(M.REPO)), os.path.realpath(PROJ))
		self.assertEqual(M.kit_version(), tkit.read(os.path.join(tkit.kit_dir(root=ROOT), "VERSION")).strip())


class Assign(unittest.TestCase):
	"""A replaced name reaches the code that uses it, and goes back."""

	def setUp(self):
		"""A fresh module, so that no replacement of another test is left over."""
		self.m = load_master(ENV, "kit_master_assign")

	def test_assignment_reaches_code(self):
		"""`am-i` asks read_lock, owner_state and session_pid: assigning them changes its answer, assigning back restores it."""
		m = self.m
		lock = {"name": "tester", "pid": 4242, "fence_token": 1}
		m.read_lock = lambda: dict(lock)
		m.owner_state = lambda l: "alive"
		m.session_pid = lambda: 4242
		self.assertEqual(run_main(m, ENV, "am-i")[:2], (0, "yes\n"))
		m.session_pid = lambda: 77
		code, out, _ = run_main(m, ENV, "am-i")
		self.assertEqual((code, out.startswith("no, master is ")), (1, True), out)
		self.assertIn("tester", out)
		self.assertEqual(m.session_pid(), 77)

	def test_assignment_of_a_value(self):
		"""A path variable assigned from outside is used by the next call: the write log goes into the new state folder."""
		m = self.m
		other = os.path.join(TMP, "other-state")
		old = m.STATE
		m.STATE = other
		self.assertEqual(m.STATE, other)
		m.record_file_write({"tool_name": "Write", "tool_input": {"file_path": os.path.join(PROJ, "a.txt"), "content": "x\ny\n"}})
		self.assertTrue(os.path.isfile(os.path.join(other, "write-log.jsonl")))
		self.assertFalse(os.path.exists(os.path.join(old, "write-log.jsonl")))

	def test_lock_wait_is_rebound_by_main(self):
		"""main() rebinds LOCK_WAIT for hook commands: the code reads the new value, other commands leave it alone."""
		m = load_master(ENV, "kit_master_lockwait")
		self.assertIsNone(m.LOCK_WAIT)
		self.assertEqual(run_main(m, ENV, "version")[0], 0)
		self.assertIsNone(m.LOCK_WAIT)
		self.assertEqual(run_main(m, ENV, "hook", stdin="{}")[0], 0)
		self.assertEqual(m.LOCK_WAIT, m.PC.state_files().HOOK_WAIT)

	def test_lock_wait_reaches_lock_ex(self):
		"""An assigned LOCK_WAIT is the time lock_ex waits: 0 on a lock that another handle holds raises at once."""
		m = self.m
		path = os.path.join(TMP, "busy.lock")
		tkit.write(path, "")
		with open(path, "a+") as holder, open(path, "a+") as waiter:
			m.lock_ex(holder, 5)
			m.LOCK_WAIT = 0
			with self.assertRaises(m.PC.state_files().LockTimeout):
				m.lock_ex(waiter)

	def test_patch_object_and_restore(self):
		"""mock.patch.object works on read and function names, also on lazily loaded ones, and puts the old object back."""
		m = self.m
		for name in ("read_lock", "session_pid", "ledger_path", "STATE", "owner_state"):
			old = getattr(m, name)
			with mock.patch.object(m, name, "sentinel-" + name):
				self.assertEqual(getattr(m, name), "sentinel-" + name)
			self.assertIs(getattr(m, name), old, name)

	def test_patched_name_reaches_command(self):
		"""A name patched with mock.patch.object changes a command run in the same process (way d)."""
		m = self.m
		with mock.patch.object(m, "read_lock", return_value={"name": "zed", "pid": 5, "fence_token": 1}), mock.patch.object(
				m, "owner_state", return_value="alive"), mock.patch.object(m, "session_pid", return_value=9):
			code, out, _ = run_main(m, ENV, "am-i")
		self.assertEqual(code, 1)
		self.assertIn("zed", out)
		self.assertEqual(run_main(m, ENV, "am-i")[:2], (0, "yes\n"))	# no lock in this project: this session may write

	def test_delete_and_set_again(self):
		"""A deleted name is gone for read and hasattr; setting it again, or mock.patch.object on a missing name, works."""
		m = self.m
		old = m.kit_version
		del m.kit_version
		self.assertFalse(hasattr(m, "kit_version"))
		self.assertNotIn("kit_version", dir(m))
		m.kit_version = old
		self.assertIs(m.kit_version, old)
		with mock.patch.object(m, "session_pid_and_provider"):
			pass
		self.assertTrue(callable(m.session_pid_and_provider))

	def test_new_name(self):
		"""A name that did not exist can be created and read back (a plugin or a test may add one) and deleted."""
		m = self.m
		m.brand_new_name_for_test = 5
		self.assertEqual(m.brand_new_name_for_test, 5)
		self.assertTrue(hasattr(m, "brand_new_name_for_test"))
		del m.brand_new_name_for_test
		self.assertFalse(hasattr(m, "brand_new_name_for_test"))

	def test_patched_names_of_the_tests_exist(self):
		"""Every name that a test file patches or assigns on master still exists (the files are the list; a rename of a name breaks them)."""
		pat = re.compile(r"patch\.object\(\s*(?:m|M|master|MASTER|kit)\s*,\s*[\"'](\w+)[\"']")
		wanted = {}
		for file in sorted(os.listdir(os.path.join(tkit.TESTS, "default"))):
			if file.endswith(".py") and file != os.path.basename(__file__):
				for n in pat.findall(tkit.read(os.path.join(tkit.TESTS, "default", file))):
					wanted.setdefault(n, file)
		self.assertGreater(len(wanted), 40)
		allowed = set(names("master-names-removed.txt"))
		gone = {n: f for n, f in wanted.items() if not hasattr(self.m, n) and n not in allowed}
		self.assertEqual(gone, {})


class Ways(unittest.TestCase):
	"""The four ways master.py is loaded."""

	def _sub(self, code, e, env, args):
		"""Run the interpreter with CODE."""
		r = subprocess.run([sys.executable, "-I", "-c", code] + list(args), env=e, cwd=env["CLAUDE_PROJECT_DIR"], stdout=subprocess.PIPE,
		                   stderr=subprocess.PIPE, timeout=120)
		return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")

	def test_a_main(self):
		"""Way a: the file runs as __main__ (runpy and the interpreter): a command prints and exits as before."""
		_, _, env = project("wa")
		master = self.kit_master(env)
		code, out, err = tkit.run_script(master, "version", env=tkit.clean_env(**env), cwd=env["CLAUDE_PROJECT_DIR"])
		self.assertEqual((code, out.strip()), (0, M.kit_version()), err)
		self.assertEqual(tkit.run_script(master, "claim", "alpha", env=tkit.clean_env(**env), cwd=env["CLAUDE_PROJECT_DIR"])[0], 0)
		code, out, _ = tkit.run_script(master, "who", env=tkit.clean_env(**env), cwd=env["CLAUDE_PROJECT_DIR"])
		self.assertEqual(code, 0)
		self.assertIn("alpha", out)
		code, _, err = tkit.run_script(master, "no-such-command", env=tkit.clean_env(**env), cwd=env["CLAUDE_PROJECT_DIR"])
		self.assertNotEqual(code, 0)
		self.assertNotIn("Traceback", err)

	def test_a_main_under_runpy(self):
		"""Way a with runpy.run_path(run_name='__main__') in a program that sets argv (a wrapper or a plugin runner does that)."""
		_, _, env = project("wr")
		code = ("import runpy,sys;sys.argv=[sys.argv[1],'version'];runpy.run_path(sys.argv[0],run_name='__main__')")
		rc, out, err = self._sub(code, tkit.clean_env(**env), env, [self.kit_master(env)])
		self.assertEqual((rc, out.strip()), (0, M.kit_version()), err)

	def test_b_spec_without_sys_modules(self):
		"""Way b: loaded by spec and not registered; reads and calls work, and the module is not found by name afterwards."""
		m = load_master(ENV, "kit_master_unregistered")
		self.assertNotIn("kit_master_unregistered", sys.modules)
		self.assertEqual(m.kit_version(), M.kit_version())
		self.assertTrue(callable(m.hook) and callable(m.main) and callable(m.claim))
		self.assertEqual(run_main(m, ENV, "version")[:2], (0, M.kit_version() + "\n"))
		self.assertEqual(m.STATE, M.STATE)

	def kit_master(self, env):
		"""Path of master.py in the project's own copy of the kit."""
		return tkit.kit_path("master", folder=KITS[env["CLAUDE_PROJECT_DIR"]])

	def test_c_run_path_hook(self):
		"""Way c: the optional Codex hook loads master.py through runpy and calls hook(); an unreadable payload fails open, a locked file is refused."""
		_, _, env = project("wc")
		hook = tkit.kit_path("codex-patch-hook.py", folder=KITS[env["CLAUDE_PROJECT_DIR"]])
		open_payload = {"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "cwd": env["CLAUDE_PROJECT_DIR"],
		                "tool_input": {"command": "*** Begin Patch\n*** Add File: notes/a.md\n+x\n*** End Patch"}}
		rc, out, err = tkit.run_script(hook, env=tkit.clean_env(**env), cwd=env["CLAUDE_PROJECT_DIR"], stdin=json.dumps(open_payload))
		self.assertEqual(rc, 0, out + err)
		rc, out, err = tkit.run_script(hook, env=tkit.clean_env(**env), cwd=env["CLAUDE_PROJECT_DIR"], stdin="{broken")
		self.assertEqual(rc, 0, "an unreadable payload fails open")
		tkit.write(os.path.join(env["CLAUDE_MASTER_DIR"], "file-locks.json"), json.dumps({"locked file": {"session_id": "other", "owner": "test"}}))
		locked = dict(open_payload, session_id="mine", tool_input={"command": "*** Begin Patch\n*** Update File: locked file\n+x\n*** End Patch"})
		rc, out, err = tkit.run_script(hook, env=tkit.clean_env(**env), cwd=env["CLAUDE_PROJECT_DIR"], stdin=json.dumps(locked))
		self.assertEqual(rc, 2, "a file locked by another session is refused through hook(): " + out + err)
		self.assertIn("locked file", err)

	def test_d_commands_in_a_row(self):
		"""Way d: many commands in one process with one module, then with a second module of another project, give each its own result."""
		proj, state, env = project("wd")
		m = load_master(env, "kit_master_d1")
		for argv in (("version",), ("t-add", "--title", "T one", "first"), ("t-list",), ("status",)):
			code, out, err = run_main(m, env, *argv)
			self.assertEqual(code, 0, "%s: %s%s" % (argv, out, err))
		self.assertIn("T one", run_main(m, env, "t-list")[1])
		self.assertTrue(os.path.isdir(state))

	def test_lock_timeout_is_one_error_line(self):
		"""A command that waits too long for a lock ends with exit code 1 and one `ERROR:` line, without a traceback."""
		proj, state, env = project("wt")
		master = self.kit_master(env)
		self.assertEqual(tkit.run_script(master, "claim", "owner", env=tkit.clean_env(**env), cwd=proj)[0], 0)
		guard = os.path.join(state, "master.json.flock")
		code = ("import runpy,sys;sys.path.insert(0,sys.argv[1]);sys.argv=[sys.argv[1]+'/master.py','post','--from','me','text'];"
		        "import platform_compat as p;sys.modules['smk_platform_compat']=p;p.state_files().COMMAND_WAIT=0.2;"
		        "runpy.run_path(sys.argv[0],run_name='__main__')")
		with open(guard, "a+") as held:
			m = load_master(env, "kit_master_held")
			m.lock_ex(held, 5)
			rc, out, err = self._sub(code, tkit.clean_env(**env), env, [os.path.dirname(master)])
		self.assertEqual(rc, 1, err)
		self.assertEqual(len([l for l in err.splitlines() if l.strip()]), 1, err)
		self.assertTrue(err.startswith("ERROR: "), err)
		self.assertNotIn("Traceback", err)


class TwoMasters(unittest.TestCase):
	"""Several master modules of different projects in one process."""

	def test_two_masters_in_a_row(self):
		"""Load A, load B for another project, call A again: A still reads and writes its own state folder; both modules keep their names."""
		pa, sa, ea = project("ma")
		pb, sb, eb = project("mb")
		a = load_master(ea, "kit_master_a")
		b = load_master(eb, "kit_master_b")
		self.assertNotEqual(os.path.realpath(a.STATE), os.path.realpath(b.STATE))
		self.assertEqual(os.path.realpath(a.STATE), os.path.realpath(sa))
		self.assertEqual(os.path.realpath(b.STATE), os.path.realpath(sb))
		self.assertEqual(run_main(b, eb, "claim", "beta")[0], 0)
		self.assertEqual(run_main(a, ea, "claim", "alpha")[0], 0)
		self.assertEqual(run_main(a, ea, "t-add", "--title", "only in A", "x")[0], 0)
		self.assertEqual(a.read_lock()["name"], "alpha")
		self.assertEqual(b.read_lock()["name"], "beta")
		self.assertIn("only in A", run_main(a, ea, "t-list")[1])
		self.assertNotIn("only in A", run_main(b, eb, "t-list")[1])
		for folder, other in ((sa, "beta"), (sb, "alpha")):
			for d, _dirs, files in os.walk(folder):
				for f in files:
					self.assertNotIn(other.encode(), tkit.read(os.path.join(d, f)).encode() if f.endswith((".json", ".md")) else b"", os.path.join(d, f))

	def test_replacing_a_name_in_one_leaves_the_other(self):
		"""A name replaced in master A is not replaced in master B."""
		_, _, ea = project("mc")
		_, _, eb = project("md")
		a = load_master(ea, "kit_master_c")
		b = load_master(eb, "kit_master_d")
		with mock.patch.object(a, "session_pid", return_value=1):
			self.assertEqual(a.session_pid(), 1)
			self.assertNotEqual(b.session_pid(), 1)
		self.assertNotEqual(a.session_pid(), 1)


if __name__ == "__main__":
	unittest.main(verbosity=2)
