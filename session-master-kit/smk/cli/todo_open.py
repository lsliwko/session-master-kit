"""Print the user's TODO file without AUDIT blocks and with finished items shortened to one line.
The file is never edited. An item starts at a line beginning with "- " (or a "### " heading); everything up to the next such line
belongs to it. AUDIT block = a line starting with "  AUDIT" plus the following lines indented by 2+ spaces. An item is DONE when its
LAST AUDIT block starts with "AUDIT <date>: done" or "closed" (case-insensitive); done items become titles in one line "done: ...".
Usage: python3 -I session-master-kit/todo-open.py [--file TODO.md] [--all]
  file name: --file, else config "todo_file" (session-master-kit/session-master-config.json or .claude/session-master-config.json), else TODO.md
  (relative to the project root; 10.0.0: project = the folder above session-master-kit/)
  --all = print the whole file unchanged."""
import os, re, sys

try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL
_KIT = globals().get("_KIT", _KL.KIT_DIR)
KIT_DIR = _KIT
root = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
def _load_kit_config(project, kit_dir):
	"""Return the merged kit configuration (JSON5 allowed; session-master-config.json first) via providers/__init__.py next to this script."""
	try:
		return _KL.providers(_KIT).load_config(project, kit_dir)
	except Exception:
		return {}

if __name__ != "smk.cli.todo_open":
	_cfg_todo = _load_kit_config(root, KIT_DIR).get("todo_file")
	name = _cfg_todo or "TODO.md"
	_explicit = bool(_cfg_todo)
	if "--file" in sys.argv:
		if sys.argv.index("--file") + 1 >= len(sys.argv):
			sys.exit("usage: todo-open.py [--file TODO.md] [--all]  (--file needs a file name)")
		name = sys.argv[sys.argv.index("--file") + 1]
		_explicit = True
	path = name if os.path.isabs(name) else os.path.join(root, name)
	if not os.path.isfile(path):
		# the default TODO.md is optional: a project without one has no open items; an explicitly named file must exist
		if _explicit:
			print("todo-open: TODO file not found: %s" % path, file=sys.stderr)
			sys.exit(2)
		print("no TODO.md (0 open items)")
		sys.exit(0)
	lines = open(path, encoding="utf-8", errors="replace").read().split("\n")
	if "--all" in sys.argv:
		sys.stdout.write("\n".join(lines))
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
		"""Emit the collected done items as one `done:` line."""
		if done:
			out.append("done: " + " | ".join(done))
			done.clear()


	for kind, ls in items:
		if kind == "head":
			flush_done()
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
		if kind == "item" and last_audit and re.match(r"AUDIT\s+[\d-]+:\s*(done|closed)\b", last_audit, re.I):
			done.append((keep or ["(no title)"])[0].lstrip("- ").strip()[:70])
		else:
			flush_done()
			out.extend(keep)
	flush_done()
	print(re.sub(r"\n{3,}", "\n\n", "\n".join(out)))
