#!/usr/bin/env python3
"""Dashboard guided tour: the Tour button, and every step of TOUR_STEPS points at an element of the page and has a short text.
Usage: python3 test-kit-dashboard-tour.py KIT_PROJECT_ROOT"""
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
V2 = os.path.join(SRC, "session-master-kit", "assets", "v2")
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def read(name):
	"""Text of a dashboard asset."""
	with open(os.path.join(V2, name), encoding="utf-8") as f:
		return f.read()


PAGE, APP, CSS = read("index.html"), read("app.js"), read("app.css")
panel_ids = set(re.findall(r"\{ id: '([\w-]+)', title:", APP))
block = APP[APP.index("const TOUR_STEPS = ["):APP.index("const TOUR = ")]
steps = re.findall(r"\{ sel: '([^']+)'(?:, menu: true)?, title: '([^']+)', text: '([^']+)' \}", block)
ok(7 <= len(steps) <= 9 and len(steps) == block.count("{ sel:"), "the tour has 7 to 9 steps, all in the expected shape (%d)" % len(steps))
ok(len({t for _, t, _ in steps}) == len(steps), "step titles are unique")


def exists(sel):
	"""Whether the page has an element for the selector forms the tour uses: #id, .class, [data-panel="x"], and a descendant of those."""
	last = sel.split()[-1]
	if last.startswith("#"):
		return 'id="%s"' % last[1:] in PAGE
	if last.startswith("."):
		return re.search(r'class="[^"]*\b%s\b' % re.escape(last[1:]), PAGE) is not None
	m = re.fullmatch(r'\[data-panel="([\w-]+)"\]', last)
	return bool(m) and (m.group(1) in panel_ids or 'data-panel="%s"' % m.group(1) in PAGE)


for sel, title, text in steps:
	ok(exists(sel), "step %r: the page has %s" % (title, sel))
	ok(len(text) <= 160, "step %r: text is %d characters (limit 160)" % (title, len(text)))
	ok(len(title) <= 40, "step %r: title is short" % title)
ok(steps and steps[0][0] == "#top", "the first step is the top bar")
ok('class="btn btn-sm tour-button"' in PAGE and '@click="startTour($event)"' in PAGE and 'aria-label="Start the guided tour"' in PAGE, "the top bar has a Tour button")
ok(PAGE.index("tour-button") > PAGE.index('class="ms-auto d-flex'), "the Tour button sits in the right-hand control group, which the narrow-screen menu shows")
ok(".tour-ring" in CSS and ".tour-card" in CSS, "the tour styles exist")
ok("role', 'dialog'" in APP and "aria-labelledby" in APP and "'Escape'" in APP and "'ArrowLeft'" in APP and "'ArrowRight'" in APP, "the card is a dialog with keyboard control")
ok("startTour" not in re.sub(r"(?s)function startTour.*?\n}\n", "", APP).replace("startTour(ev) { startTour(this, ev.currentTarget); },", ""), "nothing but the button starts the tour")

print("dashboard tour: %s" % ("OK" if not fails else "%d FAIL" % fails))
sys.exit(1 if fails else 0)
