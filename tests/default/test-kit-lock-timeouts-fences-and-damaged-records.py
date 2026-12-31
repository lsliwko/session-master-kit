#!/usr/bin/env python3
"""Locks, fence tokens and damaged lines at the callers of the state files: a busy guard lock ends a command with an error and lets a hook go
on without its write, a fence token is never handed out twice, damaged ledger and inbox lines stay readable or are kept, one-time
announcements are not repeated, temp files do not stay behind, the pid file of a dashboard started by hand, the limit of plugin output files.
Usage: python3 -I tests/default/test-kit-lock-timeouts-fences-and-damaged-records.py [KIT_ROOT]"""
import contextlib
import glob
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.dont_write_bytecode = True
ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitstatebugs-"))
PROJ, STATE = os.path.join(T, "proj"), os.path.join(T, "state")
KIT = os.path.join(PROJ, "session-master-kit")
shutil.copytree(ROOT, PROJ, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", ".state", "node_modules"))
for _d in (STATE, os.path.join(PROJ, ".claude"), os.path.join(PROJ, "docs", "agent-status")):
	os.makedirs(_d, exist_ok=True)
for _k in [k for k in os.environ if k.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_"))]:
	del os.environ[_k]
os.environ.update(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
                  MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", SESSION_MASTER_KIT_LEDGER_OK="1")
os.chdir(PROJ)
sys.path.insert(0, KIT)
import master as M	# noqa: E402

PC, SF = M.PC, M.PC.state_files()
L = M._submod("ledger")
GONE = subprocess.Popen([sys.executable, "-I", "-c", "pass"])
GONE.wait()


def load(name, *parts):
	"""Load the file PARTS of the project copy as the module NAME."""
	return tkit.load_path(name, os.path.join(PROJ, *parts))


def put(path, data):
	"""Write DATA (bytes, text or JSON value) to PATH."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "wb") as f:
		f.write(data if isinstance(data, bytes) else (data if isinstance(data, str) else json.dumps(data)).encode("utf-8"))


def get(path):
	"""Return the bytes of PATH, None when it is missing."""
	try:
		with open(path, "rb") as f:
			return f.read()
	except FileNotFoundError:
		return None


@contextlib.contextmanager
def held(path, seconds=None):
	"""Hold the lock file PATH for the block, at most SECONDS (code that waits without a limit then goes on and fails its check)."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	f = open(path, "a+")
	assert PC.lock_ex(f)
	end = threading.Event()

	def release():
		"""Free the lock at the end of the block or after SECONDS."""
		end.wait(seconds)
		PC.lock_un(f)
		f.close()
	t = threading.Thread(target=release, daemon=True)
	t.start()
	try:
		yield
	finally:
		end.set()
		t.join()


def quiet(fn, *a, **k):
	"""Call FN and return (result, stdout, stderr)."""
	out, err = io.StringIO(), io.StringIO()
	with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
		r = fn(*a, **k)
	return r, out.getvalue(), err.getvalue()


def run(*args, data=None, script="master.py", env=None):
	"""Run a kit script in the project with DATA on stdin; return (exit code, stdout, stderr, seconds)."""
	t0 = time.monotonic()
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, script)] + list(args), cwd=PROJ, env=env, timeout=450,
	                   input=json.dumps(data or {}).encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace"), time.monotonic() - t0


class Case(unittest.TestCase):
	"""An empty state folder and ledger per test; this process is the live master (fence 5)."""

	def setUp(self):
		"""Reset the state and the number of already reported lines."""
		shutil.rmtree(STATE, ignore_errors=True)
		os.makedirs(STATE)
		for name in os.listdir(os.path.join(PROJ, "docs")):
			if name.endswith((".jsonl", ".md")):
				os.remove(os.path.join(PROJ, "docs", name))
		SF._REPORTED.clear()
		self.lock = {"name": "boss", "pid": os.getpid(), "lstart": M.proc_start_time(os.getpid()), "fence_token": 5}
		put(M.LOCK, self.lock)
		put(M.FENCE_FILE, "5")
		me = mock.patch.object(M, "session_pid", return_value=os.getpid())
		me.start()
		self.addCleanup(me.stop)

	def dead_master(self, **extra):
		"""Replace the live master by one whose process is gone."""
		put(M.LOCK, dict({"name": "old", "pid": GONE.pid, "lstart": "Mon Jan  1 00:00:00 2001", "fence_token": 5}, **extra))


class LockProcessIdentity(unittest.TestCase):
	"""Exercise the platform readers without relying on any live PID."""

	def test_start_sources(self):
		"""Read fresh Windows, procfs and ps tokens, keeping invisible processes distinct from missing ones."""
		with mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC, "_win_start", side_effect=["A", "B"]):
			self.assertEqual([PC.lock_process_start(47) for _ in range(2)], ["A", "B"])
		row = {"pid": 47, "start": "A"}
		with mock.patch.object(PC, "PLATFORM", "linux"), mock.patch.object(PC, "has_proc", return_value=True), \
		     mock.patch.object(PC, "_row_proc", return_value=row):
			self.assertEqual(PC.lock_process_start(47), "A")
		with mock.patch.object(PC, "PLATFORM", "darwin"), mock.patch.object(PC, "_rows_ps", side_effect=[[row], [], []]), \
		     mock.patch.object(PC, "pid_alive", side_effect=[None, False]):
			self.assertEqual([PC.lock_process_start(47) for _ in range(3)], ["A", None, ""])

	def test_self_cache_tracks_pid(self):
		"""Refresh the cached token after a fork and tolerate missing process information."""
		with mock.patch.object(SF, "_LOCK_SELF", (None, None)), mock.patch.object(os, "getpid", side_effect=[47, 47, 48]), \
		     mock.patch.object(PC, "lock_process_start", side_effect=["A", PermissionError()]):
			self.assertEqual([SF.lock_identity() for _ in range(3)], [(47, "A"), (47, "A"), (48, None)])


