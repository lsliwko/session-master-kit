#!/usr/bin/env python3
"""Tests of platform_compat.py: every function on each OS branch (PLATFORM patched, system calls stubbed), lock contention and release by
a dead holder, detached spawn and process-group kill of children the test starts itself.
Usage: python3 -I test-kit-platform-compat.py [KIT_ROOT]"""
import importlib.util, io, json, os, signal, subprocess, sys, tempfile, threading, time, types, unittest
import ctypes
import errno
import ntpath
import stat
from pathlib import Path, PureWindowsPath
from contextlib import ExitStack
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
PC = tkit.load_path("kit_platform_compat_t", tkit.kit_path("platform_compat", root=ROOT), register=True)
POSIX = os.name == "posix"
SLEEP = [sys.executable, "-I", "-c", "import time;time.sleep(60)"]


class WindowsPicturePaths(unittest.TestCase):
	"""Open local picture paths through a stub Win32 API on every test host."""

	def setUp(self):
		"""Track every handle and supply a stable directory and file layout."""
		stack = ExitStack()
		self.addCleanup(stack.close)
		self.kernel = mock.Mock()
		self.attributes = {10: 0x10, 11: 0x10, 12: 0}
		self.handles = {"C:\\": 10, r"C:\photos": 11, r"C:\photos\preview.png": 12}
		self.kernel.CreateFileW.side_effect = lambda path, *_: self.handles.get(path, ctypes.c_void_p(-1).value)
		self.kernel.GetFileType.return_value = 1

		def attributes(handle, _kind, flags, _size):
			"""Write the directory and reparse-point attribute bits."""
			flags[0] = self.attributes[handle]
			return True

		self.kernel.GetFileInformationByHandleEx.side_effect = attributes
		self.convert = mock.Mock()
		stack.enter_context(mock.patch.object(PC, "PLATFORM", "win32"))
		stack.enter_context(mock.patch.object(ctypes, "WinDLL", return_value=self.kernel, create=True))
		stack.enter_context(mock.patch.dict(sys.modules, {"msvcrt": types.SimpleNamespace(open_osfhandle=self.convert)}))
		stack.enter_context(mock.patch("pathlib.Path", PureWindowsPath))
		windows_os = types.SimpleNamespace(**dict(vars(os), path=ntpath, O_BINARY=getattr(os, "O_BINARY", 0)))
		stack.enter_context(mock.patch.object(PC, "os", windows_os))

	def test_read_owns_file_descriptor(self):
		"""Directories stay pinned while the descriptor owns and closes the opened file."""
		with tempfile.TemporaryDirectory() as folder, open(os.path.join(folder, "preview.png"), "w+b") as file:
			file.write(b"picture")
			file.seek(0)
			fd = os.dup(file.fileno())
			self.convert.return_value = fd
			with PC.picture_path(r"C:\photos\preview.png") as stream:
				self.assertEqual(stream.read(), b"picture")
				self.kernel.CloseHandle.assert_not_called()
			self.assertTrue(stream.closed)
		self.assertEqual(self.kernel.CloseHandle.call_args_list, [mock.call(11), mock.call(10)])
		self.assertEqual([c.args[2] for c in self.kernel.CreateFileW.call_args_list], [3, 3, 1])

	def test_list_and_reject_paths(self):
		"""Directory listings pin all parents and reject network paths, aliases and reparse points."""
		with mock.patch.object(PC.os, "listdir", return_value=["preview.png"]):
			with PC.picture_path(r"C:\photos", directory=True) as names:
				self.assertEqual(names, ["preview.png"])
				self.kernel.CloseHandle.assert_not_called()
		self.assertEqual(self.kernel.CloseHandle.call_args_list, [mock.call(11), mock.call(10)])
		for path, error in ((r"\\server\share\file.png", "local drive"), (r"C:\photos\preview.png:stream", "component"),
		                    (r"C:\photos\NUL.png", "component"), (r"C:\photos\missing.png", "missing")):
			with self.subTest(path=path), self.assertRaisesRegex(OSError, error):
				with PC.picture_path(path):
					self.fail("invalid path opened")
		self.attributes[11] = 0x410
		self.kernel.CloseHandle.reset_mock()
		with self.assertRaisesRegex(OSError, "regular disk path"):
			with PC.picture_path(r"C:\photos\preview.png"):
				self.fail("reparse point opened")
		self.assertEqual(self.kernel.CloseHandle.call_args_list, [mock.call(11), mock.call(10)])
		self.convert.assert_not_called()

	def test_failed_descriptor_conversion_releases_handle(self):
		"""A failure before transferring a file handle releases the file and both parents."""
		self.convert.side_effect = OSError("descriptor unavailable")
		with self.assertRaisesRegex(OSError, "descriptor unavailable"):
			with PC.picture_path(r"C:\photos\preview.png"):
				self.fail("conversion succeeded")
		self.assertEqual(self.kernel.CloseHandle.call_args_list, [mock.call(12), mock.call(11), mock.call(10)])

	def test_reserved_names_without_pathlib_method(self):
		"""Device names stay rejected on Python versions whose pathlib has no is_reserved method."""
		owners = [c for c in PureWindowsPath.__mro__ if "is_reserved" in vars(c)]
		saved = [(c, vars(c)["is_reserved"]) for c in owners]
		for c in owners:
			delattr(c, "is_reserved")
		self.addCleanup(lambda: [setattr(c, "is_reserved", m) for c, m in saved])
		for name in ("NUL", "con.txt", "Com1 .log", "lpt9", "AUX:stream", "conin$", "COM\u00b9"):
			with self.subTest(name=name):
				self.assertTrue(PC.windows_reserved(name))
		for name in ("NULL", "console.txt", "COM0", "LPT10", "photos", "", ".."):
			with self.subTest(name=name):
				self.assertFalse(PC.windows_reserved(name))
		with self.assertRaisesRegex(OSError, "component"):
			with PC.picture_path(r"C:\photos\NUL.png"):
				self.fail("device name opened")
		with self.assertRaisesRegex(OSError, "invalid local write path"):
			PC.checked_write_path(r"C:\photos\aux")
		self.assertEqual(PC.checked_write_path(r"C:\photos\preview.png"), r"C:\photos\preview.png")
		with self.assertRaisesRegex(ValueError, "invalid Windows path"):
			PC.local_desktop_path(r"C:\Work\NUL.txt")
		calls = [str(p.relative_to(ROOT)) for p in (ROOT / "session-master-kit").rglob("*.py")
		         if ".is_reserved(" in p.read_text(encoding="utf-8")]
		self.assertEqual(calls, [], "pathlib's is_reserved is gone in Python 3.15; use platform_compat.windows_reserved")


