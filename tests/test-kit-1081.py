#!/usr/bin/env python3
"""10.8.1 regression tests: Windows-safe atomic writes, corrupt state files, lock/claim recovery, ps start-time comparison, token
records (agent-done after t-tokens, correction records), kit-checkout ledger guard, quota probe parsing, example plugin guards,
prompt-hook time box, dashboard script JSON. Usage: python3 test-kit-1081.py [KIT_PROJECT_ROOT] [-v]"""
import faulthandler
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

faulthandler.dump_traceback_later(int(os.environ.get("KIT_TEST_TRACEBACK_AFTER", "600")), exit=False)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")


def load(name, path):
	"""Import the Python file `path` as module `name` (registered in sys.modules) and return it."""
	spec = importlib.util.spec_from_file_location(name, path)
	mod = importlib.util.module_from_spec(spec)
	sys.modules[name] = mod
	spec.loader.exec_module(mod)
	return mod


_ISO = tempfile.mkdtemp(prefix="kit1081-mod-")
os.environ["SESSION_MASTER_DIR"] = os.path.join(_ISO, "state")	# the in-process module never sees the real state dir
os.environ["MASTER_LEDGER_FILE"] = os.path.join(_ISO, "ledger.jsonl")
M = load("kit1081_master", os.path.join(KIT, "master.py"))
P = M.P


def tearDownModule():
	"""Remove the temporary state directory used by the in-process kit module."""
	shutil.rmtree(_ISO, ignore_errors=True)


def scrubbed_env(**extra):
	"""Return the environment without kit, session and provider variables, plus the quiet test settings and `extra` overrides."""
	env = {k: v for k, v in os.environ.items()
	       if not any(t in k for t in ("MASTER", "PROJECT_DIR", "SESSION_ID", "SESSION_PID", "CODEX", "GEMINI", "ANTIGRAVITY", "WRITE_GATE",
	                                   "CONTEXT_CAP", "REREAD", "LEDGER_OK", "SMK_"))}
	env.update(MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1", PYTHONIOENCODING="utf-8",
	           AGY_BIN="none")
	env.update({k: str(v) for k, v in extra.items()})
	return env


class Project(unittest.TestCase):
	"""A temp project with a copy of the kit and an isolated state dir; this test process is the master session."""

	def setUp(self):
		"""Copy the kit into a temp project and prepare the isolated environment of the master session."""
		self.tmp = tempfile.mkdtemp(prefix="kit1081-")
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.proj = os.path.join(self.tmp, "proj")
		os.makedirs(os.path.join(self.proj, "docs", "agent-status"))
		shutil.copytree(KIT, os.path.join(self.proj, "session-master-kit"),
		                ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "plugins", "briefs", ".state", "session-master-config.json"))
		self.state = os.path.join(self.tmp, "state")
		os.makedirs(self.state)
		home = os.path.join(self.tmp, "home")
		os.makedirs(home)
		self.env = scrubbed_env(SESSION_MASTER_DIR=self.state, CLAUDE_MASTER_DIR=self.state, SESSION_MASTER_PID=os.getpid(),
		                        CLAUDE_SESSION_PID=os.getpid(), HOME=home, USERPROFILE=home)

	def run_k(self, *args, stdin=None, env=None, cwd=None):
		"""Run master.py of the temp project with `args` and return (exit code, stdout plus stderr)."""
		r = subprocess.run([sys.executable, "-I", os.path.join(self.proj, "session-master-kit", "master.py")] + list(args), cwd=cwd or self.proj,
		                   env=env or self.env, input=stdin, capture_output=True, text=True, timeout=120)
		return r.returncode, r.stdout + r.stderr

	def ok(self, *args, **kw):
		"""Run master.py, assert that it exits with 0 and return its output."""
		rc, out = self.run_k(*args, **kw)
		self.assertEqual(rc, 0, "%s -> %s" % (" ".join(args), out))
		return out

	def ledger(self):
		"""Return the events of the temp project's ledger file."""
		path = os.path.join(self.proj, "docs", "ledger.jsonl")
		with open(path, encoding="utf-8") as f:
			return [json.loads(line) for line in f if line.strip()]


