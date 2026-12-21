#!/usr/bin/env python3
"""Per-model context limits and compaction safety: the limit formula on a fixture statistics ledger, `master.py context-tune`, the
main-context hook at and below the limits per provider, the Claude Code auto-compact window, and the master state written before a
compaction and added back after it. Usage: python3 test-kit-compact.py [KIT_PROJECT_ROOT] [-v]"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")


def load(name, path):
	"""Import the Python file `path` as module `name` and return it."""
	return tkit.load_path(name, path, register=True)


T = load("kitcompact_tuning", tkit.kit_path("context_tuning", folder=KIT))
P = load("kitcompact_providers", tkit.kit_path("providers", folder=KIT))


def scrubbed_env(**extra):
	"""Return the environment without kit, session and provider variables, plus quiet test settings and `extra`."""
	env = {k: v for k, v in os.environ.items()
	       if not any(t in k for t in ("MASTER", "PROJECT_DIR", "SESSION_ID", "SESSION_PID", "CODEX", "GEMINI", "ANTIGRAVITY", "WRITE_GATE",
	                                   "CONTEXT_CAP", "REREAD", "LEDGER_OK", "SMK_", "MAIN_CONTEXT"))}
	env.update(MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1", PYTHONIOENCODING="utf-8",
	           AGY_BIN="none", SESSION_MASTER_OLLAMA_MODELS="")
	env.update({k: str(v) for k, v in extra.items()})
	return env


def iso_utc(days_ago):
	"""Return the ledger `start` timestamp (UTC, minutes) of DAYS_AGO days before now."""
	return time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - days_ago * 86400))


def session_row(model, base, peak, requests, kind="session", provider="claude", days_ago=1.0, start_requests=None, output=0):
	"""Return one session-stats ledger row with the fields the tuning reads (ended about DAYS_AGO days ago)."""
	row = {"file": "%s-%d-%d.jsonl" % (model, base, peak), "kind": kind, "provider": provider, "model": model, "requests": requests,
	       "base_context": base, "peak_context": peak, "total_in": 0, "output": output, "tools": {}, "biggest": [],
	       "start": iso_utc(days_ago), "duration_s": 3600}
	if start_requests is not None:
		row["start_requests"] = start_requests
	return row


def warmup(base, step, n=20, cache_write=0):
	"""Return start_requests for N first requests: the context starts at BASE and grows by STEP; CACHE_WRITE tokens written each."""
	return [[100, base + i * step - 100 - cache_write, cache_write, 500] for i in range(n)]


FIXTURE = ([session_row("claude-opus-5-5", 50000 + i * 2000, 50000 + i * 2000 + 1500 * 99, 100) for i in range(5)]
           + [session_row("claude-sonnet-5-5", 40000, 140000, 50) for _ in range(2)]	# too few sessions
           + [session_row("mystery-model-1", 40000, 140000, 50) for _ in range(4)]	# no price
           + [session_row("claude-opus-5-5", 50000, 400000, 100, kind="agent:x")]	# agents are not master sessions
           + [session_row("claude-opus-5-5", 50000, 60000, 5)])	# too short


def jload(path):
	"""Return the JSON document of the file PATH."""
	with open(path, encoding="utf-8") as f:
		return json.load(f)


def text(path):
	"""Return the text of the file PATH."""
	with open(path, encoding="utf-8") as f:
		return f.read()


def rates(model):
	"""Return the default prices of MODEL (providers.DEFAULT_PRICING)."""
	return P.model_rates(model)


ON = {"context_tuning": {"enabled": True}}
TIERS = P.model_tiers({})


def rec(rows, config=None, hard=(200000, 300000), prev=None):
	"""Return the tuning document of ROWS with CONFIG, the configured (soft, hard) HARD and the previous document PREV."""
	return T.recommend(rows, config or {}, rates, lambda p, m=None: hard, prev=prev, tiers=TIERS)


class Formula(unittest.TestCase):
	"""The closed-form optimum, the restart cost, the recommendation from a fixture ledger, and its bounds."""

	def test_closed_form_is_the_minimum_of_the_cost_curve(self):
		"""L* from optimal_limit has a lower cost per useful request than every other limit on a 1k grid."""
		r_cr = rates("claude-opus-5-5")[1] / 1e6
		warm, growth, restart, h, fixed = 80000, 1500.0, 3.0, 3, 0.05
		opt = T.optimal_limit(warm, growth, restart / r_cr, h)
		best = min(range(warm + 1000, 900000, 1000), key=lambda L: T.cost_per_request(L, warm, growth, r_cr, restart, h, fixed))
		self.assertLess(abs(best - opt), 1500, (best, opt))
		self.assertGreater(T.cost_per_request(300000, warm, growth, r_cr, restart, h, fixed),
		                   T.cost_per_request(int(opt), warm, growth, r_cr, restart, h, fixed))

	def test_restart_cost_raises_the_optimum(self):
		"""A more expensive new-session warm-up (measured start_requests) or handover moves the optimum up."""
		cheap = [session_row("claude-opus-5-5", 50000, 50000 + 1500 * 99, 100, start_requests=warmup(50000, 1500)) for _ in range(3)]
		dear = [session_row("claude-opus-5-5", 50000, 50000 + 1500 * 99, 100, start_requests=warmup(50000, 1500, cache_write=30000))
		        for _ in range(3)]
		low, high = rec(cheap)["models"]["claude-opus-5-5"], rec(dear)["models"]["claude-opus-5-5"]
		self.assertEqual((low["measured"], high["measured"]), (3, 3))
		self.assertEqual(low["warm"], 50000 + 9 * 1500)	# context after warmup_requests (10) requests
		self.assertGreater(high["restart_usd"], low["restart_usd"])
		self.assertGreater(high["optimum"], low["optimum"])
		more = rec(cheap, {"context_tuning": {"handover_requests": 10, "handover_tokens": 20000}})["models"]["claude-opus-5-5"]
		self.assertGreater(more["optimum"], low["optimum"])
		self.assertGreater(more["restart_usd"], low["restart_usd"])
		zero = T.optimal_limit(80000, 1500, 0, 0)
		self.assertEqual(zero, 80000)	# no restart cost: restarting at once would be cheapest
		self.assertGreater(T.optimal_limit(80000, 1500, 2000000, 3), T.optimal_limit(80000, 1500, 1000000, 3))

	def test_estimate_without_start_requests(self):
		"""Rows recorded before start_requests existed use the start context plus overhead_tokens as the warm-up (measured 0)."""
		e = rec(FIXTURE)["models"]["claude-opus-5-5"]
		self.assertEqual(e["measured"], 0)
		self.assertEqual(e["warm"], e["base"] + T.DEFAULT_TUNE["overhead_tokens"])
		self.assertGreater(e["restart_usd"], 0)

	def test_recommend_from_fixture(self):
		"""Enough sessions -> a limit between floor and ceiling; too few sessions or no price -> skipped; agents ignored."""
		doc = rec(FIXTURE)
		opus = doc["models"]["claude-opus-5-5"]
		self.assertEqual(opus["sessions"], 5)
		self.assertEqual(opus["base"], 54000)
		self.assertAlmostEqual(opus["growth"], 1500.0, delta=1)
		self.assertEqual(opus["tier"], "top")
		self.assertEqual(opus["floor"], 150000)	# the Claude default floor of the top tier
		self.assertTrue(150000 <= opus["recommended"] <= 300000 and opus["recommended"] % 10000 == 0, opus)
		self.assertTrue(opus["base"] < opus["recommended_soft"] < opus["recommended"], opus)
		self.assertNotIn("hard", opus)	# nothing active without a previous limit: the configured limits apply
		self.assertGreaterEqual(opus["saving_pct"], 0)
		self.assertIn("2 session(s)", doc["models"]["claude-sonnet-5-5"]["skipped"])
		self.assertIn("price", doc["models"]["mystery-model-1"]["skipped"])
		self.assertNotIn("hard", doc["models"]["mystery-model-1"])

	def test_ceiling_and_floor(self):
		"""A fast-growing session is capped at the configured hard limit; a slow one never goes below the floor."""
		fast = [session_row("claude-opus-5-5", 50000, 50000 + 40000 * 49, 50) for _ in range(3)]
		self.assertEqual(rec(fast, hard=(200000, 250000))["models"]["claude-opus-5-5"]["recommended"], 250000)
		slow = [session_row("claude-opus-5-5", 90000, 90000 + 10 * 99, 100) for _ in range(3)]
		e = rec(slow, {"context_tuning": {"min_hard_limit": 150000}})["models"]["claude-opus-5-5"]
		self.assertEqual(e["floor"], 180000)	# twice the start context beats the configured floor
		self.assertEqual(e["recommended"], 180000)

	def test_floor_per_tier(self):
		"""Slow growth -> the hard limit is the tier floor: Claude top/mid 150k, light 100k (kit: top/deep 200k); an int floor applies to all tiers."""
		def slow(model):
			"""Return three slow-growing sessions of MODEL."""
			return [session_row(model, 40000, 40000 + 10 * 99, 100) for _ in range(3)]
		rows = slow("claude-opus-5-5") + slow("claude-sonnet-5-5") + slow("claude-haiku-5")
		models = rec(rows)["models"]
		self.assertEqual({m: (e["tier"], e["recommended"]) for m, e in models.items()},
		                 {"claude-opus-5-5": ("top", 150000), "claude-sonnet-5-5": ("mid", 150000), "claude-haiku-5": ("light", 100000)})
		self.assertEqual(T.tier_limit(T.tune_config({})["min_hard_limit"], "deep"), 200000)
		tune = T.tune_config({})
		self.assertEqual(T.tune_floor({}, tune, "claude", "claude-fable-5-1", "deep", TIERS), 200000)	# the deep tier keeps the kit floor
		self.assertEqual(T.tune_floor({}, tune, "gpt", "gpt-5", "top", TIERS), 200000)	# other providers keep the kit floor
		self.assertEqual(T.tune_floor({"context_tuning": {"min_hard_limit": {"top": 250000}}}, tune, "claude", "claude-opus-5-5", "top", TIERS), 250000)
		models = rec(rows, {"context_tuning": {"min_hard_limit": 120000}})["models"]
		self.assertEqual({e["recommended"] for e in models.values()}, {120000})
		models = rec(rows, {"context_tuning": {"min_hard_limit": {"mid": 170000}}})["models"]
		self.assertEqual((models["claude-sonnet-5-5"]["recommended"], models["claude-opus-5-5"]["recommended"]), (170000, 150000))

	def test_ceiling_never_above_the_model_window(self):
		"""max_hard_limit may raise the ceiling over main_context.hard, but never over the model's window; the floor obeys it too."""
		fast = [session_row("claude-opus-5-5", 50000, 50000 + 40000 * 49, 50) for _ in range(3)]
		self.assertEqual(rec(fast, {"context_tuning": {"max_hard_limit": 400000}})["models"]["claude-opus-5-5"]["recommended"], 400000)
		cfg = {"context_tuning": {"max_hard_limit": 400000, "model_windows": {"opus": 250000}}}
		e = rec(fast, cfg)["models"]["claude-opus-5-5"]
		self.assertEqual((e["ceiling"], e["recommended"], e["window"]), (250000, 250000, 250000))
		slow = [session_row("claude-haiku-5", 40000, 40000 + 10 * 99, 100) for _ in range(3)]
		e = rec(slow, {"context_tuning": {"min_hard_limit": 500000}})["models"]["claude-haiku-5"]
		self.assertEqual((e["window"], e["floor"], e["recommended"]), (200000, 200000, 200000))	# haiku window 200k
		self.assertEqual(T.model_window("claude-opus-5-5"), 1000000)
		self.assertIsNone(T.model_window("mystery-model-1"))

	def test_rolling_window(self):
		"""Only sessions that ended within window_days count; window_days 0 uses all; too few recent sessions -> skipped."""
		recent = [session_row("claude-opus-5-5", 50000, 50000 + 1000 * 99, 100, days_ago=1) for _ in range(3)]
		old = [session_row("claude-opus-5-5", 50000, 50000 + 20000 * 99, 100, days_ago=30) for _ in range(5)]
		e = rec(recent + old)["models"]["claude-opus-5-5"]
		self.assertEqual((e["sessions"], e["sessions_total"]), (3, 8))
		self.assertAlmostEqual(e["growth"], 1000.0, delta=1)
		self.assertEqual(rec(recent + old, {"context_tuning": {"window_days": 0}})["models"]["claude-opus-5-5"]["sessions"], 8)
		self.assertIn("0 session(s) in the window (last 7 days)", rec(old)["models"]["claude-opus-5-5"]["skipped"])
		undated = [dict(r, start="") for r in recent]
		self.assertIn("skipped", rec(undated)["models"]["claude-opus-5-5"])

	def test_recommend_never_moves_the_active_limit(self):
		"""The active limit stays whatever the recommendation is (close, far, outside floor and ceiling); `differs` uses change_threshold."""
		fast = [session_row("claude-opus-5-5", 50000, 50000 + 40000 * 49, 50) for _ in range(3)]	# recommends the ceiling 300k
		for old in (280000, 250000, 90000, 900000):	# within the threshold, beyond it, below the floor, above the ceiling
			prev = {"models": {"claude-opus-5-5": {"hard": old, "soft": 150000}}}
			e = rec(fast, prev=prev)["models"]["claude-opus-5-5"]
			self.assertEqual((e["recommended"], e["hard"], e["soft"], e["previous"]), (300000, old, 150000, old))
			self.assertNotIn("applied", e)
		e = rec(fast, prev={"models": {"claude-opus-5-5": {"hard": 280000, "soft": 150000}}})["models"]["claude-opus-5-5"]
		self.assertFalse(e["differs"])	# 7 % away
		e = rec(fast, prev={"models": {"claude-opus-5-5": {"hard": 250000, "soft": 150000}}})["models"]["claude-opus-5-5"]
		self.assertTrue(e["differs"])
		e = rec(fast, {"context_tuning": {"change_threshold": 0.25}}, prev={"models": {"claude-opus-5-5": {"hard": 250000, "soft": 150000}}})["models"]["claude-opus-5-5"]
		self.assertFalse(e["differs"])
		self.assertEqual(e["hard"], 250000)
		slow = [session_row("claude-opus-5-5", 40000, 40000 + 10 * 99, 100) for _ in range(3)]	# recommends the floor 150k
		e = rec(slow, prev={"models": {"claude-opus-5-5": {"hard": 190000, "soft": 150000}}})["models"]["claude-opus-5-5"]
		self.assertEqual((e["recommended"], e["hard"]), (150000, 190000))

	def test_recommendation_costs(self):
		"""The entry holds the soft recommendation and the cost per request at the recommended and (with a limit) the active hard limit."""
		e = rec(FIXTURE, prev={"models": {"claude-opus-5-5": {"hard": 300000, "soft": 200000}}})["models"]["claude-opus-5-5"]
		self.assertTrue(e["base"] < e["recommended_soft"] < e["recommended"])
		self.assertGreater(e["usd_per_request"], 0)
		self.assertLessEqual(e["usd_per_request_recommended"], e["usd_per_request"])
		self.assertAlmostEqual(T.cost_at(e, e["recommended"]), e["usd_per_request_recommended"], delta=0.0002)
		self.assertAlmostEqual(T.cost_at(e, 300000), e["usd_per_request"], delta=0.0002)
		self.assertIsNone(T.cost_at(e, e["warm"]))	# not above the warm-up context
		self.assertIsNone(T.cost_at({"skipped": "x"}, 300000))
		self.assertNotIn("usd_per_request", rec(FIXTURE)["models"]["claude-opus-5-5"])	# no active limit, no active cost

	def test_previous_limit_kept_without_data(self):
		"""A model with too few sessions in the window keeps its previous active limit (kept) instead of losing it."""
		old = [session_row("claude-opus-5-5", 50000, 50000 + 1000 * 99, 100, days_ago=30) for _ in range(3)]
		e = rec(old, prev={"models": {"claude-opus-5-5": {"hard": 220000, "soft": 160000}}})["models"]["claude-opus-5-5"]
		self.assertEqual((e["hard"], e["soft"], e.get("kept")), (220000, 160000, True))
		self.assertIn("skipped", e)

	def test_compaction_mode(self):
		"""With auto_compact the restart is a compaction: one request at the limit, warm = start + overhead + summary."""
		e = rec(FIXTURE, {"main_context": {"auto_compact": True}})["models"]["claude-opus-5-5"]
		self.assertEqual(e["handover_requests"], 1)
		self.assertEqual(e["warm"], e["base"] + T.DEFAULT_TUNE["overhead_tokens"] + T.DEFAULT_TUNE["summary_tokens"])

	def test_model_tier(self):
		"""Tier aliases of the provider table decide, then family words; unknown models get the default tier."""
		self.assertEqual(T.model_tier("claude-opus-5-5", "claude", TIERS), "top")
		self.assertEqual(T.model_tier("claude-fable-5-2", "claude", TIERS), "deep")
		self.assertEqual(T.model_tier("gemini-4-neon-high", "gemini", TIERS), "top")
		self.assertEqual(T.model_tier("gemini-helium-high", "gemini", TIERS), "mid")
		self.assertEqual(T.model_tier("gemini-helium-low", "gemini", TIERS), "light")
		self.assertEqual(T.model_tier("gemini-4-carbon-high", "gemini", TIERS), "deep")
		self.assertEqual(T.model_tier("gemini-2.5-flash", "gemini", TIERS), "light")
		legacy_tiers = P.model_tiers({"model_tiers": {"gemini": {"mid": "flash", "light": "flash_lite"}}})
		self.assertEqual(T.model_tier("gemini-2.5-flash-lite", "gemini", legacy_tiers), "light")
		self.assertEqual(T.model_tier("gemini-2.5-flash", "gemini", legacy_tiers), "mid")
		self.assertEqual(T.model_tier("mystery-model-1", "claude", TIERS), "default")

	def test_disabled_by_default(self):
		"""Without `context_tuning.enabled` the cached result is ignored; true / {"enabled": true} turn it on."""
		self.assertFalse(T.tune_config({})["enabled"])
		self.assertFalse(T.tune_config({"main_context": {"soft": 1}})["enabled"])
		with tempfile.TemporaryDirectory() as st:
			T.save_tuned(st, {"models": {"m": {"hard": 150000, "soft": 120000}}}, P.write_atomic)
			self.assertIsNone(T.tuned_limits(st, "m", {}))
			self.assertEqual(T.tuned_limits(st, "m", ON), (120000, 150000))
			self.assertEqual(T.tuned_limits(st, "m", {"context_tuning": True}), (120000, 150000))
			self.assertIsNone(T.tuned_limits(st, "m", {"context_tuning": {"enabled": False}}))
			self.assertIsNone(T.tuned_limits(st, "other", ON))
			self.assertEqual(P.context_limits("claude", {}, {}, model="m", state=st)["master_context"], 150000)	# the Claude default
			self.assertEqual(P.context_limits("gpt", {}, {}, model="m", state=st)["master_context"], 300000)	# the kit default

	def test_bad_config_values_are_ignored(self):
		"""Wrong types keep the defaults; warmup_requests is clamped to 1..START_REQUESTS."""
		t = T.tune_config({"context_tuning": {"enabled": "yes", "window_days": "7", "min_hard_limit": "x", "warmup_requests": 99}})
		self.assertFalse(t["enabled"])
		self.assertEqual(t["window_days"], 7)
		self.assertEqual(t["min_hard_limit"]["top"], 200000)
		self.assertEqual(t["warmup_requests"], T.START_REQUESTS)

	def test_history_lines_and_trim(self):
		"""run_tune appends one history line per model per saved recompute (none on a dry run); the file is cut to max lines."""
		with tempfile.TemporaryDirectory() as st:
			with open(os.path.join(st, "session-stats.jsonl"), "w") as f:
				f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
			T.run_tune(st, ON, P, save=False)
			self.assertEqual(T.read_history(st), [])
			T.run_tune(st, ON, P)
			T.run_tune(st, ON, P)
			rows = T.read_history(st, 0)
			n_models = len(T.load_tuned(st)["models"])
			self.assertEqual(len(rows), 2 * n_models)
			opus = T.read_history(st, 5, "claude-opus-5-5")
			self.assertEqual(len(opus), 2)
			self.assertIsNone(opus[0].get("previous"))
			self.assertEqual(opus[1].get("previous"), opus[0].get("hard"))
			for k in ("ts", "recommended", "recommended_soft", "sessions", "base", "warm", "growth", "restart_usd"):
				self.assertIn(k, opus[1])
			for _ in range(10):
				T.append_history(st, T.load_tuned(st), max_lines=3)
			self.assertLess(len(T.read_history(st, 0)), 10)

	def test_active_summary(self):
		"""active_summary lists the active limits (the dashboard context panel serves it as `tuning`) and says when tuning is off."""
		with tempfile.TemporaryDirectory() as st:
			self.assertEqual(T.active_summary(st, ON), {"enabled": True, "computed": "", "models": {}})
			T.save_tuned(st, {"computed": "2026-01-02T03:04:05", "models": {"a-model": {"hard": 150000, "soft": 120000},
			             "claude-opus-5-5": {"hard": 200000, "soft": 150000}, "skipped-model": {"skipped": "x"}}}, P.write_atomic)
			s = T.active_summary(st, ON)
			self.assertEqual(sorted(s["models"]), ["a-model", "claude-opus-5-5"])
			self.assertEqual((s["models"]["claude-opus-5-5"]["hard"], s["models"]["claude-opus-5-5"]["soft"]), (200000, 150000))
			self.assertEqual((s["models"]["a-model"]["hard"], s["models"]["a-model"]["soft"]), (150000, 120000))
			self.assertEqual(s["computed"], "2026-01-02T03:04:05")
			self.assertFalse(T.active_summary(st, {})["enabled"])

	def test_context_limits_precedence(self):
		"""Dashboard rule > tuned > config; without model/state the old result is unchanged."""
		with tempfile.TemporaryDirectory() as st:
			T.save_tuned(st, {"models": {"m": {"hard": 150000, "soft": 110000}}}, P.write_atomic)
			cfg = {"main_context": {"soft": 200000, "hard": 300000}, "context_tuning": {"enabled": True}}
			self.assertEqual(P.context_limits("claude", cfg, {})["master_context"], 300000)
			tuned = P.context_limits("claude", cfg, {}, model="m", state=st)
			self.assertEqual((tuned["master_soft"], tuned["master_context"], tuned.get("tuned")), (110000, 150000, True))
			rule = {"provider_rules": {"claude": {"master_context": 90000}}}
			self.assertEqual(P.context_limits("claude", cfg, rule, model="m", state=st)["master_context"], 90000)

	def test_claude_window(self):
		"""The window is >= 100000 and >= sub-agent cap + margin; apply keeps other keys and refuses a non-object file."""
		self.assertEqual(T.claude_window(120000, 150000), 150000 + T._providers().get_provider("claude").COMPACT_MARGIN)
		self.assertEqual(T.claude_window(300000, 150000), 300000)
		self.assertEqual(T.claude_window(50000, 20000), 100000)
		with tempfile.TemporaryDirectory() as d:
			p = os.path.join(d, "settings.local.json")
			with open(p, "w") as f:
				json.dump({"permissions": {"allow": ["Bash(ls)"]}, "modelSettings": {"claude-opus-5-5": {"effortLevel": "high"}}}, f)
			ch = T.apply_claude_windows(p, {"claude-opus-5-5": 185000}, P.write_atomic)
			self.assertEqual(ch, [("claude-opus-5-5", None, 185000)])
			doc = jload(p)
			self.assertEqual(doc["permissions"], {"allow": ["Bash(ls)"]})
			self.assertEqual(doc["modelSettings"]["claude-opus-5-5"], {"effortLevel": "high", "autoCompactWindow": 185000})
			self.assertEqual(T.apply_claude_windows(p, {"claude-opus-5-5": 185000}, P.write_atomic), [])
			with open(p, "w") as f:
				f.write("[1, 2]")
			with self.assertRaises(ValueError):
				T.apply_claude_windows(p, {"claude-opus-5-5": 185000}, P.write_atomic)
			self.assertEqual(text(p), "[1, 2]")


