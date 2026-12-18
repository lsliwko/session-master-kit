#!/usr/bin/env python3
"""T80 tests (kit 10.8.x log-analysis improvements): compact unknown command, t-show/q-show, inbox own/dashboard collapse, brief --repo and
brief-check, post --from default, stalled-agent watchdog, 6-line-report closing, close-status --auto, context-cap nag by provider,
review sessions in stats, installer --drift, nudge TTL, slim handover-start. Usage: python3 test-kit-cli-help-inbox-and-agent-watchdog.py [KIT_PROJECT_ROOT]"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from contextlib import redirect_stdout
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

warnings.simplefilter("ignore")
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")


def _mod(name):
	"""Import the kit module NAME from its file and return it."""
	path = os.path.join(KIT, name + ".py")
	if not os.path.isfile(path):
		path = os.path.join(KIT, name, "__init__.py")	# a package such as providers/
	return tkit.load_path("t80_" + name.replace("-", "_"), path)


class Fx(unittest.TestCase):
	"""A temp project with a copy of the kit; the test process is the 'session' (CLAUDE_SESSION_PID)."""

	def setUp(self):
		"""Create a scratch project folder."""
		self.T = tempfile.mkdtemp(prefix="kit1080-")
		self.addCleanup(shutil.rmtree, self.T, True)
		self.P = os.path.join(self.T, "proj")
		os.makedirs(os.path.join(self.P, "docs", "agent-status"))
		tkit.copy_kit(os.path.join(self.P, "session-master-kit"), KIT, skip=(".git", "__pycache__", ".DS_Store", "briefs", "plugins", ".state", "session-master-config.json", ))
		self.state = os.path.join(self.T, "state")
		self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.P, SESSION_MASTER_PROJECT_DIR=self.P, CLAUDE_MASTER_DIR=self.state, CLAUDE_RAG_DIR=self.state,
		                CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")
		for k in ("MASTER_NO_PLUGINS", "SESSION_MASTER_PROVIDER", "MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "MASTER_PROJECT_ONLY"):
			self.env.pop(k, None)
		self.M = os.path.join(self.P, "session-master-kit", "master.py")

	def plugins(self, *names):
		"""Copy the example plugins NAMES into the fixture's plugin folder."""
		d = os.path.join(self.P, "session-master-kit", "plugins")
		os.makedirs(d, exist_ok=True)
		for n in names:
			shutil.copy(os.path.join(ROOT, "examples", "plugins", n), d)

	def run_k(self, *args, stdin=None, env=None):
		"""Run master.py ARGS in the fixture (extra ENV); return (exit code, stdout + stderr)."""
		r = subprocess.run([sys.executable, "-I", self.M, *args], input=stdin, capture_output=True, text=True, cwd=self.P,
		                   env=dict(self.env, **(env or {})), timeout=60)
		return r.returncode, r.stdout + r.stderr


class TestCommands(Fx):
	"""Tests for the command line (usage, suggestions, task commands)."""
	def test_unknown_command_is_compact_and_suggests(self):
		"""Check: unknown command is compact and suggests."""
		rc, out = self.run_k("t-shw", "1")
		self.assertNotEqual(rc, 0)
		self.assertLess(len(out), 300, out)
		self.assertIn("t-show", out)
		self.assertIn("--help", out)
		rc, out = self.run_k("--help")
		self.assertEqual(rc, 0)
		self.assertGreater(len(out), 5000)

	def test_help_topic_still_works(self):
		"""Check: help topic still works."""
		rc, out = self.run_k("help", "t-show")
		self.assertEqual(rc, 0)
		self.assertIn("t-show", out)

	def test_task_loop_plugin_hint(self):
		"""Explain the missing command and defer to the plugin when it is present."""
		rc, out = self.run_k("help", "task-loop")
		self.assertEqual(rc, 0, out)
		self.assertIn("task_progress.py", out)
		rc, out = self.run_k("task-loop", "status")
		self.assertNotEqual(rc, 0)
		self.assertIn("task_progress.py", out)
		self.plugins("task_progress.py")
		rc, out = self.run_k("help", "task-loop")
		self.assertEqual(rc, 0, out)
		self.assertIn("status", out)
		self.assertNotIn("requires", out)

	def test_known_command_wrong_args_is_compact(self):
		"""Check: known command wrong args is compact."""
		rc, out = self.run_k("q-answer")
		self.assertLess(len(out), 400, out)

	def test_plugin_command_dispatches_before_unknown(self):
		"""Check: plugin command dispatches before unknown."""
		d = os.path.join(self.P, "session-master-kit", "plugins")
		os.makedirs(d)
		open(os.path.join(d, "zz.py"), "w").write('def register(api):\n\tapi.command("zzplug", lambda a: print("PLUG-OK") or 0, help="x")\n')
		rc, out = self.run_k("zzplug")
		self.assertIn("PLUG-OK", out)
		rc, out = self.run_k("zzplugg")
		self.assertIn("zzplug", out)
		self.assertLess(len(out), 300)

	def test_t_show_and_q_show(self):
		"""Check: t show and q show."""
		self.assertEqual(self.run_k("claim", "tester")[0], 0)
		self.run_k("t-add", "--title", "first title", "do the thing")
		rc, out = self.run_k("t-show", "1")
		self.assertEqual(rc, 0)
		self.assertIn("### T1 | first title", out)
		self.assertIn("do the thing", out)
		self.run_k("t-done", "1", "finished ok")
		rc, out = self.run_k("t-show", "T1")
		self.assertIn("finished ok", out)
		self.assertNotEqual(self.run_k("t-show", "99")[0], 0)
		self.run_k("q-add", "--title", "qtitle", "which colour?")
		rc, out = self.run_k("q-show", "1")
		self.assertIn("which colour?", out)


