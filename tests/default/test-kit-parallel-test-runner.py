#!/usr/bin/env python3
"""Tests for tests/run-parallel.py: suite parsing, sandbox isolation, clean-up after pass / fail / timeout, result files, --jobs handling.
Usage: python3 -I test-kit-parallel-test-runner.py [KIT_ROOT]"""
import collections
import os
import json
from pathlib import Path
import contextlib
import io
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, mock_open, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RP = tkit.load_path("run_parallel", os.path.join(HERE, "run-parallel.py"))
PACKS = tkit.load_path("pack_guards", os.path.join(HERE, "run-packs.py"))


class PackGuards(unittest.TestCase):
	"""Worker pack and coverage policies without starting a suite or coverage."""

	def test_a_failed_pack_fails_the_run_after_a_green_one(self):
		green, red = collections.Counter(PASS=1), collections.Counter(PASS=1, FAIL=1)
		for jobs in (1, 2):
			for failing in ("default", "smoke"):
				with self.subTest(jobs=jobs, failing=failing), \
						patch.object(PACKS, "smoke", return_value=red if failing == "smoke" else green), \
						patch.object(PACKS, "suite", return_value=red if failing == "default" else green), \
						patch.object(PACKS, "record_timings"), contextlib.redirect_stdout(io.StringIO()):
					self.assertEqual(PACKS.run_packs(("default", "smoke"), jobs), 1)

	def test_mac_worker_limits(self):
		"""Integration and all-module coverage require an explicit Mac override."""
		with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SMK_AGENT_WORK": tmp}, clear=True), \
		     patch.object(PACKS.sys, "platform", "darwin"), patch.object(PACKS, "suite") as suite, \
		     patch.object(PACKS, "smoke") as smoke:
			self.assertEqual(PACKS.main(["--integration"]), 2)
			self.assertEqual(PACKS.main(["--pack", "integration"]), 2)
			self.assertEqual(PACKS.coverage_guard("all", "", ["custom"]), 2)
			self.assertEqual(PACKS.coverage_guard("module", "", []), 2)
			self.assertEqual(PACKS.coverage_guard("module", "1", ["custom"]), 0)
			suite.assert_not_called()
			smoke.assert_not_called()
			with patch.dict(os.environ, SMK_ALLOW_MAC_FULL="1"):
				self.assertEqual(PACKS.coverage_guard("all", "", []), 0)
				self.assertEqual(PACKS.coverage_guard("all", "1", []), 2)
				with patch.dict(os.environ, SMK_ALLOW_SERIAL_COVERAGE="1"):
					self.assertEqual(PACKS.coverage_guard("all", "1", []), 0)

	def test_worker_budget_is_shared_across_checkouts(self):
		"""Two full starts reserve durable slots and a third start is refused; smoke is free."""
		with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True), \
		     patch.object(PACKS.sys, "platform", "linux"), patch.object(PACKS, "suite", return_value=PACKS.Counter(PASS=1)) as suite, \
		     patch.object(PACKS, "smoke", return_value=PACKS.Counter(PASS=1)), patch.object(PACKS, "record_timings"):
			work = Path(tmp) / "agents" / "worker"
			work.mkdir(parents=True)
			with patch.object(PACKS, "ROOT", work / "copy"):
				self.assertEqual(PACKS.worker_dir(), work.resolve())
				self.assertEqual(PACKS.main(["--pack", "default"]), 0)
				self.assertEqual(PACKS.main(["--smoke"]), 0)
			with patch.object(PACKS, "ROOT", work / "another-copy"):
				self.assertEqual(PACKS.main(["--pack", "default"]), 0)
				self.assertEqual(PACKS.main(["--pack", "default"]), 2)
				self.assertEqual(suite.call_count, 2)
				with patch.dict(os.environ, SMK_ALLOW_FULL_PACKS="1"):
					self.assertEqual(PACKS.main(["--pack", "default"]), 0)

	def test_serial_coverage_custom_command(self):
		"""A custom full pack gets the same serial guard, but a targeted file is allowed."""
		with patch.dict(os.environ, {}, clear=True), patch.object(PACKS, "worker_dir", return_value=None):
			self.assertEqual(PACKS.coverage_guard("module", "", ["run-packs.py", "--jobs", "1"]), 2)
			self.assertEqual(PACKS.coverage_guard("module", "", ["run-parallel.py", "--jobs", "1", "--only", "test.py"]), 0)
			self.assertEqual(PACKS.coverage_guard("module", "", ["run-packs.py", "--pack", "smoke", "--jobs", "1"]), 0)


