#!/usr/bin/env python3
"""Provider quota parsers and caches (in-process, temp state folder): Codex rate-limit response, Antigravity usage JSON, Claude window
mapping, glog timestamps, ISO epochs, override save/clear validation and round trip, the agy cache TTL / forced refresh / error cache /
cache-only mode with a fake `agy` script, a missing probe binary, the configured probe command. Usage: python3 -I test-kit-provider-quota-parsers.py [KIT_ROOT]"""
import atexit
import importlib.util, json, os, shutil, stat, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="kitquota-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
os.environ["SESSION_MASTER_DIR"] = os.path.join(TMP, "state")
spec = importlib.util.spec_from_file_location("kit_provider_quota_t", str(ROOT / "session-master-kit" / "provider_quota.py"))
Q = importlib.util.module_from_spec(spec)
sys.modules["kit_provider_quota_t"] = Q
spec.loader.exec_module(Q)
GPT, GEMINI, CLAUDE = (Q.P.get_provider(n) for n in ("gpt", "gemini", "claude"))
NOW = 1_800_000_000.0
AGY_DOC = {"command": {"data": {"groups": [
	{"name": "Other", "buckets": [{"id": "x", "remaining_fraction": 0.99}]},
	{"name": "Gemini Models", "buckets": [
		{"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.8, "reset_time": NOW + 3600},
		{"id": "gemini-weekly", "window": "weekly", "remaining_pct": 35, "reset_time": NOW + 86400}]}]}}}


def tearDownModule():
	"""Remove the temp folder."""
	shutil.rmtree(TMP, ignore_errors=True)


def fake_agy(body, counter):
	"""Write an executable `agy` script that counts its runs in COUNTER and prints BODY; return its path."""
	p = os.path.join(TMP, "agy-%d" % int(time.time() * 1e6))
	with open(p, "w") as f:
		f.write("#!/bin/sh\necho x >> '%s'\ncat <<'EOF_AGY'\n%s\nEOF_AGY\n" % (counter, body))
	os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
	return p


def runs(counter):
	"""How many times the fake agy ran."""
	if not os.path.exists(counter):
		return 0
	with open(counter) as f:
		return len(f.read().split())


class Parsers(unittest.TestCase):
	"""Pure parsing functions."""

	def test_iso_epoch(self):
		"""ISO strings with Z, offsets, naive times, epoch numbers and numeric strings parse; junk gives None."""
		self.assertEqual(Q._parse_iso_epoch("2026-12-01T10:00:00Z"), Q._parse_iso_epoch("2026-12-01T11:00:00+01:00"))
		self.assertEqual(Q._parse_iso_epoch(123), 123.0)
		self.assertEqual(Q._parse_iso_epoch("1800000000.5"), 1800000000.5)
		self.assertIsNotNone(Q._parse_iso_epoch("2026-12-01 10:00"))
		for bad in (None, "", "   ", "tomorrow", "2026-13-45", [], {}):
			self.assertIsNone(Q._parse_iso_epoch(bad), repr(bad))

	def test_glog_epoch(self):
		"""A glog stamp is this year, or last year when it would lie more than a week ahead; garbage gives None."""
		now = time.mktime((2027, 1, 2, 12, 0, 0, 0, 0, -1))
		dec = GEMINI._parse_glog_epoch("12", "31", "23", "0", "0", now)
		self.assertEqual(time.localtime(dec).tm_year, 2026)
		jan = GEMINI._parse_glog_epoch("01", "01", "01", "0", "0", now)
		self.assertEqual(time.localtime(jan).tm_year, 2027)
		for bad in (("13", "1", "0", "0", "0"), ("x", "1", "0", "0", "0"), ("2", "30", "0", "0", "0"), (None,) * 5):
			self.assertIsNone(GEMINI._parse_glog_epoch(*bad, now), repr(bad))

	def test_claude_window(self):
		"""Rate-limit type names and message words map to a window; unknown input is `limit`."""
		for t, w in (("seven_day", "weekly"), ("seven_day_opus", "weekly"), ("five_hour", "5h"), ("one_day", "daily"), ("thirty_day", "monthly"),
		             ("", "limit"), (None, "limit"), ("weird", "limit")):
			self.assertEqual(CLAUDE._map_claude_rate_limit_window(t), w, t)
		self.assertEqual(CLAUDE._map_claude_rate_limit_window("", "You hit your weekly limit"), "weekly")
		self.assertEqual(CLAUDE._map_claude_rate_limit_window("", "5-hour limit reached"), "5h")
		self.assertEqual(CLAUDE._map_claude_rate_limit_window("", "Daily cap"), "daily")

	def test_codex_response(self):
		"""Camel and snake case responses give the same remaining %, the worst window wins, past resets and bad blocks are dropped."""
		camel = {"rateLimits": {"planType": "pro", "primary": {"usedPercent": 30, "windowDurationMins": 300, "resetsAt": NOW + 100},
		                        "secondary": {"usedPercent": 80, "windowDurationMins": 10080, "resetsAt": NOW + 200}}}
		snake = {"rate_limits": {"plan_type": "pro", "primary": {"used_percent": 30, "window_minutes": 300, "reset_at": NOW + 100},
		                         "secondary_window": {"used_percent": 80, "window_duration_mins": 10080, "resets_at": NOW + 200}}}
		a, b = GPT._parse_codex_rate_limits_response(Q,camel, NOW), GPT._parse_codex_rate_limits_response(Q,snake, NOW)
		for r in (a, b):
			self.assertEqual(r["remaining_pct"], 20.0)
			self.assertEqual(r["window"], "weekly")
			self.assertEqual([w["window"] for w in r["windows"]], ["5h", "weekly"])
			self.assertEqual(r["plan"], "pro")
			self.assertEqual(r["source"], "codex-app-server")
		by_id = {"rateLimitsByLimitId": {"codex": camel["rateLimits"]}}
		self.assertEqual(GPT._parse_codex_rate_limits_response(Q,by_id, NOW)["remaining_pct"], 20.0)
		expired = {"rateLimits": {"primary": {"usedPercent": 99, "windowDurationMins": 300, "resetsAt": NOW - 5}}}
		self.assertIsNone(GPT._parse_codex_rate_limits_response(Q,expired, NOW), "an expired window is not a quota signal")
		blocked = {"ordinaryUsageAllowed": False, "rateLimits": {}}
		self.assertEqual(GPT._parse_codex_rate_limits_response(Q,blocked, NOW)["remaining_pct"], 0.0)
		clamp = {"rateLimits": {"primary": {"usedPercent": 140, "windowDurationMins": 300}}}
		self.assertEqual(GPT._parse_codex_rate_limits_response(Q,clamp, NOW)["remaining_pct"], 0.0)
		for bad in (None, [], "x", {}, {"rateLimits": "no"}, {"rateLimits": {"primary": {"usedPercent": "abc"}}}, {"rateLimits": {"primary": 5}}):
			self.assertIsNone(GPT._parse_codex_rate_limits_response(Q,bad, NOW), repr(bad))

	def test_agy_usage(self):
		"""The Gemini group is chosen, the lowest remaining bucket wins, a text prefix before the JSON is ignored; broken documents give None."""
		r = GEMINI._parse_agy_usage_json(Q,"banner line\n" + json.dumps(AGY_DOC), NOW)
		self.assertEqual(r["remaining_pct"], 35.0)
		self.assertEqual(r["window"], "weekly")
		self.assertEqual(len(r["windows"]), 2)
		self.assertTrue(r["_reset_epochs"])
		self.assertTrue(all("resets_epoch" not in w for w in r["windows"]))
		one = {"command": {"data": {"groups": [{"name": "Models", "buckets": [{"id": "m", "remaining_fraction": 0.5}]}]}}}
		self.assertEqual(GEMINI._parse_agy_usage_json(Q,json.dumps(one), NOW)["remaining_pct"], 50.0)
		for bad in ("", None, "no json here", "{", "[]", "{}", json.dumps({"command": {"data": {"groups": []}}}),
		            json.dumps({"command": {"data": {"groups": [{"name": "Gemini", "buckets": [{"id": "g"}]}]}}}),
		            json.dumps({"command": {"data": {"groups": [{"name": "A", "buckets": []}, {"name": "B", "buckets": []}]}}})):
			self.assertIsNone(GEMINI._parse_agy_usage_json(Q,bad, NOW), repr(bad))


class Overrides(unittest.TestCase):
	"""save_quota_override / clear_quota_override / load_quota_overrides."""

	def setUp(self):
		"""Fresh state folder."""
		self.sd = tempfile.mkdtemp(dir=TMP)

	def test_round_trip_and_validation(self):
		"""A saved override loads back; bad provider/percentage/window are refused or normalised; clear removes it; junk files load as {}."""
		ok, val = Q.save_quota_override(self.sd, "claude", 42.26, window="WEEKLY", resets_at="2099-01-01T00:00:00Z", note="n" * 500)
		self.assertTrue(ok)
		self.assertEqual(val["remaining_pct"], 42.3)
		self.assertEqual(len(val["note"]), 300)
		self.assertEqual(Q.load_quota_overrides(self.sd)["claude"]["window"], "weekly")
		self.assertEqual(Q.save_quota_override(self.sd, "claude", 10, window="fortnight")[1]["window"], "weekly")
		for args in (("nobody", 50), ("claude", None), ("claude", "abc"), ("claude", -1), ("claude", 100.1)):
			ok, msg = Q.save_quota_override(self.sd, *args)
			self.assertFalse(ok, args)
			self.assertIsInstance(msg, str)
		self.assertEqual(Q.load_quota_overrides(self.sd)["claude"]["remaining_pct"], 10.0, "a refused save changed the stored value")
		self.assertFalse(Q.clear_quota_override(self.sd, "nobody")[0])
		self.assertTrue(Q.clear_quota_override(self.sd, "claude")[0])
		self.assertEqual(Q.load_quota_overrides(self.sd), {})
		self.assertTrue(Q.clear_quota_override(self.sd, "claude")[0], "clearing twice must not fail")
		self.assertEqual(Q.load_quota_overrides(""), {})
		for junk in (b"", b"[1,2]", b"{", b"\xff\xfe"):
			with open(os.path.join(self.sd, "provider-quotas.json"), "wb") as f:
				f.write(junk)
			self.assertEqual(Q.load_quota_overrides(self.sd), {}, junk)
		self.assertTrue(Q.save_quota_override(self.sd, "gemini", 5)[0], "saving over a junk file must work")
		self.assertFalse([n for n in os.listdir(self.sd) if ".tmp." in n], "temp file left behind")

	def test_expired_override_ignored(self):
		"""An override whose reset time has passed is not used by probe_provider_quota; a live one is."""
		cfg = {}
		Q.save_quota_override(self.sd, "claude", 12, resets_at=str(NOW - 10))
		r = Q.probe_provider_quota("claude", state_dir=self.sd, config=cfg, now=NOW, _stats={})
		self.assertNotEqual(r["source"], "manual")
		Q.save_quota_override(self.sd, "claude", 12, resets_at=str(NOW + 1000))
		r = Q.probe_provider_quota("claude", state_dir=self.sd, config=cfg, now=NOW, _stats={})
		self.assertEqual((r["remaining_pct"], r["source"], r["has_override"]), (12.0, "manual", True))


class AgyCache(unittest.TestCase):
	"""_probe_gemini_agy_usage against a fake agy binary."""

	def setUp(self):
		"""Fresh state folder, counter file and fake agy."""
		self.sd = tempfile.mkdtemp(dir=TMP)
		self.counter = os.path.join(self.sd, "runs")
		self.saved = {k: os.environ.get(k) for k in ("AGY_BIN", "SMK_QUOTA_CACHE_ONLY")}
		os.environ.pop("SMK_QUOTA_CACHE_ONLY", None)
		os.environ["AGY_BIN"] = fake_agy(json.dumps(AGY_DOC), self.counter)
		Q.set_cache_only(False)

	def tearDown(self):
		"""Restore the environment."""
		Q.set_cache_only(False)
		for k, v in self.saved.items():
			os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

	def test_cache_ttl_force_and_cache_only(self):
		"""Within the TTL the cache answers (1 run); after the TTL it re-runs; force_refresh re-runs; cache-only never runs the binary."""
		cfg = {"provider_quotas": {"agy_cache_ttl_seconds": 100}}
		a = GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW)
		self.assertEqual(a["remaining_pct"], 35.0)
		self.assertEqual(runs(self.counter), 1)
		b = GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW + 50)
		self.assertEqual(b["remaining_pct"], 35.0)
		self.assertEqual(runs(self.counter), 1, "cache not used inside the TTL")
		GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW + 150)
		self.assertEqual(runs(self.counter), 2, "stale cache used past the TTL")
		GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW + 151, force_refresh=True)
		self.assertEqual(runs(self.counter), 3)
		Q.set_cache_only(True)
		self.assertIsNotNone(GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW + 400), "cache-only mode accepts an older cache")
		self.assertEqual(runs(self.counter), 3)
		self.assertIsNone(GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW + 99999), "cache-only mode must not run the binary")
		self.assertEqual(runs(self.counter), 3)

	def test_clock_back_and_reset_passed(self):
		"""A cache from the future (clock moved back) is not used; a cache whose bucket reset passed is not used."""
		cfg = {"provider_quotas": {"agy_cache_ttl_seconds": 1000}}
		GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW)
		GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW - 500)
		self.assertEqual(runs(self.counter), 2, "a cache written in the future was trusted")
		GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW - 500 + 4000, force_refresh=True)
		GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW + 3700)
		self.assertEqual(runs(self.counter), 4, "a cache with a passed reset time was trusted")

	def test_error_cached_briefly_and_garbage_output(self):
		"""Garbage output returns None, and the error is remembered for a short time only."""
		os.environ["AGY_BIN"] = fake_agy("not json at all", self.counter)
		cfg = {"provider_quotas": {"agy_cache_ttl_seconds": 100}}
		self.assertIsNone(GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW))
		self.assertIsNone(GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW + 5))
		self.assertEqual(runs(self.counter), 1)
		self.assertIsNone(GEMINI._probe_gemini_agy_usage(Q,self.sd, cfg, now=NOW + 60))
		self.assertEqual(runs(self.counter), 2, "an error answer was cached too long")

	def test_missing_binary(self):
		"""A missing or disabled binary gives None without running anything or writing a cache."""
		for val in (os.path.join(TMP, "no-such-agy"), "none", "off", ""):
			os.environ["AGY_BIN"] = val
			self.assertIsNone(GEMINI._find_agy_bin(), val)
			self.assertIsNone(GEMINI._probe_gemini_agy_usage(Q,self.sd, {}, now=NOW))
		self.assertFalse(os.path.exists(os.path.join(self.sd, "agy-usage-cache.json")))
		r = Q.probe_provider_quota("gemini", state_dir=self.sd, config={}, now=NOW, _stats={}, _overrides={})
		self.assertIn(r["source"], ("local-stats", "antigravity-log"))
		self.assertIsNone(r["remaining_pct"])


