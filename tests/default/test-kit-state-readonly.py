#!/usr/bin/env python3
"""A state folder that cannot be written: commands that take a state-file lock end with one clear ERROR line (folder, what to do) and a
non-zero exit code instead of a traceback; hooks stay silent and exit 0. Skipped where the folder cannot be made read-only
(Windows, administrator).
Usage: python3 -I tests/default/test-kit-state-readonly.py [KIT_ROOT]"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
PAYLOAD = '{"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "hi"}'


def _can_make_read_only(folder):
	"""True when a file cannot be created in FOLDER after chmod 555 (false on Windows and for administrators)."""
	if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
		return False
	os.chmod(folder, 0o555)
	try:
		open(os.path.join(folder, "probe"), "w").close()
		return False
	except OSError:
		return True
	finally:
		os.chmod(folder, 0o755)


proj = tkit.temp_project("kit-readonly-")
os.makedirs(proj.state)
if not _can_make_read_only(proj.state):
	print("SKIP state folder cannot be made read-only here (Windows or administrator)")
	sys.exit(0)
master = tkit.kit_path("master", ROOT)
os.chmod(proj.state, 0o555)
try:
	for args in (("claim", "tester"), ("post", "--from", "w", "text")):
		code, out, err = proj.run(master, *args)
		lines = [x for x in err.splitlines() if x.strip()]
		ok(code != 0, "%s in a read-only state folder exits non-zero" % args[0], "%s %s" % (code, err[-300:]))
		ok("Traceback" not in err and len(lines) == 1 and lines[0].startswith("ERROR:"), "%s prints one ERROR line, no traceback" % args[0], err[-400:])
		ok(proj.state in err and "SESSION_MASTER_DIR" in err, "the line of %s names the state folder and the setting to change" % args[0], err[-400:])
	for hook in ("hook", "prompt-hook", "post-hook", "stop-hook"):
		code, out, err = proj.run(master, hook, stdin=PAYLOAD)
		ok(code == 0 and not out.strip() and not err.strip(), "%s stays silent and exits 0" % hook, "%s %r %r" % (code, out[-200:], err[-200:]))
finally:
	os.chmod(proj.state, 0o755)
print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
