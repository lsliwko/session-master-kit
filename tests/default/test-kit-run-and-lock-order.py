#!/usr/bin/env python3
"""Orders of events between two installs, two runs of one agent job, a start and its caller, and old queue and speed-log files."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit  # noqa: E402,F401  (shared test helper: direct-run isolation)
del sys.path[0]
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
BOX_ROOT = Path(tempfile.mkdtemp(prefix="kit-order-"))
PROJECT = BOX_ROOT / "proj"
shutil.copytree(ROOT / "session-master-kit", PROJECT / "session-master-kit",
                ignore=shutil.ignore_patterns("__pycache__", "plugins", "session-master*.json"))
(PROJECT / "session-master-kit" / "session-master-config.json").write_text("{}")
STATE = BOX_ROOT / "state"
STATE.mkdir()

for _key in list(os.environ):
	if _key.startswith(("SESSION_MASTER", "SMK_", "CLAUDE", "CODEX", "GEMINI")):
		del os.environ[_key]
os.environ.update(SESSION_MASTER_DIR=str(STATE), SESSION_MASTER_STATE_ROOT=str(BOX_ROOT / "roots"), HOME=str(BOX_ROOT), USERPROFILE=str(BOX_ROOT))
sys.path.insert(0, str(PROJECT / "session-master-kit"))
import master as M  # noqa: E402
from smk.agents import listening, mailbox  # noqa: E402
from smk.base import flat, platform_compat as PC  # noqa: E402
from smk.cli import item_commands, mail_commands  # noqa: E402
from smk.install import kit_files  # noqa: E402
from smk.jobqueue import agent as queue_agent  # noqa: E402
from smk.jobqueue import agent_care as queue_care  # noqa: E402
from smk.session import agent_asks, detach, identity, inbox, running  # noqa: E402
from smk.upkeep import perf, side_cleanup  # noqa: E402

installer = flat.submod("installer")
POSIX = os.name != "nt"


def tearDownModule():
	shutil.rmtree(BOX_ROOT, ignore_errors=True)


@unittest.skipUnless(POSIX, "Windows cannot remove a file that another process has open")
class InstallLock(unittest.TestCase):
	def setUp(self):
		self.prepare()

	def prepare(self):
		self.dest = tempfile.mkdtemp(dir=BOX_ROOT)
		self.marker = os.path.join(installer._KL.kit_state(self.dest), M.INSTALL_MARKER)
		self.inside, self.release, self.result, self.threads = threading.Event(), threading.Event(), [], []

	def tearDown(self):
		self.release.set()
		for t in self.threads:
			t.join(100)

	def hold(self, *_a):
		self.inside.set()
		self.release.wait(100)
		return 1

	def second(self, kind):
		"""Start B: an install that fails and leaves its marker, or a restore."""
		def run():
			if kind == "install":
				def action(marker):
					marker.write("upgrade")
					marker.flush()
					return self.hold()
				self.result.append(installer._with_marker(self.dest, action))
			else:
				with mock.patch.object(kit_files, "_restore", self.hold):
					self.result.append(kit_files.restore(self.dest, [], everything=True))
		t = threading.Thread(target=run, name="B")
		self.threads.append(t)
		t.start()
		return t

	def check_third(self, kind):
		third = installer._with_marker(self.dest, lambda marker: 0)
		if self.inside.is_set():
			self.assertEqual(third, 2, "a third install entered while the second holds the lock")
			self.release.set()
			self.threads[0].join(100)
			if kind == "install":
				self.assertEqual(Path(self.marker).read_text(), "upgrade")
		else:
			self.assertEqual((third, self.result), (0, [2]))

	def test_second_comes_before_the_removal(self):
		for kind in ("install", "restore"):
			with self.subTest(kind):
				self.prepare()
				remove, done = os.remove, []

				def before(path, *a, **k):
					if str(path) == self.marker and not done:
						done.append(1)
						t = self.second(kind)
						while t.is_alive() and not self.inside.wait(0.02):
							pass
					return remove(path, *a, **k)
				with mock.patch.object(os, "remove", before):
					self.assertEqual(installer._with_marker(self.dest, lambda marker: 0), 0)
				self.check_third(kind)
				self.tearDown()

	def test_second_opens_before_the_removal_and_locks_after_it(self):
		for kind in ("install", "restore"):
			with self.subTest(kind):
				self.prepare()
				opened, gone, real = threading.Event(), threading.Event(), PC.lock_try

				def late(f):
					if threading.current_thread().name == "B" and not opened.is_set():
						opened.set()
						gone.wait(100)
					return real(f)

				def action(marker):
					self.second(kind)
					self.assertTrue(opened.wait(100))
					return 0
				with mock.patch.object(PC, "lock_try", late), mock.patch.object(M, "lock_try", late):
					self.assertEqual(installer._with_marker(self.dest, action), 0)
					gone.set()
					self.assertTrue(self.inside.wait(100))
					self.check_third(kind)
				self.tearDown()

	def test_one_install_alone(self):
		def action(marker):
			self.assertEqual(installer._with_marker(self.dest, lambda m: 0), 2)
			return 0
		self.assertEqual(installer._with_marker(self.dest, action), 0)
		self.assertFalse(os.path.exists(self.marker))


class Jobs(unittest.TestCase):
	def setUp(self):
		for path in STATE.iterdir():
			shutil.rmtree(path) if path.is_dir() else path.unlink()
		agent_asks._procs[0] = None
		self.procs = []

	def tearDown(self):
		for p in self.procs:
			p.kill()
			p.wait()

	def start(self, run, work=None, **more):
		"""Register run RUN of job j in the folder WORK, in place of the run before."""
		p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
		self.procs.append(p)
		work = work or Path(tempfile.mkdtemp(dir=BOX_ROOT))
		(work / "status.md").write_text("work\n", encoding="utf-8")
		row = dict(kind="agent", agent="j", run_id=run, worker_pid=p.pid, provider="gpt",
		           worker_lstart=identity.process_identity(p.pid, "worker", M.PROJECT)["lstart"], status=str(work / "status.md"),
		           work_dir=str(work), added=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 5)), tasks=[7], pid=999999)
		row.update(more)
		self.save(row)
		return p, work

	def save(self, row):
		Path(running.PROCS).write_text(json.dumps([row]))
		agent_asks._procs[0] = None

	def end(self, p):
		p.kill()
		p.wait()

	def test_text_for_a_replaced_run_is_not_sent(self):
		p, work = self.start("a")
		box = mailbox.prepare(work)
		message = work / "message.txt"
		message.write_text("for A")
		read = Path.read_text

		def replace(path, *a, **k):
			text = read(path, *a, **k)
			if path == message:
				self.end(p)
				mailbox.prepare(work)
				self.start("b", work)
			return text
		with mock.patch.object(Path, "read_text", replace), self.assertRaises(SystemExit) as refused:
			mail_commands.cmd_agent_tell("agent-tell", ["j", "--file", str(message)])
		self.assertIn("nothing sent", str(refused.exception))
		self.assertEqual(list((box / "new").glob("*.msg*")), [])
		mail_commands.cmd_agent_tell("agent-tell", ["j", "for B"])
		self.assertEqual([json.loads(x.read_bytes())["text"] for x in (box / "new").glob("*.msg.json")], ["for B"])

	def test_mailbox_of_the_next_run_before_its_registration(self):
		work = Path(tempfile.mkdtemp(dir=BOX_ROOT))
		box = mailbox.prepare(work)
		self.start("a", work, mail_run=mailbox.run_of(box))
		mailbox.prepare(work)
		with self.assertRaises(SystemExit):
			mail_commands.cmd_agent_tell("agent-tell", ["j", "for A"])
		self.assertEqual(list((box / "new").glob("*.msg*")), [])

	def losses(self):
		return "\n".join(item[0] for item in listening.Watch(False).events({"seen": []})[0])

	def test_losses_of_an_earlier_run_are_not_counted_again(self):
		for late in (False, True):
			with self.subTest(late=late):
				p, work = self.start("a%s" % late)
				box = mailbox.prepare(work)
				name = mailbox.send(box, "for A")
				if not late:
					os.rename(box / "new" / name, box / "done" / name)
				self.end(p)
				self.assertIn("1 message(s)", self.losses())
				mailbox.prepare(work)
				q, _ = self.start("b%s" % late, work)
				self.end(q)
				self.assertNotIn("message(s)", self.losses())
				self.assertIn("for A", "\n".join(mailbox.listing(box)))
				self.assertEqual(list((box / "new").glob("*.msg*")), [])

	def test_own_losses_are_counted(self):
		for taken in (False, True):
			with self.subTest(taken=taken):
				work = Path(tempfile.mkdtemp(dir=BOX_ROOT))
				box = mailbox.prepare(work)
				p, _ = self.start("a%s" % taken, work, mail_run=mailbox.run_of(box))
				name = mailbox.send(box, "own")
				if taken:
					os.rename(box / "new" / name, box / "done" / name)
				self.end(p)
				self.assertIn("1 message(s)", self.losses())
				mailbox.prepare(work)	# the next run is not registered yet
				self.assertIn("1 message(s)", self.losses())

	def test_post_of_the_run_before_in_the_same_second(self):
		p, _work = self.start("b")
		entry = agent_asks.rows()[0]
		old = {"from": "j", "text": "QUESTION: which?", "ts": entry["added"], "run_id": "a"}
		own = dict(old, run_id="b")
		line = "STATUS: BLOCKED QUESTION: which?"
		self.assertFalse(agent_asks.asks(old))
		self.assertFalse(listening.Watch(False)._asked(lambda: [old], entry, line))
		self.assertTrue(listening.Watch(False)._asked(lambda: [own], entry, line))
		earlier = {"from": "j", "text": "QUESTION: which?", "ts": "2000-01-01 00:00:00"}
		self.assertFalse(listening.Watch(False)._asked(lambda: [earlier], entry, line))
		self.end(p)
		self.save(dict(entry, worker_exit=1.0))
		self.assertTrue(agent_asks.asks(own), "a question of the exit second stays urgent")

	def test_a_post_of_an_agent_names_its_run(self):
		env = dict(os.environ, SMK_AGENT_JOB="j", SMK_AGENT_RUN="run-7")
		for sender in ("j", "other"):
			done = subprocess.run([sys.executable, "-I", str(PROJECT / "session-master-kit" / "master.py"), "post", "--from", sender,
			                       "QUESTION: " + sender], capture_output=True, text=True, env=env, cwd=str(PROJECT))
			self.assertEqual(done.returncode, 0, done.stderr)
		posts = {e["from"]: e.get("run_id") for e in inbox.read_inbox(wait=2)[0]}
		self.assertEqual(posts, {"j": "run-7", "other": None})


class Pause(unittest.TestCase):
	def paused(self, *words):
		ledger = mock.Mock()
		with mock.patch.object(item_commands, "_submod", return_value=ledger):
			item_commands.cmd_t_pause("t-pause", list(words))
		return [c.args for c in ledger.t_pause.call_args_list]

	def test_a_reason_never_pauses_another_task(self):
		for words in (("1", "2026"), ("1", "2", "days remaining"), ("1", "2"), ("1,", "2", "3", "x y")):
			with self.subTest(words=words):
				with self.assertRaises(SystemExit) as refused:
					self.paused(*words)
				self.assertIn("Nothing was paused", str(refused.exception))

	def test_clear_lists(self):
		self.assertEqual(self.paused("1,2026"), [(1, ""), (2026, "")])
		self.assertEqual(self.paused("1", "T2", "later"), [(1, "later"), (2, "later")])
		self.assertEqual(self.paused("1,", "2", "days"), [(1, "days"), (2, "days")])
		self.assertEqual(self.paused("1", "2 days"), [(1, "2 days")])
		self.assertEqual(self.paused("1", "wait"), [(1, "wait")])


class DetachedStart(unittest.TestCase):
	def launch(self, job, poll_first=None, early=False):
		"""Start JOB with a child that is still running, or ends with 3 once POLL_FIRST ran -> (exit code, its note)."""
		ended, seen = [], {}

		def poll():
			if ended:
				return ended[0]
			if poll_first:
				poll_first(seen["note"])
				if not early:
					ended.append(3)
					return 3
			return None

		def wait(*_a, **_k):
			ended.append(3)
			return 3

		def popen(*_a, **kwargs):
			seen["note"] = kwargs["env"].get("SMK_DETACHED_NOTE")
			return mock.Mock(pid=99999999, poll=poll, wait=wait)
		with mock.patch.object(detach.master_lock, "read_lock", return_value={"pid": 5}), \
				mock.patch.object(detach.processes, "session_pid", return_value=5), \
				mock.patch.object(detach.home.P, "get_provider", return_value=mock.Mock(MASTER_WAKE="background")), \
				mock.patch.object(detach.subprocess, "Popen", popen):
			return detach.start("x.py", [], job, wait=0), seen["note"]

	def fail_start(self, job, note):
		with mock.patch.dict(detach._state, detached=True, note=note):
			detach.failed_start(job, 3)

	def setUp(self):
		self.posts = []
		patch = mock.patch.object(inbox, "post", lambda *a, **k: self.posts.append(a))
		patch.start()
		self.addCleanup(patch.stop)

	def test_a_failure_just_before_the_note_reaches_the_caller(self):
		rc, _ = self.launch("early", lambda note: self.fail_start("early", note), early=True)
		self.assertEqual((rc, len(self.posts)), (3, 0))

	def test_a_later_failure_is_posted_once(self):
		rc, note = self.launch("late")
		self.fail_start("late", note)
		self.assertEqual((rc, len(self.posts)), (0, 1))

	def test_a_second_start_of_the_job_keeps_the_first_reported(self):
		rc, first = self.launch("twice")
		second, _ = self.launch("twice", lambda _note: self.fail_start("twice", first))
		self.assertEqual((rc, second, len(self.posts)), (0, 3, 1))


@unittest.skipUnless(POSIX, "a Windows machine takes no job")
class Queue(unittest.TestCase):
	def test_a_start_that_arrives_after_old_files_went_is_refused(self):
		machine = queue_agent.Machine(tempfile.mkdtemp(dir=BOX_ROOT))
		run = "smk-q-t-late"
		self.assertEqual(machine.fence(run), ("none", None))
		os.utime(machine.run_dir(run), (1, 1))
		blob = machine.blob_path("a" * 64)
		Path(blob).write_text("x")
		os.utime(blob, (1, 1))
		# what the bootstrap sends before this module
		with mock.patch.object(queue_agent, "prune_cache", queue_care.prune_cache):
			for days in (0, 7):
				machine.op_prune({"days": days})
		self.assertFalse(os.path.exists(blob))
		# the same for this one; no supervisor is started
		with mock.patch.object(queue_agent, "clean", lambda env: (dict(env), [])), mock.patch.object(queue_agent.subprocess, "Popen"), \
				self.assertRaises(FileExistsError):
			machine.op_start({"run": run, "files": [], "links": [], "argv": ["true"], "env": {}, "minutes": 1})


class SpeedLog(unittest.TestCase):
	def test_damaged_values_are_left_out(self):
		state, now = tempfile.mkdtemp(dir=BOX_ROOT), time.time()
		good = [1, 12, 12, 12]
		row = [1, 1, 1, 1, 1, 0, 1, 0, 0]
		pages = [{"refresh": good}] + [{"refresh": [1, 12, 12, bad]} for bad in (10 ** 400, float("inf"), float("nan"), -1)]
		pages += [{"refresh": [bad, 12, 12, 12]} for bad in (-1, 1.5, True)]
		pages += [{"tn": 10 ** 400}, {"tn": -1}, {"to": {"tasks": 10 ** 400}}, {"err": [["Error", "app.js", 1, 10 ** 400]]}]
		lines = [{"t": int(now), "v": "x", "s": {}, "sys": [0] * 7, "p": page} for page in pages]
		lines += [{"t": int(now), "v": "x", "s": {"tasks": row[:1] + [bad] + row[2:]}, "sys": [0] * 7} for bad in (10 ** 400, float("inf"))]
		lines += [{"t": int(now), "v": "x", "s": {}, "sys": [10 ** 400] + [0] * 6},
		          {"t": int(now), "v": "x", "s": {"tasks": row}, "sys": [None, None, None, None, 0.5, 1, -30.0]}]
		os.makedirs(os.path.dirname(perf.day_path(state, now)), exist_ok=True)
		with open(perf.day_path(state, now), "w", encoding="utf-8") as f:
			f.writelines(json.dumps(line) + "\n" for line in lines)
		got = perf.report(state, 1, now)["period"]
		self.assertEqual((got["page"]["refresh"]["count"], got["page"]["refresh"]["longest"], got["timeouts"], got["errors"]), (1, 12, 0, []))
		self.assertEqual(got["minutes"], len(pages) + 1)
		self.assertEqual([p["count"] for p in got["panels"]], [1])
		self.assertTrue(perf.lines(perf.report(state, 1, now)))
		json.dumps(perf.view(state, True, 5.0, now), allow_nan=False)


class ProcessorTimes(unittest.TestCase):
	def test_an_unusable_interval_is_left_out_of_the_share(self):
		for bad in (-60, 0, 1e-310):
			with self.subTest(bad=bad):
				state, now = tempfile.mkdtemp(dir=BOX_ROOT), time.time()
				lines = [{"t": int(now), "v": "x", "s": {}, "p": {"refresh": [1, 12, 12, 12]}, "sys": [1, 1, 1, 1, 0, 1, seconds]}
				         for seconds in (60, bad)]
				os.makedirs(os.path.dirname(perf.day_path(state, now)), exist_ok=True)
				with open(perf.day_path(state, now), "w", encoding="utf-8") as f:
					f.writelines(json.dumps(line) + "\n" for line in lines)
				got = perf.report(state, 1, now)["period"]
				self.assertEqual((got["server"]["cpu_pct"], got["page"]["refresh"]["count"]), (1.7, 2))
				json.dumps(perf.view(state, True, 5.0, now), allow_nan=False)


@unittest.skipUnless(POSIX, "the Windows branch is forced here; on Windows itself the other install tests run it")
class WindowsMarkers(unittest.TestCase):
	def windows(self, module):
		return mock.patch.object(module, "PC", mock.Mock(wraps=PC, **{"is_windows.return_value": True}))

	def test_a_marker_is_never_removed(self):
		dest = tempfile.mkdtemp(dir=BOX_ROOT)
		os.mkdir(os.path.join(dest, ".state"))
		paths = [os.path.join(installer._KL.kit_state(dest), M.INSTALL_MARKER), os.path.join(dest, ".state", M.INSTALL_MARKER)]
		with self.windows(installer):
			self.assertEqual(installer._with_marker(dest, lambda marker: 0), 0)
		self.assertEqual([Path(p).read_text() for p in paths], ["", ""])
		with self.windows(installer):
			self.assertEqual(installer._with_marker(dest, lambda marker: 0), 0, "a marker that stayed does not stop the next install")
		self.assertEqual([Path(p).read_text() for p in paths], ["", ""])

	def test_the_clean_up_leaves_an_empty_marker(self):
		kit_dir = tempfile.mkdtemp(dir=BOX_ROOT)
		old = os.path.join(kit_dir, ".state", M.INSTALL_MARKER)
		os.mkdir(os.path.dirname(old))
		Path(old).write_text("")
		with self.windows(side_cleanup):
			self.assertEqual(side_cleanup.move_kit_state(kit_dir), [])
		self.assertTrue(os.path.isfile(old))


if __name__ == "__main__":
	unittest.main()
