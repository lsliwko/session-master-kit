#!/usr/bin/env python3
"""One launcher for all providers: `agent-run` with a fake CLI per provider, and the launch contract of every provider file."""
import ast
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
PC = tkit.kit_loader(Path(tkit.kit_path("kit_loader", folder=KIT))).load("test_platform", tkit.kit_path("platform_compat", folder=KIT))
sys.path.insert(0, str(KIT))
import providers  # noqa: E402
sys.path.pop(0)

SESSION = "0211a7af-e029-41ed-9da0-61a4cbf524e3"
PROGRAMS = dict(claude="claude", gpt="codex", gemini="agy", kimi="kimi", copilot="copilot")
REASON = "the change needs the strongest model for its design"
FAKE = r'''
import json, os, pathlib, sys
args = sys.argv[1:]
if pathlib.Path(sys.argv[0]).name == "gh":
	print(json.dumps({"copilot_plan":"individual","quota_snapshots":{"premium_interactions":{"remaining":80,"entitlement":100}}}))
	sys.exit()
work = pathlib.Path(os.environ["SMK_AGENT_WORK"])
name = pathlib.Path(sys.argv[0]).name
sid = os.environ["FAKE_SESSION"]
(work / "argv.json").write_text(json.dumps(args))
(work / "cwd.txt").write_text(os.getcwd())
if name == "codex":
	print("workdir: %s\nmodel: fake-model\nsession id: %s\nuser" % (os.getcwd(), sid), flush=True)
	pathlib.Path(args[args.index("-o") + 1]).write_text("report")
elif name == "claude":
	print(json.dumps({"type": "result", "result": "report", "session_id": sid, "is_error": False,
	                  "usage": {"input_tokens": 1, "output_tokens": 2}}))
elif name == "copilot":
	print("private-account", file=sys.stderr)
	print(json.dumps({"type":"session.error","data":{"message":"private-account"}}))
	os.environ.pop("SESSION_MASTER_WORK_ZONE", None)  # exercise the actual guard even in a temporary test project
	home = pathlib.Path(os.environ["COPILOT_HOME"])
	hooks = json.loads((home / "hooks/session-master.json").read_text())["hooks"]
	import subprocess
	def send(event, **fields):
		cmd = hooks[event][0]
		return subprocess.run([cmd["exec"], *cmd["args"]], input=json.dumps(dict(fields, sessionId=sid, cwd=os.getcwd())),
		                      capture_output=True, text=True)
	context = json.loads(send("sessionStart", source="resume" if "--resume" in args else "new").stdout)["additionalContext"]
	assert "Do the job" in context and context.splitlines()[0] in args[-1]
	sys.path.insert(0, str(pathlib.Path.cwd() / "session-master-kit"))
	from smk.agents import mailbox
	mailbox.send(mailbox.box_of(work), "read this update")
	reply = send("postToolUse", toolName="view", toolArgs={"path": "brief.md"}, toolResult={"resultType": "success"})
	assert "read this update" in json.loads(reply.stdout)["additionalContext"], reply.stdout
	assert "deny" in send("preToolUse", toolName="apply_patch", toolArgs="*** Begin Patch\n*** Add File: outside.txt\n+bad\n*** End Patch\n").stdout
	path = home / "session-state" / sid
	path.mkdir(parents=True, exist_ok=True)
	(path / "events.jsonl").touch()
	with open(os.environ["FAKE_STATUS"], "a") as out:
		out.write("STATUS: DONE\n")
	print(json.dumps({"type":"assistant.message","data":{"model":"gpt-6-luna","content":"report"}}))
	print(json.dumps({"type":"assistant.message","data":{"phase":"commentary","content":"aside"}}))
	print(json.dumps({"type":"result","sessionId":sid,"exitCode":0}))
elif name == "kimi":
	print(json.dumps({"role": "assistant", "content": "report"}))
	print(json.dumps({"role": "meta", "type": "session.resume_hint", "session_id": sid}))
else:
	with open(os.environ["FAKE_STATUS"], "a") as out:
		out.write("STATUS: DONE\n")
	print(json.dumps({"response": "report", "status": "SUCCESS", "conversation_id": sid}))
'''


