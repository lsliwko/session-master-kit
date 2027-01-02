#!/usr/bin/env python3
"""Direct system calls with the older way behind them: start and state of one process and the memory level on macOS without `ps` and
`sysctl`, pauses that end with a process that is no child, one file check per dashboard request, and stops that never reach a reused
process number.
Usage: python3 -I test-kit-system-calls.py [KIT_PROJECT_ROOT]"""
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = str(ROOT / "session-master-kit")
sys.dont_write_bytecode = True
sys.path.insert(0, KIT)
import master  # noqa: E402,F401  (sets up the kit's modules)
from smk.agents import overview  # noqa: E402
from smk.base import once, platform_compat as PC  # noqa: E402
from smk.cli import agent_commands  # noqa: E402
from smk.dashboard import metrics_usage_rows  # noqa: E402
from smk.session import identity, processes, server_guard, shared_queue  # noqa: E402

MAC, POSIX = sys.platform == "darwin", os.name == "posix"


def _wakes():
	"""Whether this system tells the end of a process that is no child; a container may refuse the call of Linux."""
	if MAC or os.name == "nt":
		return True
	try:
		os.close(os.pidfd_open(os.getpid()))
		return True
	except (AttributeError, OSError):
		return False


WAKES = _wakes()
NO_PROGRAM = mock.Mock(side_effect=AssertionError("a program was started"))


def sleeper(seconds=60):
	"""A process that sleeps SECONDS."""
	return subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(%r)" % seconds])


def end(child):
	"""End and reap CHILD."""
	if child.poll() is None:
		child.kill()
	child.wait()


class FakeMac:
	"""The two calls of the macOS library: ROWS = {pid: (status, pid in the answer, start)}, LEVEL = the memory level or None."""

	def __init__(self, rows=(), level=None, size=4):
		self.rows, self.level, self.size = dict(rows), level, size

	def proc_pidinfo(self, pid, _flavor, _zombies, buf, size):
		if pid not in self.rows:
			return 0
		status, shown, start = self.rows[pid]
		raw = bytearray(size)
		for at, length, value in ((4, 4, status), (12, 4, shown), (120, 8, start)):
			raw[at:at + length] = value.to_bytes(length, sys.byteorder)
		ctypes.memmove(buf, bytes(raw), size)
		return size

	def sysctlbyname(self, _name, value, size, _new, _length):
		if self.level is None:
			return -1
		value._obj.value, size._obj.value = self.level, self.size
		return 0


def on_mac(**kw):
	"""PLATFORM macOS with the fake library."""
	stack = contextlib.ExitStack()
	stack.enter_context(mock.patch.object(PC, "PLATFORM", "darwin"))
	stack.enter_context(mock.patch.object(PC, "_MAC_CALLS", [FakeMac(**kw)]))
	return stack


