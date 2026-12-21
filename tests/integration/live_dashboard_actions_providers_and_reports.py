"""Live scenarios for test-kit-provider-context-mailbox-and-file-locks.py. Run via integration/run.py."""
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-provider-context-mailbox-and-file-locks")
REPO_ROOT = base.REPO_ROOT
fake_provider = base.fake_provider
json = base.json
shutil = base.shutil
stop_dashboard = base.stop_dashboard
subprocess = base.subprocess
time = base.time
v2_action = base.v2_action
v2_call = base.v2_call
v2_data = base.v2_data


class TestV1050Enhancements(base.TestV1050Enhancements):
	"""Test dashboard actions, provider settings, reports and concurrent writes in an installed kit."""
	def test_dashboard_answer_question_endpoint(self):
		"""POST /api/v2/questions/1/answer answers the question: the panel is empty and the answer is in the questions file."""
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
			for _ in range(30):
				try:
					urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server-id", timeout=1).read()
					break
				except Exception:
					time.sleep(0.1)
			status, body = v2_call(port, "POST", "/questions/1/answer", {"answer": "(a) 10m"}, timeout=20 if os.name == "nt" else 5)
			self.assertEqual(status, 200)
			self.assertTrue(body["ok"])
			self.assertEqual(len(v2_data(port, "/panels/questions")["open"]), 0)
			with open(os.path.join(self.proj, "docs", "open-questions.md"), encoding="utf-8") as qf:
				qmd = qf.read()
				self.assertIn("(a) 10m", qmd)
		finally:
			stop_dashboard(srv)

	def test_dashboard_add_task_endpoint_and_master_inbox(self):
		"""POST /api/v2/tasks creates a task and routes it to the master inbox; closing, settings and the policy hook follow."""
		import socket, urllib.request, urllib.error
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		self.assertEqual(self.run_kit("master.py", "claim", "master-t").returncode, 0)
		receipt = self.run_kit("master.py", "inbox")
		self.assertEqual(receipt.returncode, 0, receipt.stderr)
		self.assertIn("master-hooks", receipt.stdout)
		self.assertEqual(self.run_kit("master.py", "ack", "1").returncode, 0)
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

			# Empty title must be refused (422)
			self.assertEqual(v2_call(port, "POST", "/tasks", {"title": "   "}, timeout=5)[0], 422)

			# Valid task submission creates T1 and routes to master inbox
			status, body = v2_call(port, "POST", "/tasks", {
				"title": "Add Redis cache",
				"description": "Cache search results with 5m TTL; decide key schema",
				"importance": "high",
				"category": "code",
			}, timeout=20 if os.name == "nt" else 5)
			self.assertEqual(status, 201)
			self.assertTrue(body["ok"])
			self.assertEqual(body["data"]["task_id"], 1)
			self.assertEqual(body["data"]["inbox_post"], 2)
			self.assertEqual(body["data"]["master"], "master-t")

			# The panels reflect the open task and the unread inbox count
			self.assertEqual(len(v2_data(port, "/panels/tasks", timeout=15 if os.name == "nt" else 3)["open"]), 1)
			self.assertEqual(v2_data(port, "/panels/context")["master"]["inbox_unread"], 1)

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
			self.assertEqual(self.run_kit("master.py", "ack", str(body["data"]["inbox_post"])).returncode, 0)
			r_hook2 = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_hook2.returncode, 0, r_hook2.stderr)
			self.assertNotIn("MASTER INBOX:", r_hook2.stdout)

			# Add a question, then close both task and question via the POST endpoints
			self.assertEqual(self.run_kit("master.py", "q-add", "--title", "Use TLS?", "--default", "Yes", "Enable TLS?").returncode, 0)
			deadline = time.monotonic() + 10
			while True:
				ids = [q["id"] for q in v2_data(port, "/panels/questions")["open"]]
				if ids or time.monotonic() >= deadline:
					break
				time.sleep(0.1)
			self.assertEqual(ids, [1])

			status, cbody = v2_call(port, "POST", "/tasks/1/close", {"outcome": "cancelled", "result": "No longer needed"})
			self.assertEqual(status, 200)
			self.assertTrue(cbody["ok"])

			status, qbody = v2_call(port, "POST", "/questions/1/close", {"reason": "Dismissed by user"}, timeout=5)
			self.assertEqual(status, 200)
			self.assertTrue(qbody["ok"])

			self.assertEqual(len(v2_data(port, "/panels/tasks", timeout=3)["open"]), 0)
			self.assertEqual(len(v2_data(port, "/panels/questions")["open"]), 0)
			self.assertEqual(len(v2_data(port, "/panels/tasks")["recent_done"]), 1)

			# General Settings: default = master provider only; selecting >1 provider enables cross-provider models
			gs0 = v2_data(port, "/panels/providers")["settings"]
			self.assertTrue(gs0["follow_master_only"])
			self.assertFalse(gs0["cross_provider_allowed"])
			self.assertEqual(gs0["enabled_providers"], [gs0["master_provider"]])

			# Reject empty provider selection
			self.assertEqual(v2_call(port, "PATCH", "/settings", {"enabled_providers": [], "follow_master_only": False}, timeout=5)[0], 422)

			# Enable two providers -> cross_provider_allowed=True & main-context-hook surfaces policy
			status, gs_res = v2_call(port, "PATCH", "/settings", {"enabled_providers": ["claude", "gemini"], "follow_master_only": False}, timeout=5)
			self.assertEqual(status, 200)
			self.assertTrue(gs_res["ok"])
			self.assertTrue(gs_res["data"]["cross_provider_allowed"])
			self.assertEqual(gs_res["data"]["enabled_providers"], ["claude", "gemini"])

			r_hook_pol = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_hook_pol.returncode, 0, r_hook_pol.stderr)
			self.assertIn("PROVIDER POLICY (multi-provider enabled)", r_hook_pol.stdout)
			self.assertIn("claude", r_hook_pol.stdout)
			self.assertIn("gemini", r_hook_pol.stdout)

			# Reset back to default (master provider only)
			status, gs_rst = v2_call(port, "PATCH", "/settings", {"follow_master_only": True}, timeout=5)
			self.assertTrue(gs_rst["data"]["follow_master_only"])
			self.assertFalse(gs_rst["data"]["cross_provider_allowed"])
			r_hook_rst = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			# The session already got the block: only the update line naming the cleared lines follows, no policy text.
			self.assertEqual(json.loads(r_hook_rst.stdout)["hookSpecificOutput"]["additionalContext"],
			                 "PROVIDER UPDATE: PROVIDER POLICY (multi-provider enabled) cleared | PROVIDER ROUTING cleared")
		finally:
			stop_dashboard(srv)

	def test_dashboard_start_and_prioritize_task_endpoints(self):
		"""Check: dashboard start and prioritize task endpoints."""
		import socket, urllib.request
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		# Copy task_progress plugin so importance & in_progress state transitions work end-to-end
		repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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

			# Prioritize ladder: low -> medium -> high -> critical -> already_max
			for expected_prev, expected_next in (("low", "medium"), ("medium", "high"), ("high", "critical")):
				code, body = v2_call(port, "POST", "/tasks/1/prioritize", {}, timeout=20 if os.name == "nt" else 5)
				self.assertEqual(code, 200)
				self.assertTrue(body["ok"])
				self.assertEqual(body["data"]["prev_importance"], expected_prev)
				self.assertEqual(body["data"]["importance"], expected_next)
				self.assertFalse(body["data"]["already_max"])
			code, body = v2_call(port, "POST", "/tasks/1/prioritize", {}, timeout=20 if os.name == "nt" else 5)
			self.assertEqual(code, 200)
			self.assertTrue(body["data"]["already_max"])
			self.assertEqual(body["data"]["importance"], "critical")

			# Start task: marks in_progress and posts urgent trigger to master inbox
			code, body = v2_call(port, "POST", "/tasks/1/start", {}, timeout=20 if os.name == "nt" else 5)
			self.assertEqual(code, 200)
			self.assertTrue(body["ok"])
			self.assertEqual(body["data"]["state"], "in_progress")
			self.assertIsNotNone(body["data"]["inbox_post"])

			t1 = v2_data(port, "/panels/tasks", timeout=3)["open"][0]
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
		repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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
		no_codex = os.path.join(self.tmp, "failing-codex-bin")	# found before an installed codex: the test never starts the real one
		os.makedirs(no_codex, exist_ok=True)
		fake_provider(no_codex, "codex", "import sys\nsys.exit(1)\n")
		env_c["PATH"] = no_codex + os.pathsep + env_c.get("PATH", "")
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

		# A rejected account request supersedes both the successful cache and the old rollout.
		fake_provider(no_codex, "codex",
		              "import json, sys\n"
		              "for line in sys.stdin:\n"
		              " m=json.loads(line)\n"
		              " if 'id' not in m: continue\n"
		              " reply={'result':{}} if m['id']==1 else {'error':{'message':'HTTP 401 token_expired'}}\n"
		              " print(json.dumps(dict(reply, id=m['id'])), flush=True)\n")
		rejected = self.run_kit("provider_quota.py", "check", "gpt", "--refresh", "--json", env_extra=env_c)
		self.assertEqual(rejected.returncode, 2, rejected.stdout + rejected.stderr)
		self.assertIsNone(json.loads(rejected.stdout)["quota"]["remaining_pct"])
		for args in (("brief", "blocked-job", "--provider", "gpt", "--no-register"),
		             ("agent-run", "blocked-job", quota_path, "--provider", "codex")):
			result = self.run_kit("master.py", *args, env_extra=env_c)
			self.assertNotEqual(result.returncode, 0)
			self.assertIn("codex login", result.stderr + result.stdout)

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
		self.assertIn("codex login", r_hook.stdout)

		# 5. Dashboard /api/v2 provider quota & thresholds persistence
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

			panel = v2_data(port, "/panels/providers", timeout=15 if os.name == "nt" else 3)
			gpt_row = next(r for r in panel["providers"] if r["id"] == "gpt")
			self.assertFalse(gpt_row["quota_view"]["known"])
			self.assertIn("codex login", " ".join(gpt_row["quota_view"]["details"]))
			self.assertIn("codex login", " ".join(panel["settings"]["quota_warnings"]))
			claude_row = next(r for r in panel["providers"] if r["id"] == "claude")
			self.assertIn("99% used", claude_row["quota_view"]["label"])

			code, body = v2_call(port, "PATCH", "/settings", {
				"quota_thresholds": {"warn_below_pct": 25, "block_below_pct": 10, "skip_exhausted": True},
			}, timeout=20 if os.name == "nt" else 5)
			self.assertEqual(code, 200)
			self.assertEqual(body["data"]["quota_thresholds"]["warn_below_pct"], 25.0)
			self.assertEqual(body["data"]["quota_thresholds"]["block_below_pct"], 10.0)

			code, body = v2_call(port, "DELETE", "/providers/claude/quota", {})
			self.assertEqual(code, 200)
			claude_cat = [c for c in v2_data(port, "/panels/providers")["providers"] if c["id"] == "claude"][0]
			self.assertFalse(claude_cat["quota"]["has_override"])
		finally:
			stop_dashboard(srv)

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
			sq = v2_data(port, "/panels/sqlite", timeout=30)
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

			self.assertIn("rag/docs.sqlite", [d["name"] for d in sq["dbs"]])
			self.assertEqual(rag_reads["doc-search"]["yield_pct"], 50.0)
		finally:
			stop_dashboard(srv)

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
			gs0 = None
			for _ in range(40):
				try:
					gs0 = v2_data(port, "/panels/providers", timeout=2)["settings"]
					break
				except Exception:
					time.sleep(0.1)
			self.assertIsNotNone(gs0, "dashboard server did not start")

			self.assertNotIn("activities_catalog", gs0)
			self.assertEqual(gs0["provider_rules"], {})
			self.assertEqual({pid: gs0["default_provider_rules"][pid]["complexity"] for pid in ("ollama", "gpt", "claude")}, {"ollama": "very_low", "gpt": "high", "claude": "very_high"})
			self.assertEqual(gs0["complexity_levels"][0], {"id": "very_low", "label": "Very Low"})
			self.assertEqual(gs0["delegation_instructions"], "")

			def _post_gs(body):
				"""PATCH BODY to /api/v2/settings of the local test server; return (status, {"general_settings": the saved settings})."""
				status, res = v2_call(port, "PATCH", "/settings", body, timeout=20 if os.name == "nt" else 5)
				if status != 200:
					raise urllib.error.HTTPError("/api/v2/settings", status, json.dumps(res), None, None)
				return status, {"ok": True, "general_settings": res["data"]}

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

			# The providers panel carries the rule text and complexity of the row (and no legacy activities).
			panel = v2_data(port, "/panels/providers", timeout=5)
			gpt_row = next(r for r in panel["providers"] if r["id"] == "gpt")
			self.assertEqual((gpt_row["instructions"], gpt_row["complexity"]), ("Use for backend coding and unit tests.", "very_low"))
			self.assertNotIn("activities", gpt_row)
			self.assertEqual(panel["settings"]["delegation_instructions"], "Prefer light models for quick lookups.")

			# Partial update for gemini preserves gpt rules untouched
			st2, res2 = _post_gs({
				"provider_rules": {
					"gemini": {"activities": ["web"], "instructions": "", "complexity": ""},
				},
			})
			self.assertEqual(st2, 200)
			gs2 = res2["general_settings"]
			self.assertEqual(gs2["provider_rules"]["gpt"], gs1["provider_rules"]["gpt"])
			self.assertEqual(gs2["provider_rules"]["gemini"], {"instructions": "", "complexity": ""}, "an explicit empty complexity stays empty")

			# Clearing the complexity returns to the provider's default; a rule without one uses the default too
			gs2b = _post_gs({"provider_rules": {"gemini": {"complexity": None, "instructions": "Review"}}})[1]["general_settings"]
			self.assertEqual(gs2b["provider_rules"]["gemini"], {"instructions": "Review", "complexity": "very_high"})
			rows = {r["id"]: r for r in gs2b["providers_catalog"]} if "providers_catalog" in gs2b else {}
			if rows:
				self.assertEqual(rows["claude"]["complexity"], "very_high", "no saved rule: the built-in default")
			self.assertIsNone(_post_gs({"provider_rules": {"gemini": None}})[1]["general_settings"]["provider_rules"].get("gemini"))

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

			# Invalid provider in provider_rules -> 422
			self.assertEqual(v2_call(port, "PATCH", "/settings", {"provider_rules": {"unknown_prov": {"activities": ["editing"]}}}, timeout=5)[0], 422)
			self.assertEqual(v2_call(port, "PATCH", "/settings", {"provider_rules": {"gpt": {"complexity": "extreme"}}}, timeout=5)[0], 422)

			# Reset to master-only + clear delegation instructions -> no PROVIDER POLICY / ROUTING / DELEGATION INSTRUCTIONS
			st4, _ = _post_gs({"follow_master_only": True, "delegation_instructions": ""})
			self.assertEqual(st4, 200)
			r_hook2 = subprocess.run(
				[sys.executable, "-I", os.path.join(self.kit, "main-context-hook.py")],
				input=hook_in, cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=10,
			)
			self.assertEqual(r_hook2.returncode, 0, r_hook2.stderr)
			# Same session as before: one update line names the three cleared lines, none of their text remains.
			self.assertEqual(json.loads(r_hook2.stdout)["hookSpecificOutput"]["additionalContext"],
			                 "PROVIDER UPDATE: DELEGATION INSTRUCTIONS cleared | PROVIDER POLICY (multi-provider enabled) cleared"
			                 " | PROVIDER ROUTING cleared")
		finally:
			stop_dashboard(srv)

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

			def _post(action, body):
				"""Send the write action ACTION (general-settings, t-add, t-start) with BODY to /api/v2; return (status, decoded body)."""
				return v2_action(port, action, body)

			# 1. Sensible default rules via apply_default_rules
			st, gs_res = _post("general-settings", {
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
			st_c, _ = _post("general-settings", {
				"provider_rules": {"gpt": {"activities": ["compile/test runs"], "instructions": "Custom GPT rule"}},
			})
			self.assertEqual(st_c, 200)
			st_l, gs_l = _post("general-settings", {
				"enabled_providers": ["claude", "gpt", "ollama", "gemini"],
				"follow_master_only": False,
				"apply_default_rules": ["gpt", "gemini"],
			})
			self.assertEqual(st_l, 200)
			self.assertEqual(gs_l["general_settings"]["provider_rules"]["gpt"]["instructions"], "Custom GPT rule")
			self.assertIn("gemini", gs_l["general_settings"]["provider_rules"])

			# 2. Submit task with explicit provider & model override
			st_t, t_res = _post("t-add", {
				"title": "Write Kafka retry test",
				"description": "Cover DLQ behavior",
				"importance": "high",
				"provider": "gpt",
				"model": "gpt-5",
			})
			self.assertEqual(st_t, 201)
			self.assertEqual(t_res["provider_override"], "gpt")
			self.assertEqual(t_res["model_override"], "gpt-5")

			# Invalid provider rejected with 422
			self.assertEqual(_post("t-add", {"title": "Bad prov", "provider": "nonexistent"})[0], 422)

			# The tasks panel exposes the override
			t1 = [t for t in v2_data(port, "/panels/tasks", timeout=5)["open"] if t["id"] == 1][0]
			self.assertEqual(t1["override_provider"], "gpt")
			self.assertEqual(t1["override_model"], "gpt-5")

			# Starting the task includes override in master inbox message
			st_s, _ = _post("t-start", {"id": 1})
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

			def _post(action, body):
				"""Send the write action ACTION (general-settings, t-add, t-start) with BODY to /api/v2; return (status, decoded body)."""
				return v2_action(port, action, body)

			st, gs_res = _post("general-settings", {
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

			# The providers panel lists only installed models and the usage per provider
			panel = v2_data(port, "/panels/providers", timeout=5)
			row = next(r for r in panel["providers"] if r["id"] == "ollama")
			self.assertEqual(row["models"], ["qwen2.5-coder:7b"])
			self.assertTrue(all(d["available"] for d in row["models_detail"]))
			self.assertIn("by_provider", panel)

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
			st_ok, _ = _post("t-add", {"title": "Local check", "provider": "ollama", "model": "qwen2.5-coder:7b"})
			self.assertEqual(st_ok, 201)
			self.assertEqual(_post("t-add", {"title": "Too big", "provider": "ollama", "model": "qwen2.5-coder:32b"})[0], 422)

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

		self.assertIn("gemini", snap["by_provider"])
		self.assertIn("tasks_detail", snap)
		self.assertIn("questions_detail", snap)

	def test_dashboard_snapshot_has_notes_and_recent_done(self):
		"""The snapshot lists the completed task and the active improvement note with its recommendation."""
		os.makedirs(os.path.join(self.proj, "docs"), exist_ok=True)
		added = self.run_kit("master.py", "t-add", "--title", "Completed task", "A task to appear in Recently Completed")
		self.assertEqual(added.returncode, 0, added.stderr)
		done = self.run_kit("master.py", "t-done", "1", "Finished")
		self.assertEqual(done.returncode, 0, done.stderr)
		# Seed an active note to verify the dashboard exposes its decision context.
		with open(os.path.join(self.proj, "docs", "master-improvement-ledger.jsonl"), "w", encoding="utf-8") as notes:
			notes.write(json.dumps({"event": "add", "note_id": "MI-0001", "title": "Quota status is stale", "details": "Use current account limits", "recommendation": "Read authenticated account state", "provider": "gpt", "provider_label": "OpenAI Codex", "priority": "high", "status": "open", "created_at": "2026-12-12T10:00:00Z"}) + "\n")
		r = self.run_kit("master.py", "dashboard", "--json")
		self.assertEqual(r.returncode, 0, r.stderr)
		snap = json.loads(r.stdout)
		self.assertEqual([t["id"] for t in snap["recent_done_tasks"]], [1])
		note = next(n for n in snap["improvement_notes_detail"] if n["note_id"] == "MI-0001")
		self.assertEqual((note["title"], note["recommendation"]), ("Quota status is stale", "Read authenticated account state"))

	def test_task_progress_plugin_and_clickable_question_details(self):
		# Install bundled task_progress plugin into the temp project
		"""Check: task progress plugin and clickable question details."""
		pdir = os.path.join(self.proj, "session-master-kit", "plugins")
		os.makedirs(pdir, exist_ok=True)
		src_plugin = os.path.join(REPO_ROOT, "examples", "plugins", "task_progress.py")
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
		# Use the fixture process identity as proof of life only for the three active rows.
		live = dict(worker, worker_pid=worker["pid"], worker_lstart=worker["lstart"])
		with open(procs, "w", encoding="utf-8") as f:
			json.dump([live, dict(live, agent="gdrive"), dict(live, agent="untimed-worker", agent_id="abc123"),
			           dict(worker, agent="unverified"),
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

		self.assertEqual((snap["context"]["active_s"], snap["context"]["active_basis"]), (900, "turns"))
		self.assertEqual((gdrive_ctx["active_s"], gdrive_ctx["active_basis"]), (300, "estimate"))
		self.assertIsNone(untimed_ctx["active_s"])
		with open(procs, "w", encoding="utf-8") as f:
			json.dump([dict(worker, done=True)], f)
		refresh = self.run_kit("master.py", "dashboard", "--json")
		self.assertEqual(json.loads(refresh.stdout)["context"]["subagents"], [])
		self.assertEqual(len(snap["hourly_tokens_24h"]), 24)
		self.assertEqual(len(snap["token_usage_30d_by_provider"]["all"]), 720)
		self.assertGreater(sum(b["input"] + b["output"] for b in snap["hourly_tokens_24h"]), 0)
		self.assertIn("gemini", snap["hourly_tokens_24h_by_provider"])
		self.assertGreater(sum(b["input"] for b in snap["hourly_tokens_24h_by_provider"]["gemini"]), 0)
		self.assertTrue({"claude", "gemini", "gpt"} <= set(snap["token_usage_30d_by_provider"]))	# the chart series of every provider with a CHART_LABEL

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
		done_evs = base.ledger_fixture.facts(os.path.join(self.proj, "docs", "ledger.jsonl"))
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

		# The API view of each task carries the model chip and the token chip
		import importlib.util
		import types
		views = {}
		for name in ("dashboard_render", "dashboard_api_v2"):
			views[name] = tkit.load_path("t1050_" + name, os.path.join(self.kit, name + ".py"))
		views["dashboard_api_v2"].D = types.SimpleNamespace(_view=views["dashboard_render"])
		view1, view2 = (views["dashboard_api_v2"]._task_view(t) for t in (t1, t2))
		self.assertEqual(t2["completed_tier"], "top")
		self.assertEqual([m["label"] for m in view2["models"]], ["gemini-4-neon-high [top] (master)"])
		self.assertTrue(view1["models"][0]["label"].startswith("gpt-5"))
		self.assertTrue(view1["tokens"]["label"].startswith("120k tok"))
		self.assertTrue(view2["tokens"]["label"].startswith("~512k tok"))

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
			revisions = [json.loads(l) for l in f if l.strip()]
		self.assertEqual([r["n"] for r in revisions], list(range(1, 11)))
		evs = [e for e in base.ledger_fixture.facts(lp) if e["kind"] == "t" and e["event"] == "add"]
		self.assertEqual(len(evs), 10)
		self.assertEqual(sorted(int(e["id"]) for e in evs), list(range(1, 11)))
		docs_files = os.listdir(os.path.join(self.proj, "docs"))
		self.assertFalse(any(".tmp." in fn for fn in docs_files), docs_files)
		with open(os.path.join(self.proj, "docs", "open-tasks.md"), encoding="utf-8") as tf:
			tmd = tf.read()
		for i in range(1, 11):
			self.assertIn(f"### T{i} |", tmd)

	def test_model_quality_parallel_appends(self):
		"""Check: model quality parallel appends."""
		env = dict(self.env, SESSION_MASTER_PROJECT_DIR=self.proj)
		cmd = [sys.executable, "-I", os.path.join(self.kit, "model_quality.py"), "record"]
		writers = [subprocess.Popen(cmd + [str(i), "--models", "gpt:fixture", "--quality", "4"],
		                            cwd=self.proj, env=env, stdout=subprocess.DEVNULL) for i in range(6)]
		self.assertEqual([writer.wait(timeout=30) for writer in writers], [0] * 6)
		records = base.ledger_fixture.values(os.path.join(self.proj, "docs", "ledger.jsonl"))
		self.assertEqual(sorted(r["task_id"] for key, r in records.items() if "/assessment/" in key), list("012345"))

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
		r_snap = subprocess.run([sys.executable, "-I", os.path.join(self.kit, "dashboard.py"), "--json"], cwd=self.proj, env=env_r,
		                        capture_output=True, text=True, timeout=60)
		self.assertEqual(r_snap.returncode, 0, r_snap.stderr)
		enabled_order = [c["id"] for c in json.loads(r_snap.stdout)["general_settings"]["providers_catalog"] if c["enabled"]]
		self.assertEqual(enabled_order, ["ollama", "gpt", "claude", "gemini", "cursor"])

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

		# The weekly fraction 0.04907 rounds to 4.91% at the provider's two-decimal precision.
		gq = st1["gemini"]
		self.assertEqual(gq["source"], "agy-usage")
		self.assertEqual(gq["remaining_pct"], 4.91)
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


if __name__ == "__main__":
	cases.run(TestV1050Enhancements)