class StartRequests(unittest.TestCase):
	"""session-stats.py records the tokens of the first requests of a transcript (the measured warm-up)."""

	def test_first_twenty_requests_recorded(self):
		"""A 25-request Claude transcript -> start_requests holds the first 20 [input, cache_read, cache_creation, output]."""
		S = load("kitcompact_stats", tkit.kit_path("session-stats", folder=KIT))
		with tempfile.TemporaryDirectory() as d:
			p = os.path.join(d, "s.jsonl")
			with open(p, "w") as f:
				for i in range(25):
					u = {"input_tokens": 10, "cache_read_input_tokens": 50000 + i * 1000, "cache_creation_input_tokens": 900, "output_tokens": 40 + i}
					f.write(json.dumps({"type": "assistant", "message": {"id": "m%d" % i, "model": "claude-opus-5-5", "usage": u,
					                    "content": []}}) + "\n")
			row = S.analyse(p, "session")
			self.assertNotIn("start_requests", S.analyse(p, "agent"))	# sub-agent rows stay small
		self.assertEqual(row["requests"], 25)
		self.assertEqual(len(row["start_requests"]), S.START_REQUESTS)
		self.assertEqual(S.START_REQUESTS, T.START_REQUESTS)
		self.assertEqual(row["start_requests"][0], [10, 50000, 900, 40])
		self.assertEqual(row["start_requests"][19], [10, 69000, 900, 59])
		e = rec([dict(row, file="r%d" % i, start=iso_utc(1), peak_context=200000) for i in range(3)])["models"]["claude-opus-5-5"]
		self.assertEqual((e["measured"], e["warm"]), (3, 10 + 59000 + 900))


