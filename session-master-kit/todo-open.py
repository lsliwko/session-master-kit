#!/usr/bin/env python3
"""Print the user's TODO file without AUDIT blocks and with finished items shortened to one line (session-master kit 9.7.0).
The file is never edited. An item starts at a line beginning with "- " (or a "### " heading); everything up to the next such line
belongs to it. AUDIT block = a line starting with "  AUDIT" plus the following lines indented by 2+ spaces. An item is DONE when its
LAST AUDIT block starts with "AUDIT <date>: done" or "closed" (case-insensitive); done items become titles in one line "done: ...".
Usage: python3 -I session-master-kit/todo-open.py [--file TODO.md] [--all]
  file name: --file, else config "todo_file" (session-master-kit/session-master.json or .claude/session-master.json), else TODO.md
  (relative to the project root; 10.0.0: project = the folder above session-master-kit/)
  --all = print the whole file unchanged."""
import json, os, re, sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
root = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
name = "TODO.md"
for _p in (os.path.join(root, ".claude", "session-master.json"), os.path.join(KIT_DIR, "session-master.json")):
	try:
		name = json.load(open(_p, encoding="utf-8")).get("todo_file", name)
	except Exception:
		pass
if "--file" in sys.argv:
	name = sys.argv[sys.argv.index("--file") + 1]
path = name if os.path.isabs(name) else os.path.join(root, name)
lines = open(path, encoding="utf-8", errors="replace").read().split("\n")
if "--all" in sys.argv:
	print("\n".join(lines))
	sys.exit(0)
items = []
for l in lines:
	if l.startswith("### "):
		items.append(["head", [l]])
	elif l.startswith("- ") or not items:
		items.append(["item", [l]])
	else:
		items[-1][1].append(l)
audit_re = re.compile(r"^\s{2,}AUDIT\b")
out, done = [], []


def flush_done():
	if done:
		out.append("done: " + " | ".join(done))
		done.clear()


for kind, ls in items:
	if kind == "head":
		flush_done()
		out.extend(ls)
		continue
	keep, last_audit, in_audit = [], None, False
	for l in ls:
		if audit_re.match(l):
			in_audit = True
			last_audit = l.strip()
		elif in_audit and re.match(r"^\s{2,}\S", l):
			pass
		else:
			in_audit = False
			keep.append(l)
	if last_audit and re.match(r"AUDIT\s+[\d-]+:\s*(done|closed)\b", last_audit, re.I):
		done.append(keep[0].lstrip("- ").strip()[:70])
	else:
		flush_done()
		out.extend(keep)
flush_done()
print(re.sub(r"\n{3,}", "\n\n", "\n".join(out)))
