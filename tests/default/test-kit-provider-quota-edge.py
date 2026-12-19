#!/usr/bin/env python3
"""provider_quota.py edge paths (in-process, temp folders): transcript rate-limit scan (claude, gemini), quota ranking tiers,
check_delegation (exhausted / low / ok / unknown), probe_all_providers and the command line (status, check, set, clear, usage).
Usage: python3 -I test-kit-provider-quota-edge.py [KIT_ROOT]"""
import atexit
import contextlib, importlib.util, io, json, os, shutil, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import Mock, patch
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
Q.P.PC.PACKAGE_BIN_DIRS = ()	# keep the fallback CLI search inside the fixture too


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


class NativeRateLimitTime(unittest.TestCase):
	"""_probe_claude_native must not turn a file time into the time of a rate-limit record."""

	def probe(self, record):
		"""Write RECORD as the only transcript line (file time = now) and return the native probe result."""
		shutil.rmtree(os.environ["CLAUDE_CONFIG_DIR"], ignore_errors=True)
		write_lines(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", "p", "s.jsonl"), [record])
		return Q.P.provider("claude")._probe_claude_native(Q, now=time.time())

	def test_record_without_timestamp_is_not_active(self):
		"""A rejected record with neither timestamp nor reset time gives no active limit and no invented reset note."""
		record = {"apiErrorParams": {"rate_limit_info": {"status": "rejected"}}}
		self.assertIsNone(self.probe(record))
		stamped = dict(record, timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 60)))
		self.assertEqual(self.probe(stamped)["remaining_pct"], 0.0)