class Project(unittest.TestCase):
	"""A temp project with a copy of the kit and an isolated state dir; this test process is the session."""

	CONFIG = None

	def setUp(self):
		"""Copy the kit into a temp project, write the kit config and prepare the isolated environment."""
		self.tmp = tempfile.mkdtemp(prefix="kitcompact-")
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.proj = os.path.join(self.tmp, "proj")
		os.makedirs(os.path.join(self.proj, "docs", "agent-status"))
		tkit.copy_kit(os.path.join(self.proj, "session-master-kit"), KIT, skip=(".git", "__pycache__", ".DS_Store", "plugins", "briefs", ".state", "session-master-config.json", ))
		if self.CONFIG is not None:
			with open(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), "w") as f:
				json.dump(self.CONFIG, f)
		self.state = os.path.join(self.tmp, "state")
		os.makedirs(self.state)
		home = os.path.join(self.tmp, "home")
		os.makedirs(home)
		self.env = scrubbed_env(SESSION_MASTER_DIR=self.state, CLAUDE_MASTER_DIR=self.state, SESSION_MASTER_PID=os.getpid(),
		                        CLAUDE_SESSION_PID=os.getpid(), HOME=home, USERPROFILE=home)

	def run_k(self, script, *args, stdin=None, env=None):
		"""Run a kit script of the temp project; return (exit code, stdout, stderr)."""
		r = subprocess.run([sys.executable, "-I", os.path.join(self.proj, "session-master-kit", script)] + list(args), cwd=self.proj,
		                   env=env or self.env, input=stdin, capture_output=True, text=True, timeout=120)
		return r.returncode, r.stdout, r.stderr

	def hook(self, script, payload, *args, env=None):
		"""Pipe the JSON PAYLOAD into a hook script; return its stdout."""
		rc, out, err = self.run_k(script, *args, stdin=json.dumps(payload), env=env)
		self.assertEqual(rc, 0, err)
		return out

	def context_of(self, out):
		"""Return the additionalContext of a hook's JSON output ("" for no output)."""
		return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""

	def claude_transcript(self, name, tokens, model="claude-opus-5-5"):
		"""Write a Claude Code transcript whose last request had TOKENS context; return its path."""
		p = os.path.join(self.tmp, name + ".jsonl")
		rec = {"type": "assistant", "message": {"id": name, "model": model, "usage": {"input_tokens": 100, "cache_read_input_tokens": tokens - 100,
		       "cache_creation_input_tokens": 0, "output_tokens": 50}}}
		with open(p, "w") as f:
			f.write(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n" + json.dumps(rec) + "\n")
		return p

	def codex_transcript(self, name, tokens, model="gpt-5"):
		"""Write a Codex rollout transcript whose last request had TOKENS context; return its path."""
		p = os.path.join(self.tmp, name + ".jsonl")
		lines = [{"type": "session_meta", "payload": {"id": name}}, {"type": "turn_context", "payload": {"model": model}},
		         {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": tokens, "cached_input_tokens": tokens - 100}}}}]
		with open(p, "w") as f:
			f.write("".join(json.dumps(x) + "\n" for x in lines))
		return p

	def gemini_transcript(self, name, tokens, model="gemini-2.5-pro"):
		"""Write a Gemini CLI session JSON whose last message had TOKENS context; return its path."""
		p = os.path.join(self.tmp, name + ".json")
		with open(p, "w") as f:
			json.dump({"messages": [{"type": "gemini", "model": model, "tokens": {"input": tokens, "cached": 0}}]}, f)
		return p

	def antigravity_transcript(self, sid, tokens, brain=None, model="gemini-2.5-pro"):
		"""Write the Antigravity brain transcript for SID with an old enough request to be idle."""
		brain = brain or os.path.join(self.env["HOME"], ".gemini", "antigravity", "brain")
		p = os.path.join(brain, sid, ".system_generated", "logs", "transcript.jsonl")
		os.makedirs(os.path.dirname(p), exist_ok=True)
		with open(p, "w") as f:
			f.write(json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "model": model, "input_tokens": 100,
			                    "cache_read_tokens": tokens - 100, "created_at": "2020-01-01T00:00:00Z"}) + "\n")
		return p

	def antigravity_prompt(self, sid=None, env=None, **extra):
		"""Run a PreInvocation hook and return Antigravity's injected system message."""
		payload = dict(hookEventName="PreInvocation", invocationNum=0, **extra)
		if sid is not None:
			payload["conversationId"] = sid
		out = json.loads(self.hook("main-context-hook.py", payload, env=env) or "{}")
		return "\n".join(step["systemMessage"]["systemMessage"] for step in out.get("injectSteps", []))

	def prompt(self, tp, sid="s1", event="UserPromptSubmit"):
		"""Run main-context-hook.py for transcript TP and return the injected context text."""
		return self.context_of(self.hook("main-context-hook.py", {"session_id": sid, "transcript_path": tp, "hook_event_name": event}))


class TuneCommand(Project):
	"""`master.py context-tune` on a fixture ledger in the isolated state dir."""

	def test_context_tune_json_and_saved(self):
		"""The command reads <state>/session-stats.jsonl, prints the JSON document and saves context-limits.json."""
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
		rc, out, err = self.run_k("master.py", "context-tune", "--json")
		self.assertEqual(rc, 0, err)
		doc = json.loads(out)
		self.assertIn("recommended", doc["models"]["claude-opus-5-5"])
		self.assertNotIn("hard", doc["models"]["claude-opus-5-5"])	# the command only recommends
		self.assertEqual(doc["ledger_rows"], len(FIXTURE))
		self.assertEqual(jload(os.path.join(self.state, "context-limits.json"))["models"]["claude-opus-5-5"]["recommended"],
		                 doc["models"]["claude-opus-5-5"]["recommended"])
		with open(os.path.join(self.proj, "CLAUDE.md"), "w") as f:
			f.write("x" * 8000)	# ~2k tokens loaded at session start
		rc, out, err = self.run_k("master.py", "context-tune")
		self.assertIn("claude-opus-5-5", out)
		self.assertIn("autoCompactWindow", out)
		self.assertIn("start-load estimate: ~2k tokens", out)
		for part in ("tuning is off", "inputs: start 54k", "restart $", "recommended: ", "optimum", "floor 150k", "cost per useful request",
		             "no active limit", "apply: master.py context-tune --apply claude-opus-5-5",
		             "restart = new session (warm-up 10 requests + handover)", "start-load estimate"):
			self.assertIn(part, out)
		rc, out, err = self.run_k("master.py", "context-tune", "--bogus")
		self.assertEqual(rc, 2)

	def test_history_command(self):
		"""Each saved recompute appends history lines; --history N prints them with the trend; --dry-run adds none."""
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
		rc, out, err = self.run_k("master.py", "context-tune", "--history")
		self.assertEqual(rc, 0, err)
		self.assertIn("no recompute recorded yet", out)
		for args in (("--dry-run",), (), ()):
			self.assertEqual(self.run_k("master.py", "context-tune", *args)[0], 0)
		hist = os.path.join(self.state, T.HISTORY_FILE)
		self.assertEqual(len(text(hist).splitlines()), 2 * 3)	# two saved recomputes x three models
		rc, out, err = self.run_k("master.py", "context-tune", "--history", "4")
		self.assertEqual(rc, 0, err)
		self.assertIn("newest 4 line(s)", out)
		self.assertIn("trend claude-opus-5-5", out)
		self.assertIn("(recommended ", out)	# no limit is active: the history shows the recommendation only
		rc, out, err = self.run_k("master.py", "context-tune", "--history", "--model", "claude-opus-5-5", "--json")
		self.assertEqual(rc, 0, err)
		rows = [json.loads(l) for l in out.splitlines()]
		self.assertEqual([r["model"] for r in rows], ["claude-opus-5-5"] * 2)

	def test_apply_claude_writes_model_windows(self):
		"""--apply-claude --settings FILE writes modelSettings.<model>.autoCompactWindow; --dry-run writes nothing."""
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
		target = os.path.join(self.tmp, "s.json")
		rc, out, err = self.run_k("master.py", "context-tune", "--dry-run", "--apply-claude", "--settings", target)
		self.assertEqual(rc, 0, err)
		self.assertFalse(os.path.exists(target))
		self.assertFalse(os.path.exists(os.path.join(self.state, "context-limits.json")))
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-claude", "--settings", target)
		self.assertEqual(rc, 0, err)
		ms = jload(target)["modelSettings"]
		self.assertEqual(ms["claude-opus-5-5"]["autoCompactWindow"], 150000 + 34000)	# its recommendation + the Claude buffer
		self.assertNotIn("gpt-5", ms)
		self.assertNotIn("outputStyle", jload(target))	# the style goes only into the project's .claude/settings.local.json
		self.assertNotIn("deniedMcpServers", jload(target))	# so do the built-in MCP server switches

	def test_apply_claude_output_style(self):
		"""--apply-claude sets the recommended output style in the project's local settings only; a chosen style stays."""
		local = os.path.join(self.proj, ".claude", "settings.local.json")
		rc, out, err = self.run_k("master.py", "context-tune", "--dry-run", "--apply-claude")
		self.assertEqual(rc, 0, err)
		self.assertIn("apply-claude: outputStyle unset -> Concise (applies after /clear or a restart) (dry run)", out)
		self.assertFalse(os.path.exists(local))
		os.makedirs(os.path.dirname(local))
		with open(local, "w") as f:
			json.dump({"permissions": {"allow": ["Bash(ls)"]}}, f)
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-claude", "--only", "output-style", "--settings", ".claude/settings.local.json")
		self.assertEqual(rc, 0, err)
		self.assertEqual(jload(local), {"permissions": {"allow": ["Bash(ls)"]}, "outputStyle": "Concise"})
		with open(local, "w") as f:
			json.dump({"outputStyle": "Explanatory"}, f)
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-claude", "--only", "output-style")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("outputStyle", out)
		self.assertEqual(jload(local), {"outputStyle": "Explanatory"})
		with open(local, "w") as f:
			f.write("{")
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-claude")
		self.assertEqual(rc, 2)
		self.assertIn("not changed", err)
		with open(local) as f:
			self.assertEqual(f.read(), "{")

	def test_apply_claude_builtin_mcp(self):
		"""--apply-claude switches the built-in MCP servers off in the project's local settings; --only applies items separately."""
		local = os.path.join(self.proj, ".claude", "settings.local.json")
		chrome = {"serverName": "claude-in-chrome"}
		rc, out, err = self.run_k("master.py", "context-tune", "--dry-run", "--apply-claude")
		self.assertEqual(rc, 0, err)
		self.assertIn('apply-claude: claude-in-chrome off: deniedMcpServers += {"serverName": "claude-in-chrome"} (applies to new sessions) (dry run)', out)
		self.assertIn("apply-claude: claude-artifacts off: enableArtifact = false (applies to new sessions) (dry run)", out)
		self.assertFalse(os.path.exists(local))
		os.makedirs(os.path.dirname(local))
		with open(local, "w") as f:
			json.dump({"outputStyle": "Explanatory", "deniedMcpServers": [{"serverName": "other"}]}, f)
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-claude", "--only", "claude-in-chrome")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("claude-artifacts", out)
		self.assertEqual(jload(local), {"outputStyle": "Explanatory", "deniedMcpServers": [{"serverName": "other"}, chrome]})
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-claude", "--only", "builtin-mcp")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("claude-in-chrome", out)
		self.assertEqual(jload(local), {"outputStyle": "Explanatory", "deniedMcpServers": [{"serverName": "other"}, chrome],
		                                "enableArtifact": False})
		with open(local, "w") as f:
			json.dump({}, f)
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-claude", "--only", "output-style,windows")
		self.assertEqual(rc, 0, err)
		self.assertEqual(jload(local), {"outputStyle": "Concise"})
		for bad in (["--apply-claude", "--only", "nothing"], ["--apply-claude", "--only", ","], ["--only", "builtin-mcp"],
		            ["--apply-gemini", "--only", "builtin-mcp"]):
			rc, out, err = self.run_k("master.py", "context-tune", *bad)
			self.assertEqual(rc, 2, bad)
			self.assertIn("--only needs --apply-claude", err)
		self.assertEqual(jload(local), {"outputStyle": "Concise"})


class HookTuningOffByDefault(Project):
	"""Without `context_tuning.enabled` the hook neither uses a cached result nor recomputes one."""

	def test_cached_result_ignored_and_no_recompute(self):
		"""A cached 100k limit does not trigger at 105k, and a ledger does not make the hook write context-limits.json."""
		T.save_tuned(self.state, {"models": {"claude-opus-5-5": {"hard": 100000, "soft": 80000}}}, P.write_atomic)
		self.assertEqual(self.prompt(self.claude_transcript("d", 105000)), "")
		os.remove(T.tuned_path(self.state))
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
		self.prompt(self.claude_transcript("a", 50000))
		self.assertFalse(os.path.exists(T.tuned_path(self.state)))
		self.assertFalse(os.path.exists(os.path.join(self.state, T.HISTORY_FILE)))


class HookDefault(Project):
	"""Tuning on, without auto_compact: the hard limit keeps the hand-over banner; a tuned limit moves the threshold."""

	CONFIG = {"context_tuning": {"enabled": True}}

	def test_below_and_at_the_limits(self):
		"""Claude defaults 115k / 150k: 100k nothing; 120k soft; 160k banner; a tuned 100k limit makes 105k a hard hit."""
		self.assertEqual(self.prompt(self.claude_transcript("a", 100000)), "")
		self.assertIn("suggest a new session", self.prompt(self.claude_transcript("b", 120000)))
		self.assertIn("TIME FOR NEW SESSION!", self.prompt(self.claude_transcript("c", 160000)))
		T.save_tuned(self.state, {"models": {"claude-opus-5-5": {"hard": 100000, "soft": 80000}}}, P.write_atomic)
		out = self.prompt(self.claude_transcript("d", 105000))
		self.assertIn(">= 100k", out)
		self.assertIn("TIME FOR NEW SESSION!", out)
		self.assertEqual(self.prompt(self.claude_transcript("e", 105000, model="claude-sonnet-5-5")), "")	# other model: not tuned

	def test_hook_retunes_when_stale(self):
		"""No cached result + a ledger -> the prompt hook computes context-limits.json itself."""
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
		self.prompt(self.claude_transcript("a", 50000))
		self.assertIn("claude-opus-5-5", jload(os.path.join(self.state, "context-limits.json"))["models"])
		self.assertEqual(len(T.read_history(self.state, 0)), 3)	# one history line per model
		self.prompt(self.claude_transcript("b", 50000))	# fresh result: no second recompute
		self.assertEqual(len(T.read_history(self.state, 0)), 3)

	def test_gemini_hooks_retune_when_stale(self):
		"""Both Gemini hosts retune from the ledger and sync a configured Gemini CLI compression threshold."""
		cfg = {"context_tuning": {"enabled": True}, "main_context": {"auto_compact": {"gemini_settings": ".gemini/settings.json"}}}
		P.write_atomic(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), json.dumps(cfg))
		row = session_row("gemini-2.5-pro", 40000, 140000, 50, provider="gemini")
		P.write_atomic(os.path.join(self.state, "session-stats.jsonl"), json.dumps(row) + "\n")
		self.antigravity_transcript("tune", 40000)
		self.antigravity_prompt("tune")
		self.assertIn("gemini-2.5-pro", jload(T.tuned_path(self.state))["models"])
		settings = os.path.join(self.proj, ".gemini", "settings.json")
		self.assertEqual(jload(settings)["model"]["compressionThreshold"], 0.345)
		os.remove(T.tuned_path(self.state))
		os.remove(settings)
		self.prompt(self.gemini_transcript("tune", 40000), event="BeforeAgent")
		self.assertIn("gemini-2.5-pro", jload(T.tuned_path(self.state))["models"])
		self.assertEqual(jload(settings)["model"]["compressionThreshold"], 0.345)


