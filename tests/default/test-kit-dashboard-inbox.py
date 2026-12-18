#!/usr/bin/env python3
"""Inbox markup and header links. Live filtering and cursor checks run in live-dashboard-inbox.
Usage: python3 test-kit-dashboard-inbox.py KIT_PROJECT_ROOT"""
import atexit
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
KIT = os.path.join(SRC, "session-master-kit")
T = tempfile.mkdtemp(prefix="kitdashinbox-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")


ok = tkit.ok


def read(*parts):
	"""Text of a kit file."""
	with open(os.path.join(KIT, *parts), encoding="utf-8") as f:
		return f.read()


PAGE, APP = read("assets", "v2", "index.html"), read("assets", "v2", "app.js")

# --- static: header and dialog
brand = re.search(r'<[^>]*navbar-brand[^>]*>', PAGE).group(0)
ok(brand.startswith("<span") and "href" not in brand, "header label 'Session Master Kit - project' is plain text, no link")
badge = PAGE[PAGE.index('id="kit-badge"'):]
badge = badge[:badge.index("</span></span>") + 14] if "</span></span>" in badge else badge[:600]
pos = [badge.find(x) for x in ("meta.kit_version", "meta.repository_url", "generatedAt")]
ok(all(p >= 0 for p in pos) and pos == sorted(pos), "header badge order: kit version, repository link, time")
ok('x-text="meta.repository_url"' in badge and 'target="_blank"' in badge and 'rel="noopener"' in badge, "repository link: label = address, new tab, noopener")
ok("id: 'usage-recent', title: 'Token Usage 1'" in APP and "id: 'usage-history', title: 'Token Usage 2'" in APP, "panel titles Token Usage 1 and Token Usage 2")
ok("this.opt('context', 'inboxLimit', 50)" in APP and "setOpt('context','inboxLimit'" in PAGE and "setInboxLimit(" in PAGE,
   "number of messages shown: saved setting in the panel options and in the dialog, default 50")
ok('class="btn btn-link btn-sm p-0 align-baseline text-decoration-underline inbox-link"' in PAGE and "openInbox()" in PAGE and "'inbox unread '" in PAGE,
   "'inbox unread N' is an underlined button that opens the inbox dialog")
ok('"\'Inbox: \' + (o().inbox ?? \'—\') + \' unread\'"' in PAGE, "header button names the inbox")
ok("modal.kind === 'inbox'" in PAGE and "No unread messages" in PAGE and "'No messages'" in PAGE and "Show more" in PAGE and "'Showing '" in PAGE,
   "inbox dialog: filter, empty states, Showing N of M, Show more")
ok("p.text" in PAGE and "x-html" not in PAGE[PAGE.index("modal.kind === 'inbox'"):PAGE.index("modal.kind === 'agent'")], "message text is shown as text (x-text), never HTML")

print("FAILED: %d" % tkit.failures() if tkit.failures() else "all inbox dialog checks passed")
sys.exit(1 if tkit.failures() else 0)
