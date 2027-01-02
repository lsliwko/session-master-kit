#!/usr/bin/env python3
"""One hard context limit per provider and role (master, sub-agent, research), the host settings derived from it and the
mandatory limit of top/deep jobs."""
import contextlib
import io
import json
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

P = tkit.load("providers")
KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
FUTURE = "zz-future-model-9"	# a model id no provider table knows
ENV_KEYS = ("MAIN_CONTEXT_HARD", "CONTEXT_CAP_TOKENS", "MAIN_CONTEXT_SOFT")


def known_model(owner):
	"""Return a model id whose window OWNER knows, or None."""
	return next(iter(owner.MODEL_WINDOWS), None)


class RoleLimits(unittest.TestCase):
	"""The resolver alone, without hooks or CLI."""

	def setUp(self):
		"""Remove the limit settings from the environment."""
		patcher = mock.patch.dict(os.environ, {})
		patcher.start()
		self.addCleanup(patcher.stop)
		for key in ENV_KEYS:
			os.environ.pop(key, None)

	def test_every_provider_role_and_model_has_a_limit(self):
		"""Every registered provider gives a positive limit for each role, for a known, a future and no model."""
		for owner in P.iter_providers():
			for role in P.ROLES:
				for model in (known_model(owner), FUTURE, None):
					with self.subTest(provider=owner.NAME, role=role, model=model):
						got = P.role_limit(owner.NAME, role, {}, {}, model=model)
						self.assertGreater(got["tokens"], 0)
						window = got["window"]
						if role in ("research", "review"):
							self.assertEqual(got["source"], "max" if window else "max (window unknown: sub-agent limit)")
							expected = window - P.HOST_MARGIN if window else P.ROLE_DEFAULT
							if role == "review" and window:	# a review may reach above the default window
								self.assertGreaterEqual(got["tokens"], expected)
								expected = got["tokens"]
						else:
							self.assertEqual(got["source"], "default")
							expected = min(P.ROLE_DEFAULT, window - P.HOST_MARGIN) if window else P.ROLE_DEFAULT
						self.assertEqual(got["tokens"], expected)

	def test_precedence(self):
		"""env > per-task override > research_context (research) > provider rule > config > default."""
		settings = {"provider_rules": {"claude": {"master_context": 160000, "agent_context": 170000, "research_context": 300000}}}
		config = {"main_context": {"hard": 180000}, "context_cap": {"tokens": 190000}}
		model = "claude-sonnet-5-5"
		self.assertEqual(P.role_limit("claude", "master", config, {}, model)["tokens"], 180000)
		self.assertEqual(P.role_limit("claude", "agent", config, {}, model)["source"], "config")
		self.assertEqual(P.role_limit("claude", "master", config, settings, model)["tokens"], 160000)
		self.assertEqual(P.role_limit("claude", "agent", config, settings, model)["tokens"], 170000)
		self.assertEqual(P.role_limit("claude", "research", config, settings, model)["tokens"], 300000)
		got = P.role_limit("claude", "agent", config, settings, model, override=210000)
		self.assertEqual((got["tokens"], got["source"]), (210000, "override"))
		got = P.role_limit("claude", "agent", config, settings, model, override="research")
		self.assertEqual((got["tokens"], got["source"]), (300000, "override (research)"))
		os.environ["CONTEXT_CAP_TOKENS"] = "120000"
		self.assertEqual(P.role_limit("claude", "agent", config, settings, model, override=210000)["source"], "env")
		os.environ["MAIN_CONTEXT_HARD"] = "130000"
		self.assertEqual(P.role_limit("claude", "master", config, settings, model)["tokens"], 130000)

	def test_window_caps_every_value(self):
		"""A value above the window minus the host margin is cut to it (gpt-6: 272000 -> 238000)."""
		settings = {"provider_rules": {"gpt": {"master_context": 272000, "agent_context": 400000}}}
		self.assertEqual(P.role_limit("gpt", "agent", {}, settings, "gpt-6-luna")["tokens"], 272000 - P.HOST_MARGIN)
		self.assertEqual(P.role_limit("gpt", "master", {}, settings, "gpt-6-luna")["tokens"], 272000 - P.HOST_MARGIN)
		self.assertEqual(P.role_limit("gpt", "master", {}, settings, "gpt-6-luna")["wanted"], 272000)
		self.assertEqual(P.role_limit("gpt", "master", {}, settings, FUTURE)["tokens"], 272000)
		self.assertNotIn("wanted", P.role_limit("gpt", "master", {}, settings, FUTURE))

	def test_research_max_and_number(self):
		"""research_context `max` (default) = window - margin, a number is taken as it is."""
		self.assertEqual(P.role_limit("claude", "research", {}, {}, "claude-opus-5-5")["tokens"], 1000000 - P.HOST_MARGIN)
		self.assertEqual(P.role_limit("claude", "research", {}, {}, "claude-haiku-5-5")["tokens"], 200000 - P.HOST_MARGIN)
		settings = {"provider_rules": {"claude": {"research_context": "max"}}}
		self.assertEqual(P.role_limit("claude", "research", {}, settings, "claude-opus-5-5")["source"], "max")

	def test_host_point_is_above_the_hard_limit(self):
		"""The host compacts after the kit's one reminder: window - COMPACT_MARGIN > hard, for every provider with a setting."""
		for owner in P.iter_providers():
			for raw in (100000, 150000, 238000, 900000):
				settings = {"provider_rules": {owner.NAME: {"master_context": raw}}}
				limit = P.role_limit(owner.NAME, "master", {}, settings, known_model(owner))["tokens"]
				window = P.host_window(owner.NAME, limit, known_model(owner))
				if window is None:
					continue
				with self.subTest(provider=owner.NAME, limit=limit):
					self.assertGreater(window - owner.COMPACT_MARGIN, limit)

	def test_agent_host_arguments(self):
		"""claude --autocompact and codex -c carry limit + margin; providers without a per-run setting give nothing."""
		self.assertEqual(P.get_provider("claude").agent_compact_args(150000, "claude-sonnet-5-5"), ["--autocompact", "184000"])
		self.assertEqual(P.get_provider("gpt").agent_compact_args(150000, "gpt-6-luna"), ["-c", "model_auto_compact_token_limit=184000"])
		self.assertEqual(P.get_provider("gpt").agent_compact_args(250000, "gpt-6-luna"), ["-c", "model_auto_compact_token_limit=272000"])
		for name in ("gemini", "opencode", "aider", "copilot", "ollama"):
			self.assertEqual(P.get_provider(name).agent_compact_args(150000, None), [], name)

	def test_no_soft_limit_and_leftover_keys(self):
		"""context_limits() has no soft value; old keys do not crash and are named once."""
		settings = {"provider_rules": {"claude": {"master_soft": 115000, "master_context": 150000}}}
		config = {"main_context": {"soft": 100000}, "context_cap": {"by_model": {"opus": {"tokens": 1}}}, "precompact_guard": {"soft": 1}}
		got = P.context_limits("claude", config, settings, model="claude-opus-5-5")
		self.assertNotIn("master_soft", got)
		self.assertEqual((got["master_context"], got["agent_context"]), (150000, 150000))
		self.assertEqual(got["research_context"], 1000000 - P.HOST_MARGIN)
		names = " ".join(P.leftover_limit_keys(config, settings))
		for key in ("provider_rules.claude.master_soft", "main_context.soft", "context_cap.by_model", "precompact_guard.soft"):
			self.assertIn(key, names)
		self.assertEqual(P.leftover_limit_keys({}, {}), [])

	def test_parse_value(self):
		"""Numbers, `research` and `max`; too small / too large / text are refused with the allowed range."""
		self.assertEqual(P.parse_context_limit("200000", "claude", "claude-opus-5-5")[0], 200000)
		self.assertEqual(P.parse_context_limit("research", "claude", "claude-opus-5-5"), (1000000 - P.HOST_MARGIN, "research limit"))
		self.assertEqual(P.parse_context_limit("max", "claude", "claude-haiku-5-5")[0], 200000 - P.HOST_MARGIN)
		for bad in ("50000", "2000000", "abc", "0"):
			with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
				P.parse_context_limit(bad, "claude", "claude-opus-5-5")
			self.assertIn("100,000", str(caught.exception))
		self.assertEqual(P.parse_context_limit("5000000", "gpt", FUTURE)[0], 5000000)	# unknown window: no upper bound

	def test_mandatory_for_top_and_deep(self):
		"""top/deep models need a limit; mid/light do not; an unknown model counts as mid with a hint."""
		self.assertTrue(P.requires_context_limit("claude", "claude-opus-5-5", {})[0])
		self.assertFalse(P.requires_context_limit("claude", "claude-sonnet-5-5", {})[0])
		need, tier, hint = P.requires_context_limit("claude", FUTURE, {})
		self.assertEqual((need, tier), (False, "mid"))
		self.assertIn(FUTURE, hint)

	def test_claude_window_is_top_level(self):
		"""Claude's compaction window is the top-level autoCompactWindow, one value for all models."""
		owner = P.get_provider("claude")
		with tempfile.TemporaryDirectory() as folder:
			path = os.path.join(folder, "settings.local.json")
			with open(path, "w", encoding="utf-8") as f:
				json.dump({"modelSettings": {"opus": {"autoCompactWindow": 1}}, "other": 1}, f)
			owner.apply_compact_window(path, 184000, P.write_atomic)
			with open(path, encoding="utf-8") as f:
				doc = json.load(f)
			self.assertEqual(doc["autoCompactWindow"], 184000)
			self.assertEqual(doc["other"], 1)
			self.assertEqual(owner.held_compact_window(path, "claude-opus-5-5"), 184000)
			self.assertEqual(owner.held_compact_window(path, FUTURE), 184000)
			self.assertEqual(owner.compact_leftovers(path), ["modelSettings.opus.autoCompactWindow"])
			fresh = os.path.join(folder, "new", "settings.local.json")
			self.assertEqual(owner.apply_compact_window(fresh, 184000, P.write_atomic, dry_run=True), [(None, None, 184000)])
			self.assertFalse(os.path.exists(os.path.dirname(fresh)))	# a dry run creates neither folder nor lock file


