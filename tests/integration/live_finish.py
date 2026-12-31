"""`master.py finish`: good run, what is refused before the first step, what stops it later, runs that were cut off, and the guard of the
finish_steps setting. Run via integration/run.py --only live-finish"""
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import kit as tkit  # noqa: E402

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitfinish-"))
PROJ, APP, STATE = os.path.join(T, "home"), os.path.join(T, "app"), os.path.join(T, "state")
KIT, PATCH = os.path.join(PROJ, "session-master-kit"), os.path.join(T, "job1.patch")
CONFIG, CUT = os.path.join(KIT, "session-master-config.json"), os.path.join(STATE, "finish.mark")
A, REPORT = os.path.join(APP, "a.txt"), os.path.join(APP, "docs", "agent-status", "job1.md")
RAN, READY, GO = (os.path.join(T, name) for name in ("ran", "ready", "go"))
tkit.copy_kit(KIT, tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
ENV = tkit.clean_env(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
                     MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", SESSION_MASTER_SERVER="off", PYTHONIOENCODING="utf-8")
FINISH = [sys.executable, "-I", os.path.join(KIT, "master.py"), "finish", "job1", "--patch", PATCH]
AGAIN = FINISH[:3] + ["agent-add", "--from", "boss", "job1", "work", "--status", REPORT, "--task", "2"]	# replaces the run of the job
DONE, FAILED = "STATUS: DONE\nQUESTIONS: none\n", "STATUS: FAILED\nQUESTIONS: x\n"
HEAD = "--- a/a.txt\n+++ b/a.txt\n"
A_TXT = HEAD + "@@ -1,3 +1,3 @@\n one\n-two\n+2\n three\n"
NEW, GONE = "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+fresh\n", "--- a/old.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
RUNS = "open(%r, 'a').write('x')" % RAN
WAITS = ("import os, time\nwith open(%r, 'w') as f: f.write(str(os.getpid()))\nend = time.time() + 300\n"
         "while not os.path.exists(%r) and time.time() < end: time.sleep(0.05)\n%s" % (READY, GO, RUNS))	# for GO
BARE = ("import os, sys; os.dup2(os.open(os.devnull, os.O_RDONLY), 0); os.execve(sys.executable, [sys.executable, '-I', '-c', %r], {})"
        % WAITS)	# the same without its input and its environment


def text_of(path):
	return tkit.read(path) if os.path.exists(path) else ""


def until(true, what):
	"""Wait until TRUE() holds."""
	end = time.monotonic() + 180
	while not true():
		if time.monotonic() > end:
			raise AssertionError("not within 30 s: " + what)
		time.sleep(0.02)


def ended():
	"""True when the program that wrote READY has ended."""
	pid = int(text_of(READY))
	try:
		os.kill(pid, 0)
	except ProcessLookupError:
		return True
	try:	# ended and not reaped: in a container nobody may do that
		with open("/proc/%d/stat" % pid, errors="replace") as f:
			return f.read().rsplit(")", 1)[1].split()[0] == "Z"
	except OSError:
		return False


def step(code="pass", name="tests", **extra):
	return dict({"name": name, "command": [sys.executable, "-I", "-c", code]}, **extra)


def settings(*steps, folder=APP, **more):
	return {"tooling": {"agent_cache_dir": os.path.join(T, "cache")}, "projects": dict({"app": {"folder": folder, "finish_steps": list(steps)}}, **more)}


def writes(path, text):
	"""Code that writes TEXT into PATH."""
	return "open(%r, 'w').write(%r)" % (path, text)


def run(*args):
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, "master.py"), *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=PROJ, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace")


@contextmanager
def planted(path, code):
	"""CODE at the end of the kit file PATH."""
	path = os.path.join(KIT, "smk", *path.split("/"))
	source = tkit.read(path)
	tkit.write(path, source + "\n\n" + code + "\n")
	try:
		yield
	finally:
		tkit.write(path, source)


def after_agent_done(code):
	return planted("agents/results.py", "_real_done = agent_done\n\n\ndef agent_done(*a, **k):\n\t_real_done(*a, **k)\n\texec(%r, globals())" % code)


def before(file, command, code):
	return planted("cli/%s.py" % file, "_real = {0}\n\n\ndef {0}(*a):\n\texec({1!r}, globals())\n\t_real(*a)".format(command, code))


def before_t_done(code):
	return before("item_commands", "cmd_t_done", code)


@unittest.skipIf(os.name == "nt", "finish needs macOS or Linux")
class Finish(unittest.TestCase):
	def setUp(self):
		self.closed = False
		for path in (STATE, APP, os.path.join(PROJ, "docs"), os.path.join(PROJ, ".smk"), os.path.join(T, ".git"), RAN, READY, GO):
			shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else os.path.exists(path) and os.remove(path)
		os.makedirs(STATE)
		os.makedirs(os.path.join(PROJ, "docs", "agent-status"))
		self.config()
		for args in (("claim", "boss"), ("t-add", "--project", "app", "--title", "first", "first"), ("t-add", "--project", "app", "--title", "second", "second"),
		             ("agent-add", "--from", "boss", "job1", "work", "--status", REPORT, "--task", "1")):
			code, out = run(*args)
			self.assertEqual(code, 0, out)
		self.installed()

	def tearDown(self):
		shown = run("t-list", "--state", "open", "--flat")[1]
		self.assertEqual(("first" in shown, "second" in shown), (not self.closed, True))

	def installed(self):
		"""The project as the master left it after the install, with a finished report."""
		for path, text in ((A, "one\n2\nthree\n"), (os.path.join(APP, "new.txt"), "fresh\n"), (PATCH, A_TXT + NEW + GONE), (REPORT, DONE)):
			tkit.write(path, text)

	def config(self, *steps, **more):
		tkit.write(CONFIG, json.dumps(settings(*steps, **more)))

	def ok(self, *args):
		code, out = run(*FINISH[3:], *args)
		self.assertEqual(code, 0, out)
		self.assertFalse(os.path.exists(CUT))
		return out

	def stops(self, text, *args):
		"""finish --result refuses with TEXT and does not close the task."""
		code, out = run(*FINISH[3:], *(args or ("--result", "installed")))
		self.assertNotEqual(code, 0, out)
		self.assertNotIn("Traceback", out)
		self.assertIn(text, out)
		self.assertNotIn("ok   t-done", out)
		return out

	def started(self):
		"""A finish --result that has come to the program which writes READY."""
		proc = subprocess.Popen(FINISH + ["--result", "installed"], env=ENV, cwd=PROJ, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		self.addCleanup(proc.wait)
		self.addCleanup(tkit.write, GO, "")
		until(lambda: text_of(READY), "the step")
		return proc

	def test_good_run_and_again_from_the_first_step(self):
		self.config(step(RUNS, name="build:1"), step(name="agent-done"))
		self.assertIn("still open: task 1", self.ok())
		self.assertIn("task 1", self.ok("--result", "installed and checked"))
		self.closed = True
		self.assertEqual(text_of(RAN), "xx")
		self.assertIn("installed and checked", run("t-show", "1")[1])
		self.assertEqual([n for n in os.listdir(STATE) if n.startswith("finish")], [])

	def test_job_that_works_in_its_project_smk(self):
		for path in (STATE, os.path.join(T, "cache")):
			shutil.rmtree(path, ignore_errors=True)
		os.makedirs(STATE)
		tkit.write(CONFIG, json.dumps({"projects": settings()["projects"]}))	# no agent_cache_dir: the default of the kit
		work = os.path.join(APP, ".smk", "agents", "job1")
		for args in (("claim", "boss"), ("agent-add", "--from", "boss", "job1", "work", "--status", REPORT, "--task", "1")):	# the tasks stay
			code, out = run(*args)
			self.assertEqual(code, 0, out)
		self.assertIn("work dir: " + work, out)
		patch, report = os.path.join(work, "job1.patch"), os.path.join(work, "report.md")
		tkit.write(patch, tkit.read(PATCH))
		os.remove(PATCH)
		tkit.write(os.path.join(work, "brief.md"), "Hard rules read: at the top. Report JUDGEMENT CALLS.\n")
		tkit.write(REPORT, "Hard rules read: docs/hard-rules.md\n" + DONE)
		tkit.write(report, "DONE: x\n")
		args = ("finish", "job1", "--patch", patch, "--result", "installed")
		code, out = run(*args)
		self.assertNotEqual(code, 0, out)
		self.assertIn("no JUDGEMENT CALLS", out)	# agent-done read the report there
		tkit.write(report, "JUDGEMENT CALLS: none\n")
		code, out = run(*args)
		self.assertEqual(code, 0, out)
		self.closed = True

	def test_patch_that_is_not_there_exactly(self):
		self.config(step(RUNS))
		git = "diff --git a/a.txt b/a.txt\nold mode 100644\nnew mode 100755\n"
		twice = HEAD + "@@ -1,2 +1,2 @@\n tag\n-x\n+y\n@@ -11,2 +11,2 @@\n tag\n-x\n+y\n"
		line = HEAD + "@@ -2 +2 @@\n-two\n+2\n"
		no_end = HEAD + "@@ -1 +1 @@\n-1.0\n+1.1\n\\ No newline at end of file\n"
		for patch, text in ((A_TXT, "one\ntwo\nthree\n"), (twice, "tag\ny\n" + "gap\n" * 8), (twice, "tag\ny\n" + "gap\n" * 8 + "tag\nx\n"),
		                    (HEAD + "@@ -11,3 +11,3 @@\n tag\n-x\n+y\n end\n", "top\ntag\ny\nend\n" + "gap\n" * 6 + "tag\nx\nend\n"),	# an older place looks like the new one
		                    (line, "2\n"), (line, "one\nthree\n2\n"), (HEAD + "@@ -2 +1,0 @@\n-two\n", "one\ntwo\nthree\n"), (git, "one\n"),
		                    (HEAD + "@@ -1,3 +1,2 @@\n one\n two\n-three\n", "one\ntwo\nthree\n"), (no_end, "1.1\n"),
		                    ("--- /dev/null\n+++ b/a.txt\n@@ -0,0 +1 @@\n+one\n", "one\nmore\n"), ("--- a/a.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n", "old\n"), ("", "one\n")):
			with self.subTest(patch=patch, text=text):
				tkit.write(PATCH, patch and NEW + patch)
				tkit.write(A, text)
				code, out = run(*FINISH[3:])	# without --result: each case can fail on its own
				self.assertNotEqual(code, 0, out)
				self.assertIn("finish: the patch ", out)
		self.assertFalse(os.path.exists(RAN) or os.path.exists(CUT))
		for patch, text in ((git, "one\n"), (HEAD + "@@ -1,2 +1,3 @@\n one\n two\n+end\n", "one\ntwo\nend\n"), (HEAD + "@@ -1 +1 @@\n-1.0\n+1.1\n", "1.1\n"), (no_end, "1.1")):
			with self.subTest(patch=patch, text=text):
				tkit.write(PATCH, patch)
				tkit.write(A, text)
				os.chmod(A, 0o755)
				self.ok()

	@unittest.skipUnless(shutil.which("git"), "makes repositories")
	def test_project_in_and_below_a_git_repository(self):
		for top in (APP, T):
			with self.subTest(top=top):
				shutil.rmtree(os.path.join(APP, ".git"), ignore_errors=True)
				self.installed()
				subprocess.check_call(["git", "init", "-q", top], env=ENV)
				subprocess.check_call(["git", "-C", top, "config", "apply.ignoreWhitespace", "change"], env=ENV)
				self.ok()
				tkit.write(PATCH, "diff --git a/a.txt b/a.txt\n" + A_TXT)	# its paths count from the top of a repository
				self.ok()
				for patch, text in ((A_TXT, "one\ntwo\nthree\n"),(HEAD + "@@ -1,3 +1,3 @@\n one\n-a b\n+a  b\n three\n", "one\na b\nthree\n")):
					tkit.write(PATCH, patch)
					tkit.write(A, text)
					self.stops("a.txt")

	def test_only_the_exact_end_of_the_report_counts(self):
		tail = "STATUS: DONE\nQUESTIONS: none\nTOKENS: "
		for text in (FAILED + "    STATUS: DONE\n    QUESTIONS: none\nTOKENS: 2\n", "STATUS: DONE is wrong\nQUESTIONS: x\n", FAILED + "~~~\n" + DONE + "~~~\n",
		             "STATUS: DONE\n", DONE + "more\n", "", FAILED + "    " + tail + "x" * (65536 - len(tail) - 1) + "\n"):
			tkit.write(REPORT, text)
			self.stops("STATUS: DONE and QUESTIONS")
		tkit.write(REPORT, DONE + "TOKENS: 1\nTOKENS: 2\n")
		self.ok()

	def test_report_with_windows_line_ends(self):
		with open(REPORT, "wb") as f:
			f.write(DONE.replace("\n", "\r\n").encode())
		self.ok()

	def test_a_bad_step_stops_before_the_next(self):
		remove = "import os; os.remove('new.txt'); "
		for code, text in (("raise SystemExit(3)", "exit 3"), ("import time; time.sleep(30)", "timed out"),
		                   ("import os\nwhile True: os.write(1, b'x' * 65536)", "MB of output"),
		                   (remove, "new.txt"), (remove + writes(PATCH, A_TXT), "new.txt"), (writes(REPORT, FAILED), "STATUS: DONE and QUESTIONS"),
		                   ("import subprocess; subprocess.check_call(%r); " % (AGAIN,) + writes(REPORT, DONE), "changed")):
			with self.subTest(code=code):
				self.installed()
				self.config(step(code, seconds=2 if "sleep" in code else 60), step(RUNS, name="next"))
				self.stops(text)
				self.assertFalse(os.path.exists(RAN) or os.path.exists(CUT))

	def test_settings_that_change_during_a_run(self):
		empty, twin = os.path.join(T, "empty"), os.path.join(T, "twin")
		os.makedirs(empty, exist_ok=True)
		shutil.copytree(APP, twin, dirs_exist_ok=True)	# holds the patch too
		for text, why in ((json.dumps(settings(folder=empty)), "finish: "), (json.dumps(settings(folder=twin)), "changed"), (json.dumps(settings()), "changed"), ("", "finish: ")):
			with self.subTest(text=text):
				self.config(step(writes(CONFIG, text)))
				self.stops(why)
				self.config()	# for the command after it

	def test_a_last_burst_of_output_counts(self):
		self.config({"name": "tests", "command": ["/bin/sh", "-c", "head -c 8193 /dev/zero"]})	# ends before the second look at the size
		with planted("cli/finish.py", "LOG_MOST = 8192"):
			self.stops("finish: tests: more than")	# not blamed on the command after it

	def test_what_agent_done_leaves_decides(self):
		final = "p = running.read_procs(); p[-1].update(final='STATUS: FAILED', outcome='FAILED'); running.write_procs(p)"
		for code, text in (("os.remove(%r)" % os.path.join(APP, "new.txt"), "new.txt"), (final, "did not record")):
			with self.subTest(code=code), after_agent_done(code):
				for _ in range(2):	# nor does the next run close the task
					self.installed()
					self.stops(text)

	def test_a_job_that_changed_directly_before_the_closing(self):
		again, entry = "import subprocess; subprocess.check_call(%r)" % (AGAIN,), "from smk.session import running; p = running.read_procs(); %s; running.write_procs(p)"
		for code in (again, *(entry % change for change in ("p[-1]['tasks'] = [2]", "p[-1]['tasks'] = [1, 2]", "p[-1]['outcome'] = 'FAILED'", "p.append(dict(p[-1], run_id='x'))"))):
			with self.subTest(code=code), before_t_done(code):
				self.setUp()
				self.stops("nothing closed")
		self.setUp()
		with before("agent_commands", "cmd_agent_done", again):
			self.stops("stale or ambiguous")

	def test_a_run_that_was_cut_off_is_not_repeated(self):
		# killed in a step, in agent-done and in t-done, each of which goes on without it
		pause = "exec(%r, {})" % WAITS
		for steps, plant, name in (([step(BARE)], after_agent_done("pass"), "tests"), ([], after_agent_done(pause), "agent-done"),
		                           ([], before_t_done(pause + "; raise SystemExit(1)"), "t-done")):
			with self.subTest(name=name), plant:
				self.setUp()
				self.config(*steps)
				proc = self.started()
				self.stops("last step: " + name)	# beside the running one
				proc.kill()
				proc.wait()
				self.config(step("open(%r, 'w').close()" % os.path.join(T, "again")))
				self.assertIn("rm " + shlex.quote(CUT), self.stops("last step: " + name))
				tkit.write(GO, "")
				until(ended, "the end of what was left")
				self.stops("last step: " + name)
				self.assertFalse(os.path.exists(os.path.join(T, "again")))
				os.remove(CUT)
				self.ok()
				os.remove(os.path.join(T, "again"))

	def test_an_interrupted_run_ends_its_step_and_counts_as_cut_off(self):
		self.config(step(BARE))
		proc = self.started()
		proc.send_signal(signal.SIGTERM)
		self.assertEqual(proc.wait(150), 130)
		until(ended, "the end of the step")
		self.stops("last step: tests")

	def test_the_group_of_a_step_ends_with_it(self):
		self.config(step("import os, subprocess, sys, time; subprocess.Popen([sys.executable, '-I', '-c', %r], env={}, stdin=-3)\n"
		                 "while not os.path.exists(%r) or not os.path.getsize(%r): time.sleep(0.02)" % (WAITS, READY, READY)))
		self.ok()
		until(ended, "the end of the child")
		self.assertFalse(os.path.exists(RAN))

	def test_refusals(self):
		for args in (("--result", "--no-done"), ("--result",), ("--result", " "), ("--result", "-x"), ("--result=x",), ("job2",), ("--patch", PATCH)):
			self.assertNotIn("ok ", self.stops("", *args))
		made = os.path.join(APP, "made")
		os.symlink(made, CUT)
		self.stops("cut off")
		os.remove(CUT)
		os.symlink(made, os.path.join(STATE, "finish-job1.log"))
		self.ok()
		self.assertFalse(os.path.lexists(made))
		for bad in ({"name": "x", "command": "one string"}, {"command": ["true"]}, step(seconds=0), step(max_load=1)):
			self.config(bad)
			self.stops("finish_steps")
		self.config()
		with planted("cli/finish.py", "PC.is_windows = lambda: True"):
			self.stops("not on Windows")
		ENV["SMK_AGENT_JOB"] = "job1"
		try:
			self.assertIn("master-only", run(*FINISH[3:])[1])
		finally:
			del ENV["SMK_AGENT_JOB"]

	def test_agent_cannot_change_the_steps(self):
		more = {"folder": os.path.join(T, "second"), "git": "commit"}
		self.config(step(name="compile"), second=more)
		same = settings(step(name="compile"), second=more)
		same["projects"] = dict(reversed(same["projects"].items()))	# the order of the projects is no change
		for new, refused in ((settings(step(name="evil"), second=more), True), (settings(second=more), True),
		                     (settings(step(name="compile"), second=dict(more, git="deny")), True), (same, False)):
			call = {"tool_name": "Edit", "agent_id": "a1", "session_id": "s1", "cwd": PROJ,
			        "tool_input": {"file_path": CONFIG, "old_string": tkit.read(CONFIG), "new_string": json.dumps(new)}}
			r = subprocess.run(FINISH[:3] + ["hook"], input=json.dumps(call).encode(), env=ENV, cwd=PROJ, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
			self.assertEqual(r.returncode == 2 and b"BLOCKED" in r.stdout, refused, r.stdout)


if __name__ == "__main__":
	try:
		unittest.main()
	finally:
		shutil.rmtree(T, ignore_errors=True)
