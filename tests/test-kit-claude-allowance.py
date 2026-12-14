#!/usr/bin/env python3
"""Claude plan allowance probe (`swttch-ext api oauth usage`): parser, cache, missing binary, bad output, probe_provider_quota wiring.
Usage: python3 -I test-kit-claude-allowance.py [KIT_ROOT]"""
import importlib.util, json, os, shutil, stat, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="kitclaudeallow-")
os.environ["SESSION_MASTER_DIR"] = os.path.join(TMP, "state")
spec = importlib.util.spec_from_file_location("kit_provider_quota_ca", str(ROOT / "session-master-kit" / "provider_quota.py"))
Q = importlib.util.module_from_spec(spec)
sys.modules["kit_provider_quota_ca"] = Q
spec.loader.exec_module(Q)
NOW = time.time()
DOC = {"ok": True, "data": {
	"five_hour": {"utilization": 40, "utilization_precise": 40.4, "resets_at": "2099-01-01T05:00:00+00:00"},
	"seven_day": {"utilization": 13, "utilization_precise": 12.7, "resets_at": "2099-01-07T00:00:00+00:00"},
	"seven_day_opus": None}}
WEEKLY_ONLY = {"ok": True, "data": {"five_hour": None, "seven_day": {"utilization": 13, "resets_at": "2099-01-07T00:00:00+00:00"}}}


def tearDownModule():
	"""Remove the temp folder."""
	shutil.rmtree(TMP, ignore_errors=True)


def fake_bin(body, counter, code=0):
	"""Write an executable fake `swttch-ext` counting runs in COUNTER, printing BODY, exiting CODE; return its path."""
	p = os.path.join(TMP, "swttch-ext-%d" % int(time.time() * 1e6))
	with open(p, "w") as f:
		f.write("#!/bin/sh\necho x >> '%s'\ncat <<'EOF_X'\n%s\nEOF_X\nexit %d\n" % (counter, body, code))
	os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
	return p


def runs(counter):
	"""How many times the fake binary ran."""
	if not os.path.exists(counter):
		return 0
	with open(counter) as f:
		return len(f.read().split())


class ClaudeAllowance(unittest.TestCase):
	"""Claude plan allowance: parser, cache, missing binary, bad output and quota wiring."""
	def setUp(self):
		"""Fresh state folder and counter per test."""
		self.state = tempfile.mkdtemp(dir=TMP)
		self.counter = os.path.join(self.state, "runs")
		os.environ.pop("SWTTCH_EXT_BIN", None)

	def test_parse_windows(self):
		"""Both windows parsed: used %, remaining %, reset; the lowest remaining one is the headline."""
		p = Q._parse_claude_usage_json(json.dumps(DOC))
		self.assertEqual(p["source"], "claude-usage")
		self.assertEqual(p["window"], "5h")
		self.assertAlmostEqual(p["remaining_pct"], 59.6)
		self.assertEqual([w["window"] for w in p["windows"]], ["5h", "weekly"])
		self.assertAlmostEqual(p["windows"][1]["used_pct"], 12.7)
		self.assertTrue(p["windows"][1]["resets_at"].startswith("2099-01-0"))

	def test_parse_weekly_only(self):
		"""A null five_hour is skipped; weekly alone gives the headline."""
		p = Q._parse_claude_usage_json(json.dumps(WEEKLY_ONLY))
		self.assertEqual(p["window"], "weekly")
		self.assertEqual(p["remaining_pct"], 87.0)

	def test_parse_garbage(self):
		"""Bad, empty and error output give None."""
		for raw in ("", "nope", "{}", json.dumps({"ok": False, "error": {}}), json.dumps({"ok": True, "data": {"five_hour": None}})):
			self.assertIsNone(Q._parse_claude_usage_json(raw))

	def test_no_binary_clean_gap(self):
		"""No swttch-ext: probe returns None and probe_provider_quota does not crash."""
		os.environ["SWTTCH_EXT_BIN"] = "off"
		self.assertIsNone(Q._probe_claude_usage(state_dir=self.state, now=NOW))
		r = Q.probe_provider_quota("claude", state_dir=self.state, config={}, now=NOW)
		self.assertNotEqual(r["source"], "claude-usage")

	def test_cache_and_refresh(self):
		"""A second call inside the TTL does not rerun the binary; force_refresh does."""
		os.environ["SWTTCH_EXT_BIN"] = fake_bin(json.dumps(DOC), self.counter)
		a = Q._probe_claude_usage(state_dir=self.state, now=NOW)
		b = Q._probe_claude_usage(state_dir=self.state, now=NOW + 5)
		self.assertEqual(a, b)
		self.assertEqual(runs(self.counter), 1)
		Q._probe_claude_usage(state_dir=self.state, now=NOW + 6, force_refresh=True)
		self.assertEqual(runs(self.counter), 2)

	def test_failing_binary(self):
		"""A failing binary gives None and an error cache entry (no rerun inside the error TTL)."""
		os.environ["SWTTCH_EXT_BIN"] = fake_bin("boom", self.counter, code=1)
		self.assertIsNone(Q._probe_claude_usage(state_dir=self.state, now=NOW))
		self.assertIsNone(Q._probe_claude_usage(state_dir=self.state, now=NOW + 1))
		self.assertEqual(runs(self.counter), 1)

	def test_probe_provider_quota_uses_usage(self):
		"""The Providers data carries used %, window and reset from the usage source."""
		os.environ["SWTTCH_EXT_BIN"] = fake_bin(json.dumps(DOC), self.counter)
		r = Q.probe_provider_quota("claude", state_dir=self.state, config={}, now=NOW)
		self.assertEqual(r["source"], "claude-usage")
		self.assertAlmostEqual(r["remaining_pct"], 59.6)
		self.assertEqual(r["window"], "5h")
		self.assertTrue(r["resets_at"])
		self.assertEqual(len(r["windows"]), 2)


if __name__ == "__main__":
	unittest.main()
