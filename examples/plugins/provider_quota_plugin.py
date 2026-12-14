#!/usr/bin/env python3
"""session-master-kit plugin: provider token/quota availability check before cross-provider delegation.

Exposes:
  python3 -I session-master-kit/master.py quota status [--json]
  python3 -I session-master-kit/master.py quota check <provider> [--json]
  python3 -I session-master-kit/master.py quota set <provider> --remaining-pct N [--window weekly|daily|5h] [--resets-at ISO] [--note TEXT]
  python3 -I session-master-kit/master.py quota clear <provider>

Also prints low/exhausted warnings in `status-all` and adds `brief_pitfalls` warnings for sub-agents.
"""
import importlib.util
import json
import os
import sys

PLUGIN_API = 1
PLUGIN_NAME = "provider_quota"
PLUGIN_VERSION = "1.0.0"


def _load_pq(kit_dir):
	"""Import provider_quota.py from KIT_DIR."""
	path = os.path.join(kit_dir, "provider_quota.py")
	if not os.path.isfile(path):
		return None
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = importlib.util.spec_from_file_location("smk_plugin_provider_quota_mod", path)
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	except Exception:
		return None
	finally:
		sys.dont_write_bytecode = prev


def register(api):
	"""Plugin entry point: register the `quota` command and append provider quota warnings to agent briefs.

	Does nothing when the provider_quota module cannot be loaded.
	"""
	kit_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	pq = _load_pq(kit_dir)
	if pq is None:
		return

	def _state_root():
		"""The kit state dir (general-settings.json, provider-quotas.json): PluginAPI.state_dir is that folder (a str attribute).
		The project config is resolved by provider_quota itself (config=None)."""
		sd = getattr(api, "state_dir", None)
		return sd if isinstance(sd, str) and sd else None

	def _read_gs():
		"""Return the general-settings.json dictionary of the kit state directory ({} when missing or unreadable)."""
		try:
			gs_path = os.path.join(_state_root(), "general-settings.json")
			with open(gs_path, encoding="utf-8") as f:
				d = json.load(f)
			return d if isinstance(d, dict) else {}
		except Exception:
			return {}

	def cmd_quota(raw_args):
		"""Run `quota` with RAW_ARGS and print the result."""
		rc = pq.main(list(raw_args or []))
		if rc:
			sys.exit(rc)

	api.command(
		"quota",
		cmd_quota,
		args="status|check <prov>|set <prov> --remaining-pct N|clear <prov>",
		help="check/record provider token quota before cross-provider delegation",
	)

	def _brief_quota_warnings(job, model, board):
		"""Return quota warnings for the brief of JOB."""
		try:
			all_q = pq.probe_all_providers(state_dir=_state_root(), general_settings=_read_gs())
			warns = []
			for pid, q in all_q.items():
				if q["status"] == "exhausted":
					warns.append(f"Provider quota EXHAUSTED for {pid} ({q['remaining_pct']}% {q['window']} left) — do not delegate to {pid}.")
				elif q["status"] == "low":
					warns.append(f"Provider quota LOW for {pid} ({q['remaining_pct']}% {q['window']} left) — prefer healthier providers.")
			return warns
		except Exception:
			return []

	api.brief_pitfalls(_brief_quota_warnings)

	def _status_summary():
		"""Return the one-line quota summary for the status output."""
		try:
			all_q = pq.probe_all_providers(state_dir=_state_root(), general_settings=_read_gs())
			flagged = []
			for pid, q in all_q.items():
				if q["status"] in ("exhausted", "low"):
					pct_s = f"{q['remaining_pct']:.0f}%" if q["remaining_pct"] is not None else "?"
					flagged.append(f"{pid}:{q['status'].upper()}({pct_s})")
			return "provider quota alert: " + ", ".join(flagged) if flagged else ""
		except Exception:
			return ""

	api.on_status(_status_summary)