class HookCompact(Project):
	"""With auto_compact on, the hard limit asks for the provider's compaction command (Claude, Codex, Gemini CLI)."""

	CONFIG = {"main_context": {"auto_compact": {"enabled": True}}}

	def test_compact_message_per_provider(self):
		"""At the hard limit: Claude and Codex -> /compact, Gemini CLI -> /compress; below soft -> nothing."""
		out = self.prompt(self.claude_transcript("c", 310000))
		self.assertIn("COMPACT NOW", out)
		self.assertIn("type `/compact`", out)
		self.assertIn("Rewrite the handover first", out)
		self.assertNotIn("TIME FOR NEW SESSION", out)
		self.assertIn("type `/compact`", self.prompt(self.codex_transcript("x", 310000)))
		self.assertIn("type `/compress`", self.prompt(self.gemini_transcript("g", 310000), event="BeforeAgent"))
		self.assertEqual(self.prompt(self.codex_transcript("y", 100000)), "")
		self.assertIn("at 150k the session compacts", self.prompt(self.claude_transcript("s", 120000)))	# the Claude defaults
		self.assertIn("at 300k the session compacts", self.prompt(self.codex_transcript("t", 250000)))	# other providers: 200k / 300k

	def test_antigravity_limits_and_transcript_fallback(self):
		"""Resolve the conversation's brain transcript by payload or environment and request /compact at the hard limit."""
		self.antigravity_transcript("default-brain", 100000)
		self.assertEqual(self.antigravity_prompt("default-brain"), "")
		self.antigravity_transcript("default-brain", 200000)
		out = self.antigravity_prompt("default-brain")
		self.assertIn("keep the handover current", out)
		self.assertNotIn("COMPACT NOW", out)
		brain = os.path.join(self.tmp, "custom-brain")
		p = self.antigravity_transcript("env-id", 300000, brain=brain)
		env = dict(self.env, ANTIGRAVITY_BRAIN_DIR=brain, ANTIGRAVITY_CONVERSATION_ID="env-id")
		out = self.antigravity_prompt(env=env)
		self.assertIn("CONTEXT 300k >= 300k", out)
		self.assertIn("COMPACT NOW", out)
		self.assertIn("TIME TO COMPACT: type /compact", out)
		self.assertNotIn("/compress", out)
		self.assertEqual(self.antigravity_prompt("missing", env=env), "")
		self.assertIn("TIME TO COMPACT: type /compact", self.antigravity_prompt("missing", env=env, transcriptPath=p))
		self.assertIn("TIME TO COMPACT: type /compact", self.prompt(p))	# transcript format when no Gemini hook protocol identifies the host
		self.assertEqual(T.compact_command("gemini", "antigravity"), "/compact")
		self.assertEqual(T.compact_command("gemini", "gemini-cli"), "/compress")

	def test_antigravity_applied_model_limit_and_guard(self):
		"""The resolved transcript selects an applied model limit and lets the handover guard see the soft crossing."""
		model = "gemini-2.5-pro"
		T.apply_limits(self.state, self.CONFIG, model, 150000, 100000, P.write_atomic, provider="gemini")
		handover = os.path.join(self.proj, "docs", "handover.md")
		P.write_atomic(handover, "# Handover\n")
		os.utime(handover, (1, 1))
		self.antigravity_transcript("guard", 120000)
		out = self.antigravity_prompt("guard")
		self.assertIn("soft 100k, hard 150k", out)
		self.assertIn("CRITICAL: write handover", out)
		os.utime(handover, None)
		self.assertNotIn("CRITICAL: write handover", self.antigravity_prompt("guard"))
		self.antigravity_transcript("guard", 150000)
		self.assertIn("TIME TO COMPACT: type /compact", self.antigravity_prompt("guard"))

	def test_unknown_provider_falls_back_to_the_banner(self):
		"""A provider without a compaction command keeps the hand-over banner."""
		mch = load("kitcompact_mch", os.path.join(self.proj, "session-master-kit", "main-context-hook.py"))
		mch.CFG = {"auto_compact": {"enabled": True, "require_idle": False}}	# in-process: no readiness check against the ambient state
		self.assertIn("TIME FOR NEW SESSION!", mch.hard_message(310000, 300000, "TIME FOR NEW SESSION!", "cursor"))
		self.assertIn("/compact", mch.hard_message(310000, 300000, "TIME FOR NEW SESSION!", "claude"))


