"""Handover file age, size and the start-load report."""
import glob
import json
import os
import re
import sys
import time

from smk.base import reuse
from smk.base import timefmt
from smk.project import folders
from smk.session import guarded
from smk.session import home
from smk.base import signals
from smk.session.home import P
from smk.base import platform_compat as PC
open = PC.text_open  # text files are UTF-8 on every OS


HANDOVER_TEMPLATE = home.TOOLING.get("handover_template") or home.KIT_REL + "/templates/handover-template.md"


def skip_dirs(key="home"):
	"""Top-level folders of project KEY never looked into (`tooling.skip_dirs`)."""
	return tuple(home.tooling("skip_dirs", key))


# ---- handover age (warns when the handover file is stale after big changes) ----
HANDOVER = guarded.HANDOVER_FILE or next((f for f in guarded.PROTECTED_FILES if "handover" in os.path.basename(f).lower()), "docs/handover.md")
STALE_FILES, STALE_HOURS = 25, 3


HANDOVER_WALK_SECONDS, HANDOVER_WALK_FILES = 2.0, 200000
HANDOVER_SKIP_NAMES = (".git", ".state", folders.TEMP, "node_modules", "__pycache__", ".venv", "venv")
HANDOVER_CAPPED = False	# True when the last handover_age() walk stopped at its time or file cap (the count is then a lower bound)


def _entries(directory):
	"""The entries of DIRECTORY one by one, so a huge folder does not run past the time cap; none of one that cannot be read."""
	try:
		with os.scandir(directory) as it:
			yield from it
	except OSError:
		return


def handover_age():
	"""(minutes since docs/handover.md changed, files changed after it, 0) or None. Walks the project with os.scandir (no git), skips
	installed kit files, HANDOVER_SKIP_NAMES and TOOLING["skip_dirs"], and stops after HANDOVER_WALK_SECONDS or HANDOVER_WALK_FILES files
	(HANDOVER_CAPPED is then True and the count a lower bound)."""
	global HANDOVER_CAPPED
	hp = os.path.join(home.REPO, HANDOVER)
	try:
		ht = os.path.getmtime(hp)
	except OSError:
		return None
	skip_top = skip_dirs()
	kit = os.path.join(home.REPO, home.KIT_FOLDER)
	if not os.path.isfile(os.path.join(kit, "master.py")) or os.path.isfile(os.path.join(home.REPO, "tests", "test-kit.sh")):
		kit = None  # Ordinary project folder or kit source checkout.
	deadline = time.monotonic() + HANDOVER_WALK_SECONDS
	changed = seen = steps = 0
	HANDOVER_CAPPED = False
	stack = [home.REPO]
	while stack and not HANDOVER_CAPPED:
		directory = stack.pop()
		for en in _entries(directory):
			steps += 1	# folders and skipped names cost time too
			if steps % 256 == 0 and time.monotonic() > deadline:
				HANDOVER_CAPPED = True
				break
			if directory == kit and en.name not in ("plugins", "briefs") + P.CONFIG_NAMES:
				continue
			try:
				if en.is_dir(follow_symlinks=False):
					if en.name in HANDOVER_SKIP_NAMES or (en.path == os.path.join(home.REPO, en.name) and en.name in skip_top):
						continue
					stack.append(en.path)
					continue
				seen += 1
				if en.is_file(follow_symlinks=False) and en.stat(follow_symlinks=False).st_mtime > ht and os.path.abspath(en.path) != os.path.abspath(hp):
					changed += 1
			except OSError:
				continue
			if seen >= HANDOVER_WALK_FILES:
				HANDOVER_CAPPED = True
				break
		HANDOVER_CAPPED = HANDOVER_CAPPED or bool(stack) and time.monotonic() > deadline
	return int((time.time() - ht) / 60), changed, 0


def handover_stale_line(always=False):
	"""Print the HANDOVER STALE (or, with ALWAYS, ok) line from handover_age()."""
	try:
		a = handover_age()
	except Exception:
		return
	if not a:
		return
	mins, tracked, untracked = a
	signals.emit("handover_check", file=HANDOVER, handover_path=HANDOVER, minutes=mins, tracked=tracked, untracked=untracked,
	             stale=bool(tracked > STALE_FILES or mins > STALE_HOURS * 60))
	if tracked > STALE_FILES or mins > STALE_HOURS * 60:
		print(f"HANDOVER STALE: {HANDOVER} changed {mins} min ago, {tracked}{'+' if HANDOVER_CAPPED else ''} files changed after it -> rewrite it")
	elif always:
		print(f"handover ok: {HANDOVER} changed {mins} min ago, {tracked}{'+' if HANDOVER_CAPPED else ''} files changed after it")
	handover_size_line(always)


# ---- 9.7.0: handover size check + start-load meter (the handover is loaded into EVERY session and agent) ----
HANDOVER_LIMITS = {"max_lines": 60, "max_chars": 5000}
HANDOVER_LIMITS.update(home.CONFIG.get("handover", {}))


BEGIN = "<!-- smk:live -->"
END = "<!-- /smk:live -->"


