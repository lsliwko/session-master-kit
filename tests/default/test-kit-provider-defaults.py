#!/usr/bin/env python3
"""The provider settings of a new installation: what the installer writes, what the brief, the launcher, the routing text and the
dashboard show from it, that saved values win and that the window of the model caps a limit."""
import os
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import shutil
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import fixture_cli  # noqa: E402
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
RULES = {
	"claude": {"complexity": "very_high", "master_context": 500000, "agent_context": 230000, "research_context": "max",
	           "instructions": "Very suitable for session master (top tier) and coding tasks (mid tier). Most suitable for complex "
	                           "architecture and multi-file refactors."},
	"gpt": {"complexity": "high", "master_context": 272000, "agent_context": 120000,
	        "instructions": "Very suitable for reviews, especially joint reviews. Most suitable for terminal tasks, GitHub PRs, focused "
	                        "coding, graphics creation, session master with native fresh agents."},
	"gemini": {"complexity": "very_high", "agent_context": 200000,
	           "instructions": "Very suitable for research, huge context reads, GCP stacks."},
	"opencode": {"complexity": "medium", "instructions": "Terminal-first code editing and test execution."},
	"copilot": {"complexity": "medium", "instructions": "Quick code completions, repo search, and doc lookups."},
}
THRESHOLDS = {"warn_below_pct": 5.0, "block_below_pct": 2.0, "skip_exhausted": True}
PROBE = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import importlib.util
def load(name, rel):
	spec = importlib.util.spec_from_file_location(name, os.path.join(sys.argv[1], rel))
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod
P = load("providers", "providers/__init__.py") if "providers" not in sys.modules else sys.modules["providers"]
S = json.load(open(sys.argv[2]))
print(json.dumps({
	"claude_sonnet": P.agent_limits({}, "claude", "sonnet", S)[0],
	"claude_haiku": P.agent_limits({}, "claude", "haiku", S)[0],
	"claude_master": P.role_limit("claude", "master", {}, S, "opus")["tokens"],
	"claude_master_haiku": P.role_limit("claude", "master", {}, S, "haiku")["tokens"],
	"gpt_agent": P.agent_limits({}, "gpt", "gpt-6.2-sol", S)[0],
}))
"""


class ProviderDefaults(unittest.TestCase):
	"""One fresh installation shared by the checks."""

	@classmethod
	def setUpClass(cls):
		"""Install the kit into an empty project with an empty home folder."""
		cls.tmp = Path(tempfile.mkdtemp(prefix="kit-defaults-"))
		cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
		kit = cls.tmp / "kit"
		shutil.copytree(ROOT, kit, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "briefs",
		                                                        "session-master-config.json", "tests"))
		cls.repo = cls.tmp / "repo"
		for d in (".git", ".claude", "docs/agent-status"):
			(cls.repo / d).mkdir(parents=True)
		home = cls.tmp / "home"
		home.mkdir()
		cls.env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "MASTER_", "SESSION_MASTER_", "CONTEXT_CAP",
		                                                                  "MAIN_CONTEXT"))}
		cls.env.update(HOME=str(home), USERPROFILE=str(home), CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
		               MASTER_NO_STATS="1", SESSION_MASTER_PROVIDER="claude", PYTHONIOENCODING="utf-8")
		cls.run_kit(kit / "session-master-kit/master.py", "install", cls.repo)
		cls.installed = cls.repo / "session-master-kit"
		cls.settings = home / ".cache/claude-master/repo/general-settings.json"

	@classmethod
	def run_kit(cls, script, *args, stdin=None):
		"""Run a kit script and return its output; a failure fails the test."""
		r = fixture_cli.run([sys.executable, "-I", str(script)] + [str(a) for a in args], cwd=str(cls.repo), env=cls.env,
		                    input=stdin.encode() if stdin else None, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
		out = r.stdout.decode("utf-8", "replace")
		if r.returncode:
			raise AssertionError("%s %s: %s%s" % (script, args, out, r.stderr.decode("utf-8", "replace")))
		return out

	def saved(self):
		"""Return the saved provider settings."""
		return json.loads(self.settings.read_text(encoding="utf-8"))

	def probe(self, settings):
		"""Return the effective limits of the installed kit for SETTINGS."""
		path = self.tmp / "probe.json"
		path.write_text(json.dumps(settings), encoding="utf-8")
		return json.loads(self.run_kit_code(PROBE, self.installed, path))

	def run_kit_code(self, code, *args):
		"""Run Python CODE with ARGS in the test environment."""
		script = self.tmp / "probe.py"
		script.write_text(code, encoding="utf-8")
		return self.run_kit(script, *args)

	def test_installer_writes_the_defaults(self):
		"""Rules and quota thresholds of a fresh installation."""
		settings = self.saved()
		self.assertEqual(settings["provider_rules"], RULES)
		self.assertEqual(settings["quota_thresholds"], THRESHOLDS)

	def test_launcher_limits_and_window_cap(self):
		"""The launcher limits follow the saved values; a smaller window caps them."""
		self.assertEqual(self.probe(self.saved()), {"claude_sonnet": 230000, "claude_haiku": 166000, "claude_master": 500000,
		                                            "claude_master_haiku": 166000, "gpt_agent": 120000})

	def test_saved_value_wins(self):
		"""A value saved by an installation is used, not the default."""
		settings = self.saved()
		settings["provider_rules"]["claude"]["agent_context"] = 90000
		self.assertEqual(self.probe(settings)["claude_sonnet"], 90000)

	def test_brief_routing_and_dashboard(self):
		"""The brief names the limit, the routing text the instructions, the dashboard the values and the reset defaults."""
		brief = self.run_kit(self.installed / "master.py", "brief", "job-a", "--provider", "claude")
		self.assertIn("briefs/", brief)
		text = (self.repo / brief.split("written to ")[1].split()[0]).read_text(encoding="utf-8")
		self.assertIn("CONTEXT: 230,000 tokens", text)
		prompt = json.dumps({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "hi", "cwd": str(self.repo)})
		routing = self.run_kit(self.installed / "main-context-hook.py", stdin=prompt)
		for pid in ("claude", "gpt"):
			self.assertIn(RULES[pid]["instructions"], routing)
		got = json.loads(self.run_kit_code(
			"import importlib.util, json, os, sys\n"
			"spec = importlib.util.spec_from_file_location('dashboard', os.path.join(sys.argv[1], 'dashboard.py'))\n"
			"d = importlib.util.module_from_spec(spec)\nsys.path.insert(0, sys.argv[1])\nspec.loader.exec_module(d)\n"
			"g = d._read_general_settings()\n"
			"print(json.dumps([g['default_provider_rules'], g['quota_thresholds'], g['providers_catalog']]))", self.installed))
		defaults, thresholds, catalog = got
		for pid, rule in RULES.items():
			self.assertEqual(defaults[pid], rule, pid)
		self.assertEqual(thresholds, THRESHOLDS)
		rows = {p["id"]: p for p in catalog}
		for pid, rule in RULES.items():
			shown = dict(rule, research_context=966000) if "research_context" in rule else dict(rule)	# "max": window - 34000
			if pid == "gpt":
				shown["master_context"] = 238000	# the window of the model in use (272,000) - 34000
			self.assertEqual({k: rows[pid].get(k) for k in rule}, shown, pid)


if __name__ == "__main__":
	sys.argv = sys.argv[:1]
	unittest.main()