class CompactionSafety(Project):
	"""The master state is saved before a compaction and added back after it; other sessions save nothing."""

	def setUp(self):
		"""Claim the master role and register one running agent."""
		super().setUp()
		rc, out, err = self.run_k("master.py", "claim", "m-compact")
		self.assertEqual(rc, 0, out + err)
		self.status = os.path.join(self.proj, "docs", "agent-status", "job-a.md")
		with open(self.status, "w") as f:
			f.write("Hard rules read: docs/hard-rules.md\n- step one\n")
		rc, out, err = self.run_k("master.py", "agent-add", "--from", "m-compact", "job-a", "does a", "--status", "docs/agent-status/job-a.md")
		self.assertEqual(rc, 0, out + err)

	def snapshot(self):
		"""Return the saved pre-compaction snapshot."""
		return T.read_snapshot(self.state)

	def move_lock_to_other_process(self):
		"""Rewrite the master lock so that another live process named `other-master` holds it."""
		other = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
		self.addCleanup(other.wait)
		self.addCleanup(other.kill)
		lock_path = os.path.join(self.state, "master.json")
		lock = jload(lock_path)
		lock.update(pid=other.pid, name="other-master")
		lock.pop("lstart", None)
		with open(lock_path, "w") as f:
			json.dump(lock, f)

	def test_claude_pre_and_session_start(self):
		"""PreCompact prints summary instructions and saves the snapshot; SessionStart(compact) re-checks and re-injects once."""
		tp = self.claude_transcript("m", 290000)
		self.assertIn("SUB-AGENT MODEL TIERS:", self.prompt(tp))
		self.assertNotIn("SUB-AGENT MODEL TIERS:", self.prompt(tp))
		out = self.hook("master.py", {"session_id": "s1", "transcript_path": tp, "hook_event_name": "PreCompact", "trigger": "auto",
		                              "custom_instructions": None}, "event-hook")
		self.assertIn("MASTER `m-compact`", out)
		self.assertIn("job-a", out)
		snap = self.snapshot()
		self.assertTrue(snap["pending"])
		self.assertEqual((snap["master"], snap["context"], snap["session_id"]), ("m-compact", 290000, "s1"))
		self.assertEqual([a["agent"] for a in snap["agents"]], ["job-a"])
		self.hook("master.py", {"session_id": "s1", "transcript_path": tp, "hook_event_name": "PostCompact", "trigger": "auto",
		                        "compact_summary": "..."}, "event-hook")
		self.assertIn("post_ts", self.snapshot())
		with open(self.status, "a") as f:
			f.write("STATUS: DONE\n")
		ctx = self.context_of(self.hook("master.py", {"session_id": "s1", "transcript_path": tp, "hook_event_name": "SessionStart",
		                                              "source": "compact"}, "session-hook"))
		self.assertIn("Master role: KEPT", ctx)
		self.assertIn("m-compact", ctx)
		self.assertIn("Finished during compaction (read their status files): job-a", ctx)
		self.assertIn("docs/handover.md", ctx)
		self.assertFalse(self.snapshot()["pending"])
		rows = [json.loads(l) for l in text(os.path.join(self.state, T.COMPACTIONS_FILE)).splitlines()]
		self.assertEqual([r["event"] for r in rows], ["pre", "post", "reinject"])
		# the prompt hook does not add it a second time
		after = self.claude_transcript("after", 60000)
		ctx = self.prompt(after)
		self.assertNotIn("SESSION STATE AFTER COMPACTION", ctx)
		self.assertIn("SUB-AGENT MODEL TIERS:", ctx)
		self.assertNotIn("SUB-AGENT MODEL TIERS:", self.prompt(after))

	def test_session_start_reports_a_lost_role(self):
		"""When another live session holds the lock after the compaction, the text says the role is not confirmed."""
		tp = self.claude_transcript("m", 290000)
		self.hook("master.py", {"session_id": "s1", "transcript_path": tp, "hook_event_name": "PreCompact", "trigger": "auto"}, "event-hook")
		self.move_lock_to_other_process()
		ctx = self.context_of(self.hook("master.py", {"session_id": "s1", "transcript_path": tp, "hook_event_name": "SessionStart",
		                                              "source": "compact"}, "session-hook"))
		self.assertIn("NOT CONFIRMED", ctx)
		self.assertIn("other-master", ctx)

	def test_non_master_saves_nothing(self):
		"""A PreCompact of a session that is not the master writes no snapshot and prints nothing."""
		self.move_lock_to_other_process()
		out = self.hook("master.py", {"session_id": "s2", "transcript_path": self.claude_transcript("n", 200000),
		                              "hook_event_name": "PreCompact", "trigger": "manual"}, "event-hook")
		self.assertEqual(out.strip(), "")
		self.assertEqual(self.snapshot(), {})
		out = self.hook("master.py", {"session_id": "s2", "hook_event_name": "SessionStart", "source": "compact"}, "session-hook")
		self.assertEqual(out.strip(), "")

	def test_sub_agent_compaction_is_ignored(self):
		"""PreCompact fired inside a sub-agent (agent_id) does not touch the master snapshot."""
		self.hook("master.py", {"session_id": "s1", "agent_id": "a1", "transcript_path": self.claude_transcript("sa", 200000),
		                        "hook_event_name": "PreCompact", "trigger": "auto"}, "event-hook")
		self.assertEqual(self.snapshot(), {})

	def test_gemini_reinjects_on_the_next_prompt(self):
		"""Gemini CLI: PreCompress saves the snapshot (no stdout); the next BeforeAgent prompt with a small context adds it back once."""
		big = self.gemini_transcript("g1", 300000)
		self.assertIn("SUB-AGENT MODEL TIERS:", self.prompt(big, sid="g1", event="BeforeAgent"))
		out = self.hook("master.py", {"session_id": "g1", "transcript_path": big, "hook_event_name": "PreCompress", "trigger": "auto"}, "event-hook")
		self.assertEqual(out.strip(), "")
		self.assertTrue(self.snapshot()["pending"])
		ctx = self.prompt(big, sid="g1", event="BeforeAgent")	# not compacted yet
		self.assertNotIn("SESSION STATE AFTER COMPACTION", ctx)
		self.assertNotIn("SUB-AGENT MODEL TIERS:", ctx)
		small = self.gemini_transcript("g1b", 80000)
		ctx = self.prompt(small, sid="g1", event="BeforeAgent")
		self.assertIn("SESSION STATE AFTER COMPACTION", ctx)
		self.assertIn("SUB-AGENT MODEL TIERS:", ctx)
		self.assertIn("m-compact", ctx)
		self.assertIn("job-a", ctx)
		self.assertFalse(self.snapshot()["pending"])
		ctx = self.prompt(small, sid="g1", event="BeforeAgent")
		self.assertNotIn("SESSION STATE AFTER COMPACTION", ctx)
		self.assertNotIn("SUB-AGENT MODEL TIERS:", ctx)
		self.assertNotIn("SESSION STATE AFTER COMPACTION", self.prompt(small, sid="other", event="BeforeAgent"))

	def test_antigravity_snapshot_and_reinject_without_compaction_hooks(self):
		"""PreInvocation saves the master state; a context drop below 60% re-injects it once for the same conversation."""
		P.write_atomic(os.path.join(self.proj, "session-master-kit", "session-master-config.json"),
		               json.dumps({"main_context": {"auto_compact": True, "soft": 150000}}))
		lock_path = os.path.join(self.state, "master.json")
		lock = jload(lock_path)
		lock["session_id"] = "ag-master"
		P.write_atomic(lock_path, json.dumps(lock))
		self.env["ANTIGRAVITY_CONVERSATION_ID"] = "ag-master"
		self.antigravity_transcript("ag-master", 300000)
		out = self.antigravity_prompt()
		self.assertIn("compaction deferred:", out)
		self.assertIn("sub-agent(s) running", out)
		snap = self.snapshot()
		self.assertTrue(snap["pending"])
		self.assertEqual((snap["session_id"], snap["context"], snap["master"]), ("ag-master", 300000, "m-compact"))
		self.assertEqual([a["agent"] for a in snap["agents"]], ["job-a"])
		self.antigravity_transcript("other", 310000)
		self.antigravity_prompt("other")
		self.assertEqual(self.snapshot(), snap)
		self.antigravity_transcript("ag-master", 180000)
		self.assertNotIn("SESSION STATE AFTER COMPACTION", self.antigravity_prompt())
		self.assertEqual(self.snapshot()["context"], 300000)
		self.antigravity_transcript("ag-master", 170000)
		self.antigravity_transcript("other", 80000)
		self.assertNotIn("SESSION STATE AFTER COMPACTION", self.antigravity_prompt("other"))
		out = self.antigravity_prompt()
		self.assertIn("SESSION STATE AFTER COMPACTION", out)
		self.assertIn("m-compact", out)
		self.assertIn("job-a", out)
		self.assertFalse(self.snapshot()["pending"])
		self.assertNotIn("SESSION STATE AFTER COMPACTION", self.antigravity_prompt())