class TokenRecords(Project):
	"""Token records of tasks: no double counting and explicit correction entries."""

	def test_agent_done_after_t_tokens_adds_nothing_again(self):
		"""`agent-done` does not record tokens again for a task whose tokens were already recorded for the same agent."""
		self.ok("claim", "m1081")
		self.ok("t-add", "--title", "job", "task text")
		self.ok("t-tokens", "1", "150000", "--agent", "t1-job")
		out = self.ok("agent-done", "t1-job-20261214", "--tokens", "200000", "--task", "1")
		self.assertIn("not added again", out)
		toks = [e for e in self.ledger() if e.get("event") == "tokens"]
		self.assertEqual([e["tokens"] for e in toks], [150000], toks)

	def test_negative_correction_needs_double_dash_and_note(self):
		"""A negative token count is accepted only after `--` and with a `--note`, and is stored as a correction."""
		self.ok("claim", "m1081")
		self.ok("t-add", "--title", "job", "task text")
		self.ok("t-tokens", "1", "150000", "--agent", "t1-job")
		rc, out = self.run_k("t-tokens", "1", "-50000")
		self.assertNotEqual(rc, 0, out)
		rc, out = self.run_k("t-tokens", "1", "--", "-50000")
		self.assertNotEqual(rc, 0, out)
		self.assertIn("--note", out)
		self.ok("t-tokens", "1", "--note", "counted twice", "--", "-50000")
		toks = [e for e in self.ledger() if e.get("event") == "tokens"]
		self.assertEqual([e["tokens"] for e in toks], [150000, -50000], toks)
		self.assertTrue(toks[-1].get("correction"))


class StateRecovery(Project):
	"""Recovery from corrupt state files: lock, inbox and process registry, and archiving of referenced jobs."""

	def test_claim_moves_an_unreadable_lock_aside(self):
		"""`claim` moves a corrupt master.json to a `.corrupt-` backup and writes a fresh lock."""
		with open(os.path.join(self.state, "master.json"), "w") as f:
			f.write("{not json")
		out = self.ok("claim", "m1081")
		self.assertIn("unreadable", out)
		self.assertTrue([n for n in os.listdir(self.state) if n.startswith("master.json.corrupt-")])
		with open(os.path.join(self.state, "master.json"), encoding="utf-8") as f:
			self.assertEqual(json.load(f)["name"], "m1081")

	def test_corrupt_inbox_line_does_not_break_inbox(self):
		"""A truncated inbox line is reported as an unreadable post while the valid posts are still shown."""
		with open(os.path.join(self.state, "master-inbox.jsonl"), "w", encoding="utf-8") as f:
			f.write(json.dumps({"ts": "2026-12-14 01:00:00", "from": "a", "text": "hi"}) + "\n" + '{"ts": "2026-12-14 01:0' + "\n")
		out = self.ok("inbox")
		self.assertIn("hi", out)
		self.assertIn("unreadable post", out)

	def test_corrupt_registry_is_backed_up_not_overwritten(self):
		"""A corrupt process registry is kept as a `.corrupt-` backup before a new entry is written."""
		rows = [{"kind": "agent", "agent": "a%d" % i, "pid": 1, "lstart": "x", "owner": "m", "what": "w", "added": "2026-12-14 00:00:00"} for i in range(3)]
		with open(os.path.join(self.state, "procs.json"), "w") as f:
			f.write(json.dumps(rows)[:-5])
		self.run_k("agent-add", "--from", "m", "new", "w", "--status", "docs/agent-status/new.md")
		backups = [n for n in os.listdir(self.state) if n.startswith("procs.json.corrupt-")]
		self.assertTrue(backups, os.listdir(self.state))
		with open(os.path.join(self.state, backups[0])) as f:
			self.assertIn('"a2"', f.read())

	def test_archive_keeps_jobs_named_by_open_questions(self):
		"""File archiving leaves the status file of a finished job that an open question still refers to."""
		self.ok("claim", "m1081")
		job = "paint-review-20261208"
		sp = os.path.join(self.proj, "docs", "agent-status", job + ".md")
		with open(sp, "w") as f:
			f.write("Hard rules read\n- 2026-12-08 painted, waiting\nSTATUS: DONE\n")
		old = time.time() - 40 * 86400
		os.utime(sp, (old, old))
		self.ok("q-add", "--title", "Paint", "Install %s? (a) yes (b) no" % job, "--default", "a")
		self.ok("archive-state", "--only", "files", "--older-than", "30")
		self.assertTrue(os.path.exists(sp))


