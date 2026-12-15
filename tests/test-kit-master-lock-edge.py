#!/usr/bin/env python3
"""Unit tests of master_lock.py edge paths (loaded in-process in a temp project): leases (acquire, timeout, stale takeover,
heartbeat, context manager, states), ps / proc / PowerShell process-table parsing with fakes, process snapshots, owner_state
branches, Windows command-line helpers, keep-awake command, load average, writes_protected, lock file reads, fence tokens.
Usage: python3 -I test-kit-master-lock-edge.py [KIT_ROOT]"""
import atexit
import importlib.util, json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="kitmle-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
shutil.copytree(ROOT / "session-master-kit", os.path.join(PROJ, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
for k in [k for k in os.environ if k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))]:
	del os.environ[k]
os.environ.update(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
                  MASTER_LEDGER_FILE=os.path.join(PROJ, "ledger.jsonl"), MASTER_QUESTIONS_FILE=os.path.join(PROJ, "q.md"),
                  MASTER_TASKS_FILE=os.path.join(PROJ, "t.md"))
spec = importlib.util.spec_from_file_location("kit_master_mle", os.path.join(PROJ, "session-master-kit", "master.py"))
M = importlib.util.module_from_spec(spec)
sys.modules["kit_master_mle"] = M
spec.loader.exec_module(M)
LEASE = os.path.join(TMP, "x.lease")
PROT = "/".join(["docs", "handover.md"])


def tearDownModule():
	"""Remove the temp project."""
	shutil.rmtree(TMP, ignore_errors=True)


def fake_run(stdout, rc=0):
	"""A subprocess.run replacement returning STDOUT."""
	return lambda *a, **k: subprocess.CompletedProcess(a, rc, stdout=stdout, stderr="" if isinstance(stdout, str) else b"")


class Leases(unittest.TestCase):
	"""lease_* functions and the lease context manager."""

	def setUp(self):
		"""No lease file."""
		if os.path.exists(LEASE):
			os.remove(LEASE)

	def _hb(self):
		"""Heartbeat stored in the lease file."""
		with open(LEASE) as f:
			return json.load(f)["heartbeat"]

	def test_acquire_release_heartbeat(self):
		"""Acquire creates the file; heartbeat refreshes it; a foreign token is refused; release removes only an own lease."""
		tok = M.lease_acquire(LEASE, ttl=5, holder="me")
		self.assertEqual(M.lease_state(LEASE, 5), "held")
		self.assertTrue(M.lease_heartbeat(LEASE, tok))
		self.assertFalse(M.lease_heartbeat(LEASE, dict(tok, token="other")))
		M.lease_release(LEASE, dict(tok, token="other"))
		self.assertTrue(os.path.exists(LEASE))
		M.lease_release(LEASE, tok)
		self.assertFalse(os.path.exists(LEASE))
		self.assertEqual(M.lease_state(LEASE), "free")

	def test_timeout_names_holder(self):
		"""A second acquire while the first is fresh times out and names the holder."""
		tok = M.lease_acquire(LEASE, ttl=30, holder="first")
		with self.assertRaises(TimeoutError) as cm:
			M.lease_acquire(LEASE, ttl=30, holder="second", timeout=0.3)
		self.assertIn("first", str(cm.exception))
		M.lease_release(LEASE, tok)

	def test_stale_lease_is_taken_over(self):
		"""A lease of a dead owner with an old heartbeat is reclaimed."""
		with open(LEASE, "w") as f:
			json.dump({"pid": 2147483000, "lstart": "x", "token": "t", "heartbeat": time.time() - 100, "ttl": 1, "holder": "dead"}, f)
		with mock.patch.object(M, "owner_state", return_value="dead"):
			self.assertEqual(M.lease_state(LEASE, 1), "stale")
			tok = M.lease_acquire(LEASE, ttl=1, holder="new", timeout=5)
		self.assertEqual(M.lease_state(LEASE, 1), "held")
		M.lease_release(LEASE, tok)

	def test_state_of_odd_files(self):
		"""Empty lease: unknown while young, stale after 2 TTL; live owner with an old heartbeat: alive; unknown owner: unknown."""
		open(LEASE, "w").close()
		self.assertEqual(M.lease_state(LEASE, 10), "unknown")
		self.assertEqual(M.lease_state(LEASE, 10, now=time.time() + 100), "stale")
		with open(LEASE, "w") as f:
			json.dump({"pid": os.getpid(), "heartbeat": 1, "ttl": 2}, f)
		with mock.patch.object(M, "owner_state", return_value="alive"):
			self.assertEqual(M.lease_state(LEASE), "alive")
		with mock.patch.object(M, "owner_state", return_value="unknown"):
			self.assertEqual(M.lease_state(LEASE), "unknown")
		open(LEASE, "w").close()
		with mock.patch.object(M.os.path, "getmtime", side_effect=OSError):
			self.assertEqual(M.lease_state(LEASE), "free")

	def test_permission_denied_forever_raises(self):
		"""A creation that is always denied (read-only folder) ends in OSError after 20 tries."""
		real = os.open

		def deny(p, *a, **k):
			"""os.open that refuses the lease path."""
			if p == LEASE:
				raise PermissionError
			return real(p, *a, **k)
		with mock.patch.object(M.os, "open", deny), mock.patch.object(M.time, "sleep"):
			with self.assertRaises(OSError):
				M.lease_acquire(LEASE, ttl=1, timeout=5)

	def test_context_manager_heartbeats(self):
		"""`with lease(...)` holds the lease inside the block, the heartbeat thread refreshes it, the file is gone afterwards."""
		with M.lease(LEASE, ttl=0.3, holder="cm"):
			t0 = self._hb()
			time.sleep(0.5)
			self.assertGreater(self._hb(), t0)
		self.assertFalse(os.path.exists(LEASE))


