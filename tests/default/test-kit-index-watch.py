"""Exercise watcher commands with an isolated state file and no child processes."""
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from contextlib import contextmanager, redirect_stdout, ExitStack
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


@contextmanager
def index_commands(w, effect):
	"""Drive fallback commands at communicate time, leaving the timeout and launch arguments visible together."""
	run = Mock(side_effect=effect)

	def spawn(args, **kwargs):
		child = Mock()

		def communicate(timeout=None):
			if timeout is None and child.kill.called:
				return None, ""
			result = run(args, timeout=timeout, **kwargs)
			child.returncode = result.returncode
			return None, result.stderr
		child.communicate = communicate
		return child
	with patch.object(w, "_Batch", return_value=w._Batch([], {})), patch.object(w.subprocess, "Popen", spawn):
		yield run


class Watcher(unittest.TestCase):
	"""Use a controlled process table, signal handler and clock."""

	def setUp(self):
		"""Load the watcher in a fresh state directory."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		root = Path(__file__).resolve().parents[2]
		with patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(root), SESSION_MASTER_DIR=tmp.name):
			self.w = tkit.load_path("watch_fixture", tkit.kit_path("index-watch", root=root))
		self.assertEqual(Path(self.w.STATE).parent, Path(tmp.name))

		stack = ExitStack()
		self.addCleanup(stack.close)
		self.pc = self.w.PC
		self.row = stack.enter_context(patch.object(self.pc, "process_row", return_value={
			"pid": 42, "start": "birth", "cmd": "python -I " + self.w.SCRIPT + " run"}))
		stack.enter_context(patch.object(self.pc, "proc_cwd", return_value=str(root)))
		self.live = stack.enter_context(patch.object(self.pc, "pid_alive", return_value=True))
		stack.enter_context(patch.object(self.pc.os, "kill", side_effect=AssertionError("unexpected signal")))
		stack.enter_context(patch.object(self.pc.os, "killpg", create=True, side_effect=AssertionError("unexpected group signal")))
		stack.enter_context(patch.object(self.pc.os, "getpid", return_value=42))
		stack.enter_context(patch.object(self.pc, "command_line_of", return_value=self.row.return_value["cmd"]))
		self.rec = dict(pid=42, lstart="birth", role="index-watch", project=self.pc.folder_key(self.w.ROOT), generation="first")

	def test_failed_stop(self):
		"""Keep the identity and operator intent until exit is confirmed."""
		self.w.write_state(self.rec)
		with patch.object(self.pc, "stop_process_wait", return_value=False) as stop:
			with self.assertRaises(self.w.KitError):
				self.command("stop")
			stop.assert_called_once()
		self.assertEqual(self.w.read_state()["pid"], 42)
		self.assertTrue(self.w.read_state()["stopped"])

	def test_foreign_owner(self):
		"""A matching script alone cannot authorize termination."""
		with patch.object(self.pc, "stop_process_wait") as stop:
			for change in (dict(lstart="previous"), dict(project="other"), dict(role="other"), dict(lstart="")):
				self.w.write_state(dict(self.rec, **change))
				try:
					self.command("stop")
				except self.w.KitError:
					pass
				stop.assert_not_called()

	def test_unknown_start(self):
		"""An inaccessible process table cannot authorize a duplicate start."""
		self.w.write_state(self.rec)
		self.row.return_value = self.live.return_value = None
		with patch.object(self.w.subprocess, "Popen") as spawn:
			spawn.return_value.pid = 55
			with self.assertRaises(self.w.KitError):
				self.command("start")
			spawn.assert_not_called()
		self.assertEqual(self.w.read_state(), self.rec)

	def test_late_child(self):
		"""Even reuse of the same PID cannot let a delayed startup claim another generation."""
		from types import SimpleNamespace
		self.w.write_state(self.rec)
		with patch.object(self.w.PC, "lower_priority"), patch.object(self.w.signal, "signal"), \
		     patch.object(self.w, "one_round", side_effect=AssertionError("late round")):
			self.w.cmd_run(SimpleNamespace(every=2, generation="old"))
		self.assertEqual(self.w.read_state(), self.rec)

	def test_old_maintenance_request(self):
		"""A delayed repair cannot stop a new generation or undo a deliberate stop."""
		self.w.write_state(self.rec)
		with patch.object(self.pc, "stop_process_wait") as stop, patch.object(self.w.subprocess, "Popen") as spawn:
			self.assertIn("running pid", self.command("start", "--automatic", "--replace-generation", "old"))
			self.w.write_state(dict(self.rec, pid=None, stopped=True))
			with self.assertRaises(self.w.KitError):
				self.command("start", "--automatic")
			with self.assertRaisesRegex(self.w.KitError, "stopped by operator"):	# stopped after the caller had looked
				self.command("start", "--replace-generation", "first")
			stop.assert_not_called()
			spawn.assert_not_called()

	def test_group_escalation(self):
		"""Signal only a verified group leader and wait for positive exit evidence."""
		verify = Mock(return_value=True)
		with patch.object(self.pc.os, "getpid", return_value=91), patch.object(self.pc, "is_windows", return_value=False), \
		     patch.object(self.pc.os, "getpgid", create=True, return_value=42) as group, patch.object(self.pc.os, "killpg") as send:
			self.live.side_effect = [True, False]
			self.assertTrue(self.pc.stop_process_wait(42, grace=0, still_owned=verify, group=True))
			self.assertEqual(verify.call_count, 2)
			self.assertEqual(send.call_count, 2)
			group.return_value = 100
			self.assertFalse(self.pc.stop_process_wait(42, grace=0, still_owned=verify, group=True))
			self.assertEqual(send.call_count, 2)

	def test_hidden_or_misleading_command(self):
		"""An argument naming the right script cannot establish the running role."""
		self.w.write_state(self.rec)
		with patch.object(self.pc, "stop_process_wait") as stop:
			for cmd in ("", "wrapper /bin/python -I " + self.w.SCRIPT + " run", "python -I " + self.w.SCRIPT + " status"):
				self.row.return_value["cmd"] = cmd
				with self.assertRaises(self.w.KitError):
					self.command("stop")
			stop.assert_not_called()

	def test_refuse_before_first_signal(self):
		"""Lost ownership before termination forbids both signals."""
		with patch.object(self.pc.os, "getpid", return_value=91), patch.object(self.pc.os, "kill") as kill:
			self.assertFalse(self.pc.stop_process_wait(42, grace=0, still_owned=lambda pid: False))
			kill.assert_not_called()

	def test_agent_run_starts_no_shared_watcher(self):
		"""T2250: an agent run which is recorded in this state folder does not start the watcher every session shares."""
		procs = Path(self.w.STATE).parent / "procs.json"
		procs.write_text(json.dumps([{"kind": "agent", "agent": "job", "run_id": "run-1"}]), encoding="utf-8")
		with patch.dict(os.environ, SMK_AGENT_RUN="run-1"), patch.object(self.w.subprocess, "Popen") as spawn:
			with self.assertRaisesRegex(self.w.KitError, "agent's run"):
				self.command("start")
			spawn.assert_not_called()
			self.w.write_state(self.rec)
			self.assertIn("running pid", self.command("start"))	# a running one is only reported
			with self.assertRaisesRegex(self.w.KitError, "agent's run"):
				self.command("start", "--replace-generation", "first")
			self.assertEqual(self.w.read_state(), self.rec)
			for text, wanted in (("[{", True), ("{}", True), ("[]", False), (None, False)):	# what cannot be read may name the run
				procs.unlink() if text is None else procs.write_text(text, encoding="utf-8")
				self.assertIs(self.w.agent_run_here(), wanted, text)

	def test_install_restarts_the_watcher_or_says_so(self):
		"""T2250: the install replaces the running watcher, and names the way by hand when that fails."""
		from smk.install import installer
		root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, root)
		(root / "rag-index-watch.json").write_text(json.dumps(dict(self.rec, every=7)), encoding="utf-8")
		for out, said in (("index-watch: started pid 43 (every 7s)", "restarted with the new code"),
		                  ("index-watch: ownership unconfirmed for pid 42", "keeps the old code")):
			with patch.object(installer.PC, "pid_alive", return_value=True), \
			     patch.object(installer.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=out)) as run, \
			     redirect_stdout(io.StringIO()) as printed:
				installer._restart_watcher(str(root), str(root / "kit"), [str(root)], False)
			self.assertEqual(run.call_args[0][0][-4:], ["--every", "7", "--replace-generation", "first"])
			self.assertEqual(run.call_args[1]["env"]["SESSION_MASTER_DIR"], str(root))
			self.assertIn(said, printed.getvalue())

	def test_install_names_the_state_after_a_failed_restart(self):
		"""A watcher that is gone does not "keep the old code"; one stopped by hand meanwhile stays stopped, and a dead record hides no live one."""
		from smk.install import installer
		root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, root)
		(root / "dead").mkdir()
		(root / "dead" / "rag-index-watch.json").write_text(json.dumps(dict(self.rec, pid=7)), encoding="utf-8")
		for after, said in (({"stopped": False}, "the new one did not start"), ({"stopped": True}, "stays stopped")):
			(root / "rag-index-watch.json").write_text(json.dumps(self.rec), encoding="utf-8")

			def start(*_a, **_kw):
				"""The start that stops the old watcher and fails, or finds it stopped."""
				(root / "rag-index-watch.json").write_text(json.dumps(dict(self.rec, pid=None, **after)), encoding="utf-8")
				return SimpleNamespace(returncode=1, stdout="failed")
			with patch.object(installer.PC, "pid_alive", side_effect=lambda pid: pid == 42), patch.object(installer.subprocess, "run", side_effect=start), \
			     redirect_stdout(io.StringIO()) as printed:
				installer._restart_watcher(str(root), str(root / "kit"), [str(root / "dead"), str(root)], False)
			self.assertIn(said, printed.getvalue())
			self.assertNotIn("old code", printed.getvalue())

	def command(self, *args):
		"""Return stdout for an in-process command."""
		with patch.object(sys, "argv", ["index-watch.py", *args]), redirect_stdout(io.StringIO()) as out:
			self.w.main()
			return out.getvalue()

	def test_start_status_stop(self):
		"""Repeated starts share a PID. Only a deliberate stop suppresses a restart."""
		w = self.w
		with patch.object(w.subprocess, "Popen") as spawn, patch.object(w, "owner", side_effect=lambda r: "alive" if r.get("pid") else "dead"), \
		     patch.object(w.PC, "stop_process_wait", return_value=True) as stop:
			spawn.return_value.pid = 42
			spawn.return_value.poll.return_value = None
			self.assertIn("not running", self.command("status"))
			self.assertIn("not running", self.command("stop", "--restart"))
			self.assertFalse(w.read_state()["stopped"])
			self.assertIn("started pid 42", self.command("start", "--every", "7"))
			self.assertIn("running pid 42", self.command("start"))
			spawn.assert_called_once()
			self.assertIn("every 7.00 s", self.command("status"))
			self.assertIn("stopped pid 42", self.command("stop"))
			stop.assert_called_once()
			self.assertTrue(stop.call_args.kwargs["group"])
			self.assertTrue(w.read_state()["stopped"])

	def test_start_waits_for_exec(self):
		"""A child whose command line still reads empty (Linux, exec not finished) is retried; one that never matches is refused."""
		import itertools
		w = self.w
		reads = []

		def row(pid):
			"""The first three reads show the bracketed name /proc gives while the command line is empty."""
			reads.append(pid)
			return {"pid": 42, "start": "birth", "cmd": "[python3]" if len(reads) <= 3 else " ".join(spawn.call_args[0][0])}
		with patch.object(w.subprocess, "Popen") as spawn, patch.object(w.time, "sleep"), \
		     patch.object(w.time, "monotonic", side_effect=itertools.count(1000.0, 0.25)):
			spawn.return_value.pid = 42
			spawn.return_value.poll.return_value = None
			self.row.side_effect = row
			self.assertIn("started pid 42", self.command("start", "--every", "7"))
			self.assertGreater(len(reads), 3)
			os.unlink(w.STATE)
			self.row.side_effect = lambda pid: {"pid": 42, "start": "birth", "cmd": "[python3]"}
			with self.assertRaisesRegex(w.KitError, "child identity unconfirmed"):
				self.command("start", "--every", "7")
			self.assertEqual(w.read_state(), {})

	def test_stop_requires_identity(self):
		"""Unknown commands, process groups and unrelated commands cannot authorize a signal."""
		w = self.w
		with patch.object(w.PC, "pid_alive", return_value=True), patch.object(w.PC, "command_line_of") as cmd, \
		     patch.object(w.PC, "stop_process_wait") as stop:
			for pid, command in ((42, None), (42, "other.py"), (-1, w.SCRIPT), (True, w.SCRIPT)):
				w.write_state({"pid": pid})
				cmd.return_value = command
				with self.assertRaises(w.KitError):
					self.command("stop")
			stop.assert_not_called()

	def test_reused_pid_during_stop(self):
		"""A new command on the same PID during the grace period must never receive SIGKILL."""
		w = self.w
		with patch.object(w.PC, "pid_alive", return_value=True), patch.object(w.PC.os, "getpid", return_value=50), \
		     patch.object(w.PC.os, "kill") as kill:
			self.assertFalse(w.PC.stop_process_wait(42, grace=0, still_owned=Mock(side_effect=[True, False])))
			kill.assert_called_once_with(42, w.signal.SIGTERM)

	def test_timeout_log(self):
		"""Round subprocess timeout values before logging a failed round."""
		w = self.w
		with index_commands(w, w.subprocess.TimeoutExpired("fixture", 59.99995787499938)):
			self.assertIn("timed out after 60.00 s", w.one_round([]))

	def test_failure_and_signal(self):
		"""One round records both failures, logs them and clears the PID on a simulated signal."""
		w = self.w
		fail = w.subprocess.CompletedProcess([], 2, stderr="bad index")
		with patch.object(w.PC, "lower_priority") as lower, patch.object(w.signal, "signal") as register, \
		     index_commands(w, [fail, OSError("missing")]) as run, \
		     patch.object(w.time, "time", return_value=100), patch.object(w.time, "sleep") as tick:
			tick.side_effect = lambda _: register.call_args[0][1]()
			self.command("run")
			lower.assert_called_once()
			self.assertEqual(run.call_count, 2)
			for call in run.call_args_list:
				self.assertEqual(call[1]["env"]["SMK_SEARCH_NO_METRICS"], "1")
			rec = w.read_state()
			self.assertIsNone(rec["pid"])
			self.assertEqual(rec["last_round"], 100)
			self.assertIn("bad index", rec["last_error"])
			self.assertIn("missing", Path(w.LOG).read_text())


class Projects(unittest.TestCase):
	"""Real index commands of an installed kit over small registered projects; no watcher process."""

	def setUp(self):
		"""Install the kit into a fresh home with two registered projects."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(os.path.realpath(tmp.name))
		source = Path(__file__).resolve().parents[2]
		self.home, self.state = self.tmp / "home", self.tmp / "state"
		shutil.copytree(source / "session-master-kit", self.home / "session-master-kit", ignore=shutil.ignore_patterns("__pycache__"))
		for name in ("home", "one", "two"):
			self.project(name)
		self.register("one", "two")
		env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(self.home), SESSION_MASTER_DIR=str(self.state),
		                 SESSION_MASTER_RAG_DIR=str(self.state / "rag"))	# an index that outlives its project folder
		env.start()
		self.addCleanup(env.stop)
		self.w = tkit.load_path("watch_projects", tkit.kit_path("index-watch", root=source))
		self.w.HERE, self.w.ROOT = str(self.home / "session-master-kit"), str(self.home)

	def project(self, name):
		"""A folder with one document and one source file, each naming the project."""
		(self.tmp / name / "docs").mkdir(parents=True, exist_ok=True)
		(self.tmp / name / "docs" / "note.md").write_text("# %s note\n\ntext\n" % name)
		(self.tmp / name / (name + ".py")).write_text("def only_%s():\n\tpass\n" % name)

	def register(self, *keys, **extra):
		"""Write the home configuration with the projects KEYS."""
		rows = {k: dict({"folder": "../" + k}, **extra.get(k, {})) for k in keys}
		(self.home / "session-master-kit" / "session-master.json").write_text(json.dumps({"projects": rows}))

	def rag(self, key):
		"""Index folder of KEY."""
		return self.state / "rag" if key == "home" else self.state / "rag" / "projects" / key

	def paths(self, key, db):
		"""Indexed file names of KEY."""
		c = sqlite3.connect(self.rag(key) / db)
		try:
			return {r[0] for r in c.execute("select path from files") if not r[0].startswith("session-master-kit/")}
		finally:
			c.close()

	def round(self):
		"""One round; returns (error text, per-project errors)."""
		seen = {}
		err = self.w.one_round([], lambda key, error, ms: seen.update({key: error}))
		return err, seen

	def test_each_project_in_its_own_index(self):
		"""Home and every project are indexed apart; added and removed projects count from the next round."""
		os.environ.pop("SESSION_MASTER_RAG_DIR")	# each project's own database folder
		self.rag = lambda key: self.tmp / key / ".smk" / "db"
		self.assertEqual(self.round(), ("", {"home": "", "one": "", "two": ""}))
		for key in ("home", "one", "two"):
			self.assertEqual(self.paths(key, "code.sqlite"), {key + ".py"})
			self.assertEqual(self.paths(key, "docs.sqlite"), {"docs/note.md"})
		self.project("three")
		self.register("one", "three")
		(self.tmp / "two" / "docs" / "late.md").write_text("# late\n")
		self.assertEqual(self.round(), ("", {"home": "", "one": "", "three": ""}))
		self.assertEqual(self.paths("three", "code.sqlite"), {"three.py"})
		self.assertEqual(self.paths("two", "docs.sqlite"), {"docs/note.md"})

	def test_errors_stay_in_their_project(self):
		"""A missing folder keeps its index, a failing command is named, and the projects after them are still indexed."""
		self.round()
		self.project("three")
		self.register("one", "two", "three", two={"code_search": {"exclude_regex": "("}})
		shutil.rmtree(self.tmp / "one")
		(self.tmp / "three" / "new.py").write_text("x = 1\n")
		err, seen = self.round()
		self.assertEqual(seen["one"], "project folder missing")
		self.assertIn("code-search.py exit", seen["two"])
		self.assertNotIn("doc-search.py", seen["two"])
		self.assertEqual((seen["home"], seen["three"]), ("", ""))
		self.assertIn("one: project folder missing", err)
		self.assertIn("two: code-search.py exit", err)
		self.assertNotIn("three:", err)
		self.assertEqual(self.paths("one", "code.sqlite"), {"one.py"})
		self.assertIn("new.py", self.paths("three", "code.sqlite"))

	def test_stop_inside_a_round(self):
		"""A stop during a command starts no further one and reports no unfinished project; a long error stays on one status line."""
		w, stop, seen = self.w, [], []

		def command(*args, **kwargs):
			"""The signal arrives while the first index command runs."""
			stop.append(1)
			return w.subprocess.CompletedProcess([], 0, stderr="")
		with index_commands(w, command) as ran:
			self.assertEqual(w.one_round(stop, lambda *a: seen.append(a)), "")
			shutil.rmtree(self.home / "docs")
			self.assertEqual((ran.call_count, seen), (1, []))
		shutil.rmtree(self.tmp / "one")
		self.register("one")
		with patch.object(w.os.path, "isdir", return_value=False):
			self.assertEqual(w.one_round([1]), "")
		w.write_state({"pid": 42, "every": 2, "projects": {"one": {"error": "first\nsecond", "ms": 3}}})
		with patch.object(w, "running", return_value=42), redirect_stdout(io.StringIO()) as out:
			w.cmd_status(None)
		self.assertIn("\n  one: first second (3 ms)", out.getvalue())

	def test_broken_registry(self):
		"""An invalid registry is reported; the watcher does not crash."""
		self.register("one", "home")
		self.assertIn("project registry: ", self.w.one_round([]))

	def test_status_and_replacement(self):
		"""The record and `status` show each project; a replaced watcher ends its round after the project in progress."""
		w, pc = self.w, self.w.PC
		beats, real = [], w.write_state

		def write(rec):
			"""Keep every published record."""
			beats.append(json.loads(json.dumps(rec)))
			real(rec)
		# only the watcher's own waits: subprocess.run sleeps through the time module too
		tick = Mock()
		clock = SimpleNamespace(time=time.time, monotonic=time.monotonic, strftime=time.strftime, sleep=tick)
		with patch.object(pc, "process_row", return_value={"pid": 42, "start": "birth", "cmd": "python -I " + w.SCRIPT + " run"}), \
		     patch.object(pc, "proc_cwd", return_value=str(self.home)), patch.object(pc, "pid_alive", return_value=True), \
		     patch.object(pc.os, "getpid", return_value=42), patch.object(pc, "command_line_of", return_value="python -I " + w.SCRIPT + " run"), \
		     patch.object(pc, "lower_priority"), patch.object(w.signal, "signal") as register, patch.object(w, "time", clock), \
		     patch.object(w, "write_state", write):
			shutil.rmtree(self.tmp / "one")

			def stop_after_round(_):
				"""Read the finished record, then send the signal."""
				with patch.object(sys, "argv", ["index-watch.py", "status"]), redirect_stdout(io.StringIO()) as out:
					w.main()
				self.text = out.getvalue()
				register.call_args[0][1]()
			tick.side_effect = stop_after_round
			w.cmd_run(Mock(every=86400, generation=None))  # a slow round must not start a second one
			self.assertIn("\n  home: ok (", self.text)
			self.assertIn("\n  one: project folder missing (", self.text)
			self.assertIn("\n  two: ok (", self.text)
			# the start, one sign of life per project, the round, the exit
			self.assertEqual(len(beats), 6)
			self.assertIsNone(beats[1]["last_round"])
			self.assertGreater(beats[2]["mono"], beats[0]["mono"])
			# the registry goes away while the watcher runs: the next round drops the project rows
			os.unlink(w.STATE)
			tick.side_effect = None
			rounds, run = [], w.one_round

			def unregistered(stop, done):
				"""The second round runs without a registry and is the last one."""
				rounds.append(1)
				if len(rounds) == 2:
					del beats[:]
				if len(rounds) == 3:
					# every sign of life of the second round still listed every project of the first one
					self.assertEqual([sorted(b["projects"]) for b in beats], [["home", "one", "two"]] * 4)
					self.register()
				err = run(stop, done)
				if len(rounds) == 3:
					register.call_args[0][1]()
				return err
			with patch.object(w, "one_round", unregistered):
				w.cmd_run(Mock(every=0, generation=None))
			self.assertEqual((len(rounds), "projects" in w.read_state()), (3, False))

			self.register("one", "two")
			os.unlink(w.STATE)
			seen = []

			def replaced(stop, done):
				"""Another generation takes the record before the first project is reported."""
				def first(key, error, ms):
					seen.append(key)
					real(dict(w.read_state(), generation="other"))
					done(key, error, ms)
				return run(stop, first)
			with patch.object(w, "one_round", replaced):
				w.cmd_run(Mock(every=60, generation=None))
			self.assertEqual(seen, ["home"])

	def kit(self, script, *args, home=None, **env):
		"""Run a command of the installed kit; returns (exit code, output)."""
		home = home or self.home
		full = dict(os.environ, **dict({"SESSION_MASTER_PROJECT_DIR": str(home), "SMK_SEARCH_NO_METRICS": "1"}, **env))
		r = subprocess.run([sys.executable, "-I", str(home / "session-master-kit" / script), *args], cwd=str(home), env=full,
		                   capture_output=True, text=True, timeout=1500)
		return r.returncode, r.stdout + r.stderr

	def both(self, key, *extra, **kwargs):
		"""A code and a document query of KEY for the words of the old folder `two`."""
		return (self.kit("code-search.py", "def", "only_two", "--project", key, *extra, **kwargs),
		        self.kit("doc-search.py", "q", "two note", "--project", key, *extra, **kwargs))

	def status_notes(self):
		"""The output of `status` for a running watcher."""
		self.w.write_state({"pid": 42, "every": 2})
		with patch.object(self.w, "running", return_value=42), redirect_stdout(io.StringIO()) as out:
			self.w.cmd_status(None)
		return out.getvalue()

	def test_failed_command_reports(self):
		"""Exit 1 counts, both indexes are named with the end of their message, and the duration is measured."""
		now = [1000.0]

		def command(args, **kwargs):
			"""Every index command of `one` fails after 1.5 s with a long message."""
			self.assertEqual((kwargs["timeout"], kwargs["stderr"]), (600, subprocess.PIPE))
			now[0] += 1.5
			bad = args[-1] == "one"
			return subprocess.CompletedProcess(args, int(bad), stderr="HEAD" + "x" * 400 + "THE-END" if bad else "")
		seen = {}
		clock = SimpleNamespace(time=lambda: now[0])
		with index_commands(self.w, command), patch.object(self.w, "time", clock):
			err = self.w.one_round([], lambda key, error, ms: seen.update({key: (error, ms)}))
		error = seen["one"][0]
		for text in ("code-search.py exit 1", "doc-search.py exit 1", "THE-END"):
			self.assertIn(text, error)
		self.assertNotIn("HEAD", error)
		self.assertIn(error, err)
		self.assertEqual({k: v[1] for k, v in seen.items()}, {"home": 3000, "one": 3000, "two": 3000})

	def test_hung_indexer_and_child_message(self):
		"""A command that never ends is given up after the timeout and the next projects are indexed; a child's own message is shown."""
		def command(args, **kwargs):
			"""The indexers of `one` hang."""
			if args[-1] == "one":
				raise subprocess.TimeoutExpired(args, kwargs["timeout"])
			return subprocess.CompletedProcess(args, 0, stderr="")
		with index_commands(self.w, command) as ran:
			err, seen = self.round()
		self.assertIn("code-search.py: ", seen["one"])
		self.assertEqual((seen["home"], seen["two"], ran.call_count), ("", "", 6))
		self.assertTrue(all(c.kwargs["timeout"] == 600 for c in ran.call_args_list))
		self.register("one", two={"code_search": {"exclude_regex": "("}})
		self.register("one", "two", two={"code_search": {"exclude_regex": "("}})
		self.assertIn("exclude_regex", self.round()[1]["two"])

	def test_file_in_place_of_folder(self):
		"""A file where the folder was counts as missing."""
		self.round()
		shutil.rmtree(self.tmp / "one")
		(self.tmp / "one").write_text("x")
		self.assertEqual(self.round()[1]["one"], "project folder missing")
		self.assertEqual(self.paths("one", "code.sqlite"), {"one.py"})

	def age(self, key):
		"""Make both indexes of KEY old enough for a query to refresh them."""
		for db in ("code.sqlite", "docs.sqlite"):
			c = sqlite3.connect(self.rag(key) / db)
			with c:
				c.execute("update meta set v='0' where k='last_index'")
			c.close()

	def assert_kept(self, key="two"):
		"""Both indexes of KEY still hold their files."""
		self.assertEqual((self.paths(key, "code.sqlite"), self.paths(key, "docs.sqlite")), ({"two.py"}, {"docs/note.md"}))

	@unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "needs permissions that bind")
	def test_unreadable_folder_keeps_the_index(self):
		"""No round, no query and no `index` command empties the index of a folder it cannot read."""
		self.round()
		folder = self.tmp / "two"
		for mode in (0, 0o600, 0o300):
			os.chmod(folder, mode)
			self.addCleanup(os.chmod, folder, 0o755)
			err, seen = self.round()
			self.assertIn("code-search.py exit", seen["two"])
			self.assertIn("doc-search.py exit", seen["two"])
			self.assertIn("unreadable", seen["two"])
			self.assertEqual((seen["home"], seen["one"]), ("", ""))
			self.age("two")
			self.both("two")
			self.assert_kept()
			os.chmod(folder, 0o755)

	def test_missing_folder_keeps_the_index_on_query(self):
		"""Queries and `index` on a missing folder leave the index as it was."""
		self.round()
		self.age("two")
		shutil.rmtree(self.tmp / "two")
		self.both("two")
		for script in ("code-search.py", "doc-search.py"):
			code, out = self.kit(script, "index", "--project", "two")
			self.assertEqual(code, 2, out)
		self.assert_kept()

	def assert_new_folder(self, key, **kwargs):
		"""Queries of KEY answer from the new folder only and both indexes were rebuilt."""
		for code, out in self.both(key, **kwargs):
			self.assertNotIn("two.py", out)
			self.assertNotIn("# two note", out)
		self.assertIn("moved.py", self.kit("code-search.py", "def", "only_moved", "--project", key, **kwargs)[1])
		self.assertIn("moved note", self.kit("doc-search.py", "q", "moved note", "--project", key, **kwargs)[1])
		self.assertEqual((self.paths(key, "code.sqlite"), self.paths(key, "docs.sqlite")), ({"moved.py"}, {"docs/note.md"}))
		self.assertEqual([p.name for p in self.rag(key).iterdir() if ".new" in p.name], [])

	def repoint(self):
		"""Index everything, then point the key `two` to another folder."""
		self.round()
		self.project("moved")
		self.register("one", "two", two={"folder": "../moved"})

	def test_moved_key_query_rebuilds(self):
		"""A re-pointed key: the first query already answers from the new folder, and `status` says it."""
		self.repoint()
		notes = self.status_notes()
		for kind in ("code", "doc"):
			self.assertIn("two %s index: built from another folder" % kind, notes)
		self.assertNotIn("\n  one ", notes)
		self.assert_new_folder("two")
		notes = self.status_notes()
		for kind in ("code", "doc"):
			self.assertRegex(notes, "two %s index: rebuilt for this folder [0-9-]{10} [0-9:]{5} " % kind + re.escape("(was %s)" % (self.tmp / "two")))

	def test_moved_key_watcher_rebuilds(self):
		"""The next round rebuilds without any query."""
		self.repoint()
		self.assertEqual(self.round(), ("", {"home": "", "one": "", "two": ""}))
		self.assertEqual((self.paths("two", "code.sqlite"), self.paths("two", "docs.sqlite")), ({"moved.py"}, {"docs/note.md"}))

	def test_moved_key_never_answers_old_lines(self):
		"""While another process rebuilds, without indexing, or when the new folder cannot be read, a query refuses."""
		self.repoint()

		def refused(text, *extra):
			"""Both queries exit 2 with TEXT and print no line of the old folder."""
			for code, out in self.both("two", *extra):
				self.assertEqual(code, 2, out)
				self.assertIn(text, out)
				self.assertNotIn("two.py", out)
				self.assertNotIn("# two note", out)
			self.assert_kept()
		locked = self.w.PC.state_files().locked
		with locked(str(self.rag("two") / "code.sqlite"), 0), locked(str(self.rag("two") / "docs.sqlite"), 0):
			refused("being rebuilt for the new folder")
		refused("--no-index", "--no-index")
		shutil.rmtree(self.tmp / "moved")
		refused("missing or unreadable")

	def test_moved_home(self):
		"""The home moved: its index is rebuilt once the old folder is a project or gone; a mere copy of the home replaces nothing."""
		self.round()
		other = self.tmp / "moved"
		self.project("moved")
		shutil.copytree(self.home / "session-master-kit", other / "session-master-kit")

		def queries():
			"""The home's words asked from the new folder."""
			return (self.kit("code-search.py", "def", "only_home", "--project", "home", home=other),
			        self.kit("doc-search.py", "q", "home note", "--project", "home", home=other))
		for code, out in queries():
			self.assertEqual(code, 2, out)
			self.assertIn("still a home of its own", out)
			self.assertNotIn("home.py", out)
		self.assertEqual(self.paths("home", "code.sqlite"), {"home.py"})
		(other / "session-master-kit" / "session-master.json").write_text(json.dumps({"projects": {"old": {"folder": "../home"}}}))
		for code, out in queries():
			self.assertNotIn("home.py", out)
			self.assertNotIn("# home note", out)
		self.assertEqual((self.paths("home", "code.sqlite"), self.paths("home", "docs.sqlite")), ({"moved.py"}, {"docs/note.md"}))

	def test_rebuild_refusals_and_failures(self):
		"""A stale process, a given refusal and a failing build leave the old database as it was, with nothing beside it."""
		from smk.search import moved
		self.project("moved")
		db = str(self.tmp / "x.sqlite")
		c = sqlite3.connect(db)
		with c:
			c.execute("create table meta(k text primary key, v text)")
			c.execute("insert into meta values('root', ?)", (str(self.tmp / "two"),))
		c.close()
		root = str(self.tmp / "moved")
		registry = SimpleNamespace(current=lambda: "two", folder=lambda key: root, rows={"two": {"folder": root}})
		
		def build(new):
			"""Half a database, then an error."""
			Path(new).write_text("")
			raise OSError("disk full")
		for current, refusal, text in ((lambda: None, None, "configuration changed"),
		                               (lambda: SimpleNamespace(rows={"two": {"folder": "elsewhere"}}), None, "configuration changed"),
		                               (lambda: registry, "CODE_SEARCH_DB is set", "CODE_SEARCH_DB is set"),
		                               (lambda: registry, None, "rebuild failed: disk full")):
			with self.assertRaisesRegex(moved.KitError, text):
				moved.rebuild(registry, current, db, build, refusal)
		self.assertEqual(moved.stored(db), {"root": str(self.tmp / "two")})
		self.assertFalse(os.path.exists(db + ".new"))


class TestIsolation(unittest.TestCase):
	"""The shared test helper drops the caller's index folders and project selection."""

	def test_caller_variables_are_dropped(self):
		"""Importing kit.py clears them, also for a file that the runner started."""
		names = ("SESSION_MASTER_RAG_DIR", "CLAUDE_RAG_DIR", "SESSION_MASTER_PROJECT_ID")
		tests = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
		code = "import os, sys; sys.path.insert(0, %r); import kit; print([n for n in %r if n in os.environ])" % (tests, names)
		r = subprocess.run([sys.executable, "-I", "-c", code], env=dict(os.environ, **{n: "x" for n in names}), capture_output=True, text=True, timeout=300)
		self.assertEqual(r.stdout.strip(), "[]", r.stderr)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
