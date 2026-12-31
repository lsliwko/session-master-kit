#!/usr/bin/env python3
"""Claude plan allowance from the status line: statusline.py (line + state file), provider_quota file probe, expiry, staleness, fallback.
Usage: python3 -I test-kit-claude-allowance.py [KIT_ROOT]"""
import atexit
import calendar
import importlib.util, json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitclaudeallow-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
os.environ["SESSION_MASTER_DIR"] = os.path.join(TMP, "state")
os.environ["PATH"] = os.path.join(TMP, "nobin")  # the real claude CLI is never started
os.environ.pop("SMK_QUOTA_CACHE_ONLY", None)
SL = Path(tkit.kit_path("statusline", root=ROOT))
Q = tkit.load_path("kit_provider_quota_ca", tkit.kit_path("provider_quota", root=ROOT), register=True)
CLAUDE = Q.P.get_provider("claude")
NOW = time.time()


def sample(five=True, week=True, five_reset=None, week_reset=None):
	"""Return a Claude Code status-line stdin document."""
	rl = {}
	if five:
		rl["five_hour"] = {"used_percentage": 12.4, "resets_at": five_reset or NOW + 3 * 3600}
	if week:
		rl["seven_day"] = {"used_percentage": 13, "resets_at": week_reset or NOW + 5 * 86400}
	doc = {"session_id": "abc", "model": {"id": "claude-opus", "display_name": "Opus"}}
	if rl:
		doc["rate_limits"] = rl
	return doc


def tearDownModule():
	"""Remove the temp folder."""
	shutil.rmtree(TMP, ignore_errors=True)