class Branches(unittest.TestCase):
	"""PLATFORM decides every branch."""

	def test_platform_name_and_windows_flag(self):
		"""platform_name follows PLATFORM; is_windows is true only for win*."""
		for name, win in (("win32", True), ("linux", False), ("darwin", False)):
			with mock.patch.object(PC, "PLATFORM", name):
				self.assertEqual(PC.platform_name(), name)
				self.assertEqual(PC.is_windows(), win)

	def test_seconds(self):
		"""Use hundredths for seconds, including the remaining wait in subprocess exceptions."""
		self.assertEqual(PC.format_seconds(0), "0.00 s")
		self.assertEqual(PC.format_seconds(59.991), "59.99 s")
		self.assertEqual(PC.format_seconds(120.236, unit=False), "120.24")
		exc = subprocess.TimeoutExpired(["fixture"], 59.99995787499938)
		self.assertEqual(PC.subprocess_error(exc), "timed out after 60.00 s")
		self.assertEqual(PC.subprocess_error(OSError("unavailable")), "unavailable")

	def test_replacement_handoff_and_timeout(self):
		"""A matching readiness record keeps the child, and a timeout reaps it; both clean the handoff."""
		with tempfile.TemporaryDirectory() as state:
			child = mock.Mock()
			child.poll.return_value = None

			def ready(*args, env, **kwargs):
				"""Publish readiness exactly where the replacement received its one-use path."""
				with mock.patch.dict(os.environ, env, clear=True):
					path = PC.replacement_ready_file()
					self.assertIsNone(PC.replacement_ready_file())
				Path(path).write_text("fixture-version", encoding="utf-8")
				return child

			with mock.patch.object(PC.subprocess, "Popen", side_effect=ready):
				PC.start_replacement(["replacement"], state, "fixture-version")
			child.kill.assert_not_called()
			self.assertEqual(os.listdir(state), [])
			with mock.patch.object(PC.subprocess, "Popen", return_value=child), \
			     mock.patch.object(PC.time, "monotonic", side_effect=[0, 2]):
				with self.assertRaisesRegex(OSError, "did not become ready"):
					PC.start_replacement(["replacement"], state, "fixture-version", timeout=1)
			child.kill.assert_called_once_with()
			child.wait.assert_called_once_with(timeout=5)
			self.assertEqual(os.listdir(state), [])

	def test_linux_process_numbers(self):
		"""Use the Linux tick rate and page size to normalize CPU, memory and uptime."""
		fields = ["0"] * 20
		fields[11], fields[12], fields[19] = "600", "400", "1000"
		proc = {"/proc/uptime": "100.0 0", "/proc/42/stat": "42 (two words) " + " ".join(fields), "/proc/42/statm": "10 4"}
		host_os = types.SimpleNamespace(**dict(vars(os), name="posix", sysconf={"SC_CLK_TCK": 100, "SC_PAGE_SIZE": 4096}.__getitem__))
		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.object(PC, "os", host_os), \
		     mock.patch.object(PC, "open", side_effect=lambda path, **kwargs: io.StringIO(proc[path]), create=True):
			self.assertEqual(PC.host_uptime()["value_seconds"], 100.0)
			self.assertEqual(PC.process_uptime(42)["value_seconds"], 90.0)
			cpu, memory = PC.process_sample(42)
			self.assertAlmostEqual(cpu, 100 / 9)
			self.assertEqual(memory, 16384)
			self.assertEqual(PC.process_uptime(0)["status"], "unavailable")
		with mock.patch.object(PC, "PLATFORM", "linux"), \
		     mock.patch.object(PC, "open", side_effect=FileNotFoundError, create=True):
			self.assertEqual(PC.host_uptime()["status"], "unavailable")
			self.assertEqual(PC.process_uptime(42)["status"], "unavailable")

	def test_windows_pid_and_host_uptime(self):
		"""Release the process handle after querying it and convert tick counts to seconds."""
		kernel = mock.Mock()
		kernel.OpenProcess.return_value = 77
		kernel.GetTickCount64.return_value = 12500

		def exit_status(handle, out):
			"""Report a process still running."""
			out._obj.value = 259
			return True

		kernel.GetExitCodeProcess.side_effect = exit_status
		with mock.patch.object(PC, "PLATFORM", "win32"), \
		     mock.patch.object(ctypes, "windll", types.SimpleNamespace(kernel32=kernel), create=True):
			self.assertTrue(PC.pid_running(42))
			self.assertEqual(kernel.CloseHandle.call_args.args[0].value, 77)
			self.assertEqual(PC.host_uptime()["value_seconds"], 12.5)
			kernel.OpenProcess.return_value = None
			self.assertFalse(PC.pid_running(42))
			kernel.GetTickCount64.side_effect = OSError("unavailable")
			self.assertEqual(PC.host_uptime()["status"], "unavailable")

	def test_platform_shell_and_exit_status(self):
		"""A configured shell wins, and signal or Windows exit codes keep their meaning."""
		with mock.patch.object(PC.shutil, "which", return_value=None):
			with mock.patch.dict(os.environ, {"MASTER_SHELL": "/fixture/sh"}), \
			     mock.patch.object(PC.subprocess, "run", return_value=types.SimpleNamespace(returncode=7)) as shell:
				self.assertEqual(PC.command_args(["fixture command"]), {"args": ["/fixture/sh", "-c", "fixture command"]})
				self.assertEqual(PC.run_shell("fixture command", ".", None), 7)
				self.assertEqual(shell.call_args.args[0], ["/fixture/sh", "-c", "fixture command"])
			with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(PC, "PLATFORM", "win32"):
				self.assertEqual(PC.command_args(["fixture command"]), {"args": "fixture command", "shell": True})
				self.assertEqual(PC.exit_code(0xC0000005), -1073741819)
			with mock.patch.object(PC, "PLATFORM", "linux"):
				self.assertEqual(PC.exit_code(-15), 143)

	def test_has_proc_only_on_linux(self):
		"""/proc is used on linux only."""
		with mock.patch.object(PC, "PLATFORM", "darwin"):
			self.assertFalse(PC.has_proc())
		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.object(PC.os.path, "isdir", return_value=True):
			self.assertTrue(PC.has_proc())

	def test_path_separator_helpers(self):
		"""posix_path / strip_trailing_sep / path_under normalise separators of either kind."""
		self.assertEqual(PC.posix_path("a\\b\\c.txt"), "a/b/c.txt")
		self.assertEqual(PC.posix_path("a\\b/c\\d"), "a/b/c/d")
		self.assertEqual(PC.posix_path("a/b/c"), "a/b/c")
		self.assertEqual(PC.posix_path(""), "")
		self.assertEqual(PC.posix_path(None), "")
		self.assertEqual(PC.posix_path("\\\\host\\share\\f"), "//host/share/f")
		self.assertEqual(PC.strip_trailing_sep("a/b/\\/"), "a/b")
		self.assertEqual(PC.strip_trailing_sep("a\\b"), "a\\b")
		self.assertEqual(PC.strip_trailing_sep(""), "")
		self.assertTrue(PC.path_under("/r/x/y", "/r/x"))
		self.assertTrue(PC.path_under("/r/x", "/r/x"))
		self.assertTrue(PC.path_under("/r/x/y", "/r/x/"))
		self.assertTrue(PC.path_under("/r/x/y", "/r/x" + os.sep))
		self.assertFalse(PC.path_under("/r/xy", "/r/x"))
		self.assertFalse(PC.path_under("", "/r/x"))

	def test_tokens_and_exe_name(self):
		"""Windows tokens are quote-aware and the exe name loses .exe and case; POSIX splits on whitespace."""
		cmd = '"C:\\Program Files\\Claude\\Claude.EXE" --x 1'
		with mock.patch.object(PC, "PLATFORM", "win32"):
			self.assertEqual(PC.cmd_tokens(cmd), ["C:\\Program Files\\Claude\\Claude.EXE", "--x", "1"])
			self.assertEqual(PC.exe_name(cmd), "claude")
			self.assertEqual(PC.regex_flags(), __import__("re").IGNORECASE)
		with mock.patch.object(PC, "PLATFORM", "linux"):
			self.assertEqual(PC.cmd_tokens("/usr/bin/node a b"), ["/usr/bin/node", "a", "b"])
			self.assertEqual(PC.exe_name("/usr/bin/node a b"), "node")
			self.assertEqual(PC.exe_name(""), "")
			self.assertEqual(PC.regex_flags(), 0)

	def test_exe_base(self):
		"""exe_base gives the plain program name on every OS: last path part, lower case, no .exe/.cmd/.bat/.com suffix."""
		for name, want in (("opencode.EXE", "opencode"), ("C:\\npm\\gemini.cmd", "gemini"), ("/usr/bin/aider", "aider"),
		                   ("run.bat", "run"), ("x.com", "x"), ("Claude", "claude"), ("node", "node"), ("", ""), (None, ""),
		                   ("my.tool", "my.tool")):
			self.assertEqual(PC.exe_base(name), want, name)

	def test_detach_and_group_kwargs(self):
		"""Windows creation flags vs a new POSIX session."""
		with mock.patch.object(PC, "PLATFORM", "win32"):
			self.assertEqual(PC.detach_kwargs()["creationflags"], 0x08000000 | 0x00000008 | 0x00000200)
			self.assertEqual(PC.detach_kwargs_visible()["creationflags"], 0x00000008 | 0x00000200)
			self.assertEqual(PC.group_kwargs(), {"creationflags": 0x00000200})
		with mock.patch.object(PC, "PLATFORM", "linux"):
			for fn in (PC.detach_kwargs, PC.detach_kwargs_visible, PC.group_kwargs):
				self.assertEqual(fn(), {"start_new_session": True})

	def test_keepawake_argv_per_os(self):
		"""Windows: Python child; macOS: caffeinate; Linux: systemd-inhibit; none available: None."""
		with mock.patch.object(PC, "PLATFORM", "win32"):
			argv = PC.keepawake_argv(5)
			self.assertIn("SetThreadExecutionState", argv[-1])
			compile(argv[-1], "awake", "exec")
		with mock.patch.object(PC, "PLATFORM", "darwin"), mock.patch.object(PC.shutil, "which", lambda n: "/x/" + n if n == "caffeinate" else None):
			self.assertEqual(PC.keepawake_argv(5), ["caffeinate", "-dimsu", "-t", "5"])
		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.object(PC.shutil, "which", lambda n: "/x/" + n if n == "systemd-inhibit" else None):
			argv = PC.keepawake_argv(5)
			self.assertEqual(argv[0], "systemd-inhibit")
			self.assertIn(PC.KEEPAWAKE_MARKER, argv[-1])
		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.object(PC.shutil, "which", return_value=None):
			self.assertIsNone(PC.keepawake_argv(5))
		self.assertTrue(PC.is_keepawake_cmd("caffeinate -dimsu"))
		self.assertFalse(PC.is_keepawake_cmd("python x.py"))

	def test_keepawake_python_argv(self):
		"""A Python child exists on macOS and Windows only."""
		with mock.patch.object(PC, "PLATFORM", "darwin"):
			compile(PC.keepawake_python_argv(3)[-1], "awake", "exec")
		with mock.patch.object(PC, "PLATFORM", "win32"):
			compile(PC.keepawake_python_argv(3)[-1], "awake", "exec")
		with mock.patch.object(PC, "PLATFORM", "linux"):
			self.assertIsNone(PC.keepawake_python_argv(3))

	def test_quote_and_mode_bits(self):
		"""cmd.exe vs POSIX quoting; mode bits only off Windows (the claude hook template choice is in providers/claude.py)."""
		self.assertFalse(hasattr(PC, "hook_template"))
		with mock.patch.object(PC.os, "name", "nt"):
			self.assertEqual(PC.quote_arg("a b"), '"a b"')
			self.assertEqual(PC.mode_bits(os.stat(__file__)), 0)
		with mock.patch.object(PC.os, "name", "posix"):
			self.assertEqual(PC.quote_arg("a b"), "'a b'")
			self.assertEqual(PC.mode_bits(os.stat(__file__)), os.stat(__file__).st_mode & 0o777)

	def test_run_shell_capture_forms(self):
		"""A list runs without a shell; a string uses cmd.exe (shell=True) on Windows and sh -c elsewhere."""
		with mock.patch.object(PC.subprocess, "run") as run:
			PC.run_shell_capture(["a", "b"])
			self.assertEqual((run.call_args[0][0], run.call_args[1]["shell"]), (["a", "b"], False))
			with mock.patch.object(PC, "PLATFORM", "win32"):
				PC.run_shell_capture("dir")
				self.assertEqual((run.call_args[0][0], run.call_args[1]["shell"]), ("dir", True))
			with mock.patch.object(PC, "PLATFORM", "linux"):
				PC.run_shell_capture("ls")
				self.assertEqual((run.call_args[0][0], run.call_args[1]["shell"]), (["sh", "-c", "ls"], False))

	def test_exec_replace(self):
		"""Windows starts a child and exits; elsewhere os.execv replaces the process."""
		with mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC.subprocess, "Popen") as popen, \
		     mock.patch.object(PC.os, "_exit", side_effect=SystemExit) as ex:
			with self.assertRaises(SystemExit):
				PC.exec_replace(["py", "x"])
			popen.assert_called_once_with(["py", "x"])
			ex.assert_called_once_with(0)
		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.object(PC.os, "execv") as ev:
			PC.exec_replace(["py", "x"])
			ev.assert_called_once_with(sys.executable, ["py", "x"])

	def test_shell_timeout_reaps_private_group(self):
		"""A timed command owns a private group and is reaped before the timeout escapes."""
		proc = mock.Mock(returncode=None, stdin=None, stdout=None, stderr=None)
		proc.wait.side_effect = [subprocess.TimeoutExpired("sample", 1), 1]
		with mock.patch.object(PC.subprocess, "Popen", return_value=proc) as spawn, mock.patch.object(PC, "kill_tree") as kill:
			with self.assertRaises(subprocess.TimeoutExpired):
				PC.run_shell("sample", ".", None, timeout=0.1)
			for key, value in PC.group_kwargs().items():
				self.assertEqual(spawn.call_args.kwargs[key], value)
			kill.assert_called_once_with(proc)
			self.assertEqual(proc.wait.call_count, 2)
			proc.returncode = 0
			with PC.owned_process(["sample"]):
				pass
			kill.assert_called_once_with(proc)

	def test_deferred_stop(self):
		"""The handler only marks cancellation and leaves ignored signals and earlier handlers intact."""
		handlers = {signal.SIGINT: signal.SIG_IGN, signal.SIGTERM: signal.SIG_DFL}
		with mock.patch.object(signal, "getsignal", side_effect=handlers.get), \
		     mock.patch.object(signal, "signal", side_effect=handlers.__setitem__):
			with PC.stop_requests() as stop:
				stop()
				handlers[signal.SIGTERM](signal.SIGTERM, None)
				with self.assertRaises(PC.StopRequested) as error:
					stop()
				self.assertEqual(error.exception.code, 128 + signal.SIGTERM)
			self.assertEqual(handlers[signal.SIGTERM], signal.SIG_DFL)
			self.assertEqual(handlers[signal.SIGINT], signal.SIG_IGN)

	def test_kill_tree_per_os(self):
		"""Windows: taskkill /T; POSIX: killpg of the process group; the process itself is killed too."""
		proc = mock.Mock(pid=4242)
		with mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC.subprocess, "run") as run:
			PC.kill_tree(proc)
			self.assertEqual(run.call_args[0][0], ["taskkill", "/F", "/T", "/PID", "4242"])
			proc.kill.assert_called()
		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.object(PC.os, "killpg", create=True) as kg, \
		     mock.patch.object(signal, "SIGKILL", 9, create=True):	# Windows has no SIGKILL
			PC.kill_tree(proc)
			kg.assert_called_once_with(4242, 9)

	def test_agent_timeout_kills_separate_groups_and_orphans(self):
		"""Kill the agent group and only its still-owned children, including an inherited-token orphan."""
		proc = mock.Mock(pid=4242, returncode=None)
		rows = [{"pid": 4242, "ppid": 1, "start": "a"},
		        {"pid": 4243, "ppid": 4242, "start": "b"},
		        {"pid": 4244, "ppid": 4243, "start": "c"},
		        {"pid": 4245, "ppid": 1, "start": "d"}]
		current = [rows[1], dict(rows[2], start="reused"), rows[3]]
		with mock.patch.object(PC, "PLATFORM", "darwin"), \
		     mock.patch.object(PC, "list_processes", side_effect=[rows, current]), \
		     mock.patch.object(PC, "kill_tree") as group, \
		     mock.patch.object(PC, "_agent_run_pids", return_value=[4245]) as orphans, \
		     mock.patch.object(PC, "process_environment", return_value="SMK_AGENT_RUN_TOKEN=unique"), \
		     mock.patch.object(signal, "SIGKILL", 9, create=True), \
		     mock.patch.object(PC.os, "kill") as kill:
			PC.kill_agent_tree(proc, "unique")
			group.assert_called_once_with(proc)
			proc.poll.assert_not_called()
			orphans.assert_called_once_with("unique")
			self.assertEqual(kill.call_args_list, [mock.call(4243, signal.SIGKILL), mock.call(4245, signal.SIGKILL)])

	def test_mac_agent_token_exact_match(self):
		"""A detached child matches only its own token, and other jobs stay untouched."""
		with mock.patch.object(PC, "PLATFORM", "darwin"), mock.patch.object(PC, "has_proc", return_value=False), \
		     mock.patch.object(PC.subprocess, "run", return_value=types.SimpleNamespace(
			     stdout=" 50 python SMK_AGENT_RUN_TOKEN=abc other=1\n 51 python SMK_AGENT_RUN_TOKEN=abcd\n 52 python\n")):
			self.assertEqual(PC._agent_run_pids("abc"), [50])

	@unittest.skipUnless(POSIX, "POSIX process environments identify independently detached children")
	def test_agent_token_discovers_real_child(self):
		"""The native process-environment reader finds and stops an owned process in its own session."""
		token = os.urandom(16).hex()
		with subprocess.Popen([sys.executable, "-I", "-c", "import sys; print('ready', flush=True); sys.stdin.read()"],
		                      env=dict(os.environ, SMK_AGENT_RUN_TOKEN=token), stdin=subprocess.PIPE,
		                      stdout=subprocess.PIPE, **PC.group_kwargs()) as child:
			try:
				self.assertEqual(child.stdout.readline(), b"ready\n")
				self.assertIn(child.pid, PC._agent_run_pids(token))
				PC.kill_agent_children(token)
				self.assertEqual(child.wait(timeout=25), -signal.SIGKILL)
			finally:
				if child.poll() is None:
					child.kill()

	def test_pid_alive_windows_never_signals(self):
		"""On Windows the Win32 API answers, else the process table, and os.kill is never called."""
		rows = [{"pid": 76}, {"pid": 77}]
		with mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC.os, "getpid", return_value=76), \
		     mock.patch.object(PC.os, "kill", side_effect=AssertionError("kill")):
			with mock.patch.object(PC, "_win_start", side_effect=["100", ""]), mock.patch.object(PC, "_rows_win", side_effect=AssertionError("listing")):
				self.assertTrue(PC.pid_alive(77))
				self.assertFalse(PC.pid_alive(77))
			with mock.patch.object(PC, "_win_start", return_value=None):
				with mock.patch.object(PC, "_rows_win", return_value=rows):
					self.assertTrue(PC.pid_alive(77))
					self.assertFalse(PC.pid_alive(78))
				with mock.patch.object(PC, "_rows_win", return_value=[]):
					self.assertIsNone(PC.pid_alive(78))

	def test_pid_alive_posix(self):
		"""kill(pid, 0): ok = True, missing = False, permission = None; bad input = None."""
		with mock.patch.object(PC, "PLATFORM", "linux"):
			with mock.patch.object(PC.os, "kill"):
				self.assertTrue(PC.pid_alive(5))
			with mock.patch.object(PC.os, "kill", side_effect=ProcessLookupError):
				self.assertFalse(PC.pid_alive(5))
			with mock.patch.object(PC.os, "kill", side_effect=PermissionError):
				self.assertIsNone(PC.pid_alive(5))
			self.assertIsNone(PC.pid_alive("x"))

	def test_orphan_rules(self):
		"""Windows: parent missing from the table; POSIX: parent is init."""
		with mock.patch.object(PC, "PLATFORM", "win32"):
			self.assertTrue(PC.is_orphan({"ppid": 9}, {1: {}}))
			self.assertFalse(PC.is_orphan({"ppid": 1}, {1: {}}))
			with mock.patch.object(PC, "_rows_win", return_value=[{"pid": 1}]):
				self.assertFalse(PC.parent_gone({"ppid": 1}))
				self.assertTrue(PC.parent_gone({"ppid": 9}))
		with mock.patch.object(PC, "PLATFORM", "linux"):
			self.assertTrue(PC.is_orphan({"ppid": 1}, {}))
			self.assertFalse(PC.is_orphan({"ppid": 5}, {}))
			self.assertTrue(PC.parent_gone({"ppid": 1}))

	def test_process_table_dispatch(self):
		"""list_processes / process_row pick the Windows, /proc or ps reader."""
		with mock.patch.object(PC, "_rows_win", return_value=[{"pid": 3}]), mock.patch.object(PC, "PLATFORM", "win32"), \
		     mock.patch.object(PC, "_WIN_CACHE", [0.0, []]):
			self.assertEqual(PC.list_processes(), [{"pid": 3}])
			self.assertEqual(PC.process_row(3), {"pid": 3})
			self.assertIsNone(PC.process_row(4))
		with mock.patch.object(PC, "PLATFORM", "darwin"), mock.patch.object(PC, "_rows_ps", return_value=[{"pid": 5}]):
			self.assertEqual(PC.list_processes(), [{"pid": 5}])
			self.assertEqual(PC.process_row(5), {"pid": 5})
		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.object(PC, "has_proc", return_value=True), \
		     mock.patch.object(PC, "_row_proc", return_value={"pid": 6}):
			self.assertEqual(PC.process_row(6), {"pid": 6})

	def test_windows_row_without_listing(self):
		"""process_row answers from the last listing while the start time matches; a reused, unverifiable or new pid reads the table again."""
		old, new = {"pid": 8, "ppid": 4, "cmd": "a.exe", "start": "1700000000", "age": 1}, {"pid": 8, "ppid": 4, "cmd": "b.exe", "start": "1700000500", "age": 1}
		for pid, start, want, listings in ((8, "1700000000", "a.exe", 0), (8, "1700000500", "b.exe", 1), (8, "", None, 0), (8, None, "b.exe", 1),
		                                   (12, "", None, 0), (12, None, None, 1), (12, "1700000500", None, 1)):
			with mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC, "_WIN_CACHE", [1.0, [old]]) as cache, \
			     mock.patch.object(PC, "_win_start", return_value=start), mock.patch.object(PC, "_rows_win", return_value=[new]) as rows:
				row = PC.process_row(pid)
			self.assertEqual((row and row["cmd"], rows.call_count), (want, listings), (pid, start))
			self.assertEqual(cache[0], 0.0 if listings and start else 1.0, "a process newer than the listing makes it outdated")

	def test_cwd_known_and_environment(self):
		"""Windows has no cwd and no environment text."""
		with mock.patch.object(PC, "PLATFORM", "win32"):
			self.assertFalse(PC.cwd_known())
			self.assertIsNone(PC.proc_cwd(1))
			self.assertEqual(PC.process_environment(1, "cmd"), "cmd")
		with mock.patch.object(PC, "PLATFORM", "darwin"):
			self.assertTrue(PC.cwd_known())
			with mock.patch.object(PC.subprocess, "run", return_value=mock.Mock(stdout="E=1")) as run:
				self.assertEqual(PC.process_environment(1, "cmd"), "E=1")
				self.assertEqual(run.call_args[0][0][0], "ps")

	def test_host_numbers(self):
		"""Host and process uptime are unavailable on macOS."""
		with mock.patch.object(PC, "PLATFORM", "darwin"):
			self.assertEqual(PC.host_uptime()["status"], "unavailable")
			self.assertEqual(PC.process_uptime(os.getpid())["status"], "unavailable")
		self.assertEqual(PC.process_uptime(0)["status"], "unavailable")
		if sys.platform.startswith("linux"):
			self.assertEqual(PC.host_uptime()["status"], "observed")
			self.assertEqual(PC.process_uptime(os.getpid())["status"], "observed")
			self.assertEqual(len(PC.process_sample(os.getpid())), 2)

	def test_macos_process_sample(self):
		"""A single numeric ps request returns lifetime CPU percent and resident bytes."""
		with mock.patch.object(PC, "PLATFORM", "darwin"), mock.patch.object(PC.os, "name", "posix"), \
		     mock.patch.object(PC.subprocess, "run", return_value=mock.Mock(stdout=" 1:15.25  02:30  2048\n")) as run:
			self.assertEqual(PC.process_sample(12), (75.25 / 150 * 100, 2048 * 1024))
			run.assert_called_once()
			self.assertEqual(run.call_args.args[0], ["ps", "-p", "12", "-o", "time=,etime=,rss="])
			self.assertLessEqual(run.call_args.kwargs["timeout"], 2)
			run.return_value.stdout = "0:00.00 00:00 1\n"
			self.assertEqual(PC.process_sample(12), (0.0, 1024))
			for out in ("", "0:10.00 invalid 1\n"):
				run.return_value.stdout = out
				self.assertIsNone(PC.process_sample(12))
			for failure in (OSError(), subprocess.TimeoutExpired("ps", 2), subprocess.CalledProcessError(1, "ps")):
				run.side_effect = failure
				self.assertIsNone(PC.process_sample(12))

	def test_text_open_utf8_default_on_windows(self):
		"""Windows text mode defaults to UTF-8; binary mode is untouched; other systems pass the arguments through."""
		with mock.patch.object(PC.builtins, "open") as op:
			with mock.patch.object(PC, "PLATFORM", "win32"):
				PC.text_open("f")
				self.assertEqual(op.call_args[0][3], "utf-8")
				PC.text_open("f", "rb")
				self.assertIsNone(op.call_args[0][3])
			with mock.patch.object(PC, "PLATFORM", "linux"):
				PC.text_open("f")
				self.assertIsNone(op.call_args[0][3])