class MacProcess(unittest.TestCase):
	"""Start and state of one process."""

	@unittest.skipUnless(MAC, "the kernel call of macOS")
	def test_same_answers_as_ps(self):
		child = sleeper()
		try:
			want = {pid: PC._rows_ps(pid)[0]["start"] for pid in (os.getpid(), child.pid)}
			with mock.patch.object(PC.subprocess, "run", NO_PROGRAM):
				for pid, start in want.items():
					self.assertEqual((PC.process_start(pid), PC.lock_process_start(pid)), (start, start))
					self.assertIs(PC.pid_zombie(pid), False)
					self.assertEqual((identity.identity_state(pid, start), identity.identity_state(pid, "Mon Dec  7 01:02:03 2026")), ("alive", "dead"))
					self.assertEqual(processes.owner_state({"pid": pid, "lstart": start, "role": "agent-worker"}), "alive")
				self.assertEqual(identity.process_identity(child.pid, "launcher", str(ROOT))["lstart"], want[child.pid])
			child.kill()
			PC.EndWatch().wait([child.pid], 50)
			with mock.patch.object(PC.subprocess, "run", NO_PROGRAM):
				self.assertIs(PC.pid_zombie(child.pid), True)
			self.assertEqual(PC.process_start(child.pid), want[child.pid])	# a zombie: `ps` answers as before
		finally:
			end(child)
		self.assertEqual((PC.lock_process_start(child.pid), PC.process_start(child.pid)), ("", None))
		self.assertEqual(identity.identity_state(child.pid, want[child.pid]), "dead")

	def test_text_form(self):
		"""English names and a day padded with a space, whatever the locale and the time zone of this process."""
		import locale
		old = locale.setlocale(locale.LC_TIME)
		self.addCleanup(locale.setlocale, locale.LC_TIME, old)
		for name in ("de_DE.UTF-8", "pl_PL.UTF-8", "C"):
			with contextlib.suppress(locale.Error):
				locale.setlocale(locale.LC_TIME, name)
			with on_mac(rows={7: (2, 7, 1780275723), 8: (2, 8, 1781053323)}), mock.patch.dict(os.environ, TZ="America/New_York"):
				self.assertEqual((PC.process_start(7), PC.process_start(8)), ("Mon Jun  1 01:02:03 2026", "Wed Jun 10 01:02:03 2026"))

	def test_ps_answers_the_rest(self):
		"""No row, another number in the answer, no start time, a zombie, no library: one `ps`, with its answer unchanged."""
		row = {"pid": 7, "ppid": 1, "cmd": "x", "start": "Mon Dec 14 10:00:00 2026", "age": 1}
		for rows in ({}, {7: (2, 8, 5)}, {7: (2, 7, 0)}, {7: (5, 7, 5)}):
			with on_mac(rows=rows), mock.patch.object(PC, "_rows_ps", return_value=[row]) as ps:
				self.assertEqual((PC.process_start(7), ps.call_count), (row["start"], 1), rows)
				ps.return_value = []
				self.assertIsNone(PC.process_start(7))
		with mock.patch.object(PC, "PLATFORM", "darwin"), mock.patch.object(PC, "_MAC_CALLS", [None]), mock.patch.object(PC, "_rows_ps", return_value=[row]) as ps:
			self.assertEqual((PC.process_start(7), PC.lock_process_start(7), ps.call_count), (row["start"],) * 2 + (2,))

	def test_a_refused_row_is_no_end(self):
		with on_mac(), mock.patch.object(PC, "_rows_ps", return_value=[]), mock.patch.object(PC, "pid_alive", return_value=True):
			self.assertEqual((identity.identity_state(7, "x"), PC.lock_process_start(7)), ("unknown", None))
			with self.assertRaises(OSError):
				identity.process_identity(7, "launcher", str(ROOT))

	def test_a_command_check_reads_the_whole_row(self):
		row = {"pid": 7, "start": "Mon Dec 14 10:00:00 2026", "cmd": "server"}
		with on_mac(rows={7: (2, 7, 5)}), mock.patch.object(PC, "pid_alive", return_value=True), mock.patch.object(PC, "fresh_process_row", return_value=row):
			self.assertEqual(identity.identity_state(7, row["start"], lambda r: r["cmd"] == "server"), "alive")
			self.assertEqual(identity.identity_state(7, row["start"], lambda r: False), "unknown")

	def test_process_zero(self):
		"""Number 0 is no program: `ps` without a number would answer with the first of all rows."""
		with mock.patch.object(PC, "PLATFORM", "freebsd"), mock.patch.object(PC, "_rows_ps", return_value=[{"pid": 1}]):
			self.assertIsNone(PC.process_row(0))


