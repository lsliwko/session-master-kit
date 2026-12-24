#!/usr/bin/env python3
"""Context limits per provider and role, and compaction safety: the limit formula on a fixture statistics ledger, `master.py context-tune`, the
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
	"""Return one session-stats ledger row with the fields the tuning reads (ended about DAYS_AGO days ago); an agent row in the ledger makes
	its session a master session."""
	row = {"file": "%s-%d-%d.jsonl" % (model, base, peak), "session": "s", "kind": kind, "provider": provider, "model": model, "requests": requests,
	       "base_context": base, "peak_context": peak, "total_in": 0, "output": output, "tools": {}, "biggest": [],
	       "start": iso_utc(days_ago), "duration_s": 3600}
	if start_requests is not None:
		row["start_requests"] = start_requests
	return row


def warmup(base, step, n=20, cache_write=0):
	"""Return start_requests for N first requests: the context starts at BASE and grows by STEP; CACHE_WRITE tokens written each."""
	return [[100, base + i * step - 100 - cache_write, cache_write, 500] for i in range(n)]


FIXTURE = ([session_row("claude-opus-5-5", 50000 + i * 2000, 50000 + i * 2000 + 1500 * 99, 100) for i in range(5)]
           + [session_row("claude-sonnet-5-5", 40000, 140000, 50) for _ in range(2)]	# a second model of the same role
           + [session_row("mystery-model-1", 40000, 140000, 50) for _ in range(4)]	# no price
           + [session_row("claude-opus-5-5", 50000, 400000, 100, kind="agent:x")]	# the parent session is the master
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


def rec(rows, config=None, role="master", provider="claude"):
	"""Return the tuning entry of PROVIDER and ROLE for ROWS with CONFIG; every session of ROWS is a master session."""
	return T.recommend(rows, config or {}, rates, {"agents": {}, "masters": {"s"}}, margin=P.HOST_MARGIN, minimum=P.min_context_limit)["providers"][provider][role]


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
		low, high = rec(cheap), rec(dear)
		self.assertEqual(low["models"][0]["warm"], 50000 + 9 * 1500)	# context after warmup_requests (10) requests
		self.assertGreater(high["models"][0]["restart_usd"], low["models"][0]["restart_usd"])
		self.assertGreater(high["optimum"], low["optimum"])
		more = rec(cheap, {"context_tuning": {"handover_requests": 10, "handover_tokens": 20000}})
		self.assertGreater(more["optimum"], low["optimum"])
		self.assertGreater(more["models"][0]["restart_usd"], low["models"][0]["restart_usd"])
		zero = T.optimal_limit(80000, 1500, 0, 0)
		self.assertEqual(zero, 80000)	# no restart cost: restarting at once would be cheapest
		self.assertGreater(T.optimal_limit(80000, 1500, 2000000, 3), T.optimal_limit(80000, 1500, 1000000, 3))

	def test_estimate_without_start_requests(self):
		"""Rows without recorded first requests use the start context plus overhead_tokens as the warm-up."""
		m = rec(FIXTURE)["models"][0]
		self.assertEqual(m["warm"], m["base"] + T.DEFAULT_TUNE["overhead_tokens"])
		self.assertGreater(m["restart_usd"], 0)

	def test_recommend_from_fixture(self):
		"""All priced models of the role give one limit between floor and ceiling; a model without a price is named; a short session is ignored."""
		e = rec(FIXTURE)
		self.assertEqual([(m["model"], m["sessions"]) for m in e["models"]], [("claude-opus-5-5", 5), ("claude-sonnet-5-5", 2)])
		self.assertEqual((e["models"][0]["base"], e["unpriced"]), (54000, ["mystery-model-1"]))
		self.assertAlmostEqual(e["models"][0]["growth"], 1500.0, delta=1)
		self.assertTrue(e["floor"] <= e["recommended"] <= e["ceiling"] and e["recommended"] % 10000 == 0, e)
		self.assertIn("price for mystery-model-1", rec([r for r in FIXTURE if r["model"].startswith("mystery")])["skipped"])

	def test_ceiling_and_floor(self):
		"""A fast-growing session is capped below the model window; a slow one never goes below twice the start context."""
		fast = [session_row("claude-opus-5-5", 50000, 50000 + 40000 * 49, 50) for _ in range(3)]
		self.assertGreater(rec(fast)["recommended"], 400000)
		e = rec(fast, {"context_tuning": {"model_windows": {"opus": 250000}}})
		self.assertEqual((e["models"][0]["window"], e["ceiling"], e["recommended"]), (250000, 210000, 210000))	# 250k - 34k, whole steps
		slow = [session_row("claude-opus-5-5", 90000, 90000 + 10 * 99, 100) for _ in range(3)]
		e = rec(slow)
		self.assertEqual((e["floor"], e["recommended"]), (180000, 180000))
		self.assertEqual(T.model_window("claude-opus-5-5"), 1000000)
		self.assertIsNone(T.model_window("mystery-model-1"))

	def test_rolling_window(self):
		"""Only sessions that ended within window_days count; window_days 0 uses all; too few recent sessions -> skipped."""
		recent = [session_row("claude-opus-5-5", 50000, 50000 + 1000 * 99, 100, days_ago=1) for _ in range(3)]
		old = [session_row("claude-opus-5-5", 50000, 50000 + 20000 * 99, 100, days_ago=30) for _ in range(5)]
		e = rec(recent + old)
		self.assertEqual(e["sessions"], 3)
		self.assertAlmostEqual(e["models"][0]["growth"], 1000.0, delta=1)
		self.assertEqual(rec(recent + old, {"context_tuning": {"window_days": 0}})["sessions"], 8)
		self.assertEqual(rec(recent[:1] + old)["skipped"], "1 master session(s) in the last 7 days, 3 needed")
		self.assertEqual(rec(recent[:1] + [dict(r, start="") for r in recent])["sessions"], 1)

	def test_compaction_mode(self):
		"""With auto_compact the restart is a compaction: one request at the limit, warm = start + overhead + summary."""
		m = rec(FIXTURE, {"main_context": {"auto_compact": True}})["models"][0]
		self.assertEqual(m["handover_requests"], 1)
		self.assertEqual(m["warm"], m["base"] + T.DEFAULT_TUNE["overhead_tokens"] + T.DEFAULT_TUNE["summary_tokens"])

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
		"""Without `context_tuning.enabled` the hook does not recompute; true / {"enabled": true} turn it on."""
		self.assertFalse(T.tune_config({})["enabled"])
		self.assertFalse(T.tune_config({"main_context": {"hard": 1}})["enabled"])
		self.assertTrue(T.tune_config({"context_tuning": True})["enabled"])
		self.assertTrue(T.tune_config(ON)["enabled"])

	def test_bad_config_values_are_ignored(self):
		"""Wrong types keep the defaults; warmup_requests is clamped to 1..START_REQUESTS."""
		t = T.tune_config({"context_tuning": {"enabled": "yes", "window_days": "7", "min_sessions": "x", "warmup_requests": 99}})
		self.assertFalse(t["enabled"])
		self.assertEqual(t["window_days"], 7)
		self.assertEqual(t["min_sessions"], 3)
		self.assertEqual(t["warmup_requests"], T.START_REQUESTS)

	def test_history_lines_and_trim(self):
		"""run_tune appends one history line per provider and role per saved recompute (none on a dry run); the file is cut to max lines."""
		with tempfile.TemporaryDirectory() as st:
			with open(os.path.join(st, "session-stats.jsonl"), "w") as f:
				f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
			T.run_tune(st, ON, P, save=False)
			self.assertEqual(T.read_history(st), [])
			T.run_tune(st, ON, P)
			T.run_tune(st, ON, P)
			rows = T.read_history(st, 0)
			self.assertEqual([(r["provider"], r["role"]) for r in rows], [("claude", "master"), ("claude", "agent")] * 2)
			self.assertEqual((T.read_history(st, 5, "claude"), T.read_history(st, 5, "gpt")), (rows, []))
			for k in ("ts", "recommended", "floor", "ceiling", "sessions", "restart"):
				self.assertIn(k, rows[0])
			self.assertIn("skipped", rows[1])
			for _ in range(10):
				T.append_history(st, T.load_tuned(st), max_lines=3)
			self.assertLess(len(T.read_history(st, 0)), 10)

	def test_context_limits_precedence(self):
		"""Dashboard rule > config; a recommendation is never the limit in use, also with the tuning on."""
		with tempfile.TemporaryDirectory() as st:
			with open(os.path.join(st, "session-stats.jsonl"), "w") as f:
				f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
			self.assertTrue(T.run_tune(st, ON, P)["providers"]["claude"]["master"]["recommended"])
			self.assertEqual(P.context_limits("claude", ON, {}, state=st)["master_context"], 150000)
			cfg = dict(ON, main_context={"hard": 300000})
			self.assertEqual(P.context_limits("claude", cfg, {}, state=st)["master_context"], 300000)
			rule = {"provider_rules": {"claude": {"master_context": 90000}}}
			for model in ("claude-opus-5-5", "claude-sonnet-5-5", None):
				self.assertEqual(P.context_limits("claude", cfg, rule, model=model, state=st)["master_context"], 90000)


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
			self.assertEqual(S.analyse(p, "agent")["start_requests"], row["start_requests"])	# a successor's warm-up is measured too
		self.assertEqual(row["requests"], 25)
		self.assertEqual(len(row["start_requests"]), S.START_REQUESTS)
		self.assertEqual(S.START_REQUESTS, T.START_REQUESTS)
		self.assertEqual(row["start_requests"][0], [10, 50000, 900, 40])
		self.assertEqual(row["start_requests"][19], [10, 69000, 900, 59])
		m = rec([dict(row, session="s", start=iso_utc(1), peak_context=200000) for i in range(3)])["models"][0]
		self.assertEqual(m["warm"], 10 + 59000 + 900)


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
		master = doc["providers"]["claude"]["master"]
		self.assertGreater(master["recommended"], 0)
		self.assertEqual(doc["ledger_rows"], len(FIXTURE))
		self.assertEqual(jload(os.path.join(self.state, "context-limits.json"))["providers"], doc["providers"])
		rc, out, err = self.run_k("master.py", "context-tune")
		for part in ("limit 150,000 (default)", "recommended " + format(master["recommended"], ","), "claude-opus-5-5 85 %", "autoCompactWindow",
		             "no recommendation: 1 sub-agent session(s) in the last 7 days, 3 needed", "apply: master.py context-tune --apply claude:master"):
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
		self.assertEqual(len(text(hist).splitlines()), 2 * 2)	# two saved recomputes x two roles
		rc, out, err = self.run_k("master.py", "context-tune", "--history", "3")
		self.assertEqual(rc, 0, err)
		self.assertIn("newest 3 line(s)", out)
		self.assertIn("trend claude master", out)
		self.assertIn("skipped: 1 sub-agent session(s)", out)
		rc, out, err = self.run_k("master.py", "context-tune", "--history", "--provider", "claude", "--json")
		self.assertEqual(rc, 0, err)
		rows = [json.loads(l) for l in out.splitlines()]
		self.assertEqual([r["role"] for r in rows], ["master", "agent"] * 2)

	def test_apply_claude_writes_one_window(self):
		"""--apply-claude --settings FILE writes one top-level autoCompactWindow for all models; --dry-run writes nothing."""
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
		target = os.path.join(self.tmp, "s.json")
		rc, out, err = self.run_k("master.py", "context-tune", "--dry-run", "--apply-claude", "--settings", target)
		self.assertEqual(rc, 0, err)
		self.assertFalse(os.path.exists(target))
		self.assertFalse(os.path.exists(os.path.join(self.state, "context-limits.json")))
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-claude", "--settings", target)
		self.assertEqual(rc, 0, err)
		self.assertEqual(jload(target)["autoCompactWindow"], 150000 + 34000)	# the master limit + the host margin
		self.assertNotIn("modelSettings", jload(target))	# no window per model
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
		self.assertEqual(jload(local), {"autoCompactWindow": 184000, "outputStyle": "Concise"})	# "windows": the one window of all models
		for bad in (["--apply-claude", "--only", "nothing"], ["--apply-claude", "--only", ","], ["--only", "builtin-mcp"],
		            ["--apply-gemini", "--only", "builtin-mcp"]):
			rc, out, err = self.run_k("master.py", "context-tune", *bad)
			self.assertEqual(rc, 2, bad)
			self.assertIn("--only needs --apply-claude", err)
		self.assertEqual(jload(local), {"autoCompactWindow": 184000, "outputStyle": "Concise"})


class HookTuningOffByDefault(Project):
	"""Without `context_tuning.enabled` the hook does not recompute."""

	def test_no_recompute(self):
		"""A ledger does not make the hook write context-limits.json."""
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
		self.prompt(self.claude_transcript("a", 50000))
		self.assertFalse(os.path.exists(T.tuned_path(self.state)))
		self.assertFalse(os.path.exists(os.path.join(self.state, T.HISTORY_FILE)))


class HookDefault(Project):
	"""Tuning on, without auto_compact: the hard limit keeps the hand-over banner; the tuning only recommends."""

	CONFIG = {"context_tuning": {"enabled": True}}

	def test_below_and_at_the_limits(self):
		"""Default 150k: nothing at 100k and 149k; 160k banner; a file with per-model limits of an older kit changes nothing."""
		self.assertEqual(self.prompt(self.claude_transcript("a", 100000)), "")
		self.assertEqual(self.prompt(self.claude_transcript("b", 149000)), "")
		self.assertIn("TIME FOR NEW SESSION!", self.prompt(self.claude_transcript("c", 160000)))
		T.save_tuned(self.state, {"models": {"claude-opus-5-5": {"hard": 100000, "soft": 80000}}}, P.write_atomic)
		self.assertEqual(self.prompt(self.claude_transcript("d", 105000)), "")

	def test_hook_retunes_when_stale(self):
		"""No cached result + a ledger -> the prompt hook computes context-limits.json itself."""
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))
		self.prompt(self.claude_transcript("a", 50000))
		self.assertGreater(T.load_tuned(self.state)["providers"]["claude"]["master"]["recommended"], 0)
		self.assertEqual(len(T.read_history(self.state, 0)), 2)	# one history line per role
		self.prompt(self.claude_transcript("b", 50000))	# fresh result: no second recompute
		self.assertEqual(len(T.read_history(self.state, 0)), 2)

	def test_gemini_hooks_retune_when_stale(self):
		"""Both Gemini hosts recompute the recommendation from the ledger and leave the configured Gemini CLI settings file alone."""
		cfg = {"context_tuning": {"enabled": True}, "main_context": {"auto_compact": {"gemini_settings": ".gemini/settings.json"}}}
		P.write_atomic(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), json.dumps(cfg))
		row = session_row("gemini-2.5-pro", 40000, 140000, 50, provider="gemini")
		P.write_atomic(os.path.join(self.state, "session-stats.jsonl"), json.dumps(row) + "\n")
		self.antigravity_transcript("tune", 40000)
		self.antigravity_prompt("tune")
		self.assertIn("gemini", T.load_tuned(self.state)["providers"])
		settings = os.path.join(self.proj, ".gemini", "settings.json")
		self.assertFalse(os.path.exists(settings))	# recommend only
		os.remove(T.tuned_path(self.state))
		self.prompt(self.gemini_transcript("tune", 40000), event="BeforeAgent")
		self.assertIn("gemini", T.load_tuned(self.state)["providers"])
		self.assertFalse(os.path.exists(settings))


class HookCompact(Project):
	"""With auto_compact on, the hard limit asks for the provider's compaction command (Claude, Codex, Gemini CLI)."""

	CONFIG = {"main_context": {"auto_compact": {"enabled": True}}}

	def test_compact_message_per_provider(self):
		"""At the hard limit: Claude and Codex -> /compact, Gemini CLI -> /compress; below it -> nothing."""
		out = self.prompt(self.claude_transcript("c", 310000))
		self.assertIn("COMPACT NOW", out)
		self.assertIn("type `/compact`", out)
		self.assertIn("Rewrite the handover first", out)
		self.assertNotIn("TIME FOR NEW SESSION", out)
		self.assertIn("type `/compact`", self.prompt(self.codex_transcript("x", 310000)))
		self.assertIn("type `/compress`", self.prompt(self.gemini_transcript("g", 310000), event="BeforeAgent"))
		self.assertEqual(self.prompt(self.codex_transcript("y", 100000)), "")
		self.assertEqual(self.prompt(self.claude_transcript("s", 149000)), "")
		for path in (self.claude_transcript("u", 150000), self.codex_transcript("v", 150000)):	# one default for every provider
			self.assertIn("CONTEXT 150k >= 150k", self.prompt(path))

	def test_antigravity_limits_and_transcript_fallback(self):
		"""Resolve the conversation's brain transcript by payload or environment and request /compact at the hard limit."""
		self.antigravity_transcript("default-brain", 100000)
		self.assertEqual(self.antigravity_prompt("default-brain"), "")
		self.antigravity_transcript("default-brain", 149000)
		self.assertNotIn("COMPACT NOW", self.antigravity_prompt("default-brain"))
		brain = os.path.join(self.tmp, "custom-brain")
		p = self.antigravity_transcript("env-id", 300000, brain=brain)
		env = dict(self.env, ANTIGRAVITY_BRAIN_DIR=brain, ANTIGRAVITY_CONVERSATION_ID="env-id")
		out = self.antigravity_prompt(env=env)
		self.assertIn("CONTEXT 300k >= 150k", out)
		self.assertIn("COMPACT NOW", out)
		self.assertIn("TIME TO COMPACT: type /compact", out)
		self.assertNotIn("/compress", out)
		self.assertEqual(self.antigravity_prompt("missing", env=env), "")
		self.assertIn("TIME TO COMPACT: type /compact", self.antigravity_prompt("missing", env=env, transcriptPath=p))
		self.assertIn("TIME TO COMPACT: type /compact", self.prompt(p))	# transcript format when no Gemini hook protocol identifies the host
		self.assertEqual(T.compact_command("gemini", "antigravity"), "/compact")
		self.assertEqual(T.compact_command("gemini", "gemini-cli"), "/compress")

	def test_antigravity_provider_limit_and_guard(self):
		"""The resolved transcript selects the provider's master limit and lets the handover guard see the crossing."""
		P.write_atomic(os.path.join(self.state, "general-settings.json"), json.dumps({"provider_rules": {"gemini": {"master_context": 110000}}}))
		handover = os.path.join(self.proj, "docs", "handover.md")
		P.write_atomic(handover, "# Handover\n")
		os.utime(handover, (1, 1))
		self.antigravity_transcript("guard", 100000)
		self.assertNotIn("CRITICAL: write handover", self.antigravity_prompt("guard"))
		self.antigravity_transcript("guard", 120000)
		out = self.antigravity_prompt("guard")
		self.assertIn("CONTEXT 120k >= 110k", out)
		self.assertIn("CRITICAL: write handover", out)
		os.utime(handover, None)
		out = self.antigravity_prompt("guard")
		self.assertNotIn("CRITICAL: write handover", out)
		self.assertIn("TIME TO COMPACT: type /compact", out)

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
	"""The tuning only recommends; apply_role_limits writes the limit of one role into the provider rules, and every recompute leaves it."""

	def setUp(self):
		"""Create a state folder with a fixture ledger (five master sessions, three sub-agents) and run the first recompute."""
		self.st = tempfile.mkdtemp(prefix="kitapply-")
		self.addCleanup(shutil.rmtree, self.st, True)
		with open(os.path.join(self.st, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE + [session_row("claude-sonnet-5-5", 40000, 190000, 100, kind="agent") for _ in range(3)]))
		self.doc = T.run_tune(self.st, ON, P)["providers"]["claude"]

	def limits(self):
		"""Return the (master, sub-agent) limits in use of the provider claude."""
		settings = P.saved_settings(self.st, ON)
		return tuple(P.role_limit("claude", role, ON, settings)["tokens"] for role in ("master", "agent"))

	def test_apply_then_recompute_keeps_the_limit(self):
		"""The first recompute activates nothing; each applied role keeps its limit in later recomputes, None goes back to the default."""
		self.assertEqual(self.limits(), (150000, 150000))
		T.apply_role_limits(self.st, self.st, ON, "claude", {"master": 123000}, P)
		self.assertEqual(self.limits(), (123000, 150000))
		T.apply_role_limits(self.st, self.st, ON, "claude", {"agent": self.doc["agent"]["recommended"]}, P)
		T.run_tune(self.st, ON, P)
		self.assertEqual(self.limits(), (123000, self.doc["agent"]["recommended"]))
		T.apply_role_limits(self.st, self.st, ON, "claude", {"master": None}, P)
		self.assertEqual(self.limits(), (150000, self.doc["agent"]["recommended"]))