REASON = "design-heavy job that needs the strongest model for a careful review"


class MandatoryCli(unittest.TestCase):
	"""brief / agent-add refuse a top model without a limit; follow-ups inherit it."""

	def setUp(self):
		"""Give each test its own temporary folder and settings."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.root = Path(folder.name)
		self.kit = self.root / "session-master-kit"
		tkit.copy_kit(self.kit, KIT, skip=(".state", "briefs", "__pycache__", "session-master*.json"))
		self.state = self.root / "state"
		self.state.mkdir()
		self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE_MASTER_", "MASTER_", "SMK_"))}
		self.env.update(SESSION_MASTER_DIR=str(self.state), SESSION_MASTER_PROJECT_DIR=str(self.root), SESSION_MASTER_PROVIDER="claude",
		                MASTER_TASKS_FILE=str(self.root / "tasks.md"), MASTER_LEDGER_FILE=str(self.state / "ledger.jsonl"),
		                SESSION_MASTER_KIT_LEDGER_OK="1", MASTER_NO_PLUGINS="1", MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")
		for key in ENV_KEYS:
			self.env.pop(key, None)

	def run_kit(self, *args, expected=0):
		"""Run master.py ARGS and check the exit code."""
		r = subprocess.run([sys.executable, "-I", str(self.kit / "master.py"), *map(str, args)], env=self.env, cwd=self.root,
		                   capture_output=True, encoding="utf-8", timeout=150)
		self.assertEqual(r.returncode, expected, r.stdout + r.stderr)
		return r.stdout + r.stderr

	def test_a_code_and_review_job_is_a_review_at_brief(self):
		"""`--kind code,review` gets the review limit, on a top model without --context-limit too."""
		(self.root / "rules").mkdir()
		(self.root / "rules" / "shared.md").write_text("# Rules\n", encoding="utf-8")
		(self.kit / "session-master.json").write_text(json.dumps({"hard_rules_areas": "rules"}), encoding="utf-8")
		self.run_kit("brief", "job-r", "--no-register", "--kind", "code,review", "--model", "top", "--model-reason", REASON, "--write", self.root / "r.md")
		self.assertIn("(largest window [review])", (self.root / "r.md").read_text(encoding="utf-8").replace("(review)", "[review]"))

	def test_brief_refuses_top_without_limit(self):
		"""One line names the missing option with an example; `research` and a number pass and show the number."""
		out = self.run_kit("brief", "job-a", "--no-register", "--model", "top", "--model-reason", REASON, "--write", self.root / "a.md", expected=1)
		self.assertIn("--context-limit", out)
		self.assertIn("e.g.", out)
		self.assertFalse((self.root / "a.md").exists())
		self.run_kit("brief", "job-b", "--no-register", "--model", "top", "--model-reason", REASON, "--context-limit", "research", "--write", self.root / "b.md")
		self.assertIn("CONTEXT: 966,000 tokens (research limit)", (self.root / "b.md").read_text(encoding="utf-8"))
		self.run_kit("brief", "job-c", "--no-register", "--model", "top", "--model-reason", REASON, "--context-limit", "200000", "--write", self.root / "c.md")
		self.assertIn("CONTEXT: 200,000 tokens (manual override)", (self.root / "c.md").read_text(encoding="utf-8"))
		out = self.run_kit("brief", "job-d", "--no-register", "--model", "top", "--model-reason", REASON, "--context-limit", "50000", "--write", self.root / "d.md", expected=1)
		self.assertIn("100,000", out)
		self.run_kit("brief", "job-e", "--no-register", "--model", "mid", "--write", self.root / "e.md")

	def test_context_tune_names_the_capped_value(self):
		"""`context-tune` says when the model window lowered a set limit, and names the ignored soft key."""
		(self.state / "general-settings.json").write_text(json.dumps({"provider_rules": {"gpt": {"master_context": 500000, "master_soft": 1}}}), encoding="utf-8")
		out = self.run_kit("context-tune", "--dry-run")
		self.assertRegex(out, r"master +limit [\d,]+ \(set\); set to 500,000, the window of \S+ allows [\d,]+;")
		self.assertIn("provider_rules.gpt.master_soft is ignored", out)

	def test_agent_add_refuses_top_without_limit(self):
		"""agent-add with a top model needs --context-limit too."""
		status = self.root / "s.md"
		status.write_text("x\n", encoding="utf-8")
		out = self.run_kit("agent-add", "--from", "owner", "job-f", "what", "--status", str(status), "--run-id", "r1", "--provider", "claude",
		                   "--model", "claude-opus-5-5", expected=1)
		self.assertIn("--context-limit", out)
		self.run_kit("agent-add", "--from", "owner", "job-g", "what", "--status", str(status), "--run-id", "r2", "--provider", "claude",
		             "--model", "claude-opus-5-5", "--context-limit", "research")
		procs = json.loads((self.state / "procs.json").read_text(encoding="utf-8"))
		row = next(r for r in procs if r.get("agent") == "job-g")
		self.assertEqual(row["context_limit"]["tokens"], 966000)


class CodexWiderWindow(unittest.TestCase):
	"""A per-job limit above a Codex model's default window, up to the window its models file allows."""

	def setUp(self):
		"""A private CODEX_HOME with a models file whose numbers differ from the kit's table."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.home = Path(folder.name)
		patcher = mock.patch.dict(os.environ, {"CODEX_HOME": folder.name})
		patcher.start()
		self.addCleanup(patcher.stop)
		for key in ENV_KEYS:
			os.environ.pop(key, None)

	def models(self, default, possible, slug="gpt-6.3-astra"):
		"""Write the models file."""
		row = {"slug": slug, "context_window": default, "max_context_window": possible}
		(self.home / "models_cache.json").write_text(json.dumps({"models": [row]}), encoding="utf-8")

	def limit(self, value, model="gpt-6.3-astra"):
		"""Return the parsed --context-limit VALUE."""
		return P.parse_context_limit(value, "gpt", model, {}, {})

	def start(self, tokens, model="gpt-6.3-astra"):
		"""Return the start arguments of a job with the limit TOKENS."""
		return P.get_provider("gpt").agent_compact_args(tokens, model)

	def test_numbers_and_max_window_come_from_the_models_file(self):
		"""The models file gives default and possible window; `max` stays the default window."""
		self.models(300000, 900000)
		top = 900000 * 9 // 10 - P.HOST_MARGIN
		self.assertEqual(self.limit("max"), (300000 - P.HOST_MARGIN, "model maximum"))
		self.assertEqual(self.limit("max-window"), (top, "manual override"))
		self.assertEqual(self.limit("700000"), (700000, "manual override"))
		self.assertEqual(self.limit("890000"), (top, "manual override, bounded from 890,000 tokens"))
		self.assertRaisesRegex(ValueError, "900,000", self.limit, "900001")
		self.assertEqual(P.role_limit("gpt", "agent", {}, {}, "gpt-6.3-astra", override=700000)["tokens"], 700000)

	def test_saved_settings_stay_inside_the_default_window(self):
		"""Only a per-job limit widens the window."""
		self.models(272000, 872000)
		settings = {"provider_rules": {"gpt": {"agent_context": 500000, "research_context": 800000}}}
		for role in ("agent", "research"):
			self.assertEqual(P.role_limit("gpt", role, {}, settings, "gpt-6.3-astra")["tokens"], 238000)

	def test_the_table_is_the_reserve(self):
		"""Without a readable models file, or without the model in it, the kit's table gives both numbers."""
		for text in (None, "{broken", "[]", json.dumps({"models": [{"slug": "other"}, 7]})):
			with self.subTest(text=text):
				if text is not None:
					(self.home / "models_cache.json").write_text(text, encoding="utf-8")
				self.assertEqual(self.limit("max-window")[0], 750800)
				self.assertRaises(ValueError, self.limit, "872001")

	def test_start_arguments(self):
		"""Above the default window Codex gets the window with its compact limit; at or below it nothing changes."""
		self.models(272000, 872000)
		for tokens in (150000, 238000, 272000):
			self.assertEqual(self.start(tokens), ["-c", "model_auto_compact_token_limit=%d" % min(tokens + P.HOST_MARGIN, 272000)])
		self.assertEqual(self.start(750800), ["-c", "model_context_window=872000", "-c", "model_auto_compact_token_limit=784800"])

	def test_other_providers_are_unchanged(self):
		"""A provider without a wider window refuses a number above its window; `max-window` is its `max`."""
		model = "claude-sonnet-5-5"
		self.assertEqual(P.parse_context_limit("max-window", "claude", model, {}, {})[0], P.parse_context_limit("max", "claude", model, {}, {})[0])
		self.assertRaises(ValueError, P.parse_context_limit, "1000001", "claude", model, {}, {})

	def test_a_derived_limit_of_another_model_does_not_widen(self):
		"""A research or estimated limit written for a model with a larger window stays inside the new model's default window."""
		self.models(272000, 872000)
		for reason, tokens in (("research limit", 238000), ("estimate: 3 past runs", 238000), ("manual override", 466000),
		                       ("largest window (review)", 466000)):
			with self.subTest(reason=reason):
				got = P.narrow_derived_limit("gpt", "gpt-6.3-astra", {}, {"tokens": 466000, "reason": reason})
				self.assertEqual(got["tokens"], tokens)

	def test_long_requests_cost_the_long_context_rates(self):
		"""Above 272,000 input tokens the whole request costs 2x input and cache, 1.5x output."""
		rows = []
		for tokens in (272000, 272001):
			usage = {"input_tokens": tokens, "cached_input_tokens": 200000, "output_tokens": 1001}
			rows.append({"type": "turn_context", "payload": {"model": "gpt-6.3-astra"}})
			rows.append({"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": usage}}})
		path = self.home / "rollout-x.jsonl"
		path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
		events = [e for e in P.get_provider("gpt").parse_events("codex", str(path)) if e["kind"] == "request"]
		short, long = (P.estimate_usd(e) for e in events)
		self.assertAlmostEqual(short, (72000 * 8 + 200000 * 0.4 + 1001 * 40) / 1e6)
		self.assertAlmostEqual(long, (72001 * 16 + 200000 * 0.8 + 1001 * 60) / 1e6)

	def test_the_models_file_is_read_once_until_it_changes(self):
		"""One parse serves every agent of a refresh."""
		self.models(272000, 872000)
		owner = P.get_provider("gpt")
		with mock.patch.object(json, "load", wraps=json.load) as load:
			for _ in range(3):
				self.assertEqual(owner.model_window_limits("gpt-6.3-astra"), (272000, 872000))
			self.assertEqual(load.call_count, 1)
			self.models(300000, 9000000)
			self.assertEqual(owner.model_window_limits("gpt-6.3-astra"), (300000, 9000000))


