"""Code of statusline.py: the script is a thin entry point that loads this module."""
import json
import os
import sys
import time


KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
_KL = sys.modules["smk_kit_loader"]
from smk.base import platform_compat  # noqa: E402
PC = sys.modules.setdefault("smk_platform_compat", platform_compat)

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
	providers = _KL.providers(KIT_DIR)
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