class ClaudeAllowance(unittest.TestCase):
	"""statusline.py output and state file; provider_quota reads that file (no subprocess)."""
	def setUp(self):
		"""Fresh state folder per test."""
		self.state = tempfile.mkdtemp(dir=TMP)
		self.env = dict(os.environ, SESSION_MASTER_DIR=self.state)

	def run_sl(self, stdin):
		"""Run statusline.py with STDIN text; return (exit code, stdout, stderr)."""
		p = subprocess.run([sys.executable, "-I", str(SL)], input=stdin, capture_output=True, encoding="utf-8", env=self.env, timeout=100)
		return p.returncode, p.stdout, p.stderr

	def test_utf8_bytes(self):
		"""Input and output are UTF-8 on every console code page."""
		doc = json.dumps({"model": {"display_name": "Öpus ✓"}}, ensure_ascii=False).encode("utf-8")
		p = subprocess.run([sys.executable, "-I", str(SL)], input=doc, capture_output=True, env=self.env, timeout=100)
		self.assertEqual(p.stdout.decode("utf-8").strip(), "Öpus ✓")

	def state_file(self):
		"""Parsed claude-statusline.json or None."""
		path = os.path.join(self.state, "claude-statusline.json")
		if not os.path.exists(path):
			return None
		with open(path, encoding="utf-8") as f:
			return json.load(f)

	def test_line_and_file(self):
		"""Both windows: one line with model, 5h and week; state file holds both windows."""
		rc, out, err = self.run_sl(json.dumps(sample()))
		self.assertEqual(rc, 0)
		self.assertEqual(out.strip(), "Opus · 5h 12% · week 13%")
		doc = self.state_file()
		self.assertEqual([w["slot"] for w in doc["windows"]], ["five_hour", "seven_day"])
		self.assertEqual(doc["session_id"], "abc")
		self.assertAlmostEqual(doc["windows"][1]["used_pct"], 13.0)

	def test_missing_rate_limits(self):
		"""No rate_limits: line without windows, no file written."""
		rc, out, err = self.run_sl(json.dumps(sample(five=False, week=False)))
		self.assertEqual((rc, out.strip()), (0, "Opus"))
		self.assertIsNone(self.state_file())

	def test_one_window(self):
		"""Only seven_day: only the week item and one window saved."""
		rc, out, err = self.run_sl(json.dumps(sample(five=False)))
		self.assertEqual(out.strip(), "Opus · week 13%")
		self.assertEqual(len(self.state_file()["windows"]), 1)

	def test_garbage_stdin(self):
		"""Garbage, empty and non-object input: exit 0, a minimal line, no traceback, no file."""
		for raw in ("", "not json", "[1,2]", "{\"rate_limits\": 5}", "\x00\xff"):
			rc, out, err = self.run_sl(raw)
			self.assertEqual(rc, 0, raw)
			self.assertTrue(out.strip(), raw)
			self.assertNotIn("Traceback", err)
		self.assertIsNone(self.state_file())

	def test_provider_reads_file(self):
		"""probe_provider_quota gives used/remaining %, headline window (lowest remaining) and reset from the saved file."""
		self.run_sl(json.dumps(sample()))
		r = Q.probe_provider_quota("claude", state_dir=self.state, config={}, now=NOW)
		self.assertEqual(r["source"], "claude-statusline")
		self.assertEqual(r["window"], "weekly")
		self.assertAlmostEqual(r["remaining_pct"], 87.0)
		self.assertEqual(r["windows"][0]["window"], "5h")
		self.assertEqual(len(r["windows"]), 2)
		self.assertTrue(r["resets_at"])
		self.assertNotIn("stale", r["detail"])

	def test_expired_window_dropped(self):
		"""A window whose reset has passed is dropped; none left gives None."""
		self.run_sl(json.dumps(sample(five_reset=NOW - 60)))
		p = CLAUDE._probe_claude_usage(Q,state_dir=self.state, now=NOW)
		self.assertEqual([w["window"] for w in p["windows"]], ["weekly"])
		self.assertEqual(p["window"], "weekly")
		self.assertIsNone(CLAUDE._probe_claude_usage(Q,state_dir=self.state, now=NOW + 30 * 86400))

	def test_stale_marked(self):
		"""Data older than the stale age is marked in detail; the age is configurable."""
		self.run_sl(json.dumps(sample()))
		old = NOW + 7 * 3600
		self.assertIn("stale", CLAUDE._probe_claude_usage(Q,state_dir=self.state, now=old)["detail"])
		cfg = {"provider_quotas": {"claude_statusline_stale_hours": 12}}
		self.assertNotIn("stale", CLAUDE._probe_claude_usage(Q,state_dir=self.state, config=cfg, now=old)["detail"])

	def test_no_file_fallback_no_subprocess(self):
		"""No file: probe None, provider quota still answers, and no subprocess is started by the probe."""
		self.assertIsNone(CLAUDE._probe_claude_usage(Q,state_dir=self.state, now=NOW))
		orig = subprocess.run
		subprocess.run =lambda *a, **k: self.fail("subprocess used")
		try:
			r = Q.probe_provider_quota("claude", state_dir=self.state, config={}, now=NOW)
		finally:
			subprocess.run = orig
		self.assertNotEqual(r["source"], "claude-statusline")

	def test_invalid_resets_at_is_no_reset_time(self):
		"""A window with a valid used % but an invalid resets_at is kept with an empty reset; no time is invented."""
		windows = [{"slot": "five_hour", "used_pct": 10, "resets_at": "garbage"},
		           {"slot": "seven_day", "used_pct": 20, "resets_at": float("nan")},
		           {"slot": "seven_day", "used_pct": 30, "resets_at": -5}]
		with open(os.path.join(self.state, "claude-statusline.json"), "w", encoding="utf-8") as f:
			json.dump({"fetched_at": NOW, "windows": windows}, f)
		p = CLAUDE._probe_claude_usage(Q, state_dir=self.state, now=NOW)
		self.assertEqual([(w["used_pct"], w["resets_at"]) for w in p["windows"]], [(10.0, ""), (20.0, ""), (30.0, "")])

	def test_corrupt_file(self):
		"""A corrupt state file gives None."""
		with open(os.path.join(self.state, "claude-statusline.json"), "w") as f:
			f.write("{bad")
		self.assertIsNone(CLAUDE._probe_claude_usage(Q,state_dir=self.state, now=NOW))


USAGE = """You are currently using your subscription to power your Claude Code usage

Current session: 41% used · resets 3:59pm (Europe/London)
Current week (all models): 22% used · day 2 of 7 · resets Dec 21 at 2am (Europe/London)
Current week (Fable): 90% used · resets Dec 21 at 2am (Europe/London)

  67%  Check which model subagents use
"""