class Reviewers(unittest.TestCase):
	"""The "Use for reviews" ticks: who may review, and which reviewer a job without --provider gets."""

	def setUp(self):
		tkit.load_path("kit_master", str(KIT / "master.py"))
		from smk.agents import launch, reviewers
		self.launch, self.reviewers = launch, reviewers
		self.settings = {"enabled_providers": ["claude", "gpt"], "follow_master_only": False}
		self.config = {}
		from smk.session import home
		for target, name, value in ((home, "CONFIG", self.config), (home, "P", P), (home, "STATE", tempfile.gettempdir()),
		                            (reviewers, "_settings", lambda: self.settings)):
			patcher = mock.patch.object(target, name, value, create=True)
			patcher.start()
			self.addCleanup(patcher.stop)

	def tick(self, **values):
		self.settings["provider_rules"] = {name: {"use_for_reviews": value} for name, value in values.items()}

	def test_nothing_saved_keeps_copilot_out_of_auto_selection(self):
		self.assertIsNone(self.reviewers.reviewers())
		self.reviewers.check("review", "gemini")
		with self.assertRaisesRegex(ValueError, "enable delegation"):
			self.reviewers.check("code", "copilot")
		self.settings["enabled_providers"].append("copilot")
		self.assertEqual(self.reviewers.reviewers(), ["claude", "gpt"])
		self.reviewers.check("review", "copilot")
		self.settings["enabled_providers"] = ["copilot"]
		self.tick(copilot=True)
		self.assertEqual(self.reviewers.reviewers(), ["copilot"])
		self.settings["enabled_providers"] += ["claude", "gpt"]
		self.tick(claude=False, gpt=False, copilot=True)
		self.assertEqual(self.reviewers.reviewers(), ["copilot"])

	def test_older_setting_ticks_only_gpt_until_a_tick_is_saved(self):
		self.config["reviews"] = {"prefer_codex": True}
		self.assertEqual(self.reviewers.reviewers(), ["gpt"])
		self.tick(claude=True)
		self.assertEqual(self.reviewers.reviewers(), ["claude", "gpt"])

	def test_only_ticked_and_enabled_providers_review(self):
		self.tick(claude=False)
		self.assertEqual(self.reviewers.reviewers(), ["gpt"])
		self.reviewers.check("code", "claude")
		for kind in ("review", "code,review"):
			with self.assertRaisesRegex(ValueError, "Use for reviews.*gpt; claude is not ticked"):
				self.reviewers.check(kind, "claude")
		with self.assertRaisesRegex(ValueError, "gemini is off in the Providers settings"):
			self.reviewers.check("review", "gemini")

	def test_a_model_of_another_provider_is_refused(self):
		self.tick(claude=False)
		with self.assertRaisesRegex(ValueError, "model claude-sonnet-5-6"):
			self.reviewers.check("review", "gpt", "claude-sonnet-5-6")
		self.reviewers.check("review", "gpt", "gpt-6.3-astra")

	def test_following_the_master_disables_the_other_ticks(self):
		self.settings.update(follow_master_only=True)
		self.tick(claude=False)
		from smk.session import master_lock
		with mock.patch.object(master_lock, "read_lock", return_value={"provider": "claude"}):
			self.assertEqual(self.reviewers.reviewers(), [])
			with self.assertRaisesRegex(ValueError, "no provider ticked"):
				self.reviewers.check("review", "claude")

	def pick(self, left, installed=("claude", "gpt"), **kw):
		"""pick() with the remaining allowance LEFT {provider: percent or an exception}."""
		def quota(name):
			if isinstance(left[name], Exception):
				raise left[name]
			return {"status": "ok", "remaining_pct": left[name]}
		patches = [mock.patch.object(self.launch, "check_quota", quota)]
		patches += [mock.patch.object(P.get_provider(n), "agent_executable", return_value=n if n in installed else None) for n in ("claude", "gpt")]
		for patcher in patches:
			patcher.start()
		try:
			return self.reviewers.pick(**kw)
		finally:
			for patcher in patches:
				patcher.stop()

	def test_the_reviewer_with_allowance_is_picked_else_the_review_waits(self):
		self.tick(gemini=False, kimi=False)
		out = self.launch.QuotaRefused("used up")
		self.assertEqual(self.pick({"claude": 20, "gpt": 90}), "gpt")
		self.assertEqual(self.pick({"claude": 20, "gpt": out}), "claude")
		self.assertEqual(self.pick({"claude": 20, "gpt": 90}, installed=("claude",)), "claude")
		self.tick(claude=False)
		with self.assertRaisesRegex(self.launch.QuotaRefused, "review waits.*gpt: used up"):
			self.pick({"gpt": out})
		self.assertEqual(self.pick({"gpt": out}, strict=False), "gpt")

	def test_a_name_that_sounds_like_a_review_is_warned_about(self):
		for job, kind, warned in (("t1-re-review-x", "code", True), ("t1-gate", None, True), ("t1-gate", "code,review", False),
		                          ("t1-gateway", "code", False), ("T1-Audit-2", "fix", True)):
			with contextlib.redirect_stderr(io.StringIO()) as err:
				self.reviewers.name_warning(job, kind)
			self.assertEqual("use --kind review" in err.getvalue(), warned, (job, kind))


if __name__ == "__main__":
	unittest.main()