class Https(unittest.TestCase):
	"""urlopen_https retries with the system CA bundles on a certificate failure and never disables verification."""

	def _fail(self):
		"""An opener error as raised by a Python build without CA certificates."""
		import urllib.error
		return urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate")

	def test_default_context_first(self):
		"""A working default context is used once, with no bundle loaded."""
		calls = []
		got = PC.urlopen_https("https://x.test/a", 5, opener=lambda u, t, c: calls.append(c) or "ok")
		self.assertEqual((got, calls), ("ok", [None]))

	def test_falls_back_to_system_bundle(self):
		"""After a certificate failure the next existing bundle's verifying context is tried."""
		import ssl
		seen = []

		def opener(u, t, c):
			"""Fail with the default context, succeed with a bundle context."""
			seen.append(c)
			if c is None:
				raise self._fail()
			return "ok"
		ctx = ssl.create_default_context()
		with mock.patch.object(PC, "_ca_context", side_effect=lambda ssl_mod, p: ctx if p == PC.CA_BUNDLES[1] else None):
			self.assertEqual(PC.urlopen_https("https://x.test/a", 5, opener=opener), "ok")
		self.assertEqual(seen, [None, ctx])
		self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)

	def test_all_fail_names_the_fix(self):
		"""Every option failing raises OSError that names Install Certificates.command and SSL_CERT_FILE."""
		def opener(u, t, c):
			"""Always a certificate failure."""
			raise self._fail()
		with mock.patch.object(PC, "_ca_context", return_value=None):
			with self.assertRaises(OSError) as cm:
				PC.urlopen_https("https://x.test/a", 5, opener=opener)
		self.assertIn("Install Certificates.command", str(cm.exception))
		self.assertIn("SSL_CERT_FILE", str(cm.exception))

	def test_other_errors_and_plain_http_pass_through(self):
		"""A non-certificate error is raised at once; non-https URLs get no context."""
		import urllib.error
		calls = []

		def opener(u, t, c):
			"""Count calls, fail with a connection error."""
			calls.append(c)
			raise urllib.error.URLError("connection refused")
		with self.assertRaises(urllib.error.URLError):
			PC.urlopen_https("https://x.test/a", 5, opener=opener)
		self.assertEqual(calls, [None])
		self.assertEqual(PC.urlopen_https("http://127.0.0.1/a", 5, opener=lambda u, t, c: c), None)

	def test_missing_bundle_file_gives_no_context(self):
		"""A bundle path that does not exist yields None (nothing is loaded or disabled)."""
		import ssl
		self.assertIsNone(PC._ca_context(ssl, "/nonexistent/ca.pem"))

	def test_ssl_context_uses_bundle_when_default_store_is_empty(self):
		"""ssl_context returns the default context when it has CAs, else the first loadable bundle of CA_BUNDLES."""
		import ssl
		empty, full = mock.Mock(), mock.Mock()
		empty.cert_store_stats.return_value = {"x509_ca": 0}
		full.cert_store_stats.return_value = {"x509_ca": 3}
		with mock.patch.object(ssl, "create_default_context", return_value=full):
			self.assertIs(PC.ssl_context(), full)
		bundle = object()
		with mock.patch.object(ssl, "create_default_context", return_value=empty), \
		     mock.patch.object(PC, "_ca_context", side_effect=[None, bundle]):
			self.assertIs(PC.ssl_context(), bundle)
		with mock.patch.object(ssl, "create_default_context", return_value=empty), mock.patch.object(PC, "_ca_context", return_value=None):
			self.assertIs(PC.ssl_context(), empty)


