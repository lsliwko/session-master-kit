#!/usr/bin/env python3
"""Per-model context limits and compaction safety: the limit formula on a fixture statistics ledger, `master.py context-tune`, the
main-context hook at and below the limits per provider, the Claude Code auto-compact window, and the master state written before a
compaction and added back after it. Usage: python3 test-kit-compact.py [KIT_PROJECT_ROOT] [-v]"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")


def load(name, path):
	"""Import the Python file `path` as module `name` and return it."""
	spec = importlib.util.spec_from_file_location(name, path)
	mod = importlib.util.module_from_spec(spec)
	sys.modules[name] = mod
	spec.loader.exec_module(mod)
	return mod


T = load("kitcompact_tuning", os.path.join(KIT, "context_tuning.py"))
P = load("kitcompact_providers", os.path.join(KIT, "providers.py"))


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
	return T.recommend(rows, config or {}, rates, lambda p: hard, prev=prev, tiers=TIERS)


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
		self.assertTrue(200000 <= opus["hard"] <= 300000 and opus["hard"] % 10000 == 0, opus)
		self.assertTrue(opus["base"] < opus["soft"] < opus["hard"], opus)
		self.assertGreaterEqual(opus["saving_pct"], 0)
		self.assertIn("2 session(s)", doc["models"]["claude-sonnet-5-5"]["skipped"])
		self.assertIn("price", doc["models"]["mystery-model-1"]["skipped"])
		self.assertNotIn("hard", doc["models"]["mystery-model-1"])

	def test_ceiling_and_floor(self):
		"""A fast-growing session is capped at the configured hard limit; a slow one never goes below the floor."""
		fast = [session_row("claude-opus-5-5", 50000, 50000 + 40000 * 49, 50) for _ in range(3)]
		self.assertEqual(rec(fast, hard=(200000, 250000))["models"]["claude-opus-5-5"]["hard"], 250000)
		slow = [session_row("claude-opus-5-5", 90000, 90000 + 10 * 99, 100) for _ in range(3)]
		e = rec(slow, {"context_tuning": {"min_hard_limit": 150000}})["models"]["claude-opus-5-5"]
		self.assertEqual(e["floor"], 180000)	# twice the start context beats the configured floor
		self.assertEqual(e["hard"], 180000)

	def test_floor_per_tier(self):
		"""Slow growth -> the hard limit is the tier floor: top/deep 200k, mid 150k, light 100k; an int floor applies to all tiers."""
		def slow(model):
			"""Return three slow-growing sessions of MODEL."""
			return [session_row(model, 40000, 40000 + 10 * 99, 100) for _ in range(3)]
		rows = slow("claude-opus-5-5") + slow("claude-sonnet-5-5") + slow("claude-haiku-5")
		models = rec(rows)["models"]
		self.assertEqual({m: (e["tier"], e["hard"]) for m, e in models.items()},
		                 {"claude-opus-5-5": ("top", 200000), "claude-sonnet-5-5": ("mid", 150000), "claude-haiku-5": ("light", 100000)})
		self.assertEqual(T.tier_limit(T.tune_config({})["min_hard_limit"], "deep"), 200000)
		models = rec(rows, {"context_tuning": {"min_hard_limit": 120000}})["models"]
		self.assertEqual({e["hard"] for e in models.values()}, {120000})
		models = rec(rows, {"context_tuning": {"min_hard_limit": {"mid": 170000}}})["models"]
		self.assertEqual((models["claude-sonnet-5-5"]["hard"], models["claude-opus-5-5"]["hard"]), (170000, 200000))

	def test_ceiling_never_above_the_model_window(self):
		"""max_hard_limit may raise the ceiling over main_context.hard, but never over the model's window; the floor obeys it too."""
		fast = [session_row("claude-opus-5-5", 50000, 50000 + 40000 * 49, 50) for _ in range(3)]
		self.assertEqual(rec(fast, {"context_tuning": {"max_hard_limit": 400000}})["models"]["claude-opus-5-5"]["hard"], 400000)
		cfg = {"context_tuning": {"max_hard_limit": 400000, "model_windows": {"opus": 250000}}}
		e = rec(fast, cfg)["models"]["claude-opus-5-5"]
		self.assertEqual((e["ceiling"], e["hard"], e["window"]), (250000, 250000, 250000))
		slow = [session_row("claude-haiku-5", 40000, 40000 + 10 * 99, 100) for _ in range(3)]
		e = rec(slow, {"context_tuning": {"min_hard_limit": 500000}})["models"]["claude-haiku-5"]
		self.assertEqual((e["window"], e["floor"], e["hard"]), (200000, 200000, 200000))	# haiku window 200k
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

	def test_change_threshold(self):
		"""The active limit stays while the recommendation is within change_threshold; a bigger move or a limit outside the bounds changes it."""
		fast = [session_row("claude-opus-5-5", 50000, 50000 + 40000 * 49, 50) for _ in range(3)]	# recommends the ceiling 300k
		prev = {"models": {"claude-opus-5-5": {"hard": 280000, "soft": 150000}}}
		e = rec(fast, prev=prev)["models"]["claude-opus-5-5"]
		self.assertEqual((e["recommended"], e["hard"], e["soft"], e["held"], e["changed"]), (300000, 280000, 150000, True, False))
		prev["models"]["claude-opus-5-5"]["hard"] = 250000
		e = rec(fast, prev=prev)["models"]["claude-opus-5-5"]
		self.assertEqual((e["hard"], e["previous"], e["held"], e["changed"]), (300000, 250000, False, True))
		e = rec(fast, {"context_tuning": {"change_threshold": 0.25}}, prev=prev)["models"]["claude-opus-5-5"]
		self.assertEqual(e["hard"], 250000)
		slow = [session_row("claude-opus-5-5", 40000, 40000 + 10 * 99, 100) for _ in range(3)]	# recommends the floor 200k
		e = rec(slow, prev={"models": {"claude-opus-5-5": {"hard": 190000, "soft": 150000}}})["models"]["claude-opus-5-5"]
		self.assertEqual(e["hard"], 200000)	# 5 % away, but below the floor: not held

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
		self.assertEqual(T.model_tier("gemini-2.5-flash-lite", "gemini", TIERS), "light")
		self.assertEqual(T.model_tier("gemini-2.5-flash", "gemini", TIERS), "mid")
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
			self.assertEqual(P.context_limits("claude", {}, {}, model="m", state=st)["master_context"], 300000)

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
			self.assertEqual(opus[1]["previous"], opus[0]["hard"])
			for k in ("ts", "hard", "recommended", "sessions", "base", "warm", "growth", "restart_usd"):
				self.assertIn(k, opus[1])
			for _ in range(10):
				T.append_history(st, T.load_tuned(st), max_lines=3)
			self.assertLess(len(T.read_history(st, 0)), 10)

	def test_active_summary_and_dashboard_line(self):
		"""active_summary lists the active limits; the dashboard line names them, master model first, and says when tuning is off."""
		R = load("kitcompact_render", os.path.join(KIT, "dashboard_render.py"))
		with tempfile.TemporaryDirectory() as st:
			self.assertEqual(R._context_tuning_html(T.active_summary(st, ON), ""), "")
			T.save_tuned(st, {"computed": "2026-01-02T03:04:05", "models": {"a-model": {"hard": 150000, "soft": 120000},
			             "claude-opus-5-5": {"hard": 200000, "soft": 150000}, "skipped-model": {"skipped": "x"}}}, P.write_atomic)
			s = T.active_summary(st, ON)
			self.assertEqual(sorted(s["models"]), ["a-model", "claude-opus-5-5"])
			line = R._context_tuning_html(s, "claude-opus-5-5")
			self.assertIn("Tuned limits: claude-opus-5-5 200k/150k · a-model 150k/120k", line)
			self.assertIn("recomputed 01-02 03:04", line)
			self.assertIn("last recompute 2026-01-02T03:04:05", line)
			self.assertIn("Tuning off", R._context_tuning_html(T.active_summary(st, {}), ""))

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
		self.assertEqual(T.claude_window(120000, 150000), 150000 + T.CLAUDE_COMPACT_MARGIN)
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
		S = load("kitcompact_stats", os.path.join(KIT, "session-stats.py"))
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
		shutil.copytree(KIT, os.path.join(self.proj, "session-master-kit"),
		                ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "plugins", "briefs", ".state", "session-master-config.json"))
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
		self.assertIn("hard", doc["models"]["claude-opus-5-5"])
		self.assertEqual(doc["ledger_rows"], len(FIXTURE))
		self.assertEqual(jload(os.path.join(self.state, "context-limits.json"))["models"]["claude-opus-5-5"]["hard"],
		                 doc["models"]["claude-opus-5-5"]["hard"])
		with open(os.path.join(self.proj, "CLAUDE.md"), "w") as f:
			f.write("x" * 8000)	# ~2k tokens loaded at session start
		rc, out, err = self.run_k("master.py", "context-tune")
		self.assertIn("claude-opus-5-5", out)
		self.assertIn("autoCompactWindow", out)
		self.assertIn("start-load estimate: ~2k tokens", out)
		for part in ("tuning is off", "inputs: start 54k", "restart $", "result: optimum", "floor 200k", "cost per useful request",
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
		self.assertIn(" held ", out)	# the second recompute recommends the same limit: the active one stays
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
		self.assertGreaterEqual(ms["claude-opus-5-5"]["autoCompactWindow"], 150000 + T.CLAUDE_COMPACT_MARGIN)
		self.assertNotIn("gpt-5", ms)


class HookTuningOffByDefault(Project):
	"""Without `context_tuning.enabled` the hook neither uses a cached result nor recomputes one."""

	def test_cached_result_ignored_and_no_recompute(self):
		"""A cached 140k limit does not trigger at 150k, and a ledger does not make the hook write context-limits.json."""
		T.save_tuned(self.state, {"models": {"claude-opus-5-5": {"hard": 140000, "soft": 100000}}}, P.write_atomic)
		self.assertEqual(self.prompt(self.claude_transcript("d", 150000)), "")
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
		"""150k: nothing; 250k: soft; 310k: banner; a tuned 140k limit makes 150k a hard hit."""
		self.assertEqual(self.prompt(self.claude_transcript("a", 150000)), "")
		self.assertIn("suggest a new session", self.prompt(self.claude_transcript("b", 250000)))
		self.assertIn("TIME FOR NEW SESSION!", self.prompt(self.claude_transcript("c", 310000)))
		T.save_tuned(self.state, {"models": {"claude-opus-5-5": {"hard": 140000, "soft": 100000}}}, P.write_atomic)
		out = self.prompt(self.claude_transcript("d", 150000))
		self.assertIn(">= 140k", out)
		self.assertIn("TIME FOR NEW SESSION!", out)
		self.assertEqual(self.prompt(self.claude_transcript("e", 150000, model="claude-sonnet-5-5")), "")	# other model: not tuned

	def test_hook_retunes_when_stale(self):
		"""No cached result + a ledger -> the prompt hook computes context-limits.json itself."""
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
		self.prompt(self.claude_transcript("a", 50000))
		self.assertIn("claude-opus-5-5", jload(os.path.join(self.state, "context-limits.json"))["models"])
		self.assertEqual(len(T.read_history(self.state, 0)), 3)	# one history line per model
		self.prompt(self.claude_transcript("b", 50000))	# fresh result: no second recompute
		self.assertEqual(len(T.read_history(self.state, 0)), 3)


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
		self.assertIn("at 300k the session compacts", self.prompt(self.claude_transcript("s", 250000)))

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
		other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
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
		self.assertNotIn("SESSION STATE AFTER COMPACTION", self.prompt(self.claude_transcript("after", 60000)))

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
		out = self.hook("master.py", {"session_id": "g1", "transcript_path": big, "hook_event_name": "PreCompress", "trigger": "auto"}, "event-hook")
		self.assertEqual(out.strip(), "")
		self.assertTrue(self.snapshot()["pending"])
		self.assertNotIn("SESSION STATE AFTER COMPACTION", self.prompt(big, sid="g1", event="BeforeAgent"))	# not compacted yet
		small = self.gemini_transcript("g1b", 80000)
		ctx = self.prompt(small, sid="g1", event="BeforeAgent")
		self.assertIn("SESSION STATE AFTER COMPACTION", ctx)
		self.assertIn("m-compact", ctx)
		self.assertIn("job-a", ctx)
		self.assertFalse(self.snapshot()["pending"])
		self.assertNotIn("SESSION STATE AFTER COMPACTION", self.prompt(small, sid="g1", event="BeforeAgent"))
		self.assertNotIn("SESSION STATE AFTER COMPACTION", self.prompt(small, sid="other", event="BeforeAgent"))


if __name__ == "__main__":
	unittest.main()