class KitCheckoutGuard(Project):
	"""The ledger guard for a kit source checkout."""

	def test_ledger_write_refused_in_a_kit_checkout(self):
		"""Ledger writes are refused inside a kit source checkout unless SESSION_MASTER_KIT_LEDGER_OK=1 is set."""
		os.makedirs(os.path.join(self.proj, "tests"))
		with open(os.path.join(self.proj, "tests", "test-kit.sh"), "w") as f:
			f.write("#!/bin/sh\n")
		self.ok("claim", "m1081")
		rc, out = self.run_k("t-add", "--title", "x", "y")
		self.assertNotEqual(rc, 0, out)
		self.assertIn("SESSION_MASTER_KIT_LEDGER_OK", out)
		self.assertFalse(os.path.exists(os.path.join(self.proj, "docs", "ledger.jsonl")))
		self.ok("t-add", "--title", "x", "y", env=dict(self.env, SESSION_MASTER_KIT_LEDGER_OK="1"))


class AtomicFiles(unittest.TestCase):
	"""Retrying atomic file operations (replace, unlink, open) and the SQLite read-only URI."""

	def setUp(self):
		"""Create a temp directory removed after the test."""
		self.tmp = tempfile.mkdtemp(prefix="kit1081-io-")
		self.addCleanup(shutil.rmtree, self.tmp, True)

	def test_replace_retries_sharing_violation(self):
		"""An atomic write retries os.replace after sharing-violation errors and leaves no temp file."""
		real, calls = os.replace, []

		def flaky(a, b):
			"""Fail with a sharing violation twice, then perform the real replace."""
			calls.append(1)
			if len(calls) < 3:
				raise PermissionError(13, "sharing violation")
			return real(a, b)
		dst = os.path.join(self.tmp, "f.json")
		with mock.patch.object(P.os, "replace", side_effect=flaky):
			P.write_atomic(dst, "{}")
		self.assertEqual(len(calls), 3)
		self.assertEqual(os.listdir(self.tmp), ["f.json"])

	def test_replace_gives_up_and_removes_temp(self):
		"""When the replace keeps failing, the error is raised after the retry period and the temp file is removed."""
		dst = os.path.join(self.tmp, "f.json")
		with mock.patch.object(P.os, "replace", side_effect=PermissionError(13, "busy")):
			with self.assertRaises(PermissionError):
				P.replace_retry(dst + ".x", dst, seconds=0.05)
			with self.assertRaises(PermissionError):
				P.write_atomic(dst, "{}")
		self.assertEqual(os.listdir(self.tmp), [])

	def test_unlink_and_open_retry(self):
		"""unlink_retry retries a busy file and reports a missing one as False; open_retry still raises FileNotFoundError."""
		path = os.path.join(self.tmp, "a")
		with open(path, "w") as f:
			f.write("x")
		real_unlink, n = os.unlink, []

		def flaky_unlink(p):
			"""Fail with a busy-file error once, then perform the real unlink."""
			n.append(1)
			if len(n) < 2:
				raise PermissionError(32, "in use")
			return real_unlink(p)
		with mock.patch.object(P.os, "unlink", side_effect=flaky_unlink):
			self.assertTrue(P.unlink_retry(path))
		self.assertFalse(P.unlink_retry(path))
		with self.assertRaises(FileNotFoundError):
			P.open_retry(path)

	def test_temp_names_are_unique(self):
		"""Every atomic write uses a temp file name of its own."""
		names = set()
		real = os.replace
		with mock.patch.object(P.os, "replace", side_effect=lambda a, b: (names.add(a), real(a, b))):
			for _ in range(50):
				P.write_atomic(os.path.join(self.tmp, "g"), "x", fsync=False)
		self.assertEqual(len(names), 50)

	def test_sqlite_uri_escapes_path(self):
		"""The read-only SQLite URI escapes `?` and `#` in the file path."""
		uri = P.sqlite_ro_uri(os.path.join(self.tmp, "a?b#c.sqlite"))
		self.assertTrue(uri.startswith("file:"))
		self.assertTrue(uri.endswith("?mode=ro"))
		self.assertNotIn("a?b", uri)
		self.assertNotIn("#", uri)