class LockOwners(unittest.TestCase):
	"""Use real independent handles, a fixed wall clock and explicit process identities."""

	def setUp(self):
		"""Keep the fixture independent of host PIDs and process visibility."""
		folder = tempfile.TemporaryDirectory(dir=T)
		self.addCleanup(folder.cleanup)
		self.path = os.path.join(folder.name, "state")
		for patch in (mock.patch.object(SF, "lock_identity", return_value=(47, "start-A")),
		              mock.patch.object(PC, "lock_process_start", return_value="start-A"),
		              mock.patch.object(time, "time", return_value=1000)):
			patch.start()
			self.addCleanup(patch.stop)

	def test_contention_and_release(self):
		"""Measure the actual backoff, including overshoot, without sleeping or writing the protected file."""
		put(self.path, {"before": 1})
		with SF.locked(self.path, wait=0) as owner:
			clock = [5.0]
			def advance(delay):
				"""Advance a virtual monotonic clock."""
				clock[0] += delay
			with mock.patch.object(time, "time", return_value=1012), mock.patch.object(time, "monotonic", side_effect=lambda: clock[0]), \
			     mock.patch.object(time, "sleep", side_effect=advance), mock.patch.object(PC, "backoff", return_value=0.0625):
				with self.assertRaises(SF.LockTimeout) as error:
					SF.update_json(self.path, lambda old: self.fail("entered"), wait=0.1)
				info = SF.lock_info(owner.path)
				self.assertEqual(info, dict(pid=47, lstart="start-A", acquired=1000, owner_state="alive", held_seconds=12, waited_seconds=None))
				self.assertEqual(error.exception.details, dict(info, waited_seconds=0.125))
				for text in ("pid=47", "lstart=start-A", "1970-01-01T00:16:40Z", "held 12.00 s", "waited 0.12 s"):
					self.assertIn(text, str(error.exception))
			self.assertEqual(SF.read_json(self.path), {"before": 1})
		self.assertIsNone(SF.lock_info(owner.path))
		with mock.patch.object(SF, "lock_identity", return_value=(48, None)), SF.locked(self.path, wait=0):
			self.assertEqual(SF.lock_info(owner.path)["pid"], 48)
			self.assertEqual(SF.lock_info(owner.path)["owner_state"], "unknown")
		self.assertEqual(sorted(os.listdir(os.path.dirname(self.path))), ["state", "state.lock"])

	def test_master_timeout_with_busy_log(self):
		"""Direct guard callers record a bounded observation even without the CLI. A busy log drops the next one."""
		folder = os.path.dirname(self.path)
		path, log = os.path.join(folder, "master.json"), os.path.join(folder, "hook-errors.log")
		with SF.locked(path, suffix=".flock"), mock.patch.object(time, "time", return_value=1012):
			for busy in (False, True):
				with SF.locked(log) if busy else contextlib.nullcontext():
					clock = iter([5])
					with mock.patch.object(time, "monotonic", side_effect=lambda: next(clock, 35)), self.assertRaises(SF.LockTimeout) as error:
						with SF.locked(path, wait=30, suffix=".flock"):
							self.fail("entered")
					self.assertEqual(error.exception.details["waited_seconds"], 30)
		lines = get(log).decode().splitlines()
		self.assertEqual(len(lines), 1)
		self.assertIn("waited_seconds=30.000 recorded_owner_pid=47 owner_state=alive acquired=1000 held_seconds=12", lines[0])
		self.assertNotIn("start-A", lines[0])

	def test_recycled_stale_and_invisible(self):
		"""No identity observation permits a second writer, including on the special master guard."""
		from smk.session import locking
		path = os.path.join(os.path.dirname(self.path), "master.json.flock")
		with open(path, "a+") as owner, open(path, "a+") as waiter:
			locking.lock_ex(owner, 0)
			for current, expected in (("start-B", "recycled"), ("", "stale"), (None, "unknown"), ("0", "unknown")):
				with self.subTest(current=current), mock.patch.object(PC, "lock_process_start", return_value=current):
					with self.assertRaises(SF.LockTimeout) as error:
						locking.lock_ex(waiter, 0)
					self.assertIn(expected, str(error.exception))
					self.assertEqual(error.exception.details["owner_state"], expected)
					self.assertFalse(PC.lock_try(waiter))
		self.assertIsNone(SF.lock_info(path))

	def test_missing_or_invalid_metadata(self):
		"""Legacy, foreign and torn records leave the timeout and the guard intact."""
		path = self.path + ".lock"
		self.assertIsNone(SF.lock_info(path))
		self.assertFalse(os.path.exists(path))
		for raw in (b"", b"foreign", b"\0SMK1 {", b'\0SMK1 {"pid":false,"acquired":1e500}'):
			put(path, raw)
			with self.subTest(raw=raw), held(path):
				with self.assertRaises(SF.LockTimeout) as error:
					with SF.locked(self.path, wait=0):
						self.fail("entered")
				self.assertEqual(error.exception.details["owner_state"], "unknown")
				self.assertNotIn("pid=", str(error.exception))
			self.assertEqual(get(path), raw)
		put(path, b"foreign")
		with SF.locked(self.path, wait=0):
			pass
		self.assertEqual(get(path), b"foreign")	# read after the release: Windows locks the bytes against other handles

	def test_provider_and_failed_metadata_io(self):
		"""Provider timeouts close the losing handle, and failed diagnostic I/O cannot prevent release."""
		from smk.providers.files import file_lock
		with file_lock(self.path) as owner:
			with mock.patch.object(PC, "lock_ex", return_value=False) as attempt:
				waiter = file_lock(self.path)
				with self.assertRaises(SF.LockTimeout) as error:
					waiter.__enter__()
				attempt.assert_called_once_with(waiter.f, timeout=2.0)
				self.assertTrue(waiter.f.closed)
				self.assertEqual(error.exception.details["pid"], 47)
		self.assertIsNone(SF.lock_info(owner.path))
		with mock.patch.object(os, "ftruncate", side_effect=OSError("denied")), SF.locked(self.path, wait=0):
			with mock.patch.object(os, "read", side_effect=OSError("denied")), self.assertRaises(SF.LockTimeout):
				SF.locked(self.path, wait=0).__enter__()
		self.assertIsNone(SF.lock_info(owner.path))

	def test_provider_acquisition_error(self):
		"""Do not enter the protected body when the opened lock cannot be acquired."""
		from smk.providers.files import file_lock
		waiter = file_lock(self.path)
		with mock.patch.object(PC, "lock_ex", side_effect=OSError("lock unavailable")):
			with self.assertRaisesRegex(OSError, "lock unavailable"):
				with waiter:
					self.fail("entered without acquiring the lock")
		self.assertTrue(waiter.f.closed)

	def test_invalid_lease_times(self):
		"""Unusable clock fields cannot authorize reclamation or prevent timeout diagnostics."""
		from smk.session import leases
		for key in ("ttl", "heartbeat"):
			for value in ("bad", [], -1, "NaN", "inf", 10**400, True):
				record = dict(pid=47, heartbeat=999, ttl=30)
				record[key] = value
				put(self.path, record)
				with self.subTest(key=key, value=value), mock.patch.object(leases.processes, "owner_state", return_value="dead"):
					self.assertEqual(leases.lease_state(self.path), "unknown")
					with self.assertRaises(TimeoutError) as error:
						leases.lease_acquire(self.path, timeout=0)
					self.assertEqual(error.exception.details["pid"], 47)
					self.assertEqual(leases._lease_read(self.path), record)

	def test_lease_heartbeat_and_release(self):
		"""A heartbeat preserves acquisition time. Only the token holder can remove the lease."""
		from smk.session import leases
		with mock.patch.object(leases.processes, "proc_start_time", return_value="start-A"):
			token = leases.lease_acquire(self.path, holder="worker", timeout=0)
			with mock.patch.object(time, "time", return_value=1008):
				self.assertTrue(leases.lease_heartbeat(self.path, token))
				with mock.patch.object(PC, "lock_process_start", return_value="start-B"), self.assertRaises(TimeoutError) as error:
					leases.lease_acquire(self.path, timeout=0)
				self.assertIn("held by worker", str(error.exception))
				self.assertEqual(error.exception.details["held_seconds"], 8)
				self.assertEqual(error.exception.details["owner_state"], "recycled")
				self.assertEqual(leases._lease_read(self.path), token)
			leases.lease_release(self.path, token)
			self.assertFalse(os.path.exists(self.path))

	def test_legacy_lease_and_clock_rollback(self):
		"""Never infer acquisition time from a heartbeat or display a negative duration."""
		from smk.session import leases
		for extra in ({}, {"acquired": 1010}):
			record = dict(pid=47, heartbeat=999, holder="worker", **extra)
			put(self.path, record)
			with mock.patch.object(leases.processes, "proc_start_time", return_value="start-A"), self.assertRaises(TimeoutError) as error:
				leases.lease_acquire(self.path, timeout=0)
			self.assertIsNone(error.exception.details["held_seconds"])
			self.assertEqual(error.exception.details["owner_state"], "unknown")
			self.assertEqual(leases._lease_read(self.path), record)

	def test_lease_guard_timeout_closes_file(self):
		"""Failed context entry closes just the waiter and leaves the guard locked."""
		from smk.session import leases
		guard = leases._LeaseGuard(self.path)
		with held(guard.path), mock.patch.object(leases.locking, "LOCK_WAIT", 0):
			with self.assertRaises(SF.LockTimeout):
				guard.__enter__()
			self.assertTrue(guard.f.closed)
			self.assertIsNotNone(SF.lock_info(guard.path))


