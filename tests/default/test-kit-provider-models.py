#!/usr/bin/env python3
"""Offline regression tests for verified provider model discovery."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load(name, path):
	"""Import the kit module from its file and return it."""
	return tkit.load_path(name, os.path.join(ROOT, path))


P = _load("provider_models_test", "session-master-kit/providers/__init__.py")
D = _load("dashboard_models_test", "session-master-kit/dashboard.py")


class _Response:
	"""Minimal urlopen response returning a JSON payload."""
	status = 200

	def __init__(self, payload):
		"""Keep the PAYLOAD."""
		self.payload = payload

	def __enter__(self):
		"""Return the response as the context."""
		return self

	def __exit__(self, *_args):
		"""Do not swallow exceptions."""
		return False

	def read(self):
		"""Return the payload as JSON bytes."""
		return json.dumps(self.payload).encode("utf-8")


def test_ollama_env_override_and_legacy_list():
	"""Check: ollama env override and legacy list."""
	with mock.patch.dict(os.environ, {"SESSION_MASTER_OLLAMA_MODELS": " qwen:latest, ,llama3,qwen:latest"}, clear=False):
		assert P.probe_ollama_models() == ("available", ["qwen:latest", "llama3"])
		assert P.detect_ollama_models() == ["qwen:latest", "llama3"]
	with mock.patch.dict(os.environ, {"SESSION_MASTER_OLLAMA_MODELS": "  , "}, clear=False):
		assert P.probe_ollama_models() == ("empty", [])


def test_ollama_metadata_probe_statuses_and_timeout_bound():
	"""Check: ollama metadata probe statuses and timeout bound."""
	with mock.patch.dict(os.environ, {"OLLAMA_HOST": "localhost:11434"}, clear=True):
		with mock.patch.object(urllib.request, "urlopen", return_value=_Response({"models": [{"name": "qwen:latest"}, {"model": "llama3"}]})) as urlopen:
			assert P.probe_ollama_models(timeout=30) == ("available", ["qwen:latest", "llama3"])
			assert urlopen.call_args.args[0].full_url == "http://localhost:11434/api/tags"
			assert urlopen.call_args.kwargs["timeout"] == 2.0
		with mock.patch.object(urllib.request, "urlopen", return_value=_Response({"models": []})):
			assert P.probe_ollama_models() == ("empty", [])
		with mock.patch.object(urllib.request, "urlopen", return_value=_Response({"models": "bad"})):
			assert P.probe_ollama_models() == ("unavailable", [])
		with mock.patch.object(urllib.request, "urlopen", return_value=_Response({"models": [None]})):
			assert P.probe_ollama_models() == ("unavailable", [])
		with mock.patch.object(urllib.request, "urlopen", return_value=_Response({"models": [{"name": 123}]})):
			assert P.probe_ollama_models() == ("unavailable", [])
		with mock.patch.object(urllib.request, "urlopen", side_effect=TimeoutError()):
			assert P.probe_ollama_models() == ("unavailable", [])


def test_dashboard_provider_catalog_filters_and_messages():
	"""Check: dashboard provider catalog filters and messages."""
	original = (D.M.CONFIG, D.M.STATE, D.PQ, D.MQ)
	try:
		D.M.CONFIG = {"model_tiers": {"ollama": {"mid": "configured-only"}}}
		D.M.STATE = tempfile.gettempdir()
		D.PQ = mock.Mock(spec=["probe_all_providers", "resolve_thresholds"])
		D.PQ.resolve_thresholds.return_value = {}
		D.PQ.probe_all_providers.return_value = {}
		D.MQ = None
		with mock.patch.object(D.M, "read_lock", return_value={"provider": "ollama"}), \
			mock.patch.object(D.P.get_provider("gpt"), "_probe_codex_models", return_value=["gpt-6.3-astra"]) as codex_models, \
			mock.patch.object(D.P, "probe_ollama_models", return_value=("available", ["installed:latest"])), \
			mock.patch.object(D, "_general_settings_path", return_value=os.path.join(tempfile.gettempdir(), "missing-general-settings.json")), \
			mock.patch.object(D, "_detect_provider_available", return_value=False):
			catalog = D._read_general_settings()["providers_catalog"]
			local = next(row for row in catalog if row["id"] == "ollama")
			assert local["models"] == ["installed:latest"]
			assert "configured-only" not in local["models"]
			hosted = next(row for row in catalog if row["id"] == "cursor")
			assert hosted["models_detail"] == [] and hosted["models"] == []
			gpt = next(row for row in catalog if row["id"] == "gpt")
			assert gpt["available_models"] == ["gpt-6.3-astra"] and "gpt-6.3-astra" in D._render_provider_model_availability(gpt)
			for names, label in (([], "no models listed"), (None, "probe unavailable")):
				codex_models.return_value = names
				gpt = next(row for row in D._read_general_settings()["providers_catalog"] if row["id"] == "gpt")
				assert label in D._render_provider_model_availability(gpt)
			D.P.probe_ollama_models.return_value = ("unavailable", [])
			assert any("probe unavailable" in w for w in D._read_general_settings()["quota_warnings"])
			D.P.probe_ollama_models.return_value = ("empty", [])
			assert any("No local models" in w for w in D._read_general_settings()["quota_warnings"])
			assert D._render_provider_model_availability(local, D.html.escape).find("installed:latest") >= 0
			assert "No models installed" in D._render_provider_model_availability({"is_local": True, "model_discovery": "empty", "models_detail": []})
			assert "probe unavailable" in D._render_provider_model_availability({"is_local": True, "model_discovery": "unavailable", "models_detail": []})
			assert "availability not verified" in D._render_provider_model_availability({"is_local": False, "models": ["unverified-tier"], "models_detail": [], "model_discovery": "unsupported"})
			assert "unverified-tier" not in D._render_provider_model_availability({"is_local": False, "models": ["unverified-tier"], "models_detail": [], "model_discovery": "unsupported"})
			hosted_html = D._render_provider_model_availability(hosted)
			for m in ("sonnet", "cursor-fast", "opus"):
				assert m in hosted_html, hosted_html
			assert "Built-in tier map" in hosted_html and "not verified" in hosted_html
			codex_models.return_value = None
			gpt = next(row for row in D._read_general_settings()["providers_catalog"] if row["id"] == "gpt")
			gpt_html = D._render_provider_model_availability(gpt)
			assert "gpt-6.2-sol" in gpt_html and "Codex model probe unavailable" in gpt_html
			gem = next(row for row in D._read_general_settings()["providers_catalog"] if row["id"] == "gemini")
			assert "flash" in D._render_provider_model_availability(gem)
			assert "no model list source" in D._render_provider_model_availability({"is_local": False, "models_detail": []})
			assert "legacy-model" not in D._render_provider_model_availability({"models": ["legacy-model"]})
			assert "missing" not in D._render_provider_model_availability({"is_local": True, "models_detail": [{"name": "missing", "available": False}]})
	finally:
		D.M.CONFIG, D.M.STATE, D.PQ, D.MQ = original


def test_provider_task_defaults():
	"""Check: provider task defaults."""
	config = {"report": {"activities_add": [{"name": "audit"}]}, "general_settings": {
		"provider_rules": {"gpt": {"activities": ["review"], "complexity": "low", "instructions": "Keep me"}}}}
	with tempfile.TemporaryDirectory() as tmp, mock.patch.object(D.M, "STATE", tmp), \
		mock.patch.object(D.M, "CONFIG", config), mock.patch.object(D.M, "read_lock", return_value={"provider": "gpt"}), \
		mock.patch.object(D, "MQ", None), mock.patch.object(D, "PQ", None), \
		mock.patch.object(D.P, "probe_ollama_models", return_value=("empty", [])), \
		mock.patch.object(D, "_detect_provider_available", return_value=False):
		settings = D._read_general_settings()
		assert "activities_catalog" not in settings
		assert all("activities" not in pc for pc in settings["providers_catalog"])
		defaults = settings["default_provider_rules"]
		assert defaults["gpt"]["instructions"] == "Most suitable for terminal tasks, GitHub PRs, focused coding, graphics creation, session master with native fresh agents"
		assert defaults["claude"]["instructions"] == "Most suitable for complex architecture and multi-file refactors"
		assert defaults["gemini"]["instructions"] == "Most suitable for session master, huge context reads, GCP stacks"
		assert len(defaults) == 12 and set(defaults) == set(D.P.PROVIDERS)
		for pid, rule in defaults.items():
			assert "activities" not in rule
			assert rule["complexity"] == {"claude": "very_high", "gemini": "very_high", "ollama": "very_low", "gpt": "high"}.get(pid, "medium")
		ok, result = D._save_general_settings(apply_default_rules=["gpt", "gemini"])
		assert ok and result["general_settings"]["enabled_providers"] == ["gpt"]
		rules = result["general_settings"]["provider_rules"]
		assert rules["gpt"] == {"complexity": "low", "instructions": "Keep me"}
		with open(D._general_settings_path(), encoding="utf-8") as f:
			assert json.load(f)["provider_rules"]["gpt"]["activities"] == ["review"]
		assert rules["gemini"] == defaults["gemini"]
		ok, result = D._save_general_settings(enabled_providers=["gpt", "claude", "ollama"], apply_default_rules=True)
		assert ok and result["general_settings"]["enabled_providers"] == ["gpt", "claude", "ollama"]
		saved = D._read_general_settings()["provider_rules"]
		assert saved["gpt"] == rules["gpt"]
		for pid in ("claude", "gemini", "ollama"):
			assert saved[pid] == defaults[pid]


def test_task_model_override_requires_installed_local_model():
	"""Check: task model override requires installed local model."""
	original_detect = D.P.probe_ollama_models
	original_run = D.subprocess.run
	try:
		D.subprocess.run = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("invalid model must be rejected before task submission"))
		D.P.probe_ollama_models = lambda: ("unavailable", [])
		ok, result = D._add_task("test", provider="ollama", model="missing")
		assert not ok and "probe unavailable" in result["error"]
		D.P.probe_ollama_models = lambda: ("available", ["installed:latest"])
		ok, result = D._add_task("test", provider="ollama", model="missing")
		assert not ok and "not installed" in result["error"]

		calls = []
		D.subprocess.run = lambda *args, **kwargs: calls.append(args[0]) or type("Proc", (), {"returncode": 0, "stdout": "Added T987", "stderr": ""})()
		ok, result = D._add_task("test", provider="ollama", model="installed")
		assert ok and result["model_override"] == "installed"
		add, = [cmd for cmd in calls if "t-add" in cmd]
		assert add[add.index("--pref-model") + 1] == "installed"
		assert add[add.index("--pref-provider") + 1] == "ollama"
	finally:
		D.P.probe_ollama_models = original_detect
		D.subprocess.run = original_run


def test_codex_catalog_pages_and_failures():
	"""Check: codex catalog pages and failures."""
	requests = []
	pages = iter([{"data": [{"model": "a"}, {"model": "private", "hidden": True}], "nextCursor": "p2"},
	              {"data": [{"id": "b"}, {"model": "a"}], "nextCursor": None}])
	assert D.P.get_provider("gpt")._codex_visible_models(requests.append, lambda *_: {"result": next(pages)}, 1) == ["a", "b"]
	assert requests[0]["method"] == "model/list" and requests[0]["params"]["includeHidden"] is False
	assert requests[1]["params"]["cursor"] == "p2"
	for page, expected in (({"data": []}, []), ({"data": [None]}, None), ({"data": [{"model": 12}]}, None),
	                       ({"data": [], "nextCursor": "repeated"}, None), (None, None)):
		assert D.P.get_provider("gpt")._codex_visible_models(requests.append, lambda *_: {"result": page}, 1) == expected


def test_codex_metadata_transport_and_cache():
	# Simulate the line-oriented server, including one rejected catalog request.
	"""Check: codex metadata transport and cache."""
	def server(*_args, **_kwargs):
		"""Fake Popen for a stdio server that answers with the prepared replies."""
		proc = mock.Mock()
		proc.stdout = io.StringIO("\n".join(json.dumps(message) for message in replies))
		return proc

	replies = [{"id": 1, "result": {}}, {"id": 3, "error": {"code": -32601}}]
	gpt = D.P.get_provider("gpt")
	with mock.patch.object(shutil, "which", return_value="fixture"), \
		mock.patch.object(subprocess, "Popen", side_effect=server) as popen, \
		mock.patch.object(gpt, "_CODEX_MODELS_CACHE", None), \
		mock.patch.object(time, "monotonic", return_value=0) as clock:
		assert gpt._probe_codex_models() is None
		replies[1] = {"id": 2, "result": {"rateLimits": {"primary": {"usedPercent": 20}}}}
		assert gpt._request_codex_rate_limits("fixture") == replies[1]["result"]
		replies[1] = {"id": 3, "result": {"data": [{"model": "visible"}]}}
		clock.return_value = 16
		assert gpt._probe_codex_models() == ["visible"]
		assert gpt._probe_codex_models() == ["visible"]
		assert popen.call_count == 3

	# An early EOF reaches the caller after the reader closes its pipe.
	with mock.patch.object(subprocess, "Popen") as popen:
		popen.return_value.stdout = io.StringIO()
		assert gpt._request_codex_rate_limits("fixture") is None
		assert popen.return_value.stdout.closed


if __name__ == "__main__":
	test_ollama_env_override_and_legacy_list()
	test_ollama_metadata_probe_statuses_and_timeout_bound()
	test_dashboard_provider_catalog_filters_and_messages()
	test_provider_task_defaults()
	test_task_model_override_requires_installed_local_model()
	test_codex_catalog_pages_and_failures()
	test_codex_metadata_transport_and_cache()
	print("ALL provider model availability and task defaults tests PASSED (7/7)")
