#!/usr/bin/env python3
"""Offline regression tests for the Session Master host telemetry plugin."""

import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from types import MappingProxyType
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")
PLUGIN_PATH = tkit.kit_path("plugins/host_telemetry.py", folder=KIT)
if not os.path.exists(PLUGIN_PATH):
	# The portable distribution ships optional plugins as examples. Exercise an isolated installation.
	example = os.path.join(ROOT, "examples", "plugins", "host_telemetry.py")
	_install = tempfile.TemporaryDirectory()
	ROOT = _install.name
	previous_kit = KIT
	KIT = os.path.join(ROOT, "session-master-kit")
	shutil.copytree(previous_kit, KIT, ignore=shutil.ignore_patterns("session-master-config.json", ".state", "plugins", "briefs", "__pycache__"))
	PLUGIN_PATH = tkit.kit_path("plugins/host_telemetry.py", folder=KIT)
	os.makedirs(os.path.dirname(PLUGIN_PATH))
	shutil.copyfile(example, PLUGIN_PATH)
_prev = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
	T = tkit.load_path("host_telemetry_test_mod", PLUGIN_PATH)
finally:
	sys.dont_write_bytecode = _prev


def _clean_env():
	"""Return the environment variable names that influence provider detection."""
	names = {"SESSION_MASTER_PROVIDER", "SESSION_MASTER_SESSION_ID", "SESSION_MASTER_HOST_ID", "HOST_ID", "SESSION_MASTER_DIR",
	         "CODEX_THREAD_ID", "SESSION_MASTER_HEALTH_SAMPLES",
	         "SMK_HOST_TELEMETRY_CACHE_DIR",
	         "SESSION_MASTER_PID", "CLAUDE_SESSION_PID", "GEMINI_SESSION_PID", "CODEX_SESSION_PID", "OPENAI_SESSION_PID"}
	for provider in T.P.PROVIDERS:
		for name in (T.P.PROVIDER_METADATA.get(provider) or {}).get("envs") or ():
			if name.endswith(("_SESSION_ID", "_THREAD_ID", "_CONVERSATION_ID", "_TASK_ID")):
				names.add(name)
	return names


class clean_provider_env:
	"""Context manager that removes the provider environment variables and restores them on exit."""
	def __init__(self):
		"""Start with nothing saved."""
		self.saved = {}

	def __enter__(self):
		"""Remove the provider environment variables, remembering their values."""
		for name in _clean_env():
			self.saved[name] = os.environ.pop(name, None)
		return self

	def __exit__(self, _type, _value, _traceback):
		"""Restore the saved environment variables."""
		for name, value in self.saved.items():
			if value is not None:
				os.environ[name] = value


