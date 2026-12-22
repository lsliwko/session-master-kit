#!/usr/bin/env python3
"""Safe rule moving: every "quoted text" (>= 6 chars) and every date (YYYY-MM-DD) of the OLD copies of the
files you slimmed must still appear somewhere in the project's docs. Result must be `missing=0`.
Workflow: copy the files to slim into a folder (the BEFORE folder), cut/move text (move VERBATIM into a reference doc), run this.
Usage: python3 -I session-master-kit/quotes-check.py --before DIR [--search GLOB ...] [--no-dates]
  --before DIR   folder with the old copies (every file in it is checked)
  --search GLOB  where the text may live now (relative to the project root; repeatable); default: AGENTS.md CLAUDE.md docs/**/*.md
                 .claude/skills/**/*.md tools/**/*.md tools/**/*.py session-master-kit/**/*.md
Exit 0 = nothing missing, 1 = something missing (printed)."""
import glob, os, re, sys

_GATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")	# Python 3.12+ gate
if "smk_kit_loader" not in sys.modules and os.path.isfile(_GATE):
	with open(_GATE, encoding="utf-8") as _f:
		exec(compile(_f.read(), _GATE, "exec"), {"__name__": "smk_python_gate", "__file__": _GATE})

try:
	sys.stdout.reconfigure(encoding="utf-8", errors="replace")	# cp1252 consoles
except Exception:
	pass

DEFAULT_GLOBS = ["AGENTS.md", "CLAUDE.md", "docs/**/*.md", ".claude/skills/**/*.md", "tools/**/*.md", "tools/**/*.py", "session-master-kit/**/*.md"]


def read_text(path):
	"""Return the text of the file PATH (UTF-8, undecodable bytes replaced)."""
	with open(path, encoding="utf-8", errors="replace") as f:
		return f.read()


def main(args):
	"""Check that every quote and date of the old copies in the --before folder still appears in the searched files; return the exit code."""
	root_dir = os.path.dirname(_KD) if os.path.basename(_KD) == "session-master-kit" else (os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
	before, globs, dates = None, [], True
	i = 0
	while i < len(args):
		if args[i] in ("--before", "--search") and i + 1 < len(args):
			if args[i] == "--before":
				before = os.path.expanduser(args[i + 1])
			else:
				globs.append(args[i + 1])
			i += 2
		elif args[i] == "--no-dates":
			dates = False
			i += 1
		else:
			sys.exit(__doc__)
	if not before or not os.path.isdir(before):
		sys.exit(__doc__)
	norm = lambda text: re.sub(r"\s+", " ", text).strip()
	files = set()
	for g in globs or DEFAULT_GLOBS:
		files.update(glob.glob(os.path.join(root_dir, g), recursive=True))
	blob = norm(" ".join(read_text(f) for f in sorted(files) if os.path.isfile(f)))
	total = missing = 0
	for name in sorted(os.listdir(before)):
		fp = os.path.join(before, name)
		if not os.path.isfile(fp):
			continue
		old = read_text(fp)
		qs = set(re.findall(r'"([^"\n]{6,})"', old))
		if dates:
			qs |= set(re.findall(r"\b\d{4}-\d\d-\d\d\b", old))
		for q in sorted(qs):
			total += 1
			if norm(q) not in blob:
				missing += 1
				print(name, "MISSING:", q[:120])
	print(f"quotes={total} missing={missing} (searched {len(files)} files)")
	return 1 if missing else 0


_KD = os.path.dirname(os.path.abspath(__file__))

if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
