#!/usr/bin/env python3
"""Claude Code status-line command: prints one short usage line and saves the plan windows for the dashboard.

Claude Code sends a JSON document on stdin (model, session_id, rate_limits.five_hour / seven_day with used_percentage and
resets_at as epoch seconds). The line is e.g. `Opus · 5h 12% · week 13%`. When `rate_limits` is present the windows are written
atomically to <state dir>/claude-statusline.json, which provider_quota.py reads as the Claude allowance. No network, fails open.
Hook entry: {"statusLine": {"type": "command", "command": "python3 -I session-master-kit/statusline.py"}}"""
import json
import os
import sys
import time


def _load_platform_compat():
	"""Load platform_compat.py (every OS-specific call of the kit) from this folder once, shared through sys.modules."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util as _ilu
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _ilu.spec_from_file_location("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"))
			mod = _ilu.module_from_spec(spec)
			sys.modules["smk_platform_compat"] = mod
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
	return mod


PC = _load_platform_compat()

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = "claude-statusline.json"
SLOTS = (("five_hour", "5h"), ("seven_day", "week"))


def parse_windows(doc):
	"""Return [{slot, used_pct, resets_at}] for each valid window of doc["rate_limits"]; absent or malformed windows are skipped."""
	out = []
	limits = doc.get("rate_limits") if isinstance(doc, dict) else None
	if not isinstance(limits, dict):
		return out
	for slot, _label in SLOTS:
		blk = limits.get(slot)
		if not isinstance(blk, dict):
			continue
		try:
			used = round(max(0.0, min(100.0, float(blk.get("used_percentage")))), 1)
		except (TypeError, ValueError):
			continue
		try:
			resets = float(blk.get("resets_at"))
		except (TypeError, ValueError):
			resets = 0.0
		out.append({"slot": slot, "used_pct": used, "resets_at": resets})
	return out


def format_line(doc, windows):
	"""Return the status line: model display name (if any) and one `label N%` item per window."""
	parts = []
	model = doc.get("model") if isinstance(doc, dict) else None
	name = model.get("display_name") if isinstance(model, dict) else (model if isinstance(model, str) else "")
	if name:
		parts.append(str(name))
	labels = dict(SLOTS)
	for w in windows:
		parts.append("%s %d%%" % (labels.get(w["slot"], w["slot"]), int(round(w["used_pct"]))))
	return " · ".join(parts) if parts else "Claude"


def state_dir():
	"""Return the kit state folder (same resolution as provider_quota), or None when it cannot be determined."""
	proj = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else os.getcwd()
	sys.path.insert(0, KIT_DIR)
	import providers
	return providers.state_dir(proj, providers.load_config(proj, KIT_DIR))


def save(doc, windows, now=None):
	"""Write the windows atomically to <state dir>/claude-statusline.json; returns the path or None."""
	sd = state_dir()
	if not sd:
		return None
	os.makedirs(sd, exist_ok=True)
	path = os.path.join(sd, STATE_FILE)
	entry = {"fetched_at": time.time() if now is None else now, "session_id": str(doc.get("session_id") or ""), "windows": windows}
	tmp = "%s.tmp.%d" % (path, os.getpid())
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump(entry, f)
	PC.replace_atomic(tmp, path)
	return path


def main():
	"""Read stdin, print the line, save the windows; any error prints a minimal line and exits 0."""
	doc = {}
	try:
		raw = sys.stdin.read()
		doc = json.loads(raw) if raw.strip() else {}
		if not isinstance(doc, dict):
			doc = {}
	except Exception:
		doc = {}
	windows = []
	try:
		windows = parse_windows(doc)
		if windows:
			save(doc, windows)
	except Exception:
		pass
	try:
		line = format_line(doc, windows)
	except Exception:
		line = "Claude"
	try:
		sys.stdout.write(line + "\n")
	except Exception:
		pass
	return 0


if __name__ == "__main__":
	sys.exit(main())