class MacMemory(unittest.TestCase):
	def test_level(self):
		for level in (0, 41, 100):
			with on_mac(level=level), mock.patch.object(PC.subprocess, "run", NO_PROGRAM):
				self.assertEqual(PC.memory_percent(), float(level))

	def test_program_behind_it(self):
		for fake in (dict(level=None), dict(level=-1), dict(level=101), dict(level=41, size=8)):
			with on_mac(**fake), mock.patch.object(PC.subprocess, "run", return_value=mock.Mock(stdout="37\n")) as run:
				self.assertEqual((PC.memory_percent(), run.call_count), (37.0, 1), fake)
		with on_mac(), mock.patch.object(PC.subprocess, "run", side_effect=OSError):
			self.assertIsNone(PC.memory_percent())

	@unittest.skipUnless(MAC, "the kernel call of macOS")
	def test_same_as_the_program(self):
		text = lambda: float(subprocess.run(["/usr/sbin/sysctl", "-n", "kern.memorystatus_level"], capture_output=True, text=True).stdout)
		before = text()
		with mock.patch.object(PC.subprocess, "run", NO_PROGRAM):
			level = PC.memory_percent()
		after = text()
		self.assertTrue(min(before, after) - 10 <= level <= max(before, after) + 10, (before, level))


class Pauses(unittest.TestCase):
	"""EndWatch and the loops that use it; with real waits in integration/live_end_watch.py."""

	def test_the_loops_name_their_processes(self):
		"""What each loop watches in its pause, and the length of the pause as before."""
		pauses = []

		def wait(_self, pids, seconds):
			pauses.append((set(pids), seconds))
			raise InterruptedError
		me, start = os.getpid(), processes.proc_start_time(os.getpid())
		agent = dict(kind="agent", agent="a", pid=5, worker_pid=6, launcher_pid=7, owner="m", what="x")
		plain = dict(kind="proc", pid=me, lstart=start, owner="m", what="x")
		adopted = server_guard._Adopted({"project": ROOT}, {"pid": me, "port": 1}, None)
		with mock.patch.object(PC, "EndWatch", type("Watch", (), {"wait": wait}), create=True), registry([agent, plain]), \
		     mock.patch.object(overview.registry, "agent_state", return_value="RUNNING"), mock.patch.object(PC.time, "sleep", side_effect=InterruptedError):
			for call in (lambda: overview.proc_wait([]), adopted.wait, lambda: agent_commands.one_wait([me], None, None, 9, every=3)):
				with self.assertRaises(InterruptedError):
					call()
		self.assertEqual([(pids - {None}, seconds) for pids, seconds in pauses], [({5, 6, 7, me}, 30), ({me}, server_guard.POLL), ({me}, 3)])

	@unittest.skipUnless(WAKES and POSIX, "no such call on this system")
	def test_a_zombie_wakes_once(self):
		child, watch = sleeper(0), PC.EndWatch()
		self.addCleanup(child.wait)
		self.assertIs(watch.wait([child.pid], 100), True)
		with mock.patch.object(PC.time, "sleep") as sleep:
			self.assertIs(watch.wait([child.pid], 20), False)
		sleep.assert_called_once_with(20)

	def test_plain_pause(self):
		"""Nothing to watch, a system without the call, no free descriptor: the pause of before."""
		for pids, first in (([], None), ([None, 0, 1, "7", 1 << 40], None), ([os.getpid()], None)):
			with mock.patch.object(PC, "_first_ends", return_value=first), mock.patch.object(PC.time, "sleep") as sleep:
				self.assertIs(PC.EndWatch().wait(pids, 7), False)
			sleep.assert_called_once_with(7)
		for name in ("_ends_kqueue", "_ends_pidfd", "_ends_windows"):
			for error in (OSError(24, "too many open files"), AttributeError("pidfd_open")):
				platform = {"_ends_kqueue": "darwin", "_ends_pidfd": "linux", "_ends_windows": "win32"}[name]
				with mock.patch.object(PC, "PLATFORM", platform), mock.patch.object(PC, name, side_effect=error), mock.patch.object(PC, "has_proc", return_value=True):
					self.assertIsNone(PC._first_ends([os.getpid()], 7))

	def windows(self, answers, handles=None, error=5):
		"""_ends_windows for the numbers 70 and 80 with a stand-in kernel: ANSWERS of the wait."""
		handles = {70: 700, 80: 800} if handles is None else handles
		k = types.SimpleNamespace(OpenProcess=mock.Mock(side_effect=lambda _a, _i, pid: handles.get(pid)), CloseHandle=mock.Mock(),
		                          WaitForMultipleObjects=mock.Mock(side_effect=answers))
		with mock.patch.object(ctypes, "WinDLL", return_value=k, create=True), mock.patch.object(ctypes, "get_last_error", return_value=error, create=True), \
		     mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC.time, "sleep"):
			ended = PC._first_ends([70, 80], 0.6)
		self.assertEqual([c[0][0].value for c in k.CloseHandle.call_args_list], list(handles.values()))
		return ended, k.WaitForMultipleObjects.call_args_list

	def test_windows_calls(self):
		ended, calls = self.windows([258, 1])
		self.assertEqual((ended, calls[0][0][0], calls[0][0][3] <= 500), ([80], 2, True))	# in slices: Ctrl-C comes through
		self.assertEqual(self.windows([0xFFFFFFFF])[0], [])
		self.assertEqual(self.windows([], {80: 800}, 87)[0], [70])	# gone already
		self.assertIsNone(self.windows([], {}, 5)[0])	# all refused: the ordinary pause

	def test_an_end_behind_a_long_list(self):
		"""Of more processes than one wait takes, each that has ended is found, and every handle is closed."""
		import select
		opened, closed, pids = [], [], list(range(500, 640))

		def pidfd(pid):
			"""600 is gone, the number of any other one is its descriptor."""
			if pid == 600:
				raise ProcessLookupError
			opened.append(pid)
			return pid

		def poll():
			"""A poll in which only 610 is ready."""
			fds = []
			return types.SimpleNamespace(register=lambda fd, _mask: fds.append(fd), poll=lambda _ms: [(fd, 1) for fd in fds if fd == 610])
		with mock.patch.object(os, "pidfd_open", pidfd, create=True), mock.patch.object(os, "close", closed.append), \
		     mock.patch.object(select, "poll", poll, create=True), mock.patch.object(select, "POLLIN", 1, create=True):
			self.assertEqual(PC._ends_pidfd(pids, 0), [600, 610])
			self.assertEqual(PC._ends_pidfd([p for p in pids if p not in (600, 610)], 0), [])
		self.assertEqual(sorted(closed), sorted(opened))
		opened, closed = [], []
		k = types.SimpleNamespace(OpenProcess=mock.Mock(side_effect=lambda _a, _i, pid: 0 if pid == 600 else opened.append(pid) or pid),
		                          CloseHandle=lambda handle: closed.append(handle.value), WaitForMultipleObjects=mock.Mock(return_value=258),
		                          WaitForSingleObject=lambda handle, _ms: 0 if handle.value == 610 else 258)
		with mock.patch.object(ctypes, "WinDLL", return_value=k, create=True), mock.patch.object(ctypes, "get_last_error", return_value=87, create=True):
			self.assertEqual(PC._ends_windows(pids, 0), [600, 610])
			self.assertEqual(PC._ends_windows([p for p in pids if p not in (600, 610)], 0), [])
		self.assertEqual(sorted(closed), sorted(opened))



