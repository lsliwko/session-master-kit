#!/usr/bin/env python3
"""Tests for session-master-kit 10.5.0 enhancements:
- Per-provider context thresholds (main_context.by_provider, context_cap.by_provider)
- Duplicate-read guard hook (reread-guard-hook.py)
- Cross-provider mailbox (post --to, inbox --for)
- Advisory file claim leases (lock-files, unlock-files, file-locks, hook conflict block)
- Safe Antigravity shell default decision (antigravity_shell_default: "ask")
- Automatic sizing from the write-hook log (t-done --auto-size)
- Shared fixtures for the dashboard, report and concurrent writes in live-dashboard-actions-providers-and-reports
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import faulthandler
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

faulthandler.dump_traceback_later(int(os.environ.get("KIT_TEST_TRACEBACK_AFTER", "900")), exit=False)	# a hung test prints every thread's stack

REPO_ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT_SRC = os.path.join(REPO_ROOT, "session-master-kit")
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]


def v2_call(port, method, path, body=None, timeout=150):
	"""Send one request to /api/v2 + PATH of the dashboard on PORT; return (status, parsed JSON)."""
	import urllib.error
	import urllib.request
	if os.name == "nt":
		timeout = max(timeout, 20)	# a write starts several processes, which is slow on Windows
	req = urllib.request.Request("http://127.0.0.1:%d/api/v2%s" % (port, path), method=method,
	                             data=None if body is None else json.dumps(body).encode("utf-8"),
	                             headers={"Content-Type": "application/json"} if body is not None else {})
	try:
		with urllib.request.urlopen(req, timeout=timeout) as resp:
			return resp.status, json.loads(resp.read().decode("utf-8"))
	except urllib.error.HTTPError as err:
		return err.code, json.loads(err.read().decode("utf-8"))


def v2_action(port, action, body):
	"""Send the dashboard write ACTION (general-settings, t-add, t-start) with BODY to its /api/v2 resource; return (status, body) where a
	success body is the action's data plus `ok` (general-settings: {"ok", "general_settings"}) and an error status is returned, not raised."""
	timeout = 20 if os.name == "nt" else 5
	if action == "general-settings":
		status, res = v2_call(port, "PATCH", "/settings", body, timeout=timeout)
		return status, {"ok": status == 200, "general_settings": res.get("data")}
	if action == "t-add":
		status, res = v2_call(port, "POST", "/tasks", body, timeout=timeout)
	else:
		status, res = v2_call(port, "POST", "/tasks/%s/start" % body["id"], {}, timeout=timeout)
	return status, dict(res.get("data") or {}, ok=res.get("ok"))


def v2_data(port, path, timeout=150):
	"""The `data` of GET /api/v2 + PATH (200 expected)."""
	status, body = v2_call(port, "GET", path, timeout=timeout)
	assert status == 200, (path, status, body)
	return body["data"]


def fake_provider(directory, name, source):
	"""Install a CLI discoverable by shutil.which and executable by subprocess on each runner."""
	base = os.path.join(directory, name)
	if os.name == "nt":
		with open(base + ".py", "w", encoding="utf-8") as script:
			script.write(source)
		with open(base + ".cmd", "w", encoding="utf-8") as launcher:
			launcher.write(f'@"{sys.executable}" -I "%~dp0{name}.py" %*\n')
		return base + ".cmd"
	with open(base, "w", encoding="utf-8") as script:
		script.write("#!" + sys.executable + "\n" + source)
	os.chmod(base, 0o755)
	return base


def stop_dashboard(srv):
	"""Drain both pipes and reap the child even when a test fails."""
	srv.terminate()
	try:
		srv.communicate(timeout=25)
	except subprocess.TimeoutExpired:
		srv.kill()
		srv.communicate()


