"""Code of codex-patch-hook.py: the script is a thin entry point that loads this module."""
import contextlib
import importlib.util
import io
import json
import os
import re
import runpy
import sys

KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
KIT = KIT_DIR


def patch_paths(command):
	"""Return the distinct file paths an apply_patch COMMAND adds, updates, deletes or moves to, in order of appearance."""
	# A move has two targets. Hunk content always has a leading diff marker.
	return list(dict.fromkeys(re.findall(r"(?m)^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$",
	                                     command.replace("\r\n", "\n"))))


def main():
	"""Hook entry point: run the master hook and the write gate for every file of the patch on stdin; return the first non-zero exit code (0 = allow)."""
	try:
		raw = json.load(sys.stdin)
	except Exception:
		return 0	# fail open on an unreadable payload
	if not isinstance(raw, dict):
		return 0
	inp = raw.get("tool_input")
	inp = inp if isinstance(inp, dict) else {}
	command = inp.get("command")
	paths = patch_paths(command if isinstance(command, str) else "")
	if not paths:
		paths = [p for p in (inp.get("file_path") or inp.get("path") or "",) if isinstance(p, str)]
	try:
		spec = importlib.util.spec_from_file_location("session_master", os.path.join(KIT, "master.py"))
		master = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(master)
		master.attach_facade(master)
		hook = master.hook
	except Exception:
		print("BLOCKED: the safety check 'codex-patch' cannot load.", file=sys.stderr)
		return 2
	# A successful check must not emit multiple JSON decisions or pre-approve a later file.
	with contextlib.redirect_stdout(io.StringIO()):
		for path in paths:
			if path:
				path = os.path.normpath(os.path.join(raw.get("cwd") or os.getcwd(), path.strip()))
			event = dict(raw, provider="gpt", tool_input=dict(inp, file_path=path))
			payload = json.dumps(event)
			sys.stdin = io.StringIO(payload)
			rc = hook()
			if rc:
				return rc
			sys.stdin = io.StringIO(payload)
			try:
				runpy.run_path(os.path.join(KIT, "write-gate-hook.py"))
			except SystemExit as ex:
				if ex.code:
					return ex.code
	return 0