def test_generic_fallback_install_and_run_ids():
	"""Check: generic fallback install and run ids."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		first = T._append_record(tmp, "kit_observation", "session-master/explicit record command", now=time.time(), run_id="run-one")
		second = T._append_record(tmp, "kit_observation", "session-master/explicit record command", now=time.time() + 1, run_id="run-two")
		assert first["installation_id"] == second["installation_id"]
		assert first["run_id"] == "run-one" and second["run_id"] == "run-two"
		assert first["timestamp"].endswith("Z") and first["signal_source"]
		assert first["provider"]["status"] == "unavailable"
		assert first["identity"]["host_id"]["status"] == "unavailable"
		assert first["identity"]["session_id"]["status"] == "unavailable"
		assert first["availability"]["termination_cause"] == {
			"status": "unavailable", "value": "unknown", "source": "no observed termination-cause field",
		}
		assert first["availability"]["observer_process_uptime"]["status"] in ("observed", "unavailable")
		assert first["availability"]["cpu_snapshot"]["status"] == "unavailable"
		assert first["availability"]["memory_snapshot"]["status"] == "unavailable"
		if os.name != "nt":
			assert stat.S_IMODE(os.stat(tmp).st_mode) == 0o700
			assert stat.S_IMODE(os.stat(T._db_path(tmp)).st_mode) == 0o600
			for suffix in ("-wal", "-shm"):
				path = T._db_path(tmp) + suffix
				if os.path.exists(path):
					assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
		view = T.audit(tmp)
		assert len(view["recent"]) == 2 and view["signal_availability"]["termination_cause"]["value"] == "unknown"


def test_shared_project_state_resolution():
	"""Two project folders sharing one configured state folder resolve to the same telemetry store."""
	with clean_provider_env():
		os.environ["SESSION_MASTER_DIR"] = os.path.join(os.path.sep, "provider-local-state")
		assert T._store_dir(ROOT) == os.path.join(ROOT, "session-master-kit", ".state", "host-telemetry")
		with tempfile.TemporaryDirectory() as tmp:
			kit = os.path.join(tmp, "session-master-kit")
			os.makedirs(kit)
			with open(os.path.join(kit, "session-master-config.json"), "w", encoding="utf-8") as f:
				json.dump({"state_dir": "runtime/shared-state"}, f)
			assert T._store_dir(tmp) == os.path.join(tmp, "runtime", "shared-state", "host-telemetry")


def test_generic_fallback_for_all_supported_providers():
	"""Check: generic fallback for all supported providers."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		for provider in T.P.PROVIDERS:
			os.environ["SESSION_MASTER_PROVIDER"] = provider
			os.environ["SESSION_MASTER_SESSION_ID"] = "opaque-" + provider
			row = T._append_record(tmp, "kit_observation", "session-master/explicit record command", run_id="run-" + provider)
			assert row["provider"]["value"] == provider
			assert row["provider"]["status"] == "observed"
			assert row["identity"]["session_id"]["status"] == "observed"
			assert row["installation_id"] and row["run_id"] == "run-" + provider
			os.environ.pop("SESSION_MASTER_SESSION_ID", None)
		assert len(T._records(tmp, 100)) == len(T.P.PROVIDERS)


def test_master_claim_age_and_last_seen_throttle():
	"""Check: master claim age and last seen throttle."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		T._on_master_claim({"fence_token": 7, "pid": 1234}, tmp)
		claim = T._records(tmp)[0]
		assert claim["event"] == "master_claim"
		assert "pid" not in claim and claim["signal_value"] == {"fence_token": 7}
		assert claim["availability"]["age_since_latest_master_claim"]["status"] == "observed"
		assert claim["availability"]["age_since_latest_master_claim"]["value_seconds"] >= 0
		assert claim["availability"]["age_since_latest_master_claim"]["fence_token"] == 7
		now = time.time() + 10
		first = T._append_record(tmp, "last_seen", "provider PostToolUse hook", run_id="run-heartbeat", now=now, throttle_key="test-session")
		second = T._append_record(tmp, "last_seen", "provider PostToolUse hook", run_id="run-heartbeat", now=now + 30, throttle_key="test-session")
		third = T._append_record(tmp, "last_seen", "provider PostToolUse hook", run_id="run-heartbeat", now=now + 61, throttle_key="test-session")
		assert first is not None and second is None and third is not None


def test_retention_cap():
	"""Check: retention cap."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		original = T.MAX_EVENTS
		T.MAX_EVENTS = 3
		try:
			base = time.time()
			for n in range(5):
				T._append_record(tmp, "kit_observation", "test", run_id="run-%d" % n, now=base + n)
			rows = T._records(tmp, 20)
			assert len(rows) == 3 and rows[0]["run_id"] == "run-4"
		finally:
			T.MAX_EVENTS = original


