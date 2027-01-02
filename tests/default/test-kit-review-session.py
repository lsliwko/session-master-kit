#!/usr/bin/env python3
"""Faults of the session modules: leases, queue of the test machines, file claims, server records, locks and clocks.
Every process, clock and failure is simulated; a temporary project holds all files. Usage: python3 -I test-kit-review-session.py"""
import itertools
import atexit, contextlib, io, json, os, shutil, sys, tempfile, threading, time, unittest
from types import SimpleNamespace
from unittest import mock
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import kit as tkit  # noqa: E402
sys.path.pop(0)

TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitrev-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
for _name in [n for n in os.environ if n.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_"))]:
	del os.environ[_name]
os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(TMP, "cache"), SESSION_MASTER_PROJECT_DIR=TMP, SESSION_MASTER_SERVER="off",
                  SESSION_MASTER_DIR=os.path.join(TMP, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
                  MASTER_LEDGER_FILE=os.path.join(TMP, "ledger.jsonl"))	# its database stays in the state folder, not in this checkout
M = tkit.load("master")
from smk.session import (home, keepawake, leases, file_locks, processes, shared_queue as Q, server_client, server_guard,  # noqa: E402
                         self_compact, script_runs, disk_guard, shell_commands)
os.makedirs(home.STATE, exist_ok=True)


def path(name):
	"""A new file path in its own temporary folder."""
	return os.path.join(tempfile.mkdtemp(dir=TMP), name)


def read_json(p):
	"""The JSON value of the file P."""
	with open(p, encoding="utf-8") as f:
		return json.load(f)


class Critical(unittest.TestCase):
	"""Wrong signal and two lease owners."""

	def test_keepawake_without_start_is_not_signalled(self):
		from smk.session import locking
		locking.write_json(keepawake.CAFFEINE, {"pid": 42, "lstart": "", "until": time.time() + 9000})
		row = dict(pid=42, cmd="caffeinate -i -t 60", start="111")
		with mock.patch.object(processes, "proc_row", return_value=row), mock.patch.object(processes, "terminate") as stop, \
		     mock.patch.object(processes, "keepawake_argv", return_value=["x"]), contextlib.redirect_stdout(io.StringIO()):
			keepawake.caffeine(0)
		stop.assert_not_called()

	def test_keepawake_that_cannot_be_stopped_stays_recorded(self):
		from smk.session import locking
		locking.write_json(keepawake.CAFFEINE, {"pid": 42, "lstart": "111", "until": time.time() + 9000})
		with mock.patch.object(processes, "keepawake_alive", return_value=True), mock.patch.object(processes, "terminate", side_effect=PermissionError), \
		     mock.patch.object(processes, "keepawake_argv", return_value=["x"]), contextlib.redirect_stdout(io.StringIO()) as out:
			keepawake.caffeine(0)
		self.assertEqual(locking.read_json(keepawake.CAFFEINE, {}).get("pid"), 42)
		self.assertNotIn("stopped", out.getvalue())

	def test_lease_is_not_reclaimed_between_create_and_write(self):
		lease, real, other, threads = path("lease"), os.fdopen, [], []

		def second():
			try:
				other.append(leases.lease_acquire(lease, 30, "B", 0.3))
			except TimeoutError:
				other.append(None)

		def paused(fd, *args, **kw):
			if not threads:
				os.utime(lease, (time.time() - 65,) * 2)
				threads.append(threading.Thread(target=second, daemon=True))
				threads[0].start()
				threads[0].join(1)
			return real(fd, *args, **kw)

		with mock.patch.object(processes, "proc_start_time", return_value="111"), mock.patch.object(os, "fdopen", paused):
			first = leases.lease_acquire(lease, 30, "A", 0)
			threads[0].join(50)
		self.assertEqual((first["holder"], other, leases._lease_read(lease)["holder"]), ("A", [None], "A"))


class Queue(unittest.TestCase):
	"""The queue of the test machines."""

	def folder(self, **state):
		folder = tempfile.mkdtemp(dir=TMP)
		if state:
			Q.save(folder, dict({"holder": None, "waiting": [], "reserved": None}, **state))
		return folder

	def args(self, **kw):
		return SimpleNamespace(**dict(dict(name="a", owner="", minutes=1, legacy=None, max_wait=None, wait=0, keep=0, let_in=0), **kw))

	def test_release_from_outside_waits_for_the_child(self):
		folder, seen = self.folder(), []

		class Child:
			def poll(child):
				return None

			def terminate(child):
				seen.append(Q.load(folder)["holder"])

			def wait(child, timeout=None):
				return 1

		class Event(threading.Event):
			def wait(ev, timeout=None):
				with contextlib.redirect_stdout(io.StringIO()):
					Q.cmd_release(folder, SimpleNamespace(target="a"))
				return False

		with mock.patch.object(Q, "stop_event", return_value=Event()), mock.patch.object(Q.subprocess, "Popen", return_value=Child()), \
		     mock.patch.object(Q, "_end_command", Child.terminate), contextlib.redirect_stderr(io.StringIO()):
			Q.cmd_run(folder, self.args(command=["x"], wait=5))
		self.assertTrue(seen and seen[0], "the slot was free while the child still ran")
		self.assertIsNone(Q.load(folder)["holder"])

	def test_read_error_does_not_set_the_state_aside(self):
		folder, real = self.folder(holder={"id": "x", "name": "n"}), open

		def fail(p, *a, **kw):
			if str(p).endswith("queue.json"):
				raise OSError(5, "read error")
			return real(p, *a, **kw)

		with mock.patch("builtins.open", fail), mock.patch.object(Q.time, "sleep"), self.assertRaises(OSError):
			Q.load(folder)
		self.assertEqual(Q.load(folder)["holder"]["id"], "x")

	def test_cancelled_waiter_gets_no_slot(self):
		folder, ev = self.folder(), threading.Event()
		ev.set()
		with contextlib.redirect_stderr(io.StringIO()):
			self.assertIsNone(Q.wait_turn(folder, self.args(), ev))
		self.assertIsNone(Q.load(folder)["holder"])

	@unittest.skipUnless(hasattr(os, "fork"), "needs fork")
	def test_background_that_dies_is_not_success(self):
		me = {"id": "h", "name": "a", "legacy": None}
		folder = self.folder(holder=dict(me))
		pipe = (os.open(os.devnull, os.O_RDONLY), os.open(os.devnull, os.O_WRONLY))	# read gives nothing: the child ended
		with mock.patch.object(Q, "wait_turn", return_value=me), mock.patch.object(Q, "stop_event", return_value=threading.Event()), \
		     mock.patch.object(Q.os, "pipe", return_value=pipe), mock.patch.object(Q.os, "fork", return_value=1), \
		     contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
			Q.cmd_hold(folder, self.args(until_pid=1))
		self.assertIsNone(Q.load(folder)["holder"])


class Claims(unittest.TestCase):
	"""Advisory file claims."""

	def setUp(self):
		file_locks.write_file_locks({})

	def test_reused_pid_frees_the_claim(self):
		with mock.patch.object(processes, "session_pid", return_value=42), mock.patch.object(processes, "proc_start_time", return_value="111"), \
		     mock.patch.object(processes, "session_provider", return_value="claude"), mock.patch.object(processes, "owner_state", return_value="alive"), \
		     contextlib.redirect_stdout(io.StringIO()):
			file_locks.lock_files("old", ["x"], "s")
		with mock.patch.object(processes, "proc_row", return_value=dict(pid=42, start="222", cmd="other")):
			self.assertEqual(file_locks.read_file_locks(), {})

	def test_released_claim_does_not_come_back_from_the_old_file(self):
		tkit.write(file_locks.FILE_LOCKS, json.dumps({"x": {"pid": os.getpid(), "owner": "old"}}))
		remove = file_locks.locking._unlink_retry

		def refused(name):
			if name == file_locks.FILE_LOCKS:
				raise InterruptedError
			return remove(name)
		with contextlib.redirect_stdout(io.StringIO()):
			with mock.patch.object(file_locks.locking, "_unlink_retry", refused), self.assertRaises(InterruptedError):
				file_locks.unlock_files("old")	# the file stays and holds the claim still
			file_locks.unlock_files("old")
		self.assertNotIn("x", file_locks.read_file_locks(False))


class Server(unittest.TestCase):
	"""Lease clock and the records of the server."""

	def test_lease_timeout_ignores_a_clock_step(self):
		lease, clock, sleeps, mono = path("lease"), [10000.0], [], iter(range(0, 100000))

		def tick(_):
			sleeps.append(1)
			clock[0] = 6400.0
			if len(sleeps) > 500:
				raise AssertionError("no timeout after the clock step")

		with mock.patch.object(processes, "proc_start_time", return_value="111"), mock.patch.object(processes, "owner_state", return_value="alive"), \
		     mock.patch.object(time, "time", lambda: clock[0]), mock.patch.object(time, "monotonic", lambda: next(mono) * 0.1), \
		     mock.patch.object(time, "sleep", tick):
			leases.lease_acquire(lease, 30, "A", 0)
			with self.assertRaises(TimeoutError):
				leases.lease_acquire(lease, 30, "B", 1)

	def test_writes_of_one_second_keep_their_order(self):
		state = tempfile.mkdtemp(dir=TMP)
		later = itertools.count(10**9 + 1)	# both halves of the name are fixed: a real second boundary between the two writes changes nothing
		with mock.patch.object(time, "strftime", return_value="20260101-000000"), mock.patch.object(time, "time_ns", lambda: next(later)):
			for rid in ("f", "0"):
				server_client.queue(state, {"id": rid})
		folder = server_client.waiting_dir(state)
		self.assertEqual([read_json(os.path.join(folder, n))["id"] for n in sorted(os.listdir(folder))], ["f", "0"])

	def test_empty_key_file_is_replaced(self):
		state = tempfile.mkdtemp(dir=TMP)
		tkit.write(server_client.key_path(state), "")
		key = server_client.ensure_key(state)
		self.assertTrue(key)
		self.assertEqual(server_client.ensure_key(state), key)

	def test_clear_keeps_the_record_of_a_successor(self):
		state = tempfile.mkdtemp(dir=TMP)
		server_client.write_record(state, {"port": 1, "server_id": "a"})
		real, threads = server_client.read_record, []

		def interleave(s):
			rec = real(s)
			if not threads:
				threads.append(threading.Thread(target=server_client.write_record, args=(state, {"port": 2, "server_id": "b"})))
				threads[0].start()
				threads[0].join(0.5)
			return rec

		with mock.patch.object(server_client, "read_record", interleave):
			server_client.clear_record(state, "a")
		threads[0].join(50)
		self.assertEqual(real(state)["server_id"], "b")

	def test_adopted_server_with_a_reused_pid_ends_the_wait(self):
		polls = []

		def tick(_):
			polls.append(1)
			if len(polls) > 50:
				raise AssertionError("still waiting for a reused pid")

		ownership = SimpleNamespace(state_of=lambda *a: "dead")
		spec = {"state": TMP, "project": TMP, "argv": ["p", "-I", "script"]}
		server = server_guard._Adopted(spec, {"pid": 42, "port": 1}, ownership)
		with mock.patch.object(server_guard, "_gone", return_value=False), mock.patch.object(server_guard.time, "sleep", tick):
			self.assertIsNone(server.wait())


class Other(unittest.TestCase):
	"""Compaction lock, script runs, disk check."""

	def test_stale_compact_lock_has_one_winner(self):
		lock = self_compact._lock("two")
		self.assertTrue(lock)
		os.utime(lock, (time.time() - 10 * self_compact.LOCK_SECONDS,) * 2)
		self.assertIsNone(self_compact._lock("two"))

	def test_chat_line_is_never_marked_done_when_it_failed(self):
		script_runs._save({"r1": {"q": 1, "label": "l", "status": "done", "posted": True, "chat_tries": 19, "project": "home", "started": time.time(), "ended": time.time()}})
		from smk.ledger import script_actions
		with mock.patch.object(script_actions, "chat_line", side_effect=OSError("busy")), mock.patch.object(script_runs, "_describe", return_value="ok"), \
		     contextlib.redirect_stderr(io.StringIO()):
			script_runs.report("r1")
		self.assertFalse(script_runs._load()["r1"].get("chatted"))

	def test_build_behind_a_flag_is_not_a_clean(self):
		def much(line):
			return disk_guard._writes_much(shell_commands.read(line, TMP)[0])
		self.assertEqual([much("make -s all clean"), much("make -s clean"), much("make -C sub clean")], [True, False, False])


if __name__ == "__main__":
	unittest.main()
