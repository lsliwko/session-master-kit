#!/usr/bin/env python3
"""Pass each file in a Codex apply_patch event through the kit's existing edit checks."""
import contextlib
import io
import json
import os
import re
import runpy
import sys

KIT = os.path.dirname(os.path.abspath(__file__))


def patch_paths(command):
	# A move has two targets. Hunk content always has a leading diff marker.
	return list(dict.fromkeys(re.findall(r"(?m)^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$",
	                                     command.replace("\r\n", "\n"))))


def main():
	raw = json.load(sys.stdin)
	inp = raw.get("tool_input") or {}
	paths = patch_paths(inp.get("command") or "")
	if not paths:
		paths = [inp.get("file_path") or inp.get("path") or ""]
	hook = runpy.run_path(os.path.join(KIT, "master.py"))["hook"]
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


if __name__ == "__main__":
	sys.exit(main())
