#!/usr/bin/env python3
"""Offline model-tier effort tests."""
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
P = tkit.load_path("test_tier_providers", Path(tkit.kit_path("providers", folder=KIT)))


class TierEffort(unittest.TestCase):
	"""Check tier syntax, local provider data and the real brief and health commands."""

	def setUp(self):
		"""Create isolated project state and a predictable Codex cache."""
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		self.state = self.root / "state"
		self.state.mkdir()
		self.cache = self.root / "models_cache.json"
		self.env = dict(os.environ, CODEX_HOME=str(self.root), SESSION_MASTER_PROJECT_DIR=str(self.root),
		                SESSION_MASTER_DIR=str(self.state), OLLAMA_MODELS=str(self.root / "ollama"),
		                SESSION_MASTER_OLLAMA_HOST="127.0.0.1", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		                SESSION_MASTER_PROVIDER="gpt", MASTER_NO_PLUGINS="1", SESSION_MASTER_NO_TASK_LOOP="1")
		override = patch.dict(os.environ, self.env)
		override.start()
		self.addCleanup(override.stop)

	def cmd(self, *args):
		"""Run an isolated kit command with the work and state folders inside the test directory."""
		kit = self.root / "session-master-kit"
		if not (kit / "master.py").is_file():
			shutil.copytree(KIT, kit, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".state", "__pycache__"))
		return subprocess.run([sys.executable, "-I", "-B", str(kit / "master.py"), *args], cwd=self.root,
		                      env=self.env, encoding="utf-8", capture_output=True, timeout=150)

	def config(self, tiers):
		"""Write project configuration for the real CLI."""
		kit = self.root / "session-master-kit"
		kit.mkdir(exist_ok=True)
		(kit / "session-master-config.json").write_text(json.dumps({"model_tiers": tiers, "tooling": {
			"template": str(KIT / "templates" / "brief-template.md")}}), encoding="utf-8")

	def test_model_names(self):
		"""Tier callers continue to get bare names when config includes effort."""
		config = {"model_tiers": {"claude": {"mid": "opus, high"}}}
		self.assertEqual(P.model_tiers(config)["claude"]["mid"], "opus")
		self.assertEqual(P.model_tier_efforts(config)["claude"]["mid"], "high")

	def test_merge_all_tiers(self):
		"""Partial saves override the entire tier and omitted effort uses the CLI default."""
		config = {"model_tiers": {"claude": dict(top="opus, HIGH", mid="sonnet, medium", light="haiku, low", deep="fable, max")}}
		saved = {"model_tiers": {"claude": {"mid": "sonnet, auto", "light": "haiku"}}}
		self.assertEqual(P.model_tier_efforts(config, saved)["claude"], dict(top="high", mid="", light="", deep="max"))
		self.assertEqual(P.resolve_model_tier("top", "claude", config, saved), "opus")
		self.assertEqual(P.premium_tier("fable", "claude", P.model_tiers(config, saved)), "deep")
		self.assertEqual(P.model_rates(P.model_tiers(config)["claude"]["top"]), P.model_rates("opus"))

	def test_invalid_config(self):
		"""Unsupported efforts are reported once and treated as Auto while retaining the model."""
		config = {"model_tiers": {"claude": {"light": "haiku, excessive"}}}
		out = io.StringIO()
		with redirect_stderr(out):
			for _ in range(2):
				self.assertEqual(P.model_tier_efforts(config)["claude"]["light"], "")
		self.assertEqual(out.getvalue().count("Unknown effort 'excessive'"), 1)
		self.assertEqual(P.model_tiers(config)["claude"]["light"], "haiku")

	def test_provider_cli_args(self):
		"""All providers supply their documented CLI argument form or Auto only."""
		expected = {
			"claude": ["--effort", "high"], "gpt": ["-c", 'model_reasoning_effort="high"'],
			"gemini": ["--effort", "high"], "copilot": ["--reasoning-effort", "high"], "kiro": ["--effort", "high"],
			"ollama": ["--think=high"], "cline": ["--thinking", "high"], "aider": ["--reasoning-effort", "high"],
			"cursor": ["--model", "model[effort=high]"], "opencode": ["--model", "model#high"], "windsurf": [], "kimi": [],
		}
		self.assertEqual(set(P.PROVIDERS), set(expected))
		for pid, args in expected.items():
			with self.subTest(pid=pid):
				prov = P.provider(pid)
				self.assertEqual(prov.effort_args("model", "high"), args)
				self.assertEqual(prov.effort_args("model", ""), [])
				self.assertEqual("high" in prov.effort_levels("model"), bool(args))
		self.assertNotIn("xhigh", P.provider("claude").effort_levels("claude-sonnet-4-6"))
		self.assertEqual(P.parse_model_tier("model[context=1m,fast=false], high"), ("model[context=1m,fast=false]", "high"))
		self.assertEqual(P.provider("cursor").effort_args("model[context=1m,effort=low]", "high"),
		                 ["--model", "model[context=1m,effort=high]"])

	def test_codex_cache(self):
		"""Codex validates against the selected model and ignores damaged or missing caches."""
		gpt = P.provider("gpt")
		self.assertEqual(gpt.offered_models(), [])
		self.cache.write_text('[]', encoding="utf-8")
		self.assertEqual(gpt.offered_models(), [])
		self.cache.write_text(json.dumps({"models": [
			{"slug": "gpt-sample", "supported_reasoning_levels": [{"effort": "low"}, {"effort": "persistent"}]},
			{"slug": "hidden", "visibility": "hide", "supported_reasoning_levels": []},
			{"slug": "incomplete", "supported_reasoning_levels": None}, None,
		]}), encoding="utf-8")
		self.assertEqual(gpt.offered_models(), ["gpt-sample", "incomplete"])
		self.assertEqual(P.validate_effort("gpt", "gpt-sample", "PERSISTENT"), "persistent")
		self.assertEqual(P.validate_effort("gpt", "incomplete", "high"), "high")
		with self.assertRaisesRegex(ValueError, "Choose Auto, low, persistent"):
			P.validate_effort("gpt", "gpt-sample", "high")
		self.assertEqual(gpt.effort_levels("hidden"), [])

	def test_offline_model_lists(self):
		"""Model checks use on-disk lists and emit one warning for each affected tier."""
		self.config({"gpt": {"mid": "gpt-retired"}})
		self.assertNotIn("local model list", self.cmd("maintenance", "--dry-run", "--part", "health").stdout)
		self.cache.write_text(json.dumps({"models": [{"slug": P.DEFAULT_MODEL_TIERS["gpt"]["top"]}]}), encoding="utf-8")
		run = self.cmd("maintenance", "--dry-run", "--part", "health")
		self.assertEqual(run.returncode, 0, run.stderr)
		self.assertEqual(run.stdout.count("model_tiers.gpt.mid: 'gpt-retired'"), 1)
		self.assertEqual(run.stdout.count("model_tiers.gpt.light:"), 1)
		self.assertNotIn("model_tiers.gpt.top:", run.stdout)
		manifest = self.root / "ollama" / "manifests" / "registry.ollama.ai" / "library" / "gpt-oss" / "latest"
		manifest.parent.mkdir(parents=True)
		manifest.touch()
		prov = P.provider("ollama")
		with patch.object(P, "probe_ollama_models", side_effect=AssertionError("must be offline")):
			self.assertEqual(prov.offered_models(), ["gpt-oss", "gpt-oss:latest"])
			self.assertEqual(list(prov.effort_levels("gpt-oss")), ["low", "medium", "high"])

	def test_brief(self):
		"""A brief stores the effort and prints Claude's Agent instruction only when needed."""
		self.config({"claude": {"mid": "sonnet, medium"}})
		for job, flags, effort in (("test-default", [], "medium"), ("test-high", ["--effort", "high"], "high"),
		                           ("test-auto", ["--effort", "auto"], "")):
			with self.subTest(job=job):
				brief = self.root / (job + ".md")
				run = self.cmd("brief", job, "--provider", "claude", "--no-work-dir", "--write", str(brief), *flags)
				self.assertEqual(run.returncode, 0, run.stderr)
				text = brief.read_text(encoding="utf-8")
				entry = next(row for row in json.loads((self.state / "procs.json").read_text(encoding="utf-8")) if row["agent"].endswith("-" + job))
				self.assertEqual((entry["brief_model"], entry["brief_effort"]), ("sonnet", effort))
				self.assertIn("MODEL: sonnet", text)
				if effort:
					self.assertIn(f"EFFORT: {effort}. Set the Agent tool's `effort` field to `{effort}`.", text)
				else:
					self.assertNotIn("EFFORT:", text)
		run = self.cmd("brief", "test-bad", "--provider", "claude", "--effort", "excessive", "--no-register")
		self.assertNotEqual(run.returncode, 0)
		self.assertIn("Unknown effort", run.stderr)
		brief = self.root / "test-premium.md"
		run = self.cmd("brief", "test-premium", "--provider", "claude", "--model", "deep", "--effort", "max", "--context-limit", "research",
		               "--model-reason", "Review a complex architecture change", "--no-register", "--no-work-dir", "--write", str(brief))
		self.assertEqual(run.returncode, 0, run.stderr)
		text = brief.read_text(encoding="utf-8")
		self.assertIn("MODEL: fable (reason: Review a complex architecture change)", text)
		self.assertIn("EFFORT: max.", text)


if __name__ == "__main__":
	unittest.main()
