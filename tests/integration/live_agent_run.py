"""Live scenarios for test-kit-agent-run.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-agent-run")
SESSION = base.SESSION
json = base.json
subprocess = base.subprocess
time = base.time


class AgentRun(base.AgentRun):
	"""Exercise foreground agent configuration and session ownership."""
	def test_launch_policy(self):
		"""Refuse exhausted quota and copy escapes before writing outputs, and retain task links."""
		self.env.update(TASK="17", SMK_QUOTA_CACHE_ONLY="1")
		quota = self.state / "provider-quotas.json"
		quota.write_text(json.dumps({"gpt": {"remaining_pct": 2}}))
		self.assertIn("launch refused", self.run_job("job", self.brief).stderr)
		quota.write_text(json.dumps({"gpt": {"remaining_pct": 10}}))
		self.brief.write_text("Edit " + str(self.root / "src" / "a.py"))
		self.assertIn("original project", self.run_job("job", self.brief, "--root", self.state).stderr)
		self.assertFalse(self.work.exists())
		self.brief.write_bytes(b"Do the job.\r\n")
		config = {"model_tiers": {"gpt": {"light": "gpt-test, high"}}, "agent_kind_tiers": {"scan": "light"}}
		result = self.run_job("job", self.brief, "--kind", "scan", config=config)
		self.check_job(result, "workspace-write", self.root, "gpt-test", "high")
		self.assertIn("10%", result.stderr)
		self.assertEqual(self.registry()[0]["tasks"], [17])
		self.assertEqual(self.stats()[0]["tasks"], [17])
		self.assertTrue(self.stats()[0]["ended"].endswith("Z"))

	def test_gemini(self):
		"""One dashboard row per run, bounded resume and no permission overrides."""
		self.env.update(SMK_QUOTA_CACHE_ONLY="1", AGY_BIN=str(self.bin / ("agy.cmd" if os.name == "nt" else "agy")))
		self.fake("agy", r'''
import json, os, pathlib, shutil, sys
work = pathlib.Path(sys.argv[sys.argv.index("--add-dir") + 1])
assert pathlib.Path(shutil.which("git")).parent == work / ".git-guard"
assert "--mode" not in sys.argv and "--settings" not in sys.argv
status = pathlib.Path("docs/agent-status/job.md")
if "--conversation" in sys.argv:
	assert sys.argv[sys.argv.index("--conversation")+1] == "saved"
	if not os.environ.get("EARLY"):
		with status.open("a") as f:
			f.write("STATUS: DONE\n")
else:
	with status.open("a") as f:
		f.write("progress\n")
print(json.dumps(dict(conversation_id="saved", status="SUCCESS", response="answer",
                      usage=dict(total_tokens=7, commands=2), model="gemini-test")))
sys.exit(3 if os.environ.get("EARLY") else 0)
''')
		status = self.root / "docs" / "agent-status" / "job.md"
		status.parent.mkdir(parents=True)
		status.write_text("STATUS: DONE\n")
		result = self.run_job("job", self.brief, "--provider", "gemini")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("answer", result.stdout)
		self.assertEqual(self.registry()[0]["agent_id"], "saved")
		self.assertEqual(self.stats()[0]["tokens"], 14)
		self.assertEqual(self.stats()[0]["commands"], 4)
		self.env["EARLY"] = "1"
		result = self.run_job("--follow-up", "job", self.brief)
		self.assertEqual(result.returncode, 3, result.stderr)
		self.assertEqual([r["continued"] for r in self.stats()], [1, 3])
		self.assertEqual(self.registry()[0]["worker_rc"], 3)

	def test_effort(self):
		"""Codex receives the tier or brief effort, with Auto omitting the argument."""
		self.env["CODEX_HOME"] = str(self.root)
		config = {"model_tiers": {"gpt": {"mid": "gpt-test, high"}}}
		self.check_job(self.run_job("job", self.brief, config=config), "workspace-write", self.root, "gpt-test", "high")
		self.brief.write_bytes(b"8. MODEL: gpt-test (default mid).\r\n   EFFORT: medium. Use the CLI override.\r\n")
		self.check_job(self.run_job("job", self.brief, config=config), "workspace-write", self.root, "gpt-test", "medium")
		registry = self.state / "procs.json"
		registry.write_text(json.dumps([dict(kind="agent", agent="job", provider="gpt", brief_model="gpt-test", brief_effort="low")]), encoding="utf-8")
		self.check_job(self.run_job("job", self.brief, config=config), "workspace-write", self.root, "gpt-test", "low")
		self.check_job(self.run_job("job", self.brief, "--model", "gpt-test", config=config), "workspace-write", self.root, "gpt-test", "low")
		self.assertEqual(json.loads(registry.read_text(encoding="utf-8"))[0]["launch_effort"], "low")
		self.check_job(self.run_job("job", self.brief, "--effort", "auto", config=config), "workspace-write", self.root, "gpt-test")
		self.assertEqual(json.loads(registry.read_text(encoding="utf-8"))[0]["launch_effort"], "")

	def test_invalid_and_stale(self):
		"""Bad values warn and fall back safely. No previous answer survives an empty run."""
		self.env.update(RC="9", OMIT="1")
		self.work.mkdir(parents=True)
		(self.work / "report.md").write_text("stale")
		for value in ({"gpt": "OFF"}, {"gpt": False}, "off"):
			r = self.run_job("job", self.brief, config={"agent_sandbox": value})
			self.check_job(r, "workspace-write", self.root)
			self.assertIn("invalid agent_sandbox.gpt", r.stderr)
			self.assertNotIn("stale", r.stdout)

	def test_custom_ground_rules(self):
		"""Relative paths resolve from the project, and the prompt preserves both inputs."""
		custom = self.root / "custom rules.md"
		for path, rules in ((custom.name, "# Règles\r\n".encode()), (str(custom), b"# Rules")):
			with self.subTest(path=path):
				custom.write_bytes(rules)
				result = self.run_job("job", self.brief, "--root", self.state, config={"agent_ground_rules": path})
				self.assertEqual(result.returncode, 0, result.stderr)
				separator = b"\r\n" if rules.endswith(b"\r\n") else b"\n\n"
				prompt = (self.work / "prompt.md").read_bytes()
				self.assertTrue(prompt.startswith(rules + separator + self.brief.read_bytes() + b"\n\n## Messages between you and the master\n"), prompt)

	def test_empty_marker_ends_agent(self):
		"""An empty installation marker interrupts the real launcher, with no command or session."""
		self.fake("codex", "import sys,time\nif 'app-server' in sys.argv: sys.exit(1)\ntime.sleep(60)\n")
		with subprocess.Popen(self.command("job", self.brief, "--provider", "gpt"), cwd=self.root,
		                      env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as launch:
			end = time.monotonic() + 30
			try:
				while launch.poll() is None and time.monotonic() < end:
					if self.registry() and self.registry()[-1].get("worker_pid"):
						break
					time.sleep(0.05)
				else:
					self.fail("worker did not start")
				(self.root / ".smk" / "noservices").touch()
				output = launch.communicate(timeout=10)
				entry = self.registry()[-1]
				self.assertEqual(entry.get("outcome"), "STOPPED", output)
				self.assertIsNotNone(entry.get("worker_exit"))
				self.assertTrue(base.PC.pid_alive(entry["worker_pid"]) is False or base.PC.pid_zombie(entry["worker_pid"]))
			finally:
				if launch.poll() is None:
					launch.terminate()

	def test_running_session(self):
		"""Persist actual startup metadata before exit and refuse concurrent runs of the same job."""
		command = self.command("job", self.brief)
		with subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
		                      env=dict(self.env, PAUSE="1"), text=True) as running:
			try:
				deadline = time.monotonic() + 60
				while time.monotonic() < deadline:
					entry = next(iter(self.registry()), {})
					if entry.get("agent_id") == SESSION or running.poll() is not None:
						break
					time.sleep(0.02)
				self.assertEqual(entry.get("agent_id"), SESSION)
				self.assertIsNone(running.poll())
				self.assertEqual(tuple(entry[k] for k in ("provider", "observed_model", "observed_effort")), ("gpt", "actual-model", "high"))
				self.assertFalse((self.state / "agent-runs.jsonl").exists())
				for flags in ([], ["--follow-up"]):
					blocked = self.run_job(*flags, "job", self.brief)
					self.assertEqual(blocked.returncode, 2)
					self.assertIn("still running", blocked.stderr)
			finally:
				if self.work.is_dir():
					(self.work / "release").touch()
				_, stderr = running.communicate(timeout=100)
		self.assertEqual(running.returncode, 0, stderr)
		self.assertEqual(len(self.stats()), 1)
		self.env["SESSION_MASTER_RAG_DIR"] = str(self.root / "new index")
		resumed = self.run_job("--follow-up", "job", self.brief, config={"agent_sandbox": {"gpt": "off"}})
		self.assertEqual(resumed.returncode, 0, resumed.stderr)
		args = json.loads(next(line for line in (self.work / "codex.log").read_text().splitlines() if line.startswith("[")))
		self.assertEqual(args[args.index("--sandbox") + 1], "workspace-write")
		self.assertEqual(args[args.index("--add-dir"):args.index("--add-dir") + 4], ["--add-dir", str(self.work), "--add-dir", self.env["SESSION_MASTER_RAG_DIR"]])	# as the master
		self.assertIn("Follow-up started.", (self.work / "status.md").read_text())

	def test_codex_resume_logs(self):
		"""Keep each prior log even when no new result snapshot can include it."""
		self.env["SMK_QUOTA_CACHE_ONLY"] = "1"
		first = self.run_job("job", self.brief)
		self.assertEqual(first.returncode, 0, first.stderr)
		log = self.work / "codex.log"
		report = self.work / "report.md"
		self.assertFalse(list(self.work.glob("codex.log.*")))
		kept = {}
		for body, previous in ((None, b"interrupted"), (b"", b"empty report"),
		                       (b"same", b"X" * (2 * 1024 * 1024 + 1)), (b"same", b"repeated report")):
			if body is None:
				report.unlink()
			else:
				report.write_bytes(body)
			log.write_bytes(previous)
			resume = self.run_job("--follow-up", "job", self.brief)
			self.assertEqual(resume.returncode, 0, resume.stderr)
			self.assertIn('"resume", "' + SESSION + '"', log.read_text())
			self.assertEqual(report.read_bytes(), body or b"final answer\n")	# a report the job wrote stays
			self.assertEqual((self.work / "final.md").read_text(), "final answer\n")
			new = set(self.work.glob("codex.log.*")) - kept.keys()
			self.assertEqual(len(new), 1)
			kept[new.pop()] = previous
		for path, data in kept.items():
			self.assertEqual(path.read_bytes(), data)
		snapshots = self.state / "results" / ".runs" / "home" / "job"
		self.assertEqual([p.read_bytes() for p in snapshots.glob("*/report.md")], [b"same"])
		previous = log.read_bytes()
		fresh = self.run_job("job", self.brief)
		self.assertEqual(fresh.returncode, 0, fresh.stderr)
		self.assertNotIn('"resume"', log.read_text())
		new = set(self.work.glob("codex.log.*")) - kept.keys()
		self.assertEqual(len(new), 1)
		self.assertEqual(new.pop().read_bytes(), previous)
		self.assertEqual(len(self.stats()), 6)

	def test_queued_follow_up(self):
		"""Hold a fake worker open while two messages queue, then check the single resumed invocation."""
		status = self.root / "status.md"
		(self.state / "procs.json").write_text(json.dumps([
			dict(kind="agent", agent="job", status=str(status), owner="test", what="test foreground run")]))
		ledger = self.root / "messages.jsonl"
		self.env["MASTER_LEDGER_FILE"] = str(ledger)
		self.env["SESSION_MASTER_PID"] = str(os.getpid())
		if sys.platform == "darwin":
			self.env["PATH"] += os.pathsep + os.defpath	# ps verifies the master PID
		command = self.command("job", self.brief, "--root", self.state, config={"agent_sandbox": {"gpt": "off"}})
		texts = ["First\n$(literal) ☃", "Second"]

		def cli(*args):
			"""Run a kit command in the same isolated project and state as the launcher."""
			return subprocess.run([*command[:3], *args], cwd=self.root, env=self.env, capture_output=True,
			                      encoding="utf-8", timeout=100)

		claim = cli("claim", "test")
		self.assertEqual(claim.returncode, 0, claim.stderr)
		with subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
		                      env=dict(self.env, PAUSE="1"), text=True) as running:
			try:
				deadline = time.monotonic() + 60
				while time.monotonic() < deadline and running.poll() is None:
					entry = next(iter(self.registry()), {})
					if entry.get("agent_id") == SESSION:
						break
					time.sleep(0.02)
				self.assertEqual(entry.get("agent_id"), SESSION)
				for text in texts:
					result = cli("agent-message", "send", "job", text)
					self.assertEqual(result.returncode, 0, result.stderr)
					self.assertIn("automatic follow-up", result.stdout)
				procs = cli("procs")
				self.assertEqual(procs.returncode, 0, procs.stderr)
				self.assertIn("job RUNNING", procs.stdout)
				status.write_text("STATUS: DONE\n", encoding="utf-8")
				self.assertIn("job FINISHING", cli("procs").stdout)
				late = cli("agent-message", "send", "job", "Too late")
				self.assertNotEqual(late.returncode, 0)
				self.assertIn("inactive agent", late.stderr)
				self.assertFalse((self.state / "agent-runs.jsonl").exists())
				self.assertIsNone(running.poll())
				self.assertEqual(self.registry()[0]["run_id"], entry["run_id"])
			finally:
				if self.work.is_dir():
					(self.work / "release").touch()
				_, stderr = running.communicate(timeout=100)
		self.assertEqual(running.returncode, 0, stderr)
		self.assertEqual((self.work / "prompt.md").read_text(encoding="utf-8"), "\n\n".join(texts))
		self.assertEqual([r["follow_up"] for r in self.stats()], [False, True])
		self.assertEqual([r["session"] for r in self.stats()], [SESSION, SESSION])
		self.assertNotEqual(self.registry()[0]["run_id"], entry["run_id"])
		args = json.loads(next(line for line in (self.work / "codex.log").read_text().splitlines() if line.startswith("[")))
		self.assertEqual(args[-3:], ["resume", SESSION, "-"])
		self.assertEqual(args[args.index("--sandbox") + 1], "danger-full-access")
		rows = [json.loads(line) for line in cli("agent-message", "list", "job").stdout.splitlines()]
		self.assertEqual([(row["text"], row["state"]) for row in rows], [(t, "forwarded") for t in texts])


AGY = r'''
import json, os, pathlib, sys, time
args = sys.argv[1:]
if args == ["usage", "--json"]:
	buckets = [{"id": "gemini-weekly", "remaining_fraction": 0.95},
	           {"id": "gemini-5h", "remaining_fraction": float(os.environ.get("BALANCE", "0.85")),
	            "reset_time": "2099-01-01T00:00:00Z"}]
	print("Reading usage...\n" + json.dumps({"command": {"data": {"groups": [{"buckets": buckets}]}}}))
	sys.exit()
work = pathlib.Path(args[args.index("--add-dir") + 1])
assert args[args.index("--output-format") + 1] == "json"
assert "--print-timeout" in args
rows = json.loads((pathlib.Path(os.environ["SESSION_MASTER_DIR"]) / "procs.json").read_text())
row = next(r for r in rows if r["work_dir"] == str(work))
assert row["owner"] and row["requested_model"] == args[args.index("--model") + 1]
assert not row.get("done") and row.get("worker_rc") is None
calls = work / "args.jsonl"
attempt = len(calls.read_text().splitlines()) if calls.exists() else 0
with calls.open("a") as f:
	f.write(json.dumps(args) + "\n")
modes = os.environ.get("STEPS", "DONE").split(",")
mode = modes[min(attempt, len(modes) - 1)]
if mode in ("empty", "broken", "array", "wrong"):
	print({"empty": "", "broken": "{", "array": "[]", "wrong": '{"response": 7}'}[mode])
	sys.exit()
if mode == "delay":
	time.sleep(0.3)
if mode == "ASK":	# a short question: the status file gets a line only when the message of this call asks for it
	asked = "The job status file is %s. End it with a new line STATUS: DONE, BLOCKED or HANDOFF" % row["status"]
	mode = "DONE" if asked in args[args.index("-p") + 1] else "quiet"
if mode in ("DONE", "BLOCKED", "FAILED", "HANDOFF"):
	path = pathlib.Path(row["status"])
	path.parent.mkdir(parents=True, exist_ok=True)
	with path.open("a") as f:
		f.write("STATUS: " + mode + "\n")
print("Processing...\n" + json.dumps(dict(conversation_id=os.environ.get("CID", "saved"),
      status="SUCCESS", response="  " if mode == "blank" else work.name,
      usage=dict(input_tokens=1200, output_tokens=80, thinking_tokens=20, cache_read_tokens=500, total_tokens=1280))))
'''


class Launcher(base.AgentRun):
	"""Run real foreground commands against temporary executables and registry files."""

	def setUp(self):
		"""Only the fake usage command may supply live quota data."""
		super().setUp()
		self.fake("agy", AGY)
		self.env.update(AGY_BIN=base.shutil.which("agy", path=self.env["PATH"]), GEMINI_HOME=str(self.bin),
		                CODEX_HOME=str(self.bin), SMK_QUOTA_CACHE_ONLY="0")
		self.env.pop("TASK", None)
		self.config = {"model_tiers": {"gemini": {"mid": "normal", "light": "small", "top": "large"}}}

	def agy(self, *args, job="job"):
		"""Use a unique status path in the isolated project."""
		return self.run_job(job, self.brief, "--provider", "gemini", "--status", self.root / (job + ".md"),
		                    *args, config=self.config)

	def test_mapping_and_registry(self):
		"""Check all standard kinds and a model override against the startup record and the run log."""
		for i, kind in enumerate(("code", "hard", "fix", "review", "sweep", "translate"), 1):
			job = f"t{i}a-test"
			reason = ("--model-reason", "the hard kind takes the top model", "--context-limit", "max") if kind == "hard" else ()
			result = self.agy("--kind", kind, *reason, job=job)
			self.assertEqual(result.returncode, 0, result.stderr)
			row = next(r for r in self.registry() if r["agent"] == job)
			model = {"hard": "large", "sweep": "small"}.get(kind, "normal")
			self.assertEqual((row["job_kind"], row["requested_model"], row["tasks"]), (kind, model, [i]))
			self.assertTrue(row["done"])
			self.assertEqual(row["owner"], self.stats()[-1]["owner"])
		self.assertEqual(self.agy("--model", "explicit").returncode, 0)
		self.assertEqual(self.stats()[-1]["model"], "explicit")

	def test_follow_up_question(self):
		"""A follow-up names the status file and its closing line, so a short question takes one call."""
		self.assertEqual(self.agy().returncode, 0)
		calls = self.work / "args.jsonl"
		calls.unlink()
		self.env["STEPS"] = "ASK"
		result = self.agy("--follow-up")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual((len(calls.read_text().splitlines()), self.stats()[-1]["continued"]), (1, 0))

	def test_quota_and_flags(self):
		"""Reject permission changes and low quota before writing any job files."""
		for flag in ("--dangerously-skip-permissions", "--mode", "-mode=auto", "--settings=file", "-settings"):
			self.assertEqual(self.agy("--provider-arg=" + flag).returncode, 2)
		self.env["BALANCE"] = "0.0499"
		refusal = self.agy()
		self.assertEqual(refusal.returncode, 4, refusal.stderr)
		self.assertRegex(refusal.stderr, r"Reset time 20\d\d-")
		self.assertFalse(self.work.exists())
		self.assertEqual(self.registry(), [])
		self.env["BALANCE"] = "0.05"
		result = self.agy()
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("5.00%", result.stdout)

	def test_continuations_and_resume(self):
		"""Keep the first prompt, reject stale status, count each part and pin the conversation."""
		(self.root / "job.md").write_bytes(b"STATUS: DONE\r\n")
		self.env["STEPS"] = "blank,missing,DONE"
		rules = self.root / "rules"
		rules.write_bytes(b"rules")
		work = self.root / "custom work"
		out = self.agy("--ground-rules", rules, "--root", self.bin, "--work-dir", work)
		self.assertEqual(out.returncode, 0, out.stderr)
		self.assertIn("3840 tokens", out.stdout)
		self.assertRegex(out.stdout, r"3840 tokens, \d+\.\d{2} s\b")
		row, = self.stats()
		self.assertEqual([row[k] for k in ("continued", "tokens_in", "tokens_out", "tokens_cached", "tokens_thinking",
		                                  "tokens", "five_hour_before", "weekly_after")], [2, 3600, 240, 1500, 60, 3840, 85, 95])
		self.brief.write_bytes(b"follow-up")
		resumed = self.agy("--follow-up")
		self.assertEqual(resumed.returncode, 0, resumed.stderr)
		prompt = (work / "prompt.md").read_bytes()
		self.assertTrue(prompt.startswith(b"rules\n\nDo the job.\r\n\n\n## Messages between you and the master\n"), prompt)
		for n in (1, 2):
			self.assertIn("Continue the unfinished job", (work / f"prompt-{n}.md").read_text())
		self.assertEqual((work / "prompt-3.md").read_bytes(), b"follow-up")
		calls = [json.loads(line) for line in (work / "args.jsonl").read_text().splitlines()]
		self.assertEqual(len(calls), 4)
		self.assertNotIn("--conversation", calls[0])
		for args in calls[1:]:
			self.assertEqual(args[args.index("--conversation") + 1], "saved")
		self.env["CID"] = "different"
		self.assertEqual(self.agy("--follow-up").returncode, 1)
		ended, = self.registry()
		self.assertEqual(ended["agent_id"], "saved")
		self.assertTrue(ended["done"])
		self.assertEqual((ended["worker_rc"], ended["outcome"]), (1, "FAILED"))

	def test_incomplete_and_malformed(self):
		"""Retain diagnostics and close only attempts with a terminal status, preserving the outcome."""
		for mode in ("empty", "broken", "array", "wrong", "BLOCKED", "HANDOFF", "FAILED", "missing"):
			self.env["STEPS"] = mode
			out = self.agy(job=mode)
			row = self.stats()[-1]
			if mode in ("empty", "broken", "array", "wrong"):
				self.assertEqual(out.returncode, 1, out.stderr)
				self.assertIn("invalid JSON", out.stderr)
				self.assertEqual(row["status"], "BROKEN_JSON")
				self.assertFalse((self.work.parent / mode / "report.md").exists())
			else:
				self.assertEqual(out.returncode, 3, out.stderr)
			self.assertEqual(row["continued"], 3 if mode == "missing" else 0)
			for filename in ("agy.log", "agy.err", "agy.json"):
				self.assertTrue((self.work.parent / mode / filename).exists())
		self.assertEqual({r["agent"]: r["outcome"] for r in self.registry() if r.get("done")},
		                 {"BLOCKED": "BLOCKED", "FAILED": "FAILED"})
		self.env["STEPS"] = "blank,missing"
		self.assertEqual(self.agy("--kind", "sweep").returncode, 0)
		self.assertEqual(self.stats()[-1]["continued"], 1)

	def test_parallel_sweeps(self):
		"""Two launchers share the history file and keep distinct reports and sessions."""
		cmd = self.command("--provider", "gemini", "--kind", "sweep", config=self.config)
		jobs = ("first", "second")
		children = [subprocess.Popen([*cmd, job, self.brief], cwd=self.root, env=dict(self.env, STEPS="delay", CID=job),
		                             stdout=subprocess.PIPE, stderr=subprocess.PIPE) for job in jobs]
		for child in children:
			with child:
				_, err = child.communicate(timeout=150)
				self.assertEqual(child.returncode, 0, err)
		self.assertEqual(sorted((r["job"], r["session"]) for r in self.stats()), [(j, j) for j in jobs])
		for job in jobs:
			self.assertEqual((self.work.parent / job / "report.md").read_text(), job)

	def test_legacy_session(self):
		"""Read shell-quoted metadata without executing it and preserve the interrupted run's root."""
		self.work.mkdir(parents=True)
		path = self.work / "session.env"
		path.write_text("CONVERSATION='saved'\nROOT='%s'\nKIND=translate\nMODEL=old\n" % self.bin)
		result = self.agy("--work-dir", self.work, "--follow-up")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.registry()[0]["agent_run"]["root"], str(self.bin))
		self.assertEqual(self.stats()[0]["model"], "old")
		self.assertEqual(self.stats()[0]["kind"], "translate")

	def test_interrupted_session(self):
		"""Import each provider's startup or response file if the earlier launcher could not save session.env."""
		self.work.mkdir(parents=True)
		(self.work / "agy.json").write_text(json.dumps(dict(response="partial", conversation_id="saved")))
		result = self.agy("--work-dir", self.work, "--follow-up")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("--conversation", (self.work / "args.jsonl").read_text())
		self.env["SMK_QUOTA_CACHE_ONLY"] = "1"
		work = self.root / "other"
		work.mkdir()
		log = work / "codex.log"
		log.write_text(f"workdir: {self.bin}\nmodel: sample\nreasoning effort: high\nsession id: {SESSION}\nuser\n")
		out = self.run_job("other", self.brief, "--work-dir", work, "--provider", "codex", "--follow-up")
		self.assertEqual(out.returncode, 0, out.stderr)
		self.assertIn('"resume", "' + SESSION + '"', log.read_text())
		self.assertEqual(self.stats()[-1]["session"], SESSION)
		self.env["FAKE_SESSION"] = "other-id"
		result = self.run_job("other", self.brief, "--follow-up")
		self.assertEqual(result.returncode, 1, result.stderr)
		self.assertEqual((self.stats()[-1]["session"], self.stats()[-1]["exit"]), (SESSION, 1))
		self.assertEqual(next(r for r in self.registry() if r["agent"] == "other")["agent_id"], SESSION)

	def test_preflight(self):
		"""Validate fractional limits, model policy, output collisions and malformed legacy state before a worker starts."""
		for limit in ("-1", "0", "nan", "inf"):
			self.assertEqual(self.agy("--limit", limit).returncode, 2)
		self.config["agent_block_light"] = {"gemini": ["fix"]}
		self.assertEqual(self.agy("--kind", "fix", "--model", "light").returncode, 2)
		self.assertEqual(self.agy("--runs-log", self.work / "agy.json").returncode, 2)
		self.assertFalse(self.work.exists())
		self.work.mkdir(parents=True)
		(self.work / "session.env").write_text("CONVERSATION='$(invalid)'\n")
		self.assertEqual(self.agy("--work-dir", self.work, "--follow-up").returncode, 2)
		self.assertEqual(self.registry(), [])

	@unittest.skipIf(base.PC.is_windows(), "terminate does not deliver a catchable signal on Windows")
	def test_launcher_signal(self):
		"""Stop a disposable launcher and its private tree. Fail the queued message for that run."""
		slow = r'''
import os, pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(20)"])
print("session id: waiting", flush=True)
pathlib.Path("ready").write_text(str(child.pid))
time.sleep(20)
'''
		self.env["SMK_QUOTA_CACHE_ONLY"] = "1"
		ledger = self.root / "messages.jsonl"
		self.env["MASTER_LEDGER_FILE"] = str(ledger)
		fixture = base.tkit.load_path("ledger_fixture", base.ROOT / "tests/ledger_fixture.py")
		for number, name in enumerate(("codex", "agy"), 1):
			self.fake(name, slow)
			ready = self.root / "ready"
			command = self.command(name, self.brief, "--provider", name, "--run-id", name, "--limit", "0.25")
			with subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env) as launcher:
				deadline = time.monotonic() + 60
				while time.monotonic() < deadline:
					entry = next((e for e in self.registry() if e.get("run_id") == name), {})
					if ready.exists() and ready.read_text() and entry.get("worker_pid"):
						break
					time.sleep(0.05)
				self.assertTrue(ready.is_file())
				pids = [entry["worker_pid"], int(ready.read_text())]
				ready.unlink()
				message = dict(kind="agent_message", id=number, event="send", ts="2026-01-01T10:00:00Z", job=name,
				               run_id=name, text="continue", route=dict(mode="followup", automatic=True))
				fixture.append(ledger, message)
				launcher.terminate()
				_, err = launcher.communicate(timeout=50)
				self.assertEqual(launcher.returncode, 143, err)
			entry = next(e for e in self.registry() if e.get("run_id") == name)
			self.assertIsNone(entry["launcher_pid"])
			self.assertEqual(entry["worker_rc"], 143)
			self.assertEqual(self.stats()[-1]["status"], "INTERRUPTED")
			self.assertEqual(fixture.values(ledger)[f"M{number}/receipt"]["delivery"], "failed")
			deadline = time.monotonic() + 30
			for pid in pids:
				while base.PC.pid_alive(pid) and time.monotonic() < deadline:
					time.sleep(0.05)
				self.assertFalse(base.PC.pid_alive(pid))

	def test_demo_command_timeout(self):
		"""Bound an actual shell command and terminate its disposable descendants."""
		script = self.root / "sleeping command.py"
		script.write_text("""import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(15)"])
print(os.getpid(), child.pid, flush=True)
time.sleep(15)
""")
		cmd = " ".join(base.PC.quote_arg(arg) for arg in (sys.executable, "-I", str(script)))
		with (self.root / "log").open("w+") as log, base.mock.patch.dict(os.environ, MASTER_SHELL=""):
			with self.assertRaises(subprocess.TimeoutExpired):
				base.PC.run_shell(cmd, self.root, log, timeout=2)
			log.seek(0)
			pids = [int(part) for part in log.read().split()]
		self.assertEqual(len(pids), 2)
		deadline = time.monotonic() + 30
		for pid in pids:
			while base.PC.pid_alive(pid) and time.monotonic() < deadline:
				time.sleep(0.05)
			self.assertFalse(base.PC.pid_alive(pid))

	def test_startup_budget(self):
		"""A silent header times out separately. A ready worker can use its full job budget."""
		self.env["SMK_QUOTA_CACHE_ONLY"] = "1"
		self.fake("codex", 'import time\ntime.sleep(5)\n')
		result = self.run_job("job", self.brief, "--startup-timeout", "0.25")
		self.assertEqual(result.returncode, 124, result.stderr)
		self.fake("codex", 'import time\nprint("session id: ready", flush=True)\ntime.sleep(1.5)\n')
		result = self.run_job("job", self.brief, "--startup-timeout", "1")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual([row["exit"] for row in self.stats()], [124, 0])

	def test_timeout(self):
		"""Bound silent startup and output waits. A sibling process stays alive as the worker tree exits."""
		slow = r'''
import pathlib, subprocess, sys, time
if "usage" in sys.argv:
	sys.exit()
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(15)"])
pathlib.Path("child").write_text(str(child.pid))
time.sleep(15)
'''
		self.env["SMK_QUOTA_CACHE_ONLY"] = "1"
		for name in ("agy", "codex"):
			self.fake(name, slow)
			with subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"]) as sibling:
				try:
					out = self.run_job(name, self.brief, "--provider", name, "--limit", "0.04")
					self.assertEqual(out.returncode, 124, out.stderr)
					self.assertEqual(self.stats()[-1]["exit"], 124)
					self.assertIsNone(sibling.poll())
					pid = int((self.root / "child").read_text())
					(self.root / "child").unlink()
					deadline = time.monotonic() + 30
					while base.PC.pid_alive(pid) and time.monotonic() < deadline:
						time.sleep(0.05)
					self.assertFalse(base.PC.pid_alive(pid))
				finally:
					sibling.kill()


if __name__ == "__main__":
	cases.run(AgentRun, Launcher)