class ApplyLimits(unittest.TestCase):
	"""The tuning only recommends; apply_limits makes a model's limit active, validated, locked, and kept by every recompute."""

	OPUS, SONNET = "claude-opus-5-5", "claude-sonnet-5-5"

	def setUp(self):
		"""Create a state folder with a fixture ledger (opus: 5 sessions, sonnet: 3) and run the first recompute."""
		self.st = tempfile.mkdtemp(prefix="kitapply-")
		self.addCleanup(shutil.rmtree, self.st, True)
		self.rows = FIXTURE + [session_row(self.SONNET, 40000, 40000 + 1500 * 99, 100) for _ in range(3)]
		self.write_ledger(self.rows)
		self.doc = T.run_tune(self.st, ON, P)

	def write_ledger(self, rows):
		"""Write ROWS as the statistics ledger of the state folder."""
		with open(os.path.join(self.st, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in rows))

	def entry(self, model=None):
		"""Return the saved tuning entry of MODEL (opus by default)."""
		return T.load_tuned(self.st)["models"][model or self.OPUS]

	def test_first_recompute_activates_nothing(self):
		"""Without a previous limit neither model gets an active limit; the hooks and the dashboard keep the configured ones."""
		for model in (self.OPUS, self.SONNET):
			e = self.entry(model)
			self.assertIn("recommended", e)
			self.assertNotIn("hard", e)
			self.assertIsNone(T.tuned_limits(self.st, model, ON))
			self.assertEqual(P.context_limits("claude", {}, {}, model=model, state=self.st)["master_context"], 150000)

	def test_apply_then_recompute_keeps_the_limit(self):
		"""An applied limit survives recomputes with a far recommendation, other statistics and a model without statistics."""
		T.apply_limits(self.st, ON, self.OPUS, 123000, 91000, P.write_atomic, provider="claude")
		T.apply_limits(self.st, ON, "ghost-model", 150000, 100000, P.write_atomic, provider="claude")
		fast = [session_row(self.OPUS, 50000, 50000 + 40000 * 49, 50) for _ in range(5)]	# recommends the ceiling
		self.write_ledger(fast)
		T.run_tune(self.st, ON, P)
		e = self.entry()
		self.assertEqual((e["hard"], e["soft"], e["applied"], e["previous"]), (123000, 91000, True, 123000))
		self.assertEqual(e["recommended"], 150000)	# the ceiling: the Claude default hard limit
		self.assertTrue(e["differs"])
		self.assertEqual(T.applied_limits(self.st, self.OPUS), (91000, 123000))
		ghost = self.entry("ghost-model")
		self.assertEqual((ghost["hard"], ghost["soft"], ghost["applied"], ghost.get("kept")), (150000, 100000, True, True))
		self.assertNotIn("hard", self.entry(self.SONNET) if self.SONNET in T.load_tuned(self.st)["models"] else {})

	def test_apply_keeps_everything_else_and_logs(self):
		"""apply_limits changes hard, soft, applied only (other entries and fields stay) and appends one history line."""
		before = T.load_tuned(self.st)
		n = len(T.read_history(self.st, 0))
		e = T.apply_limits(self.st, ON, self.OPUS, 210000, 160000, P.write_atomic)
		after = T.load_tuned(self.st)
		self.assertEqual(e, after["models"][self.OPUS])
		self.assertEqual({k: v for k, v in after["models"][self.OPUS].items() if k not in ("hard", "soft", "applied", "previous")},
		                 {k: v for k, v in before["models"][self.OPUS].items() if k not in ("hard", "soft", "applied", "previous")})
		self.assertEqual(after["models"][self.SONNET], before["models"][self.SONNET])
		hist = T.read_history(self.st, 0)
		self.assertEqual(len(hist), n + 1)
		self.assertEqual((hist[-1]["model"], hist[-1]["hard"], hist[-1]["applied"]), (self.OPUS, 210000, True))
		T.apply_limits(self.st, ON, self.OPUS, 220000, 170000, P.write_atomic)
		self.assertEqual(self.entry()["previous"], 210000)

	def test_apply_validation(self):
		"""Not positive whole numbers, soft above hard, hard above the model window, no model: ValueError, nothing written."""
		raw = text(T.tuned_path(self.st))
		for model, hard, soft in ((self.OPUS, 0, 0), (self.OPUS, -5, -9), (self.OPUS, True, 1), (self.OPUS, "200000", 100000),
		                          (self.OPUS, 200000, 1.5), (self.OPUS, 100000, 150000), ("claude-haiku-5", 250000, 100000),
		                          (self.OPUS, 2000000, 100000), ("", 200000, 100000), (None, 200000, 100000)):
			with self.assertRaises(ValueError, msg=(model, hard, soft)):
				T.apply_limits(self.st, ON, model, hard, soft, P.write_atomic)
		self.assertEqual(text(T.tuned_path(self.st)), raw)
		self.assertEqual(T.check_limits(ON, "claude-haiku-5", 200000, 200000), (200000, 200000))
		T.apply_limits(self.st, {"context_tuning": {"model_windows": {"opus": 400000}}}, self.OPUS, 400000, 300000, P.write_atomic)
		with self.assertRaises(ValueError):
			T.check_limits({"context_tuning": {"model_windows": {"opus": 400000}}}, self.OPUS, 400001, 300000)

	def test_priority(self):
		"""applied > provider-wide rule > not-applied active limit (tuning on) > configured; applied works with the tuning off."""
		model = self.OPUS
		cfg_off = {"main_context": {"soft": 200000, "hard": 300000}}
		cfg_on = dict(cfg_off, context_tuning={"enabled": True})
		rule = {"provider_rules": {"claude": {"master_context": 90000, "master_soft": 70000}}}
		got = lambda cfg, settings, m=model: P.context_limits("claude", cfg, settings, model=m, state=self.st)
		doc = T.load_tuned(self.st)
		doc["models"][model].update({"hard": 150000, "soft": 110000})	# an active limit of an older version: not applied
		T.save_tuned(self.st, doc, P.write_atomic)
		self.assertEqual((got(cfg_off, {})["master_context"], got(cfg_off, {})["master_soft"]), (300000, 200000))
		tuned = got(cfg_on, {})
		self.assertEqual((tuned["master_context"], tuned["master_soft"], tuned.get("tuned"), tuned.get("applied")), (150000, 110000, True, None))
		self.assertEqual(got(cfg_on, rule)["master_context"], 90000)	# provider-wide beats a not-applied limit
		self.assertEqual(got(cfg_on, rule)["master_soft"], 70000)
		T.apply_limits(self.st, cfg_off, model, 240000, 170000, P.write_atomic)
		for cfg in (cfg_off, cfg_on):
			for settings in ({}, rule):
				a = got(cfg, settings)
				self.assertEqual((a["master_context"], a["master_soft"], a.get("applied")), (240000, 170000, True))
		other = got(cfg_on, rule, self.SONNET)	# a second model of the provider keeps its own value
		self.assertEqual((other["master_context"], other["master_soft"], other.get("applied")), (90000, 70000, None))
		T.apply_limits(self.st, cfg_off, self.SONNET, 120000, 80000, P.write_atomic)
		self.assertEqual(got(cfg_off, rule, self.SONNET)["master_context"], 120000)
		self.assertEqual(got(cfg_off, rule)["master_context"], 240000)
		self.assertEqual(P.context_limits("claude", cfg_off, rule)["master_context"], 90000)	# no model: provider-wide as before

	def test_provider_wide_soft_limit(self):
		"""The provider-wide master_soft is used without a model limit and is never above the hard limit."""
		cfg = {"main_context": {"soft": 200000, "hard": 300000}}
		self.assertEqual(P.context_limits("claude", cfg, {"provider_rules": {"claude": {"master_soft": 120000}}})["master_soft"], 120000)
		lim = P.context_limits("claude", cfg, {"provider_rules": {"claude": {"master_context": 100000, "master_soft": 120000}}})
		self.assertEqual((lim["master_context"], lim["master_soft"]), (100000, 100000))

	def test_cached_summary_lists_applied(self):
		"""active_summary reports only models with an active limit and whether it is applied."""
		T.apply_limits(self.st, ON, self.OPUS, 210000, 160000, P.write_atomic, provider="claude")
		s = T.active_summary(self.st, ON)
		self.assertEqual(sorted(s["models"]), [self.OPUS])
		self.assertTrue(s["models"][self.OPUS]["applied"])