class TestV1050Enhancements(unittest.TestCase):
	"""End-to-end tests of the installed kit: commands, hooks, provider quota and the dashboard in an isolated project."""

	@classmethod
	def setUpClass(cls):
		"""Install once, then give each method an untouched copy of that installation."""
		cls.template = tempfile.mkdtemp(prefix="smk1050_base_")
		cls.addClassCleanup(shutil.rmtree, cls.template, ignore_errors=True)
		project = os.path.join(cls.template, "proj")
		os.makedirs(project)
		subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT_SRC), "install", project],
		               capture_output=True, check=True, timeout=600, env=dict(os.environ, SESSION_MASTER_STATE_ROOT=os.path.join(cls.template, "state-root")))	# as the other install runs: about 19 s in a loaded test pack
		os.remove(os.path.join(project, "session-master-kit", "session-master-config.json"))	# the tests are about a project without the list places of a new one

	def setUp(self):
		"""Copy the installation into a fresh project with private state."""
		self.tmp = tempfile.mkdtemp(prefix="smk1050_")
		atexit.register(shutil.rmtree, self.tmp, ignore_errors=True)
		self.proj = os.path.join(self.tmp, "proj")
		self.state = os.path.join(self.tmp, "state")
		shutil.copytree(os.path.join(self.template, "proj"), self.proj)
		self.kit = os.path.join(self.proj, "session-master-kit")
		self.env = os.environ.copy()
		for k in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "CLAUDE_PROJECT_DIR", "SESSION_MASTER_PROJECT_DIR", "CLAUDE_TRANSCRIPTS_DIR"):
			self.env.pop(k, None)
		for k in list(self.env):	# F9: an ambient provider session id (e.g. CLAUDE_CODE_SESSION_ID) must not become the test lock's owner id
			if k.endswith("_SESSION_ID") or k in ("CLINE_TASK_ID", "ROO_TASK_ID", "ANTIGRAVITY_CONVERSATION_ID"):
				self.env.pop(k, None)
		self.env["SESSION_MASTER_DIR"] = self.state
		self.env["CLAUDE_MASTER_DIR"] = self.state
		# The session must outlive each CLI invocation, including in-process commands.
		self.env["SESSION_MASTER_PID"] = str(os.getppid() if __name__ == "__main__" else os.getpid())
		self.env["CLAUDE_SESSION_PID"] = self.env["SESSION_MASTER_PID"]
		self.env["MASTER_NO_STATS"] = "1"
		self.env["MASTER_NO_CAFFEINE"] = "1"
		self.env["GEMINI_HOME"] = os.path.join(self.tmp, "iso-gemini-home")
		self.env["CLAUDE_CONFIG_DIR"] = os.path.join(self.tmp, "iso-claude-home")
		self.env["CODEX_HOME"] = os.path.join(self.tmp, "iso-codex-home")
		self.env["AGY_BIN"] = "none"
		self.env["MASTER_DASHBOARD_TIMEOUT"] = "25"	# a one-shot dashboard run ends before the 30 s subprocess timeout below

	def tearDown(self):
		"""Remove the temp fixture."""
		shutil.rmtree(self.tmp, ignore_errors=True)

	def run_kit(self, script, *args, inp=None, env_extra=None):
		"""Run the kit SCRIPT with ARGS (stdin INP, extra environment ENV_EXTRA) and return the completed process."""
		env = dict(self.env, DISK_GUARD_MIN_FREE_GB="0")	# independent of the free disk space of the host
		if env_extra:
			env.update(env_extra)
		run = fixture_cli.run if __name__ == "__main__" else subprocess.run
		return run([sys.executable, "-I", os.path.join(self.kit, script), *args],
		                      input=inp, encoding="utf-8", capture_output=True, cwd=self.proj, env=env, timeout=150)

	def set_master_provider(self, provider):
		"""Fix the isolated master identity so provider-policy tests are independent of the host running the suite."""
		path = os.path.join(self.state, "master.json")
		with open(path, encoding="utf-8") as f:
			lock = json.load(f)
		lock["provider"] = provider
		with open(path, "w", encoding="utf-8") as f:
			json.dump(lock, f, indent=1)

	def test_reread_guard_hook(self):
		"""Check: reread guard hook."""
		target = os.path.join(self.proj, "App.java")
		with open(target, "w", encoding="utf-8") as f:
			f.write("class App {}\n")
		payload = json.dumps({"tool_name": "Read", "session_id": "s1", "tool_input": {"file_path": target}})
		r1 = self.run_kit("reread-guard-hook.py", inp=payload)
		r2 = self.run_kit("reread-guard-hook.py", inp=payload)
		r3 = self.run_kit("reread-guard-hook.py", inp=payload)
		self.assertEqual(r1.stdout.strip(), "")
		self.assertEqual(r2.stdout.strip(), "")
		out3 = json.loads(r3.stdout)
		self.assertIn("REREAD GUARD", out3["hookSpecificOutput"]["additionalContext"])
		self.assertIn("code-search.py", out3["hookSpecificOutput"]["additionalContext"])

	def test_per_provider_main_context_thresholds(self):
		"""Main-context thresholds can be set per provider in the configuration."""
		with open(os.path.join(self.kit, "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump({
				"main_context": {
					"hard": 200000,
					"by_provider": {"gemini": {"hard": 500000}},
				}
			}, f)
		tp = os.path.join(self.tmp, "agy.jsonl")
		with open(tp, "w", encoding="utf-8") as f:
			f.write(json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high",
			                    "input_tokens": 250000, "cache_read_tokens": 0, "output_tokens": 100}) + "\n")
		# 250k would reach the default hard limit 200k, but the gemini hard limit 500k keeps it ok (exit 0); no soft limit any more
		r = self.run_kit("main-context-hook.py", "--check", tp)
		self.assertEqual(r.returncode, 0, r.stdout)
		self.assertIn("hard 500k", r.stdout)
		self.assertNotIn("soft", r.stdout)

	def test_cross_provider_mailbox(self):
		"""Check: cross provider mailbox."""
		r1 = self.run_kit("master.py", "post", "--from", "gemini-1", "--to", "claude-worker", "please run mvn test")
		self.assertEqual(r1.returncode, 0, r1.stderr)
		self.assertIn("to claude-worker", r1.stdout)
		r2 = self.run_kit("master.py", "post", "--from", "gpt-1", "general report")
		self.assertEqual(r2.returncode, 0, r2.stderr)

		all_in = self.run_kit("master.py", "inbox")
		self.assertIn("[to claude-worker]", all_in.stdout)
		self.assertIn("general report", all_in.stdout)

		targeted = self.run_kit("master.py", "inbox", "--for", "claude-worker")
		self.assertIn("please run mvn test", targeted.stdout)
		self.assertNotIn("general report", targeted.stdout)

	def test_advisory_file_locks_and_shell_default(self):
		"""File locks are advisory, and the shell default follows the antigravity_shell_default setting."""
		with open(os.path.join(self.kit, "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump({"antigravity_shell_default": "ask"}, f)
		# Lock src/A.java under worker-a's conversationId (works even when two Antigravity sessions share the same agy hub PID)
		r_lock = self.run_kit("master.py", "lock-files", "worker-a", "--session", "conv-worker-a", "src/A.java")
		self.assertEqual(r_lock.returncode, 0, r_lock.stderr)
		r_list = self.run_kit("master.py", "file-locks")
		self.assertIn("src/A.java", r_list.stdout)

		# Different conversation editing src/A.java via Antigravity hook must be denied
		hook_in = json.dumps({"conversationId": "conv-worker-b", "toolCall": {"name": "edit_file", "args": {"Path": os.path.join(self.proj, "src/A.java")}}})
		r_hook = self.run_kit("master.py", "hook", inp=hook_in)
		self.assertEqual(r_hook.returncode, 0)
		out = json.loads(r_hook.stdout)
		self.assertEqual(out["decision"], "deny")
		self.assertIn("file lock", out["reason"])

		# Same conversation holding the lock is allowed
		hook_same = json.dumps({"conversationId": "conv-worker-a", "toolCall": {"name": "edit_file", "args": {"Path": os.path.join(self.proj, "src/A.java")}}})
		self.assertEqual(json.loads(self.run_kit("master.py", "hook", inp=hook_same).stdout)["decision"], "allow")

		# Unlocking allows edit from conv-worker-b again
		self.run_kit("master.py", "unlock-files", "worker-a")
		r_ok = self.run_kit("master.py", "hook", inp=hook_in)
		self.assertEqual(json.loads(r_ok.stdout)["decision"], "allow")

		# Antigravity run_command uses configured "ask" default instead of auto-allowing
		sh_in = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "echo hi"}}})
		r_sh = self.run_kit("master.py", "hook", inp=sh_in)
		self.assertEqual(r_sh.returncode, 0)
		self.assertEqual(json.loads(r_sh.stdout)["decision"], "ask")

	def test_idle_pause_and_explicit_zero(self):
		"""Check: idle pause and explicit zero."""
		plugin = tkit.load_path("progress", os.path.join(REPO_ROOT, "examples", "plugins", "task_progress.py"))
		update = ledger_fixture.Progress(self, self.tmp, plugin, (1,)).update
		update(1, state="in_progress", est_seconds=100, now=100)
		paused = update(1, state="idle", now=140)
		self.assertEqual((paused["progress_pct"], paused["remaining_seconds"], paused["eta_display"]), (40, 60, "paused"))
		self.assertEqual(update(1, state="in_progress", now=500)["progress_pct"], 40)
		update(1, progress_pct=0, now=505)
		self.assertEqual(update(1, now=550)["progress_pct"], 0)

	def test_t_done_auto_size(self):
		"""Check: t done auto size."""
		demo = os.path.join(self.proj, "demo.txt")
		self.assertEqual(self.run_kit("master.py", "t-add", "--title", "Demo", "change demo").returncode, 0)
		for tool_input in ({"file_path": demo, "old_string": "line2\n", "new_string": "line2-mod\nline3\n"},
		                   {"file_path": demo, "old_string": "line1\n", "new_string": ""}):
			r_hook = self.run_kit("master.py", "hook", inp=json.dumps({"tool_name": "Edit", "tool_input": tool_input}))
			self.assertEqual(r_hook.returncode, 0, r_hook.stderr)
		r_done = self.run_kit("master.py", "t-done", "1", "updated demo", "--auto-size")
		self.assertEqual(r_done.returncode, 0, r_done.stderr)
		ledger_p = os.path.join(self.proj, "docs", "ledger.jsonl")
		evs = ledger_fixture.facts(ledger_p)
		size_evs = [e for e in evs if e.get("event") == "size"]
		self.assertEqual(len(size_evs), 1)
		self.assertEqual(size_evs[0]["files"], 1)
		self.assertEqual(size_evs[0]["plus"], 2)
		self.assertEqual(size_evs[0]["minus"], 2)

	def test_antigravity_subagent_discovery_escaped_json(self):
		"""Check: antigravity subagent discovery escaped json."""
		brain = os.path.join(self.tmp, "brain")
		p_dir = os.path.join(brain, "11111111-1111-1111-1111-111111111111", ".system_generated", "logs")
		c_dir = os.path.join(brain, "22222222-2222-2222-2222-222222222222", ".system_generated", "logs")
		os.makedirs(p_dir, exist_ok=True)
		os.makedirs(c_dir, exist_ok=True)
		p_path = os.path.join(p_dir, "transcript.jsonl")
		c_path = os.path.join(c_dir, "transcript.jsonl")
		with open(p_path, "w", encoding="utf-8") as f:
			f.write(json.dumps({
				"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-11T10:00:00Z",
				"model": "gemini-4-neon-high", "input_tokens": 35000, "cache_read_tokens": 0, "output_tokens": 500,
				"content": f"Working in {self.proj}",
				"tool_calls": [
					{"name": "read_file", "args": {"Path": os.path.join(self.proj, "Big.java"), "StartLine": 1, "EndLine": 100}},
					{"name": "read_file", "args": {"Path": os.path.join(self.proj, "Big.java"), "StartLine": 101, "EndLine": 200}},
				],
			}) + "\n")
			f.write(json.dumps({
				"step_index": 2, "type": "GENERIC", "created_at": "2026-12-11T10:00:05Z",
				"content": 'Created the following subagent:\n{\n  "conversationId":  "22222222-2222-2222-2222-222222222222"\n}',
			}) + "\n")
		with open(c_path, "w", encoding="utf-8") as f:
			f.write(json.dumps({
				"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-11T10:00:06Z",
				"model": "gemini-4-neon-high", "input_tokens": 12000, "cache_read_tokens": 0, "output_tokens": 400,
				"content": f"Subagent researching {self.proj}",
			}) + "\n")
		r_bf = self.run_kit("session-stats.py", "backfill", env_extra={"ANTIGRAVITY_BRAIN_DIR": brain})
		self.assertEqual(r_bf.returncode, 0, r_bf.stderr)
		self.assertIn("1 session(s), 1 agent(s)", r_bf.stdout)
		with open(os.path.join(self.state, "session-stats.jsonl"), encoding="utf-8") as sf:
			ledger_rows = [json.loads(l) for l in sf if l.strip()]
		sess_rows = [r for r in ledger_rows if r["kind"] == "session"]
		ag_rows = [r for r in ledger_rows if r["kind"].startswith("agent:")]
		self.assertEqual(len(sess_rows), 1)
		self.assertEqual(len(ag_rows), 1)
		# Paginated reads (1-100, 101-200) must NOT count as re-reads, and 35k cold input counts as 1 spike
		self.assertEqual(sess_rows[0]["reread"], {})
		self.assertEqual(sess_rows[0]["cold_cache_spikes"], 1)
		self.assertEqual(sess_rows[0]["cold_cache_tokens"], 35000)

	def test_reread_paginated_antigravity_queue_and_idle_cold_cache(self):
		"""Check: reread paginated antigravity queue and idle cold cache."""
		target = os.path.join(self.proj, "Large.java")
		with open(target, "w", encoding="utf-8") as f:
			f.write("\n".join(f"// line {i}" for i in range(450)) + "\n")
		# Paginated reads (different StartLine/EndLine) on Antigravity must NOT trip REREAD GUARD
		for s, e in ((1, 100), (101, 200), (201, 300)):
			pl = json.dumps({"conversationId": "agy-s1", "toolCall": {"name": "read_file", "args": {"Path": target, "StartLine": s, "EndLine": e}}})
			r = self.run_kit("reread-guard-hook.py", inp=pl)
			self.assertEqual(r.returncode, 0)
		self.assertFalse(os.path.exists(os.path.join(self.state, "pending-nudges.json")))
		# Whole-file read of >400 lines on Antigravity queues LARGE FILE TIP; PreInvocation flushes it
		whole_pl = json.dumps({"conversationId": "agy-s1", "toolCall": {"name": "read_file", "args": {"Path": target}}})
		r_whole = self.run_kit("reread-guard-hook.py", inp=whole_pl)
		self.assertEqual(r_whole.returncode, 0)
		self.assertEqual(r_whole.stdout.strip(), "{}")
		# Also test idle cold-cache warning when transcript last turn is >10 min old at >=120k
		tp = os.path.join(self.tmp, "agy-idle.jsonl")
		with open(tp, "w", encoding="utf-8") as f:
			f.write(json.dumps({
				"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2020-01-01T00:00:00Z",
				"model": "gemini-4-neon-high", "input_tokens": 5000, "cache_read_tokens": 135000, "output_tokens": 100,
			}) + "\n")
		pre_in = json.dumps({"conversationId": "agy-s1", "invocationNum": 0, "transcriptPath": tp})
		r_pre = self.run_kit("main-context-hook.py", inp=pre_in)
		self.assertEqual(r_pre.returncode, 0, r_pre.stderr)
		out_pre = json.loads(r_pre.stdout)
		msg_txt = out_pre["injectSteps"][0]["systemMessage"]["systemMessage"]
		self.assertIn("COLD CACHE WARNING", msg_txt)
		self.assertIn("LARGE FILE TIP", msg_txt)

	def test_fencing_token_split_brain_protection(self):
		"""Check: fencing token split brain protection."""
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		# Claim 1 -> fence #1; Claim 2 -> fence #2; delete master.json + Claim 3 -> fence #3 (strictly monotonic)
		r1 = self.run_kit("master.py", "claim", "m1")
		self.assertEqual(r1.returncode, 0, r1.stderr)
		self.assertIn("fence #1", r1.stdout)
		r2 = self.run_kit("master.py", "claim", "m2")
		self.assertEqual(r2.returncode, 0, r2.stderr)
		self.assertIn("fence #2", r2.stdout)
		os.remove(os.path.join(self.state, "master.json"))
		r3 = self.run_kit("master.py", "claim", "m3")
		self.assertEqual(r3.returncode, 0, r3.stderr)
		self.assertIn("fence #3", r3.stdout)
		self.assertEqual(self.run_kit("master.py", "fence").stdout.strip(), "3")

		# Stale fence token #1 is blocked on ledger write (t-add), inbox ack, archive-state, and PreToolUse hook
		stale_env = {"SESSION_MASTER_FENCE_TOKEN": "1"}
		r_bad_t = self.run_kit("master.py", "t-add", "--title", "Stale", "Should fail", env_extra=stale_env)
		self.assertNotEqual(r_bad_t.returncode, 0)
		self.assertIn("stale fence #1", r_bad_t.stderr + r_bad_t.stdout)

		self.assertEqual(self.run_kit("master.py", "post", "--from", "worker", "Hello master").returncode, 0)
		r_bad_ack = self.run_kit("master.py", "ack", "1", env_extra=stale_env)
		self.assertNotEqual(r_bad_ack.returncode, 0)
		self.assertIn("stale fence #1", r_bad_ack.stderr + r_bad_ack.stdout)

		r_bad_arch = self.run_kit("master.py", "archive-state", "--older-than", "0", env_extra=stale_env)
		self.assertNotEqual(r_bad_arch.returncode, 0)
		self.assertIn("stale fence #1", r_bad_arch.stderr + r_bad_arch.stdout)

		hook_edit = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": os.path.join(self.proj, "docs", "handover.md")}})
		r_bad_hook = self.run_kit("master.py", "hook", inp=hook_edit, env_extra=stale_env)
		self.assertEqual(r_bad_hook.returncode, 2)
		self.assertIn("stale fence #1", r_bad_hook.stderr)

		# Current fence token #3 succeeds and stamps fence=3 on ledger event
		ok_env = {"SESSION_MASTER_FENCE_TOKEN": "3"}
		r_ok_t = self.run_kit("master.py", "t-add", "--title", "Valid", "With current fence", env_extra=ok_env)
		self.assertEqual(r_ok_t.returncode, 0, r_ok_t.stderr)
		with open(os.path.join(self.proj, "docs", "ledger.jsonl"), encoding="utf-8") as lf:
			evs = [json.loads(l) for l in lf if l.strip()]
		self.assertEqual(evs[-1].get("fence"), 3)

		# Shared-PID / different session_id split-brain guard in PreToolUse hook
		lock_path = os.path.join(self.state, "master.json")
		with open(lock_path, encoding="utf-8") as f:
			lk = json.load(f)
		lk["session_id"] = "sess-master-A"
		with open(lock_path, "w", encoding="utf-8") as f:
			json.dump(lk, f)
		diff_sid_payload = json.dumps({
			"session_id": "sess-other-B",
			"tool_name": "Edit",
			"tool_input": {"file_path": os.path.join(self.proj, "docs", "handover.md")},
		})
		r_sid = self.run_kit("master.py", "hook", inp=diff_sid_payload)
		self.assertEqual(r_sid.returncode, 2)
		self.assertIn("session_id mismatch", r_sid.stderr)

	def test_archive_state_routine(self):
		"""Check: archive state routine."""
		os.makedirs(os.path.join(self.proj, "docs", "agent-status"), exist_ok=True)
		os.makedirs(os.path.join(self.proj, "session-master-kit", "briefs"), exist_ok=True)
		self.assertEqual(self.run_kit("master.py", "claim", "arch-master").returncode, 0)

		# 1. Acknowledge the claim receipt and two posts. Leave the next post unread.
		self.assertIn("master-hooks", self.run_kit("master.py", "inbox").stdout)
		self.assertEqual(self.run_kit("master.py", "post", "--from", "a1", "First acked").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "post", "--from", "a2", "Second acked").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "ack", "3").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "post", "--from", "a3", "Still unread").returncode, 0)

		# 2. Seed ledger: T1 done, T2 open, Q1 answered, Q2 open
		self.assertEqual(self.run_kit("master.py", "t-add", "--title", "Done Task", "Finish me").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "t-done", "1", "All done").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "t-add", "--title", "Open Task", "Keep open").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "q-add", "--title", "Done Q", "Yes or no?").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "q-answer", "1", "Yes").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "q-handled", "1").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "q-done", "1", "Finished").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "q-add", "--title", "Open Q", "Still open?").returncode, 0)

		# 3. Seed stats: 2 old rows
		sf = os.path.join(self.state, "session-stats.jsonl")
		with open(sf, "w", encoding="utf-8") as f:
			f.write(json.dumps({"kind": "session", "provider": "gemini", "start": "2026-01-10T10:00", "requests": 5, "input": 1000, "output": 200, "cache_creation": 0, "cache_read": 4000, "total_in": 5000, "fresh": 1200}) + "\n")
			f.write(json.dumps({"kind": "session", "provider": "gemini", "start": "2026-01-11T10:00", "requests": 3, "input": 500, "output": 100, "cache_creation": 0, "cache_read": 2000, "total_in": 2500, "fresh": 600}) + "\n")

		# 4. Seed finished status + brief files
		st_file = os.path.join(self.proj, "docs", "agent-status", "job-old.md")
		br_file = os.path.join(self.proj, "session-master-kit", "briefs", "job-old.md")
		with open(st_file, "w", encoding="utf-8") as f:
			f.write("# job-old\nSTATUS: DONE\n")
		with open(br_file, "w", encoding="utf-8") as f:
			f.write("# Brief job-old\n")

		# Dry-run leaves everything intact
		ledger = os.path.join(self.proj, "docs", "ledger.jsonl")
		with open(ledger, "rb") as f:
			before = f.readlines()
		r_dry = self.run_kit("master.py", "archive-state", "--older-than", "0", "--dry-run")
		self.assertEqual(r_dry.returncode, 0, r_dry.stderr)
		self.assertIn("[DRY-RUN] inbox: archived 3, kept 2", r_dry.stdout)
		self.assertIn("[DRY-RUN] ledger: archived 2 closed item(s)", r_dry.stdout)
		self.assertTrue(os.path.isfile(st_file))
		with open(ledger, "rb") as f:
			self.assertEqual(f.readlines(), before)

		# Real archive run
		r_arch = self.run_kit("master.py", "archive-state", "--older-than", "0")
		self.assertEqual(r_arch.returncode, 0, r_arch.stderr)
		self.assertIn("inbox: archived 3, kept 2", r_arch.stdout)
		self.assertIn("ledger: archived 2 closed item(s)", r_arch.stdout)
		self.assertIn("stats: archived 2 row(s) into 1 monthly rollup(s)", r_arch.stdout)
		self.assertIn("files: archived 2 finished status/brief file(s)", r_arch.stdout)

		# Verify unread inbox post is still unread
		r_inb = self.run_kit("master.py", "inbox")
		self.assertIn("Still unread", r_inb.stdout)
		self.assertNotIn("First acked", r_inb.stdout)
		self.assertNotIn("Second acked", r_inb.stdout)

		# A single archive revision preserves all earlier rows and both open items.
		with open(ledger, "rb") as f:
			rows = f.readlines()
		self.assertEqual(rows[:-1], before)
		self.assertEqual(set(json.loads(rows[-1])["put"]), {"archive/T1", "archive/Q1"})
		self.assertIn("T2", self.run_kit("master.py", "t-list").stdout)
		self.assertIn("Q2", self.run_kit("master.py", "q-list").stdout)
		r_t3 = self.run_kit("master.py", "t-add", "--title", "After Archive", "Must get T3")
		self.assertEqual(r_t3.returncode, 0, r_t3.stderr)
		self.assertIn("T3", r_t3.stdout)
		self.assertIn("All done", self.run_kit("master.py", "t-history", "1").stdout)

		# Verify stats monthly rollup preserves exact sums
		with open(sf, encoding="utf-8") as f:
			srows = [json.loads(l) for l in f if l.strip()]
		self.assertEqual(len(srows), 1)
		self.assertEqual(srows[0]["kind"], "archive_rollup")
		self.assertEqual(srows[0]["total_in"], 7500)
		self.assertEqual(srows[0]["fresh"], 1800)

		# Verify status & brief files moved into archive
		self.assertFalse(os.path.isfile(st_file))
		self.assertFalse(os.path.isfile(br_file))


	def test_search_root_alias_and_unrelated_project(self):
		"""Check: search root alias and unrelated project."""
		alias = os.path.join(self.tmp, "alias")
		if os.name == "nt":
			alias = self.proj.swapcase()
		else:
			os.symlink(self.proj, alias)
		env = {"CLAUDE_RAG_DIR": os.path.join(self.tmp, "search")}
		for script in ("doc-search.py", "code-search.py"):
			for root, expected in ((self.proj, 0), (alias, 0), (self.tmp, 2)):
				r = self.run_kit(script, "index", "--root", root, env_extra=env)
				self.assertEqual(r.returncode, expected, r.stderr)

	def test_gemini_log_quota_and_openai_multiwindow_and_usd_estimation(self):
		"""Antigravity cli.log 429 cooldown/recovery, Codex 5h+weekly windows, and real USD/24h-vs-7d stats."""
		import datetime
		# 1. Seed session-stats.jsonl with 24h Gemini + 3d-old Gemini + 24h OpenAI/Codex (no precomputed est_usd)
		now_ts = time.time()
		dt_recent = datetime.datetime.fromtimestamp(now_ts - 1800).strftime("%Y-%m-%dT%H:%M")
		dt_3d = datetime.datetime.fromtimestamp(now_ts - 3 * 86400).strftime("%Y-%m-%dT%H:%M")
		os.makedirs(self.state, exist_ok=True)
		stats_path = os.path.join(self.state, "session-stats.jsonl")
		with open(stats_path, "w", encoding="utf-8") as sf:
			sf.write(json.dumps({
				"file": "/tmp/gem-recent.jsonl", "provider": "gemini", "kind": "session",
				"model": "gemini-4-neon-high", "start": dt_recent, "duration_s": 60,
				"input": 100000, "cache_read": 900000, "cache_creation": 0, "output": 10000, "total_in": 1000000,
			}) + "\n")
			sf.write(json.dumps({
				"file": "/tmp/gem-3d.jsonl", "provider": "gemini", "kind": "session",
				"model": "gemini-4-neon-high", "start": dt_3d, "duration_s": 60,
				"input": 200000, "cache_read": 0, "cache_creation": 0, "output": 5000, "total_in": 200000,
			}) + "\n")
			sf.write(json.dumps({
				"file": "/tmp/codex-recent.jsonl", "provider": "gpt", "kind": "session",
				"model": "gpt-6-luna", "start": dt_recent, "duration_s": 10,
				"input": 100000, "cache_read": 50000, "cache_creation": 0, "output": 5000, "total_in": 150000,
			}) + "\n")

		# 2. Fake Antigravity cli.log with active 429 RESOURCE_EXHAUSTED (resets in 20m)
		gem_home = os.path.join(self.tmp, "gemini-home")
		log_dir = os.path.join(gem_home, "antigravity", "log")
		os.makedirs(log_dir, exist_ok=True)
		err_dt = datetime.datetime.fromtimestamp(now_ts - 120)
		log_file = os.path.join(log_dir, "cli-test.log")
		with open(log_file, "w", encoding="utf-8") as lf:
			lf.write(
				f"E{err_dt.strftime('%m%d %H:%M:%S')}.123456 100 errorreport.go:282] "
				"RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 20m0s.\n"
			)

		# 3. Fake Codex rollout with BOTH primary (5h=300m) and secondary (weekly=10080m) + turn_context model
		codex_home = os.path.join(self.tmp, "codex-home-multi")
		roll_dir = os.path.join(codex_home, "sessions", "2026", "12", "11")
		os.makedirs(roll_dir, exist_ok=True)
		roll_file = os.path.join(roll_dir, "rollout-multi.jsonl")
		with open(roll_file, "w", encoding="utf-8") as rf:
			rf.write(json.dumps({"type": "turn_context", "payload": {"model": "gpt-6-luna"}}) + "\n")
			rf.write(json.dumps({
				"type": "event_msg",
				"payload": {
					"type": "token_count",
					"info": {"last_token_usage": {"input_tokens": 1000, "cached_input_tokens": 200, "output_tokens": 50}},
					"rate_limits": {
						"plan_type": "plus",
						"primary": {"used_percent": 35.0, "window_minutes": 300, "resets_at": now_ts + 7200},
						"secondary": {"used_percent": 12.0, "window_minutes": 10080, "resets_at": now_ts + 86400},
					},
				},
			}) + "\n")

		env_t = dict(self.env)
		env_t["GEMINI_HOME"] = gem_home
		env_t["CODEX_HOME"] = codex_home
		env_t["SMK_QUOTA_CACHE_ONLY"] = "1"  # Use fixture telemetry even when Codex is installed.
		r_st = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "status", "--json"],
			cwd=self.proj, env=env_t, capture_output=True, text=True, timeout=50,
		)
		self.assertEqual(r_st.returncode, 0, r_st.stderr + r_st.stdout)
		st = json.loads(r_st.stdout)

		# Gemini: active 429 cooldown detected, real USD computed, 24h < 7d
		gq = st["gemini"]
		self.assertEqual(gq["status"], "exhausted")
		self.assertEqual(gq["remaining_pct"], 0.0)
		self.assertEqual(gq["source"], "antigravity-log")
		self.assertEqual(gq["window"], "rolling")
		self.assertTrue(gq["resets_at"])
		self.assertGreater(gq["used_24h_usd"], 0.0)
		self.assertGreater(gq["used_7d_usd"], gq["used_24h_usd"])
		self.assertGreater(gq["used_7d_tokens"], gq["used_24h_tokens"])

		# OpenAI / Codex: 5h window formatted cleanly, both windows preserved, real USD > 0
		oq = st["gpt"]
		self.assertEqual(oq["source"], "codex-telemetry")
		self.assertEqual(oq["window"], "5h")
		self.assertEqual(oq["remaining_pct"], 65.0)
		self.assertEqual(oq["plan"], "plus")
		self.assertEqual(len(oq["windows"]), 2)
		self.assertGreater(oq["used_7d_usd"], 0.0)

		# 4. After a newer successful streamGenerateContent request, Gemini recovers (not falsely stuck exhausted)
		ok_dt = datetime.datetime.fromtimestamp(now_ts - 10)
		with open(log_file, "a", encoding="utf-8") as lf:
			lf.write(
				f"I{ok_dt.strftime('%m%d %H:%M:%S')}.100000 101 http_helpers.go:818] "
				"URL: https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse\n"
			)
		r_st2 = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "status", "--json"],
			cwd=self.proj, env=env_t, capture_output=True, text=True, timeout=50,
		)
		self.assertEqual(r_st2.returncode, 0, r_st2.stderr + r_st2.stdout)
		gq2 = json.loads(r_st2.stdout)["gemini"]
		self.assertNotEqual(gq2["status"], "exhausted")
		self.assertIn("Last 429 reset", gq2["recovered_note"])


if __name__ == "__main__":
	unittest.main(verbosity=2)