def markers(text):
	"""Return the single pair of whole marker lines, excluding the final newline."""
	if text.count(BEGIN) != 1 or text.count(END) != 1:
		return None
	a, b = (re.search("^" + re.escape(marker) + r"(?=\r?$)", text, re.M) for marker in (BEGIN, END))
	if a and b and a.start() < b.start():
		return a.start(), b.end()


def longest_manual(text):
	"""Identify the three longest manual paragraphs by line, size and first words."""
	span = markers(text)
	if span:
		text = text[:span[0]] + "\n" * (text.count("\n", *span)) + text[span[1]:]
	parts = []
	for match in re.finditer(r"(?m)^\S.*(?:\n(?![ \t]*$).+)*", text):
		paragraph = match.group().strip()
		parts.append((len(paragraph), text.count("\n", 0, match.start()) + 1, paragraph.splitlines()[0][:55]))
	for size, line, title in sorted(parts, reverse=True)[:3]:
		print(f"Longest manual paragraph at line {line} ({size} chars): {title}")


def handover_size_line(always=False):
	"""Warn when the handover file is over ~60 lines or ~5k chars (config "handover": {"max_lines", "max_chars"})."""
	try:
		with open(os.path.join(home.REPO, HANDOVER), encoding="utf-8", errors="replace") as f:
			txt = f.read()
	except OSError:
		return
	n, c = len(txt.splitlines()), len(txt)
	if n > HANDOVER_LIMITS["max_lines"] or c > HANDOVER_LIMITS["max_chars"]:
		print(f"HANDOVER TOO BIG: {HANDOVER} has {n} lines / {c} chars (limit {HANDOVER_LIMITS['max_lines']} lines / "
		      f"{HANDOVER_LIMITS['max_chars']} chars; it is loaded into every session and agent) -> rewrite it from {HANDOVER_TEMPLATE}, "
		      f"history goes to the topic docs / status files")
		longest_manual(txt)
	elif always:
		print(f"handover size ok: {n} lines / {c} chars")


def _start_imports(path, seen, out):
	"""CLAUDE.md style chain: the file plus every line `@relative/path` (recursively)."""
	path = os.path.normpath(path)
	if path in seen or not os.path.isfile(path):
		return
	seen.add(path)
	out.append(path)
	try:
		lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
	except OSError:
		return
	fenced = False
	for l in lines:
		fenced ^= l.lstrip().startswith(("```", "~~~"))
		m = re.match(r"^@(\S+)\s*$", l.strip())
		if m and not fenced:
			_start_imports(os.path.join(os.path.dirname(path), os.path.expanduser(m.group(1))), seen, out)


def _rules_at_start():
	"""The rules files the master reads at its start: the hard-rules file and, with area files, the master's own."""
	files = [home.CONFIG.get("hard_rules_file", "docs/hard-rules.md")]
	areas = home.CONFIG.get("hard_rules_areas")
	return files + ([os.path.join(str(areas), "master.md")] if areas else [])


def start_load_paths():
	"""Return the existing files auto-loaded at session start: instruction files with their `@` imports, handover, hard rules,
	config start_load.files, skill files and the memory index, without repeats."""
	cfg = home.CONFIG.get("start_load", {})
	paths, seen = [], set()
	for f in P.instruction_files():
		_start_imports(os.path.join(home.REPO, f), seen, paths)
	for f in [HANDOVER] + _rules_at_start() + list(cfg.get("files", [])):
		_start_imports(os.path.join(home.REPO, f), seen, paths)
	for skill_root in P.project_dirs():
		for f in sorted(glob.glob(os.path.join(home.REPO, skill_root, "skills", "*", "SKILL.md"))):
			_start_imports(f, seen, paths)
	for mem in ([cfg["memory_index"]] if cfg.get("memory_index") else P.memory_indexes(home.REPO)):
		_start_imports(os.path.expanduser(mem), seen, paths)
	return paths


def start_load():
	"""Characters / ~tokens (chars/4) of every file auto-loaded at session start, with a total. Config "start_load":
	{"files": [extra paths], "memory_index": path, "token_chars": 4}."""
	cfg = home.CONFIG.get("start_load", {})
	paths = start_load_paths()
	per = int(cfg.get("token_chars", 4))
	total = 0
	rows = []
	for p in paths:
		c = len(open(p, encoding="utf-8", errors="replace").read())
		total += c
		rows.append((c, home.rel_repo_path(p) if p.startswith(home.REPO) else p))
	for c, name in sorted(rows, reverse=True):
		print(f"{c:8d} chars ~{c // per:6d} tokens  {name}")
	print(f"{total:8d} chars ~{total // per:6d} tokens  START LOAD TOTAL ({len(rows)} files; the master reads more: claim checklist, todo-open)")
	return total


def _load_rows(days):
	"""Rows of the statistics ledger (optionally of the last DAYS days) that carry a base context; reviews are skipped."""
	rows = []
	try:
		with open(os.path.join(home.STATE, "session-stats.jsonl"), encoding="utf-8", errors="replace") as f:
			for l in f:
				try:
					r = json.loads(l)
				except ValueError:
					continue
				if isinstance(r, dict) and r.get("base_context") and r.get("kind") not in ("review", "archive_rollup"):
					rows.append(r)
	except OSError:
		return []
	if days:
		cut = timefmt.format_utc(time.time() - days * 86400, "%Y-%m-%dT%H:%M")
		rows = [r for r in rows if r.get("start", "") >= cut]
	return rows