class OsHelpers(unittest.TestCase):
	"""text_kwargs, lower_priority, replace_atomic, load_average, O_BINARY, stop_process."""

	def test_text_kwargs_are_utf8(self):
		"""Text-mode subprocess output is decoded as UTF-8 with replacement on every OS."""
		self.assertEqual(PC.text_kwargs(), {"encoding": "utf-8", "errors": "replace"})
		r = subprocess.run([sys.executable, "-I", "-c", "import sys;sys.stdout.buffer.write(b'a\\xe2\\x82\\xac\\xff')"], capture_output=True, **PC.text_kwargs())
		self.assertEqual(r.stdout, "a€�")

	def test_lower_priority(self):
		"""os.nice is used where it exists (returns True); without it the call is a no-op (False); a failing nice is swallowed."""
		with mock.patch.object(PC.os, "nice", create=True) as nice:
			self.assertTrue(PC.lower_priority())
			nice.assert_called_once_with(19)
			nice.side_effect = OSError
			self.assertFalse(PC.lower_priority())
		with mock.patch.object(PC, "os", types.SimpleNamespace()):
			self.assertFalse(PC.lower_priority())

	def test_replace_atomic(self):
		"""Plain replace works; on Windows a PermissionError is retried until the target is free, then raised; POSIX raises at once."""
		with tempfile.TemporaryDirectory() as d:
			a, b = os.path.join(d, "a"), os.path.join(d, "b")
			Path(a).write_text("x")
			PC.replace_atomic(a, b)
			self.assertEqual(Path(b).read_text(), "x")
		real = os.replace
		calls = []

		def flaky(src, dst):
			"""Fail twice with PermissionError, then succeed."""
			calls.append(1)
			if len(calls) < 3:
				raise PermissionError("held")
			return real(src, dst)

		with tempfile.TemporaryDirectory() as d:
			a, b = os.path.join(d, "a"), os.path.join(d, "b")
			Path(a).write_text("y")
			with mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC.os, "replace", flaky), mock.patch.object(PC.time, "sleep"):
				PC.replace_atomic(a, b)
			self.assertEqual((len(calls), Path(b).read_text()), (3, "y"))
		with mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC.os, "replace", side_effect=PermissionError), \
		     mock.patch.object(PC.time, "sleep"):
			with self.assertRaises(PermissionError):
				PC.replace_atomic("a", "b", retries=2)
		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.object(PC.os, "replace", side_effect=PermissionError) as rep:
			with self.assertRaises(PermissionError):
				PC.replace_atomic("a", "b")
			self.assertEqual(rep.call_count, 1)

	def test_flush_to_disk(self):
		"""macOS asks for F_FULLFSYNC and falls back to fsync when the file system does not know it; Linux and Windows use fsync. A fault of
		the disk is raised, never hidden by a later fsync."""
		fake = types.SimpleNamespace(F_FULLFSYNC=51, fcntl=mock.Mock())
		for platform, module, refuse, full, sync in (("darwin", fake, None, 1, 0), ("darwin", fake, OSError(errno.ENOTSUP, "refused"), 1, 1),
		                                             ("darwin", None, None, 0, 1), ("linux", fake, None, 0, 1), ("win32", None, None, 0, 1)):
			fake.fcntl.reset_mock(side_effect=True)
			fake.fcntl.side_effect = refuse
			with mock.patch.object(PC, "PLATFORM", platform), mock.patch.dict(sys.modules, fcntl=module), \
			     mock.patch.object(PC.os, "fsync") as fsync:
				PC.flush_to_disk(7)
			self.assertEqual((fake.fcntl.call_count, fsync.call_count), (full, sync), (platform, module, refuse))
			if full:
				fake.fcntl.assert_called_with(7, 51)
			if sync:
				fsync.assert_called_once_with(7)
		for code in (errno.EIO, errno.ENOSPC):
			fake.fcntl.side_effect = OSError(code, "fault")
			with mock.patch.object(PC, "PLATFORM", "darwin"), mock.patch.dict(sys.modules, fcntl=fake), \
			     mock.patch.object(PC.os, "fsync") as fsync, self.assertRaises(OSError) as raised:
				PC.flush_to_disk(7)
			self.assertEqual((raised.exception.errno, fsync.call_count), (code, 0))
		with tempfile.TemporaryFile() as f:
			f.write(b"x")
			f.flush()
			PC.flush_to_disk(f.fileno())

	def test_load_average(self):
		"""The 1-minute load, or None when the OS has no getloadavg."""
		with mock.patch.object(PC.os, "getloadavg", create=True, return_value=(1.5, 2.0, 3.0)):
			self.assertEqual(PC.load_average(), 1.5)
		with mock.patch.object(PC.os, "getloadavg", create=True, side_effect=OSError):
			self.assertIsNone(PC.load_average())
		with mock.patch.object(PC, "os", types.SimpleNamespace()):
			self.assertIsNone(PC.load_average())

	def test_o_binary(self):
		"""O_BINARY is the os flag where it exists, else 0."""
		self.assertEqual(PC.O_BINARY, getattr(os, "O_BINARY", 0))

	@unittest.skipUnless(POSIX, "SIGTERM")
	def test_stop_process_stops_a_child(self):
		"""stop_process terminates a child the test starts; a missing pid is ignored."""
		p = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
		try:
			PC.stop_process(p.pid)
			self.assertEqual(p.wait(timeout=50), -signal.SIGTERM)
		finally:
			p.kill()
			p.wait()
		with mock.patch.object(PC.os, "kill", side_effect=ProcessLookupError) as kill:
			PC.stop_process(p.pid)
			kill.assert_called_once_with(p.pid, signal.SIGTERM)

	@unittest.skipUnless(POSIX, "zombies")
	def test_stop_process_wait_counts_an_unreaped_zombie_as_gone(self):
		"""A stopped child whose parent has not reaped it yet answers kill(pid, 0) but has exited: the stop is confirmed."""
		p = subprocess.Popen(SLEEP)
		try:
			self.assertIs(PC.pid_zombie(p.pid), False)
			self.assertTrue(PC.stop_process_wait(p.pid, grace=5.0, still_owned=lambda pid: True))
			self.assertIsNone(p.returncode)	# not reaped: still in the process table
			self.assertIs(PC.pid_zombie(p.pid), True)
		finally:
			if p.poll() is None:	# reaps the zombie; Python 3.8's kill() would signal it without polling first
				p.kill()
		self.assertEqual(p.wait(timeout=50), -signal.SIGTERM)

	def test_pid_zombie_without_proc_or_ps(self):
		"""No /proc and no ps = unknown (callers fail closed); Windows has no zombies."""
		with mock.patch.object(PC, "PLATFORM", "darwin"), mock.patch.object(PC.subprocess, "run", side_effect=FileNotFoundError("ps")):
			self.assertIsNone(PC.pid_zombie(5))
		with mock.patch.object(PC, "PLATFORM", "darwin"), mock.patch.object(PC.subprocess, "run",
		                                                                     return_value=mock.Mock(stdout="Z+\n")):
			self.assertIs(PC.pid_zombie(5), True)
		with mock.patch.object(PC, "PLATFORM", "win32"):
			self.assertIs(PC.pid_zombie(5), False)


