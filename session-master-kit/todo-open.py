#!/usr/bin/env python3
"""Print the user's TODO file without AUDIT blocks and with finished items shortened to one line (session-master kit 9.7.0).
The file is never edited. An item starts at a line beginning with "- " (or a "### " heading); everything up to the next such line
belongs to it. AUDIT block = a line starting with "  AUDIT" plus the following lines indented by 2+ spaces. An item is DONE when its
LAST AUDIT block starts with "AUDIT <date>: done" or "closed" (case-insensitive); done items become titles in one line "done: ...".
Usage: python3 -I session-master-kit/todo-open.py [--file TODO.md] [--all]
  file name: --file, else config "todo_file" (session-master-kit/session-master-config.json or .claude/session-master-config.json), else TODO.md
  (relative to the project root; 10.0.0: project = the folder above session-master-kit/)
  --all = print the whole file unchanged."""
import os, re, sys

try:
	sys.stdout.reconfigure(encoding="utf-8", errors="replace")	# cp1252 consoles
except Exception:
	pass

def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


KIT_DIR = os.path.dirname(os.path.abspath(__file__))
root = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
def _load_kit_config(project, kit_dir):
	"""Return the merged kit configuration (JSON5 allowed; session-master-config.json first) via providers/__init__.py next to this script."""
	import importlib.util
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = _kit_loader().spec("session_master_providers", os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers", "__init__.py"))
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod.load_config(project, kit_dir)
	except Exception:
		return {}
	finally:
		sys.dont_write_bytecode = prev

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
	"""Emit the collected done items as one `done:` line."""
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
