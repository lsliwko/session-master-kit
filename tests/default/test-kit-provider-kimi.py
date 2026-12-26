#!/usr/bin/env python3
"""Offline checks of Kimi Code detection, CLI options, stream JSON and plan allowance."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
P = tkit.load_path("test_kimi_providers", tkit.kit_path("providers", folder=ROOT / "session-master-kit"))
KIMI = P.get_provider("kimi")
Q = tkit.load_path("test_kimi_quota", tkit.kit_path("provider_quota", root=ROOT), register=True)
SESSION = "01HZY123456789ABCDEFGHJKMNP"
NOW = 1_800_000_000.0
USAGE = {"usages": {"limit_5h": {"used_ratio": 0.25, "reset_time": "2027-01-15T09:00:00Z"},
                    "limit_7d": {"used_ratio": "0.96", "reset_time": "2027-01-20T09:00:00Z"},
                    "limit_month_total": {"used_ratio": 0.5, "reset_time": "2027-02-01T00:00:00Z"},
                    "limit_month_code": {"used_ratio": 0.3}}, "ignored": "private-response-value"}


def stream(*rows):
	"""Encode the standalone JSON objects emitted by Kimi prompt mode."""
	return [json.dumps(row) + "\n" for row in rows]


class TestKimi(unittest.TestCase):
	"""The Kimi provider is detected, builds its agent command and reads its stream output."""

	def test_detection_and_model(self):
		"""Kimi is recognized from names, processes, models and environment, and its chosen model is read."""
		self.assertEqual(P.canonical_provider("kimi-code"), "kimi")
		self.assertEqual(P.canonical_provider("kimi.ai"), "kimi")
		self.assertEqual(P.detect_provider_cmd("node /opt/bin/kimi"), "kimi")
		self.assertIsNone(P.detect_provider_cmd("node /opt/server.js kimi"))
		self.assertEqual(P.infer_provider_from_model("kimi-code/k3"), "kimi")
		self.assertEqual(P.infer_provider_from_model("kimi-k2:free"), "ollama")
		with mock.patch.dict(os.environ, {"KIMI_CODE_SESSION_ID": SESSION}, clear=True):
			self.assertEqual(P.env_provider_hint(), "kimi")
			self.assertEqual(P.env_session_ids(None, "kimi")["session_id"], SESSION)
		with tempfile.TemporaryDirectory() as home:
			config = Path(home) / "config.toml"
			config.write_text('default_model = "kimi-code/k3"\n[providers.kimi]\napi_key = "secret"\n', encoding="utf-8")
			with mock.patch.dict(os.environ, {"KIMI_CODE_HOME": home}, clear=True):
				self.assertTrue(P.detect_provider_available("kimi", bins=()))
				self.assertEqual(KIMI.selected_model(), "kimi-code/k3")
				config.write_text('[providers.kimi]\ndefault_model = "other"\n', encoding="utf-8")
				self.assertEqual(KIMI.selected_model(), "")

	def test_command(self):
		"""The agent and resume commands are built, and options that would break them are refused."""
		args = KIMI.agent_command({}, "/repo", "/job", "/index", "/job/report.md", "default")
		self.assertEqual(args, ["kimi", "--output-format", "stream-json", "--add-dir", "/job", "--add-dir", "/index"])
		self.assertEqual(KIMI.agent_command({}, "/repo", "/job", "/index", "/job/report.md", "kimi-code/k3"), args + ["-m", "kimi-code/k3"])
		self.assertEqual(KIMI.agent_resume(args, SESSION, ""), args + ["-S", SESSION])
		self.assertEqual(KIMI.agent_extra(args, ["--skills-dir", "/skills", "--add-dir=/more"]), args + ["--skills-dir", "/skills", "--add-dir=/more"])
		for extra in (["--auto"], ["--continue"], ["-S", SESSION], ["--prompt=x"], ["--output-format=text"], ["--skills-dir"]):
			with self.subTest(extra=extra), self.assertRaises(ValueError):
				KIMI.agent_extra(args, extra)

	def test_stream_and_resume(self):
		"""The final report and session id are read from the stream, and damaged or foreign rows are refused."""
		rows = stream({"role": "meta", "type": "system.version", "version": "2.10.1"},
		              {"role": "assistant", "content": "Working", "tool_calls": [{"type": "function", "id": "call-1",
		               "function": {"name": "Bash", "arguments": '{"command":"ls"}'}}]},
		              {"role": "tool", "tool_call_id": "call-1", "content": "tool output"},
		              {"role": "assistant", "content": "Final report\n"},
		              {"role": "meta", "type": "session.resume_hint", "session_id": SESSION})
		self.assertEqual(KIMI._response(rows), ("Final report\n", SESSION))
		self.assertEqual(list(KIMI.agent_calls(rows)), [("Bash", {"command": "ls"})])
		self.assertIsNone(KIMI.agent_tokens(rows))
		with tempfile.TemporaryDirectory() as folder:
			work = Path(folder)
			self.assertEqual(KIMI.recover_session(work), {})
			(work / "kimi.log").write_text("".join(rows), encoding="utf-8")
			self.assertEqual(KIMI.recover_session(work), {"agent_id": SESSION})
		for bad in ("../other", "-other", 123, "", None, "other-id"):
			with self.subTest(bad=bad), self.assertRaises(ValueError):
				KIMI._response(rows + stream({"role": "meta", "type": "session.resume_hint", "session_id": bad}))
		with self.assertRaises(ValueError):
			KIMI._response(rows + ["{\n"])


class TestKimiQuota(unittest.TestCase):
	"""The Kimi quota is read with the saved credentials, cached, and reports failures safely."""

	def setUp(self):
		"""Make a Kimi home with config and credentials and fake the usage request."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.home = Path(folder.name)
		self.state = self.home / "state"
		self.state.mkdir()
		self.credentials = self.home / "credentials"
		self.credentials.mkdir()
		self.config = self.home / "config.toml"
		self.config.write_text('[providers."managed:kimi-code"]\nbase_url = "https://api.kimi.ai/coding/v1"\n'
		                       '[providers."managed:kimi-code".oauth]\nstorage = "file"\noauth_host = "https://auth.kimi.ai"\n', encoding="utf-8")
		self.token_file = self.credentials / "kimi-code-env-0e4f99c69cc27850.json"
		self.token = {"access_token": "test-access-token", "refresh_token": "test-refresh-token", "expires_at": NOW + 86400}
		self.token_file.write_text(json.dumps(self.token), encoding="utf-8")
		env = mock.patch.dict(os.environ, {"KIMI_CODE_HOME": str(self.home)}, clear=True)
		env.start()
		self.addCleanup(env.stop)
		http = mock.patch("urllib.request.build_opener")
		self.http = http.start().return_value.open
		self.addCleanup(http.stop)
		self.http.side_effect = lambda *a, **kw: io.BytesIO(json.dumps(USAGE).encode("utf-8"))
		self.addCleanup(Q.set_cache_only, False)
		self.provider = Q.P.get_provider("kimi")

	def probe(self, now=NOW, force=False):
		"""Probe the Kimi quota with the test state folder."""
		return Q.probe_provider_quota("kimi", state_dir=str(self.state), config={}, now=now, _stats={}, force_refresh=force)

	def test_regional_quota_and_cache(self):
		"""The quota of the regional endpoint is read, cached and stored without secrets."""
		q = self.probe()
		self.assertEqual((q["remaining_pct"], q["window"], q["status"], q["source"]), (4.0, "weekly", "exhausted", "kimi-code-usage"))
		self.assertEqual([(w["window"], w["remaining_pct"]) for w in q["windows"]], [("5h", 75.0), ("weekly", 4.0), ("monthly", 50.0)])
		self.assertEqual(q["resets_epoch"], Q._parse_iso_epoch(USAGE["usages"]["limit_7d"]["reset_time"]))
		request = self.http.call_args.args[0]
		self.assertEqual(request.full_url, "https://api.kimi.ai/coding/v1/usages")
		self.assertEqual(request.get_method(), "GET")
		self.assertEqual(request.get_header("Authorization"), "Bearer test-access-token")
		self.assertNotIn("Authorization", request.headers)
		self.assertEqual(self.http.call_args.kwargs["timeout"], 5)
		cache = (self.state / self.provider.QUOTA_CACHE[0]).read_text(encoding="utf-8")
		for private in ("test-access-token", "test-refresh-token", "private-response-value"):
			self.assertNotIn(private, cache + json.dumps(q))
		self.assertEqual(json.loads(self.token_file.read_text(encoding="utf-8")), self.token)
		self.assertEqual(self.probe(now=NOW + 10)["remaining_pct"], 4.0)
		self.assertEqual(self.http.call_count, 1)
		Q.set_cache_only(True)
		self.assertEqual(self.probe(now=NOW + 310, force=True)["remaining_pct"], 4.0)
		self.assertEqual(self.http.call_count, 1)
		Q.set_cache_only(False)
		self.probe(now=NOW + 310)
		self.assertEqual(self.http.call_count, 2)
		self.probe(now=NOW + 311, force=True)
		self.assertEqual(self.http.call_count, 3)

	def test_the_call_brings_its_own_imports(self):
		"""In an interpreter that has loaded no network module: the request is made and ends at a proxy port nothing listens on."""
		code = ("import sys\n"
		        "sys.path.insert(0, sys.argv[1])\n"
		        "import kit\n"
		        "kimi = kit.load_path('p', kit.kit_path('providers', folder=sys.argv[2])).get_provider('kimi')\n"
		        "assert 'urllib.request' not in sys.modules\n"
		        "print(kimi._request_quota(None, float(sys.argv[3])))\n")
		env = dict(os.environ, https_proxy="http://127.0.0.1:1", SYSTEMROOT=os.environ.get("SYSTEMROOT", ""),
		           SMK_TEST_ISOLATED=str(self.home))	# a fixture child: tests/kit.py keeps this environment
		done = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT / "tests"), str(ROOT / "session-master-kit"), str(NOW)],
		                      env=env, capture_output=True, text=True, timeout=60)
		self.assertEqual((done.returncode, done.stdout.strip()), (0, "(None, [])"), done.stderr)

	def test_missing_expired_and_rejected_credentials(self):
		"""Missing, expired or rejected credentials ask for a login and leak nothing."""
		self.token_file.unlink()
		q = self.probe()
		self.assertEqual((q["status"], q["remaining_pct"]), ("login_required", None))
		self.assertIn("kimi login", q["detail"])
		self.token_file.write_text(json.dumps(dict(self.token, expires_at=NOW - 1)), encoding="utf-8")
		self.assertEqual(self.probe(force=True)["status"], "login_required")
		self.http.assert_not_called()
		self.token_file.write_text(json.dumps(self.token), encoding="utf-8")
		for code in (401, 403):
			self.http.side_effect = urllib.error.HTTPError("https://api.kimi.ai/coding/v1/usages", code, "private-error", {}, io.BytesIO(b"private-response"))
			q = self.probe(force=True)
			self.assertEqual(q["status"], "login_required")
			self.assertNotIn("private-", json.dumps(q))
		self.http.side_effect = lambda *a, **kw: io.BytesIO(json.dumps(USAGE).encode("utf-8"))
		self.assertEqual(self.probe(force=True)["status"], "exhausted")
		self.assertFalse(Q.login_warning(str(self.state), "kimi"))

	def test_malformed_responses_and_reset(self):
		"""Unreadable answers and failed requests give no false quota, and a passed reset is fetched again."""
		for data in ({}, {"usages": []}, {"usages": {"limit_5h": {"used_ratio": True}, "limit_7d": {"used_ratio": "nan"},
		             "limit_month_total": {"used_ratio": 0.2, "reset_time": "invalid"}}}):
			self.assertEqual(self.provider._parse_quota(Q, data, NOW), (None, []))
		reset = NOW + 30
		payload = {"usages": {"limit_5h": {"used_ratio": 1.1, "reset_time": str(reset)}, "limit_7d": {"used_ratio": 0.2}}}
		self.http.side_effect = lambda *a, **kw: io.BytesIO(json.dumps(payload).encode("utf-8"))
		self.assertEqual(self.probe()["remaining_pct"], 0.0)
		Q.set_cache_only(True)
		self.assertIsNone(self.probe(now=reset + 1)["remaining_pct"])
		Q.set_cache_only(False)
		self.assertEqual(self.probe(now=reset + 1)["remaining_pct"], 80.0)
		self.assertEqual(self.http.call_count, 2)
		self.http.side_effect = TimeoutError("private-error")
		self.assertEqual(self.probe(force=True)["status"], "unknown")
		self.http.side_effect = lambda *a, **kw: io.BytesIO(b"invalid json")
		self.assertEqual(self.probe(force=True)["status"], "unknown")

	def test_default_endpoint_and_custom_endpoint(self):
		"""The default endpoint is used without a config, and an untrusted custom one is not called."""
		self.config.unlink()
		(self.credentials / "kimi-code.json").write_text(json.dumps(self.token), encoding="utf-8")
		Q.set_cache_only(True)
		self.assertEqual(self.probe()["status"], "unknown")
		self.http.assert_not_called()
		Q.set_cache_only(False)
		self.probe()
		self.assertEqual(self.http.call_args.args[0].full_url, "https://api.kimi.com/coding/v1/usages")
		with mock.patch.dict(os.environ, {"KIMI_CODE_BASE_URL": "https://example.invalid"}):
			self.assertEqual(self.probe(force=True)["status"], "unknown")
		self.assertEqual(self.http.call_count, 1)


if __name__ == "__main__":
	unittest.main(verbosity=2)