class Contract(unittest.TestCase):
	"""What the launcher asks of every provider file."""

	def test_every_provider_answers(self):
		"""Each provider gives ground rules, default minutes, project settings, recovery and quota answers of the right shape."""
		agents = []
		for provider in providers.iter_providers():
			with self.subTest(provider.NAME):
				rules = provider.agent_ground_rules()
				self.assertIsInstance(rules, str)
				self.assertTrue(not rules or rules.endswith("\n"), rules)
				minutes = provider.AGENT_DEFAULT_MINUTES
				self.assertTrue(minutes is None or (math.isfinite(minutes) and minutes > 0), minutes)
				self.assertEqual(provider.agent_quota_refusal({"remaining_pct": 50}), "")
				with tempfile.TemporaryDirectory() as tmp:
					self.assertEqual(provider.agent_recover_launch(Path(tmp)), {})
					# Without a home settings file or a per-run setting, the arguments stay as they are.
					self.assertEqual(provider.agent_project_settings(["x"], tmp, tmp, tmp, [], ()), ["x"])
				self.assertIsInstance(provider.QUOTA_ALWAYS_REFRESH, bool)
				self.assertIsInstance(provider.AGENT_KEEPS_LOGS, bool)
				if provider.AGENT_STARTUP:
					agents.append(provider.NAME)
		self.assertEqual(sorted(agents), sorted(PROGRAMS), "a provider with agent jobs needs a fake program in this test")
		defaults = {p: providers.get_provider(p).AGENT_DEFAULT_MINUTES for p in PROGRAMS}
		self.assertEqual(defaults, dict(claude=None, gpt=None, gemini=180, kimi=60, copilot=60))

	def test_gemini_five_hour_window(self):
		"""The short window refuses below 5% and only there."""
		gemini = providers.get_provider("gemini")
		low = {"windows": [{"slot": "gemini-5h", "remaining_pct": 4}]}
		self.assertIn("4% remaining", gemini.agent_quota_refusal(low))
		self.assertEqual(gemini.agent_quota_refusal({"windows": [{"slot": "gemini-5h", "remaining_pct": 5}]}), "")
		self.assertEqual(providers.get_provider("claude").agent_quota_refusal(low), "")

	def test_no_provider_name_in_a_condition(self):
		"""The launcher asks the provider objects: no comparison with a provider name in its files."""
		names = {p.NAME for p in providers.iter_providers()}
		for path in (KIT / "smk" / "agents" / "agent_run.py", KIT / "smk" / "agents" / "launch.py"):
			for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
				if isinstance(node, ast.Compare):
					found = {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)} & names
					self.assertFalse(found, f"{path.name}:{node.lineno}")