def test_provider_identity_resume_and_adapter_signal():
	"""Check: provider identity resume and adapter signal."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		os.environ["SESSION_MASTER_PROVIDER"] = "cursor"
		os.environ["CURSOR_SESSION_ID"] = "session-cursor-test"
		resume = T._hook_signal("session_start", {"source": "resume", "prompt": "must not persist"}, None)
		assert resume["name"] == "session_resume" and resume["value"]["hook_source"] == "resume"

		class FakeAdapter(T.TelemetryAdapter):
			"""Telemetry adapter that reports a fixed host identity and a lifecycle signal."""
			def host_identity(self):
				"""Return a fixed host identity."""
				return {"id": "host-opaque-value", "source": "fake host identity capability"}

			def lifecycle_signal(self, event, _payload):
				"""Return the lifecycle signal this adapter reports for EVENT."""
				if event == "session_end":
					return {"name": "session_suspend", "status": "observed", "source": "ignored"}
				return None

		adapter = FakeAdapter()
		T.register_provider_adapter("cursor", adapter)
		try:
			T._on_session_event("session_end", {"reason": "private termination details"}, tmp)
			row = T._records(tmp)[0]
			assert row["provider"]["value"] == "cursor"
			assert row["identity"]["session_id"]["status"] == "observed"
			assert row["identity"]["session_id"]["value"].startswith("sha256:")
			assert row["identity"]["host_id"]["status"] == "observed"
			assert row["identity"]["host_id"]["value"].startswith("sha256:")
			assert row["event"] == "session_suspend"
			assert row["availability"]["session_suspend"]["status"] == "observed"
			serialized = json.dumps(row)
			assert "host-opaque-value" not in serialized
			assert "session-cursor-test" not in serialized
			assert "private termination details" not in serialized
		finally:
			T._PROVIDER_ADAPTERS.pop("cursor", None)


def test_unknown_termination_cause_and_missing_host():
	"""Check: unknown termination cause and missing host."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		T._on_session_event("session_end", {"reason": "unrecognized host-specific text"}, tmp)
		row = T._records(tmp)[0]
		assert row["event"] == "session_end" and row["signal_status"] == "observed"
		assert row["availability"]["session_exit"]["status"] == "observed"
		assert row["availability"]["termination_cause"]["value"] == "unknown"
		assert row["availability"]["termination_cause"]["status"] == "unavailable"
		assert row["identity"]["host_id"]["value"] is None
		assert row["identity"]["host_id"]["status"] == "unavailable"
		assert "unrecognized host-specific text" not in json.dumps(row)


def test_adapter_unavailable_status_is_preserved():
	"""Check: adapter unavailable status is preserved."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		class UnavailableAdapter(T.TelemetryAdapter):
			"""Telemetry adapter whose lifecycle signal is unavailable."""
			def lifecycle_signal(self, event, _payload):
				"""Return the lifecycle signal this adapter reports for EVENT."""
				if event == "session_end":
					return {"name": "session_end", "status": "unavailable"}
				return None

		adapter = UnavailableAdapter()
		signal = T._hook_signal("session_end", {}, adapter)
		row = T._append_record(tmp, signal["name"], signal["source"], adapter=adapter, signal_status=signal["status"])
		assert row["signal_status"] == "unavailable"
		assert row["availability"]["session_exit"]["status"] == "unavailable"


def test_readonly_events_and_scoped_history():
	"""Check: readonly events and scoped history."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		os.environ.update(CODEX_SESSION_ID="private-root", CODEX_THREAD_ID="private-a", HOST_ID="private-host")
		T._on_master_claim(MappingProxyType({"fence_token": 42}), tmp)
		T._on_session_event("session_start", MappingProxyType({"source": "resume"}), tmp)
		T._on_post_tool("", {}, {}, tmp)
		T._on_post_tool("", {}, {}, tmp)
		first = T.audit(tmp)
		assert len(first["recent"]) == 3
		assert first["recent"][-1]["signal_value"] == {"fence_token": 42}
		assert first["signal_availability"]["session_resume"]["status"] == "observed"
		assert "private-" not in json.dumps(first)
		for key, value in (("CODEX_THREAD_ID", "private-b"), ("HOST_ID", "private-other"), ("CODEX_SESSION_ID", "private-second")):
			T._on_session_event("session_start", {"source": "resume"}, tmp)
			os.environ[key] = value
			T._on_post_tool("", {}, {}, tmp)
			view = T.audit(tmp)
			assert view["latest"]["event"] == "last_seen"
			assert view["signal_availability"]["session_resume"]["status"] == "unavailable"
		T._on_master_claim({}, tmp)
		assert "fence_token" not in T.audit(tmp)["signal_availability"]["age_since_latest_master_claim"]