class ProcessTable(unittest.TestCase):
	"""Process-table readers with fakes."""

	def test_rows_ps(self):
		"""`ps` output is parsed; unparsable lines are skipped; a failing ps gives []."""
		line = "  123    1  01-02:03:04 Mon Dec 14 10:00:00 2026 /usr/bin/python3 -I x.py\n garbage line\n  7 1 bad Mon Dec 14 10:00:01 2026 cmd\n"
		with mock.patch.object(M.subprocess, "run", fake_run(line)):
			rows = M._rows_ps()
			self.assertEqual(len(M._rows_ps(123)), 2)
		self.assertEqual([r["pid"] for r in rows], [123, 7])
		self.assertEqual(rows[0]["age"], 86400 + 2 * 3600 + 3 * 60 + 4)
		self.assertEqual(rows[1]["age"], 0)
		with mock.patch.object(M.subprocess, "run", side_effect=OSError):
			self.assertEqual(M._rows_ps(), [])
		self.assertEqual(M.etime_seconds("5:07"), 307)

	def test_row_proc(self):
		"""/proc/PID/stat + cmdline are turned into a row; zombies, short stats and unreadable files give None; empty cmdline uses the name."""
		import io
		stat = "42 (my proc) S 7 " + " ".join(["0"] * 17) + " 5000 0"
		files = {"/proc/42/stat": stat.encode(), "/proc/42/cmdline": b"python\0-I\0x.py\0", "/proc/43/stat": stat.encode(),
		         "/proc/43/cmdline": b"", "/proc/44/stat": stat.replace(" S ", " Z ").encode(), "/proc/44/cmdline": b"z"}

		def fake_open(p, mode="r", *a, **k):
			"""open() over the FILES table."""
			if p in files:
				return io.BytesIO(files[p])
			raise FileNotFoundError(p)
		M.PC.open = fake_open
		try:
			r = M._row_proc(42, hz=100, up=1000.0)
			self.assertEqual((r["ppid"], r["cmd"], r["start"], r["age"]), (7, "python -I x.py", "5000", 950))
			self.assertEqual(M._row_proc(43, hz=100, up=1000.0)["cmd"], "[my proc]")
			self.assertIsNone(M._row_proc(44, hz=100, up=1000.0))
			self.assertIsNone(M._row_proc(45, hz=100, up=1000.0))
			files["/proc/uptime"] = b"2000.5 1"
			self.assertEqual(M._row_proc(42, hz=100)["age"], 1950)
			files["/proc/42/stat"] = b"42 (x) S 1 2"
			self.assertIsNone(M._row_proc(42, hz=100, up=1.0))
		finally:
			del M.PC.open

	def test_proc_rows_linux_branch(self):
		"""With /proc available proc_rows lists the numeric entries that have a row."""
		with mock.patch.object(M.PC, "has_proc", return_value=True), mock.patch.object(M.os, "listdir", return_value=["1", "abc", "2"]), \
		     mock.patch.object(M.PC, "_row_proc", side_effect=lambda n, hz, up: {"pid": n} if n == 1 else None), \
		     mock.patch.object(M.os, "sysconf", return_value=100, create=True):
			self.assertEqual(M.proc_rows(), [{"pid": 1}])

	def test_rows_win(self):
		"""The PowerShell JSON (list or single object) becomes rows; the result is cached; failures give []."""
		doc = json.dumps({"p": 5, "pp": 1, "c": "cmd.exe", "s": 0})
		M._WIN_CACHE[0], M._WIN_CACHE[1] = 0.0, []
		with mock.patch.object(M.subprocess, "run", fake_run(doc.encode())):
			rows = M._rows_win()
		self.assertEqual(rows[0]["pid"], 5)
		self.assertIs(M._rows_win(), rows)
		M._WIN_CACHE[0], M._WIN_CACHE[1] = 0.0, []
		with mock.patch.object(M.subprocess, "run", side_effect=OSError):
			self.assertEqual(M._rows_win(), [])
		M._WIN_CACHE[0], M._WIN_CACHE[1] = 0.0, []

	def test_snapshot_and_lookup(self):
		"""Inside a snapshot proc_row reads the table once, re-reads it after the max age; ps/alive/proc_start_time use it."""
		me = os.getpid()
		with M.proc_table_snapshot():
			with M.proc_table_snapshot():
				self.assertEqual(M.proc_row(me)["pid"], me)
			self.assertIsNone(M.proc_row(2147483000))
			self.assertTrue(M.alive(me))
			self.assertTrue(M.proc_start_time(me))
			self.assertEqual(M.ps(me)[0], M.proc_row(me)["ppid"])
			with mock.patch.object(M, "_PROC_SNAP_MAX_AGE", -1):
				self.assertEqual(M.proc_row(me)["pid"], me)
		self.assertIsNone(M._PROC_SNAP.rows)
		self.assertIsNone(M.proc_row("x"))
		self.assertFalse(M.alive(0))
		self.assertEqual(M.proc_start_time(2147483000), "")
		self.assertIsNone(M.ps(2147483000))

	def test_windows_lookups(self):
		"""Windows branches: proc_row from the PowerShell rows, is_detached by missing parent, no cwd, quote-aware tokens."""
		rows = [{"pid": 10, "ppid": 99, "cmd": '"C:\\Program Files\\x.exe" -a', "start": "1", "age": 1},
		        {"pid": 11, "ppid": 10, "cmd": "y", "start": "1", "age": 1}]
		with mock.patch.object(M.PC, "PLATFORM", "win32"), mock.patch.object(M.PC, "_rows_win", return_value=rows):
			self.assertEqual(M.proc_row(10)["pid"], 10)
			self.assertIsNone(M.proc_row(12))
			self.assertTrue(M.is_detached(10))
			self.assertFalse(M.is_detached(11))
			self.assertFalse(M.is_detached(12))
			self.assertIsNone(M.proc_cwd(10))
			self.assertEqual(M.cmd_tokens(rows[0]["cmd"]), ["C:\\Program Files\\x.exe", "-a"])
			self.assertEqual(M.exe_name('"C:\\Program Files\\X.EXE" -a'), "x")
			self.assertEqual(M.exe_name(""), "")
			self.assertEqual(M.keepawake_argv(5)[:2], [sys.executable, "-I"])
			rows.append({"pid": os.getpid(), "ppid": 1, "cmd": "me", "start": "1", "age": 1})
			with mock.patch.object(M, "proc_row", return_value=None):
				self.assertEqual(M.owner_state({"pid": 424242}), "dead")
		self.assertEqual(M.exe_name("/usr/bin/python3 x"), "python3")

	def test_owner_state_branches(self):
		"""Bad pid, start time 0, reused pid, vanished process and permission errors."""
		me = os.getpid()
		self.assertEqual(M.owner_state(None), "none")
		self.assertEqual(M.owner_state({"pid": "x"}), "unknown")
		self.assertEqual(M.owner_state({"pid": me}), "alive")
		self.assertEqual(M.owner_state({"pid": me, "lstart": "Mon Jan 01 00:00:00 2001"}), "dead")
		with mock.patch.object(M, "proc_row", return_value={"start": "0"}):
			self.assertEqual(M.owner_state({"pid": me, "lstart": "x"}), "unknown")
		with mock.patch.object(M, "proc_row", return_value=None), mock.patch.object(M.os, "kill", side_effect=ProcessLookupError):
			self.assertEqual(M.owner_state({"pid": me}), "dead")
		with mock.patch.object(M, "proc_row", return_value=None), mock.patch.object(M.os, "kill", side_effect=PermissionError):
			self.assertEqual(M.owner_state({"pid": me}), "unknown")
		with mock.patch.object(M, "proc_row", return_value=None), mock.patch.object(M.os, "kill", return_value=None):
			self.assertEqual(M.owner_state({"pid": me}), "unknown")

	def test_proc_cwd_ps_fallback(self):
		"""Without /proc the working directory comes from lsof output; a failing lsof gives None; /proc uses readlink."""
		with mock.patch.object(M.PC, "has_proc", return_value=False), mock.patch.object(M.subprocess, "run", fake_run("p1\nfcwd\nn/tmp/x\n")):
			self.assertEqual(M.proc_cwd(1), "/tmp/x")
		with mock.patch.object(M.PC, "has_proc", return_value=False), mock.patch.object(M.subprocess, "run", side_effect=OSError):
			self.assertIsNone(M.proc_cwd(1))
		with mock.patch.object(M.PC, "has_proc", return_value=True), mock.patch.object(M.os, "readlink", return_value="/w"):
			self.assertEqual(M.proc_cwd(1), "/w")
		with mock.patch.object(M.PC, "has_proc", return_value=True), mock.patch.object(M.os, "readlink", side_effect=OSError):
			self.assertIsNone(M.proc_cwd(1))