class Parallel(unittest.TestCase):
	"""The runner on a tiny fake kit with three test files."""

	def setUp(self):
		"""Build a fake kit with a passing, a failing and a hanging test file and a temp root to watch."""
		self.base = tempfile.mkdtemp(prefix="kitpar-")
		self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
		self.kit = os.path.join(self.base, "kit")
		os.makedirs(os.path.join(self.kit, "tests"))
		os.makedirs(os.path.join(self.kit, "benchmark", "results"))
		t = lambda n, body: open(os.path.join(self.kit, "tests", n), "w").write(body)
		t("a-pass.py", "import os,sys\nprint('ok', os.environ['HOME'] != %r, sys.argv[1:])\n" % os.path.expanduser("~"))
		t("b-fail.py", "import sys\nprint('boom')\nsys.exit(3)\n")
		self.tmp = os.path.join(self.base, "tmp")
		os.makedirs(self.tmp)

	def runner(self, out=None, timeout=20):
		"""Return a Runner over the fake kit with its root inside self.tmp."""
		return RP.Runner(self.kit, 2, timeout, out, self.tmp)

	def test_signal_guard(self):
		"""Only a live child can reach the signal sender, even when its PID is retained after wait."""
		guard = tkit.load_path("guard_signals", os.path.join(HERE, "guard_signals.py"))
		with patch.object(os, "kill") as send, patch.object(subprocess.Popen, "__init__", subprocess.Popen.__init__):
			guard.install()
			for pid in (42, os.getpid(), 0, -1):
				with self.assertRaises(AssertionError):
					os.kill(pid, signal.SIGTERM)
			send.assert_not_called()
			with subprocess.Popen([sys.executable, "-I", "-c", "input()"], stdin=subprocess.PIPE) as child:
				os.kill(child.pid, signal.SIGTERM)
				with patch.object(os, "getpid", return_value=42):
					os.kill(child.pid, signal.SIGTERM)
				child.communicate(b"\n")
				with self.assertRaises(AssertionError):
					os.kill(child.pid, signal.SIGTERM)
				self.assertEqual([c.args for c in send.call_args_list], [(child.pid, signal.SIGTERM)] * 2)

	def test_detached_fixture_signal(self):
		"""A detached PID needs a current command naming this exact fixture."""
		pc = tkit.load("platform_compat")
		pid = os.getpid() + 1
		with patch.object(tkit, "load", return_value=pc), patch.object(pc, "command_line_of") as command, \
		     patch.object(os, "kill") as send:
			for cmd in (None, self.tmp + "-other"):
				command.return_value = cmd
				self.assertFalse(tkit.signal_fixture(pid, signal.SIGTERM, self.tmp))
			send.assert_not_called()
			command.return_value = "python " + os.path.join(self.tmp, "watch.py")
			self.assertTrue(tkit.signal_fixture(pid, signal.SIGTERM, self.tmp))
			send.assert_called_once_with(pid, signal.SIGTERM)

	def test_runner_installs_signal_guard(self):
		"""An out-of-range PID is safe even if a runner omits the guard."""
		with open(os.path.join(self.kit, "tests", "signal-check.py"), "w") as f:
			f.write("import os, signal\nos.kill(1 << 64, signal.SIGTERM)\n")
		r = self.runner()
		self.addCleanup(r.cleanup)
		rc, _, output = r.run_one("signal-check.py", ["-I"], [])
		self.assertNotEqual(rc, 0)
		self.assertIn("not a live test child", output)

	def test_parse_suite(self):
		"""python3 calls with $P / $HERE paths, flags and arguments are found; comments, repeats and the runner itself are not."""
		text = '# python3 "$P/tests/x.py"\npython3 -I "$P/tests/a.py" "$P" -v 2>&1 | tail -3; ok\npython3 "$HERE/b.py" "$P" --mock\n' \
		       'python3 -I "$P/tests/a.py"\npython3 -I "$P/tests/integration/run.py" --list\nT=$(python3 -I "$HERE/run-parallel.py" --run-folder $$)\n'
		self.assertEqual(RP.parse_suite(text), [("a.py", ["-I"], ["$P", "-v"]), ("b.py", [], ["$P", "--mock"])])

	def test_default_jobs(self):
		"""Limit the pool to the device budget."""
		self.assertTrue(1 <= RP.default_jobs() <= (8 if os.name == "nt" else 12))
		self.assertEqual(RP.default_jobs(), tkit.worker_count())

	def test_shared_registry(self):
		"""Starting another sandbox must not replace the registry used by a running one."""
		registry = RP._providers()
		self.assertIs(RP._providers(), registry)

	def test_load_gate(self):
		"""Do not charge a busy device's wait to the next file."""
		with patch.dict(os.environ, SMK_TEST_MAX_LOAD="4"), \
		     patch.object(os, "getloadavg", create=True, side_effect=[(4, 0, 0), (3, 0, 0)]), \
		     patch.object(time, "sleep") as pause:
			tkit.wait_for_capacity(lambda: False)
			pause.assert_called_once()
			tkit.wait_for_capacity(lambda: True)

	def test_unit_shards(self):
		"""Partition nested suites without losing or repeating methods and aggregate a failure once."""
		suite = unittest.defaultTestLoader.loadTestsFromTestCase(type(self))
		cases = []
		for part in ("0/2", "1/2"):
			with patch.dict(os.environ, SMK_UNIT_SHARD=part):
				cases.extend(tkit.load_shard(None, unittest.TestSuite([suite]), None))
		self.assertCountEqual(cases, list(suite))
		self.assertTrue(set(RP.SHARDS) <= set(self.suite_names()))
		runner = self.runner()
		self.addCleanup(runner.cleanup)
		runner.folder = "default"
		name = next(iter(RP.SHARDS))
		with patch.object(runner, "run_one", side_effect=lambda n, f, a, part: (int(part[0]), 1, part)):
			self.assertFalse(runner.run([(name, [], [])]))
		self.assertEqual(len(runner.results), 1)
		self.assertEqual(runner.results[0][:2], (name, 1))
		self.assertEqual(runner.results[0][3], "0/21/2")

	def test_copy_skips_results_and_state(self):
		"""benchmark/results, .git, __pycache__ and .state are not copied into a sandbox."""
		os.makedirs(os.path.join(self.kit, ".state"))
		open(os.path.join(self.kit, "tests", "d-ls.py"), "w").write(
			"import os\nprint('TOP', 'benchmark' in os.listdir('.'), '.state' in os.listdir('.'), os.listdir('benchmark'))\n")
		r = self.runner()
		rc, _s, output = r.run_one("d-ls.py", [], [])
		r.cleanup()
		self.assertEqual(rc, 0)
		self.assertIn("TOP True False []", output)

	def test_sandbox_removes_inherited_state_overrides(self):
		"""Every provider's state override is removed before setting the sandbox's state and home."""
		r = self.runner()
		self.addCleanup(r.cleanup)
		work = os.path.join(r.root, "work")
		with patch.dict(os.environ, SESSION_MASTER_STATE_ROOT=self.base, SESSION_MASTER_DIR=self.base,
		                CODEX_MASTER_DIR=self.base, GEMINI_MASTER_DIR=self.base):
			env = r.sandbox_env(work)
		for key in ("SESSION_MASTER_STATE_ROOT", "SESSION_MASTER_DIR", "CODEX_MASTER_DIR", "GEMINI_MASTER_DIR"):
			self.assertNotIn(key, sorted(env))
		self.assertEqual(env["CLAUDE_MASTER_DIR"], os.path.join(work, "state"))
		self.assertEqual(env["HOME"], os.path.join(work, "home"))
		self.assertEqual(env["USERPROFILE"], env["HOME"])

	def test_direct_test_home_is_removed(self):
		"""A directly invoked file using the shared helper gets a disposable fallback home even without the runner."""
		default = os.path.join(self.kit, "tests", "default")
		os.makedirs(default)
		shutil.copy2(os.path.join(HERE, "kit.py"), os.path.dirname(default))
		rule = os.path.join(self.kit, "session-master-kit", "smk", "project")
		os.makedirs(rule, exist_ok=True)
		shutil.copy2(os.path.join(tkit.KIT, "smk", "project", "agent_env.py"), rule)
		script = os.path.join(default, "probe.py")
		tkit.write(script, "import os, sys\nsys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))\nimport kit\n"
		           "assert 'SESSION_MASTER_STATE_ROOT' not in os.environ\nassert 'CODEX_MASTER_DIR' not in os.environ\n"
		           "home = os.path.expanduser('~')\nos.makedirs(os.path.join(home, '.cache', 'claude-master', 'proj'))\nprint(home)\n")
		caller = os.path.join(self.base, "caller")
		os.mkdir(caller)
		env = dict(os.environ, HOME=caller, USERPROFILE=caller, TMPDIR=self.tmp, TMP=self.tmp, TEMP=self.tmp,
		           SESSION_MASTER_STATE_ROOT=caller, CODEX_MASTER_DIR=caller)
		env.pop("SMK_TEST_SANDBOX", None)
		r = subprocess.run([sys.executable, "-I", script], env=env, capture_output=True, text=True, timeout=100)
		self.assertEqual(r.returncode, 0, r.stderr)
		home = r.stdout.strip()
		self.assertEqual(os.path.realpath(os.path.dirname(os.path.dirname(home))), os.path.realpath(self.tmp))
		self.assertFalse(os.path.exists(os.path.dirname(home)))
		self.assertEqual(os.listdir(caller), [])

	def test_pack_history_requires_an_owned_state(self):
		"""Pack results remain visible in existing project state without creating state for temporary checkouts."""
		packs = tkit.load_path("packs", os.path.join(HERE, "run-packs.py"))
		p = RP._providers()
		root = os.path.join(self.base, "state-root")
		env = tkit.clean_env(SESSION_MASTER_STATE_ROOT=root)
		with patch.dict(os.environ, env, clear=True):
			state = Path(p.state_dir(str(packs.ROOT)))
			records = [("default", "2026-01-01T00:00:00+00:00", 1, packs.Counter(PASS=1))]
			packs.record_timings(records)
			self.assertFalse(os.path.exists(root))
			state.mkdir(parents=True)
			history = state / "test-pack-timings.json"
			packs.record_timings(records)
			self.assertFalse(history.exists())
			(state / "project.json").write_text(json.dumps({"path": str(packs.ROOT)}), encoding="utf-8")
			packs.record_timings(records)
			self.assertEqual(json.loads(history.read_text(encoding="utf-8"))[0]["counts"]["pass"], 1)

	def test_run_folder_option(self):
		"""--run-folder PID creates the folder, records PID and prints the path."""
		r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "run-parallel.py"), "--run-folder", "1"],
		                   env=dict(os.environ, TMPDIR=self.tmp, TEMP=self.tmp, TMP=self.tmp), stdout=subprocess.PIPE, universal_newlines=True)
		path = r.stdout.strip()
		self.assertEqual(os.path.realpath(os.path.dirname(path)), os.path.realpath(self.tmp))
		with open(os.path.join(path, "run.pid")) as f:
			self.assertEqual(f.read(), "1")

	def suite_names(self):
		"""Files discovered from the default folder."""
		return [j[0] for j in RP.discover(os.path.dirname(HERE))]

	def test_slow_files_start_first(self):
		"""With one worker the files of SLOW_FIRST start before the others, in the order of the list; every name in the list is a suite file."""
		self.assertTrue(set(RP.SLOW_FIRST) <= set(self.suite_names()))
		self.assertEqual(len(RP.SLOW_FIRST), len(set(RP.SLOW_FIRST)))
		old, RP.SLOW_FIRST = RP.SLOW_FIRST, ("b-fail.py", "a-pass.py")
		self.addCleanup(setattr, RP, "SLOW_FIRST", old)
		r = RP.Runner(self.kit, 1, 20, None, self.tmp)
		r.run([("x-first.py", [], []), ("a-pass.py", [], ["$P"]), ("b-fail.py", [], [])])
		r.cleanup()
		self.assertEqual([x[0] for x in r.results][:2], ["b-fail.py", "a-pass.py"])

	def test_windows_run_lists(self):
		"""Every NOT_PORTABLE and procps-files.txt name is a suite file."""
		names = set(self.suite_names())
		self.assertTrue(set(RP.NOT_PORTABLE) <= names)
		self.assertTrue(all(RP.NOT_PORTABLE.values()))
		with open(os.path.join(HERE, "procps-files.txt"), encoding="utf-8") as f:
			listed = [l.strip() for l in f if l.strip() and not l.startswith("#")]
		self.assertTrue(listed and set(listed) <= names)
		self.assertEqual(len(listed), len(set(listed)))

	def test_annotations(self):
		"""A failed file gets one ::error line, a ::error per test_ frame of that file and ::notice lines for other frames and exceptions."""
		out = 'Traceback (most recent call last):\n  File "C:\\w\\tests\\t-one.py", line 12, in test_x\n    helper()\n' \
		      '  File "/w/tests/other.py", line 3, in helper\nAssertionError: no\n'
		self.assertEqual(RP.annotations("t-one.py", out), ["::error file=tests/default/t-one.py::t-one.py failed", "::error file=tests/default/t-one.py,line=12::test_x",
		                                                   "::notice::other.py line 3 in helper", "::notice::AssertionError"])
		self.assertEqual(len(RP.annotations("t-one.py", out * 40)), 30)

	def test_jobs_option_of_the_shell_script(self):
		"""test-kit.sh refuses a --jobs value that is not a number."""
		r = subprocess.run(["bash", os.path.join(HERE, "test-kit.sh"), "--jobs", "x"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		self.assertEqual(r.returncode, 2)


class TempStorage(unittest.TestCase):
	"""Exercise both RAM backends without mounting a real filesystem."""

	def setUp(self):
		self.base = os.path.realpath(tempfile.mkdtemp(prefix="kitram-"))
		self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
		self.env = {key: os.environ.get(key) for key in ("TMPDIR", "TEMP", "TMP")}
		self.cache = tempfile.tempdir

	def assert_restored(self):
		self.assertEqual({key: os.environ.get(key) for key in self.env}, self.env)
		self.assertEqual(tempfile.tempdir, self.cache)

	def test_tmpfs_detection(self):
		"""Honor a container's temporary mount, including spaces and nested mount options."""
		parent = os.path.join(self.base, "ram disk")
		os.makedirs(os.path.join(parent, "nested"))
		mount = parent.replace(" ", r"\040")
		info = "1 0 0:1 / / rw - ext4 disk rw\n2 1 0:2 / %s rw - tmpfs tmpfs rw\n" % mount
		info += "3 2 0:3 / %s/nested rw,noexec - tmpfs tmpfs rw\n" % mount
		with patch("builtins.open", mock_open(read_data=info)), \
		     patch.object(tempfile, "gettempdir", return_value=parent) as temp, \
		     patch.object(shutil, "disk_usage", return_value=Mock(free=1024**3)) as space:
			self.assertEqual(tkit._tmpfs_parent(), parent)
			temp.return_value = os.path.join(parent, "nested")
			self.assertIsNone(tkit._tmpfs_parent())
			temp.return_value = parent
			space.return_value.free = 64 * 1024**2
			self.assertIsNone(tkit._tmpfs_parent())

	def test_existing_tmpfs_and_parallel_entry(self):
		"""Give the default runner a private root on an existing mount and keep that mount intact."""
		with patch.object(sys, "platform", "linux"), patch.object(tkit, "_tmpfs_parent", return_value=self.base), \
		     patch.object(tkit, "_storage_command") as command, patch.object(RP, "discover", return_value=[("fake.py", [], [])]), \
		     patch.object(RP, "Runner") as runner, patch.object(signal, "signal"), contextlib.redirect_stderr(io.StringIO()):
			runner.return_value.run.return_value = True
			runner.return_value.results = [("fake.py", 0, 0, "")]
			def cleanup():
				self.assertTrue(os.path.isdir(tempfile.gettempdir()))
				self.assertEqual(tempfile.gettempdir(), os.environ["TMPDIR"])
			runner.return_value.cleanup.side_effect = cleanup
			self.assertEqual(RP.main(["--tmpfs", "--jobs", "1"]), 0)
			root = runner.call_args.args[4]
			self.assertEqual(os.path.dirname(root), self.base)
			self.assertFalse(os.path.exists(root))
			command.assert_not_called()
		self.assertTrue(os.path.isdir(self.base))
		self.assert_restored()

	def test_private_tmpfs_unmounts_after_interrupt(self):
		"""A mounted root is released even when a run is interrupted."""
		with patch.object(sys, "platform", "linux"), patch.object(tkit, "_tmpfs_parent", return_value=None), \
		     patch.object(tkit, "_storage_command") as command, contextlib.redirect_stderr(io.StringIO()):
			with self.assertRaises(KeyboardInterrupt), tkit.test_temp_storage(True):
				root = tempfile.gettempdir()
				self.assertTrue(os.path.isdir(root))
				self.assertTrue(all(os.environ[key] == root for key in self.env))
				raise KeyboardInterrupt
			self.assertEqual(command.call_args_list[0].args[:4], ("mount", "-t", "tmpfs", "-o"))
			self.assertEqual(command.call_args_list[0].args[-1], root)
			self.assertEqual(command.call_args_list[1].args, ("umount", root))
			self.assertFalse(os.path.exists(root))
		self.assert_restored()

	def test_linux_mount_denied(self):
		"""Lack of mount permission leaves the original temporary directory usable."""
		with patch.object(sys, "platform", "linux"), patch.object(tkit, "_tmpfs_parent", return_value=None), \
		     patch.object(tkit, "_storage_command", side_effect=PermissionError("mount denied")) as command, \
		     contextlib.redirect_stderr(io.StringIO()) as err:
			with tkit.test_temp_storage(True):
				self.assert_restored()
			self.assertIn("using normal temporary storage", err.getvalue())
			self.assertFalse(os.path.exists(command.call_args.args[-1]))

	def test_mac_disk_and_detach(self):
		"""Use the actual mount point reported by diskutil and detach the device after a failed run."""
		responses = [b"/dev/disk99\n", b"", plistlib.dumps({"MountPoint": self.base}), b""]
		with patch.object(sys, "platform", "darwin"), patch.object(tkit, "_storage_command", side_effect=responses) as command, \
		     contextlib.redirect_stderr(io.StringIO()):
			with self.assertRaises(RuntimeError), tkit.test_temp_storage(True):
				root = tempfile.gettempdir()
				self.assertEqual(os.path.dirname(root), self.base)
				with open(os.path.join(root, "test.tmp"), "w") as stream:
					stream.write("fixture")
				raise RuntimeError("failed test")
			self.assertEqual(command.call_args_list[0].args, ("hdiutil", "attach", "-nomount", "ram://4194304"))
			self.assertEqual(command.call_args_list[1].args[:3], ("diskutil", "eraseVolume", "HFS+"))
			self.assertEqual(command.call_args_list[1].args[-1], "/dev/disk99")
			self.assertEqual(command.call_args_list[2].args, ("diskutil", "info", "-plist", "/dev/disk99"))
			self.assertEqual(command.call_args_list[3].args, ("hdiutil", "detach", "/dev/disk99"))
			self.assertFalse(os.path.exists(root))
		self.assert_restored()

	def test_mac_format_failure_and_detach_retry(self):
		"""After attach, even a formatting failure must dispose of the disk before falling back."""
		error = subprocess.CalledProcessError(1, ["diskutil"])
		busy = subprocess.CalledProcessError(1, ["hdiutil"])
		with patch.object(sys, "platform", "darwin"), \
		     patch.object(tkit, "_storage_command", side_effect=[b"/dev/disk99\n", error, busy, b""]) as command, \
		     contextlib.redirect_stderr(io.StringIO()) as err:
			with tkit.test_temp_storage(True):
				self.assert_restored()
				self.assertEqual(command.call_args.args, ("hdiutil", "detach", "-force", "/dev/disk99"))
			self.assertIn("using normal temporary storage", err.getvalue())

	def test_pack_supervisor_passes_temp_root(self):
		"""The pack subprocesses receive separate directories under the supervisor's RAM root."""
		with patch.dict(os.environ, CI="true"), patch.object(sys, "platform", "linux"), \
		     patch.object(tkit, "_tmpfs_parent", return_value=self.base), patch.object(tkit, "_storage_command") as command, \
		     contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			packs = tkit.load_path("ram_test_packs", os.path.join(HERE, "run-packs.py"))
			process = Mock(returncode=0)
			with patch.object(packs.subprocess, "Popen", return_value=process) as popen, \
			     patch.object(packs, "worker_dir", return_value=Path(self.base)), \
			     patch.object(packs, "stream_lines", return_value=[b"PASS fixture\n"]):
				for name in ("default", "integration"):
					self.assertEqual(packs.main(["--tmpfs", "--pack", name, "--jobs", "1"]), 0)
					child = popen.call_args.kwargs["env"]
					self.assertEqual(child["TMPDIR"], child["TMP"])
					self.assertEqual(child["TMPDIR"], child["TEMP"])
					root = os.path.dirname(child["TMPDIR"])
					self.assertEqual(os.path.dirname(root), self.base)
					self.assertFalse(os.path.exists(root))
			command.assert_not_called()
		self.assert_restored()

	def test_integration_configures_inside_ram_root(self):
		"""Integration state and fixture discovery occur after the parent selects storage."""
		with patch.object(sys, "path", sys.path[:]), patch.dict(sys.modules), patch.dict(os.environ), \
		     patch.object(sys, "platform", "linux"), patch.object(tkit, "_tmpfs_parent", return_value=self.base), \
		     patch.object(tkit, "_storage_command") as command, contextlib.redirect_stdout(io.StringIO()), \
		     contextlib.redirect_stderr(io.StringIO()):
			runner = tkit.load_path("ram_test_integration", os.path.join(HERE, "integration", "run.py"))
			def discover():
				root = tempfile.gettempdir()
				self.assertEqual(os.path.dirname(root), self.base)
				self.assertEqual(os.path.dirname(runner.itlib.TMP), root)
				self.assertTrue(os.path.isdir(runner.itlib.STATE))
				runner.CHECKS.append(("fixture", None))
			with patch.object(runner.itlib, "modules", return_value=(Mock(), None)), \
			     patch.object(runner, "discover", side_effect=discover), \
			     patch.object(runner, "run_checks", return_value=[{"status": "PASS"}]), \
			     patch.object(sys, "argv", ["run.py", "--tmpfs", "--jobs", "1", "--only", "fixture"]):
				self.assertEqual(runner.main(), 0)
			self.assertFalse(os.path.exists(runner.itlib.TMP))
			self.assertFalse(os.path.exists(os.path.dirname(runner.itlib.TMP)))
			command.assert_not_called()
		self.assert_restored()


class DirectIsolation(unittest.TestCase):
	"""Every default file gets the direct-run isolation of the shared helper before any kit code runs."""

	def test_every_default_file_imports_the_helper_first(self):
		"""The helper (`kit`, or a tests/ module importing it at top level) comes before every top-level import of other modules and
		every top-level run_path / load_path / importlib call."""
		import ast

		def modules(node):
			"""Return the top-level modules NODE imports."""
			if isinstance(node, ast.Import):
				return [a.name.split(".")[0] for a in node.names]
			return ["."] if node.level else [(node.module or "").split(".")[0]]

		def tree(path):
			"""Return the syntax tree of the file at PATH."""
			return ast.parse(Path(path).read_text(encoding="utf-8"))

		helpers = {"kit"} | {n[:-3] for n in os.listdir(HERE) if n.endswith(".py") and n != "kit.py" and any(
			"kit" in modules(s) for s in tree(os.path.join(HERE, n)).body if isinstance(s, (ast.Import, ast.ImportFrom)))}
		default = os.path.join(HERE, "default")
		late = []
		for name in sorted(n for n in os.listdir(default) if n.endswith(".py")):
			for node in tree(os.path.join(default, name)).body:
				if isinstance(node, (ast.Import, ast.ImportFrom)):
					if any(m in helpers for m in modules(node)):
						break
					if all(m in sys.stdlib_module_names for m in modules(node)):
						continue
				elif not any(s in ast.unparse(node) for s in ("run_path", "load_path", "importlib", "exec(", "__import__")):
					continue
				late.append("%s:%d" % (name, node.lineno))
				break
			else:
				late.append(name + ": no helper import")
		self.assertEqual(late, [], "a direct run of these files keeps the caller's state, project and index folders")


if __name__ == "__main__":
	sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]
	unittest.main(verbosity=1)