class ApplyCommandAndHook(Project):
	"""`context-tune --apply`, the native Claude window, and the hook that recomputes a stale cache."""

	CONFIG = {"context_tuning": {"enabled": True}}

	def ledger(self, rows=None):
		"""Write the fixture ledger (opus 5 sessions + sonnet 3 sessions) into the isolated state dir."""
		rows = rows or FIXTURE + [session_row("claude-sonnet-5-5", 40000, 40000 + 1500 * 99, 100) for _ in range(3)]
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in rows))

	def settings_file(self, doc=None):
		"""Write the project's .claude/settings.local.json (DOC, or one that holds an opus window of 300000); return its path."""
		path = os.path.join(self.proj, ".claude", "settings.local.json")
		os.makedirs(os.path.dirname(path), exist_ok=True)
		with open(path, "w") as f:
			json.dump(doc if doc is not None else {"modelSettings": {"claude-opus-5-5": {"autoCompactWindow": 300000, "effortLevel": "high"}}}, f)
		return path

	def test_apply_command(self):
		"""--apply MODEL makes the recommended limits active (also in --json output order), --dry-run and unknown models change nothing."""
		self.ledger()
		rc, out, err = self.run_k("master.py", "context-tune", "--dry-run", "--apply", "claude-opus-5-5")
		self.assertEqual(rc, 0, err)
		self.assertIn("dry run, nothing written", out)
		self.assertFalse(os.path.exists(T.tuned_path(self.state)))
		rc, out, err = self.run_k("master.py", "context-tune", "--apply", "claude-nope")
		self.assertEqual(rc, 2)
		self.assertIn("no recommendation for claude-nope", err)
		rc, out, err = self.run_k("master.py", "context-tune", "--apply", "claude-opus-5-5")
		self.assertEqual(rc, 0, err)
		e = jload(T.tuned_path(self.state))["models"]["claude-opus-5-5"]
		self.assertEqual((e["hard"], e["soft"], e["applied"]), (e["recommended"], e["recommended_soft"], True))
		self.assertIn("(active, applied)", out)
		self.assertNotIn("hard", jload(T.tuned_path(self.state))["models"]["claude-sonnet-5-5"])
		rc, out, err = self.run_k("master.py", "context-tune")
		self.assertNotIn("apply: master.py context-tune --apply claude-opus-5-5", out)	# matches now: no hint
		self.assertIn("apply: master.py context-tune --apply claude-sonnet-5-5", out)
		self.assertIn("(applied)", out)
		self.assertEqual(self.run_k("master.py", "context-tune", "--apply")[0], 2)

	def test_native_window_only_when_present(self):
		"""The Claude window moves only when the settings file already holds one for the model; nothing is created otherwise."""
		self.ledger()
		path = os.path.join(self.proj, ".claude", "settings.local.json")
		rc, out, err = self.run_k("master.py", "context-tune", "--apply", "claude-opus-5-5")
		self.assertEqual(rc, 0, err)
		self.assertFalse(os.path.exists(path))	# no file: not created
		self.assertNotIn("native window", out)
		self.settings_file({"modelSettings": {"claude-sonnet-5-5": {"autoCompactWindow": 250000}}, "other": 1})
		rc, out, err = self.run_k("master.py", "context-tune", "--apply", "claude-opus-5-5")
		self.assertEqual(jload(path), {"modelSettings": {"claude-sonnet-5-5": {"autoCompactWindow": 250000}}, "other": 1})	# no window for opus
		self.settings_file()
		rc, out, err = self.run_k("master.py", "context-tune", "--apply", "claude-opus-5-5")
		self.assertEqual(rc, 0, err)
		doc = jload(path)
		hard = jload(T.tuned_path(self.state))["models"]["claude-opus-5-5"]["hard"]
		self.assertEqual(doc["modelSettings"]["claude-opus-5-5"]["effortLevel"], "high")
		self.assertEqual(doc["modelSettings"]["claude-opus-5-5"]["autoCompactWindow"], T.claude_window(hard + 45000, 150000))
		self.assertIn("native window claude-opus-5-5 300000", out)
		self.assertIn("open sessions need a restart", out)
		self.settings_file({"modelSettings": {"claude-opus-5-5": {"autoCompactWindow": "x"}}})
		self.assertEqual(self.run_k("master.py", "context-tune", "--apply", "claude-opus-5-5")[0], 0)
		self.assertEqual(jload(path)["modelSettings"]["claude-opus-5-5"]["autoCompactWindow"], "x")	# not a number: left alone
		with open(path, "w") as f:
			f.write("[1]")
		self.assertEqual(self.run_k("master.py", "context-tune", "--apply", "claude-opus-5-5")[0], 0)
		self.assertEqual(text(path), "[1]")

	def test_stale_cache_recompute_keeps_the_limit(self):
		"""A stale cache is recomputed by the prompt hook; the applied limit stays and the hook uses it."""
		self.ledger()
		self.assertEqual(self.run_k("master.py", "context-tune", "--apply", "claude-opus-5-5")[0], 0)
		e = jload(T.tuned_path(self.state))["models"]["claude-opus-5-5"]
		applied = (e["hard"], e["soft"])
		fast = [session_row("claude-opus-5-5", 50000, 50000 + 40000 * 49, 50) for _ in range(5)]
		self.ledger(fast)
		old = time.time() - 3 * 86400
		os.utime(T.tuned_path(self.state), (old, old))	# stale: older than max_age_hours and older than the ledger
		out = self.prompt(self.claude_transcript("a", applied[1] + 1000))
		e2 = jload(T.tuned_path(self.state))["models"]["claude-opus-5-5"]
		self.assertEqual((e2["hard"], e2["soft"], e2["applied"]), (applied[0], applied[1], True))
		self.assertEqual(e2["recommended"], 150000)	# the ceiling: the Claude default hard limit
		self.assertIn("suggest a new session", out)	# the applied soft limit is used by the hook
		self.assertGreater(len(T.read_history(self.state, 0)), 3)	# the hook did recompute


load_tests = tkit.load_shard


if __name__ == "__main__":
	unittest.main()