@contextlib.contextmanager
def registry(rows):
	"""The process registry of proc_wait holds ROWS; yields (the events, the saved rows)."""
	events, saved = [], []
	with tempfile.TemporaryDirectory() as tmp, mock.patch.object(overview.unregistered, "sync_status_done"), \
	     mock.patch.object(overview.running, "read_procs", side_effect=lambda: rows), mock.patch.object(overview.running, "write_procs", saved.extend), \
	     mock.patch.object(overview.master_lock, "GUARD", os.path.join(tmp, "guard")), mock.patch.object(overview.signal, "signal"), \
	     mock.patch.object(overview.signals, "emit", side_effect=lambda *a, **k: events.append((a[0], k["pid"]))):
		yield events, saved


class MissingRow(unittest.TestCase):
	"""One look without a row is no end."""

	def flaky(self, misses):
		"""process_row as it is, but without a row in the first MISSES calls."""
		real, left = processes.proc_row, [misses]

		def row(pid):
			if left[0]:
				left[0] -= 1
				return None
			return real(pid)
		return mock.patch.object(processes, "proc_row", side_effect=row)

	def test_ended(self):
		me = {"pid": os.getpid(), "lstart": processes.proc_start_time(os.getpid())}
		with self.flaky(9):
			self.assertIs(processes.proc_ended(me), False)
		child = sleeper()
		self.addCleanup(end, child)
		row = {"pid": child.pid, "lstart": processes.proc_start_time(child.pid)}
		self.assertIs(processes.proc_ended(dict(row, lstart="Mon Dec 14 10:00:00 2026" if MAC else "1")), True)	# the number of another process
		end(child)
		self.assertIs(processes.proc_ended(row), True)

	def test_proc_wait_goes_on(self):
		row = dict(kind="proc", pid=os.getpid(), lstart=processes.proc_start_time(os.getpid()), what="x", owner="m")
		for rows in ([row], []):
			with registry(rows) as (events, saved), self.flaky(1), contextlib.redirect_stdout(io.StringIO()) as out, \
			     mock.patch.object(PC.EndWatch, "wait", side_effect=InterruptedError, create=True), mock.patch.object(overview.time, "sleep", side_effect=InterruptedError):
				with self.assertRaises(InterruptedError):	# the pause: nothing was reported
					overview.proc_wait([os.getpid()])
			self.assertEqual((events, saved, out.getvalue()), ([], [], ""))
		self.assertNotIn("ended", row)

	def test_adopt_keeps_it(self):
		row = dict(kind="proc", pid=os.getpid(), lstart=processes.proc_start_time(os.getpid()), owner="old")
		with registry([row]), mock.patch.object(processes, "proc_table_snapshot", contextlib.nullcontext), self.flaky(1):
			self.assertEqual(overview.adopt("new"), [row])
		self.assertEqual((row["owner"], "ended" in row), ("new", False))