def _load_hints(paths, rows, per):
	"""Hints for start-load, each with its number: a file over 2000 tokens, a line present in two loaded files, a loaded file that most agents read again."""
	texts = {p: open(p, encoding="utf-8", errors="replace").read() for p in paths}
	hints = []
	for p, t in texts.items():
		if len(t) // per > 2000:
			hints.append("large file: %s ~%d tokens" % (home.rel_repo_path(p), len(t) // per))
	where = {}
	for p, t in texts.items():
		for l in {x.strip() for x in t.splitlines() if len(x.strip()) >= 60}:
			where.setdefault(l, set()).add(p)
	dup = [l for l, ps in where.items() if len(ps) > 1]
	if dup:
		hints.append("text present twice: %d lines (~%d tokens) of 60+ chars appear in more than one loaded file, e.g. %r" % (
			len(dup), sum(len(l) for l in dup) // per, dup[0][:60]))
	ags = [r for r in rows if r.get("kind") != "session"]
	if len(ags) >= 3:
		for p in texts:
			rel = home.rel_repo_path(p).replace(os.sep, "/")
			n = sum(1 for r in ags if any(k.replace(os.sep, "/").startswith(rel) for k in (r.get("reread") or {})) or
			        any(t.get("tool") == "Read" and str(t.get("what", "")).replace(os.sep, "/").startswith(rel) for t in reuse.field(r, "targets") or []))
			if n * 2 > len(ags):
				hints.append("loaded and read again: %s is read by %d of %d agents although it is in the start context" % (rel, n, len(ags)))
	return hints


def start_load_report(args):
	"""`start-load [--agents] [--days N]`: files loaded at start (start_load), the measured base context per provider/model from the
	statistics ledger, the unitemised rest, and hints backed by numbers. Changes nothing."""
	days = int(args[args.index("--days") + 1]) if "--days" in args and args.index("--days") + 1 < len(args) else 0
	import io
	saved, buf = sys.stdout, io.StringIO()
	sys.stdout = buf
	try:
		total = start_load()
	finally:
		sys.stdout = saved
	print(buf.getvalue().rstrip())
	cfg = home.CONFIG.get("start_load", {})
	per = int(cfg.get("token_chars", 4))
	rows = _load_rows(days)
	print("measured base context (first request of every transcript%s):" % (", last %d days" % days if days else ""))
	seen = set()
	groups = {}
	for r in rows:
		groups.setdefault(("session" if r.get("kind") == "session" else "agent", r.get("provider") or "?", r.get("model") or "?"), []).append(r)
		seen.add(r.get("provider") or "?")
	for (grp, prov, model), rs in sorted(groups.items()):
		if grp == "agent" and "--agents" not in args:
			continue
		vals = sorted(r["base_context"] for r in rs)
		print("  %-7s %-8s %-22s n=%-4d avg %6dk  median %6dk  min %6dk  max %6dk" % (
			grp, prov, model[:22], len(vals), sum(vals) // len(vals) // 1000, vals[len(vals) // 2] // 1000, vals[0] // 1000, vals[-1] // 1000))
	if "--agents" not in args and any(g[0] == "agent" for g in groups):
		print("  (agents hidden: add --agents)")
	for prov in P.iter_providers():
		if prov.TRANSCRIPT_FORMATS and prov.NAME not in seen:
			print("  %s: not available (no recorded transcript with a base context; run master.py stats backfill)" % (prov.LABEL or prov.NAME))
	ses = [r["base_context"] for r in rows if r.get("kind") == "session"]
	if ses:
		rest = sum(ses) // len(ses) - total // per
		print("  rest: host tools, system prompt, MCP servers (not itemised): ~%d tokens (average session base context minus the file estimate)" % max(rest, 0))
	tot_in = sum(r.get("total_in", 0) for r in rows)
	if tot_in:
		print("  base context x requests = %.0f%% of all input tokens" % (100.0 * sum(r["base_context"] * r.get("requests", 0) for r in rows) / tot_in))
	paths, seen_p = [], set()
	for f in P.instruction_files():
		_start_imports(os.path.join(home.REPO, f), seen_p, paths)
	for f in [HANDOVER] + _rules_at_start() + list(cfg.get("files", [])):
		_start_imports(os.path.join(home.REPO, f), seen_p, paths)
	for h in _load_hints(paths, rows, per):
		print("hint: " + h)


def start_load_line():
	"""Print one line with the estimated start load in tokens (best effort)."""
	try:
		cfg = home.CONFIG.get("start_load", {})
		saved = sys.stdout
		import io
		sys.stdout = io.StringIO()
		try:
			total = start_load()
		finally:
			sys.stdout = saved
		print(f"start load: ~{total // int(cfg.get('token_chars', 4))} tokens in files loaded at session start -> master.py start-load")
	except Exception:
		pass
