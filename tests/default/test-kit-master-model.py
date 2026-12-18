"""Offline tests for the master-model warning and its display paths."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


KIT = Path(__file__).resolve().parents[2] / "session-master-kit"


def load(name, path):
	"""Load a kit module from its file without running the CLI."""
	return tkit.load_path(name, KIT / path)


P = load("test_master_model_providers", "providers/__init__.py")
TUNING = load("test_master_model_context_tuning", "context_tuning.py")
TUNING._REGISTRY = P


class MasterModelWarning(unittest.TestCase):
	"""Exercise the warning state using real provider records and isolated files."""

	def setUp(self):
		"""Create one master session, its local state folder and a fake inbox callback."""
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		state = self.root / "state"
		state.mkdir()
		self.main = self.root / "main.jsonl"
		self.lock = {"session_id": "main", "provider": "claude", "fence_token": 11}
		self.post = Mock(return_value=True)
		self.mod = load("test_master_model_maintenance", "maintenance.py")
		self.mod.M = SimpleNamespace(P=P, CONFIG={"master_model": "opusplan"}, STATE=state, PROJECT=str(self.root),
		                             _submod=lambda name: TUNING, _read_state_json=self.read_state,
		                             _write_state_json=P.PC.state_files().write_json)
		env = patch.dict(os.environ, CLAUDE_TRANSCRIPTS_DIR=str(self.root), CODEX_TRANSCRIPTS_DIR=str(self.root))
		env.start()
		self.addCleanup(env.stop)
		process = patch("subprocess.Popen", side_effect=AssertionError("model check started a process"))
		process.start()
		self.addCleanup(process.stop)

	def read_state(self, path, kind):
		"""Read state through the kit's JSON reader, using an empty value for a missing file."""
		_, data, _ = P.PC.state_files().load_json(path, kind)
		return data if data is not None else kind()

	def record(self, model, sidechain=False, path=None):
		"""Append a Claude assistant record to the chosen transcript."""
		with (path or self.main).open("a", encoding="utf-8") as out:
			out.write(json.dumps({"type": "assistant", "isSidechain": sidechain, "message": {"model": model}}) + "\n")

	def tick(self):
		"""Run one check and read the warning displayed by status for this lock."""
		self.mod.master_model_step(self.lock, self.post)
		return self.mod.master_model_warning(self.lock)

	def test_mid_warns_once(self):
		"""Use the real Sonnet request despite an Opus Plan preference, then suppress duplicate posts."""
		self.record("claude-sonnet-4-5")
		line = self.tick()
		self.assertEqual(line, "Master is using claude-sonnet-4-5 (mid tier). Expected a top or deep model (opus or fable). Use /model to switch models.")
		self.assertEqual(self.tick(), line)
		self.post.assert_called_once_with("task loop warning: " + line, 11)

	def test_top_and_deep_stay_quiet(self):
		"""Accept both premium tiers."""
		for model in ("claude-opus-4-5", "claude-fable-5-2"):
			with self.subTest(model=model):
				self.record(model)
				self.assertIsNone(self.tick())
		self.post.assert_not_called()

	def test_switch_to_top_clears_and_switch_back_warns_again(self):
		"""Clear the status warning after an Opus request and warn again on the same Sonnet model later."""
		self.record("claude-sonnet-4-5")
		line = self.tick()
		self.record("claude-opus-4-5")
		self.assertIsNone(self.tick())
		self.record("claude-sonnet-4-5")
		self.assertEqual(self.tick(), line)
		self.assertEqual(self.post.call_count, 2)

	def test_other_wrong_model_posts_immediately(self):
		"""Each observed change to a different wrong model produces a new warning."""
		for model, tier in (("claude-sonnet-4-5", "mid"), ("claude-haiku-4-5", "light"), ("claude-sonnet-4-5", "mid")):
			with self.subTest(model=model):
				self.record(model)
				self.assertIn("%s (%s tier)" % (model, tier), self.tick())
		self.assertEqual(self.post.call_count, 3)

	def test_unknown_quiet(self):
		"""Hide the warning for an unknown model without treating it as a confirmed switch to a premium tier."""
		self.record("mystery-v1")
		self.assertIsNone(self.tick())
		self.post.assert_not_called()
		self.record("claude-sonnet-4-5")
		self.assertIsNotNone(self.tick())
		self.record("mystery-v1")
		self.assertIsNone(self.tick())
		self.record("claude-sonnet-4-5")
		self.assertIsNotNone(self.tick())
		self.assertEqual(self.post.call_count, 1)

	def test_subagent_and_synthetic_records_ignored(self):
		"""Ignore a sub-agent file, inline sidechain and a synthetic response when finding the main model."""
		agents = self.root / "main" / "subagents"
		agents.mkdir(parents=True)
		self.record("claude-sonnet-4-5", path=agents / "agent-1.jsonl")
		self.assertIsNone(self.tick())
		self.record("claude-opus-4-5")
		self.record("claude-sonnet-4-5", sidechain=True)
		self.record("<synthetic>")
		self.assertIsNone(self.tick())
		self.post.assert_not_called()
		self.record("claude-sonnet-4-5")
		self.record("claude-opus-4-5", sidechain=True)
		self.record("<synthetic>")
		self.assertIn("claude-sonnet-4-5", self.tick())

	def test_switch_off_skips_transcript(self):
		"""Disable the check before the provider is consulted."""
		self.mod.M.CONFIG["task_loop"] = {"master_model_check": False}
		self.record("claude-sonnet-4-5")
		with patch.object(P.get_provider("claude"), "request_transcript") as transcript:
			self.assertIsNone(self.tick())
			transcript.assert_not_called()
		self.post.assert_not_called()

	def test_saved_tiers_and_equal_top_mid(self):
		"""Use saved model choices and suppress warnings for a tier table with the same top and mid model."""
		settings = self.mod.M.STATE / "general-settings.json"
		cases = (("sonnet, high", None), ("custom-premium", "custom-premium"))
		for top, expected in cases:
			settings.write_text(json.dumps({"model_tiers": {"claude": {"top": top, "mid": "sonnet", "deep": "custom-deep"}}}),
			                    encoding="utf-8")
			self.record("claude-sonnet-4-5")
			line = self.tick()
			if expected:
				self.assertIn(expected + " or custom-deep", line)
			else:
				self.assertIsNone(line)
		self.assertEqual(self.post.call_count, 1)

	def test_shared_premium_alias_and_specific_lower_tier(self):
		"""A shared model is premium, but a more specific lower-tier choice still warns."""
		self.mod.M.CONFIG["model_tiers"] = {"claude": {"top": "sonnet", "mid": "sonnet", "light": "claude-sonnet-lite"}}
		self.record("claude-sonnet-4-5")
		self.assertIsNone(self.tick())
		self.record("claude-sonnet-lite-4-5")
		self.assertIn("(light tier)", self.tick())
		self.record("claude-haiku-4-5")
		self.assertIn("(light tier)", self.tick())

	def test_configured_premium_models_take_precedence_over_family(self):
		"""A recognized model outside the configured premium choices warns even if its family is premium."""
		self.mod.M.CONFIG["model_tiers"] = {"claude": {"top": "custom-top", "deep": "custom-deep"}}
		self.record("claude-opus-4-5")
		self.assertIn("Expected a top or deep model (custom-top or custom-deep)", self.tick())
		self.record("custom-deep")
		self.assertIsNone(self.tick())

	def test_missing_premium_tiers_or_transcript(self):
		"""Skip a missing tier table or inaccessible transcript without a display or inbox warning."""
		self.record("claude-sonnet-4-5")
		with patch.object(P, "model_tiers", return_value={}):
			self.assertIsNone(self.tick())
		with patch.object(P, "model_tiers", return_value={"claude": {"top": "auto", "deep": "auto"}}):
			self.assertIsNone(self.tick())
		with patch.object(P.get_provider("claude"), "request_transcript", side_effect=OSError):
			self.assertIsNone(self.tick())
		self.post.assert_not_called()

	def test_no_master_or_other_session(self):
		"""Never use a transcript from another session or post in the absence of a lock."""
		self.record("claude-sonnet-4-5", path=self.root / "old.jsonl")
		self.assertIsNone(self.tick())
		self.lock = None
		self.assertIsNone(self.tick())
		self.post.assert_not_called()

	def test_session_identity_and_fence(self):
		"""Keep deduplication across a new claim of the same session but warn for a different session."""
		self.record("claude-sonnet-4-5")
		self.assertIsNotNone(self.tick())
		self.lock["fence_token"] = 12
		self.assertIsNotNone(self.tick())
		self.lock.update(session_id="next", fence_token=13)
		self.record("claude-sonnet-4-5", path=self.root / "next.jsonl")
		self.assertIsNotNone(self.tick())
		self.assertEqual([call.args[1] for call in self.post.call_args_list], [11, 13])

	def test_failed_post_can_retry(self):
		"""Keep the warning eligible when delivery was refused because the fence changed."""
		self.record("claude-sonnet-4-5")
		self.post.return_value = False
		self.assertIsNone(self.tick())
		self.post.return_value = True
		self.assertIsNotNone(self.tick())
		self.assertEqual(self.post.call_count, 2)

	def test_codex_reads_only_the_lock_thread_tail(self):
		"""Use the lock holder's Codex rollout and bounded tail without sniffing its header or opening sibling rollouts."""
		self.lock.update(provider="gpt", session_id="parent", thread_id="locked")
		for sid, model in (("parent", "gpt-6.3-astra"), ("locked", "gpt-6.2-sol"), ("agent", "gpt-6-luna")):
			log = self.root / ("rollout-2026-01-01-%s.jsonl" % sid)
			with log.open("w", encoding="utf-8") as out:
				out.write("x" * 1024 * 1024 + "\n")
				out.write(json.dumps({"type": "turn_context", "payload": {"model": model}}) + "\n")
		with patch.object(P, "detect_transcript_format", side_effect=AssertionError("transcript header sniffed")):
			line = self.tick()
		self.assertIn("gpt-6.2-sol (mid tier)", line)
		self.assertIn("gpt-6.3-astra", line)
		self.assertIn("/model", line)
		self.assertEqual(self.post.call_count, 1)

	def test_generic_switch_guidance(self):
		"""Give generic switch guidance when a host does not declare a command."""
		self.record("claude-sonnet-4-5")
		with patch.object(P.get_provider("claude"), "MODEL_SWITCH_COMMAND", ""):
			self.assertIn("Switch models in the provider's model selector.", self.tick())

	def test_providers_api_reads_current_model_and_switch(self):
		"""The Providers GET follows the transcript and current config even with a cached dashboard snapshot."""
		api = load("test_master_model_dashboard_api", "dashboard_api_v2.py")
		view = SimpleNamespace(_fmt_k=str, _render_provider_model_availability=Mock(return_value=""))
		master = self.mod.M
		master.load_config = Mock(return_value=master.CONFIG)
		master.read_lock = Mock(return_value=self.lock)
		master._submod = Mock(side_effect={"maintenance": self.mod, "context_tuning": TUNING}.__getitem__)
		master.flat = SimpleNamespace(submod=master._submod)
		api.bind({"M": master, "P": P, "_view": view, "_PROVIDER_LABELS": {}})
		snapshot = {"master": dict(self.lock, alive=True)}
		with patch.object(api, "_snapshot", return_value=snapshot):
			for model, enabled, warning in (
				("claude-sonnet-4-5", True, True),
				("claude-opus-4-5", True, False),
				("mystery-v1", True, False),
				("claude-sonnet-4-5", False, False),
				("claude-sonnet-4-5", True, True),
			):
				with self.subTest(model=model, enabled=enabled):
					self.record(model)
					master.load_config.return_value = {"task_loop": {"master_model_check": enabled}}
					rows = api.get_panel({}, {}, "providers")["providers"]
					warnings = {row["id"]: row["master_model_warning"] for row in rows if "master_model_warning" in row}
					self.assertEqual(set(warnings), {"claude"} if warning else set())
					if warning:
						for text in ("claude-sonnet-4-5 (mid tier)", "opus or fable", "/model"):
							self.assertIn(text, warnings["claude"])
			master.read_lock.return_value = None
			self.assertFalse(any("master_model_warning" in row for row in api.get_panel({}, {}, "providers")["providers"]))
		self.assertFalse((master.STATE / "master-model.json").exists())
		self.post.assert_not_called()