class ApplyCommandAndHook(Project):
	"""`context-tune --apply PROVIDER:ROLE`, the host settings, and the hook that recomputes a stale cache."""

	CONFIG = {"context_tuning": {"enabled": True}}

	def ledger(self):
		"""Write the fixture ledger into the isolated state dir."""
		with open(os.path.join(self.state, "session-stats.jsonl"), "w") as f:
			f.write("".join(json.dumps(r) + "\n" for r in FIXTURE))

	def rule(self):
		"""Return the stored provider rule of claude ({} without one)."""
		path = os.path.join(self.state, "general-settings.json")
		return jload(path)["provider_rules"]["claude"] if os.path.exists(path) else {}

	def test_apply_command(self):
		"""--apply PROVIDER:ROLE makes the recommendation the limit in use; --dry-run, a role without one and unknown targets change nothing."""
		self.ledger()
		rc, out, err = self.run_k("master.py", "context-tune", "--dry-run", "--apply", "claude:master")
		self.assertEqual(rc, 0, err)
		self.assertIn("dry run, nothing written", out)
		for target, line in (("claude:agent", "1 sub-agent session(s)"), ("claude-opus-5-5", "use PROVIDER:master"), ("claude:research", "use PROVIDER:master")):
			rc, out, err = self.run_k("master.py", "context-tune", "--dry-run", "--apply", target)
			self.assertEqual(rc, 2, target)
			self.assertIn("no recommendation for %s: %s" % (target, line), err)
		self.assertEqual((os.path.exists(T.tuned_path(self.state)), self.rule()), (False, {}))
		rc, out, err = self.run_k("master.py", "context-tune", "--apply", "claude:master")
		self.assertEqual(rc, 0, err)
		self.assertEqual(self.rule(), {"master_context": T.load_tuned(self.state)["providers"]["claude"]["master"]["recommended"]})
		self.assertNotIn("--apply claude:master", self.run_k("master.py", "context-tune")[1])	# matches now: no hint
		self.assertEqual(self.run_k("master.py", "context-tune", "--apply")[0], 2)

	def test_apply_moves_only_an_existing_window(self):
		"""--apply claude:master moves the top-level window it finds; a missing, a per-model or a damaged settings file stays as it is."""
		self.ledger()
		path = os.path.join(self.proj, ".claude", "settings.local.json")
		self.assertEqual(self.run_k("master.py", "context-tune", "--apply", "claude:master")[0], 0)
		self.assertFalse(os.path.exists(path))
		os.makedirs(os.path.dirname(path))
		for doc in ({"modelSettings": {"claude-opus-5-5": {"autoCompactWindow": 300000}}}, [1], {"autoCompactWindow": 300000, "other": 1}):
			P.write_atomic(path, json.dumps(doc))
			rc, out, err = self.run_k("master.py", "context-tune", "--apply", "claude:master")
			self.assertEqual(rc, 0, err)
			if "other" in doc:
				doc["autoCompactWindow"] = self.rule()["master_context"] + P.HOST_MARGIN
				self.assertIn("apply: host window 300,000 -> %s in " % format(doc["autoCompactWindow"], ","), out)
			self.assertEqual(jload(path), doc)

	def test_apply_names_a_read_only_window(self):
		"""--apply claude:master with a read-only settings file saves the limit and names the window it could not write."""
		self.ledger()
		path = os.path.join(self.proj, ".claude", "settings.local.json")
		os.makedirs(os.path.dirname(path))
		P.write_atomic(path, json.dumps({"autoCompactWindow": 300000}))
		os.chmod(path, 0o444)
		self.addCleanup(os.chmod, path, 0o644)
		rc, out, err = self.run_k("master.py", "context-tune", "--apply", "claude:master")
		self.assertEqual(rc, 0, err)
		self.assertIn('is read-only; not written): change the line there to "autoCompactWindow": %d' % (self.rule()["master_context"] + P.HOST_MARGIN), out)
		self.assertIn("apply: host window NOT written (", out)
		self.assertNotIn("apply: host window 300,000 ->", out)
		self.assertEqual(jload(path), {"autoCompactWindow": 300000})

	def test_stale_cache_recompute_keeps_the_limit(self):
		"""A stale cache is recomputed by the prompt hook; the applied limit stays."""
		self.ledger()
		self.assertEqual(self.run_k("master.py", "context-tune", "--apply", "claude:master")[0], 0)
		before = self.rule()
		self.ledger()
		old = time.time() - 3 * 86400
		os.utime(T.tuned_path(self.state), (old, old))	# stale: older than max_age_hours and older than the ledger
		self.prompt(self.claude_transcript("a", 90000))
		self.assertEqual(self.rule(), before)
		self.assertEqual(len(T.read_history(self.state, 0)), 4)	# the hook did recompute


load_tests = tkit.load_shard


if __name__ == "__main__":
	unittest.main()