class TestInboxPost(Fx):
	"""Tests for the master inbox and `post`."""
	def inbox_write(self, entries):
		"""Append ENTRIES to the master inbox file."""
		os.makedirs(self.state, exist_ok=True)
		with open(os.path.join(self.state, "master-inbox.jsonl"), "a") as f:
			for e in entries:
				f.write(json.dumps(dict({"ts": "2026-12-14 10:00:00", "pid": 99999999}, **e)) + "\n")

	def test_post_defaults_from_to_master_and_requires_it_otherwise(self):
		"""Check: post defaults from to master and requires it otherwise."""
		rc, out = self.run_k("post", "no master yet")
		self.assertNotEqual(rc, 0)
		self.assertIn("--from", out)
		self.run_k("claim", "tester")
		rc, out = self.run_k("post", "hello")
		self.assertEqual(rc, 0, out)
		self.assertIn("posted #1", out)
		rows = [json.loads(l) for l in open(os.path.join(self.state, "master-inbox.jsonl"))]
		self.assertEqual(rows[0]["from"], "tester")
		rc, out = self.run_k("post", "--from", "other", "explicit")
		self.assertIn("posted #2", out)
		rc, out = self.run_k("post", "--to", "someone", "targeted")
		self.assertIn("posted #3", out)

	def test_own_posts_are_not_unread_and_dashboard_noise_collapses(self):
		"""Check: own posts are not unread and dashboard noise collapses."""
		self.run_k("claim", "tester")
		self.run_k("post", "my own note")
		self.inbox_write([{"from": "dashboard", "text": "New task T%d submitted" % i} for i in range(1, 8)]
		                 + [{"from": "dashboard", "text": "Task T%d prioritized" % i} for i in range(1, 6)]
		                 + [{"from": "agentx", "text": "real news"}])
		rc, out = self.run_k("inbox")
		self.assertNotIn("my own note", out)
		self.assertIn("1 own post(s) skipped", out)
		self.assertIn("x7", out)
		self.assertIn("x5", out)
		self.assertIn("real news", out)
		self.assertLess(len(out.splitlines()), 8, out)
		rc, full = self.run_k("inbox", "--full")
		self.assertIn("my own note", full)
		self.assertEqual(full.count("New task T"), 7)


class TestBrief(Fx):
	"""Tests for the brief generator and `brief-check`."""
	def test_brief_repo_and_brief_check(self):
		"""Check: brief repo and brief check."""
		other = os.path.join(self.T, "other-repo")
		os.makedirs(other)
		rc, out = self.run_k("brief", "jobr", "--repo", other, "--no-register")
		self.assertEqual(rc, 0, out)
		text = open(os.path.join(self.P, "session-master-kit", "briefs", "jobr.md")).read()
		self.assertIn("other-repo repo " + other, text)
		self.assertIn(os.path.join(self.P, "docs/hard-rules.md"), text)
		self.assertNotIn("<Project>", text)
		self.assertNotEqual(self.run_k("brief-check", "jobr")[0], 0)
		self.assertNotEqual(self.run_k("brief", "jobx", "--repo", os.path.join(self.T, "nope"), "--no-register")[0], 0)

	def test_brief_check_flags_only_template_placeholders(self):
		"""Check: brief check flags only template placeholders."""
		self.run_k("brief", "jobc", "--no-register")
		bp = os.path.join(self.P, "session-master-kit", "briefs", "jobc.md")
		text = open(bp).read()
		import re
		tpl = open(os.path.join(KIT, "templates", "brief-template.md")).read()
		for tok in set(re.findall(r"<[^<>\n]{2,60}>", text)):
			text = text.replace(tok, "filled")
		text += "\nCo-Authored-By: Claude <noreply@anthropic.com>\n"
		open(bp, "w").write(text)
		rc, out = self.run_k("brief-check", "jobc")
		self.assertEqual(rc, 0, out)
		open(bp, "a").write("\n<exact quote>\n")
		self.assertEqual(self.run_k("brief-check", "jobc")[0], 1)