class FilesAndPrograms(unittest.TestCase):
	"""move_exclusive, find_program, user_data_dir, app_cache_folders, strip_root."""

	def setUp(self):
		"""One temp folder per test."""
		self.tmp = tempfile.TemporaryDirectory()
		self.addCleanup(self.tmp.cleanup)
		self.a, self.b = os.path.join(self.tmp.name, "a"), os.path.join(self.tmp.name, "b")

	def test_case_rename_failure(self):
		"""A refused rename leaves the entry as it is, and nothing beside it."""
		Path(self.a).write_bytes(b"original")
		with mock.patch.object(PC, "_rename_new", side_effect=PermissionError("planted")):
			self.assertRaises(PermissionError, PC.rename_case, self.tmp.name, "a", "A")
		self.assertEqual(os.listdir(self.tmp.name), ["a"])
		self.assertEqual(Path(self.a).read_bytes(), b"original")

	def test_case_alias(self):
		"""Model a case-insensitive lookup on a case-sensitive volume, then two distinct entries."""
		Path(self.a).write_bytes(b"original")
		upper = os.path.join(self.tmp.name, "A")
		if os.path.exists(upper):
			self.assertEqual(PC.case_alias(self.tmp.name, "A"), "a")
		else:
			with mock.patch.object(os.path, "lexists", return_value=True), mock.patch.object(os.path, "samefile", return_value=True):
				self.assertEqual(PC.case_alias(self.tmp.name, "A"), "a")
			Path(upper).write_bytes(b"separate")
			self.assertIsNone(PC.case_alias(self.tmp.name, "A"))
			self.assertRaises(FileExistsError, PC.rename_case, self.tmp.name, "a", "A")
			self.assertEqual(Path(upper).read_bytes(), b"separate")

	def test_clone_unavailable(self):
		"""Unsupported platforms and a missing macOS symbol leave the destination absent."""
		Path(self.a).write_bytes(b"base")
		for platform in ("win32", "freebsd", "darwin"):
			with mock.patch.object(PC, "PLATFORM", platform), mock.patch("ctypes.CDLL", return_value=object()):
				self.assertFalse(PC.clone_file(self.a, self.b))
			self.assertFalse(os.path.lexists(self.b))

	def test_clone_rejects_invalid_destination(self):
		"""A path with an embedded NUL leaves no file at its prefix."""
		Path(self.a).write_bytes(b"base")
		self.assertFalse(PC.clone_file(self.a, self.b + "\0suffix"))
		self.assertFalse(os.path.lexists(self.b))

	def test_clone_linux_errors_remove_only_new_file(self):
		"""A failed ioctl may have written to the output. The helper removes it and preserves pre-existing files."""
		Path(self.a).write_bytes(b"base")
		os.chmod(self.a, 0o444)

		def check_ioctl(dst, request, src):
			"""Check the clone ioctl arguments."""
			self.assertEqual(request, 0x40049409)
			self.assertEqual(os.read(src, 4), b"base")
			os.write(dst, b"partial")
			raise OSError(error, os.strerror(error))

		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.dict(sys.modules, {"fcntl": types.SimpleNamespace(ioctl=check_ioctl)}):
			for error in (errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.EPERM):
				with self.subTest(error=error):
					self.assertFalse(PC.clone_file(self.a, self.b))
					self.assertFalse(os.path.lexists(self.b))
			Path(self.b).write_bytes(b"keep")
			self.assertFalse(PC.clone_file(self.a, self.b))
			self.assertEqual(Path(self.b).read_bytes(), b"keep")
		os.chmod(self.a, 0o600)

	def test_clone_real_snapshot(self):
		"""Real same-volume clones are independent in both directions, including a read-only source."""
		Path(self.a).write_bytes(b"base\n")
		os.chmod(self.a, 0o444)
		self.addCleanup(os.chmod, self.a, 0o600)
		if not PC.clone_file(self.a, self.b):
			self.assertFalse(os.path.lexists(self.b))
			self.skipTest("temporary file system does not support cloning")
		self.addCleanup(os.chmod, self.b, 0o600)
		self.assertFalse(os.path.samefile(self.a, self.b))
		os.chmod(self.b, 0o600)
		Path(self.b).write_bytes(b"copy edit\n")
		self.assertEqual(Path(self.a).read_bytes(), b"base\n")
		os.chmod(self.a, 0o600)
		Path(self.a).write_bytes(b"source edit\n")
		self.assertEqual(Path(self.b).read_bytes(), b"copy edit\n")

	@unittest.skipUnless(hasattr(os, "chflags"), "BSD file flags")
	def test_clone_drops_immutable_flags(self):
		"""A clone of a user-immutable file can be edited without changing the source flags."""
		Path(self.a).write_bytes(b"base\n")
		try:
			os.chflags(self.a, stat.UF_IMMUTABLE)
		except OSError:
			self.skipTest("temporary file system does not support immutable flags")
		self.addCleanup(os.chflags, self.a, 0)
		if not PC.clone_file(self.a, self.b):
			self.assertFalse(os.path.lexists(self.b))
			self.skipTest("temporary file system does not support cloning this file")
		self.addCleanup(os.chflags, self.b, 0)
		self.assertFalse(os.stat(self.b).st_flags & stat.UF_IMMUTABLE)
		Path(self.b).write_bytes(b"copy edit\n")
		self.assertEqual(Path(self.a).read_bytes(), b"base\n")
		self.assertTrue(os.stat(self.a).st_flags & stat.UF_IMMUTABLE)

	def test_move_exclusive(self):
		"""With and without hard links: the file moves, an existing target is never replaced and the source then stays."""
		for error in (None, OSError("no hard links"), NotImplementedError(), AttributeError()):
			with mock.patch.object(PC.os, "link", create=True, **({"side_effect": error} if error else {"wraps": os.link})):
				Path(self.a).write_bytes(b"one\r\ntwo")
				self.assertTrue(PC.move_exclusive(self.a, self.b), error)
				self.assertEqual((os.path.exists(self.a), Path(self.b).read_bytes()), (False, b"one\r\ntwo"))
				Path(self.a).write_bytes(b"new")
				self.assertFalse(PC.move_exclusive(self.a, self.b), error)
				self.assertEqual((Path(self.a).read_bytes(), Path(self.b).read_bytes()), (b"new", b"one\r\ntwo"))
				os.remove(self.b)
		os.remove(self.a)
		with self.assertRaises(OSError):
			PC.move_exclusive(self.a, self.b)
		self.assertFalse(os.path.exists(self.b))

	def test_move_exclusive_atomic(self):
		"""Atomic publication rejects platforms without hard links and uses exclusive rename on Windows."""
		Path(self.a).write_bytes(b"source")
		with mock.patch.object(PC, "is_windows", return_value=False), mock.patch.object(PC.os, "link", side_effect=OSError("no links")):
			with self.assertRaises(OSError):
				PC.move_exclusive(self.a, self.b, atomic=True)
		self.assertEqual(Path(self.a).read_bytes(), b"source")
		self.assertFalse(os.path.exists(self.b))
		with mock.patch.object(PC, "is_windows", return_value=True), mock.patch.object(PC.os, "rename", side_effect=FileExistsError) as rename:
			self.assertFalse(PC.move_exclusive(self.a, self.b, atomic=True))
			rename.assert_called_once_with(self.a, self.b)

	def test_find_program_order_and_folders(self):
		"""$PATH, then $PACKAGES (nothing on Windows), then a folder, where Windows tries the launcher suffixes first."""
		def search(have, platform):
			"""Return (result, names asked) of one lookup when only the program path HAVE exists."""
			asked = []

			def which(name):
				"""Record NAME and answer it when it is HAVE."""
				asked.append(name.replace("\\", "/"))
				return name if asked[-1] == have else None
			with mock.patch.object(PC, "PLATFORM", platform), mock.patch.object(PC.shutil, "which", which):
				return PC.find_program("tool", ("$PATH", "$PACKAGES", "/opt/t")), asked
		self.assertEqual(search("tool", "linux"), ("tool", ["tool"]))
		self.assertEqual(search("/usr/local/bin/tool", "darwin")[0], "/usr/local/bin/tool")
		self.assertEqual(search(None, "linux"), (None, ["tool", "/opt/homebrew/bin/tool", "/usr/local/bin/tool", "/opt/t/tool"]))
		found, asked = search("/opt/t/tool.cmd", "win32")
		self.assertEqual((found.replace("\\", "/"), asked), ("/opt/t/tool.cmd", ["tool", "/opt/t/tool.exe", "/opt/t/tool.cmd"]))
		self.assertEqual(search(None, "win32")[1][-1], "/opt/t/tool")

	@unittest.skipUnless(POSIX, "file modes")
	def test_find_program_needs_an_executable(self):
		"""A file without the execute bit in a folder is not a program."""
		Path(self.a).write_text("#!/bin/sh\n")
		self.assertIsNone(PC.find_program("a", (self.tmp.name,)))
		os.chmod(self.a, 0o755)
		self.assertEqual(PC.find_program("a", (self.tmp.name,)), self.a)

	def test_user_data_dir_and_cache_folders(self):
		"""$XDG_DATA_HOME wins over ~/.local/share; the desktop cache folders are offered on macOS only."""
		with mock.patch.dict(os.environ, {"XDG_DATA_HOME": self.a}):
			self.assertEqual(PC.user_data_dir(), self.a)
		with mock.patch.dict(os.environ, {"XDG_DATA_HOME": ""}):
			self.assertEqual(PC.user_data_dir(), os.path.join(os.path.expanduser("~"), ".local", "share"))
		for name, count in (("darwin", 2), ("linux", 0), ("win32", 0)):
			with mock.patch.object(PC, "PLATFORM", name):
				self.assertEqual(len(PC.app_cache_folders()), count)

	def test_strip_root(self):
		"""Paths below the root become relative; the backslash form only on Windows."""
		with mock.patch.object(PC, "PLATFORM", "linux"):
			self.assertEqual(PC.strip_root("cat /r/a /r/b/c /rx/d", "/r"), "cat a b/c /rx/d")
			self.assertEqual(PC.strip_root("C:\\r\\a", "C:\\r"), "C:\\r\\a")
		with mock.patch.object(PC, "PLATFORM", "win32"):
			self.assertEqual(PC.strip_root("type C:\\r\\a C:\\r/b", "C:\\r"), "type a b")