class CodexProvider(unittest.TestCase):
	"""The Codex provider without its CLI: command and protocol detection, model list paging, transcript records."""

	def test_detection(self):
		"""The executable, the script of a runtime and the hook payload identify Codex; other commands and payloads do not."""
		for n, tail, stem, want in (("codex", [], "", True), ("node", ["/x/@openai/codex/bin.js"], "", True), ("bun", ["/x/other.js"], "", False),
		                            ("python3", [], "codex-cli", True), ("python3", [], "job", False), ("bash", [], "codex", False)):
			self.assertEqual(GPT.detect_cmd(n, tail, stem), want, (n, tail, stem))
		self.assertEqual([GPT.claims_model(m) for m in ("gpt-5", "openai/o3", "codex-mini", "sonnet")], [True, True, True, False])
		for data, want in (({"codex_session_id": "a"}, "codex"), ({"provider": "gpt"}, "codex"), ({"turn_id": 1, "hook_event_name": "PreToolUse"}, "codex"),
		                   ({"turn_id": 1, "hook_event_name": "Stop"}, None), ({}, None)):
			self.assertEqual(GPT.detect_protocol(data), want, data)

	def test_spawn_agent_input(self):
		"""The arguments of spawn_agent fill the missing Agent keys only; another tool is not handled."""
		inp = {"prompt": "kept"}
		self.assertTrue(GPT.normalize_tool("spawn_agent", inp, {"message": "m", "task_name": "t"}))
		self.assertEqual(inp, {"prompt": "kept", "description": "t", "subagent_type": ""})
		self.assertFalse(GPT.normalize_tool("shell", {}, {}))

	def models(self, *pages):
		"""The model list read from PAGES, and the cursors that were asked for."""
		sent, left = [], list(pages)
		names = GPT._codex_visible_models(lambda m: sent.append(m["params"].get("cursor")), lambda *_a: {"result": left.pop(0)} if left else None, 1)
		return names, sent

	def test_model_list_pages(self):
		"""Pages are joined without hidden and repeated models; an incomplete or malformed answer gives None, never a part of the list."""
		first = {"data": [{"model": "a"}, {"id": "b"}, {"model": "h", "hidden": True}], "nextCursor": "c1"}
		self.assertEqual(self.models(first, {"data": [{"model": " a "}, {"model": "c"}]}), (["a", "b", "c"], [None, "c1"]))
		for bad in (None, {"data": "x"}, {"data": ["x"]}, {"data": [{"model": ""}]}, {"data": [], "nextCursor": "c1"}, {"data": [], "nextCursor": 5}):
			self.assertIsNone(self.models(first, bad)[0], bad)
		self.assertIsNone(self.models(*[{"data": [], "nextCursor": "c%d" % i} for i in range(20)])[0], "a list without an end")

	def test_transcript_records(self):
		"""Context size, model, time and text come from their records; other and malformed records give None."""
		usage = {"type": "event_msg", "timestamp": "2026-01-01T00:00:00Z", "payload": {"info": {"last_token_usage": {"input_tokens": 100, "cached_input_tokens": 40}}}}
		self.assertEqual(GPT.ctx_from_record("codex", usage, True), (100,))
		self.assertEqual(GPT.ts_from_record("codex", usage, True), (1767225600.0,))
		self.assertEqual(GPT.model_from_record("codex", {"type": "turn_context", "payload": {"model": "gpt-5"}}, True), ("gpt-5",))
		message = {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"text": "one"}, "x", {"text": "two"}]}}
		self.assertEqual(GPT.text_from_record("codex", message), ("one\ntwo",))
		for read in (GPT.ctx_from_record, GPT.ts_from_record, GPT.model_from_record, GPT.text_from_record):
			self.assertIsNone(read("codex", {"type": "event_msg", "payload": "x"}, True))
		self.assertEqual([GPT.sniff_record({"type": t}) for t in ("session_meta", "user")], ["codex", None])

	def test_record_items(self):
		"""Tool calls and outputs become items; bookkeeping records have none and an unknown record gives None."""
		item = lambda **p: GPT.record_items({"type": "response_item", "payload": p})
		self.assertEqual(item(type="function_call", name="shell", arguments="{}"), [("tool", "shell", "{}")])
		self.assertEqual(item(type="function_call_output", output=5), [("result", None, "5")])
		self.assertEqual((item(type="reasoning"), GPT.record_items({"type": "turn_context"}), GPT.record_items({"type": "user"})), ([], [], None))

	def test_sessions_of_the_project(self):
		"""Only the sessions that name the project are found; without a session folder there are none."""
		folder = tempfile.mkdtemp(dir=TMP)
		for name, cwd in (("mine", "/work/shop"), ("other", "/work/blog")):
			with open(os.path.join(folder, name + ".jsonl"), "w") as f:
				f.write(json.dumps({"type": "session_meta", "payload": {"cwd": cwd}}) + "\n")
		with mock.patch.dict(os.environ, {"CODEX_TRANSCRIPTS_DIR": folder}):
			self.assertEqual([s["sid"] for s in GPT.discover("/work/shop")], ["mine"])
		with mock.patch.object(GPT, "_sessions_dir", return_value=None):
			self.assertEqual(GPT.discover("/work/shop"), [])


class ProbeCommand(unittest.TestCase):
	"""_run_probe_command."""

	def test_outputs(self):
		"""JSON with remaining_pct, a percentage in text, a bare number, clamping; failures, empty output and JSON without remaining_pct give None."""
		run = Q._run_probe_command
		self.assertEqual(run("echo '{\"remaining_pct\": 61.5, \"window\": \"5h\"}'")["remaining_pct"], 61.5)
		self.assertEqual(run("echo '5h window: 72% left'")["remaining_pct"], 72.0)
		self.assertEqual(run("echo 33")["remaining_pct"], 33.0)
		self.assertEqual(run("echo 250%")["remaining_pct"], 100.0)
		for bad in ("exit 3", "true", "echo '{\"used_pct\": 90}'", "echo hello", "echo '{broken'", "", None):
			self.assertIsNone(run(bad), repr(bad))
		self.assertIsNone(run(["/no/such/binary-xyz"]))
		self.assertIsNone(run("sleep 5", timeout=0.2), "a hanging probe must time out")


if __name__ == "__main__":
	unittest.main(verbosity=2)