class ProviderLogin(unittest.TestCase):
	"""Authentication failures take precedence over all balance estimates."""

	def setUp(self):
		"""Use an isolated state folder and no external commands."""
		folder = tempfile.TemporaryDirectory(dir=TMP)
		self.addCleanup(folder.cleanup)
		self.state = folder.name
		self.addCleanup(Q.set_cache_only, False)

	def test_codex_rpc_error_and_recovery(self):
		"""Exercise the stdio reader, cache, CLI, dashboard row and routing with a rejected account request."""
		from smk.dashboard.api_panels import _quota_view
		gpt = Q.P.provider("gpt")
		settings = {"quota_thresholds": {"skip_exhausted": False}}
		def server(reply):
			"""Return a fake app server with initialization and quota replies."""
			return Mock(stdout=io.StringIO(json.dumps({"id": 1, "result": {}}) + "\n" + json.dumps(dict(reply, id=2))))
		error = {"error": {"code": -32000, "data": {"status": 401}, "message": "token_expired private-value"}}
		with patch.object(Q.P.PC, "find_program", return_value="fixture"), patch("subprocess.Popen") as start, \
		     patch.object(gpt, "_probe_codex_native", return_value={"remaining_pct": 92, "source": "codex-telemetry"}) as old:
			start.return_value = server(error)
			q = Q.probe_provider_quota("gpt", self.state, {}, now=1000)
			old.assert_not_called()
			self.assertEqual((q["status"], q["remaining_pct"], q["windows"], q["plan"]), ("login_required", None, [], ""))
			view = _quota_view(q)
			self.assertEqual((view["known"], view["left_pct"], view["color"], view["show_details"]), (False, None, "danger", True))
			self.assertIn("codex login", " ".join(view["details"]))
			for path in Path(self.state).glob("*.json"):
				self.assertNotIn("private-value", path.read_text(encoding="utf-8"))
			Q.save_quota_override(self.state, "gpt", 100)
			Q.set_cache_only()
			order, quotas = Q.cached_order(self.state, {}, settings, backends=["gpt"], now=9000)
			self.assertEqual(order, [])
			self.assertEqual(quotas["gpt"]["status"], "login_required")
			start.assert_called_once()
			with patch.object(Q.P, "detect_provider_available", return_value=True):
				self.assertFalse(Q.provider_usable("gpt", self.state, {}, settings, "gpt")[0])
			with patch.object(Q, "probe_all_providers", return_value=quotas):
				self.assertIn("codex login", cli("status")[1])
				self.assertNotIn("%", cli("status")[1])
				self.assertEqual(cli("check", "gpt")[0], 2)
			Q.set_cache_only(False)
			start.return_value = server({"error": {"message": "timeout"}})
			self.assertEqual(Q.probe_provider_quota("gpt", self.state, {}, now=9000)["status"], "login_required")
			start.return_value = server({"result": {"rateLimits": {"primary": {"usedPercent": 20}}}})
			self.assertEqual(Q.probe_provider_quota("gpt", self.state, {}, now=9001, force_refresh=True)["remaining_pct"], 80)
			self.assertFalse(Q.login_warning(self.state, "gpt"))
			start.return_value = Mock(stdout=io.StringIO(json.dumps({"id": 1, "error": {"message": "401"}})))
			self.assertEqual(Q.probe_provider_quota("gpt", self.state, {}, now=9002, force_refresh=True)["status"], "login_required")

	def test_retry_failed_custom_probe(self):
		"""A higher-priority balance must not prevent rechecking the command that reported a login failure."""
		cfg = {"provider_quotas": {"probe_commands": {"gpt": "fixture"}}}
		with patch.object(Q.P.provider("gpt"), "quota_live", return_value=None) as live, patch.object(Q.PC, "run_shell_capture") as run:
			run.return_value = Mock(returncode=1, stdout="", stderr="not logged in")
			self.assertEqual(Q.probe_provider_quota("gpt", self.state, cfg)["status"], "login_required")
			live.return_value = {"source": "codex-app-server", "remaining_pct": 90}
			run.return_value = Mock(returncode=0, stdout="52%", stderr="")
			self.assertEqual(Q.probe_provider_quota("gpt", self.state, cfg)["remaining_pct"], 52)
			self.assertFalse(Q.login_warning(self.state, "gpt"))

	def failed_command(self):
		"""Record a custom login failure beside an independent provider's refusal."""
		self.errors = Path(self.state, "provider-login-errors.json")
		self.errors.write_text('{"gemini": "agy-usage"}', encoding="utf-8")
		self.cfg = {"provider_quotas": {"probe_commands": {"gpt": "old"}}}
		self.gpt = Q.P.provider("gpt")
		self.reply = {"rateLimits": {"primary": {"usedPercent": 20}}}
		with patch.object(self.gpt, "quota_live", return_value=None), patch.object(Q.PC, "run_shell_capture") as run:
			run.return_value = Mock(returncode=1, stdout="", stderr="not logged in")
			self.assertEqual(Q.probe_provider_quota("gpt", self.state, self.cfg)["status"], "login_required")
		self.assertEqual(Q._login_source(self.state, "gpt"), "probe-cmd")
		project = patch.object(Q, "_resolve_project_and_config", return_value=(TMP, self.state, self.cfg))
		project.start()
		self.addCleanup(project.stop)

	def test_retire_removed_command(self):
		"""Only an explicit retirement can use a fresh account response after removal."""
		self.failed_command()
		with patch.object(Q.P.PC, "find_program", return_value="fixture"), \
		     patch.object(self.gpt, "_request_codex_rate_limits", return_value=self.reply) as request:
			self.assertNotEqual(cli("retire-probe", "gpt")[0], 0)
			self.cfg.clear()
			q = Q.probe_provider_quota("gpt", self.state, self.cfg, force_refresh=True)
			self.assertEqual(q["status"], "login_required")
			self.assertIn("retire-probe gpt", q["detail"])
			for args in ((), ("unknown",), ("gemini",), ("gpt", "gemini")):
				self.assertNotEqual(cli("retire-probe", *args)[0], 0)
			Q.set_cache_only()
			self.assertNotEqual(cli("retire-probe", "gpt")[0], 0)
			Q.set_cache_only(False)
			request.assert_not_called()
			self.assertEqual(cli("retire-probe", "gpt")[0], 0)
			request.assert_called_once()
			self.assertEqual(json.loads(self.errors.read_text(encoding="utf-8")), {"gemini": "agy-usage"})

	def test_renamed_probe_needs_fresh_evidence(self):
		"""A command moved to another key, a cached success and local estimates cannot sign in."""
		self.failed_command()
		self.cfg["provider_quotas"] = {"probe_commands": {"cursor": "old"}, "budgets": {"gpt": {"daily_token_budget": 100}}}
		Q.save_quota_override(self.state, "gpt", 99)
		with patch.object(Q.P.PC, "find_program", return_value="fixture"), patch.object(Q.PC, "run_shell_capture") as run, \
		     patch.object(self.gpt, "_request_codex_rate_limits", side_effect=[self.reply, None, {"error": "401"}, self.reply]) as request, \
		     patch.object(self.gpt, "_probe_codex_native", return_value={"source": "codex-telemetry", "remaining_pct": 80}), \
		     patch.object(Q.time, "time", return_value=1000) as clock:
			self.gpt.quota_live(Q, self.state, self.cfg, 999)
			for _ in range(2):
				self.assertNotEqual(cli("retire-probe", "gpt")[0], 0)
				self.assertTrue(Q.login_warning(self.state, "gpt"))
				clock.return_value += 1
			self.assertEqual(cli("retire-probe", "gpt")[0], 0)
			self.assertEqual(request.call_count, 4)
			run.assert_not_called()

	def test_retirement_conflict(self):
		"""An independent block written during the account request wins."""
		self.failed_command()
		self.cfg.clear()
		def replace_source(*args):
			"""Simulate a second writer reporting a different failure."""
			Q.P.locked_json_update(str(self.errors), lambda data: data.update(gpt="codex-app-server"), hook=False)
			return self.reply
		with patch.object(Q.P.PC, "find_program", return_value="fixture"), \
		     patch.object(self.gpt, "_request_codex_rate_limits", side_effect=replace_source):
			self.assertNotEqual(cli("retire-probe", "gpt")[0], 0)
			self.assertEqual(Q._login_source(self.state, "gpt"), "codex-app-server")

	def test_login_lock_refusal(self):
		"""Both recovery paths stay blocked until the locked write succeeds."""
		self.failed_command()
		files = Q.PC.state_files()
		before = self.errors.read_bytes()
		with patch.object(files, "COMMAND_WAIT", 0), patch.object(files, "HOOK_WAIT", 0), \
		     patch.object(files.PC, "lock_try", return_value=False), patch.object(Q.PC, "run_shell_capture") as run, \
		     patch.object(Q.P.PC, "find_program", return_value="fixture"), \
		     patch.object(self.gpt, "_request_codex_rate_limits", return_value=self.reply):
			run.return_value = Mock(returncode=0, stdout="52%", stderr="")
			q = Q.probe_provider_quota("gpt", self.state, self.cfg)
			self.assertEqual((q["status"], q["remaining_pct"]), ("login_required", None))
			self.cfg.clear()
			rc, _, err = cli("retire-probe", "gpt")
			self.assertNotEqual(rc, 0)
			self.assertIn("lock", err)
			self.assertEqual(self.errors.read_bytes(), before)

	def test_retirement_write_retry(self):
		"""An interrupted replacement leaves the refusal intact and the next attempt probes again."""
		self.failed_command()
		self.cfg.clear()
		before = self.errors.read_bytes()
		replace = Q.PC.replace_atomic
		def interrupt(tmp, dst):
			"""Allow the quota cache write and fail only the login state replacement."""
			if Path(dst) == self.errors:
				raise OSError("interrupted")
			replace(tmp, dst)
		with patch.object(Q.P.PC, "find_program", return_value="fixture"), \
		     patch.object(self.gpt, "_request_codex_rate_limits", return_value=self.reply) as request:
			with patch.object(Q.PC, "replace_atomic", side_effect=interrupt), patch.object(Q.time, "time", return_value=1000):
				rc, _, err = cli("retire-probe", "gpt")
				self.assertNotEqual(rc, 0)
				self.assertIn("interrupted", err)
				self.assertEqual(self.errors.read_bytes(), before)
			self.assertEqual(cli("retire-probe", "gpt")[0], 0)
			self.assertEqual(request.call_count, 2)

	def test_native_retirement(self):
		"""A failed refresh can return an old usage window, even within the same clock tick."""
		Path(self.state, "provider-login-errors.json").write_text('{"claude":"probe-cmd"}', encoding="utf-8")
		doc = {"fetched_at": 1000, "source": "claude-usage", "windows": [{"slot": "five_hour", "used_pct": 20}]}
		Path(self.state, "claude-statusline.json").write_text(json.dumps(doc), encoding="utf-8")
		with patch("shutil.which", return_value="fixture"), patch.object(Q.PC, "run_shell_capture") as run, \
		     patch.object(Q.time, "time", return_value=1000) as clock:
			run.return_value = Mock(stdout="", stderr="timeout")
			self.assertFalse(Q.retire_probe(self.state, {}, "claude")[0])
			clock.return_value = 1001
			self.assertFalse(Q.retire_probe(self.state, {}, "claude")[0])
			self.assertTrue(Q.login_warning(self.state, "claude"))
			clock.return_value = 1002
			run.return_value = Mock(stdout='{"result":"Current session: 30% used"}', stderr="")
			self.assertTrue(Q.retire_probe(self.state, {}, "claude")[0])
			self.assertFalse(Q.login_warning(self.state, "claude"))

	def test_cli_failures(self):
		"""Provider commands can report a failure on stderr or in a JSON result."""
		with patch("shutil.which", return_value="fixture"), patch.object(Q.P.PC, "find_program", return_value="fixture"), \
		     patch.object(Q.P.provider("gemini"), "_find_agy_bin", return_value="fixture"), patch("subprocess.run") as run:
			for pid, command, message in (("copilot", "gh auth login", "HTTP 401"), ("gemini", "agy", "not logged in"),
			                              ("claude", "claude auth login", "token_expired")):
				run.return_value = Mock(returncode=1, stderr=message, stdout="")
				q = Q.probe_provider_quota(pid, self.state, {}, now=9000)
				self.assertEqual(q["status"], "login_required", pid)
				self.assertIn(command, q["detail"])
			cfg = {"provider_quotas": {"probe_commands": {"cursor": "fixture"}}}
			run.return_value = Mock(returncode=0, stdout='{"error":{"code":401}}', stderr="")
			self.assertEqual(Q.probe_provider_quota("cursor", self.state, cfg)["status"], "login_required")
			run.return_value = Mock(returncode=0, stdout='{"remaining_pct":52,"tokens":401}', stderr="")
			self.assertEqual(Q.probe_provider_quota("cursor", self.state, cfg)["remaining_pct"], 52)
			self.assertFalse(Q._auth_error("HTTP 429", "HTTP 500", "connection refused"))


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

	def test_unreadable_stats_are_unknown_not_zero(self):
		"""An unreadable session-stats file gives status unknown and no usage figures; a readable empty one is a measured 0 (100 % left)."""
		d = os.path.join(TMP, "stats-unreadable")
		os.makedirs(d, exist_ok=True)
		path = os.path.join(d, "session-stats.jsonl")
		Path(path).write_text("")
		prov = Q.P.PROVIDERS[0]
		cfg = {"provider_quotas": {"budgets": {prov: {"weekly_token_budget": 1000}}}}
		measured = Q.probe_provider_quota(prov, state_dir=d, config=cfg)
		self.assertEqual((measured["status"], measured["remaining_pct"], measured["used_7d_tokens"]), ("ok", 100.0, 0))
		os.chmod(path, 0)
		try:
			if os.access(path, os.R_OK):
				self.skipTest("file permissions are not enforced for this user")
			unknown = Q.probe_provider_quota(prov, state_dir=d, config=cfg)
		finally:
			os.chmod(path, 0o600)
		self.assertEqual((unknown["status"], unknown["remaining_pct"]), ("unknown", None))
		self.assertIsNone(unknown["used_7d_tokens"])
		self.assertIsNone(unknown["used_24h_usd"])
		from smk.dashboard.api_panels import _quota_view
		self.assertTrue(unknown["budget_unmeasured"])
		label = _quota_view(dict(unknown, unknown_label=""))["label"]
		self.assertNotIn("no limit", label.lower())	# a budget exists, only the usage is unknown
		self.assertIn("usage unknown", label)
		self.assertEqual(_quota_view(dict(unknown, unknown_label="", budget_unmeasured=False))["label"], "no limit set")	# really no limit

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