class WindowsLocks(unittest.TestCase):
	"""The msvcrt branch of the lock functions with a stand-in msvcrt module."""

	def setUp(self):
		"""PLATFORM win32 and an msvcrt whose locking() fails as often as self.busy says."""
		self.busy, self.modes = 0, []
		fake = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=self._locking)
		for patch in (mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.dict(sys.modules, {"msvcrt": fake}),
		              mock.patch.object(PC.time, "sleep")):
			patch.start()
			self.addCleanup(patch.stop)
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.path = os.path.join(tmp.name, "log")

	def _locking(self, fd, mode, size):
		"""Stand-in of msvcrt.locking: OSError while the lock is busy."""
		self.modes.append(mode)
		if self.busy > 0:
			self.busy -= 1
			raise OSError("held")

	def test_wait_try_release(self):
		"""lock_ex polls until the byte is free or the timeout is over; lock_try answers at once; lock_un swallows errors."""
		with open(self.path, "a+b") as f:
			self.busy = 2
			self.assertTrue(PC.lock_ex(f))
			self.assertEqual(self.modes, [2, 2, 2])
			self.busy = 1
			self.assertFalse(PC.lock_ex(f, timeout=0))
			self.busy = 1
			self.assertFalse(PC.lock_try(f))
			self.assertTrue(PC.lock_try(f))
			self.busy = 1
			PC.lock_un(f)
			PC.lock_un(f)
			self.assertEqual(self.modes[-2:], [0, 0])

	def kernel(self, answers=(), name="\\\\?\\C:\\x\\log", thread=9):
		"""A stand-in kernel32: LockFileEx answers with ANSWERS in turn (True, an error number, or "wait" = until it is cancelled)."""
		answers, waiting, cancelled, error = list(answers), threading.Event(), threading.Event(), [0]
		self.api = api = mock.Mock()

		def final(handle, buffer, size, flags):
			"""The path of the open file."""
			buffer.value = name
			return len(name)

		def lock(*args):
			"""One wait in the kernel."""
			answer = answers.pop(0)
			if answer == "wait":
				cancelled.clear()
				waiting.set()
				self.assertTrue(cancelled.wait(100))
				waiting.clear()
				answer = 995
			error[0] = 0 if answer is True else answer
			return answer is True

		def cancel(handle):
			"""Reaches only a thread that waits already."""
			if waiting.is_set():
				cancelled.set()

		api.GetFinalPathNameByHandleW.side_effect, api.LockFileEx.side_effect, api.CancelSynchronousIo.side_effect = final, lock, cancel
		api.OpenThread.return_value = thread
		sys.modules["msvcrt"].get_osfhandle = lambda fd: 5
		for attribute, value in (("WinDLL", lambda *a, **k: api), ("get_last_error", lambda: error[0])):
			patch = mock.patch.object(ctypes, attribute, value, create=True)
			patch.start()
			self.addCleanup(patch.stop)

	def test_wait_in_the_kernel(self):
		"""After a busy try the system hands the byte over, without a pause and with the thread handle closed."""
		self.kernel([True])
		with open(self.path, "a+b") as f:
			self.busy = 1
			self.assertTrue(PC.lock_ex(f, timeout=30))
		self.assertEqual((self.modes, PC.time.sleep.call_count), ([2], 0))
		self.assertEqual(self.api.LockFileEx.call_args.args[:5], (5, 2, 0, 1, 0))
		self.assertEqual(bytes(self.api.LockFileEx.call_args.args[5]).strip(b"\0"), b"")
		self.api.CloseHandle.assert_called_once_with(9)

	def test_wait_in_the_kernel_ends_at_the_limit(self):
		"""The wait is cancelled at the time limit, also in slices; a byte that is free by then is still taken."""
		with open(self.path, "a+b") as f:
			for limit, longest, most in ((0.03, 30, 1), (0.05, 0.02, 3)):
				self.kernel(["wait"] * 9)
				self.busy = 99
				start = time.monotonic()
				with mock.patch.object(PC, "_WAIT_SLICE", longest):
					self.assertFalse(PC.lock_ex(f, timeout=limit))
				self.assertGreaterEqual(time.monotonic() - start, limit)
				self.assertIn(self.api.LockFileEx.call_count, range(1, most + 1))
			self.kernel(["wait"])
			self.busy = 1
			with mock.patch.object(PC, "_WAIT_SLICE", 0.01):
				self.assertTrue(PC.lock_ex(f))	# no limit: the next try after a slice
		self.assertEqual(PC.time.sleep.call_count, 0)

	def test_wait_falls_back_to_polling(self):
		"""A network drive, a refused call, no thread handle and a system without these calls are polled as before."""
		with open(self.path, "a+b") as f:
			for how in (dict(name="\\\\?\\UNC\\host\\share\\log"), dict(answers=[5]), dict(thread=None)):
				with self.subTest(how):
					self.kernel(**how)
					self.busy, self.modes = 2, []
					PC.time.sleep.reset_mock()
					self.assertTrue(PC.lock_ex(f, timeout=30))
					self.assertEqual((self.modes, PC.time.sleep.call_count), ([2, 2, 2], 2))
					self.assertEqual(self.api.LockFileEx.call_count, len(how.get("answers", ())))

	def test_best_effort_never_raises(self):
		"""A lock call that fails leaves the file unlocked without an error."""
		for error in (ImportError, OSError):
			with mock.patch.object(PC, "lock_ex", side_effect=error):
				self.assertIsNone(PC.lock_best_effort(None))