class StartTimes(unittest.TestCase):
	"""Process start-time comparison, ps environment and repository-relative paths."""

	def test_same_start_across_timezones_and_locales(self):
		"""Start times written in local time, UTC or another locale compare equal for the same moment and differ otherwise."""
		epoch = 1765700000
		utc = time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(epoch))
		local = time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(epoch))
		self.assertTrue(M.same_start(utc, utc))
		self.assertTrue(M.same_start(local, utc))	# lock written before 10.8.1 (local time) vs ps now (UTC)
		self.assertFalse(M.same_start(utc, time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(epoch + 60))))
		lt = time.localtime(epoch)
		german = "Mo %d Dez %02d:%02d:%02d %d" % (lt.tm_mday, lt.tm_hour, lt.tm_min, lt.tm_sec, lt.tm_year)
		self.assertTrue(M.same_start(german, utc))
		self.assertFalse(M.same_start("first", "second"))
		self.assertTrue(M.same_start(None, utc))
		self.assertFalse(M.same_start(utc, None))

	def test_ps_env_is_utc_c_locale(self):
		"""`ps` runs with UTC time and the C locale for dates, while the character type setting is kept."""
		with mock.patch.dict(os.environ, {"LC_ALL": "de_DE.UTF-8", "TZ": "Europe/Warsaw"}):
			env = M._ps_env()
		self.assertEqual(env["TZ"], "UTC0")
		self.assertEqual(env["LC_TIME"], "C")
		self.assertNotIn("LC_ALL", env)
		self.assertEqual(env["LC_CTYPE"], "de_DE.UTF-8")

	def test_rel_repo_path_other_drive(self):
		"""A path on another drive than the repository is returned as an absolute path instead of raising."""
		with mock.patch.object(M.os.path, "relpath", side_effect=ValueError("path is on mount 'C:', start on mount 'D:'")):
			self.assertEqual(M.rel_repo_path("/x/y"), os.path.abspath("/x/y"))

	def test_lock_files_without_session_pid_refuses(self):
		"""File claims are refused with a hint about SESSION_MASTER_PID when no session process is found."""
		with mock.patch.object(M, "session_pid", return_value=None):
			with self.assertRaisesRegex(SystemExit, "SESSION_MASTER_PID"):
				M._lock_files_locked("job", ["a.txt"])


