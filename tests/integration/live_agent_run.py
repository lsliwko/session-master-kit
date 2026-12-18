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
				self.assertEqual((self.work / "prompt.md").read_bytes(), rules + separator + self.brief.read_bytes())

	def test_running_session(self):
		"""Persist actual startup metadata before exit and refuse concurrent runs of the same job."""
		command = self.command("job", self.brief)
		with subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
		                      env=dict(self.env, PAUSE="1"), text=True) as running:
			try:
				deadline = time.monotonic() + 10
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
				_, stderr = running.communicate(timeout=20)
		self.assertEqual(running.returncode, 0, stderr)
		self.assertEqual(len(self.stats()), 1)
		old_index = self.env["SESSION_MASTER_RAG_DIR"]
		self.env["SESSION_MASTER_RAG_DIR"] = str(self.root / "new index")
		resumed = self.run_job("--follow-up", "job", self.brief, config={"agent_sandbox": {"gpt": "off"}})
		self.assertEqual(resumed.returncode, 0, resumed.stderr)
		args = json.loads(next(line for line in (self.work / "codex.log").read_text().splitlines() if line.startswith("[")))
		self.assertEqual(args[args.index("--sandbox") + 1], "workspace-write")
		self.assertEqual(args[args.index("--add-dir"):args.index("--add-dir") + 4], ["--add-dir", str(self.work), "--add-dir", old_index])
		self.assertIn("Follow-up started.", (self.work / "status.md").read_text())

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
			                      encoding="utf-8", timeout=20)

		claim = cli("claim", "test")
		self.assertEqual(claim.returncode, 0, claim.stderr)
		with subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
		                      env=dict(self.env, PAUSE="1"), text=True) as running:
			try:
				deadline = time.monotonic() + 10
				while time.monotonic() < deadline and running.poll() is None:
					entry = next(iter(self.registry()), {})
					if entry.get("agent_id") == SESSION:
						break
					time.sleep(0.02)
				self.assertEqual(entry.get("agent_id"), SESSION)
				status.write_text("STATUS: DONE\n", encoding="utf-8")
				for text in texts:
					result = cli("agent-message", "send", "job", text)
					self.assertEqual(result.returncode, 0, result.stderr)
					self.assertIn("automatic follow-up", result.stdout)
				procs = cli("procs")
				self.assertEqual(procs.returncode, 0, procs.stderr)
				self.assertIn("job RUNNING", procs.stdout)
				self.assertFalse((self.state / "agent-runs.jsonl").exists())
				self.assertIsNone(running.poll())
				self.assertEqual(self.registry()[0]["run_id"], entry["run_id"])
			finally:
				if self.work.is_dir():
					(self.work / "release").touch()
				_, stderr = running.communicate(timeout=20)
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


if __name__ == "__main__":
	cases.run(AgentRun)
