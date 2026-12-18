#!/usr/bin/env python3
"""Provider quota probes and Claude status-line allowance (real provider CLIs)."""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import itlib
from itlib import Skip, TMP, STATE, KIT, ROOT, run, spawn, kill, free_port, temp_project, env_for, master_mod, modules, wrap


def quota_check(provider):
	"""Probe one provider's quota for real; return the detail text or raise Skip/AssertionError."""
	P, PQ = modules()
	if not P.detect_provider_available(provider):
		raise Skip("%s CLI/config not found" % provider)
	q = PQ.probe_provider_quota(provider, state_dir=STATE, config=itlib.CONFIG, general_settings={}, force_refresh=True)
	assert isinstance(q, dict), "probe returned %r" % (q,)
	pct = q.get("remaining_pct")
	if q.get("status") == "login_required":
		assert pct is None and not q.get("windows") and not q.get("plan"), "login failure exposed a cached balance"
		assert q.get("detail"), "missing sign-in instructions"
		raise Skip(q["detail"])
	assert pct is None or 0 <= float(pct) <= 100, "remaining_pct out of range: %r" % pct
	if q.get("resets_at"):
		assert PQ._parse_iso_epoch(q["resets_at"]), "resets_at not parseable: %r" % q["resets_at"]
	assert q.get("status") in ("ok", "low", "exhausted", "unknown"), "status %r" % q.get("status")
	if (provider == "gpt" and pct is None and q["status"] == "unknown" and q.get("source") == "local-stats"
	        and not (q.get("windows") or q.get("plan") or q.get("has_override") or q.get("resets_at"))):
		raise Skip("no Codex account quota data available (requires a signed-in provider)")
	return "%s pct=%s window=%s source=%s" % (q["status"], pct, q.get("window") or "-", q.get("source"))


def _make_quota_check(provider, must_have_pct):
	"""Build the check function for PROVIDER; MUST_HAVE_PCT = a live probe exists, so a missing percentage is a FAIL."""
	def fn():
		"""Quota probe of one provider."""
		detail = quota_check(provider)
		if must_have_pct and "pct=None" in detail:
			if provider == "gpt" and not modules()[0].PC.find_program("codex", ("$PATH", "$PACKAGES")):
				raise Skip("Codex CLI unavailable for the live quota probe")
			raise AssertionError("installed provider reports no remaining percentage: " + detail)
		return detail
	fn.__name__ = "check_quota_" + provider
	return fn


def _register_quota_checks():
	"""Register one quota check per known provider."""
	P, _PQ = modules()
	for prov in P.PROVIDERS:
		if prov == "claude":
			continue	# covered by claude_allowance (status-line file)
		CHECKS.append(("quota_" + prov, wrap(_make_quota_check(prov, prov in ("gpt",)))))


def _c_claude_allowance():
	"""statusline.py (real script, sample JSON) writes the state file and provider_quota reads it as the Claude allowance."""
	sl = os.path.join(temp_project(), "session-master-kit", "statusline.py")
	if not os.path.isfile(sl):
		raise Skip("statusline.py missing")
	_P, PQ = modules()
	d = tempfile.mkdtemp(dir=TMP)
	now = time.time()
	doc = {"model": {"display_name": "Opus"}, "rate_limits": {"five_hour": {"used_percentage": 12.4, "resets_at": now + 3 * 3600},
	       "seven_day": {"used_percentage": 40, "resets_at": now + 5 * 86400}}}
	rc, out = run([sys.executable, "-I", sl], env=dict(os.environ, SESSION_MASTER_DIR=d), stdin=json.dumps(doc).encode())
	assert rc == 0 and "5h 12%" in out and "week 40%" in out, "statusline output %r" % out
	q = PQ.P.get_provider("claude")._probe_claude_usage(PQ, state_dir=d, config={})
	assert q and abs(q["remaining_pct"] - 60.0) < 0.1 and len(q["windows"]) == 2, "probe result %r" % (q,)
	assert PQ._parse_iso_epoch(q["resets_at"]), "resets_at not parseable"
	return "line %r, remaining %.0f%% (%s)" % (out.strip(), q["remaining_pct"], q["window"])


CHECKS = [("claude_allowance", wrap(_c_claude_allowance))]
_register_quota_checks()
