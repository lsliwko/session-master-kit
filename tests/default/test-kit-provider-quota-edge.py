#!/usr/bin/env python3
"""provider_quota.py edge paths (in-process, temp folders): transcript rate-limit scan (claude, gemini), quota ranking tiers,
check_delegation (exhausted / low / ok / unknown), probe_all_providers and the command line (status, check, set, clear, usage).
Usage: python3 -I test-kit-provider-quota-edge.py [KIT_ROOT]"""
import atexit
import contextlib, importlib.util, io, json, os, shutil, sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitquotaedge-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
STATE = os.path.join(TMP, "state")
os.environ["SESSION_MASTER_DIR"] = STATE
os.makedirs(os.path.join(TMP, "nobin"))
os.environ["PATH"] = os.path.join(TMP, "nobin")	# no provider CLI (codex, agy) is found, so nothing live is probed
os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(TMP, "claude")
os.environ["GEMINI_HOME"] = os.path.join(TMP, "gemini")
Q = tkit.load_path("kit_provider_quota_edge", tkit.kit_path("provider_quota", root=ROOT), register=True)


def tearDownModule():
	"""Remove the temp folder."""
	shutil.rmtree(TMP, ignore_errors=True)


def write_lines(path, rows, age=0):
	"""Write ROWS as JSON lines (strings pass through) into PATH; its mtime is AGE seconds old."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w") as f:
		for r in rows:
			f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")
	t = time.time() - age
	os.utime(path, (t, t))


def cli(*args):
	"""Run main(ARGS) in-process; return (exit code, stdout, stderr)."""
	out, err = io.StringIO(), io.StringIO()
	with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
		rc = Q.main(list(args))
	return rc, out.getvalue(), err.getvalue()


class TranscriptScan(unittest.TestCase):
	"""_probe_recent_rate_limit_errors on fake transcript tails."""

	def setUp(self):
		"""Empty transcript folders."""
		shutil.rmtree(os.environ["CLAUDE_CONFIG_DIR"], ignore_errors=True)
		shutil.rmtree(os.environ["GEMINI_HOME"], ignore_errors=True)
		self.cp = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", "p", "s.jsonl")

	def test_no_files_and_other_provider(self):
		"""No candidate files, or a provider without transcripts, gives None."""
		self.assertIsNone(Q._probe_recent_rate_limit_errors("claude"))
		self.assertIsNone(Q._probe_recent_rate_limit_errors("gpt"))

	def test_claude_error_variants(self):
		"""Each error shape that matches a pattern is reported; old files and non-matching texts are not."""
		shapes = [
			{"isApiErrorMessage": True, "message": {"content": "You hit your weekly limit"}},
			{"isApiErrorMessage": True, "message": "usage limit reached"},
			{"type": "error", "error": {"message": "RESOURCE_EXHAUSTED"}},
			{"type": "rate_limit", "message": "quota exceeded"},
			{"error": {"code": 429, "message": "rate_limit_error"}},
		]
		for d in shapes:
			write_lines(self.cp, ["not json", "[1]", {"type": "user"}, d])
			r = Q._probe_recent_rate_limit_errors("claude")
			self.assertEqual(r["remaining_pct"], 0.0, d)
			self.assertEqual(r["source"], "claude-transcript-error")
		write_lines(self.cp, [{"type": "error", "error": "some other problem"}])
		self.assertIsNone(Q._probe_recent_rate_limit_errors("claude"))
		write_lines(self.cp, [{"type": "error", "error": "RESOURCE_EXHAUSTED"}], age=7200)
		self.assertIsNone(Q._probe_recent_rate_limit_errors("claude"))

	def test_recovered_after_error(self):
		"""A successful assistant answer after the error means the quota recovered (both transcript shapes)."""
		err = {"isApiErrorMessage": True, "message": "usage limit reached"}
		write_lines(self.cp, [err, {"type": "assistant", "message": {"usage": {"output_tokens": 1}}}])
		self.assertIsNone(Q._probe_recent_rate_limit_errors("claude"))
		write_lines(self.cp, [err, {"role": "assistant", "usage": {"x": 1}}])
		self.assertIsNone(Q._probe_recent_rate_limit_errors("claude"))

	def test_big_file_tail_and_gemini(self):
		"""Only the tail of a large file is read; Gemini transcripts are found under the antigravity brain folder."""
		pad = ["x" * 200] * 400
		write_lines(self.cp, pad + [{"type": "error", "error": "quota exceeded"}])
		self.assertIsNotNone(Q._probe_recent_rate_limit_errors("claude"))
		gp = os.path.join(os.environ["GEMINI_HOME"], "antigravity", "brain", "b1", ".system_generated", "logs", "transcript.jsonl")
		write_lines(gp, [{"type": "api_error", "error": "usage limit reached"}])
		self.assertEqual(Q._probe_recent_rate_limit_errors("gemini")["source"], "gemini-transcript-error")


class Ranking(unittest.TestCase):
	"""Rank keys and sorted order."""

	def test_tiers(self):
		"""ok < unknown cloud < low < exhausted; local providers count as healthy; bad percentages are ignored."""
		k = Q.provider_quota_rank_key
		self.assertEqual(k("a", {"status": "ok", "remaining_pct": 80})[0], 0)
		self.assertEqual(k("a", {"status": "ok"})[1], -50.0)
		self.assertEqual(k("a", {"status": "low", "remaining_pct": "x"}), (2, 0.0, 0))
		self.assertEqual(k("a", {"status": "exhausted", "remaining_pct": 150})[:2], (3, -100.0))
		self.assertEqual(k("a", None), (1, 0.0, 0))
		self.assertEqual(k("ollama", None, local_providers=("ollama",)), (0, -100.0, 1))
		self.assertEqual(k("ollama", {"remaining_pct": 40}, local_providers=("ollama",)), (0, -40.0, 0))
		order = Q.rank_providers_by_quota(["x", "y", "z", "w"], {"x": {"status": "exhausted", "remaining_pct": 1}, "y": {"status": "low", "remaining_pct": 10},
		                                  "z": {"status": "ok", "remaining_pct": 90}}, local_providers=())
		self.assertEqual(order, ["z", "w", "y", "x"])
		self.assertEqual(Q.rank_providers_by_quota(["a"], None), ["a"])


class Delegation(unittest.TestCase):
	"""check_delegation and the command line with manual overrides."""

	def setUp(self):
		"""Fresh state folder."""
		shutil.rmtree(STATE, ignore_errors=True)
		os.makedirs(STATE)
		self.prov = Q.P.PROVIDERS[0]
		self.other = Q.P.PROVIDERS[1]

	def test_check_delegation_states(self):
		"""Unknown provider, exhausted (allowed False), low (warning) and ok answers with alternatives."""
		r = Q.check_delegation("nosuch", state_dir=STATE, config={})
		self.assertEqual((r["allowed"], r["status"]), (False, "unknown"))
		ok, _ = Q.save_quota_override(STATE, self.prov, remaining_pct=1, window="weekly")
		self.assertTrue(ok)
		Q.save_quota_override(STATE, self.other, remaining_pct=90, window="weekly")
		r = Q.check_delegation(self.prov, state_dir=STATE, config={}, enabled_providers=[self.prov, self.other])
		self.assertEqual((r["allowed"], r["status"]), (False, "exhausted"))
		self.assertEqual(r["alternatives"], [self.other])
		Q.save_quota_override(STATE, self.prov, remaining_pct=10, window="weekly")
		r = Q.check_delegation(self.prov, state_dir=STATE, config={}, enabled_providers=[self.prov, self.other])
		self.assertEqual((r["allowed"], r["warning"], r["status"]), (True, True, "low"))
		Q.save_quota_override(STATE, self.prov, remaining_pct=70, window="weekly")
		Q.save_quota_override(STATE, self.other, remaining_pct=2, window="weekly")
		r = Q.check_delegation(self.prov, state_dir=STATE, config={}, enabled_providers=[self.prov, self.other])
		self.assertEqual((r["allowed"], r["warning"], r["status"]), (True, False, "ok"))
		self.assertEqual(r["alternatives"], [])
		r = Q.check_delegation(self.prov, state_dir=STATE, config={})	# without an enabled list: only installed providers
		self.assertTrue(r["allowed"])

	def test_probe_all_subset(self):
		"""probe_all_providers limits itself to the requested providers."""
		r = Q.probe_all_providers(state_dir=STATE, config={}, providers=[self.prov, "nosuch"])
		self.assertEqual(list(r), [self.prov])

	def test_cli(self):
		"""status (plain and JSON), set / check exit codes, clear, errors and usage."""
		self.assertEqual(cli()[0], 0)
		self.assertIn("usage:", cli("--help")[1])
		real = Q.probe_all_providers	# no live provider probes (Codex app-server, agy) from a unit test
		Q.probe_all_providers = lambda **kw: real(providers=[self.prov, self.other], **kw)
		try:
			rc, o, _ = cli("status")
			self.assertEqual(rc, 0)
			self.assertIn(self.prov, o)
			rc, o, _ = cli("status", "--json", "--refresh")
			self.assertIn(self.prov, json.loads(o))
		finally:
			Q.probe_all_providers = real
		rc, o, _ = cli("set", self.prov, "--remaining-pct", "3", "--window", "daily", "--resets-at", "2099-01-01T00:00:00Z", "--note", "n", "--bogus")
		self.assertEqual(rc, 0)
		self.assertIn("recorded 3% daily", o)
		self.assertEqual(cli("check", self.prov)[0], 2)
		rc, o, _ = cli("check", self.prov, "--json")
		self.assertEqual(rc, 2)
		self.assertFalse(json.loads(o)["allowed"])
		cli("set", self.prov, "--remaining-pct", "15")
		self.assertEqual(cli("check", self.prov)[0], 1)
		cli("set", self.prov, "--remaining-pct", "80")
		rc, o, _ = cli("check", self.prov)
		self.assertEqual(rc, 0)
		self.assertIn("allowed=True", o)
		rc, o, e = cli("set", self.prov, "--remaining-pct", "abc")
		self.assertEqual(rc, 1)
		self.assertIn("error:", e)
		rc, o, _ = cli("clear", self.prov)
		self.assertEqual(rc, 0)
		rc, o, e = cli("frobnicate")
		self.assertEqual(rc, 1)
		self.assertIn("unknown subcommand", e)
		with open(os.path.join(STATE, "general-settings.json"), "w") as f:
			json.dump({"enabled_providers": [self.prov]}, f)
		self.assertEqual(cli("check", self.prov)[0], 0)


class LocalUsage(unittest.TestCase):
	"""Thresholds, local stats aggregation, budgets and window names."""

	def test_thresholds(self):
		"""Config then dashboard settings override the defaults; bad values are ignored; warn never below block."""
		d = Q.resolve_thresholds()
		self.assertEqual((d["warn_below_pct"], d["block_below_pct"]), (20.0, 5.0))
		t = Q.resolve_thresholds({"provider_quotas": {"warn_below_pct": "30", "block_below_pct": 150, "skip_exhausted": 0}},
		                         {"quota_thresholds": {"warn_below_pct": "x", "block_below_pct": "y"}})
		self.assertEqual((t["warn_below_pct"], t["block_below_pct"], t["skip_exhausted"]), (100.0, 100.0, False))
		t = Q.resolve_thresholds({"provider_quotas": {"warn_below_pct": 1, "block_below_pct": 4}})
		self.assertEqual((t["warn_below_pct"], t["block_below_pct"]), (4.0, 4.0))
		self.assertEqual(Q._classify(None, d), "unknown")
		self.assertEqual([Q._classify(x, d) for x in (1, 10, 50)], ["exhausted", "low", "ok"])

	def test_window_names(self):
		"""Window length in minutes -> name."""
		f = Q._format_window_minutes
		self.assertEqual([f(x) for x in (0, 43200, 10080, 1440, 300, 90)], ["window", "monthly", "weekly", "daily", "5h", "90m"])

	def test_collect_local_stats(self):
		"""Rows are bucketed into 24h / 7d per provider; rollups, bad rows, old rows, unknown providers and bad numbers are skipped."""
		d = os.path.join(TMP, "stats")
		os.makedirs(d, exist_ok=True)
		now = 1_800_000_000.0
		iso = lambda dt: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - dt))
		prov = Q.P.PROVIDERS[0]
		rows = [
			"", "garbage", "[1]",
			{"kind": "archive_rollup", "provider": prov, "fresh": 999},
			{"provider": prov, "file": "a", "kind": "session", "ts": iso(3600), "fresh": 100, "est_usd": 1.5, "start": iso(3600)[:16]},
			{"provider": prov, "file": "a", "kind": "session", "ts": iso(1800), "fresh": 250, "est_usd": "bad", "start": iso(1800)[:16]},
			{"provider": prov, "file": "b", "ts": iso(3 * 86400), "input": 10, "cache_creation": 5, "out": 7, "start": iso(3 * 86400)[:16]},
			{"provider": prov, "file": "c", "ts": iso(20 * 86400), "fresh": 1, "start": iso(20 * 86400)[:16]},
			{"provider": prov, "file": "d", "ts": iso(60), "fresh": "x"},
			{"provider": "", "file": "e", "ts": iso(60), "model": "no-such-model", "fresh": 5},
			{"provider": prov, "file": "f", "start": iso(7200), "duration_s": 600, "fresh": 40},
			{"provider": prov, "file": "g", "fresh": 8},
		]
		with open(os.path.join(d, "session-stats.jsonl"), "w") as f:
			for r in rows:
				f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")
		per = Q._collect_local_stats_usage(d, config={"pricing": {}}, now=now)
		self.assertEqual(per[prov]["tokens_24h"], 250 + 40 + 8)
		self.assertEqual(per[prov]["tokens_7d"], 250 + 40 + 8 + 22)
		self.assertEqual(per[prov]["sessions_7d"], 4)
		self.assertEqual(Q._collect_local_stats_usage(None)[prov]["tokens_7d"], 0)
		self.assertEqual(Q._collect_local_stats_usage(os.path.join(TMP, "none"))[prov]["tokens_7d"], 0)

	def test_budget_fallback(self):
		"""The tightest of the configured budgets wins; no budget gives None."""
		st = {"tokens_7d": 500, "tokens_24h": 90, "usd_7d": 1.0, "usd_24h": 0.5}
		self.assertIsNone(Q._probe_budget_fallback("claude", st, {}))
		self.assertIsNone(Q._probe_budget_fallback("claude", st, {"provider_quotas": {"budgets": {"claude": {"weekly_token_budget": 0}}}}))
		cfg = {"provider_quotas": {"budgets": {"claude": {"weekly_token_budget": 1000, "daily_token_budget": 100, "weekly_usd_budget": 10, "daily_usd_budget": 1}}}}
		r = Q._probe_budget_fallback("claude", st, cfg)
		self.assertEqual((r["remaining_pct"], r["window"], r["source"]), (10.0, "daily", "local-budget"))
		self.assertIn("24h tokens: 90/100", r["detail"])
		cfg = {"provider_quotas": {"budgets": {"claude": {"daily_usd_budget": 1}}}}
		self.assertIn("24h USD: 0.50/1.00", Q._probe_budget_fallback("claude", st, cfg)["detail"])


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])