class GuardLock(Case):
	"""A guard lock that stays busy."""

	def test_brief_busy_guard_retry(self):
		"""A virtual clock covers transient contention, a real timeout and a nonblocking attempt."""
		from smk.session import locking
		for release, wait in ((0.01, 0.2), (0.15, 0.2), (1, 0.03), (1, 0)):
			# Each simulated holder starts with an empty legacy guard.
			put(M.GUARD, b"")
			with self.subTest(release=release, wait=wait), open(M.GUARD, "a+") as guard:
				now, delays = [0.0], []
				def sleep(delay):
					delays.append(delay)
					now[0] += delay
				with mock.patch.object(locking.time, "monotonic", side_effect=lambda: now[0]), \
				     mock.patch.object(locking.time, "sleep", side_effect=sleep), \
				     mock.patch.object(PC, "lock_try", side_effect=lambda f: now[0] >= release) as attempt, \
				     mock.patch.object(locking, "LOCK_WAIT", wait):
					if release < wait:
						locking.lock_ex(guard)
						self.assertGreaterEqual(now[0], release)
						self.assertGreater(attempt.call_count, 1)
					else:
						with self.assertRaises(SF.LockTimeout) as error:
							locking.lock_ex(guard)
						self.assertEqual(str(error.exception), "%s is locked by another process (waited %s)" % (M.GUARD, PC.format_seconds(wait)))
						self.assertAlmostEqual(now[0], wait)
					self.assertLessEqual(now[0], wait)
					self.assertTrue(all(0 < d <= 0.025 for d in delays))
					if not wait:
						self.assertEqual(attempt.call_count, 1)

	def test_commands_write_nothing(self):
		"""Every command that needs the guard lock raises LockTimeout and leaves its files as they are."""
		put(M.INBOX, '{"ts": "2026-01-01 10:00", "from": "a", "text": "one"}\n')
		put(M.PROCS, [])
		calls = {"post": lambda: M.post("me", "text"), "ack": lambda: M.ack(1), "agent_done": lambda: M.agent_done("a1"),
		         "agent_add": lambda: M.agent_add("me", "a1", "what", "docs/agent-status/a1.md"),
		         "proc_add": lambda: M.proc_add("me", os.getpid(), "what"), "claim": lambda: M.claim("new"),
		         "after_demo_clear": M.after_demo_clear, "ledger_append": lambda: L.ledger_append([{"kind": "t", "id": 1, "event": "note"}]),
		         "archive_state": lambda: M._submod("archiver").archive_state(0)}
		before = {p: get(p) for p in (M.INBOX, M.PROCS, M.LOCK, M.FENCE_FILE, M.CURSOR, M.AFTER_Q, L.ledger_path())}
		for name, call in calls.items():
			with self.subTest(name), mock.patch.object(SF, "COMMAND_WAIT", 0), held(M.GUARD), \
			     mock.patch.object(M, "session_pid_and_provider", return_value=(os.getppid() or 1, M.P.DEFAULT_PROVIDER)):
				with self.assertRaises(SF.LockTimeout):
					quiet(call)
				self.assertEqual({p: get(p) for p in before}, before)

	def test_command_error_text(self):
		"""A command that waited too long ends with one line and a non-zero exit code."""
		code = "import runpy,sys;sys.path.insert(0,sys.argv[1]);sys.argv=[sys.argv[1]+'/master.py','post','--from','private-name','private-text'];import platform_compat as p;" \
		       "sys.modules['smk_platform_compat']=p;p.state_files().COMMAND_WAIT=0.2;runpy.run_path(sys.argv[0],run_name='__main__')"
		with SF.locked(M.LOCK, suffix=".flock"):
			r = subprocess.run([sys.executable, "-I", "-c", code, KIT], cwd=PROJ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
		self.assertEqual(r.returncode, 1)
		self.assertIn(b"ERROR: ", r.stderr)
		self.assertIn(b"is locked by another process", r.stderr)
		self.assertNotIn(b"Traceback", r.stderr)
		log = get(os.path.join(STATE, "hook-errors.log")).decode()
		self.assertEqual(len(log.splitlines()), 1)
		self.assertIn("LockTimeout lock=master.json.flock command=post waiter_pid=", log)
		self.assertIn("recorded_owner_pid=%d " % os.getpid(), log)
		self.assertRegex(log, r"acquired=\d+.* held_seconds=\d+")
		self.assertIn("waited_seconds=", log)
		for secret in ("private-", "--from", STATE, "lstart"):
			self.assertNotIn(secret, log)

	def test_guard_diagnostic_failures(self):
		"""A failed diagnostic cannot replace a timeout or allow entry. Probes and previews stay silent."""
		from smk.session import locking
		with SF.locked(M.LOCK, suffix=".flock"), mock.patch.object(SF, "log_error", side_effect=PermissionError()) as log:
			for dry_run, wait in ((True, 0.01), (False, 0), (False, 0.01)):
				with self.assertRaises(SF.LockTimeout) as error, locking.master_guard(M.GUARD, dry_run, wait):
					self.fail("entered")
				self.assertEqual(error.exception.details["pid"], os.getpid())
				self.assertIn("is locked by another process", str(error.exception))
			log.assert_called_once()
		self.assertIsNone(SF.lock_info(M.GUARD))

	def test_stored_post_is_not_an_error(self):
		"""A lock that is busy only after the post was stored does not fail the post (a repeated call would store it twice)."""
		with mock.patch.object(M, "live_lock", side_effect=SF.LockTimeout("busy")):
			n, _, _ = quiet(M.post, "me", "text")
		self.assertEqual((n, len(M.read_inbox()[0])), (1, 1))

	def test_plugin_file_lock(self):
		"""providers.file_lock does not run its body while another process holds the lock."""
		path, ran = os.path.join(STATE, "p.json"), []
		lock = M.P.PC.lock_ex
		with held(path + ".lock"), mock.patch.object(M.P.PC, "lock_ex", side_effect=lambda f, timeout: lock(f, timeout=0)):
			with self.assertRaises(OSError), M.P.file_lock(path):
				ran.append(1)
		with M.P.file_lock(path):
			ran.append(2)
		self.assertEqual(ran, [2])

	def test_index_watch_start(self):
		"""index-watch.py start starts no watcher without the lock."""
		W = load("index_watch_t", "session-master-kit", "index-watch.py")
		with mock.patch.object(W.PC.state_files().locked, "__enter__", side_effect=SF.LockTimeout("busy")), \
		     mock.patch.object(sys, "argv", [W.SCRIPT, "start", "--every", "10"]), mock.patch.object(W.subprocess, "Popen") as popen:
			with self.assertRaisesRegex(M.KitError, "index-watch: busy"):
				quiet(W.main)
		popen.assert_not_called()


class Fence(Case):
	"""Fence tokens after the loss of master-fence.token."""

	def next(self, old=None):
		"""Allocate a token as claim does."""
		return quiet(M._next_fence_token, old)[0]

	def test_damaged_or_missing_file(self):
		"""The next token is above every recorded one, whichever file holds it."""
		rows = {"lock": (M.LOCK, b'{"name": "x", "fence_token": 41'), "backup": (M.LOCK + ".corrupt-20260101-000000", b'{"fence_token": 41, "na'),
		        "inbox": (M.INBOX, b'{"from": "a", "fence": 41, "text": "t"}\n{"from": "a"}\n'),
		        "inbox archive": (os.path.join(STATE, "archive", "master-inbox-2026-01.jsonl"), b'{"fence": 41}\n'),
		        "task loop": (os.path.join(STATE, "plugins", "task_progress", "task-loop-wanted.json"), b'{"fence_token": 41}'),
		        "ledger": (L.ledger_path(), b'{"kind": "t", "id": 1, "event": "note", "fence": 41}\n'),
		        "ledger archive": (os.path.join(os.path.dirname(L.ledger_path()), "archive", "ledger-2026-01.jsonl"), b'{"fence": 41}\n')}
		for what, (path, data) in rows.items():
			for content in (None, b"", b"4\x00\x00", b"-3"):
				with self.subTest(what, content=content):
					self.setUp()
					os.remove(M.LOCK)
					os.remove(M.FENCE_FILE)
					if content is not None:
						put(M.FENCE_FILE, content)
					put(path, data)
					self.assertEqual(self.next(), 42)
					self.assertEqual(self.next(), 43)
					if path.startswith(os.path.join(PROJ, "docs")):
						os.remove(path)

	def test_normal_cases(self):
		"""A valid file, an old lock that is ahead of it, and a project without any token."""
		self.assertEqual(self.next({"fence_token": 3}), 6)
		self.assertEqual(self.next({"fence_token": 9}), 10)
		os.remove(M.FENCE_FILE)
		os.remove(M.LOCK)
		self.assertEqual(self.next(), 1)

	def test_text_is_no_token(self):
		"""A number in the text of a post or task does not count."""
		os.remove(M.FENCE_FILE)
		os.remove(M.LOCK)
		put(M.INBOX, json.dumps({"from": "a", "text": 'says "fence": 900', "fence": 7}) + "\n")
		self.assertEqual(self.next(), 8)

	def test_unreadable_file(self):
		"""A fence file that cannot be read: claim ends with a message, an election leaves the owner unknown, nothing is written."""
		os.remove(M.FENCE_FILE)
		os.mkdir(M.FENCE_FILE)
		before = get(M.LOCK)
		with mock.patch.object(M, "session_pid_and_provider", return_value=(os.getppid() or 1, M.P.DEFAULT_PROVIDER)):
			with self.assertRaisesRegex(M.KitError, "Lock unchanged"):
				quiet(M.claim, "new")
		self.assertEqual(get(M.LOCK), before)
		self.dead_master()
		before = get(M.LOCK)
		with mock.patch.object(M, "repo_sessions", return_value=[(0, os.getpid())]):
			self.assertIn("UNKNOWN", quiet(M.master_blocks, os.getpid())[0])
		self.assertEqual(get(M.LOCK), before)


class Lines(Case):
	"""Damaged lines in JSONL files."""

	def test_notes_ledger(self):
		"""Notes: damaged lines are skipped and counted, their ids are not used again, a row after a cut line stays readable."""
		N = load("master_notes_t", "examples", "plugins", "master_notes.py")
		path = os.path.join(STATE, "notes.jsonl")
		put(path, b'{"note_id": "MI-0001", "event": "add"}\n[1]\nnot json\n{"note_id": "MI-0007", "event": "add", "text": "cu')
		rows, _, err = quiet(N._read_events, path)
		self.assertEqual([r["note_id"] for r in rows], ["MI-0001"])
		self.assertIn("3 damaged line(s)", err)
		self.assertEqual(N._next_id(path, N.NOTE_ID_RE, "note_id"), "MI-0008")
		N._append_line(path, {"request_id": "QREQ-0001", "event": "request"})
		self.assertEqual(quiet(N._read_events, path)[0][-1]["request_id"], "QREQ-0001")
		self.assertIn(b'"text": "cu\n', get(path))

	def test_model_quality(self):
		"""A cut-off last revision was never saved: reads leave it out, the next assessment write keeps its bytes aside unchanged
		and goes on. A damaged whole revision blocks assessment reads and writes until the original ledger is restored."""
		Q = load("model_quality_t", "session-master-kit", "model_quality.py")
		Q.record_task_outcome(PROJ, 1, quality=3)
		path = Q._store_path(PROJ, None)
		self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
		self.addCleanup(tkit.drop_ledger_database, path)
		before = get(path)
		cut = b'{"task_id": "2", "qua'
		put(path, before + cut)
		self.assertEqual([r["task_id"] for r in quiet(Q.load_records, PROJ)[0]], ["1"])
		self.assertEqual(get(path), before + cut)
		quiet(Q.record_task_outcome, PROJ, 3, quality=4)
		self.assertEqual([get(name) for name in glob.glob(os.path.join(PROJ, ".smk", "db", "*.sqlite.cut-*"))], [cut])
		self.assertTrue(get(path).startswith(before) and cut not in get(path))
		self.assertEqual([r["task_id"] for r in quiet(Q.load_records, PROJ)[0]], ["1", "3"])
		before = get(path)
		damaged = before + cut + b"\n"
		put(path, damaged)
		with self.assertRaisesRegex(M.KitError, "Unreadable ledger revision"):
			Q.record_task_outcome(PROJ, 5, quality=4)
		with self.assertRaisesRegex(M.KitError, "Unreadable ledger revision"):
			Q.load_records(PROJ)
		self.assertEqual(get(path), damaged)
		put(path, before)
		Q.record_task_outcome(PROJ, 5, quality=4)
		self.assertEqual([r["task_id"] for r in quiet(Q.load_records, PROJ)[0]], ["1", "3", "5"])

	def test_inbox_archive_keeps_the_original(self):
		"""archive-state: a damaged inbox line is kept unchanged beside the archive, once; the inbox holds its placeholder."""
		bad = b'{"ts": "2026-01-16", "from": "t", "text": "' + b"x" * 5000 + b"\xff"
		odd = b'{"ts": "2026-01-17 10:00", "from": "t", "text": "caf\xe9"}'
		put(M.INBOX, b'{"ts": "2026-01-01 10:00", "from": "t", "text": "a"}\n{"ts": "2026-01-01 11:00", "from": "t", "text": "b"}\n' + bad + b"\n" + odd + b"\n")
		A = M._submod("archiver")
		kept = os.path.join(STATE, "archive", "damaged-inbox-lines.jsonl")
		put(M.CURSOR, "1")
		self.assertEqual(quiet(A.archive_state, 1, ["inbox"], True)[0]["inbox"]["archived"], 1)
		self.assertIsNone(get(kept), "a dry run writes nothing")
		for left in (3, 2):
			put(M.CURSOR, "1")
			quiet(A.archive_state, 1, ["inbox"])
			self.assertEqual(len(M.read_inbox()[0]), left)
			self.assertEqual(get(kept), bad + b"\n" + odd + b"\n")
		self.assertTrue(M.read_inbox()[0][0]["corrupt"])


class Once(Case):
	"""Announcements that are made once."""

	def test_watchdog(self):
		"""A missed lock announces nothing, so the agent is announced exactly once."""
		with mock.patch.object(M, "agents_stalled", return_value=[("a1", "quiet", "a1@1")]), mock.patch.object(SF, "HOOK_WAIT", 0.2):
			lock = os.path.join(STATE, "watchdog.json.lock")
			with held(lock):
				got = [M.watchdog_lines()]
			got += [M.watchdog_lines(mark=False), M.watchdog_lines()]
			with held(lock):
				got += [M.watchdog_lines(), M.watchdog_lines(mark=False)]
		self.assertEqual([len(x) for x in got], [0, 1, 1, 0, 0])

	def test_close_nag(self):
		"""The same for the status files that wait to be closed."""
		with mock.patch.object(SF, "COMMAND_WAIT", 0.2):
			with held(os.path.join(STATE, "close-nag.json.lock")):
				got = [M._nag_once([("a1", "p", "why")])]
			got += [M._nag_once([("a1", "p", "why")]), M._nag_once([("a1", "p", "why")])]
		self.assertEqual([len(x) for x in got], [0, 1, 0])


class Files(Case):
	"""Files that stay behind or are missing."""

	def test_installer_temp_file(self):
		"""installer._atomic_write removes its temp file after an error and keeps the old file."""
		I = M._submod("installer")
		path = os.path.join(STATE, "inst", "a.py")
		put(path, "old")
		with mock.patch.object(I.PC, "replace_atomic", side_effect=PermissionError("open elsewhere")):
			with self.assertRaises(PermissionError):
				I._atomic_write(path, "new")
		self.assertEqual((os.listdir(os.path.dirname(path)), get(path)), (["a.py"], b"old"))

	def test_plugin_output_files(self):
		"""Maintenance keeps the newest output files per plugin and every one younger than an hour."""
		F = M._submod("maintenance_files")
		folder, now = os.path.join(STATE, "plugins", "p1"), time.time()
		names = ["run-20260101-000000-%d.%s.txt" % (i, k) for i in range(60) for k in ("stdout", "stderr")]
		for i, name in enumerate(names + ["run-notes.txt", "data.json"]):
			put(os.path.join(folder, name), "x")
			os.utime(os.path.join(folder, name), (now - 90000 + i, now - 90000 + i))
		put(os.path.join(STATE, "plugins", "p2", names[0]), "x")
		self.assertIn("would remove 20 output file(s)", " ".join(F.part_logs({}, True, now)[0]))
		self.assertEqual(len(os.listdir(folder)), 122)
		self.assertEqual(F.part_logs({}, False, now - 88000)[0], [])
		self.assertIn("removed 20 output file(s)", " ".join(F.part_logs({}, False, now)[0]))
		self.assertEqual(sorted(os.listdir(folder)), sorted(names[20:] + ["run-notes.txt", "data.json"]))
		self.assertEqual(len(glob.glob(os.path.join(STATE, "plugins", "p2", "*"))), 1)


class LockGaps(Case):
	"""Writers that took no lock, waited without a limit or lost a record."""

	def agent(self, name, **extra):
		"""Register a finished agent NAME (owner `other`) with a status file that ends with STATUS: DONE."""
		path = os.path.join(PROJ, "docs", "agent-status", name + ".md")
		put(path, "x\nSTATUS: DONE\n")
		M.write_procs([dict({"kind": "agent", "agent": name, "owner": "other", "status": path}, **extra)] + M.read_procs())

	def test_write_log_takes_the_lock(self):
		"""record_file_write appends under the lock of write-log.jsonl: a held lock skips the record, a free one writes it."""
		log = os.path.join(M.STATE, "write-log.jsonl")
		data = {"tool_name": "Write", "tool_input": {"file_path": os.path.join(T, "new.txt"), "content": "a\nb\n"}}
		with mock.patch.object(SF, "HOOK_WAIT", 0.3):
			with held(log + ".lock"):
				M.record_file_write(data)
			self.assertIsNone(get(log))
			M.record_file_write(data)
		self.assertEqual(len(get(log).splitlines()), 1)

	def test_after_demo_ids_stay_unique(self):
		"""after_demo_add numbers above every id in the queue and the done list when the counter file is damaged."""
		put(M.AFTER_SEQ, "garbage")
		put(M.AFTER_Q, [{"id": 7, "cmd": "x"}])
		put(M.AFTER_DONE, '{"id": 9, "cmd": "y"}\n')
		with mock.patch.object(M, "_watcher_running", return_value=True):
			seq, _, _ = quiet(M.after_demo_add, "true")
		self.assertEqual((seq, get(M.AFTER_SEQ)), (10, b"10"))

	def test_done_agent_claims_are_released(self):
		"""sync_status_done releases the file claims of an agent that was marked done while the lease was missed."""
		self.agent("gone", done=True)
		M.write_file_locks({"a.txt": {"owner": "gone", "pid": os.getpid(), "since": "now"},
		                    "b.txt": {"owner": "other", "pid": os.getpid(), "since": "now"}})
		quiet(M.sync_status_done)
		self.assertEqual(sorted(M.read_file_locks()), ["b.txt"])

	def test_report_marker_follows_the_post(self):
		"""forward_done_reports sets `reported` only after the post: a process killed before it leaves the report to the next call."""
		self.agent("a1")
		seen = []

		def post(sender, text, to=None):
			"""Record the registry entry while the post is in progress, then fail like a killed process."""
			seen.append(dict(M.read_procs()[0]))
			raise RuntimeError("killed")
		with mock.patch.object(M, "post", post):
			quiet(M.forward_done_reports)
		self.assertFalse(seen[0].get("reported"))
		self.assertFalse(M.read_procs()[0].get("reported"))
		n, _, _ = quiet(M.forward_done_reports)
		self.assertEqual((n, bool(M.read_procs()[0].get("reported"))), (1, True))

	def test_report_claim_of_a_dead_poster_is_taken_over(self):
		"""A fresh `reporting` claim holds the report back, an old one is taken over."""
		self.agent("a2", reporting=time.time())
		self.assertEqual(quiet(M.forward_done_reports)[0], 0)
		self.agent("a3", reporting=time.time() - 500)
		self.assertEqual(quiet(M.forward_done_reports)[0], 1)


class LockWaits(unittest.TestCase):
	"""An agent start waits out a busy master guard, and a timeout names the command of the holder."""

	def test_timeout_names_the_command_of_the_holder(self):
		"""The owner record carries the registered command name."""
		path = os.path.join(tempfile.mkdtemp(dir=T), "state")
		with mock.patch.object(SF, "LOCK_COMMAND", "task-loop"), SF.locked(path, suffix=".flock") as owner:
			self.assertEqual(SF.lock_info(owner.path)["command"], "task-loop")
			with self.assertRaises(SF.LockTimeout) as error, SF.locked(path, wait=0, suffix=".flock"):
				self.fail("entered")
		self.assertIn("command=task-loop", str(error.exception))
		with mock.patch.object(SF, "LOCK_COMMAND", "unknown"), SF.locked(path, suffix=".flock") as owner:
			self.assertNotIn("command", SF.lock_info(owner.path))

	def test_newest_post_of_a_start_waits_out_the_guard(self):
		"""A guard held for 5 (virtual) seconds does not end the read that an agent start makes."""
		from smk.session import batching, master_lock
		os.makedirs(os.path.dirname(M.GUARD), exist_ok=True)
		inbox = os.path.join(tempfile.mkdtemp(dir=T), "inbox.jsonl")  # without a file the read takes no lock
		open(inbox, "w").close()
		patch = mock.patch.object(master_lock, "INBOX", inbox)
		patch.start()
		self.addCleanup(patch.stop)
		owner = open(M.GUARD, "a+")
		self.addCleanup(owner.close)
		self.assertTrue(PC.lock_try(owner))
		clock = [100.0]

		def advance(delay):
			"""Advance a virtual clock; the holder releases after 5 seconds."""
			clock[0] += delay
			if clock[0] >= 105:
				owner.close()

		with mock.patch.object(time, "monotonic", side_effect=lambda: clock[0]), mock.patch.object(time, "sleep", side_effect=advance):
			self.assertEqual(batching.newest(), 0)
		self.assertTrue(owner.closed)


if __name__ == "__main__":
	try:
		unittest.main(verbosity=2)
	finally:
		os.chdir(ROOT)
		shutil.rmtree(T, ignore_errors=True)