class StatusAndPrompt(unittest.TestCase):
	"""Exercise the live CLI views and the native prompt context without a task-loop tick."""
	@classmethod
	def setUpClass(cls):
		cls.master = tkit.load_path("test_master_model_cli", KIT / "master.py", register=True)

	def setUp(self):
		stack = ExitStack()
		self.addCleanup(stack.close)
		self.root = Path(stack.enter_context(TemporaryDirectory()))
		stack.enter_context(patch.dict(os.environ, CLAUDE_TRANSCRIPTS_DIR=str(self.root), CODEX_TRANSCRIPTS_DIR=str(self.root), MASTER_NO_PLUGINS="1"))
		for key in ("SESSION_MASTER_SESSION_ID", "SESSION_MASTER_FENCE_TOKEN", "CODEX_SESSION_ID", "CODEX_THREAD_ID"):
			os.environ.pop(key, None)
		self.lock = {"name": "lead", "pid": 123, "session_id": "main", "provider": "claude", "fence_token": 11}
		self.read_lock = stack.enter_context(patch.object(self.master, "read_lock", return_value=self.lock))
		self.owner_state = stack.enter_context(patch.object(self.master, "owner_state", return_value="alive"))
		self.pid = stack.enter_context(patch.object(self.master, "session_pid", return_value=123))
		stack.enter_context(patch.object(self.master, "CONFIG", {}))
		stack.enter_context(patch.object(self.master, "master_blocks", return_value="lead"))
		stack.enter_context(patch.object(self.master._submod("maintenance"), "hook_warning_line"))
		stack.enter_context(patch.object(self.master._submod("machine_runs"), "other_masters_line", return_value=None))
		self.warning = "WARNING: Master is using"

	def record(self, model):
		(self.root / "main.jsonl").write_text(json.dumps({"type": "assistant", "message": {"model": model}}) + "\n", encoding="utf-8")

	def status(self, command, *args):
		with redirect_stdout(io.StringIO()) as out:
			self.assertTrue(self.master.tooling_main(command, args))
		return out.getvalue()

	def prompt(self, **fields):
		payload = dict(hook_event_name="UserPromptSubmit", prompt="hi", session_id="main")
		payload.update(fields)
		with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), redirect_stdout(io.StringIO()) as out:
			self.assertEqual(self.master.prompt_hook(), 0)
		return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""

	def test_views_follow_live_model_without_inbox_state(self):
		for model, enabled, warns in (("claude-sonnet-4-5", True, True), ("claude-opus-4-5", True, False),
		                             ("claude-fable-5-2", True, False), ("mystery-v1", True, False),
		                             ("claude-haiku-4-5", False, False), ("claude-haiku-4-5", True, True)):
			with self.subTest(model=model, enabled=enabled):
				self.record(model)
				self.master.CONFIG["task_loop"] = {"master_model_check": enabled}
				for output in (self.status("status"), self.status("status-all"), self.status("status-all", "--full"), self.prompt()):
					self.assertEqual(self.warning in output, warns)
					if warns:
						self.assertIn(model, output)
		self.assertFalse((Path(self.master.STATE) / "master-model.json").exists())

	def test_prompt_only_warns_the_verified_master(self):
		self.record("claude-sonnet-4-5")
		self.assertIn(self.warning, self.prompt())
		self.assertNotIn(self.warning, self.prompt(agent_id="worker"))
		self.assertNotIn(self.warning, self.prompt(transcript_path=str(self.root / "main" / "subagents" / "agent-1.jsonl")))
		self.assertNotIn(self.warning, self.prompt(session_id="other"))
		self.pid.return_value = 456
		self.assertNotIn(self.warning, self.prompt())
		self.pid.return_value = 123
		self.owner_state.return_value = "unknown"
		self.assertNotIn(self.warning, self.prompt())
		self.assertNotIn(self.warning, self.status("status"))
		self.assertNotIn(self.warning, self.status("status-all"))
		self.read_lock.return_value = None
		self.owner_state.return_value = "none"
		self.assertNotIn(self.warning, self.status("status"))
		self.assertNotIn(self.warning, self.status("status-all"))
		self.assertNotIn(self.warning, self.prompt())

	def test_codex_prompt_uses_locked_thread(self):
		self.lock.update(provider="gpt", thread_id="locked")
		for sid, model in (("locked", "gpt-6.2-sol"), ("other", "gpt-6.3-astra")):
			(self.root / ("rollout-date-%s.jsonl" % sid)).write_text(json.dumps({"type": "turn_context", "payload": {"model": model}}) + "\n", encoding="utf-8")
		with patch.dict(os.environ, CODEX_THREAD_ID="locked"):
			self.assertIn("gpt-6.2-sol (mid tier)", self.prompt(provider="gpt"))
		with patch.dict(os.environ, CODEX_THREAD_ID="other"):
			self.assertNotIn(self.warning, self.prompt(provider="gpt"))


if __name__ == "__main__":
	unittest.main()
