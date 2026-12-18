"""Every place that starts a headless Chrome passes the mock keychain and basic password store flags and gives it its own process group."""
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FLAGS = "'--headless=new', '--use-mock-keychain', '--password-store=basic'"


ok = tkit.ok


starters = []
for base, dirs, files in os.walk(ROOT):
	dirs[:] = [d for d in dirs if d not in (".git", "benchmark", "__pycache__")]
	for name in files:
		if name.endswith((".py", ".sh", ".bat", ".mjs", ".js", ".md")) and name != os.path.basename(__file__):
			path = os.path.join(base, name)
			with open(path, encoding="utf-8", errors="replace") as f:
				text = f.read()
			if "--remote-debugging-port" in text:
				starters.append((os.path.relpath(path, ROOT), text))
ok(bool(starters), "the kit starts a headless Chrome somewhere (found %d file)" % len(starters))
for rel, text in starters:
	ok(FLAGS in text, rel + " passes --use-mock-keychain and --password-store=basic right after --headless=new")
	ok("detached: true" in text and "process.kill(-chrome.pid" in text, rel + " runs Chrome in its own process group and kills the group on exit")
	ok(all(sig in text for sig in ("SIGTERM", "SIGINT", "SIGHUP")) and "rmSync(profile" in text, rel + " ends Chrome and removes the profile on a signal")
print("browser chrome flags: " + ("OK" if not tkit.failures() else "%d FAIL" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)
