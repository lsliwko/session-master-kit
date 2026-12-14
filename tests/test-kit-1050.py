#!/usr/bin/env python3
"""Tests for session-master-kit 10.5.0 enhancements:
- Per-provider context thresholds (main_context.by_provider, context_cap.by_provider)
- Duplicate-read guard hook (reread-guard-hook.py)
- Cross-provider mailbox (post --to, inbox --for)
- Advisory file claim leases (lock-files, unlock-files, file-locks, hook conflict block)
- Safe Antigravity shell default decision (antigravity_shell_default: "ask")
- Efficiency scorecard, estimated USD, and --by provider in report
- Automatic git diff sizing (t-done --auto-size)
- Live local dashboard (dashboard --json, --once, --html)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import faulthandler

faulthandler.dump_traceback_later(int(os.environ.get("KIT_TEST_TRACEBACK_AFTER", "900")), exit=False)	# a hung test prints every thread's stack

REPO_ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KIT_SRC = os.path.join(REPO_ROOT, "session-master-kit")
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]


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
		srv.communicate(timeout=5)
	except subprocess.TimeoutExpired:
		srv.kill()
		srv.communicate()


class TestV1050Enhancements(unittest.TestCase):
	"""End-to-end tests of the installed kit: commands, hooks, provider quota and the dashboard in an isolated project."""

	def setUp(self):
		"""Install the kit into a fresh temporary project and build an environment that points all kit state at the temp folder."""
		self.tmp = tempfile.mkdtemp(prefix="smk1050_")
		self.proj = os.path.join(self.tmp, "proj")
		os.makedirs(self.proj)
		self.state = os.path.join(self.tmp, "state")
		r = subprocess.run([sys.executable, "-I", os.path.join(KIT_SRC, "master.py"), "install", self.proj],
		                   capture_output=True, text=True, timeout=30)
		self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
		self.kit = os.path.join(self.proj, "session-master-kit")
		self.env = os.environ.copy()
		for k in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "CLAUDE_PROJECT_DIR", "SESSION_MASTER_PROJECT_DIR", "CLAUDE_TRANSCRIPTS_DIR"):
			self.env.pop(k, None)
		for k in list(self.env):	# F9: an ambient provider session id (e.g. CLAUDE_CODE_SESSION_ID) must not become the test lock's owner id
			if k.endswith("_SESSION_ID") or k in ("CLINE_TASK_ID", "ROO_TASK_ID", "ANTIGRAVITY_CONVERSATION_ID"):
				self.env.pop(k, None)
		self.env["SESSION_MASTER_DIR"] = self.state
		self.env["CLAUDE_MASTER_DIR"] = self.state
		self.env["SESSION_MASTER_PID"] = str(os.getpid())
		self.env["CLAUDE_SESSION_PID"] = str(os.getpid())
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
		env = dict(self.env)
		if env_extra:
			env.update(env_extra)
		return subprocess.run([sys.executable, "-I", os.path.join(self.kit, script), *args],
		                      input=inp, encoding="utf-8", capture_output=True, cwd=self.proj, env=env, timeout=30)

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
					"soft": 200000, "hard": 300000,
					"by_provider": {"gemini": {"soft": 400000, "hard": 500000}},
				}
			}, f)
		tp = os.path.join(self.tmp, "agy.jsonl")
		with open(tp, "w", encoding="utf-8") as f:
			f.write(json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high",
			                    "input_tokens": 250000, "cache_read_tokens": 0, "output_tokens": 100}) + "\n")
		# 250k would trigger default soft=200k, but gemini override soft=400k keeps it ok (exit 0)
		r = self.run_kit("main-context-hook.py", "--check", tp)
		self.assertEqual(r.returncode, 0, r.stdout)
		self.assertIn("soft 400k", r.stdout)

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

	def test_efficiency_report_usd_and_dashboard(self):
		"""Check: efficiency report usd and dashboard."""
		os.makedirs(self.state, exist_ok=True)
		os.makedirs(self.state, exist_ok=True)
		stats_path = os.path.join(self.state, "session-stats.jsonl")
		rows = [
			{"file": "s1.jsonl", "provider": "gemini", "kind": "session", "model": "gemini-4-neon-high",
			 "start": "2026-12-10T20:00", "duration_s": 600, "requests": 10, "input": 100000,
			 "cache_read": 900000, "cache_creation": 0, "output": 20000, "total_in": 1000000,
			 "fresh": 120000, "base_context": 20000, "peak_context": 180000, "last_context": 180000,
			 "tools": {"Read": {"calls": 5, "result_tokens": 4000, "cost_weight": 20000, "seconds": 1}},
			 "activities": {"reading code": {"calls": 5, "result_tokens": 4000, "cost_weight": 20000, "seconds": 1}},
			 "targets": [], "biggest": [], "reread": {"App.java": 4}},
			{"file": "s2.jsonl", "provider": "claude", "kind": "session", "model": "claude-sonnet-4",
			 "start": "2026-12-10T20:30", "duration_s": 300, "requests": 5, "input": 50000,
			 "cache_read": 200000, "cache_creation": 10000, "output": 10000, "total_in": 260000,
			 "fresh": 70000, "base_context": 15000, "peak_context": 80000, "last_context": 80000,
			 "tools": {"Edit": {"calls": 2, "result_tokens": 500, "cost_weight": 1500, "seconds": 1}},
			 "activities": {"editing": {"calls": 2, "result_tokens": 500, "cost_weight": 1500, "seconds": 1}},
			 "targets": [], "biggest": [], "reread": {}},
		]
		with open(stats_path, "w", encoding="utf-8") as f:
			for r in rows:
				f.write(json.dumps(r) + "\n")

		rep = self.run_kit("master.py", "report")
		self.assertEqual(rep.returncode, 0, rep.stderr)
		self.assertIn("efficiency: cache hit", rep.stdout)
		self.assertIn("re-reads 3", rep.stdout)
		self.assertIn("est. spend $", rep.stdout)
		self.assertIn("## providers by tokens", rep.stdout)

		rep_usd = self.run_kit("master.py", "report", "--by", "provider", "--metric", "usd")
		self.assertEqual(rep_usd.returncode, 0, rep_usd.stderr)
		self.assertIn("## providers by spend", rep_usd.stdout)
		self.assertIn("gemini", rep_usd.stdout)
		self.assertIn("claude", rep_usd.stdout)

		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		r_add = self.run_kit("master.py", "t-add", "--title", "Build API", "--category", "code", "wire endpoints")
		self.assertEqual(r_add.returncode, 0, r_add.stderr)
		r_ad = self.run_kit("master.py", "agent-done", "api-worker", "--tokens", "12000", "--model", "sonnet", "--kind", "coder", "--task", "1")
		self.assertEqual(r_ad.returncode, 0, r_ad.stderr)

		dash_json = self.run_kit("master.py", "dashboard", "--json")
		self.assertEqual(dash_json.returncode, 0, dash_json.stderr)
		snap = json.loads(dash_json.stdout)
		self.assertEqual(snap["totals"]["rereads"], 3)
		self.assertGreater(snap["totals"]["est_usd"], 0)
		self.assertIn("usage_windows", snap)
		groups = {g["group"]: g for g in snap["tokens_by_task_group"]}
		self.assertIn("code", groups)
		self.assertEqual(groups["code"]["daily_tokens"], 12000)
		self.assertEqual(groups["code"]["weekly_tokens"], 12000)
		agents = {a["agent"]: a for a in snap["tokens_by_agent"]}
		self.assertIn("coder", agents)
		self.assertEqual(agents["coder"]["daily_tokens"], 12000)

		html_file = os.path.join(self.tmp, "dash.html")
		dash_html = self.run_kit("master.py", "dashboard", "--html", html_file)
		self.assertEqual(dash_html.returncode, 0, dash_html.stderr)
		self.assertTrue(os.path.isfile(html_file))
		with open(html_file, encoding="utf-8") as f:
			body = f.read()
		self.assertIn("Session Master", body)
		self.assertIn("gemini", body)
		self.assertIn("Daily / Weekly Tokens by Task Group", body)
		self.assertIn("Daily / Weekly Tokens by Agent", body)
		self.assertIn("code", body)
		self.assertIn("coder", body)
		self.assertIn("tasks_detail", snap)
		self.assertIn("questions_detail", snap)
		self.assertIn('id="smk-modal"', body)
		self.assertIn("data-kind='task'", body)
		self.assertIn("openTask(", body)
		self.assertIn("openQuestion(", body)

	def test_model_quality_parallel_appends(self):
		"""Check: model quality parallel appends."""
		env = dict(self.env, SESSION_MASTER_PROJECT_DIR=self.proj)
		cmd = [sys.executable, "-I", os.path.join(self.kit, "model_quality.py"), "record"]
		writers = [subprocess.Popen(cmd + [str(i), "--models", "gpt:fixture", "--quality", "4"],
		                            cwd=self.proj, env=env, stdout=subprocess.DEVNULL) for i in range(6)]
		self.assertEqual([writer.wait(timeout=30) for writer in writers], [0] * 6)
		with open(os.path.join(self.proj, "docs", "model-quality.jsonl"), encoding="utf-8") as records:
			self.assertEqual(sorted(json.loads(line)["task_id"] for line in records), list("012345"))

	def test_dashboard_details_state_persists_across_refreshes(self):
		"""Check: dashboard details state persists across refreshes."""
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		added = self.run_kit("master.py", "t-add", "--title", "Completed task", "A task to appear in Recently Completed")
		self.assertEqual(added.returncode, 0, added.stderr)
		done = self.run_kit("master.py", "t-done", "1", "Finished")
		self.assertEqual(done.returncode, 0, done.stderr)
		# Seed an active note to verify the dashboard exposes its decision context.
		with open(os.path.join(self.proj, "docs", "master-improvement-ledger.jsonl"), "w", encoding="utf-8") as notes:
			notes.write(json.dumps({"event": "add", "note_id": "MI-0001", "title": "Quota status is stale", "details": "Use current account limits", "recommendation": "Read authenticated account state", "provider": "gpt", "provider_label": "OpenAI Codex", "priority": "high", "status": "open", "created_at": "2026-12-12T10:00:00Z"}) + "\n")
		html_file = os.path.join(self.tmp, "details.html")
		r = self.run_kit("master.py", "dashboard", "--html", html_file)
		self.assertEqual(r.returncode, 0, r.stderr)
		with open(html_file, encoding="utf-8") as f:
			body = f.read()
		self.assertIn("data-details-id='tasks-recent'", body)
		self.assertIn('data-panel-id="improvements"', body)
		self.assertIn("Quota status is stale", body)
		self.assertIn("Read authenticated account state", body)
		self.assertIn("const DETAILS_STATE_KEY = 'smk_details_v1'", body)
		self.assertIn("details.addEventListener('toggle'", body)
		self.assertIn("localStorage.setItem(DETAILS_STATE_KEY", body)
		self.assertIn("localStorage.getItem(DETAILS_STATE_KEY", body)
		self.assertIn("savedDetails[recentDetails.dataset.detailsId]", body)

	def test_idle_pause_and_explicit_zero(self):
		"""Check: idle pause and explicit zero."""
		import runpy, sqlite3
		plugin = runpy.run_path(os.path.join(REPO_ROOT, "examples", "plugins", "task_progress.py"))
		conn = sqlite3.connect(":memory:", isolation_level=None)
		self.addCleanup(conn.close)
		plugin["_init_db"](conn)
		update = plugin["upsert_task_progress"]
		update(conn, 1, state="in_progress", est_seconds=100, now=100)
		paused = update(conn, 1, state="idle", now=140)
		self.assertEqual((paused["progress_pct"], paused["remaining_seconds"], paused["eta_display"]), (40, 60, "paused"))
		self.assertEqual(update(conn, 1, state="in_progress", now=500)["progress_pct"], 40)
		update(conn, 1, progress_pct=0, now=505)
		self.assertEqual(update(conn, 1, now=550)["progress_pct"], 0)

	def test_task_progress_plugin_and_clickable_question_details(self):
		# Install bundled task_progress plugin into the temp project
		"""Check: task progress plugin and clickable question details."""
		pdir = os.path.join(self.proj, "session-master-kit", "plugins")
		os.makedirs(pdir, exist_ok=True)
		src_plugin = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples", "plugins", "task_progress.py")
		with open(src_plugin, encoding="utf-8") as sf, open(os.path.join(pdir, "task_progress.py"), "w", encoding="utf-8") as df:
			df.write(sf.read())

		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		r_reg = self.run_kit("master.py", "t-reg", "--title", "Drive Store", "--est", "2h", "--importance", "low", "--state", "idle", "Add Google Drive connector")
		self.assertEqual(r_reg.returncode, 0, r_reg.stderr)
		self.assertIn("LOW", r_reg.stdout)
		self.assertIn("T1 [LOW", r_reg.stdout)

		r_reg2 = self.run_kit("master.py", "t-reg", "--title", "Critical Fix", "--est", "30m", "--importance", "critical", "--state", "idle", "Fix urgent bug")
		self.assertEqual(r_reg2.returncode, 0, r_reg2.stderr)

		# Verify --next picks the highest-importance pending task (T2 critical before T1 low)
		r_next = self.run_kit("master.py", "t-progress", "--next")
		self.assertEqual(r_next.returncode, 0, r_next.stderr)
		self.assertIn("T2 [CRITICAL]", r_next.stdout)

		# Sub-agent updates estimate & progress on T1
		r_est = self.run_kit("master.py", "t-est", "1", "--state", "in_progress", "--pct", "45", "--remaining", "1h15m", "--by", "gdrive-agent", "--note", "Auth complete")
		self.assertEqual(r_est.returncode, 0, r_est.stderr)
		self.assertIn("IN_PROGRESS", r_est.stdout)
		self.assertIn("45%", r_est.stdout)

		# Add an open question to verify clickable question details too
		r_q = self.run_kit("master.py", "q-add", "--title", "Auth mode", "--default", "(a) OAuth2", "Choose (a) OAuth2 or (b) Service Account?")
		self.assertEqual(r_q.returncode, 0, r_q.stderr)

		# Record a subagent row in session-stats.jsonl to verify Context Window displays subagent meters
		stats_file = os.path.join(self.state, "session-stats.jsonl")
		os.makedirs(self.state, exist_ok=True)
		with open(stats_file, "a", encoding="utf-8") as sf:
			# Fixed display dates age out of the rolling chart. Give it a recent UTC sample.
			sf.write(json.dumps({
				"file": "subagents/usage-sample.jsonl", "provider": "gemini", "kind": "agent:usage-sample",
				"start": time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - 3600)),
				"input": 123, "output": 45, "requests": 1,
			}) + "\n")
			sf.write(json.dumps({
				"file": "sessions/master-session.jsonl",
				"session": "rollout-test-owner", "active_s": 900, "active_basis": "turns",
				"provider": "gpt",
				"kind": "session",
				"model": "gpt-5",
				"start": "2026-12-12T08:00",
				"duration_s": 3600,
				"last_context": 42000,
				"peak_context": 45000,
			}) + "\n")
			sf.write(json.dumps({
				"file": "subagents/gdrive-worker.jsonl",
				"provider": "gemini",
				"kind": "agent:gdrive-worker:flash",
				"model": "gemini-2.5-flash",
				"effort": "high",
				"start": "2026-12-12T09:15",
				"duration_s": 1800, "active_s": 300, "active_basis": "estimate",
				"requests": 8,
				"input": 22000,
				"output": 8000,
				"total_in": 95000,
				"fresh": 30000,
				"cache_read": 65000,
				"last_context": 88000,
				"peak_context": 92000,
			}) + "\n")
			sf.write(json.dumps({
				"file": "subagents/agent-abc123.jsonl",
				"provider": "gpt",
				"kind": "agent:worker description",
				"model": "gpt-5",
				"last_context": 1200,
			}) + "\n")
			sf.write(json.dumps({"kind": "session", "session": "other", "last_context": 123}) + "\n")

			# Only current registrations may contribute meters. Stale rows still count in usage.
			for agent in ("done", "archived", "idle", "orphan", "gdrive-worker-extra"):
				sf.write(json.dumps({"kind": "agent:" + agent, "last_context": 999}) + "\n")
			sf.write(json.dumps({"kind": "agent:gdrive-worker", "start": "2026-12-12T09:10", "last_context": 100}) + "\n")
			sf.write(json.dumps({"kind": "agent:gdrive", "start": "2020-01-01T09:10", "last_context": 350}) + "\n")
			sf.write(json.dumps({"kind": "agent:untimed-worker", "agent_id": "old", "last_context": 42}) + "\n")
		registered = self.run_kit("master.py", "agent-add", "--from", "tester", "gdrive-worker", "test", "--status", "worker.md")
		self.assertEqual(registered.returncode, 0, registered.stderr)
		procs = os.path.join(self.state, "procs.json")
		with open(procs, encoding="utf-8") as f:
			worker = dict(json.load(f)[0], added="2026-12-10 00:00:00")
		with open(os.path.join(self.proj, "idle.md"), "w", encoding="utf-8") as f:
			f.write("STATUS: IDLE\n")
		with open(procs, "w", encoding="utf-8") as f:
			json.dump([worker, dict(worker, agent="gdrive"), dict(worker, agent="untimed-worker", agent_id="abc123"),
			           dict(worker, agent="done", done=True), dict(worker, agent="archived", archived=True),
			           dict(worker, agent="idle", status="idle.md"), dict(worker, agent="orphan", lstart="stale")], f)

		# A concurrent writer finishing later must not replace the master's context.
		with open(os.path.join(self.state, "master.json"), "w", encoding="utf-8") as f:
			json.dump({"thread_id": "test-owner"}, f)

		dash_json = self.run_kit("master.py", "dashboard", "--json")
		self.assertEqual(dash_json.returncode, 0, dash_json.stderr)
		snap = json.loads(dash_json.stdout)
		self.assertEqual(len(snap["tasks_detail"]), 2)
		# Highest-importance task (T2 critical) must appear first in dashboard tasks_detail
		self.assertEqual(snap["tasks_detail"][0]["id"], 2)
		self.assertEqual(snap["tasks_detail"][0]["importance"], "critical")
		td = snap["tasks_detail"][1]
		self.assertEqual(td["id"], 1)
		self.assertEqual(td["importance"], "low")
		self.assertEqual(td["state"], "in_progress")
		self.assertEqual(td["progress_pct"], 45)
		self.assertEqual(td["updated_by"], "gdrive-agent")
		self.assertGreaterEqual(len(td["history"]), 2)
		self.assertEqual(len(snap["questions_detail"]), 1)
		self.assertEqual(snap["questions_detail"][0]["title"], "Auth mode")
		self.assertEqual(snap["context"]["start"], "2026-12-12T08:00")
		self.assertEqual(snap["context"]["duration_s"], 3600)
		sub_ctxs = snap["context"]["subagents"]
		self.assertCountEqual([s["name"] for s in sub_ctxs], ["gdrive-worker", "untimed-worker", "gdrive"])
		self.assertEqual(next(s for s in sub_ctxs if s["name"] == "gdrive")["last_tokens"], 0)
		gdrive_ctx = next(s for s in sub_ctxs if s["name"] == "gdrive-worker")
		self.assertEqual(gdrive_ctx["last_tokens"], 88000)
		self.assertEqual(gdrive_ctx["start"], "2026-12-12T09:15")
		self.assertEqual(gdrive_ctx["duration_s"], 1800)
		untimed_ctx = next(s for s in sub_ctxs if s["name"] == "untimed-worker")
		self.assertEqual(untimed_ctx["last_tokens"], 1200)
		self.assertEqual(untimed_ctx["effort"], "")
		self.assertEqual((gdrive_ctx["model"], gdrive_ctx["effort"]), ("gemini-2.5-flash", "high"))
		self.assertEqual(untimed_ctx["start"], "")
		self.assertIsNone(untimed_ctx["duration_s"])

		dash_html = self.run_kit("master.py", "dashboard", "--once")
		self.assertEqual(dash_html.returncode, 0, dash_html.stderr)
		self.assertIn("data-kind='task'", dash_html.stdout)
		self.assertIn("data-kind='question'", dash_html.stdout)
		self.assertIn("imp-critical", dash_html.stdout)
		self.assertIn("gdrive-agent", dash_html.stdout)
		self.assertIn("gdrive-worker", dash_html.stdout)
		self.assertIn("Started 2026-12-12T08:00 · Session span 1h · Active 15m", dash_html.stdout)
		self.assertIn("Started 2026-12-12T09:15 · Session span 30m · Active 5m (est.)", dash_html.stdout)
		self.assertIn("Started — · Session span —", dash_html.stdout)
		self.assertIn("first-to-last recorded event and may include idle gaps", dash_html.stdout)
		self.assertIn("Subagents (3)", dash_html.stdout)
		self.assertIn("gemini-2.5-flash · effort high", dash_html.stdout)
		self.assertNotIn("Running subagents only", dash_html.stdout)
		with open(procs, "w", encoding="utf-8") as f:
			json.dump([dict(worker, done=True)], f)
		refresh = self.run_kit("master.py", "dashboard", "--json")
		self.assertEqual(json.loads(refresh.stdout)["context"]["subagents"], [])
		self.assertEqual(len(snap["hourly_tokens_24h"]), 24)
		self.assertEqual(len(snap["token_usage_30d_by_provider"]["all"]), 720)
		self.assertGreater(sum(b["input"] + b["output"] for b in snap["hourly_tokens_24h"]), 0)
		self.assertIn("gemini", snap["hourly_tokens_24h_by_provider"])
		self.assertGreater(sum(b["input"] for b in snap["hourly_tokens_24h_by_provider"]["gemini"]), 0)
		self.assertIn("Token Usage (Last 24h)", dash_html.stdout)
		self.assertIn("aria-label='Upper token usage range'", dash_html.stdout)
		self.assertIn("aria-label='Lower token usage range'", dash_html.stdout)
		self.assertIn('"project_key"', dash_html.stdout)
		self.assertIn("id='smk-chart-range-upper'", dash_html.stdout)
		self.assertIn("id='smk-chart-range-lower'", dash_html.stdout)
		self.assertIn("<option value='24h' selected>24 hours</option>", dash_html.stdout)
		self.assertIn("<option value='weekly' selected>Weekly</option>", dash_html.stdout)
		self.assertIn("data-chart-range='2weeks'", dash_html.stdout)
		self.assertIn("data-chart-range='monthly'", dash_html.stdout)
		self.assertLess(dash_html.stdout.index('data-panel-id="chart-24h"'), dash_html.stdout.index('data-panel-id="chart-history"'))
		self.assertLess(dash_html.stdout.index('data-panel-id="chart-history"'), dash_html.stdout.index('data-panel-id="task-groups"'))
		self.assertIn('rel="icon"', dash_html.stdout)
		self.assertIn("smk-chart-fresh", dash_html.stdout)
		self.assertIn("smk-chart-provider", dash_html.stdout)
		self.assertIn("Claude Code", dash_html.stdout)
		self.assertIn("Gemini", dash_html.stdout)
		self.assertIn("GPT", dash_html.stdout)
		self.assertIn("smk_panel_order", dash_html.stdout)
		self.assertIn("smk_hidden_panels", dash_html.stdout)
		self.assertIn("smk-panels-btn", dash_html.stdout)
		self.assertIn("smk-refresh-select", dash_html.stdout)
		self.assertIn("smk_refresh_sec", dash_html.stdout)
		self.assertIn("/api/q-answer", dash_html.stdout)
		self.assertIn("smk-q-answer-input", dash_html.stdout)
		self.assertIn("panel-close", dash_html.stdout)
		self.assertIn("panel-settings-btn", dash_html.stdout)
		self.assertIn("smk_panel_settings", dash_html.stdout)
		self.assertIn("PANEL_SCHEMAS", dash_html.stdout)
		self.assertIn("recentLimit", dash_html.stdout)
		self.assertIn("Last N completed tasks", dash_html.stdout)
		self.assertIn("applyAllPanelSettings", dash_html.stdout)
		self.assertIn('class="card-body"', dash_html.stdout)
		self.assertIn("maxHeight", dash_html.stdout)
		self.assertIn('data-panel-id="chart-24h" draggable="true"', dash_html.stdout)
		self.assertNotIn("closest(':scope", dash_html.stdout)

	def test_dashboard_answer_question_endpoint(self):
		"""Check: dashboard answer question endpoint."""
		import socket, urllib.request
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		self.assertEqual(self.run_kit("master.py", "claim", "master-q").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "q-add", "--title", "Cache TTL", "--default", "(a) 10m", "Pick (a) 10m or (b) 30m?").returncode, 0)
		sock = socket.socket()
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
		sock.close()
		srv = subprocess.Popen(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(port)],
			cwd=self.proj, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		)
		try:
			url = f"http://127.0.0.1:{port}/api/q-answer"
			for _ in range(30):
				try:
					urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server-id", timeout=1).read()
					break
				except Exception:
					time.sleep(0.1)
			req = urllib.request.Request(
				url,
				data=json.dumps({"id": 1, "answer": "(a) 10m"}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with urllib.request.urlopen(req, timeout=20 if os.name == "nt" else 5) as resp:
				body = json.loads(resp.read().decode("utf-8"))
				self.assertEqual(resp.status, 200)
				self.assertTrue(body["ok"])
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=3) as resp:
				snap = json.loads(resp.read().decode("utf-8"))
				self.assertEqual(len(snap["open_questions"]), 0)
			with open(os.path.join(self.proj, "docs", "open-questions.md"), encoding="utf-8") as qf:
				qmd = qf.read()
				self.assertIn("(a) 10m", qmd)
		finally:
			stop_dashboard(srv)

	def test_dashboard_add_task_endpoint_and_master_inbox(self):
		"""Check: dashboard add task endpoint and master inbox."""
		import socket, urllib.request, urllib.error
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		self.assertEqual(self.run_kit("master.py", "claim", "master-t").returncode, 0)
		sock = socket.socket()
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
		sock.close()
		srv = subprocess.Popen(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(port)],
			cwd=self.proj, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		)
		try:
			url = f"http://127.0.0.1:{port}/api/t-add"
			for _ in range(30):
				try:
					urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server-id", timeout=1).read()
					break
				except Exception:
					time.sleep(0.1)

			# Empty title must fail with HTTP 400
			bad_req = urllib.request.Request(
				url,
				data=json.dumps({"title": "   "}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with self.assertRaises(urllib.error.HTTPError) as ctx_err:
				urllib.request.urlopen(bad_req, timeout=5)
			self.assertEqual(ctx_err.exception.code, 400)

			# Valid task submission creates T1 and routes to master inbox
			req = urllib.request.Request(
				url,
				data=json.dumps({
					"title": "Add Redis cache",
					"description": "Cache search results with 5m TTL; decide key schema",
					"importance": "high",
					"category": "code",
				}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with urllib.request.urlopen(req, timeout=20 if os.name == "nt" else 5) as resp:
				body = json.loads(resp.read().decode("utf-8"))
				self.assertEqual(resp.status, 200)
				self.assertTrue(body["ok"])
				self.assertEqual(body["task_id"], 1)
				self.assertEqual(body["inbox_post"], 1)
				self.assertEqual(body["master"], "master-t")

			# Snapshot reflects open task + unread inbox count, HTML includes Add Task button
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=3) as resp:
				snap = json.loads(resp.read().decode("utf-8"))
				self.assertEqual(len(snap["open_tasks"]), 1)
				self.assertEqual(snap["master"]["inbox_unread"], 1)
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=15 if os.name == "nt" else 3) as resp:
				html_page = resp.read().decode("utf-8")
				self.assertIn("smk-add-task-btn", html_page)
				self.assertIn("/api/t-add", html_page)
				self.assertIn("/api/t-close", html_page)
				self.assertIn("/api/q-close", html_page)
				self.assertIn("data-close-kind='task'", html_page)
				self.assertIn("-webkit-line-clamp:3", html_page)
				self.assertIn("Inbox: <b>1</b> unread", html_page)

			# Master inbox contains the submitted task for triage & decision
			r_inbox = self.run_kit("master.py", "inbox")
			self.assertEqual(r_inbox.returncode, 0, r_inbox.stderr)
			self.assertIn("dashboard", r_inbox.stdout)
			self.assertIn("Add Redis cache", r_inbox.stdout)

			# main-context-hook surfaces unread master inbox on master's next turn
			hook_in = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "master-t"})
			r_hook = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_hook.returncode, 0, r_hook.stderr)
			self.assertIn("MASTER INBOX: 1 unread post(s)", r_hook.stdout)
			self.assertIn("Add Redis cache", r_hook.stdout)

			# After master acks the post, notice disappears
			self.assertEqual(self.run_kit("master.py", "ack", "1").returncode, 0)
			r_hook2 = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_hook2.returncode, 0, r_hook2.stderr)
			self.assertNotIn("MASTER INBOX:", r_hook2.stdout)

			# Add a question, verify Close button on it, then close both task and question via POST endpoints
			self.assertEqual(self.run_kit("master.py", "q-add", "--title", "Use TLS?", "--default", "Yes", "Enable TLS?").returncode, 0)
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=15 if os.name == "nt" else 3) as resp:
				self.assertIn("data-close-kind='question'", resp.read().decode("utf-8"))

			close_t_req = urllib.request.Request(
				f"http://127.0.0.1:{port}/api/t-close",
				data=json.dumps({"id": 1, "outcome": "cancelled", "result": "No longer needed"}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with urllib.request.urlopen(close_t_req, timeout=5) as resp:
				cbody = json.loads(resp.read().decode("utf-8"))
				self.assertEqual(resp.status, 200)
				self.assertTrue(cbody["ok"])

			close_q_req = urllib.request.Request(
				f"http://127.0.0.1:{port}/api/q-close",
				data=json.dumps({"id": 1, "reason": "Dismissed by user"}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with urllib.request.urlopen(close_q_req, timeout=5) as resp:
				qbody = json.loads(resp.read().decode("utf-8"))
				self.assertEqual(resp.status, 200)
				self.assertTrue(qbody["ok"])

			with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=3) as resp:
				snap2 = json.loads(resp.read().decode("utf-8"))
				self.assertEqual(len(snap2["open_tasks"]), 0)
				self.assertEqual(len(snap2["open_questions"]), 0)
				self.assertEqual(len(snap2["recent_done_tasks"]), 1)

			# General Settings: default = master provider only; selecting >1 provider enables cross-provider models
			gs0 = snap2["general_settings"]
			self.assertTrue(gs0["follow_master_only"])
			self.assertFalse(gs0["cross_provider_allowed"])
			self.assertEqual(gs0["enabled_providers"], [gs0["master_provider"]])

			# Reject empty provider selection
			bad_gs = urllib.request.Request(
				f"http://127.0.0.1:{port}/api/general-settings",
				data=json.dumps({"enabled_providers": [], "follow_master_only": False}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with self.assertRaises(urllib.error.HTTPError) as gs_err:
				urllib.request.urlopen(bad_gs, timeout=5)
			self.assertEqual(gs_err.exception.code, 400)

			# Enable two providers -> cross_provider_allowed=True & main-context-hook surfaces policy
			multi_gs = urllib.request.Request(
				f"http://127.0.0.1:{port}/api/general-settings",
				data=json.dumps({"enabled_providers": ["claude", "gemini"], "follow_master_only": False}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with urllib.request.urlopen(multi_gs, timeout=5) as resp:
				gs_res = json.loads(resp.read().decode("utf-8"))
				self.assertEqual(resp.status, 200)
				self.assertTrue(gs_res["ok"])
				self.assertTrue(gs_res["general_settings"]["cross_provider_allowed"])
				self.assertEqual(gs_res["general_settings"]["enabled_providers"], ["claude", "gemini"])

			r_hook_pol = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_hook_pol.returncode, 0, r_hook_pol.stderr)
			self.assertIn("PROVIDER POLICY (multi-provider enabled)", r_hook_pol.stdout)
			self.assertIn("claude", r_hook_pol.stdout)
			self.assertIn("gemini", r_hook_pol.stdout)

			# Reset back to default (master provider only)
			reset_gs = urllib.request.Request(
				f"http://127.0.0.1:{port}/api/general-settings",
				data=json.dumps({"follow_master_only": True}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with urllib.request.urlopen(reset_gs, timeout=5) as resp:
				gs_rst = json.loads(resp.read().decode("utf-8"))
				self.assertTrue(gs_rst["general_settings"]["follow_master_only"])
				self.assertFalse(gs_rst["general_settings"]["cross_provider_allowed"])
			r_hook_rst = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			self.assertNotIn("PROVIDER POLICY", r_hook_rst.stdout)
		finally:
			stop_dashboard(srv)

	def test_t_done_auto_size(self):
		"""Check: t done auto size."""
		subprocess.run(["git", "-C", self.proj, "init", "-q"], check=True)
		subprocess.run(["git", "-C", self.proj, "config", "user.email", "t@example.com"], check=True)
		subprocess.run(["git", "-C", self.proj, "config", "user.name", "Test"], check=True)
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		p = os.path.join(self.proj, "demo.txt")
		with open(p, "w", encoding="utf-8") as f:
			f.write("line1\nline2\n")
		subprocess.run(["git", "-C", self.proj, "add", "demo.txt"], check=True)
		subprocess.run(["git", "-C", self.proj, "commit", "-q", "-m", "init"], check=True)
		with open(p, "w", encoding="utf-8") as f:
			f.write("line1\nline2-mod\nline3\n")

		self.assertEqual(self.run_kit("master.py", "t-add", "--title", "Demo", "change demo").returncode, 0)
		r_done = self.run_kit("master.py", "t-done", "1", "updated demo", "--auto-size")
		self.assertEqual(r_done.returncode, 0, r_done.stderr)
		ledger_p = os.path.join(self.proj, "docs", "ledger.jsonl")
		with open(ledger_p, encoding="utf-8") as lf:
			evs = [json.loads(l) for l in lf if l.strip()]
		size_evs = [e for e in evs if e.get("event") == "size"]
		self.assertEqual(len(size_evs), 1)
		self.assertEqual(size_evs[0]["files"], 1)
		self.assertEqual(size_evs[0]["plus"], 2)
		self.assertEqual(size_evs[0]["minus"], 1)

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

	def test_t_done_flags_help_plugin_api_post_hook_and_new_plugins(self):
		"""Check: t done flags help plugin api post hook and new plugins."""
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		plugins_dir = os.path.join(self.kit, "plugins")
		os.makedirs(plugins_dir, exist_ok=True)
		for pname in ("task_progress.py", "disk_space_guard.py", "cloud_guard.py"):
			shutil.copy2(os.path.join(REPO_ROOT, "examples", "plugins", pname), os.path.join(plugins_dir, pname))
		r_pc = self.run_kit("master.py", "plugins", "--check")
		self.assertEqual(r_pc.returncode, 0, r_pc.stdout + r_pc.stderr)
		# t-status emits t_status event -> task_progress transitions task to in_progress
		self.assertEqual(self.run_kit("master.py", "t-add", "--title", "Build store", "implement store").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "t-status", "1", "doing: implementing client").returncode, 0)
		tp_json = json.loads(self.run_kit("master.py", "t-progress", "--json").stdout)
		self.assertEqual(tp_json[0]["state"], "in_progress")
		# t-done rejects unknown flag
		r_bad = self.run_kit("master.py", "t-done", "1", "--bogus", "nope")
		self.assertNotEqual(r_bad.returncode, 0)
		# t-done accepts --note cleanly without leaking '--note' into result text
		r_ok = self.run_kit("master.py", "t-done", "1", "--note", "Implemented store cleanly")
		self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
		with open(os.path.join(self.proj, "docs", "open-tasks.md"), encoding="utf-8") as tf:
			tasks_md = tf.read()
		self.assertIn("- Result: Implemented store cleanly", tasks_md)
		self.assertNotIn("--note", tasks_md)
		# Dashboard includes recent_done_tasks when open_tasks is empty
		dash_snap = json.loads(self.run_kit("master.py", "dashboard", "--json").stdout)
		self.assertEqual(len(dash_snap["open_tasks"]), 0)
		self.assertEqual(len(dash_snap["recent_done_tasks"]), 1)
		self.assertEqual(dash_snap["recent_done_tasks"][0]["id"], 1)
		# help <cmd> and plugin-api are concise
		r_help = self.run_kit("master.py", "help", "t-done")
		self.assertEqual(r_help.returncode, 0)
		self.assertLess(len(r_help.stdout.splitlines()), 15)
		r_api = self.run_kit("master.py", "plugin-api")
		self.assertEqual(r_api.returncode, 0)
		self.assertIn("t_status", r_api.stdout)
		# post-hook large-output nudge (Claude protocol)
		big_resp = "x" * 20000
		ph_in = json.dumps({"tool_name": "Bash", "tool_input": {"command": "mvn test"}, "tool_response": big_resp})
		r_ph = self.run_kit("master.py", "post-hook", inp=ph_in)
		self.assertEqual(r_ph.returncode, 0)
		self.assertIn("LARGE OUTPUT", r_ph.stdout)
		# cloud_guard blocks unapproved aws/terraform on Claude (exit 2 + stderr) and Antigravity (JSON deny) and allows with SMK_CLOUD_APPROVED=1
		blk_in = json.dumps({"tool_name": "Bash", "tool_input": {"command": "aws s3 ls"}})
		r_blk = self.run_kit("master.py", "hook", inp=blk_in)
		self.assertEqual(r_blk.returncode, 2)
		self.assertIn("CLOUD GUARD", r_blk.stderr)
		blk_agy = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "terraform apply"}}})
		r_blk_agy = self.run_kit("master.py", "hook", inp=blk_agy)
		self.assertEqual(json.loads(r_blk_agy.stdout)["decision"], "deny")
		self.assertIn("CLOUD GUARD", r_blk_agy.stdout)
		ok_in = json.dumps({"tool_name": "Bash", "tool_input": {"command": "SMK_CLOUD_APPROVED=1 aws s3 ls"}})
		r_allow = self.run_kit("master.py", "hook", inp=ok_in)
		self.assertEqual(r_allow.returncode, 0)
		self.assertNotIn("CLOUD GUARD", r_allow.stderr + r_allow.stdout)
		# disk-check command runs
		r_dc = self.run_kit("master.py", "disk-check")
		self.assertIn("Disk space [", r_dc.stdout)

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

		# 1. Seed inbox: 2 acked posts + 1 unread post
		self.assertEqual(self.run_kit("master.py", "post", "--from", "a1", "First acked").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "post", "--from", "a2", "Second acked").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "ack", "2").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "post", "--from", "a3", "Still unread").returncode, 0)

		# 2. Seed ledger: T1 done, T2 open, Q1 answered, Q2 open
		self.assertEqual(self.run_kit("master.py", "t-add", "--title", "Done Task", "Finish me").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "t-done", "1", "All done").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "t-add", "--title", "Open Task", "Keep open").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "q-add", "--title", "Done Q", "Yes or no?").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "q-answer", "1", "Yes").returncode, 0)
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
		r_dry = self.run_kit("master.py", "archive-state", "--older-than", "0", "--dry-run")
		self.assertEqual(r_dry.returncode, 0, r_dry.stderr)
		self.assertIn("[DRY-RUN] inbox: archived 2, kept 1", r_dry.stdout)
		self.assertIn("[DRY-RUN] ledger: archived 2 closed item(s)", r_dry.stdout)
		self.assertTrue(os.path.isfile(st_file))

		# Real archive run
		r_arch = self.run_kit("master.py", "archive-state", "--older-than", "0")
		self.assertEqual(r_arch.returncode, 0, r_arch.stderr)
		self.assertIn("inbox: archived 2, kept 1", r_arch.stdout)
		self.assertIn("ledger: archived 2 closed item(s)", r_arch.stdout)
		self.assertIn("stats: archived 2 row(s) into 1 monthly rollup(s)", r_arch.stdout)
		self.assertIn("files: archived 2 finished status/brief file(s)", r_arch.stdout)

		# Verify unread inbox post is still unread
		r_inb = self.run_kit("master.py", "inbox")
		self.assertIn("Still unread", r_inb.stdout)
		self.assertNotIn("First acked", r_inb.stdout)

		# Verify open task/question remain, archived ledger exists, and watermark prevents ID collision (next task is T3!)
		self.assertIn("T2", self.run_kit("master.py", "t-list").stdout)
		self.assertIn("Q2", self.run_kit("master.py", "q-list").stdout)
		r_t3 = self.run_kit("master.py", "t-add", "--title", "After Archive", "Must get T3")
		self.assertEqual(r_t3.returncode, 0, r_t3.stderr)
		self.assertIn("T3", r_t3.stdout)
		arch_ledger_files = os.listdir(os.path.join(self.proj, "docs", "archive"))
		self.assertTrue(any(fn.startswith("ledger-") and fn.endswith(".jsonl") for fn in arch_ledger_files))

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

	def test_ledger_atomic_writes_across_concurrent_providers(self):
		"""Check: ledger atomic writes across concurrent providers."""
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		# Spawn 10 concurrent writers simulating multiple providers (even with separate STATE dirs) targeting the same ledger.jsonl
		procs = []
		for i in range(10):
			prov = ("claude", "gemini", "gpt")[i % 3]
			alt_state = os.path.join(self.tmp, f"state-{prov}-{i % 2}")
			os.makedirs(alt_state, exist_ok=True)
			env = dict(self.env)
			env["SESSION_MASTER_PROVIDER"] = prov
			env["SESSION_MASTER_DIR"] = alt_state
			env["CLAUDE_MASTER_DIR"] = alt_state
			procs.append(subprocess.Popen(
				[sys.executable, "-I", os.path.join(self.kit, "master.py"), "t-add", "--title", f"Task-{prov}-{i}", f"Concurrent body {i}"],
				cwd=self.proj, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
			))
		for p in procs:
			out, err = p.communicate(timeout=30)
			self.assertEqual(p.returncode, 0, err + out)

		# Verify zero lost/corrupted events, unique sequential IDs 1..10, no leftover .tmp files, and intact open-tasks.md
		lp = os.path.join(self.proj, "docs", "ledger.jsonl")
		with open(lp, encoding="utf-8") as f:
			evs = [json.loads(l) for l in f if l.strip()]
		self.assertEqual(len(evs), 10)
		self.assertEqual(sorted(int(e["id"]) for e in evs), list(range(1, 11)))
		docs_files = os.listdir(os.path.join(self.proj, "docs"))
		self.assertFalse(any(".tmp." in fn for fn in docs_files), docs_files)
		with open(os.path.join(self.proj, "docs", "open-tasks.md"), encoding="utf-8") as tf:
			tmd = tf.read()
		for i in range(1, 11):
			self.assertIn(f"### T{i} |", tmd)


	def test_dashboard_start_and_prioritize_task_endpoints(self):
		"""Check: dashboard start and prioritize task endpoints."""
		import socket, urllib.request
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		# Copy task_progress plugin so importance & in_progress state transitions work end-to-end
		repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
		tp_src = os.path.join(repo_root, "examples", "plugins", "task_progress.py")
		os.makedirs(os.path.join(self.kit, "plugins"), exist_ok=True)
		shutil.copy2(tp_src, os.path.join(self.kit, "plugins", "task_progress.py"))
		self.assertEqual(self.run_kit("master.py", "claim", "master-sp").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "t-reg", "--title", "Low prio task", "--est", "30m", "--importance", "low", "Test start and prioritize").returncode, 0)

		sock = socket.socket()
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
		sock.close()
		srv = subprocess.Popen(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(port)],
			cwd=self.proj, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		)
		try:
			for _ in range(30):
				try:
					urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server-id", timeout=1).read()
					break
				except Exception:
					time.sleep(0.1)

			def post_json(path, payload):
				"""POST PAYLOAD as JSON to PATH on the local test server and return (status, decoded body)."""
				req = urllib.request.Request(
					f"http://127.0.0.1:{port}{path}",
					data=json.dumps(payload).encode("utf-8"),
					headers={"Content-Type": "application/json"},
					method="POST",
				)
				with urllib.request.urlopen(req, timeout=20 if os.name == "nt" else 5) as resp:
					return resp.status, json.loads(resp.read().decode("utf-8"))

			# Prioritize ladder: low -> medium -> high -> critical -> already_max
			for expected_prev, expected_next in (("low", "medium"), ("medium", "high"), ("high", "critical")):
				code, body = post_json("/api/t-prioritize", {"id": 1})
				self.assertEqual(code, 200)
				self.assertTrue(body["ok"])
				self.assertEqual(body["prev_importance"], expected_prev)
				self.assertEqual(body["importance"], expected_next)
				self.assertFalse(body["already_max"])
			code, body = post_json("/api/t-prioritize", {"id": 1})
			self.assertEqual(code, 200)
			self.assertTrue(body["already_max"])
			self.assertEqual(body["importance"], "critical")

			# Start task: marks in_progress and posts urgent trigger to master inbox
			code, body = post_json("/api/t-start", {"id": 1})
			self.assertEqual(code, 200)
			self.assertTrue(body["ok"])
			self.assertEqual(body["state"], "in_progress")
			self.assertIsNotNone(body["inbox_post"])

			with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=3) as resp:
				snap = json.loads(resp.read().decode("utf-8"))
				t1 = snap["tasks_detail"][0]
				self.assertEqual(t1["importance"], "critical")
				self.assertEqual(t1["state"], "in_progress")
				self.assertIn("doing: started from dashboard", t1["ledger_status"])

			r_inbox = self.run_kit("master.py", "inbox")
			self.assertIn("START TASK T1 NOW", r_inbox.stdout)
		finally:
			stop_dashboard(srv)


	def test_provider_quota_check_hook_and_dashboard(self):
		"""`quota check` exit codes (exhausted, low), Codex rate-limit telemetry, the quota hook and the dashboard quota panel."""
		import socket, urllib.request
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		# Copy provider_quota plugin so `master.py quota ...` works
		repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
		pq_plg = os.path.join(repo_root, "examples", "plugins", "provider_quota_plugin.py")
		os.makedirs(os.path.join(self.kit, "plugins"), exist_ok=True)
		shutil.copy2(pq_plg, os.path.join(self.kit, "plugins", "provider_quota_plugin.py"))
		self.assertEqual(self.run_kit("master.py", "claim", "master-pq").returncode, 0)

		# 1. Record Claude at 1% weekly remaining -> check must exit 2 (exhausted) and suggest healthy alternatives
		# (alternatives come from enabled_providers; without that list only providers installed on the runner would be suggested)
		with open(os.path.join(self.state, "general-settings.json"), "w", encoding="utf-8") as gf:
			json.dump({"enabled_providers": ["claude", "gemini", "gpt"]}, gf)
		r_set = self.run_kit("master.py", "quota", "set", "claude", "--remaining-pct", "1", "--window", "weekly")
		self.assertEqual(r_set.returncode, 0, r_set.stderr + r_set.stdout)
		r_chk = self.run_kit("master.py", "quota", "check", "claude", "--json")
		self.assertEqual(r_chk.returncode, 2, r_chk.stderr + r_chk.stdout)
		chk = json.loads(r_chk.stdout)
		self.assertFalse(chk["allowed"])
		self.assertEqual(chk["status"], "exhausted")
		self.assertIn("gemini", chk["alternatives"])

		# 2. Record Gemini at 12% daily -> check exits 1 (low warning, still allowed)
		r_set2 = self.run_kit("master.py", "quota", "set", "gemini", "--remaining-pct", "12", "--window", "daily")
		self.assertEqual(r_set2.returncode, 0, r_set2.stderr + r_set2.stdout)
		r_chk2 = self.run_kit("master.py", "quota", "check", "gemini", "--json")
		self.assertEqual(r_chk2.returncode, 1, r_chk2.stderr + r_chk2.stdout)
		chk2 = json.loads(r_chk2.stdout)
		self.assertTrue(chk2["allowed"])
		self.assertEqual(chk2["status"], "low")

		# 3. Native Codex telemetry probe via isolated CODEX_HOME
		codex_home = os.path.join(self.tmp, "codex-home")
		roll_dir = os.path.join(codex_home, "sessions", "2026", "12", "11")
		os.makedirs(roll_dir, exist_ok=True)
		with open(os.path.join(roll_dir, "rollout-test.jsonl"), "w", encoding="utf-8") as rf:
			rf.write(json.dumps({
				"type": "event_msg",
				"payload": {
					"type": "token_count",
					"rate_limits": {
						"primary": {"used_percent": 22.0, "window_minutes": 10080, "resets_at": time.time() + 86400},
						"plan_type": "pro",
					},
				},
			}) + "\n")
		env_c = dict(self.env)
		env_c["CODEX_HOME"] = codex_home
		r_gpt = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "check", "gpt", "--json"],
			cwd=self.proj, env=env_c, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r_gpt.returncode, 0, r_gpt.stderr + r_gpt.stdout)
		gpt_chk = json.loads(r_gpt.stdout)
		self.assertEqual(gpt_chk["quota"]["remaining_pct"], 78.0)
		self.assertEqual(gpt_chk["quota"]["source"], "codex-telemetry")

		# A fake signed-in app-server proves live account data supersedes an older local rollout snapshot.
		fake_bin = os.path.join(self.tmp, "fake-codex-bin")
		os.makedirs(fake_bin, exist_ok=True)
		fake_provider(fake_bin, "codex",
		              "import json, sys\n"
		              "for line in sys.stdin:\n"
		              " m=json.loads(line); method=m.get('method'); rid=m.get('id')\n"
		              " if rid is None: continue\n"
		              " result={} if method == 'initialize' else {'rateLimits': {'planType':'plus', 'primary': {'usedPercent': 41, 'windowDurationMins': 10080, 'resetsAt': 1893456000}}}\n"
		              " print(json.dumps({'jsonrpc':'2.0','id':rid,'result':result}), flush=True)\n")
		env_live = dict(env_c)
		env_live["PATH"] = fake_bin + os.pathsep + env_live.get("PATH", "")
		r_live = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "check", "gpt", "--json"],
			cwd=self.proj, env=env_live, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r_live.returncode, 0, r_live.stderr + r_live.stdout)
		live_chk = json.loads(r_live.stdout)
		self.assertEqual(live_chk["quota"]["remaining_pct"], 59.0)
		self.assertEqual(live_chk["quota"]["source"], "codex-app-server")
		# Current account state intentionally supersedes a manually recorded snapshot that may be stale.
		quota_path = os.path.join(self.state, "provider-quotas.json")
		with open(quota_path, encoding="utf-8") as qf:
			original_quota_overrides = json.load(qf)
		gpt_override = original_quota_overrides.get("gpt")
		original_quota_overrides["gpt"] = {"remaining_pct": 1, "window": "monthly", "note": "stale snapshot"}
		with open(quota_path, "w", encoding="utf-8") as qf:
			json.dump(original_quota_overrides, qf)
		r_live_override = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "check", "gpt", "--json"],
			cwd=self.proj, env=env_live, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r_live_override.returncode, 0, r_live_override.stderr + r_live_override.stdout)
		live_override_chk = json.loads(r_live_override.stdout)
		self.assertEqual(live_override_chk["quota"]["remaining_pct"], 59.0)
		self.assertEqual(live_override_chk["quota"]["source"], "codex-app-server")
		if gpt_override is None:
			original_quota_overrides.pop("gpt", None)
		else:
			original_quota_overrides["gpt"] = gpt_override
		with open(quota_path, "w", encoding="utf-8") as qf:
			json.dump(original_quota_overrides, qf)

		# 4. Enable multi-provider (claude, gemini, gpt) -> main-context-hook must emit QUOTA SKIP for claude & QUOTA LOW for gemini
		with open(os.path.join(self.state, "general-settings.json"), "w", encoding="utf-8") as gf:
			json.dump({
				"follow_master_only": False,
				"enabled_providers": ["claude", "gemini", "gpt"],
				"quota_thresholds": {"warn_below_pct": 20, "block_below_pct": 5, "skip_exhausted": True},
			}, gf)
		hook_in = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "master-pq"})
		r_hook = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
			input=hook_in, cwd=self.proj, env=env_c, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r_hook.returncode, 0, r_hook.stderr)
		self.assertIn("QUOTA SKIP", r_hook.stdout)
		self.assertIn("claude (1% weekly left)", r_hook.stdout)
		self.assertIn("QUOTA LOW WARNING", r_hook.stdout)
		self.assertIn("gemini (12% daily left)", r_hook.stdout)

		# 5. Dashboard POST /api/provider-quota & thresholds persistence
		sock = socket.socket()
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
		sock.close()
		srv = subprocess.Popen(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(port)],
			cwd=self.proj, env=env_c, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		)
		try:
			for _ in range(30):
				try:
					urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server-id", timeout=1).read()
					break
				except Exception:
					time.sleep(0.1)

			def post_json(path, payload):
				"""POST PAYLOAD as JSON to PATH on the local test server and return (status, decoded body)."""
				req = urllib.request.Request(
					f"http://127.0.0.1:{port}{path}",
					data=json.dumps(payload).encode("utf-8"),
					headers={"Content-Type": "application/json"},
					method="POST",
				)
				with urllib.request.urlopen(req, timeout=20 if os.name == "nt" else 5) as resp:
					return resp.status, json.loads(resp.read().decode("utf-8"))

			with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=15 if os.name == "nt" else 3) as resp:
				html_page = resp.read().decode("utf-8")
				self.assertIn("Session Master Kit", html_page)
				self.assertIn('data-panel-id="general-settings"', html_page)
				self.assertIn("Providers Settings", html_page)
				self.assertNotIn('data-panel-id="used-quotas"', html_page)
				self.assertNotIn('data-panel-id="providers"', html_page)
				self.assertIn("gs-by-prov-table", html_page)
				self.assertIn("99% used", html_page)

			code, body = post_json("/api/general-settings", {
				"quota_thresholds": {"warn_below_pct": 25, "block_below_pct": 10, "skip_exhausted": True},
			})
			self.assertEqual(code, 200)
			self.assertEqual(body["general_settings"]["quota_thresholds"]["warn_below_pct"], 25.0)
			self.assertEqual(body["general_settings"]["quota_thresholds"]["block_below_pct"], 10.0)

			code, body = post_json("/api/provider-quota", {"provider": "claude", "clear": True})
			self.assertEqual(code, 200)
			claude_cat = [c for c in body["general_settings"]["providers_catalog"] if c["id"] == "claude"][0]
			self.assertFalse(claude_cat["quota"]["has_override"])
		finally:
			stop_dashboard(srv)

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

	def test_sqlite_panel_and_metrics(self):
		"""SQLite panel discovers state DBs, reports size/rows/PRAGMAs, and aggregates recorded query timings."""
		import socket, sqlite3, urllib.request
		rag_dir = os.path.join(self.state, "rag")
		os.makedirs(rag_dir, exist_ok=True)
		db_file = os.path.join(rag_dir, "docs.sqlite")
		c = sqlite3.connect(db_file)
		c.execute("PRAGMA journal_mode=WAL")
		c.execute("CREATE TABLE files(path TEXT PRIMARY KEY, mtime REAL, size INT)")
		c.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, path TEXT, heading TEXT, text TEXT)")
		c.execute("CREATE INDEX chunks_path ON chunks(path)")
		c.execute("INSERT INTO files VALUES ('docs/a.md', 1.0, 100)")
		c.execute("INSERT INTO chunks VALUES (1, 'docs/a.md', 'Intro', 'hello world')")
		c.execute("INSERT INTO chunks VALUES (2, 'docs/a.md', 'Details', 'more text')")
		c.commit()
		c.close()

		# Run doc-search stats against this project so it logs a real timing row
		env = dict(self.env)
		r = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "doc-search.py"), "stats"],
			cwd=self.proj, env=env, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r.returncode, 0, r.stderr)
		metrics_path = os.path.join(self.state, "sqlite-metrics.jsonl")
		self.assertTrue(os.path.exists(metrics_path))
		rag_probe_dir = os.path.join(self.tmp, "rag-probe")
		env_probe = dict(env)
		env_probe["CLAUDE_RAG_DIR"] = os.path.realpath(rag_probe_dir)
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		with open(os.path.join(self.proj, "docs", "rag-cache-probe.md"), "w", encoding="utf-8") as fixture:
			fixture.write("# RAG Cache Probe\n\nThis fixture contains docragprobeunique for retrieval metrics.\n")
		with open(os.path.join(self.proj, "session-master-kit", "rag_cache_probe.py"), "w", encoding="utf-8") as fixture:
			fixture.write("def RagCacheProbeMarker():\n    return 'code rag probe'\n")
		for script in ("doc-search.py", "code-search.py"):
			r = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, script), "index", "--root", os.path.realpath(self.proj), "--force-root"],
				cwd=self.proj, env=env_probe, capture_output=True, text=True, timeout=20,
			)
			self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
		for script, queries in (
			("doc-search.py", ("docragprobeunique", "docmissprobeunique")),
			("code-search.py", ("RagCacheProbeMarker", "Zqxjvkwpmzz913847")),
		):
			for query in queries:
				r = subprocess.run(
					[sys.executable, "-I", os.path.join(self.kit, script), "q", query],
					cwd=self.proj, env=env_probe, capture_output=True, text=True, timeout=20,
				)
				self.assertIn(r.returncode, (0, 1), r.stderr + r.stdout)  # 1 = nothing found
		with open(metrics_path, encoding="utf-8") as mf:
			metric_rows = [json.loads(line) for line in mf if line.strip()]
		for tool in ("doc-search", "code-search"):
			search_rows = [row for row in metric_rows if row.get("tool") == tool and row.get("op") == "q"]
			self.assertEqual([row.get("result_count") for row in search_rows[-2:]][1], 0)
			self.assertGreater(search_rows[-2]["result_count"], 0)
			self.assertNotIn("query", search_rows[-2])
			self.assertNotIn("text", search_rows[-2])

		sock = socket.socket()
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
		sock.close()
		srv = subprocess.Popen(
				[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(port)],
				cwd=self.proj, env=env_probe, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		)
		try:
			# Poll only the cheap identity endpoint. Retrying expensive cold snapshots
			# every two seconds amplifies contention on slower hosted macOS runners.
			base = f"http://127.0.0.1:{port}"
			deadline = time.monotonic() + 30
			while True:
				if srv.poll() is not None:
					self.fail(f"Dashboard exited with {srv.returncode}: {srv.communicate()[1][-1000:]}")
				try:
					with urllib.request.urlopen(base + "/api/server-id", timeout=2) as resp:
						resp.read()
					break
				except urllib.error.HTTPError:
					raise
				except OSError:
					if time.monotonic() >= deadline:
						raise
					time.sleep(0.1)
			with urllib.request.urlopen(base + "/api/snapshot", timeout=30) as resp:
				snap = json.load(resp)
			sq = snap.get("sqlite") or {}
			self.assertGreaterEqual(sq.get("db_count", 0), 1)
			self.assertGreater(sq.get("total_bytes", 0), 0)
			self.assertGreaterEqual(sq.get("total_rows", 0), 3)
			self.assertGreaterEqual(sq.get("total_queries", 0), 3)
			self.assertIsNotNone(sq.get("avg_query_ms"))
			self.assertIsNotNone(sq.get("p95_query_ms"))
			rag_reads = sq.get("rag_reads") or {}
			self.assertEqual(rag_reads["doc-search"]["read_count"], 2)
			self.assertEqual(rag_reads["doc-search"]["matched_reads"], 1)
			self.assertEqual(rag_reads["doc-search"]["empty_reads"], 1)
			self.assertEqual(rag_reads["doc-search"]["yield_pct"], 50.0)
			self.assertEqual(rag_reads["code-search"]["read_count"], 2)
			self.assertEqual(rag_reads["code-search"]["matched_reads"], 1)
			self.assertEqual(rag_reads["code-search"]["empty_reads"], 1)
			self.assertGreater(sq.get("recorded_metric_rows", 0), 0)
			docs_db = [d for d in (sq.get("dbs") or []) if d.get("name") == "rag/docs.sqlite"][0]
			self.assertEqual(docs_db["table_count"], 2)
			self.assertEqual(docs_db["total_rows"], 3)
			self.assertEqual(docs_db["journal_mode"], "wal")
			self.assertGreaterEqual(docs_db["query_count"], 1)
			self.assertIsNotNone(docs_db["probe_ms"])

			with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=30) as resp:
				html_page = resp.read().decode("utf-8")
				self.assertIn('data-panel-id="sqlite"', html_page)
				self.assertIn("rag/docs.sqlite", html_page)
				self.assertIn("openSqliteDb", html_page)
				self.assertIn("RAG read yield", html_page)
				self.assertIn("Index reuse and freshness", html_page)
				self.assertIn("P95 command", html_page)
				self.assertIn("Docs RAG", html_page)
				self.assertIn("Code RAG", html_page)
				self.assertIn("50.0%", html_page)
				self.assertIn("not SQLite's internal page-cache hit rate", html_page)
		finally:
			stop_dashboard(srv)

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
		r_st = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "status", "--json"],
			cwd=self.proj, env=env_t, capture_output=True, text=True, timeout=10,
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
			cwd=self.proj, env=env_t, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r_st2.returncode, 0, r_st2.stderr + r_st2.stdout)
		gq2 = json.loads(r_st2.stdout)["gemini"]
		self.assertNotEqual(gq2["status"], "exhausted")
		self.assertIn("Last 429 reset", gq2["recovered_note"])

	def test_provider_task_rules_and_delegation_instructions(self):
		"""Provider instructions remain active while legacy activity filters are ignored."""
		import socket, urllib.request, urllib.error
		self.assertEqual(self.run_kit("master.py", "claim", "master-routing").returncode, 0)
		self.set_master_provider("claude")  # This test routes to GPT as a non-master provider, independent of the host running the suite.

		sock = socket.socket()
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
		sock.close()

		srv = subprocess.Popen(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(port)],
			cwd=self.proj, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		)
		try:
			snap = None
			for _ in range(40):
				try:
					with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=2) as resp:
						if resp.status == 200:
							snap = json.loads(resp.read().decode("utf-8"))
							break
				except Exception:
					time.sleep(0.1)
			self.assertIsNotNone(snap, "dashboard server did not start")

			gs0 = snap["general_settings"]
			self.assertNotIn("activities_catalog", gs0)
			self.assertEqual(gs0["provider_rules"], {})
			self.assertEqual({pid: gs0["default_provider_rules"][pid]["complexity"] for pid in ("ollama", "gpt", "claude")}, {"ollama": "very_low", "gpt": "high", "claude": "very_high"})
			self.assertEqual(gs0["complexity_levels"][0], {"id": "very_low", "label": "Very Low"})
			self.assertEqual(gs0["delegation_instructions"], "")

			def _post_gs(body):
				"""POST BODY as JSON to the general-settings endpoint of the local test server."""
				req = urllib.request.Request(
					f"http://127.0.0.1:{port}/api/general-settings",
					data=json.dumps(body).encode("utf-8"),
					headers={"Content-Type": "application/json"},
					method="POST",
				)
				with urllib.request.urlopen(req, timeout=20 if os.name == "nt" else 5) as resp:
					return resp.status, json.loads(resp.read().decode("utf-8"))

			# Older clients may still submit activity lists. They do not constrain providers.
			st, res = _post_gs({
				"enabled_providers": ["claude", "gpt", "gemini"],
				"follow_master_only": False,
				"provider_rules": {
					"gpt": {
						"activities": ["editing", "compile/test runs", "code review"],
						"instructions": "Use for backend coding and unit tests.",
						"complexity": "Very Low",
					},
					"gemini": {
						"activities": ["reading docs", "image work"],
						"instructions": "Use for large doc reads and images.",
					},
				},
				"delegation_instructions": "Prefer light models for quick lookups.",
			})
			self.assertEqual(st, 200)
			self.assertTrue(res["ok"])
			gs1 = res["general_settings"]
			self.assertNotIn("activities", gs1["provider_rules"]["gpt"])
			self.assertEqual(gs1["provider_rules"]["gpt"]["instructions"], "Use for backend coding and unit tests.")
			self.assertEqual(gs1["provider_rules"]["gpt"]["complexity"], "very_low")
			self.assertNotIn("activities_catalog", gs1)
			self.assertEqual(gs1["delegation_instructions"], "Prefer light models for quick lookups.")

			# Render the Rules and Model Tiers buttons without the legacy Tasks selector.
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
				page = resp.read().decode("utf-8")
			self.assertIn("data-gs-rules-button='gpt'", page)
			self.assertIn("data-gs-tiers-prov='gpt'", page)
			self.assertNotIn("data-gs-tasks-prov", page)
			self.assertNotIn("smk-pr-acts", page)
			self.assertNotIn("Add custom activity", page)
			self.assertIn("Use for backend coding and unit tests.", page)
			self.assertIn("gs-cplx-chip", page)
			self.assertIn("Complexity: Very Low", page)
			self.assertIn('id="smk-pt-complexity"', page)
			self.assertIn("Prefer light models for quick lookups.", page)

			# Partial update for gemini preserves gpt rules untouched
			st2, res2 = _post_gs({
				"provider_rules": {
					"gemini": {"activities": ["web"], "instructions": "", "complexity": ""},
				},
			})
			self.assertEqual(st2, 200)
			gs2 = res2["general_settings"]
			self.assertEqual(gs2["provider_rules"]["gpt"], gs1["provider_rules"]["gpt"])
			self.assertNotIn("gemini", gs2["provider_rules"])

			# main-context-hook surfaces PROVIDER POLICY + cli hint + PROVIDER ROUTING + DELEGATION INSTRUCTIONS
			hook_in = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s-route"})
			r_hook = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_hook.returncode, 0, r_hook.stderr)
			self.assertIn("PROVIDER POLICY (multi-provider enabled)", r_hook.stdout)
			self.assertIn("codex exec", r_hook.stdout)
			self.assertIn("PROVIDER ROUTING:", r_hook.stdout)
			self.assertIn("gpt -> instructions: Use for backend coding and unit tests.; complexity: very low", r_hook.stdout)
			self.assertNotIn("gemini -> activities: web", r_hook.stdout)
			self.assertIn("DELEGATION INSTRUCTIONS: Prefer light models for quick lookups.", r_hook.stdout)

			# Clearing gemini rules via null preserves gpt
			st3, res3 = _post_gs({"provider_rules": {"gemini": None}})
			self.assertEqual(st3, 200)
			self.assertNotIn("gemini", res3["general_settings"]["provider_rules"])
			self.assertIn("gpt", res3["general_settings"]["provider_rules"])

			# Invalid provider in provider_rules -> 400
			bad_req = urllib.request.Request(
				f"http://127.0.0.1:{port}/api/general-settings",
				data=json.dumps({"provider_rules": {"unknown_prov": {"activities": ["editing"]}}}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with self.assertRaises(urllib.error.HTTPError) as herr:
				urllib.request.urlopen(bad_req, timeout=5)
			self.assertEqual(herr.exception.code, 400)
			bad_complexity_req = urllib.request.Request(
				f"http://127.0.0.1:{port}/api/general-settings",
				data=json.dumps({"provider_rules": {"gpt": {"complexity": "extreme"}}}).encode("utf-8"),
				headers={"Content-Type": "application/json"}, method="POST",
			)
			with self.assertRaises(urllib.error.HTTPError) as herr:
				urllib.request.urlopen(bad_complexity_req, timeout=5)
			self.assertEqual(herr.exception.code, 400)

			# Reset to master-only + clear delegation instructions -> no PROVIDER POLICY / ROUTING / DELEGATION INSTRUCTIONS
			st4, _ = _post_gs({"follow_master_only": True, "delegation_instructions": ""})
			self.assertEqual(st4, 200)
			r_hook2 = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_hook2.returncode, 0, r_hook2.stderr)
			self.assertNotIn("PROVIDER POLICY", r_hook2.stdout)
			self.assertNotIn("PROVIDER ROUTING", r_hook2.stdout)
			self.assertNotIn("DELEGATION INSTRUCTIONS", r_hook2.stdout)
		finally:
			stop_dashboard(srv)

	def test_dashboard_tasks_show_completed_model_and_tokens(self):
		"""Completed and open tasks surface completing model name & used tokens (ledger exact + session-stats fallback)."""
		self.assertEqual(self.run_kit("master.py", "claim", "master-a1b2c3d4", env_extra={"SESSION_MASTER_SESSION_ID": "a1b2c3d4-1111-2222-3333-444455556666"}).returncode, 0)
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		stats_path = os.path.join(self.state, "session-stats.jsonl")
		with open(stats_path, "w", encoding="utf-8") as sf:
			sf.write(json.dumps({
				"file": "/tmp/master-sess.jsonl",
				"session": "a1b2c3d4-1111-2222-3333-444455556666",
				"kind": "session",
				"provider": "gemini",
				"model": "gemini-4-neon-high",
				"start": "2026-12-11T18:00",
				"duration_s": 120,
				"input": 200000,
				"cache_read": 800000,
				"cache_creation": 0,
				"output": 25000,
				"fresh": 200000,
				"total_in": 1000000,
			}) + "\n")

		# T1: explicit sub-agent tokens & model recorded via agent-done --task 1
		self.assertEqual(self.run_kit("master.py", "t-add", "--title", "Refactor queue", "Update queue").returncode, 0)
		r_ad = self.run_kit("master.py", "agent-done", "coder-gpt", "--tokens", "120000", "--model", "gpt-5", "--kind", "code", "--task", "1")
		self.assertEqual(r_ad.returncode, 0, r_ad.stderr)
		self.assertEqual(self.run_kit("master.py", "t-done", "1", "Refactored queue").returncode, 0)

		# T2: completed directly by master session (no explicit t-tokens; falls back to matched session-stats)
		self.assertEqual(self.run_kit("master.py", "t-add", "--title", "Add docs", "Document queue").returncode, 0)
		self.assertEqual(self.run_kit("master.py", "t-done", "2", "Documented queue").returncode, 0)

		# Verify t-done stamped model & provider onto ledger done events
		with open(os.path.join(self.proj, "docs", "ledger.jsonl"), encoding="utf-8") as lf:
			done_evs = [json.loads(line) for line in lf if line.strip()]
		done_by_id = {ev["id"]: ev for ev in done_evs if ev.get("kind") == "t" and ev.get("event") == "done"}
		self.assertEqual(done_by_id[2].get("model"), "gemini-4-neon-high")
		self.assertEqual(done_by_id[2].get("provider"), "gemini")

		# Snapshot JSON exposes model + tokens for both T1 (ledger exact) and T2 (session-share)
		r_js = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--json"],
			cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=15,
		)
		self.assertEqual(r_js.returncode, 0, r_js.stderr + r_js.stdout)
		snap = json.loads(r_js.stdout)
		done_map = {t["id"]: t for t in snap["recent_done_tasks"]}

		t1 = done_map[1]
		self.assertEqual(t1["tokens_source"], "ledger")
		self.assertEqual(t1["tokens_total"], 120000)
		self.assertIn("gpt-5", t1["tokens_models"])
		self.assertEqual(t1["completed_model"], "gpt-5")
		self.assertEqual(t1["completed_provider"], "gpt")
		self.assertEqual(t1["completed_by"], "agent")  # T84: sub-agent, not the master that ran t-done

		t2 = done_map[2]
		self.assertEqual(t2["completed_model"], "gemini-4-neon-high")
		self.assertEqual(t2["completed_provider"], "gemini")
		self.assertEqual(t2["completed_by"], "master")  # no linked agent -> master model, labeled master
		self.assertEqual(t2["tokens_source"], "session-share")
		self.assertEqual(t2["tokens_session_tasks"], 2)
		self.assertEqual(t2["tokens_total"], (1000000 + 25000) // 2)
		self.assertEqual(t2["tokens_fresh"], 100000)
		self.assertGreater(t2["tokens_est_usd"], 0.0)

		# Rendered HTML includes model pill & token chips
		html_out = os.path.join(self.tmp, "dash-tasks.html")
		r_html = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--once", "--html", html_out],
			cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=15,
		)
		self.assertEqual(r_html.returncode, 0, r_html.stderr + r_html.stdout)
		with open(html_out, encoding="utf-8") as hf:
			page = hf.read()
		self.assertIn("pill-model", page)
		self.assertIn("gemini-4-neon-high", page)
		self.assertIn("120k tok", page)
		self.assertIn("~512k tok", page)

	def test_new_task_provider_model_override_and_default_provider_rules(self):
		"""New Task dialog/API accepts optional provider/model override; General Settings applies sensible default provider rules."""
		import socket, urllib.request, urllib.error
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		self.assertEqual(self.run_kit("master.py", "claim", "master-ov").returncode, 0)
		self.set_master_provider("claude")  # Exercise GPT defaults even when the suite itself runs under Codex.

		sock = socket.socket()
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
		sock.close()

		srv = subprocess.Popen(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(port)],
			cwd=self.proj, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		)
		try:
			for _ in range(40):
				try:
					with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server-id", timeout=2) as resp:
						if resp.status == 200:
							break
				except Exception:
					time.sleep(0.1)

			def _post(path, body):
				"""POST BODY as JSON to PATH on the local test server and return (status, decoded body)."""
				req = urllib.request.Request(
					f"http://127.0.0.1:{port}{path}",
					data=json.dumps(body).encode("utf-8"),
					headers={"Content-Type": "application/json"},
					method="POST",
				)
				with urllib.request.urlopen(req, timeout=20 if os.name == "nt" else 5) as resp:
					return resp.status, json.loads(resp.read().decode("utf-8"))

			# 1. Sensible default rules via apply_default_rules
			st, gs_res = _post("/api/general-settings", {
				"enabled_providers": ["claude", "gpt", "ollama"],
				"follow_master_only": False,
				"apply_default_rules": True,
			})
			self.assertEqual(st, 200)
			rules = gs_res["general_settings"]["provider_rules"]
			self.assertIn("gpt", rules)
			self.assertIn("ollama", rules)
			self.assertNotIn("activities", rules["gpt"])
			self.assertNotIn("activities", rules["ollama"])
			self.assertTrue(rules["gpt"]["instructions"])
			self.assertTrue(rules["ollama"]["instructions"])
			self.assertEqual(rules["gpt"]["complexity"], "high")
			self.assertEqual(rules["ollama"]["complexity"], "very_low")

			# Custom rule preserved when apply_default_rules is passed as a list for another provider
			st_c, _ = _post("/api/general-settings", {
				"provider_rules": {"gpt": {"activities": ["compile/test runs"], "instructions": "Custom GPT rule"}},
			})
			self.assertEqual(st_c, 200)
			st_l, gs_l = _post("/api/general-settings", {
				"enabled_providers": ["claude", "gpt", "ollama", "gemini"],
				"follow_master_only": False,
				"apply_default_rules": ["gpt", "gemini"],
			})
			self.assertEqual(st_l, 200)
			self.assertEqual(gs_l["general_settings"]["provider_rules"]["gpt"]["instructions"], "Custom GPT rule")
			self.assertIn("gemini", gs_l["general_settings"]["provider_rules"])

			# 2. Submit task with explicit provider & model override
			st_t, t_res = _post("/api/t-add", {
				"title": "Write Kafka retry test",
				"description": "Cover DLQ behavior",
				"importance": "high",
				"provider": "gpt",
				"model": "gpt-5",
			})
			self.assertEqual(st_t, 200)
			self.assertEqual(t_res["provider_override"], "gpt")
			self.assertEqual(t_res["model_override"], "gpt-5")

			# Invalid provider rejected with 400
			bad_req = urllib.request.Request(
				f"http://127.0.0.1:{port}/api/t-add",
				data=json.dumps({"title": "Bad prov", "provider": "nonexistent"}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with self.assertRaises(urllib.error.HTTPError) as herr:
				urllib.request.urlopen(bad_req, timeout=5)
			self.assertEqual(herr.exception.code, 400)

			# Snapshot & HTML expose override pill and New Task dropdown controls
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=5) as resp:
				snap = json.loads(resp.read().decode("utf-8"))
			t1 = [t for t in snap["tasks_detail"] if t["id"] == 1][0]
			self.assertEqual(t1["override_provider"], "gpt")
			self.assertEqual(t1["override_model"], "gpt-5")

			with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
				page = resp.read().decode("utf-8")
			self.assertIn("Override: gpt / gpt-5", page)
			self.assertIn("smk-t-prov", page)
			self.assertIn("smk-t-model", page)
			self.assertIn("smk-gs-defaults", page)

			# Starting the task includes override in master inbox message
			st_s, _ = _post("/api/t-start", {"id": 1})
			self.assertEqual(st_s, 200)
			inbox_r = self.run_kit("master.py", "inbox")
			self.assertIn("provider_override=gpt", inbox_r.stdout)
			self.assertIn("model_override=gpt-5", inbox_r.stdout)
		finally:
			stop_dashboard(srv)

	def test_local_ollama_unavailable_models_hidden_and_blocked(self):
		"""Unavailable local Ollama models are hidden in Providers Settings, excluded from hook, and blocked on t-add."""
		import socket, urllib.request, urllib.error
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		self.assertEqual(self.run_kit("master.py", "claim", "master-loc").returncode, 0)

		env_one = dict(self.env)
		env_one["SESSION_MASTER_OLLAMA_MODELS"] = "qwen2.5-coder:7b"

		sock = socket.socket()
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
		sock.close()

		srv = subprocess.Popen(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(port)],
			cwd=self.proj, env=env_one, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		)
		try:
			for _ in range(40):
				try:
					with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server-id", timeout=2) as resp:
						if resp.status == 200:
							break
				except Exception:
					time.sleep(0.1)

			def _post(path, body):
				"""POST BODY as JSON to PATH on the local test server and return (status, decoded body)."""
				req = urllib.request.Request(
					f"http://127.0.0.1:{port}{path}",
					data=json.dumps(body).encode("utf-8"),
					headers={"Content-Type": "application/json"},
					method="POST",
				)
				with urllib.request.urlopen(req, timeout=20 if os.name == "nt" else 5) as resp:
					return resp.status, json.loads(resp.read().decode("utf-8"))

			st, gs_res = _post("/api/general-settings", {
				"enabled_providers": ["claude", "ollama"],
				"follow_master_only": False,
			})
			self.assertEqual(st, 200)
			oll = [c for c in gs_res["general_settings"]["providers_catalog"] if c["id"] == "ollama"][0]
			self.assertTrue(oll["is_local"])
			self.assertEqual(oll["available_models"], ["qwen2.5-coder:7b"])
			by_name = {m["name"]: m["available"] for m in oll["models_detail"]}
			self.assertTrue(by_name["qwen2.5-coder:7b"])
			self.assertNotIn("qwen2.5-coder:32b", by_name)
			self.assertNotIn("qwen2.5-coder:14b", by_name)

			# Merged Providers Settings lists only installed models and embeds Usage by Provider
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
				page = resp.read().decode("utf-8")
			self.assertIn("Providers Settings", page)
			self.assertNotIn('data-panel-id="used-quotas"', page)
			self.assertNotIn('data-panel-id="providers"', page)
			self.assertIn("gs-by-prov-table", page)
			self.assertIn("gs-model-tag'>qwen2.5-coder:7b</span>", page)
			self.assertNotIn("gs-model-tag'>qwen2.5-coder:32b", page)
			self.assertNotIn("gs-model-tag unavail", page)

			# Hook advertises ONLY installed qwen2.5-coder:7b, never 32b/14b
			hook_in = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s-loc"})
			r_h1 = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=env_one, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_h1.returncode, 0, r_h1.stderr)
			self.assertIn("qwen2.5-coder:7b", r_h1.stdout)
			self.assertNotIn("qwen2.5-coder:32b", r_h1.stdout)
			self.assertNotIn("qwen2.5-coder:14b", r_h1.stdout)

			# New task accepts installed local model, rejects unpulled local model
			st_ok, _ = _post("/api/t-add", {"title": "Local check", "provider": "ollama", "model": "qwen2.5-coder:7b"})
			self.assertEqual(st_ok, 200)
			bad_req = urllib.request.Request(
				f"http://127.0.0.1:{port}/api/t-add",
				data=json.dumps({"title": "Too big", "provider": "ollama", "model": "qwen2.5-coder:32b"}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with self.assertRaises(urllib.error.HTTPError) as herr:
				urllib.request.urlopen(bad_req, timeout=5)
			self.assertEqual(herr.exception.code, 400)

			# When zero local models are installed, hook omits ollama from usable policy & emits LOCAL MODELS UNAVAILABLE
			env_zero = dict(self.env)
			env_zero["SESSION_MASTER_OLLAMA_MODELS"] = ""
			r_h0 = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=env_zero, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_h0.returncode, 0, r_h0.stderr)
			self.assertIn("LOCAL MODELS UNAVAILABLE: ollama", r_h0.stdout)
			self.assertNotIn("cli: `ollama run`", r_h0.stdout)
		finally:
			stop_dashboard(srv)

	def test_gemini_agy_usage_and_claude_seven_day_telemetry(self):
		"""Gemini uses `agy usage --json` (cached) and Claude reads 7d rate_limit_info + resetsAt."""
		import datetime
		now_ts = time.time()

		# 1. Mock `agy` CLI script returning realistic Gemini weekly (4.9%) + 5h (18.6%) quota JSON
		mock_dir = os.path.join(self.tmp, "mock-agy")
		os.makedirs(mock_dir, exist_ok=True)
		counter_file = os.path.join(mock_dir, "calls.txt")
		future_wk = datetime.datetime.fromtimestamp(now_ts + 5 * 86400, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
		future_5h = datetime.datetime.fromtimestamp(now_ts + 7200, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
		payload = {
			"status": "SUCCESS",
			"command": {
				"name": "usage",
				"data": {
					"groups": [
						{
							"name": "Gemini Models",
							"buckets": [
								{"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.04907, "reset_time": future_wk},
								{"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.1858, "reset_time": future_5h},
							],
						},
						{
							"name": "Claude and GPT models",
							"buckets": [
								{"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1.0},
							],
						},
					],
				},
			},
		}
		mock_agy = fake_provider(mock_dir, "agy",
		                         f"with open({counter_file!r}, 'a') as counter: print('x', file=counter)\n"
		                         f"print({json.dumps(payload)!r})\n")

		# 2. Fake Claude transcript from 6 hours ago (>1h!) with seven_day rate_limit_info & future resetsAt
		claude_home = os.path.join(self.tmp, "claude-7d")
		proj_dir = os.path.join(claude_home, "projects", "-tmp-proj")
		os.makedirs(proj_dir, exist_ok=True)
		tr_file = os.path.join(proj_dir, "sess-1.jsonl")
		err_iso = datetime.datetime.fromtimestamp(now_ts - 6 * 3600, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
		reset_ep = int(now_ts + 2 * 86400)
		with open(tr_file, "w", encoding="utf-8") as tf:
			tf.write(json.dumps({
				"type": "assistant",
				"timestamp": err_iso,
				"isApiErrorMessage": True,
				"error": "rate_limit",
				"apiError": "usage_limit_reached",
				"apiErrorParams": {
					"rate_limit_info": {
						"status": "rejected",
						"resetsAt": reset_ep,
						"rateLimitType": "seven_day",
					},
					"plan_limit_line": "You've hit your weekly limit · resets soon",
				},
				"message": {
					"model": "<synthetic>",
					"role": "assistant",
					"usage": {"input_tokens": 0, "output_tokens": 0},
					"content": [{"type": "text", "text": "You've hit your weekly limit · resets soon"}],
				},
			}) + "\n")
		os.utime(tr_file, (now_ts - 6 * 3600, now_ts - 6 * 3600))

		env_q = dict(self.env)
		env_q["AGY_BIN"] = mock_agy
		env_q["CLAUDE_CONFIG_DIR"] = claude_home

		r1 = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "status", "--json"],
			cwd=self.proj, env=env_q, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
		st1 = json.loads(r1.stdout)

		# Gemini reflects authoritative agy usage weekly (4.9% left / 95.1% used) + 5h (18.6% left)
		gq = st1["gemini"]
		self.assertEqual(gq["source"], "agy-usage")
		self.assertEqual(gq["remaining_pct"], 4.9)
		self.assertEqual(gq["window"], "weekly")
		self.assertEqual(gq["status"], "exhausted")
		self.assertEqual(len(gq["windows"]), 2)
		self.assertTrue(gq["resets_at"])

		# Claude reflects 100% used (0% remaining) even 6h later because resetsAt is still in future
		cq = st1["claude"]
		self.assertEqual(cq["source"], "claude-telemetry")
		self.assertEqual(cq["remaining_pct"], 0.0)
		self.assertEqual(cq["window"], "weekly")
		self.assertEqual(cq["status"], "exhausted")
		self.assertTrue(cq["resets_at"])
		self.assertIn("weekly limit", cq["detail"])

		# Second call uses agy disk cache (mock_agy still called only once); --refresh calls it again
		r2 = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "status", "--json"],
			cwd=self.proj, env=env_q, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r2.returncode, 0, r2.stderr)
		with open(counter_file, encoding="utf-8") as cf:
			self.assertEqual(len(cf.read().splitlines()), 1)

		r3 = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "status", "--refresh", "--json"],
			cwd=self.proj, env=env_q, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r3.returncode, 0, r3.stderr)
		with open(counter_file, encoding="utf-8") as cf:
			self.assertEqual(len(cf.read().splitlines()), 2)

		# Newer successful non-synthetic Claude assistant turn clears the exhausted state
		ok_iso = datetime.datetime.fromtimestamp(now_ts - 60, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
		with open(tr_file, "a", encoding="utf-8") as tf:
			tf.write(json.dumps({
				"type": "assistant",
				"timestamp": ok_iso,
				"message": {
					"model": "claude-opus-5-5",
					"role": "assistant",
					"usage": {"input_tokens": 120, "output_tokens": 45},
				},
			}) + "\n")
		r4 = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "status", "--json"],
			cwd=self.proj, env=env_q, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r4.returncode, 0, r4.stderr)
		cq2 = json.loads(r4.stdout)["claude"]
		self.assertNotEqual(cq2["status"], "exhausted")
		self.assertIsNone(cq2["remaining_pct"])

	def test_quota_preference_ranking_deprioritizes_exhausted(self):
		"""Providers/models with higher remaining quota are ranked first; low and exhausted are deprioritized."""
		import socket, urllib.request
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		self.assertEqual(self.run_kit("master.py", "claim", "master-rank").returncode, 0)

		# Record quotas: claude=40% (ok), gpt=85% (ok), gemini=12% (low), cursor=2% (exhausted)
		for prov, pct in (("claude", "40"), ("gpt", "85"), ("gemini", "12"), ("cursor", "2")):
			r = self.run_kit("provider_quota.py", "set", prov, "--remaining-pct", pct, "--window", "weekly")
			self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

		# Configure enabled providers in intentionally reversed order with skip_exhausted=False so exhausted stays visible at the end
		with open(os.path.join(self.state, "general-settings.json"), "w", encoding="utf-8") as gf:
			json.dump({
				"follow_master_only": False,
				"enabled_providers": ["cursor", "gemini", "claude", "gpt", "ollama"],
				"quota_thresholds": {"warn_below_pct": 20, "block_below_pct": 5, "skip_exhausted": False},
			}, gf)

		env_r = dict(self.env)
		env_r["SESSION_MASTER_OLLAMA_MODELS"] = "qwen2.5-coder:7b"

		# 1. check_delegation returns ranked_providers ordered: ollama(local/100) > gpt(85) > claude(40) > gemini(12 low) > cursor(2 exhausted)
		r_chk = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "provider_quota.py"), "check", "cursor", "--json"],
			cwd=self.proj, env=env_r, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r_chk.returncode, 0, r_chk.stderr + r_chk.stdout)
		chk = json.loads(r_chk.stdout)
		self.assertEqual(chk["ranked_providers"], ["ollama", "gpt", "claude", "gemini", "cursor"])
		self.assertEqual(chk["alternatives"][:3], ["ollama", "gpt", "claude"])

		# 2. main-context-hook emits PROVIDER POLICY ordered by remaining quota, with exhausted provider last
		hook_in = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "master-rank"})
		r_h = subprocess.run(
			[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
			input=hook_in, cwd=self.proj, env=env_r, capture_output=True, text=True, timeout=10,
		)
		self.assertEqual(r_h.returncode, 0, r_h.stderr)
		out = r_h.stdout
		self.assertIn("prefer providers/models with remaining quota", out)
		pol_line = [ln for ln in out.splitlines() if "PROVIDER POLICY" in ln][0]
		self.assertLess(pol_line.index("ollama ("), pol_line.index("gpt ("))
		self.assertLess(pol_line.index("gpt ("), pol_line.index("claude ("))
		self.assertLess(pol_line.index("claude ("), pol_line.index("gemini ("))
		self.assertLess(pol_line.index("gemini ("), pol_line.index("cursor ("))
		self.assertIn("2% left, exhausted", pol_line)

		# 3. Dashboard providers_catalog orders enabled providers by remaining quota, deprioritizing exhausted cursor
		sock = socket.socket()
		sock.bind(("127.0.0.1", 0))
		port = sock.getsockname()[1]
		sock.close()
		srv = subprocess.Popen(
			[sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--port", str(port)],
			cwd=self.proj, env=env_r, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		)
		try:
			snap = None
			for _ in range(40):
				try:
					with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=2) as resp:
						if resp.status == 200:
							snap = json.loads(resp.read().decode("utf-8"))
							break
				except Exception:
					time.sleep(0.1)
			self.assertIsNotNone(snap)
			enabled_order = [c["id"] for c in snap["general_settings"]["providers_catalog"] if c["enabled"]]
			self.assertEqual(enabled_order, ["ollama", "gpt", "claude", "gemini", "cursor"])
		finally:
			stop_dashboard(srv)


if __name__ == "__main__":
	unittest.main()
