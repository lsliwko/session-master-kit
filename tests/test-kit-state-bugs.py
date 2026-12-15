#!/usr/bin/env python3
"""Locks, fence tokens and damaged lines at the callers of the state files: a busy guard lock ends a command with an error and lets a hook go
on without its write, a fence token is never handed out twice, damaged ledger and inbox lines stay readable or are kept, one-time
announcements are not repeated, temp files do not stay behind, the pid file of a dashboard started by hand, the limit of plugin output files.
Usage: python3 -I tests/test-kit-state-bugs.py [KIT_ROOT]"""
import contextlib
import glob
import importlib.util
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
import types
import unittest
import urllib.request
from unittest import mock

sys.dont_write_bytecode = True
ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
	spec = importlib.util.spec_from_file_location(name, os.path.join(PROJ, *parts))
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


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
def held(path, seconds=6):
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
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, script)] + list(args), cwd=PROJ, env=env, timeout=90,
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


class GuardLock(Case):
	"""A guard lock that stays busy."""

	def test_lock_ex_timeout(self):
		"""platform_compat.lock_ex returns False after its timeout on every system."""
		path = os.path.join(STATE, "x.lock")
		with held(path), open(path, "a+") as f:
			t0 = time.monotonic()
			self.assertFalse(PC.lock_ex(f, timeout=0.3))
			self.assertLess(time.monotonic() - t0, 3)
		with open(path, "a+") as f:
			self.assertTrue(PC.lock_ex(f, timeout=0.3))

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
			with self.subTest(name), mock.patch.object(SF, "COMMAND_WAIT", 0.2), held(M.GUARD, 60), \
			     mock.patch.object(M, "session_pid_and_provider", return_value=(os.getppid() or 1, M.P.DEFAULT_PROVIDER)):
				with self.assertRaises(SF.LockTimeout):
					quiet(call)
				self.assertEqual({p: get(p) for p in before}, before)

	def test_command_error_text(self):
		"""A command that waited too long ends with one line and a non-zero exit code."""
		code = "import runpy,sys;sys.path.insert(0,sys.argv[1]);sys.argv=[sys.argv[1]+'/master.py','post','--from','me','text'];import platform_compat as p;" \
		       "sys.modules['smk_platform_compat']=p;p.state_files().COMMAND_WAIT=0.2;runpy.run_path(sys.argv[0],run_name='__main__')"
		with held(M.GUARD, 120):
			r = subprocess.run([sys.executable, "-I", "-c", code, KIT], cwd=PROJ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
		self.assertEqual(r.returncode, 1)
		self.assertIn(b"ERROR: ", r.stderr)
		self.assertIn(b"is locked by another process", r.stderr)
		self.assertNotIn(b"Traceback", r.stderr)

	def test_hook_skips_its_write(self):
		"""The agent hook ends after about 2 s with exit code 0 and registers nothing."""
		data = {"hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_response": {"agentId": "abcd1234"},
		        "tool_input": {"prompt": "Status file: docs/agent-status/job1.md", "description": "d"}}
		with held(M.GUARD, 25):
			rc, _, err, took = run("agent-hook", data=data)
			self.assertEqual(rc, 0, err)
			self.assertLess(took, 20)
			self.assertEqual(M.read_procs(), [])
		rc, _, err, _ = run("agent-hook", data=data)
		self.assertEqual([e["agent"] for e in M.read_procs()], ["job1"], err)

	def test_hook_still_blocks_protected_files(self):
		"""When the election of a master cannot get the lock, a write of a protected file is denied, not let through."""
		self.dead_master()
		data = {"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": os.path.join(PROJ, M.PROTECTED_FILES[0])}}
		with held(M.GUARD, 25):
			rc, out, err, took = run("hook", data=data)
		self.assertLess(took, 20)
		self.assertIn("BLOCKED (master lock)", out + err)
		self.assertIn("UNKNOWN", out + err)
		self.assertNotEqual(rc, 1, err)

	def test_stored_post_is_not_an_error(self):
		"""A lock that is busy only after the post was stored does not fail the post (a repeated call would store it twice)."""
		with mock.patch.object(M, "live_lock", side_effect=SF.LockTimeout("busy")):
			n, _, _ = quiet(M.post, "me", "text")
		self.assertEqual((n, len(M.read_inbox()[0])), (1, 1))

	def test_detached_watcher_keeps_waiting(self):
		"""The after-demo watcher has no caller that could repeat it: it waits longer than a command."""
		with mock.patch.object(SF, "COMMAND_WAIT", 0.2), held(M.GUARD, 1):
			quiet(M.after_demo_watch)
		self.assertIn(b"queue empty", get(M.AFTER_LOG))

	def test_plugin_file_lock(self):
		"""providers.file_lock does not run its body while another process holds the lock."""
		path, ran = os.path.join(STATE, "p.json"), []
		with held(path + ".lock"):
			with self.assertRaises(OSError), M.P.file_lock(path):
				ran.append(1)
		with M.P.file_lock(path):
			ran.append(2)
		self.assertEqual(ran, [2])

	def test_index_watch_start(self):
		"""index-watch.py start starts no watcher without the lock."""
		W = load("index_watch_t", "session-master-kit", "index-watch.py")
		with mock.patch.object(W.PC, "lock_ex", return_value=False), mock.patch.object(W.subprocess, "Popen") as popen:
			with self.assertRaises(SystemExit):
				quiet(W.cmd_start, types.SimpleNamespace(every=10))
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
			with self.assertRaisesRegex(SystemExit, "Lock unchanged"):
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

	def activity(self, max_lines):
		"""Register the activity log with a stand-in api; return (event callback, file)."""
		A = load("activity_t", "examples", "plugins", "activity_log.py")
		events = {}
		api = mock.MagicMock()
		api.config.return_value = {"max_lines": max_lines}
		api.state_path.side_effect = lambda name: os.path.join(STATE, name)
		api.on.side_effect = lambda name, fn: events.setdefault(name, fn)
		A.register(api)
		return events["t_add"], os.path.join(STATE, "events.jsonl")

	def test_activity_log(self):
		"""Activity log: a trim keeps torn lines, uses no shared temp name and never runs without the lock."""
		record, path = self.activity(4)
		put(path, b'{"event": "a"}\n{"event": "b"}\n{"torn')
		os.mkdir(path + ".tmp")
		for i in range(2):
			quiet(record, {"event": "t_add", "id": i})
		self.assertEqual([l.split(b",")[0] for l in get(path).splitlines()], [b'{"event": "b"}', b'{"torn', b'{"event": "t_add"', b'{"event": "t_add"'])
		before = get(path)
		with held(path + ".lock"), self.assertRaises(SF.LockTimeout):
			record({"event": "t_add", "id": 9})
		self.assertEqual(get(path), before)

	def test_model_quality(self):
		"""Model quality store: a record after a cut last line is readable."""
		Q = load("model_quality_t", "session-master-kit", "model_quality.py")
		Q.record_task_outcome(PROJ, 1, quality=3)
		path = Q._store_path(PROJ, None)
		self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
		put(path, get(path) + b'{"task_id": "2", "qua')
		Q.record_task_outcome(PROJ, 3, quality=4)
		self.assertEqual([r["task_id"] for r in quiet(Q.load_records, PROJ)[0]], ["1", "3"])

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

	def test_dashboard_started_by_hand(self):
		"""dashboard.py started without SESSION_MASTER_PROJECT_DIR is found and stopped by `dashboard --stop`."""
		with socket.socket() as s:
			s.bind(("127.0.0.1", 0))
			port = s.getsockname()[1]
		env = {k: v for k, v in os.environ.items() if k != "SESSION_MASTER_PROJECT_DIR"}
		srv = subprocess.Popen([sys.executable, "-I", os.path.join(KIT, "dashboard.py"), "--port", str(port)], cwd=PROJ, env=env,
		                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		try:
			end = time.monotonic() + 40
			while True:
				try:
					urllib.request.urlopen("http://127.0.0.1:%d/v2/dashboard" % port, timeout=20).close()
					break
				except OSError:
					self.assertLess(time.monotonic(), end, "the dashboard does not answer")
					time.sleep(0.2)
			rc, out, err, _ = run("dashboard", "--stop", "--dir", PROJ, "--port", str(port), script="kit_cli.py", env=env)
			self.assertEqual(rc, 0, out + err)
			srv.wait(20)
		finally:
			if srv.poll() is None:
				srv.kill()
			srv.wait()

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

	def test_best_effort_lock_has_a_limit(self):
		"""lock_best_effort returns after its timeout when the lock stays busy."""
		path = os.path.join(STATE, "busy.lock")
		with held(path):
			with open(path, "a+") as f:
				t0 = time.monotonic()
				PC.lock_best_effort(f, 0.3)
				self.assertLess(time.monotonic() - t0, 4)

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


if __name__ == "__main__":
	try:
		unittest.main(verbosity=2)
	finally:
		os.chdir(ROOT)
		shutil.rmtree(T, ignore_errors=True)