class WindowsExitCode(unittest.TestCase):
	"""A process that ended with code 259 is no running one."""

	def test_code_259(self):
		for signalled, runs in ((258, True), (0, False), (0xFFFFFFFF, True)):
			k = mock.Mock()
			k.OpenProcess.return_value, k.WaitForSingleObject.return_value = 77, signalled

			def code(_handle, out):
				out._obj.value = 259
				return True

			def times(_handle, created, *_rest):
				created._obj.value = 116444736000000000 + 50000000
				return True
			k.GetExitCodeProcess.side_effect, k.GetProcessTimes.side_effect = code, times
			with mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(ctypes, "windll", types.SimpleNamespace(kernel32=k), create=True), \
			     mock.patch.object(ctypes, "WinDLL", return_value=k, create=True):
				self.assertEqual((PC.pid_running(42), PC._win_start(42)), (runs, "5" if runs else ""), signalled)


@unittest.skipUnless(POSIX, "signals")
class ReusedNumbers(unittest.TestCase):
	"""No signal and no hold follows a process number to its next owner."""

	def test_stop_tree(self):
		"""A child that ended after the listing: its number is another program's."""
		rows = [{"pid": p, "ppid": pp, "start": s, "cmd": ""} for p, pp, s in ((70, 1, "a"), (71, 70, "b"), (72, 70, "c"), (73, 72, "d"))]
		now = {70: "a", 71: "b", 72: "NEW", 73: "d"}
		sent = []
		with mock.patch.object(PC, "list_processes", return_value=rows), mock.patch.object(PC, "process_start", side_effect=lambda pid, fresh=False: now.get(pid), create=True), \
		     mock.patch.object(PC.os, "kill", side_effect=lambda pid, sig: sent.append(pid)):
			PC.stop_tree(70)
		self.assertEqual(sorted(sent), [70, 71, 73])

	def test_queue_supervisor(self):
		"""The last signal to the group of a job is sent while its ended leader still holds the number."""
		if not hasattr(os, "waitid"):
			self.skipTest("os.waitid is missing")
		with tempfile.TemporaryDirectory() as run:
			probe = ("import os\nreal = os.killpg\ndef killpg(pid, sig):\n"
			         "\ttry:\n\t\tos.kill(pid, 0)\n\t\theld = 'held'\n\texcept ProcessLookupError:\n\t\theld = 'free'\n"
			         "\topen(%r, 'a').write(held + '\\n')\n\treturn real(pid, sig)\nos.killpg = killpg\n" % os.path.join(run, "seen"))
			spec = dict(argv=[sys.executable, "-I", "-S", "-c", "raise SystemExit(3)"], cwd=run, env=dict(os.environ), minutes=1, tree=run)
			Path(run, "spec.json").write_text(json.dumps(spec))
			source = Path(KIT, "smk", "jobqueue", "agent.py").read_text(encoding="utf-8").split("SUPERVISOR = r'''", 1)[1].split("'''", 1)[0]
			subprocess.run([sys.executable, "-I", "-c", probe + source, run], check=True, timeout=150)
			self.assertEqual(Path(run, "seen").read_text().split(), ["held"])
			self.assertEqual(json.loads(Path(run, "exit.json").read_text())["code"], 3)

	def test_shared_hold(self):
		"""--until-pid: a zombie has ended, and so has a process whose number started at another time."""
		child = sleeper()
		try:
			start = shared_queue.start_time(child.pid)
			self.assertIs(shared_queue.alive({"pid": child.pid, "start": start}), True)
			if MAC or os.path.isdir("/proc"):
				self.assertTrue(start)
				self.assertIs(shared_queue.alive({"pid": child.pid, "start": "1"}), False)
				child.kill()
				PC.EndWatch().wait([child.pid], 50)
				self.assertIs(shared_queue.alive({"pid": child.pid}), False)
		finally:
			end(child)
		self.assertIs(shared_queue.alive({"pid": child.pid, "start": start}), False)

	def test_hold_knows_the_start(self):
		"""The hold ends when the number belongs to another process than at its beginning."""
		starts, released = iter(["10", "10", "11"]), []
		with mock.patch.object(shared_queue, "wait_turn", return_value={"id": "h"}), mock.patch.object(shared_queue, "_background", return_value=False), \
		     mock.patch.object(shared_queue, "holding", return_value=True), mock.patch.object(shared_queue, "POLL", 0), \
		     mock.patch.object(shared_queue, "release", side_effect=lambda *a: released.append(a[1])), contextlib.redirect_stdout(io.StringIO()), \
		     mock.patch.object(shared_queue, "stop_event", return_value=mock.Mock(wait=mock.Mock(side_effect=[False, False, True]))) as event, \
		     mock.patch.object(shared_queue, "_process", side_effect=lambda pid: (next(starts), False), create=True):
			shared_queue.cmd_hold("folder", types.SimpleNamespace(until_pid=os.getpid(), keep=None, let_in=None))
			self.assertEqual((released, event.return_value.wait.call_count), (["h"], 2))


