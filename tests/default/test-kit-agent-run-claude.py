#!/usr/bin/env python3
"""Offline agent jobs through `claude -p` with a fake Claude command, plus the launch-mode default."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
PC = tkit.kit_loader(Path(tkit.kit_path("kit_loader", folder=KIT))).load("test_platform", tkit.kit_path("platform_compat", folder=KIT))

SESSION = "0211a7af-e029-41ed-9da0-61a4cbf524e3"
FAKE = r'''
import json, os, pathlib, shutil, subprocess, sys, time
args = sys.argv[1:]
work = pathlib.Path(os.environ["SMK_AGENT_WORK"])
mode = os.environ.get("FAKE_MODE", "ok")
assert args[0] == "-p" and str(work / "prompt.md") in args[1], args
assert args[args.index("--output-format") + 1] == "json"
banned = ("--bare", "--safe-mode", "--permission-mode", "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
          "--setting-sources", "--no-session-persistence")
assert not [a for a in args if a in banned], args
# The delivery hooks of the master's messages, added to the settings of the project and the user
assert args[args.index("--settings") + 1] == str(work / "mail" / "settings.json"), args
add = args.index("--add-dir")
assert args[add + 1] == str(work) and args[add + 2] == os.environ["EXPECT_INDEX"], args
assert os.environ["SESSION_MASTER_RAG_DIR"] == os.environ["EXPECT_RAG"], "index folder"
for name in os.environ:
	assert name not in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT", "AI_AGENT") and not name.startswith(
		("CLAUDE_CODE_SESSION_", "CLAUDE_CODE_CHILD_", "CLAUDE_CODE_MESSAGING_")), name
assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == "subscription"
assert ("ANTHROPIC_API_KEY" in os.environ) == bool(os.environ.get("EXPECT_LOGIN")), "key"
assert os.environ["SESSION_MASTER_PROJECT_DIR"] == os.environ["CLAUDE_PROJECT_DIR"]
git = shutil.which("git")
assert pathlib.Path(git).parent == work / ".git-guard", git
assert subprocess.call([git, "push"]) == 1
resume = "--resume" in args
if resume:
	assert args[args.index("--resume") + 1] == os.environ["FAKE_SESSION"]
(work / "argv.json").write_text(json.dumps(args))
(work / "names.json").write_text(json.dumps(sorted(n for n in os.environ if n.startswith(("ZZ_", "OPENAI_")))))
print("diagnostic", file=sys.stderr)
if mode == "sleep":
	time.sleep(30)
doc = {"type": "result", "subtype": "success", "is_error": False, "result": "follow-up report" if resume else "initial report",
       "session_id": os.environ["FAKE_SESSION"],
       "usage": {"input_tokens": 2, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000, "output_tokens": 4},
       "modelUsage": {"claude-haiku-5-5": {}}}
if mode == "nosession":
	del doc["session_id"]
if mode == "error":
	doc.update(is_error=True, result="API error")
if mode == "garbage":
	print("not json")
	sys.exit(0)
# Like the CLI: each time the session is woken after its end adds a result that counts only that part; json prints the last message,
# json with --verbose all of them.
legs = [doc]
if mode == "woken":
	legs.insert(0, dict(doc, result="first part", usage={"input_tokens": 10, "cache_creation_input_tokens": 200, "cache_read_input_tokens": 3000,
	                                                     "output_tokens": 40}))
if "--verbose" in args:
	print(json.dumps([{"type": "system", "subtype": "init", "session_id": os.environ["FAKE_SESSION"]}] + legs))
else:
	print(json.dumps(legs[-1]))
sys.exit(int(os.environ.get("RC", 0)))
'''


class AgentRunClaude(unittest.TestCase):
	"""Run the actual CLI against a fake `claude` on an isolated PATH."""

	def setUp(self):
		"""Create a temporary project, empty state and the fake executables."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		self.bin = self.root / "bin"
		self.bin.mkdir()
		self.kit = self.root / "session-master-kit"
		tkit.copy_kit(self.kit, KIT, skip=(".state", "plugins", "session-master*.json", "__pycache__"))
		self.state = self.root / "state"
		self.state.mkdir()
		self.work = self.state / "agents" / "job"
		self.brief = self.root / "brief.md"
		self.brief.write_bytes(b"Do the job.\n")
		self.env = dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(self.root), SESSION_MASTER_DIR=str(self.state), MASTER_NO_PLUGINS="1",
		                SESSION_MASTER_RAG_DIR=str(self.root / "index dir"), FAKE_SESSION=SESSION,
		                PATH=str(self.bin) + os.pathsep + str(Path(sys.executable).parent))
		for name in [n for n in self.env if n.startswith(("CLAUDE", "SESSION_MASTER_")) or n in ("AI_AGENT", "FAKE_MODE", "RC", "EXPECT_LOGIN")]:
			if name not in ("SESSION_MASTER_PROJECT_DIR", "SESSION_MASTER_DIR", "SESSION_MASTER_RAG_DIR"):
				self.env.pop(name)
		# The parent session's identity and key, which a child agent must not receive; the subscription token stays.
		self.env.update(CLAUDE_CODE_SESSION_ID="parent-session", CLAUDECODE="1", CLAUDE_CODE_ENTRYPOINT="cli", CLAUDE_PID="1",
		                CLAUDE_CODE_MESSAGING_TOKEN="t", CLAUDE_CODE_CHILD_SESSION="1", AI_AGENT="x",
		                CLAUDE_CODE_OAUTH_TOKEN="subscription", ANTHROPIC_API_KEY="sk-test")
		self.env["EXPECT_RAG"] = self.env["EXPECT_INDEX"] = self.env["SESSION_MASTER_RAG_DIR"]
		self.fake("claude", FAKE)
		self.fake("git", "import sys\nsys.exit(7)\n")

	def fake(self, name, source):
		"""Write a Python executable and its cmd launcher."""
		path = self.bin / name
		path.write_bytes(("#!/usr/bin/env python3\n" + source).encode())
		PC.apply_mode(str(path), 0o755)
		path.with_suffix(".cmd").write_bytes(f'@"{sys.executable}" -I "%~dp0{name}" %*\r\n'.encode())
		self.assertEqual(Path(shutil.which(name, path=self.env["PATH"])).parent, self.bin)

	def run_job(self, *args, config=None):
		"""Run master agent-run with the requested config and argv."""
		(self.kit / "session-master-config.json").write_text(json.dumps(config or {}), encoding="utf-8")
		return subprocess.run([sys.executable, "-I", self.kit / "master.py", "agent-run", *args], cwd=self.root,
		                      capture_output=True, env=self.env, timeout=60, encoding="utf-8")

	def rows(self):
		"""Read the per-run records in append order."""
		return [json.loads(line) for line in (self.state / "agent-runs.jsonl").read_text(encoding="utf-8").splitlines()]

	def argv(self):
		"""Return the arguments the fake received."""
		return json.loads((self.work / "argv.json").read_text(encoding="utf-8"))

	@staticmethod
	def lean(args):
		"""Return (tools, MCP config) of a lean start, or None for the CLI's normal start."""
		flags = ("--disable-slash-commands", "--strict-mcp-config", "--mcp-config", "--tools")
		if not any(flag in args for flag in flags):
			return None
		assert all(flag in args for flag in flags), args
		return args[args.index("--tools") + 1], args[args.index("--mcp-config") + 1]

	def test_run_and_follow_up(self):
		"""Model, effort and session round trip; the report, tokens and a clean child environment are recorded."""
		first = self.run_job("job", self.brief, "--provider", "claude", "--model", "haiku", "--effort", "low")
		self.assertEqual(first.returncode, 0, first.stderr)
		self.assertIn("initial report", first.stdout)
		args = self.argv()
		self.assertEqual(args[args.index("--model") + 1], "haiku")
		self.assertEqual(args[args.index("--effort") + 1], "low")
		self.assertNotIn("--resume", args)
		self.assertEqual(self.lean(args), ("Bash,Read,Edit,Write", '{"mcpServers":{}}'))
		self.assertIn("diagnostic", (self.work / "claude.stderr.log").read_text())
		self.assertEqual((self.work / "report.md").read_text(), "initial report")
		entry = json.loads((self.state / "procs.json").read_text(encoding="utf-8"))[0]
		self.assertEqual((entry["agent_id"], entry["observed_model"], entry["worker_tokens"]), (SESSION, "claude-haiku-5-5", 1106))
		self.brief.write_bytes(b"Follow up.\n")
		second = self.run_job("--follow-up", "job", self.brief)
		self.assertEqual(second.returncode, 0, second.stderr)
		args = self.argv()
		self.assertEqual(args[args.index("--resume") + 1], SESSION)
		self.assertEqual(args[args.index("--effort") + 1], "low")
		self.assertEqual(self.lean(args), ("Bash,Read,Edit,Write", '{"mcpServers":{}}'))
		self.assertEqual((self.work / "prompt.md").read_bytes(), b"Follow up.\n")
		self.assertEqual((self.work / "report.md").read_text(), "follow-up report")
		for row, follow_up in zip(self.rows(), (False, True)):
			self.assertEqual((row["provider"], row["session"], row["tokens"], row["status"], row["exit"], row["follow_up"]),
			                 ("claude", SESSION, 1106, "SUCCESS", 0, follow_up))

	def test_woken_session_counts_every_part(self):
		"""A session woken again after its end (a background task finished) reports one result per part: the tokens add up."""
		self.env["FAKE_MODE"] = "woken"
		result = self.run_job("job", self.brief, "--provider", "claude")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual((self.work / "report.md").read_text(), "initial report")
		self.assertEqual((self.rows()[-1]["tokens"], self.rows()[-1]["status"]), (1106 + 3250, "SUCCESS"))

	def test_environment_unit(self):
		"""The child environment drops session variables of the master and the API key, keeps everything else."""
		sys.path.insert(0, str(KIT))
		try:
			import providers
			provider = providers.get_provider("claude")
		finally:
			sys.path.remove(str(KIT))
		base = dict(PATH="p", CLAUDE_SESSION_PID="1", SESSION_MASTER_PID="1", SESSION_MASTER_FENCE_TOKEN="2", SESSION_MASTER_SESSION_ID="3",
		            SESSION_MASTER_PROVIDER="claude", SESSION_MASTER_DIR="d", CLAUDE_PROJECT_DIR="r", ANTHROPIC_API_KEY="k", ANTHROPIC_AUTH_TOKEN="t")
		self.assertEqual(provider.agent_environment(base, {}), dict(PATH="p", SESSION_MASTER_DIR="d", CLAUDE_PROJECT_DIR="r", BASH_MAX_OUTPUT_LENGTH="10000"))
		self.assertEqual(provider.agent_environment(base, {"agent_api_keys": {"claude": False}}).get("ANTHROPIC_API_KEY"), None)
		kept = provider.agent_environment(base, {"agent_api_keys": {"claude": True}})
		self.assertEqual((kept.get("ANTHROPIC_API_KEY"), kept.get("ANTHROPIC_AUTH_TOKEN"), "SESSION_MASTER_PID" in kept), ("k", "t", False))

	def test_api_key_only_when_configured(self):
		"""The subscription login is the default; a project can pass the API key on."""
		self.env["EXPECT_LOGIN"] = "1"
		denied = self.run_job("job", self.brief, "--provider", "claude")
		self.assertNotEqual(denied.returncode, 0)
		self.assertIn("AssertionError", (self.work / "claude.stderr.log").read_text())
		shutil.rmtree(self.state)
		self.state.mkdir()
		allowed = self.run_job("job", self.brief, "--provider", "claude", config={"agent_api_keys": {"claude": True}})
		self.assertEqual(allowed.returncode, 0, allowed.stderr)

	def test_secrets_stay_out(self):
		"""The agent starts without names and values that look like secrets; the log names them, a project lists what it needs."""
		self.env.update(ZZ_CLOUD_TOKEN="hidden-1", ZZ_DB_URL="db://u:hidden-2@host", ZZ_NEEDED_KEY="hidden-3", ZZ_PLAIN="x", OPENAI_API_KEY="hidden-4")
		for name in [n for n in self.env if n not in ("PATH", "HOME") and tkit.agent_env().secret(n, self.env[n])
		             and not n.startswith(("ZZ_", "OPENAI_", "CLAUDE_", "ANTHROPIC_"))]:
			self.env.pop(name)
		config = {"agent_env": ["ZZ_NEEDED_KEY"]}
		note = "session-master: variables left out because they look like secrets: OPENAI_API_KEY, ZZ_CLOUD_TOKEN, ZZ_DB_URL"
		for args in (("job", self.brief, "--provider", "claude"), ("--follow-up", "job", self.brief)):
			result = self.run_job(*args, config=config)
			self.assertEqual(result.returncode, 0, result.stderr)
			self.assertEqual(json.loads((self.work / "names.json").read_text()), ["ZZ_NEEDED_KEY", "ZZ_PLAIN"])
			log = (self.work / "claude.log").read_text(encoding="utf-8")
			self.assertEqual(log.splitlines()[0], note)
			self.assertNotIn("hidden", log)

	def test_secrets_of_an_added_project(self):
		"""An added project has its own list; with nothing left out the log has no line about it."""
		other = tempfile.TemporaryDirectory()
		self.addCleanup(other.cleanup)
		for name in [n for n in self.env if n not in ("PATH", "HOME") and tkit.agent_env().secret(n, self.env[n])
		             and not n.startswith(("CLAUDE_", "ANTHROPIC_"))]:
			self.env.pop(name)
		self.env.update(SESSION_MASTER_PROJECT_ID="other", ZZ_NEEDED_KEY="hidden",
		                EXPECT_INDEX=os.path.join(self.env["SESSION_MASTER_RAG_DIR"], "projects", "other"))
		self.env.pop("ANTHROPIC_API_KEY")
		self.env.pop("CLAUDE_CODE_MESSAGING_TOKEN")
		config = {"agent_env": ["ZZ_HOME_KEY"], "projects": {"other": {"folder": str(Path(other.name).resolve()), "agent_env": ["ZZ_NEEDED_KEY"]}}}
		result = self.run_job("job", self.brief, "--provider", "claude", config=config)
		err = self.work / "claude.stderr.log"
		self.assertEqual(result.returncode, 0, result.stderr + (err.read_text() if err.is_file() else ""))
		self.assertEqual(json.loads((self.work / "names.json").read_text()), ["ZZ_NEEDED_KEY"])
		self.assertNotIn("variables left out", (self.work / "claude.log").read_text(encoding="utf-8"))

	def test_failures(self):
		"""A failing exit, an error result, a missing session ID and unparsable output end as failed runs."""
		for mode, rc, status in (("ok", "3", "FAILED"), ("error", "0", "FAILED"), ("nosession", "0", "BROKEN_JSON"), ("garbage", "0", "BROKEN_JSON")):
			with self.subTest(mode=mode):
				shutil.rmtree(self.state)
				self.state.mkdir()
				self.env.update(FAKE_MODE=mode, RC=rc)
				result = self.run_job("job", self.brief, "--provider", "claude")
				self.assertNotEqual(result.returncode, 0, result.stderr)
				self.assertEqual(self.rows()[-1]["status"], status)

	def test_timeout(self):
		"""The shared deadline ends a running child with status TIMEOUT."""
		self.env["FAKE_MODE"] = "sleep"
		result = self.run_job("job", self.brief, "--provider", "claude", "--limit", "0.02")
		self.assertEqual(result.returncode, 124, result.stderr)
		self.assertEqual((self.rows()[0]["status"], self.rows()[0]["exit"]), ("TIMEOUT", 124))

	def test_extra_arguments(self):
		"""Only directories, turn and budget caps and an appended prompt pass; permission and hook switches are refused."""
		ok = self.run_job("job", self.brief, "--provider", "claude", "--provider-arg=--max-turns", "--provider-arg=5")
		self.assertEqual(ok.returncode, 0, ok.stderr)
		args = self.argv()
		self.assertEqual(args[args.index("--max-turns") + 1], "5")
		for bad in ("--dangerously-skip-permissions", "--permission-mode=bypassPermissions", "--bare", "--model=opus"):
			with self.subTest(bad=bad):
				result = self.run_job("other", self.brief, "--provider", "claude", "--provider-arg=" + bad)
				self.assertNotEqual(result.returncode, 0)
				self.assertIn("unsupported Claude launch option", result.stderr)

	def test_lean_start(self):
		"""Lean by default; the config switches it off or lists tools; per-job options add tools, MCP servers or the full start."""
		cases = (((), {}, ("Bash,Read,Edit,Write", '{"mcpServers":{}}')),
		         ((), {"agent_lean_start": {"claude": False}}, None),
		         (("--with-tools", "WebSearch"), {"agent_lean_start": {"claude": False}}, None),
		         ((), {"agent_lean_start": {"claude": ["Read", "Bash"]}}, ("Read,Bash", '{"mcpServers":{}}')),
		         (("--with-tools", "WebSearch,WebFetch,Bash"), {}, ("Bash,Read,Edit,Write,WebSearch,WebFetch", '{"mcpServers":{}}')),
		         (("--full",), {}, None))
		for extra, config, expected in cases:
			with self.subTest(extra=extra, config=config):
				result = self.run_job("job", self.brief, "--provider", "claude", *extra, config=config)
				self.assertEqual(result.returncode, 0, result.stderr)
				self.assertEqual(self.lean(self.argv()), expected)
				self.assertFalse((self.work / "claude-mcp.json").exists())
				shutil.rmtree(self.state)
				self.state.mkdir()
		for extra, config, message in ((("--full", "--with-tools", "WebFetch"), {}, "--full already includes"),
		                               (("--with-tools", "Web Search"), {}, "invalid tool name"),
		                               (("--with-tools", "Bash,"), {}, "empty name"),
		                               (("--with-mcp", "game"), {}, "MCP server 'game' is not in"),
		                               ((), {"agent_lean_start": {"claude": "yes"}}, "agent_lean_start.claude must be"),
		                               ((), {"agent_lean_start": True}, "agent_lean_start must map")):
			with self.subTest(extra=extra, config=config):
				result = self.run_job("job", self.brief, "--provider", "claude", *extra, config=config)
				self.assertEqual(result.returncode, 2, result.stderr)
				self.assertIn(message, result.stderr)
				self.assertFalse((self.state / "procs.json").exists())

	def test_with_mcp_and_resume(self):
		"""--with-mcp passes only the named servers of .mcp.json; a follow-up keeps the first part's options and refuses new ones."""
		game = {"command": "node", "args": ["tools/game.mjs"], "env": {"PORT": "1"}}
		(self.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"game": game, "search": {"command": "search"}}}), encoding="utf-8")
		first = self.run_job("job", self.brief, "--provider", "claude", "--with-mcp", "game", "--with-tools", "WebFetch")
		self.assertEqual(first.returncode, 0, first.stderr)
		config = self.work / "claude-mcp.json"
		self.assertEqual(self.lean(self.argv()), ("Bash,Read,Edit,Write,WebFetch", str(config)))
		self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {"mcpServers": {"game": game}})
		entry = json.loads((self.state / "procs.json").read_text(encoding="utf-8"))[0]
		self.assertEqual(entry["agent_run"]["start"], {"tools": ["Bash", "Read", "Edit", "Write", "WebFetch"], "mcp": ["game"]})
		config.unlink()
		refused = self.run_job("--follow-up", "job", self.brief, "--with-tools", "WebSearch")
		self.assertEqual(refused.returncode, 2)
		self.assertIn("keeps the start options", refused.stderr)
		second = self.run_job("--follow-up", "job", self.brief)
		self.assertEqual(second.returncode, 0, second.stderr)
		args = self.argv()
		self.assertIn("--resume", args)
		self.assertEqual(self.lean(args), ("Bash,Read,Edit,Write,WebFetch", str(config)))
		self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {"mcpServers": {"game": game}})

	def test_resume_of_run_without_start_options(self):
		"""A run saved before start options existed started normally, so its follow-up starts normally too."""
		first = self.run_job("job", self.brief, "--provider", "claude")
		self.assertEqual(first.returncode, 0, first.stderr)
		procs = self.state / "procs.json"
		rows = json.loads(procs.read_text(encoding="utf-8"))
		del rows[0]["agent_run"]["start"]
		procs.write_text(json.dumps(rows), encoding="utf-8")
		second = self.run_job("--follow-up", "job", self.brief)
		self.assertEqual(second.returncode, 0, second.stderr)
		self.assertIn("--resume", self.argv())
		self.assertIsNone(self.lean(self.argv()))

	def test_start_options_other_providers(self):
		"""Providers without a proven lean start keep their normal start and refuse the Claude-only options."""
		sys.path.insert(0, str(KIT))
		try:
			import providers
		finally:
			sys.path.remove(str(KIT))
		for name in ("gpt", "gemini", "kimi"):
			provider = providers.get_provider(name)
			self.assertIsNone(provider.agent_start({}, str(self.root), full=True))
			self.assertEqual(provider.agent_start_args(["x"], None, str(self.root), str(self.work)), ["x"])
			with self.assertRaisesRegex(ValueError, "only supported for Claude"):
				provider.agent_start({}, str(self.root), tools=["WebFetch"])

	def test_launch_mode_default(self):
		"""Claude starts separate processes by default; a saved choice wins and other providers keep their defaults."""
		sys.path.insert(0, str(KIT))
		try:
			from smk.providers.models import agent_launch_mode
		finally:
			sys.path.remove(str(KIT))
		self.assertEqual(agent_launch_mode("claude", {}), "process")
		self.assertEqual(agent_launch_mode("claude", {"agent_launch_modes": {"gpt": "process"}}), "process")
		for mode in ("auto", "native_fresh", "native_inherited"):
			self.assertEqual(agent_launch_mode("claude", {"agent_launch_modes": {"claude": mode}}), mode)
		self.assertEqual(agent_launch_mode("claude", {"agent_launch_modes": {"claude": "bogus"}}), "process")
		self.assertEqual((agent_launch_mode("gpt", {}), agent_launch_mode("gemini", {})), ("native_fresh", "auto"))

	def test_brief_advises_process_until_saved(self):
		"""Briefs for Claude name agent-run by default and honour a saved native choice."""
		def advice():
			"""Write a Claude brief for the job and return the launch advice printed on stderr."""
			target = self.root / "draft.md"
			return subprocess.run([sys.executable, "-I", self.kit / "master.py", "brief", "opening", "--no-register", "--kind", "text",
			                       "--provider", "claude", "--write", target], cwd=self.root, capture_output=True, env=self.env,
			                      timeout=60, encoding="utf-8").stderr
		self.assertIn("agent-run JOB FILE --provider claude", advice())
		self.state.joinpath("general-settings.json").write_text(json.dumps({"agent_launch_modes": {"claude": "auto"}}), encoding="utf-8")
		self.assertNotIn("agent-run JOB FILE", advice())


load_tests = tkit.load_shard


if __name__ == "__main__":
	unittest.main()
