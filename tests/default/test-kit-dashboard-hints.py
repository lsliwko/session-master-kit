#!/usr/bin/env python3
"""Dashboard v2 tag hints: every tag in the page has a tooltip and every known state, priority, outcome and status has a text of its own
(stdlib only).
Usage: python3 test-kit-dashboard-hints.py KIT_PROJECT_ROOT"""
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)


ok = tkit.ok


def read(*parts):
	"""Text of a kit file."""
	with open(os.path.join(SRC, *parts), encoding="utf-8") as f:
		return f.read()


def names(text, constant):
	"""The quoted names in the tuple assigned to CONSTANT."""
	return re.findall(r'"(\w+)"', re.search(r"^%s = \(([^)]*)\)" % constant, text, re.M).group(1))


PAGE, APP = read("session-master-kit", "assets", "v2", "index.html"), read("session-master-kit", "assets", "v2", "app.js")
PROGRESS = read("examples", "plugins", "task_progress.py")

# a ">" inside an attribute value does not end the tag
tags = [t for t in re.findall(r'<(?:span|a)\b(?:[^>"]|"[^"]*")*>', PAGE) if re.search(r'\sclass="badge[ "]', t)]
missing = [t for t in tags if not re.search(r'\s:?title="[^"]+"', t)]
ok(len(tags) > 20 and len(tags) == PAGE.count('class="badge'), "all %d tags of the page found" % len(tags))
ok(not missing, "every tag has a tooltip" + "".join("\n  " + t[:160] for t in missing))

table = APP[APP.index("const HINTS = {"):APP.index("function hint(")]
kinds = {k: set(re.findall(r"(?:^|[,{])\s*'?([\w ()]+?)'?: '", body, re.M)) for k, body in re.findall(r"^  (\w+): \{(.*?)\},?$(?=\n  \w+: \{|\n\};)", table, re.M | re.S)}
used = set(re.findall(r"hint\('(\w+)'", PAGE))
ok(used and used <= set(kinds), "every kind used in the page has texts: " + ", ".join(sorted(used)))
states = set(names(PROGRESS, "CANONICAL_STATES")) | {"paused", "prerelease", "postrelease", "cancelled", "superseded", "duplicate"}
for kind, known in (("state", states), ("priority", {"critical", "high", "medium", "low"}), ("note", {"open", "doing", "blocked", "done"}),
                    ("process", {"running", "done", "orphaned", "done (no status line)", "failed", "blocked", "handoff", "partial"}), ("database", {"ok", "warn", "error"})):
	ok(known <= kinds.get(kind, set()), "a text for every %s%s" % (kind, "".join(" [missing: %s]" % x for x in sorted(known - kinds.get(kind, set())))))
ok(re.search(r"prerelease: '[^']*waits for the next release", table) is not None, "Pre-release: finished, waits for the next release")
ok(".badge[title]:not(a) { cursor: help; }" in read("session-master-kit", "assets", "v2", "app.css"), "help cursor on tags with a tooltip")
processes = PAGE.split('data-panel="processes"', 1)[1].split('data-panel="locks"', 1)[0]
ok(all(tag in processes for tag in ("FAILED: 'bg-red-lt'", "BLOCKED: 'bg-orange-lt'", "HANDOFF: 'bg-yellow-lt'", 'x-text="cap(r.state)"')),
   "exceptional agent outcomes have distinct process badges and labels")

print("%d FAIL" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