class TestWatchdogAndClose(Fx):
	"""Tests for the agent watchdog and the close-status hints."""
	def status_file(self, job, lines):
		"""Write the status file of JOB with LINES and return its path."""
		p = os.path.join(self.P, "docs", "agent-status", job + ".md")
		open(p, "w").write("\n".join(lines) + "\n")
		return p

	def test_watchdog_surfaces_stalled_agent_once(self):
		"""Check: watchdog surfaces stalled agent once."""
		self.run_k("claim", "tester")
		self.run_k("agent-add", "--from", "tester", "slowjob", "does stuff", "--status", "docs/agent-status/slowjob.md")
		procs = os.path.join(self.state, "procs.json")
		cands = [os.path.join(self.state, f) for f in os.listdir(self.state) if "proc" in f and f.endswith(".json")]
		self.assertTrue(cands, os.listdir(self.state))
		p = cands[0]
		data = json.load(open(p))
		old = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 1500))
		for e in (data if isinstance(data, list) else data.get("procs", [])):
			e["added"] = old
		json.dump(data, open(p, "w"))
		payload = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "hi"})
		rc, out = self.run_k("prompt-hook", stdin=payload)
		self.assertIn("WATCHDOG", out)
		self.assertIn("slowjob", out)
		rc, out = self.run_k("prompt-hook", stdin=payload)
		self.assertNotIn("WATCHDOG", out)
		# a status file appearing fresh clears the condition
		self.status_file("slowjob", ["- started"])
		rc, out = self.run_k("prompt-hook", stdin=payload)
		self.assertNotIn("WATCHDOG", out)

	def test_report_tail_counts_as_finished_and_auto_close(self):
		"""Check: report tail counts as finished and auto close."""
		self.run_k("claim", "tester")
		report = ["- 2026-12-12 10:00 work", "DONE: x", "CHECKS: y", "JUDGEMENT CALLS: none", "RULES: read", "QUESTIONS: none", "COST: none"]
		p1 = self.status_file("agent-report", report)
		p2 = self.status_file("agent-partial", ["- work", "DONE: x"])
		p3 = self.status_file("agent-fresh", ["- working on it"])
		old = time.time() - 3 * 86400
		for p in (p1, p2, p3):
			os.utime(p, (old, old))
		rc, out = self.run_k("close-status", "--list")
		self.assertNotIn("agent-report", out)
		self.assertIn("agent-partial", out)
		rc, out = self.run_k("close-status", "--auto")
		self.assertIn("closed 1", out)
		self.assertTrue(open(p2).read().rstrip().endswith("STATUS: DONE"))
		self.assertFalse(open(p3).read().rstrip().endswith("STATUS: DONE"))
		self.assertFalse(open(p1).read().rstrip().endswith("STATUS: DONE"))

	def test_close_nag_only_once(self):
		"""Check: close nag only once."""
		p = self.status_file("naggy", ["- work", "DONE: x"])
		old = time.time() - 3 * 86400
		os.utime(p, (old, old))
		rc, out1 = self.run_k("claim", "tester")
		self.assertIn("NO STATUS LINE", out1)
		rc, out2 = self.run_k("claim", "tester")
		self.assertNotIn("NO STATUS LINE", out2)


class TestContextCap(Fx):
	"""Tests for the context-cap notice."""
	def test_nag_only_for_claude(self):
		"""Check: nag only for claude."""
		rc, out = self.run_k("claim", "a", env={"SESSION_MASTER_PROVIDER": "gpt"})
		self.assertNotIn("CONTEXT CAP", out)
		rc, out = self.run_k("claim", "a", env={"SESSION_MASTER_PROVIDER": "claude"})
		self.assertIn("CONTEXT CAP", out)


