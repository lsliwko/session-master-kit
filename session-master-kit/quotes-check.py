#!/usr/bin/env python3
"""Safe rule moving (session-master kit 9.7.0): every "quoted text" (>= 6 chars) and every date (YYYY-MM-DD) of the OLD copies of the
files you slimmed must still appear somewhere in the project's docs. Result must be `missing=0`.
Workflow: copy the files to slim into a folder (the BEFORE folder), cut/move text (move VERBATIM into a reference doc), run this.
Usage: python3 -I session-master-kit/quotes-check.py --before DIR [--search GLOB ...] [--no-dates]
  --before DIR   folder with the old copies (every file in it is checked)
  --search GLOB  where the text may live now (relative to the project root; repeatable); default: AGENTS.md CLAUDE.md docs/**/*.md
                 .claude/skills/**/*.md tools/**/*.md tools/**/*.py session-master-kit/**/*.md
Exit 0 = nothing missing, 1 = something missing (printed)."""
import glob, os, re, sys

_KD = os.path.dirname(os.path.abspath(__file__))
root = os.path.dirname(_KD) if os.path.basename(_KD) == "session-master-kit" else (os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
args = sys.argv[1:]
before, globs, dates = None, [], True
i = 0
while i < len(args):
	if args[i] == "--before":
		before = os.path.expanduser(args[i + 1]); i += 2
	elif args[i] == "--search":
		globs.append(args[i + 1]); i += 2
	elif args[i] == "--no-dates":
		dates = False; i += 1
	else:
		sys.exit(__doc__)
if not before or not os.path.isdir(before):
	sys.exit(__doc__)
globs = globs or ["AGENTS.md", "CLAUDE.md", "docs/**/*.md", ".claude/skills/**/*.md", "tools/**/*.md", "tools/**/*.py", "session-master-kit/**/*.md"]
norm = lambda s: re.sub(r"\s+", " ", s).strip()
files = set()
for g in globs:
	files.update(glob.glob(os.path.join(root, g), recursive=True))
blob = norm(" ".join(open(f, encoding="utf-8", errors="replace").read() for f in sorted(files) if os.path.isfile(f)))
total = missing = 0
for name in sorted(os.listdir(before)):
	fp = os.path.join(before, name)
	if not os.path.isfile(fp):
		continue
	old = open(fp, encoding="utf-8", errors="replace").read()
	qs = set(re.findall(r'"([^"\n]{6,})"', old))
	if dates:
		qs |= set(re.findall(r"\b\d{4}-\d\d-\d\d\b", old))
	for q in sorted(qs):
		total += 1
		if norm(q) not in blob:
			missing += 1
			print(name, "MISSING:", q[:120])
print(f"quotes={total} missing={missing} (searched {len(files)} files)")
sys.exit(1 if missing else 0)