class QuotaAndHooks(unittest.TestCase):
	"""Quota probe output parsing, the prompt-hook time box and safe JSON for the dashboard script."""

	@classmethod
	def setUpClass(cls):
		"""Load the provider_quota module once for all tests of the class."""
		cls.pq = load("kit1081_pq", os.path.join(KIT, "provider_quota.py"))

	def test_probe_command_parsing(self):
		"""A probe command's output yields remaining percent from text or JSON, and None when it has no usable number."""
		run = lambda text: self.pq._run_probe_command([sys.executable, "-c", "print(%r)" % text])
		self.assertEqual(run("5h window: 72% left")["remaining_pct"], 72.0)
		self.assertEqual(run("41")["remaining_pct"], 41.0)
		self.assertIsNone(run('{"used_pct": 90}'))
		self.assertEqual(run('{"remaining_pct": 12}')["remaining_pct"], 12.0)
		self.assertIsNone(run("no number here"))

	def test_prompt_hook_time_box(self):
		"""A slow or failing hook step returns None after at most its time limit, a fast one returns its result."""
		hook = load("kit1081_mch", os.path.join(KIT, "main-context-hook.py"))
		t = time.time()
		self.assertIsNone(hook._time_boxed(lambda: time.sleep(3) or "late", 0.2))
		self.assertLess(time.time() - t, 2)
		self.assertEqual(hook._time_boxed(lambda: "fast", 2), "fast")
		self.assertIsNone(hook._time_boxed(lambda: 1 / 0, 2))

	def test_script_json_escapes_markup(self):
		"""JSON embedded in the dashboard script contains no `<` or line separators and still decodes to the original data."""
		render = load("kit1081_render", os.path.join(KIT, "dashboard_render.py"))
		out = render._safe_json_for_script({"t": "</script><!--  "})
		self.assertNotIn("<", out)
		self.assertNotIn(" ", out)
		self.assertEqual(json.loads(out)["t"], "</script><!--  ")


class ExamplePlugins(unittest.TestCase):
	"""Command filtering of the example cloud and disk guard plugins."""

	def _register(self, name, cfg=None, project_dir=None):
		"""Load the example plugin `name`, register it on a stub API and return the module with its check hook."""
		mod = load("kit1081_" + name, os.path.join(ROOT, "examples", "plugins", name + ".py"))
		hooks = []
		api = types.SimpleNamespace(config=lambda *a: cfg or {}, hook_check=hooks.append, brief_pitfalls=lambda f: None,
		                            on_claim=lambda f: None, on_status=lambda f: None, command=lambda *a, **k: None,
		                            project_dir=project_dir or tempfile.gettempdir(), state_dir=tempfile.gettempdir())
		mod.register(api)
		return mod, hooks[0]

	def test_cloud_guard_wrappers_and_marker_scope(self):
		"""Cloud commands are blocked behind wrappers and substitutions, and the approval marker covers only the command it prefixes."""
		_, check = self._register("cloud_guard")
		deny = lambda cmd: (check("Bash", {"command": cmd}, {}) or (None,))[0] == "deny"
		for cmd in ("aws s3 ls", "command aws s3 ls", "nice -n 5 terraform apply", "echo $(gcloud auth list)", "\\aws s3 ls",
		            "bash -c 'aws s3 rm x'", "SMK_CLOUD_APPROVED=1 aws s3 ls && aws s3 rm s3://b/k"):
			self.assertTrue(deny(cmd), cmd)
		for cmd in ("SMK_CLOUD_APPROVED=1 aws s3 ls", "git commit -m 'aws s3 notes'", "ls aws-notes"):
			self.assertFalse(deny(cmd), cmd)

	def test_disk_guard_cleanup_must_be_the_whole_command(self):
		"""A command counts as cleanup only when it is entirely a cleanup command, not part of a chain or substitution."""
		mod = load("kit1081_dsg", os.path.join(ROOT, "examples", "plugins", "disk_space_guard.py"))
		self.assertTrue(mod._is_cleanup_command("du -sh ."))
		self.assertTrue(mod._is_cleanup_command("docker builder prune -af"))
		self.assertFalse(mod._is_cleanup_command("make build && du -sh ."))
		self.assertFalse(mod._is_cleanup_command("df; rm -rf src"))
		self.assertFalse(mod._is_cleanup_command("du -sh $(touch x)"))


if __name__ == "__main__":
	unittest.main()