class TestHandover(Fx):
	"""Tests for the slim handover start."""
	def test_handover_start_slim(self):
		"""Check: handover start slim."""
		self.plugins("fast_handover.py")
		for i in range(40):
			open(os.path.join(self.P, "f%02d.txt" % i), "w").write("x")
		self.run_k("claim", "older")
		self.run_k("post", "--from", "dash", "something to read")
		rc, out = self.run_k("handover-start", "tester")
		self.assertIn("files changed (top 5 below", out)
		git = out.split("--- CHANGED FILES (24 h) ---")[1]
		self.assertLessEqual(len([l for l in git.strip().splitlines() if not l.startswith("LEDGER:")]), 7, git)
		self.assertLess(out.count("something to read"), 2)
		self.assertNotIn("INBOX:", out)


class TestStats(unittest.TestCase):
	"""Tests for the session statistics."""
	def test_review_rows_are_not_sessions(self):
		"""Check: review rows are not sessions."""
		ss = _mod("session-stats")
		tmp = tempfile.mkdtemp(prefix="kit1080s-")
		self.addCleanup(shutil.rmtree, tmp, True)
		ss.LEDGER = os.path.join(tmp, "s.jsonl")
		base = {"tools": {}, "biggest": [], "total_in": 10, "output": 1, "requests": 1, "start": "2026-12-14T10:00"}
		rows = [dict(base, kind="session", model="gpt-5", file="a"), dict(base, kind="session", model="codex-auto-review", file="b"),
		        dict(base, kind="review", model="codex-auto-review", file="c")]
		open(ss.LEDGER, "w").write("".join(json.dumps(r) + "\n" for r in rows))
		buf = io.StringIO()
		with redirect_stdout(buf):
			ss.summary(0)
		out = buf.getvalue()
		self.assertIn("sessions 1 ", out)
		self.assertIn("approval reviews 2", out)


class TestDriftAndNudge(Fx):
	"""Tests for the installed-copy drift listing and the update nudge."""
	def test_drift_lists_changed_files(self):
		"""Check: drift lists changed files."""
		inst = _mod("installer")
		M = _mod("master")
		inst.bind(M)
		other = os.path.join(self.T, "installed")
		tkit.copy_kit(os.path.join(other, "session-master-kit"), KIT, skip=("__pycache__", "briefs", "plugins", ".state", ))
		kit2 = os.path.join(other, "session-master-kit")
		buf = io.StringIO()
		with redirect_stdout(buf):
			self.assertEqual(inst.drift_report(other), 0)
		open(os.path.join(kit2, "todo-open.py"), "a").write("\n# drift\n")
		os.remove(os.path.join(kit2, "quotes-check.py"))
		buf = io.StringIO()
		with redirect_stdout(buf):
			rc = inst.drift_report(other)
		out = buf.getvalue()
		self.assertEqual(rc, 1)
		self.assertIn("differs: todo-open.py", out)
		self.assertIn("only here: quotes-check.py", out)
		self.assertEqual(out.count("differs:"), 1)
		rc, cli = self.run_k("version")
		r = subprocess.run([sys.executable, "-I", tkit.kit_path("installer", folder=KIT), "--drift", other], capture_output=True, text=True)
		self.assertEqual(r.returncode, 1)
		self.assertIn("todo-open.py", r.stdout)

	def test_nudge_ttl_and_legacy_entries(self):
		"""Check: nudge ttl and legacy entries."""
		P = _mod("providers")
		d = tempfile.mkdtemp(prefix="kit1080n-")
		self.addCleanup(shutil.rmtree, d, True)
		now = time.time()
		P.queue_antigravity_nudge(d, "s1", "old one", now=now - 3 * 3600)
		P.queue_antigravity_nudge(d, "s1", "fresh one", now=now)
		self.assertEqual(P.pop_antigravity_nudges(d, "s1", now=now), ["fresh one"])
		self.assertEqual(P.pop_antigravity_nudges(d, "s1", now=now), [])
		P.queue_antigravity_nudge(d, "s2", "stale", now=now - 3 * 3600)
		self.assertEqual(P.pop_antigravity_nudges(d, "s2", now=now), [])
		json.dump({"s3": ["legacy string"]}, open(os.path.join(d, "pending-nudges.json"), "w"))
		self.assertEqual(P.pop_antigravity_nudges(d, "s3"), ["legacy string"])


load_tests = tkit.load_shard


if __name__ == "__main__":
	unittest.main()