class Misc(unittest.TestCase):
	"""Small helpers."""

	def test_same_start_formats(self):
		"""Equal, empty, unparseable and non-English lstart texts."""
		cur = "Mon Dec 14 10:00:00 2026"
		self.assertTrue(M.same_start("", cur))
		self.assertTrue(M.same_start(cur, cur))
		self.assertFalse(M.same_start(cur, ""))
		self.assertFalse(M.same_start(cur, "garbage"))
		self.assertFalse(M.same_start("Mon Jan 01 00:00:00 2001", cur))
		lt = time.localtime(M._lstart_epochs(cur)[0])
		foreign = "lun. %d d\u00e9c. %02d:%02d:%02d %d" % (lt.tm_mday, lt.tm_hour, lt.tm_min, lt.tm_sec, lt.tm_year)
		self.assertTrue(M.same_start(foreign, cur))
		self.assertEqual(M._lstart_epochs("nonsense"), ())

	def test_keepawake_and_load(self):
		"""Keep-awake command per available tool; load override and OS without getloadavg."""
		def which(names):
			"""shutil.which that finds only NAMES."""
			return lambda n: "/bin/" + n if n in names else None
		with mock.patch.object(M.shutil, "which", which(["caffeinate"])):
			self.assertEqual(M.keepawake_argv(9)[0], "caffeinate")
		with mock.patch.object(M.shutil, "which", which(["systemd-inhibit", "sleep"])):
			self.assertEqual(M.keepawake_argv(9)[0], "systemd-inhibit")
		with mock.patch.object(M.shutil, "which", which([])):
			self.assertIsNone(M.keepawake_argv(9))
		with mock.patch.dict(os.environ, {"MASTER_TEST_LOAD": "3.5"}):
			self.assertEqual(M.load_1min(), 3.5)
		with mock.patch.object(M.os, "getloadavg", side_effect=OSError):
			self.assertIsNone(M.load_1min())
		with mock.patch.object(M, "proc_row", return_value={"cmd": "caffeinate -t 5"}):
			self.assertTrue(M.keepawake_alive(5))
		self.assertFalse(M.keepawake_alive(0))

	def test_writes_protected(self):
		"""Redirects into a protected file count, fd redirects and reads do not, write idioms count."""
		p = [PROT]
		self.assertFalse(M.writes_protected("ls", p))
		self.assertFalse(M.writes_protected("cat " + PROT, p))
		self.assertFalse(M.writes_protected("cat %s 2>&1" % PROT, p))
		self.assertTrue(M.writes_protected("echo x > " + PROT, p))
		self.assertTrue(M.writes_protected("echo x >> '%s'" % PROT, p))
		self.assertTrue(M.writes_protected("sed -i s/a/b/ " + PROT, p))
		self.assertTrue(M.writes_protected("cp a " + PROT, p))

	def test_project_dir_fallbacks(self):
		"""Outside a kit folder the project comes from the environment, else the nearest marker folder, else the cwd."""
		proj = os.path.join(TMP, "p2")
		os.makedirs(os.path.join(proj, ".git", "sub"))
		old = os.getcwd()
		with mock.patch.object(M, "KIT_DIR", os.path.join(TMP, "elsewhere")), mock.patch.object(M.P, "env_project_dir", return_value=None):
			try:
				os.chdir(os.path.join(proj, ".git", "sub"))
				self.assertEqual(os.path.realpath(M.find_project()), os.path.realpath(proj))
				os.chdir(TMP)
				self.assertTrue(M.find_project())
			finally:
				os.chdir(old)
		with mock.patch.object(M, "KIT_DIR", os.path.join(TMP, "elsewhere")), mock.patch.object(M.P, "env_project_dir", return_value="/envproj"):
			self.assertEqual(M.find_project(), "/envproj")

	def test_lock_file_reads_and_fence(self):
		"""Missing / corrupt master.json, backup of the corrupt one, fence token from lock, file and invalid values."""
		os.makedirs(STATE, exist_ok=True)
		for p in (M.LOCK, M.FENCE_FILE):
			if os.path.exists(p):
				os.remove(p)
		self.assertIsNone(M.read_lock())
		self.assertIsNone(M.backup_unreadable_lock())
		self.assertEqual(M.current_fence_token(), 0)
		with open(M.LOCK, "w") as f:
			f.write("{broken")
		self.assertTrue(M.lock_unreadable(M.read_lock()))
		bak = M.backup_unreadable_lock()
		self.assertTrue(bak and os.path.exists(bak))
		with open(M.LOCK, "w") as f:
			json.dump({"name": "a", "pid": 1, "fence_token": "x"}, f)
		with open(M.FENCE_FILE, "w") as f:
			f.write("7")
		self.assertEqual(M.current_fence_token(), 7)
		with open(M.LOCK, "w") as f:
			json.dump({"name": "a", "pid": 1, "fence_token": 9}, f)
		self.assertEqual(M.current_fence_token(), 9)
		os.remove(M.LOCK)
		os.remove(M.FENCE_FILE)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])
