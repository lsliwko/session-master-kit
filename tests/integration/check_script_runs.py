"""Real runs of the script buttons: one report per run, one run at a time, what Stop ends and what survives. The cases run in an own
Python process with the temporary project of tests/dashfix.py; every process they start is ended again."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import unittest
from unittest import mock

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LONG = "#!/bin/sh\nsleep 60 &\necho $! > grandchild.pid\necho started\nwait\n"


def cases():
	for name in [k for k in os.environ if k.startswith(("SMK_AGENT", "SESSION_MASTER_", "CLAUDE_", "MASTER_"))]:
		del os.environ[name]  # the cases act as a master, also when an agent runs them
	sys.path.insert(0, TESTS)
	import kit as tkit  # noqa: F401  (shared test helper)
	import dashfix as F
	from dash_request import Client

	def until(what, seconds=30):
		end = time.monotonic() + seconds
		while time.monotonic() < end:
			got = what()
			if got:
				return got
			time.sleep(0.05)
		raise AssertionError("not reached in %d s" % seconds)

	def gone(pid):
		try:
			os.kill(pid, 0)
		except ProcessLookupError:
			return True
		from smk.base import platform_compat as PC
		return PC.pid_zombie(pid) is True

	class Runs(unittest.TestCase):
		@classmethod
		def setUpClass(cls):
			F.build()
			os.environ.update(F.ENV)
			client = Client(F.KIT)
			cls.ledger = client.api.D.M._submod("ledger")
			from smk.session import script_runs
			from smk.ledger import script_actions
			cls.runs, cls.actions = script_runs, script_actions

		def setUp(self):
			self.bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
			self.asked = []

		def tearDown(self):
			for n, action in self.asked:
				try:
					self.runs.stop(n, action)
				except Exception:
					pass
			self.bystander.kill()
			self.bystander.wait()
			until(lambda: not any(r["status"] in self.runs.ACTIVE for r in self.runs._load().values()))
			for name in ("grandchild.pid",):
				Path(F.PROJ, name).unlink(missing_ok=True)

		def button(self, name, text, *args):
			Path(F.PROJ, name).write_text(text, encoding="utf-8", newline="\n")
			Path(F.PROJ, name).chmod(0o755)
			code, out = F.cli("q-add", "--title", name, "Question %s %d?" % (name, time.monotonic_ns()), "--action", name, name, *args)
			self.assertEqual(code, 0, out)
			n = int(out.split("added Q")[1].split(":")[0])
			action = self.actions.of(self.ledger.ledger_events(False), n)[0]["id"]
			self.asked.append((n, action))
			return n, action

		def start(self, n, action):
			return self.runs.start(self.ledger.ledger_events(False), n, action)

		def record(self, run_id):
			return self.runs._load()[run_id]

		def ended(self, run_id):
			return until(lambda: (lambda r: r if r["status"] not in self.runs.ACTIVE and r.get("posted") and r.get("chatted") else None)(self.record(run_id)))

		def reports(self, n):
			posts = [r for r in self.ledger.M.read_inbox()[0] if r.get("from") == "script-button" and r["text"].startswith("Q%d " % n)]
			events = self.ledger.ledger_events(False)
			lines = [e for e in events if e.get("event") == "script_result" and str(e.get("id")) == str(n)]
			return [p["text"] for p in posts], len(lines)

		def grandchild(self):
			path = Path(F.PROJ, "grandchild.pid")
			return int(until(lambda: path.exists() and path.read_text().strip()))

		def script(self, text, run_id):
			"""A process of its own that acts as the supervisor or reporter, with TEXT run before."""
			code = ("import os, sys, time; sys.path.insert(0, sys.argv[1]); import master\n"
			        "from smk.session import script_runs as R, inbox\n" + text)
			return subprocess.Popen([sys.executable, "-I", "-c", code, F.KIT, run_id], cwd=F.PROJ, env=dict(os.environ),
			                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

		def pending(self, name, text):
			"""A started run whose supervisor was not spawned: the case runs it itself."""
			n, a = self.button(name, text)
			from smk.base import platform_compat as PC
			with mock.patch.object(PC, "spawn_detached", return_value=999999999):
				return n, a, self.start(n, a)

		def test_first_line_options_are_passed_on(self):
			n, a = self.button("e.sh", "#!/bin/sh -e\nfalse\necho CONTINUED\n")
			rec = self.ended(self.start(n, a))
			self.assertEqual((rec["status"], rec["exit"], rec["tail"]), ("failed", 1, []), rec)
			n, a = self.button("o.py", "#!/usr/bin/env -S python3 -O\nimport sys\nprint(sys.flags.optimize)\n")
			self.assertEqual(self.ended(self.start(n, a))["tail"], ["1"])

		def test_python_script_is_main(self):
			n, a = self.button("main.py", "import pickle\nclass C: pass\nprint(type(pickle.loads(pickle.dumps(C()))).__name__, __name__)\n")
			rec = self.ended(self.start(n, a))
			self.assertEqual(rec["tail"], ["C __main__"], rec)

		def test_control_characters_leave_the_tail(self):
			n, a = self.button("esc.py", "print('a\\x1b[31mred\\x07b')\n")
			tail = self.ended(self.start(n, a))["tail"]
			self.assertNotIn("\x1b", tail[0])
			self.assertNotIn("\x07", tail[0])

		def test_label_is_plain_text_in_the_chat(self):
			n, a = self.button("**bold** `x`.sh", "#!/bin/sh\necho x\n")
			self.ended(self.start(n, a))
			line = next(e["text"] for e in self.ledger.ledger_events(False) if e.get("event") == "script_result" and str(e.get("id")) == str(n))
			self.assertTrue(line.startswith("Script ``**bold** `x`.sh``: done"), line)

		def test_changed_before_the_supervisor_reads(self):
			n, a, run = self.pending("late.sh", "#!/bin/sh\necho OLD\n")
			Path(F.PROJ, "late.sh").write_text("#!/bin/sh\necho NEW > late.ran\n", encoding="utf-8")
			self.runs.run(run)
			rec = self.record(run)
			self.assertEqual(rec["status"], "failed", rec)
			self.assertIn("changed since", rec["note"])
			self.assertFalse(Path(F.PROJ, "late.ran").exists())

		def test_supervisor_lost_before_the_pid_is_saved(self):
			for name, text in (("gate.sh", "#!/bin/sh\necho ran > gate.ran\n"), ("gate.py", "open('gate.ran', 'w')\n")):
				n, a, run = self.pending(name, text)
				done = self.script("own = os.getpid()\n"
				                   "real = R._identity\n"
				                   "R._identity = lambda pid: real(pid) if pid == own else os._exit(9)\n"
				                   "R.run(sys.argv[2])\n", run)
				self.assertEqual(done.wait(150), 9, done.stdout.read())
				done.stdout.close()
				time.sleep(1)
				self.assertFalse(Path(F.PROJ, "gate.ran").exists(), "an unrecorded script ran")
				runs = self.runs._load()
				runs[run]["started"] -= 60
				self.runs._save(runs)
				self.runs.reconcile()
				self.assertIn("found dead", self.ended(run)["note"])

		def test_one_post_after_a_crash_between_post_and_record(self):
			n, a, run = self.pending("crash.sh", "#!/bin/sh\necho x\n")
			done = self.script("real = inbox.post\n"
			                   "def post(*args, **kw):\n"
			                   "\treal(*args, **kw); os._exit(9)\n"
			                   "inbox.post = post\n"
			                   "R.run(sys.argv[2])\n", run)
			self.assertEqual(done.wait(150), 9, done.stdout.read())
			done.stdout.close()
			self.runs.reconcile()
			self.ended(run)
			posts, lines = self.reports(n)
			self.assertEqual((len(posts), lines), (1, 1))

		def test_two_reporters_and_a_failing_chat_line_post_once(self):
			n, a, run = self.pending("twice.py", "print(1)\n")
			with mock.patch.object(self.runs, "report"):
				self.runs.run(run)
			count = Path(F.PROJ, "posts.count")
			count.unlink(missing_ok=True)
			text = ("real = inbox.post\n"
			        "def post(*args, **kw):\n"
			        "\topen('posts.count', 'a').write('x'); time.sleep(1); real(*args, **kw)\n"
			        "inbox.post = post\n"
			        "from smk.base.errors import KitError\n"
			        "master._submod('ledger')\n"
			        "from smk.ledger import script_actions\n"
			        "def fail(*args): raise KitError('no chat')\n"
			        "script_actions.chat_line = fail\n"
			        "R.report(sys.argv[2])\n")
			both = [self.script(text, run) for _ in range(2)]
			for process in both:
				self.assertEqual(process.wait(150), 0, process.stdout.read())
				process.stdout.close()
			self.assertEqual(count.read_text(), "x")
			self.runs.report(run)
			self.assertEqual(len(self.reports(n)[0]), 1)

		def test_script_goes_on_without_its_supervisor(self):
			n, a = self.button("alone.sh", "#!/bin/sh\necho started\nwhile [ ! -e go ]; do sleep 0.1; done\nrm go\necho more\necho x > alone.done\n")
			run = self.start(n, a)
			log = Path(self.runs._run_folder(run), "output.log")
			until(lambda: log.exists() and "started" in log.read_text())
			os.kill(self.record(run)["runner"]["pid"], signal.SIGKILL)
			until(lambda: not self.runs._alive(self.record(run)["runner"]))
			Path(F.PROJ, "go").write_text("")
			until(lambda: Path(F.PROJ, "alone.done").exists())
			self.assertIn("more", log.read_text())

		def test_stop_without_supervisor_ends_the_whole_group(self):
			n, a = self.button("deaf.sh", "#!/bin/sh\n(trap '' TERM; exec sleep 60) &\necho $! > grandchild.pid\nwait\n")
			run = self.start(n, a)
			child = self.grandchild()
			time.sleep(0.3)
			os.kill(self.record(run)["runner"]["pid"], signal.SIGKILL)
			until(lambda: not self.runs._alive(self.record(run)["runner"]))
			self.runs.stop(n, a)
			until(lambda: gone(child), 5)

		def test_what_the_script_leaves_in_its_group_stays(self):
			n, a = self.button("left.sh", "#!/bin/sh\nnohup sleep 60 >/dev/null 2>&1 &\necho $! > grandchild.pid\n")
			run = self.start(n, a)
			self.assertEqual(self.ended(run)["status"], "done")
			left = self.grandchild()
			try:
				self.assertFalse(gone(left), "a normal end ended what the script left")
			finally:
				os.kill(left, signal.SIGKILL)

		def test_stop_ends_members_that_ignore_the_signal(self):
			n, a = self.button("deaf2.sh", "#!/bin/sh\n(trap '' TERM; exec sleep 60) &\necho $! > grandchild.pid\nwait\n")
			run = self.start(n, a)
			child = self.grandchild()
			time.sleep(0.3)
			self.runs.stop(n, a)
			self.ended(run)
			until(lambda: gone(child), 5)

		def cleanup_on_stop(self, name, last, lost):
			mark = Path(F.PROJ, "trap.ran")
			mark.unlink(missing_ok=True)
			n, a = self.button(name, "#!/bin/sh\ntrap 'echo x > trap.ran; exit 1' TERM\necho $$ > grandchild.pid\n" + last)
			run = self.start(n, a)
			self.grandchild()
			time.sleep(0.3)
			if lost:
				os.kill(self.record(run)["runner"]["pid"], signal.SIGKILL)
				until(lambda: not self.runs._alive(self.record(run)["runner"]))
			self.runs.stop(n, a)
			self.ended(run)
			self.assertTrue(mark.exists(), "the script's cleanup did not run")

		def test_stop_lets_the_script_clean_up(self):
			self.cleanup_on_stop("trap.sh", "sleep 60 &\nwait\n", False)

		def test_stop_without_supervisor_signals_the_whole_group(self):
			self.cleanup_on_stop("trap2.sh", "sleep 60\necho not-reached\n", True)	# the shell waits: its trap runs when the sleep gets the signal too

		def test_the_named_shell_runs(self):
			other = Path(F.PROJ, "otherbin")
			other.mkdir(exist_ok=True)
			(other / "bash").write_text("#!/bin/sh\necho OTHER\n", encoding="utf-8")
			(other / "bash").chmod(0o755)
			n, a = self.button("named.sh", "#!/bin/bash\necho $BASH\n")
			with mock.patch.dict(os.environ, PATH=str(other) + os.pathsep + os.environ["PATH"]):
				run = self.start(n, a)
			self.assertEqual(self.ended(run)["tail"], ["/bin/bash"])

		def test_stop_leaves_a_program_of_its_own_session(self):
			n, a = self.button("game.py", "import subprocess, sys\n"
			                   "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
			                   "open('grandchild.pid', 'w').write(str(p.pid))\n"
			                   "p.wait()\n")
			run = self.start(n, a)
			game = self.grandchild()
			try:
				self.runs.stop(n, a)
				self.assertEqual(self.ended(run)["note"], "stopped")
				self.assertFalse(gone(game), "Stop ended a program in another session")
			finally:
				os.kill(game, signal.SIGKILL)

		def test_running_button_stays_stoppable(self):
			n, a = self.button("keep.sh", LONG)
			run = self.start(n, a)
			self.grandchild()
			for args in (["--clear"], ["--action", "Other", "keep.sh"]):
				code, out = F.cli("q-action", n, *args)
				self.assertNotEqual(code, 0, args)
				self.assertIn("runs. Stop it", out)
			self.assertNotEqual(F.cli("q-write", n, "new", "--action", "Other", "keep.sh")[0], 0)
			from smk.ledger import append
			append.ledger_append([{"kind": "q", "id": n, "event": "script", "actions": []}])
			shown = self.runs.view(self.ledger.ledger_events(False), n)[0]
			self.assertEqual([(s["id"], s["label"], s["status"]) for s in shown], [(a, "keep.sh", "running")])
			self.runs.stop(n, a)
			self.ended(run)
			self.assertEqual(self.runs.view(self.ledger.ledger_events(False), n)[0], [])

		def test_server_reports_a_dead_run(self):
			n, a, run = self.pending("server.sh", "#!/bin/sh\necho x\n")
			runs = self.runs._load()
			runs[run]["started"] -= 60
			self.runs._save(runs)
			with socket.socket() as probe:
				probe.bind(("127.0.0.1", 0))
				port = probe.getsockname()[1]
			server = subprocess.Popen([sys.executable, "-I", str(Path(F.KIT, "dashboard.py")), "--port", str(port)], cwd=F.PROJ,
			                          env=dict(os.environ, SESSION_MASTER_DASHBOARD_AUTO_RESTART="0"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
			try:
				self.assertIn("found dead", self.ended(run)["note"])
			finally:
				server.terminate()
				server.wait(150)

		def test_one_report_and_the_environment(self):
			os.environ["DEMO_API_TOKEN"] = "not-for-scripts"
			os.environ["SESSION_MASTER_DASHBOARD_WRITE"] = "1"
			try:
				n, a = self.button("env.sh", '#!/bin/sh\npwd\necho "args: $*"\nenv | grep -E "DEMO_API_TOKEN|DASHBOARD_WRITE" || echo clean\n', "one two", "$(id)")
				run = self.start(n, a)
			finally:
				del os.environ["DEMO_API_TOKEN"], os.environ["SESSION_MASTER_DASHBOARD_WRITE"]
			rec = self.ended(run)
			self.assertEqual((rec["status"], rec["exit"]), ("done", 0), rec)
			self.assertEqual(rec["tail"], [os.path.realpath(F.PROJ), "args: one two $(id)", "clean"])
			self.runs.report(run)
			self.runs.reconcile()
			posts, lines = self.reports(n)
			self.assertEqual((len(posts), lines), (1, 1))
			for part in ("env.sh", "exit 0", "output.log", "args: one two"):
				self.assertIn(part, posts[0])

		def test_failed_python_script(self):
			n, a = self.button("fail.py", "import sys\nprint(__file__.endswith('fail.py'), sys.argv[1:])\nsys.exit(3)\n", "x")
			rec = self.ended(self.start(n, a))
			self.assertEqual((rec["status"], rec["exit"], rec["tail"]), ("failed", 3, ["True ['x']"]), rec)
			self.assertEqual(len(self.reports(n)[0]), 1)

		def test_checked_bytes_run(self):
			n, a = self.button("self.sh", "#!/bin/sh\nprintf '#!/bin/sh\\necho CHANGED\\n' > \"$0\"\necho ORIGINAL\n")
			rec = self.ended(self.start(n, a))
			self.assertEqual(rec["tail"], ["ORIGINAL"], rec)
			with self.assertRaisesRegex(Exception, "changed since"):
				self.start(n, a)

		def test_one_at_a_time_and_stop_ends_only_its_group(self):
			n, a = self.button("long.sh", LONG)
			m, b = self.button("other.sh", "#!/bin/sh\necho other\n")
			run = self.start(n, a)
			child = self.grandchild()
			for question, action in ((n, a), (m, b)):
				with self.assertRaisesRegex(Exception, "Already running: Q%d" % n):
					self.start(question, action)
			with self.assertRaisesRegex(Exception, "does not run"):
				self.runs.stop(m, b)
			self.runs.stop(n, a)
			rec = self.ended(run)
			self.assertEqual((rec["status"], rec["note"]), ("failed", "stopped"), rec)
			until(lambda: gone(child))
			self.assertIsNone(self.bystander.poll())
			self.assertEqual(len(self.reports(n)[0]), 1)
			self.ended(self.start(m, b))  # a second run starts after the end

		def test_two_processes_start_one(self):
			n, a = self.button("twice.sh", LONG)
			code = ("import sys; sys.path.insert(0, sys.argv[1]); import master\n"
			        "from smk.session import script_runs\n"
			        "try:\n"
			        "\tscript_runs.start(master._submod('ledger').ledger_events(False), int(sys.argv[2]), sys.argv[3]); print('started')\n"
			        "except script_runs.Busy:\n"
			        "\tprint('busy')\n")
			both = [subprocess.Popen([sys.executable, "-I", "-c", code, F.KIT, str(n), a], cwd=F.PROJ, env=dict(os.environ),
			                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(2)]
			self.assertEqual(sorted(p.communicate(timeout=300)[0].strip() for p in both), ["busy", "started"])
			self.grandchild()
			self.assertEqual(sum(r["q"] == n for r in self.runs._load().values()), 1)

		def test_run_survives_its_starter(self):
			n, a = self.button("survive.sh", "#!/bin/sh\nwhile [ ! -e go ]; do sleep 0.1; done\nrm go\necho went on\n")
			code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import master\n"
			        "from smk.session import script_runs\n"
			        "print(script_runs.start(master._submod('ledger').ledger_events(False), int(sys.argv[2]), sys.argv[3]), flush=True)\n"
			        "time.sleep(60)\n")
			server = subprocess.Popen([sys.executable, "-I", "-c", code, F.KIT, str(n), a], cwd=F.PROJ, env=dict(os.environ),
			                          stdout=subprocess.PIPE, text=True, start_new_session=True)
			try:
				run = server.stdout.readline().strip()
				until(lambda: self.record(run)["status"] == "running")
			finally:
				os.killpg(server.pid, signal.SIGKILL)
				server.wait()
				server.stdout.close()
			self.runs.reconcile()
			self.assertEqual(self.record(run)["status"], "running")
			Path(F.PROJ, "go").write_text("")
			self.assertEqual(self.ended(run)["tail"], ["went on"])
			self.assertEqual(len(self.reports(n)[0]), 1)

		def test_supervisor_lost(self):
			n, a = self.button("lost.sh", LONG)
			run = self.start(n, a)
			child = self.grandchild()
			os.kill(self.record(run)["runner"]["pid"], signal.SIGKILL)
			until(lambda: not self.runs._alive(self.record(run)["runner"]))
			self.runs.reconcile()
			self.assertEqual(self.record(run)["status"], "running")
			os.killpg(self.record(run)["child"]["pid"], signal.SIGKILL)
			until(lambda: gone(child))

			def reconciled():
				self.runs.reconcile()
				return self.record(run)["status"] == "failed"
			until(reconciled)
			self.runs.reconcile()
			self.assertIn("found dead", self.ended(run)["note"])
			self.assertEqual((len(self.reports(n)[0]), self.reports(n)[1]), (1, 1))

		def test_stop_without_supervisor(self):
			n, a = self.button("orphan.sh", LONG)
			run = self.start(n, a)
			child = self.grandchild()
			os.kill(self.record(run)["runner"]["pid"], signal.SIGKILL)
			until(lambda: not self.runs._alive(self.record(run)["runner"]))
			self.runs.stop(n, a)
			until(lambda: gone(child))
			self.assertEqual(self.ended(run)["note"], "stopped")

		def test_reused_pid_is_never_signalled(self):
			n, a = self.button("reuse.sh", "#!/bin/sh\necho x\n")
			for start, refused in (("another start time", False), ("", True)):
				runs = self.runs._load()
				runs["fake"] = {"q": n, "action": a, "label": "reuse.sh", "project": "home", "status": "running", "started": time.time(),
				                "runner": None, "child": {"pid": self.bystander.pid, "start": start}}
				self.runs._save(runs)
				if refused:
					with self.assertRaisesRegex(Exception, "cannot be verified"):
						self.runs.stop(n, a)
				else:
					self.runs.stop(n, a)
				self.assertIsNone(self.bystander.poll(), "signalled a process it did not start")
				runs = self.runs._load()
				del runs["fake"]
				self.runs._save(runs)

		def test_log_and_tail_have_a_limit(self):
			n, a = self.button("big.py", "for i in range(3000):\n\tprint(i, 'x' * 2000)\nfor i in range(20):\n\tprint('short', i)\nprint('y' * 900)\nprint('the end')\n")
			run = self.start(n, a)
			rec = self.ended(run)
			log = Path(self.runs._run_folder(run), "output.log")
			self.assertLessEqual(log.stat().st_size, self.runs.MAX_LOG + 100)
			self.assertTrue(log.read_bytes().startswith(b"[earlier output cut]"))
			self.assertEqual((len(rec["tail"]), rec["tail"][-1]), (self.runs.TAIL_LINES, "the end"))
			self.assertLessEqual(max(map(len, rec["tail"])), self.runs.TAIL_LINE)

	return Runs


def check_script_runs():
	if os.name == "nt":
		return "SKIP", "the cases use sh scripts and POSIX process groups"
	done = subprocess.run([sys.executable, "-I", os.path.abspath(__file__)], capture_output=True, text=True, timeout=3000)
	return ("PASS", done.stderr.strip().splitlines()[-1]) if done.returncode == 0 else ("FAIL", done.stderr[-3000:])


CHECKS = [("script-runs", check_script_runs)]

if __name__ == "__main__":
	suite = unittest.defaultTestLoader.loadTestsFromTestCase(cases())
	sys.exit(0 if unittest.TextTestRunner().run(suite).wasSuccessful() else 1)