def test_real_hook_dispatch_and_privacy():
	"""Check: real hook dispatch and privacy."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		env = dict(os.environ, SMK_HOST_TELEMETRY_CACHE_DIR=tmp)
		for cmd, event in (("session-hook", {"hook_event_name": "SessionStart", "source": "resume"}),
		                   ("event-hook", {"hook_event_name": "SessionEnd", "reason": "timeout"})):
			event.update(session_id="opaque-id", prompt="sensitive", code="sensitive")
			subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT), cmd], cwd=ROOT,
			               env=env, input=json.dumps(event), capture_output=True, text=True, timeout=20, check=True)
		view = T.audit(tmp)
		assert [r["event"] for r in view["recent"]] == ["session_end", "session_resume"]
		assert view["signal_availability"]["termination_cause"]["value"] == "timeout"
		assert view["signal_availability"]["session_resume"]["last_observed_at"]
		assert "opaque-id" not in json.dumps(view) and "sensitive" not in json.dumps(view)


def test_windows_long_uptime():
	"""Check: windows long uptime."""
	import ctypes
	with mock.patch.object(T.P.PC, "PLATFORM", "win32"), mock.patch.object(ctypes, "windll", create=True) as dll:
		ticks = dll.kernel32.GetTickCount64
		ticks.return_value = 60 * 86400 * 1000
		assert T._host_uptime()["value_seconds"] == 60 * 86400
		assert ticks.restype == ctypes.c_uint64


def test_opt_in_numeric_health_only():
	"""Check: opt in numeric health only."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env(), mock.patch.object(T.os, "name", "posix"):
		assert T._health_sample(os.getpid()) is None
		os.environ["SESSION_MASTER_HEALTH_SAMPLES"] = "1"
		try:
			got = T._health_sample(os.getpid())
			if platform.system() in ("Linux", "Darwin"):
				assert got is not None and got[0] >= 0.0 and got[1] > 0
			else:
				assert got is None
			assert T._health_sample(0) is None
		finally:
			os.environ.pop("SESSION_MASTER_HEALTH_SAMPLES", None)
		with mock.patch.object(T, "_health_sample", return_value=(0.0, 1024)) as sample:
			T._on_master_claim(MappingProxyType({"pid": 123, "fence_token": 1}), tmp)
			sample.assert_called_once_with(123)
			rec = T.audit(tmp)["latest"]
			assert rec["availability"]["cpu_snapshot"]["value"] == 0.0
			assert rec["availability"]["memory_snapshot"]["value_bytes"] == 1024


def test_cli_registration_and_record_command():
	"""Check: cli registration and record command."""
	with tempfile.TemporaryDirectory() as tmp, clean_provider_env():
		env = dict(os.environ)
		env["SMK_HOST_TELEMETRY_CACHE_DIR"] = tmp
		result = subprocess.run(
			[sys.executable, "-I", tkit.kit_path("master", folder=KIT), "host-telemetry", "record"],
			cwd=ROOT, env=env, capture_output=True, text=True, timeout=20, check=True,
		)
		assert "recorded" in result.stdout
		assert len(T._records(tmp)) == 1
		audit = subprocess.run(
			[sys.executable, "-I", tkit.kit_path("master", folder=KIT), "host-telemetry", "--json"],
			cwd=ROOT, env=env, capture_output=True, text=True, timeout=20, check=True,
		)
		view = json.loads(audit.stdout)
		assert view["latest"]["event"] == "kit_observation"
		assert view["signal_availability"]["termination_cause"]["value"] == "unknown"


if __name__ == "__main__":
	tests = (
		test_generic_fallback_install_and_run_ids,
		test_shared_project_state_resolution,
		test_generic_fallback_for_all_supported_providers,
		test_master_claim_age_and_last_seen_throttle,
		test_retention_cap,
		test_provider_identity_resume_and_adapter_signal,
		test_unknown_termination_cause_and_missing_host,
		test_adapter_unavailable_status_is_preserved,
		test_readonly_events_and_scoped_history,
		test_real_hook_dispatch_and_privacy,
		test_windows_long_uptime,
		test_opt_in_numeric_health_only,
		test_cli_registration_and_record_command,
	)
	for test in tests:
		test()
	print("ALL host_telemetry tests PASSED (%d/%d)" % (len(tests), len(tests)))
