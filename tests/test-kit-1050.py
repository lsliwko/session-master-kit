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

REPO_ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KIT_SRC = os.path.join(REPO_ROOT, "session-master-kit")
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]


class TestV1050Enhancements(unittest.TestCase):
	def setUp(self):
		self.tmp = tempfile.mkdtemp(prefix="smk1050_")
		self.proj = os.path.join(self.tmp, "proj")
		os.makedirs(self.proj)
		self.state = os.path.join(self.tmp, "state")
		r = subprocess.run([sys.executable, "-I", os.path.join(KIT_SRC, "master.py"), "install", self.proj],
		                   capture_output=True, text=True, timeout=30)
		self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
		self.kit = os.path.join(self.proj, "session-master-kit")
		self.env = os.environ.copy()
		for k in ("MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "CLAUDE_PROJECT_DIR", "SESSION_MASTER_PROJECT_DIR", "CLAUDE_TRANSCRIPTS_DIR"):
			self.env.pop(k, None)
		self.env["SESSION_MASTER_DIR"] = self.state
		self.env["CLAUDE_MASTER_DIR"] = self.state
		self.env["SESSION_MASTER_PID"] = str(os.getpid())
		self.env["CLAUDE_SESSION_PID"] = str(os.getpid())
		self.env["MASTER_NO_STATS"] = "1"
		self.env["MASTER_NO_CAFFEINE"] = "1"

	def tearDown(self):
		shutil.rmtree(self.tmp, ignore_errors=True)

	def run_kit(self, script, *args, inp=None, env_extra=None):
		env = dict(self.env)
		if env_extra:
			env.update(env_extra)
		return subprocess.run([sys.executable, "-I", os.path.join(self.kit, script), *args],
		                      input=inp, text=True, capture_output=True, cwd=self.proj, env=env, timeout=30)

	def test_reread_guard_hook(self):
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
		with open(os.path.join(self.kit, "session-master.json"), "w", encoding="utf-8") as f:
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
		with open(os.path.join(self.kit, "session-master.json"), "w", encoding="utf-8") as f:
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

	def test_task_progress_plugin_and_clickable_question_details(self):
		# Install bundled task_progress plugin into the temp project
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
			sf.write(json.dumps({
				"file": "subagents/gdrive-worker.jsonl",
				"provider": "gemini",
				"kind": "agent:gdrive-worker:flash",
				"model": "gemini-2.5-flash",
				"start": time.strftime("%Y-%m-%dT%H:%M", time.gmtime()),
				"requests": 8,
				"input": 22000,
				"output": 8000,
				"total_in": 95000,
				"fresh": 30000,
				"cache_read": 65000,
				"last_context": 88000,
				"peak_context": 92000,
			}) + "\n")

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
		sub_ctxs = snap["context"]["subagents"]
		self.assertTrue(any("gdrive-worker" in s["name"] and s["last_tokens"] == 88000 for s in sub_ctxs), sub_ctxs)

		dash_html = self.run_kit("master.py", "dashboard", "--once")
		self.assertEqual(dash_html.returncode, 0, dash_html.stderr)
		self.assertIn("data-kind='task'", dash_html.stdout)
		self.assertIn("data-kind='question'", dash_html.stdout)
		self.assertIn("imp-critical", dash_html.stdout)
		self.assertIn("gdrive-agent", dash_html.stdout)
		self.assertIn("gdrive-worker", dash_html.stdout)
		self.assertIn("Subagents (", dash_html.stdout)
		self.assertEqual(len(snap["hourly_tokens_24h"]), 24)
		self.assertGreater(sum(b["input"] + b["output"] for b in snap["hourly_tokens_24h"]), 0)
		self.assertIn("gemini", snap["hourly_tokens_24h_by_provider"])
		self.assertGreater(sum(b["input"] for b in snap["hourly_tokens_24h_by_provider"]["gemini"]), 0)
		self.assertIn("Token Usage (Last 24h)", dash_html.stdout)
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
		self.assertIn('data-panel-id="chart-24h" draggable="true"', dash_html.stdout)
		self.assertNotIn("closest(':scope", dash_html.stdout)

	def test_dashboard_answer_question_endpoint(self):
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
					urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=1).read()
					break
				except Exception:
					time.sleep(0.1)
			req = urllib.request.Request(
				url,
				data=json.dumps({"id": 1, "answer": "(a) 10m"}).encode("utf-8"),
				headers={"Content-Type": "application/json"},
				method="POST",
			)
			with urllib.request.urlopen(req, timeout=5) as resp:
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
			srv.terminate()
			try:
				srv.wait(timeout=5)
			except Exception:
				srv.kill()

	def test_t_done_auto_size(self):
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


if __name__ == "__main__":
	unittest.main()
