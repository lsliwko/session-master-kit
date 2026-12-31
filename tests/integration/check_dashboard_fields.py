#!/usr/bin/env python3
"""The number and text fields of the dashboard settings in headless Chrome: refusals are plain and visible, a save sends only
what was changed, two open pages keep each other's changes. Usage: python3 check_dashboard_fields.py (needs node and Chrome)."""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dash_lib as D  # noqa: E402


def main():
	"""Start the fixture dashboard, run the browser script; 0 when every check passes, 0 with SKIP without node or Chrome."""
	node = shutil.which("node")
	if not node:
		print("SKIP node not installed")
		return 0
	os.environ["DASHFIX_PLUGINS"] = "task_progress"
	F = D.fixture()
	F.CONFIG["task_loop"] = {"recurring": [{"id": "review", "title": "Weekly review", "text": "review it", "every_hours": 168}]}
	with open(os.path.join(F.KIT, "session-master-config.json"), "w", encoding="utf-8") as f:
		json.dump(F.CONFIG, f)
	older = ("import os, runpy, sys; sys.path.insert(0, sys.argv[1]); from smk.base import bounds; bounds.TITLE_MAX = 900; "
	         "script = os.path.join(sys.argv[1], 'master.py'); sys.argv = [script] + sys.argv[2:]; runpy.run_path(script, run_name='__main__')")
	subprocess.run([sys.executable, "-I", "-c", older, F.KIT, "t-add", "--title", "L" * 271, "long title"],
	               cwd=F.PROJ, env=F.ENV, check=True, capture_output=True)
	try:
		done = subprocess.run([node, os.path.join(HERE, "dashboard_fields.mjs"), D.server() + "/"], timeout=2000,
		                      capture_output=True, text=True)
	finally:
		D.stop()
	print(done.stdout + done.stderr)
	if "NOCHROME" in done.stdout:
		return 0
	return 1 if done.returncode or "FAIL " in done.stdout else 0


def check():
	"""Run this file as its own process, as main() sets the fixture's environment."""
	done = subprocess.run([sys.executable, "-I", os.path.abspath(__file__)], timeout=2250, capture_output=True, text=True)
	out = done.stdout + done.stderr
	if done.returncode:
		return "FAIL", "\n".join([line for line in out.splitlines() if "FAIL " in line][:8]) or out[-600:]
	if "NOCHROME" in out or "SKIP node" in out:
		return "SKIP", "needs node and Chrome"
	return "PASS", "%d browser results" % sum(line.lstrip().startswith("PASS") for line in out.splitlines())


check.time_limit = 2300
CHECKS = [("check_dashboard_fields", check)]


if __name__ == "__main__":
	sys.exit(main())
