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


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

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
	providers = _KL.load("providers", os.path.join(KIT_DIR, "providers", "__init__.py"))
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
		sys.stdin.reconfigure(encoding="utf-8")	# the host writes and reads UTF-8, whatever the console code page is
		sys.stdout.reconfigure(encoding="utf-8", errors="replace")
	except Exception:
		pass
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