class ClaudeUsageCli(unittest.TestCase):
	"""Without a status line (headless host) the windows come from `claude -p /usage`."""
	def setUp(self):
		"""Fresh state folder and a fake CLI."""
		self.state = tempfile.mkdtemp(dir=TMP)
		self.now = time.mktime((2026, 12, 15, 8, 30, 0, 0, 0, -1))
		self.calls, self.reply = [], json.dumps({"type": "result", "result": USAGE})
		self.saved = (shutil.which, Q.PC.run_shell_capture)
		shutil.which = lambda name: "/fake/" + name
		Q.PC.run_shell_capture = self.run_cli

	def tearDown(self):
		"""Restore the real functions."""
		shutil.which, Q.PC.run_shell_capture = self.saved

	def run_cli(self, argv, timeout=5, cwd=None):
		"""Fake CLI: records ARGV, prints self.reply."""
		self.calls.append(argv)
		return subprocess.CompletedProcess(argv, 0, stdout=self.reply, stderr="")

	def probe(self, after=0, **kw):
		"""Claude quota AFTER seconds later."""
		return Q.probe_provider_quota("claude", state_dir=self.state, config={}, now=self.now + after, **kw)

	def test_windows(self):
		"""Session and all-models week are read, the per-model week is not; resets are in the zone the text names (Europe/London)."""
		try:
			from zoneinfo import ZoneInfo
			london = ZoneInfo("Europe/London")
		except Exception:
			self.skipTest("no Europe/London zone data")
		r = self.probe()
		self.assertEqual((r["source"], r["window"], r["remaining_pct"]), ("claude-usage", "5h", 59.0))
		self.assertEqual([(w["window"], w["used_pct"]) for w in r["windows"]], [("5h", 41.0), ("weekly", 22.0)])
		with open(os.path.join(self.state, "claude-statusline.json"), encoding="utf-8") as f:
			epochs = [w["resets_at"] for w in json.load(f)["windows"]]
		self.assertEqual(time.strftime("%H:%M", time.gmtime(epochs[0])), "15:59")	# London is UTC in December
		self.assertTrue(self.now < epochs[0] <= self.now + 86400)
		self.assertEqual(epochs[1], calendar.timegm((2026, 12, 21, 2, 0, 0)))

	def test_reset_zone_beats_host_zone(self):
		"""A host in America/New_York still reads "(Europe/London)" times in London; an unloadable zone gives 0.0, not a local guess."""
		if not hasattr(time, "tzset"):
			self.skipTest("no time.tzset on this platform")
		try:
			from zoneinfo import ZoneInfo
			ZoneInfo("Europe/London")
		except (ImportError, KeyError):
			self.assertEqual(CLAUDE._usage_reset_epoch("Dec 21 at 2am (Europe/London)", self.now), 0.0)
			return
		old = os.environ.get("TZ")
		def restore():
			"""Put the host zone back."""
			if old is None:
				os.environ.pop("TZ", None)
			else:
				os.environ["TZ"] = old
			time.tzset()
		self.addCleanup(restore)
		os.environ["TZ"] = "America/New_York"
		time.tzset()
		epoch = CLAUDE._usage_reset_epoch
		now = calendar.timegm((2026, 12, 15, 10, 0, 0))
		self.assertEqual(epoch("Dec 21 at 2am (Europe/London)", now), calendar.timegm((2026, 12, 21, 2, 0, 0)))
		self.assertEqual(epoch("3:59pm (Europe/London)", now), calendar.timegm((2026, 12, 15, 15, 59, 0)))
		self.assertEqual(epoch("Dec 21 at 2am (Not/AZone)", now), 0.0)
		self.assertEqual(epoch("Feb 30 at 2am (Europe/London)", now), 0.0)

	def test_one_call_per_ttl(self):
		"""Fresh data is reused; old data or force_refresh asks again."""
		self.probe(), self.probe(after=200)
		self.assertEqual(len(self.calls), 1)
		self.probe(after=301)
		self.assertEqual(len(self.calls), 2)
		self.probe(after=302, force_refresh=True)
		self.assertEqual(len(self.calls), 3)

	def test_failed_call(self):
		"""A failed call keeps the last windows and is not repeated within the TTL."""
		self.probe()
		self.reply = "Not logged in"
		self.assertEqual(self.probe(after=301)["source"], "claude-usage")
		self.probe(after=400)
		self.assertEqual(len(self.calls), 2)

	def test_cache_only(self):
		"""Hooks (cache-only mode) never start the CLI."""
		Q.set_cache_only(True)
		try:
			self.probe()
		finally:
			Q.set_cache_only(False)
		self.assertEqual(self.calls, [])

	def test_reset_next_day_and_year(self):
		"""A time already past today is tomorrow; a past date is next year; junk gives 0."""
		epoch = CLAUDE._usage_reset_epoch
		self.assertEqual(epoch("2am", self.now), time.mktime((2026, 12, 16, 2, 0, 0, 0, 0, -1)))
		self.assertEqual(epoch("Jan 2 at 12am", self.now), time.mktime((2027, 1, 2, 0, 0, 0, 0, 0, -1)))
		self.assertEqual(epoch("soon", self.now), 0.0)


if __name__ == "__main__":
	unittest.main()