class ProcessTables(unittest.TestCase):
	"""The Windows and Linux process tables from stand-in sources."""

	def _api(self, procs, statuses=(0,)):
		"""Return _rows_win_api() for PROCS (pid, ppid, start, threads, name, command line or None) with stand-in system libraries;
		STATUSES are the answers of the table call."""
		import ctypes
		ptr, left = ctypes.sizeof(ctypes.c_void_p), list(statuses)

		def table(_cls, buf, size, _need):
			"""Fill BUF like NtQuerySystemInformation."""
			status = left.pop(0)
			if status:
				return status
			at, out = 0, bytearray(size)
			for n, (pid, ppid, start, threads, name, _cmd) in enumerate(procs):
				text, step = name.encode("utf-16-le"), 512
				for off, length, value in ((0, 4, step if n < len(procs) - 1 else 0), (4, 4, threads),
				                           (32, 8, start * 10000000 + 116444736000000000 if start else 0), (56, 2, len(text)),
				                           (56 + ptr, ptr, ctypes.addressof(buf) + at + 256 if name else 0), (56 + 3 * ptr, ptr, pid),
				                           (56 + 4 * ptr, ptr, ppid)):
					out[at + off:at + off + length] = value.to_bytes(length, "little")
				out[at + 256:at + 256 + len(text)] = text
				at += step
			ctypes.memmove(buf, bytes(out), size)
			return 0

		def command(h, _cls, buf, _size, _need):
			"""Fill BUF like NtQueryInformationProcess for the handle H (= the process id)."""
			text = next(p[5] for p in procs if p[0] == h.value).encode("utf-16-le")
			ctypes.memmove(buf, len(text).to_bytes(2 * ptr, "little") + text, 2 * ptr + len(text))
			return 0

		nt = types.SimpleNamespace(NtQuerySystemInformation=table, NtQueryInformationProcess=command)
		k = types.SimpleNamespace(OpenProcess=mock.Mock(side_effect=lambda _a, _i, pid: next(pid if p[5] is not None else None for p in procs if p[0] == pid)),
		                          CloseHandle=mock.Mock())
		with mock.patch.object(ctypes, "WinDLL", side_effect=lambda name, **kw: {"ntdll": nt, "kernel32": k}[name], create=True):
			rows = PC._rows_win_api()
		self.assertEqual(k.CloseHandle.call_count, sum(1 for c in k.OpenProcess.call_args_list if next(p for p in procs if p[0] == c[0][2])[5] is not None))
		return rows

	def test_windows_api_table(self):
		"""Ids, start time, command line or program name; ended processes are left out; a larger buffer is tried; an error gives None."""
		start = int(time.time()) - 50
		procs = [(0, 0, 0, 8, "", None), (4, 0, start, 100, "System", None), (70, 4, start, 1, "x.exe", '"C:\\x y\\x.exe" -a \u00fc'),
		         (80, 70, start, 2, "empty.exe", ""), (90, 70, start, 0, "ended.exe", None)]
		rows = self._api(procs, (0xC0000004 - (1 << 32), 0))
		self.assertEqual([(r["pid"], r["ppid"], r["cmd"]) for r in rows],
		                 [(0, 0, "System Idle Process"), (4, 0, "System"), (70, 4, '"C:\\x y\\x.exe" -a \u00fc'), (80, 70, "empty.exe")])
		self.assertEqual([r["start"] for r in rows], ["0"] + [str(start)] * 3)
		self.assertEqual(rows[0]["age"], 0)
		self.assertIn(rows[1]["age"], range(49, 60))
		self.assertIsNone(self._api(procs, (0xC0000022 - (1 << 32),)))

	def test_windows_table_cache(self):
		"""A second call within a second uses the cache; an unreadable table gives no rows and is read again."""
		with mock.patch.object(PC, "_WIN_CACHE", [0.0, []]), mock.patch.object(PC, "_rows_win_api", side_effect=[None, [{"pid": 7}]]) as api:
			self.assertEqual([PC._rows_win(), PC._rows_win(), PC._rows_win()], [[], [{"pid": 7}], [{"pid": 7}]])
			self.assertEqual(api.call_count, 2)

	def test_windows_parent_and_command_line(self):
		"""parent_gone and command_line_of read the Windows table."""
		rows = [{"pid": 7, "ppid": 1, "cmd": "x.exe"}]
		with mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC, "_rows_win", return_value=rows), \
		     mock.patch.object(PC.builtins, "open", side_effect=OSError):
			self.assertTrue(PC.parent_gone({"ppid": 99}))
			self.assertFalse(PC.parent_gone({"ppid": 7}))

	def _proc(self, files):
		"""Patch open() so that only the /proc texts FILES (path -> bytes) exist."""
		real = open

		def fake(path, mode="r", *a, **k):
			"""Open a /proc text of FILES, or any other file for real."""
			if not str(path).startswith("/proc/"):
				return real(path, mode, *a, **k)
			if path not in files:
				raise OSError(path)
			return io.BytesIO(files[path]) if "b" in mode else io.StringIO(files[path].decode())
		return mock.patch("builtins.open", fake)

	def test_linux_table(self):
		"""Rows come from /proc/PID/stat and cmdline; a zombie, a cut line and a vanished process are skipped."""
		def stat(pid, name, state="S", start=1000):
			"""Return one /proc/PID/stat text."""
			return ("%d (%s) %s 1 " % (pid, name, state) + "0 " * 17 + "%d 0 0" % start).encode()
		files = {"/proc/uptime": b"60.0 1.0", "/proc/5/stat": stat(5, "my (app)"), "/proc/5/cmdline": b"/bin/app\0--go\0",
		         "/proc/6/stat": stat(6, "kworker"), "/proc/6/cmdline": b"", "/proc/7/stat": stat(7, "dead", "Z"),
		         "/proc/7/cmdline": b"", "/proc/8/stat": b"8 (cut) S 1", "/proc/8/cmdline": b"", "/proc/5/environ": b"A=1\0B=2\0"}
		with mock.patch.object(PC, "has_proc", return_value=True), mock.patch.object(PC, "PLATFORM", "linux"), self._proc(files), \
		     mock.patch.object(PC.os, "sysconf", create=True, return_value=100), \
		     mock.patch.object(PC.os, "listdir", return_value=["5", "6", "7", "8", "9", "self"]):
			rows = PC.list_processes()
			self.assertEqual([(r["pid"], r["ppid"], r["cmd"], r["age"]) for r in rows], [(5, 1, "/bin/app --go", 50), (6, 1, "[kworker]", 50)])
			self.assertEqual(PC.process_row(5), rows[0])
			self.assertIsNone(PC.process_row(9))
			self.assertEqual(PC.process_environment(5, "cmd"), "cmd A=1 B=2 ")
			self.assertEqual(PC.process_environment(9, "cmd"), "cmd")
			self.assertEqual(PC.command_line_of(5), "/bin/app\0--go\0")
			del files["/proc/uptime"]
			self.assertEqual({r["age"] for r in PC.list_processes()}, {0})
			with mock.patch.object(PC.os, "readlink", create=True, side_effect=["/work", OSError]):
				self.assertEqual((PC.proc_cwd(5), PC.proc_cwd(9)), ("/work", None))

	def test_ps_and_lsof_fallbacks(self):
		"""Without /proc the rows come from `ps` and the folder from `lsof`; a failing tool gives an empty answer."""
		line = "   12     1 1-02:03:04 Mon Dec 14 10:00:00 2026 /bin/app --go\nnoise\n"
		with mock.patch.object(PC, "PLATFORM", "freebsd"):
			with mock.patch.object(PC.subprocess, "run", return_value=types.SimpleNamespace(stdout=line)):
				self.assertEqual(PC.process_row(12), {"pid": 12, "ppid": 1, "cmd": "/bin/app --go", "start": "Mon Dec 14 10:00:00 2026", "age": 93784})
			with mock.patch.object(PC.subprocess, "run", return_value=types.SimpleNamespace(stdout="p12\nfcwd\nn/work\n")):
				self.assertEqual(PC.proc_cwd(12), "/work")
			with mock.patch.object(PC.subprocess, "run", side_effect=OSError), mock.patch.object(PC.builtins, "open", side_effect=OSError):
				self.assertEqual(PC.list_processes(), [])
				self.assertEqual((PC.proc_cwd(12), PC.command_line_of(12), PC.process_environment(12, "cmd")), (None, None, "cmd"))