class DashboardFiles(unittest.TestCase):
	"""One look at each transcript per request, and every change seen by the next one."""

	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.path = os.path.join(tmp.name, "t.jsonl")
		for cache in (metrics_usage_rows._USAGE_ROWS_CACHE, metrics_usage_rows._PARSED_EVENTS_CACHE):
			patch = mock.patch.dict(cache, clear=True)
			patch.start()
			self.addCleanup(patch.stop)

	def line(self, mid, tokens, mode="a"):
		"""Add the usage line MID to the transcript."""
		with open(self.path, mode, encoding="utf-8") as f:
			f.write(json.dumps({"type": "assistant", "timestamp": "2026-12-14T10:00:00Z", "message": {"id": mid, "usage": {
				"input_tokens": tokens, "output_tokens": 1}}}) + "\n")

	def tokens(self, st=None):
		return [row[1] for row in metrics_usage_rows._claude_usage_rows(self.path, "claude", *([st] if st else []))]

	def test_a_settled_file_is_not_asked_again(self):
		self.line("a", 1)
		self.assertEqual(self.tokens(), [1])
		st = os.stat(self.path)
		with mock.patch.object(metrics_usage_rows.os, "stat", side_effect=AssertionError("asked again")):
			self.assertEqual(self.tokens(st), [1])

	def test_changes_are_seen(self):
		"""Growth, also between the look of the request and the read; a cut file; another file under the name."""
		self.line("a", 1)
		self.assertEqual(self.tokens(os.stat(self.path)), [1])
		old = os.stat(self.path)
		self.line("b", 2)
		self.assertEqual(self.tokens(os.stat(self.path)), [1, 2])
		self.assertEqual(self.tokens(old), [1, 2])	# an older look never takes the read bytes back
		self.line("c", 3, "w")
		self.assertEqual(self.tokens(os.stat(self.path)), [3])
		st = os.stat(self.path)
		self.line("d", 4, "w")	# the same size
		os.replace(self.path, self.path + "x")
		self.line("e", 5, "w")
		self.assertNotEqual(os.stat(self.path).st_ino, st.st_ino)
		self.assertEqual(self.tokens(os.stat(self.path)), [5])

	def test_parsed_events_of_a_replaced_file(self):
		"""Another file with the same size and time gives its own events."""
		read = lambda p: [dict(kind="request", input=int(Path(p).read_text()))]
		values = lambda *st: [e["input"] for e in metrics_usage_rows._parsed_events(self.path, "x", read, *st)]
		Path(self.path).write_text("1")
		self.assertEqual(values(), [1])
		st = os.stat(self.path)
		Path(self.path + "2").write_text("2")
		os.utime(self.path + "2", ns=(st.st_atime_ns, st.st_mtime_ns))
		os.replace(self.path + "2", self.path)
		self.assertEqual(values(), [2])
		st = os.stat(self.path)
		with mock.patch.object(metrics_usage_rows.os, "stat", side_effect=AssertionError("asked again")):
			self.assertEqual(values(st), [2])

	def test_format_of_a_settled_file(self):
		"""The file is opened again only after a change."""
		self.line("a", 1)
		with mock.patch.object(metrics_usage_rows.shared, "P", types.SimpleNamespace(detect_transcript_format=mock.Mock(side_effect=["x", "y"]))):
			found = [metrics_usage_rows._transcript_format(self.path, os.stat(self.path)) for _ in range(2)]
			self.line("b", 2)
			found.append(metrics_usage_rows._transcript_format(self.path, os.stat(self.path)))
		self.assertEqual(found, ["x", "x", "y"])
		metrics_usage_rows._evict_usage_rows(())
		self.assertNotIn(self.path, metrics_usage_rows._FORMATS)

	def test_one_look_per_request(self):
		"""`reads` shares the look; the next request looks again."""
		self.line("a", 1)
		real, asked = os.stat, []

		def stat(path, *a, **k):
			asked.append(path)
			return real(path, *a, **k)
		with mock.patch.object(once.os, "stat", stat):
			with once.reads():
				first = once.stat(self.path)
				self.assertEqual((once.stat(self.path), asked), (first, [self.path]))
			self.line("b", 2)
			with once.reads():
				self.assertGreater(once.stat(self.path).st_size, first.st_size)
			with self.assertRaises(FileNotFoundError):
				once.stat(self.path + "none")


if __name__ == "__main__":
	unittest.main()