class Launch(unittest.TestCase):
	"""Run `agent-run` with each provider against its fake program."""

	def setUp(self):
		"""A temporary home project with one added project, empty state and the fake programs alone on PATH."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve() / "home"
		self.other = self.root.parent / "other"
		self.bin = self.root.parent / "bin"
		for folder in (self.root / ".claude", self.other, self.bin):
			folder.mkdir(parents=True)
		self.kit = self.root / "session-master-kit"
		tkit.copy_kit(self.kit, KIT, skip=(".state", "plugins", "session-master*.json", "__pycache__"))
		self.state = self.root.parent / "state"
		self.state.mkdir()
		self.brief = self.root / "brief.md"
		self.brief.write_bytes(b"Do the job.\n")
		self.env = {k: v for k, v in tkit.clean_env().items() if not k.startswith(("CLAUDE", "SESSION_MASTER_", "AGY_", "GEMINI_"))}
		self.env.update(SESSION_MASTER_PROJECT_DIR=str(self.root), SESSION_MASTER_DIR=str(self.state), MASTER_NO_PLUGINS="1",
		                FAKE_SESSION=SESSION, KIMI_CODE_BASE_URL="https://example.invalid/coding/v1", AGY_BIN=str(self.bin / "agy"),
		                HOME=str(self.root.parent), USERPROFILE=str(self.root.parent),
		                PATH=str(self.bin) + os.pathsep + str(Path(sys.executable).parent))
		for program in (*PROGRAMS.values(), "gh"):
			path = self.bin / program
			path.write_bytes(("#!/usr/bin/env python3\n" + FAKE).encode())
			PC.apply_mode(str(path), 0o755)
			path.with_suffix(".cmd").write_bytes(f'@"{sys.executable}" -I "%~dp0{program}" %*\r\n'.encode())
		self.config({"general_settings": {"enabled_providers": list(PROGRAMS), "follow_master_only": False}})

	def config(self, extra):
		"""Write the kit config."""
		(self.kit / "session-master-config.json").write_text(json.dumps(extra), encoding="utf-8")

	def run_job(self, *args):
		"""Run agent-run in the home project."""
		return subprocess.run([sys.executable, "-I", self.kit / "master.py", "agent-run", *map(str, args)], cwd=self.root,
		                      capture_output=True, env=self.env, timeout=300, encoding="utf-8")

	def start(self, job, provider, *args):
		"""Start JOB with PROVIDER."""
		self.env["FAKE_STATUS"] = str(self.root / (job + ".md"))
		extra = ["--status", self.env["FAKE_STATUS"]] if provider in ("gemini", "copilot") else []
		return self.run_job(job, self.brief, "--provider", provider, *extra, *args)

	def work(self, job):
		added = self.other / ".smk" / "agents" / job	# a job of the added project works below its .smk
		return added if added.is_dir() else self.root / ".smk" / "agents" / job

	def argv(self, job):
		return json.loads((self.work(job) / "argv.json").read_text(encoding="utf-8"))

	def entry(self, job):
		rows = json.loads((self.state / "procs.json").read_text(encoding="utf-8"))
		return next(r for r in rows if r.get("agent") == job)

	def test_command_resume_and_ground_rules(self):
		"""Every provider starts, gets the kit rules with its own lines, and resumes its own session."""
		for provider in PROGRAMS:
			with self.subTest(provider):
				job = "job-" + provider
				if provider == "copilot":
					(self.root / "a.py").touch()
					(self.root / "b.py").touch()
					self.brief.write_bytes(b"Do the job. Compare a.py with b.py and list the changes.\nWRITE: out.py\n")
				first = self.start(job, provider)
				self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
				if provider == "copilot":
					self.assertEqual([v for v in self.argv(job) if v.startswith("--allow-tool=write(") and not v.endswith("/**)")],
					                 [f"--allow-tool=write({(self.root / name).as_posix()})" for name in (job + ".md", "out.py")])
					self.assertEqual((self.work(job) / "final.md").read_text(), "report")
					self.assertNotIn("private-account", first.stderr + "".join(p.read_text() for p in self.work(job).glob("copilot*.log")))
				self.assertNotIn(SESSION, " ".join(self.argv(job)))
				prompt = (self.work(job) / "prompt.md").read_text(encoding="utf-8")
				self.assertIn("# GROUND RULES", prompt)
				own = providers.get_provider(provider).agent_ground_rules()
				self.assertIn(own, prompt)
				second = self.run_job("--follow-up", job, self.brief)	# FAKE_STATUS is still the job's
				self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
				self.assertIn(SESSION, self.argv(job))

	def test_the_kind_a_brief_names_sets_the_length(self):
		"""As brief-launch does: an unregistered brief that names a short kind starts a short job, --kind counts first."""
		named = b"Run `python3 -I session-master-kit/master.py rules --kind sweep` first.\nCount the files.\n"
		for job, text, extra, length in (("named", named, (), "short"), ("silent", b"Count the files.\n", (), "long"),
		                                 ("told", named, ("--kind", "code"), "long")):
			with self.subTest(job):
				self.brief.write_bytes(text)
				result = self.start(job, "claude", *extra)
				self.assertEqual(result.returncode, 0, result.stderr)
				self.assertEqual(self.entry(job).get("length"), length)

	def test_configured_ground_rules_stand_alone(self):
		"""A configured rules file or `false` gets no provider lines."""
		(self.root / "rules.md").write_text("OWN RULES\n", encoding="utf-8")
		for job, setting in (("own", "rules.md"), ("off", False)):
			self.config({"agent_ground_rules": setting})
			result = self.start(job, "claude")
			self.assertEqual(result.returncode, 0, result.stderr)
			prompt = (self.work(job) / "prompt.md").read_text(encoding="utf-8")
			self.assertNotIn(providers.get_provider("claude").agent_ground_rules(), prompt)

	def test_default_and_unlimited_runtime(self):
		"""--no-runtime-limit is for providers without a default limit; a given --limit always works."""
		for provider in PROGRAMS:
			with self.subTest(provider):
				result = self.start("nl-" + provider, provider, "--no-runtime-limit")
				if providers.get_provider(provider).AGENT_DEFAULT_MINUTES is None:
					self.assertEqual(result.returncode, 0, result.stderr)
				else:
					self.assertEqual(result.returncode, 2, result.stderr)
					self.assertIn("--no-runtime-limit is not supported", result.stderr)
				self.assertEqual(self.start("li-" + provider, provider, "--limit", "1").returncode, 0)

	def test_top_model_needs_reason_and_limit(self):
		"""A top or deep model starts only with a reason and a context limit, for every provider."""
		for provider in PROGRAMS:
			with self.subTest(provider):
				job = "top-" + provider
				none = self.start(job, provider, "--model", "top")
				self.assertEqual(none.returncode, 2, none.stderr)
				self.assertIn("--model-reason", none.stderr)
				short = self.start(job, provider, "--model", "top", "--model-reason", "short", "--context-limit", "150000")
				self.assertEqual(short.returncode, 2, short.stderr)
				no_limit = self.start(job, provider, "--model", "top", "--model-reason", REASON)
				self.assertEqual(no_limit.returncode, 2, no_limit.stderr)
				self.assertIn("--context-limit is required", no_limit.stderr)
				self.assertFalse((self.work(job) / "argv.json").exists())
				done = self.start(job, provider, "--model", "top", "--model-reason", REASON, "--context-limit", "150000")
				self.assertEqual(done.returncode, 0, done.stderr)
				entry = self.entry(job)
				self.assertEqual((entry["model_reason"], entry["context_limit"]["tokens"]), (REASON, 150000))
				self.assertEqual(self.run_job("--follow-up", job, self.brief).returncode, 0)

	def test_reason_and_limit_from_the_brief(self):
		"""The MODEL and CONTEXT lines of a registered brief carry both."""
		model = "claude-opus-5-6"
		self.brief.write_text(f"1. MODEL: {model} (reason: {REASON})\n   CONTEXT: 160,000 tokens (manual override).\nDo it.\n", encoding="utf-8")
		result = self.start("briefed", "claude")
		self.assertEqual(result.returncode, 0, result.stderr)
		entry = self.entry("briefed")
		self.assertEqual((entry["model_reason"], entry["context_limit"]["tokens"]), (REASON, 160000))

	def test_gemini_window_stops_a_launch(self):
		"""The provider's refusal reaches the launcher's quota check."""
		with mock.patch.dict(os.environ, self.env):
			launch = tkit.load("master", folder=self.kit, register=True)._submod("agent_run").launch
		low = {"remaining_pct": 50, "windows": [{"slot": "gemini-5h", "remaining_pct": 1}]}
		with mock.patch.object(launch, "quota_snapshot", return_value=low):
			with self.assertRaises(launch.QuotaRefused):
				launch.check_quota("gemini")
			self.assertEqual(launch.check_quota("claude"), low)

	def test_context_limit_reaches_the_host(self):
		"""--context-limit sets the host's compaction point, in the brief and on a follow-up."""
		claude = providers.get_provider("claude")
		self.brief.write_bytes(b"   CONTEXT: 90,000 tokens (configured default).\nDo it.\n")
		first = self.start("ctx", "claude", "--context-limit", "120000")
		self.assertEqual(first.returncode, 0, first.stderr)
		args = self.argv("ctx")
		window = int(args[args.index("--autocompact") + 1])
		self.assertEqual(window, 154000, claude.NAME)
		self.assertIn("CONTEXT: 120,000 tokens (manual override)", (self.work("ctx") / "prompt.md").read_text(encoding="utf-8"))
		second = self.run_job("--follow-up", "ctx", self.brief, "--context-limit", "200000")
		self.assertEqual(second.returncode, 0, second.stderr)
		args = self.argv("ctx")
		self.assertEqual(args[args.index("--autocompact") + 1], "234000")
		self.assertEqual(self.entry("ctx")["context_limit"]["tokens"], 200000)
		bad = self.start("ctx-bad", "claude", "--context-limit", "12")
		self.assertEqual(bad.returncode, 2, bad.stderr)

	def test_effort_by_kind(self):
		"""agent_kind_efforts.<provider>.<kind> sets the effort; --effort wins; other providers keep theirs."""
		self.config({"agent_kind_efforts": {"claude": {"sweep": "low", "code": "max"}}})
		for job, args, effort in (("e1", ("--kind", "sweep"), "low"), ("e2", (), "max"), ("e3", ("--effort", "high"), "high")):
			result = self.start(job, "claude", *args)
			self.assertEqual(result.returncode, 0, result.stderr)
			argv = self.argv(job)
			self.assertEqual(argv[argv.index("--effort") + 1], effort, job)
		self.assertEqual(self.start("e4", "gpt").returncode, 0)
		self.assertNotIn('model_reasoning_effort="max"', self.argv("e4"))
		self.config({"agent_kind_efforts": {"claude": "max"}})
		bad = self.start("e5", "claude")
		self.assertEqual(bad.returncode, 2, bad.stderr)
		self.assertIn("agent_kind_efforts must map", bad.stderr)

	def test_effort_follows_the_weekly_allowance(self):
		"""31 and 30 % left keep the first effort, 29 % takes the second, unknown keeps the first; the start line says why."""
		self.config({"agent_kind_efforts": {"claude": {"code": {"effort": "max", "below": 30, "then": "low"}}}})
		quotas = self.state / "provider-quotas.json"
		for job, left, effort in (("a31", 31, "max"), ("a30", 30, "max"), ("a29", 29, "low"), ("au", None, "max")):
			quotas.unlink(missing_ok=True)
			if left is not None:
				quotas.write_text(json.dumps({"claude": {"remaining_pct": left, "window": "weekly"}}), encoding="utf-8")
			result = self.start(job, "claude")
			self.assertEqual(result.returncode, 0, result.stderr)
			argv = self.argv(job)
			self.assertEqual(argv[argv.index("--effort") + 1], effort, job)
			share = "unknown share" if left is None else "%d%%" % left
			self.assertIn(f"code effort {effort} (claude: {share} of the weekly allowance left, limit 30%)", result.stderr)

	def test_added_project_settings(self):
		"""A job of an added project runs with the home's hooks, permissions and the project's rules files."""
		settings = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "$CLAUDE_PROJECT_DIR/guard"}]}]},
		            "permissions": {"allow": ["Bash"]}}
		(self.root / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
		(self.other / "AGENTS.md").write_text("OTHER PROJECT RULES\n", encoding="utf-8")
		(self.other / ".mcp.json").write_text(json.dumps({"mcpServers": {"s": {"command": "x"}}}), encoding="utf-8")
		self.config({"projects": {"other": {"folder": str(self.other)}}})
		result = self.start("far", "claude", "--with-mcp", "s", "--project", "other")
		self.assertEqual(result.returncode, 0, result.stderr)
		args = self.argv("far")
		self.assertEqual(args.count("--settings"), 1, args)
		self.assertEqual(args[args.index("--setting-sources") + 1], "user")
		used = json.loads(Path(args[args.index("--settings") + 1]).read_text(encoding="utf-8"))
		self.assertEqual(used["hooks"]["PreToolUse"][0]["hooks"][0]["command"], PC.posix_path(str(self.root)) + "/guard")
		self.assertIn("Stop", used["hooks"], "the message hooks stay")
		self.assertEqual(used["permissions"]["allow"], ["Bash", "mcp__s__*"])
		rules = Path(args[args.index("--append-system-prompt-file") + 1]).read_text(encoding="utf-8")
		self.assertIn("OTHER PROJECT RULES", rules)
		self.assertEqual(Path((self.work("far") / "cwd.txt").read_text()), self.other)
		home = self.start("near", "claude")
		self.assertEqual(home.returncode, 0, home.stderr)
		self.assertNotIn("--setting-sources", self.argv("near"))

	def test_older_launcher_job_resumes(self):
		"""claude-session-id, claude-model, claude-start.json and claude-context-limit of an earlier launcher are read."""
		work = self.work("old")
		work.mkdir(parents=True)
		(work / "claude-session-id").write_text(SESSION + "\n")
		(work / "claude-model").write_text("claude-fake-1\n")
		(work / "claude-context-limit").write_text("130000\n")
		(work / "claude-start.json").write_text(json.dumps({"tools": ["Read"], "mcp": []}))
		result = self.run_job("--follow-up", "old", self.brief, "--provider", "claude", "--work-dir", work)
		self.assertEqual(result.returncode, 0, result.stderr)
		args = self.argv("old")
		self.assertEqual(args[args.index("--resume") + 1], SESSION)
		self.assertEqual(args[args.index("--model") + 1], "claude-fake-1")
		self.assertEqual(args[args.index("--tools") + 1], "Read")
		self.assertEqual(args[args.index("--autocompact") + 1], "164000")

	def test_older_registered_job_keeps_its_start(self):
		"""A registry entry without start options takes those of claude-start.json."""
		self.assertEqual(self.start("reg", "claude").returncode, 0)
		path = self.state / "procs.json"
		rows = json.loads(path.read_text(encoding="utf-8"))
		del rows[0]["agent_run"]["start"]
		rows[0].pop("context_limit", None)
		path.write_text(json.dumps(rows), encoding="utf-8")
		(self.work("reg") / "claude-start.json").write_text(json.dumps({"tools": ["Edit"], "mcp": []}))
		(self.work("reg") / "claude-context-limit").write_text("140000\n")
		self.assertEqual(self.run_job("--follow-up", "reg", self.brief).returncode, 0)
		args = self.argv("reg")
		self.assertEqual(args[args.index("--tools") + 1], "Edit")
		self.assertEqual(args[args.index("--autocompact") + 1], "174000")
		self.assertEqual(self.entry("reg")["context_limit"]["tokens"], 140000)


if __name__ == "__main__":
	unittest.main()