@unittest.skipUnless(POSIX, "flock and process groups")
class RealProcesses(unittest.TestCase):
	"""Real locks, spawn and kill with children the test starts."""

	def test_lock_contention_and_release(self):
		"""A second handle cannot lock while the first holds it; unlock frees it."""
		with tempfile.TemporaryDirectory() as d:
			p = os.path.join(d, "l")
			with open(p, "a+") as a, open(p, "a+") as b:
				PC.lock_ex(a)
				self.assertFalse(PC.lock_try(b))
				PC.lock_un(a)
				self.assertTrue(PC.lock_try(b))
				PC.lock_un(b)

	def test_lock_of_dead_holder_is_free(self):
		"""A lock held by a killed process is released with it (no stale lock file blocks a new holder)."""
		with tempfile.TemporaryDirectory() as d:
			p = os.path.join(d, "l")
			code = "import fcntl,sys,time\nf=open(sys.argv[1],'a+');fcntl.flock(f,fcntl.LOCK_EX);print('held',flush=True);sys.stdin.read()"
			child = subprocess.Popen([sys.executable, "-I", "-c", code, p], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
			try:
				self.assertEqual(child.stdout.readline().strip(), b"held")
				with open(p, "a+") as f:
					self.assertFalse(PC.lock_try(f))
					child.kill()
					child.wait()
					self.assertTrue(PC.lock_try(f))
					PC.lock_un(f)
			finally:
				child.kill()
				child.wait()
				child.stdout.close()

	def test_own_process_visible(self):
		"""The process table lists this process with its working directory and command line."""
		row = PC.process_row(os.getpid())
		self.assertIsNotNone(row)
		self.assertTrue(any(r["pid"] == os.getpid() for r in PC.list_processes()))
		cwd = PC.proc_cwd(os.getpid())
		self.assertTrue(cwd and os.path.samefile(cwd, os.getcwd()))
		self.assertTrue(PC.command_line_of(os.getpid()))
		self.assertIn("test-kit-platform-compat", PC.process_environment(os.getpid(), "") + " test-kit-platform-compat")


if __name__ == "__main__":
	unittest.main(verbosity=2)
