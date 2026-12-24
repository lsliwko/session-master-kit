"""`master.py batch check JOB`: break the changed lines of a change one at a time on a copy of the project and run only the tests
that belong to the changed files. Every break that no test notices is listed; its writer adds a test or marks it harmless with a
reason (`batch check JOB --harmless ID REASON`). No AI is involved. The time limit is the setting batch.check_minutes."""
import difflib
import hashlib
import os
from pathlib import Path
import re
import sys
import time

from smk.base.errors import KitError
from smk.session import home
from smk.upkeep import batch
from smk.upkeep import batch_run

# (pattern, replacement): one small fault per matching pattern and line
SWAPS = ((r"==", "!="), (r"!=", "=="), (r"<=", ">"), (r">=", "<"), (r"(?<![<>=\-])<(?![<=])", ">="), (r"(?<![<>=\-])>(?![>=])", "<="),
         (r"\band\b|&&", "or"), (r"\bor\b|\|\|", "and"), (r"\bnot ", ""), (r"\bTrue\b", "False"), (r"\bFalse\b", "True"), (r"\b0\b", "1"), (r"\b1\b", "0"))


def mutants(rel, before, after):
	"""Yield (id, line number, text of the file, original line, broken line) for the new and changed lines of AFTER."""
	old, new = before.splitlines(True), after.splitlines(True)
	changed = [j for tag, _a, _b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
	           if tag in ("replace", "insert") for j in range(c, d)]
	python = rel.endswith(".py")
	for i in changed:
		line = new[i]
		body = line.strip()
		if not body or body.startswith(("#", "//", "/*", "*", '"""', "import ", "from ", "def ", "class ", "else:", "try:")):
			continue
		indent, end = line[:len(line) - len(line.lstrip())], line[len(line.rstrip("\r\n")):]
		broken = [re.sub(p, r, line, count=1) for p, r in SWAPS if re.search(p, line)]
		if python:
			if body.startswith(("if ", "while ")) and body.endswith(":"):
				word, rest = body.split(" ", 1)
				broken.append("%s%s not (%s):%s" % (indent, word, rest[:-1], end))
			broken.append(indent + "pass" + end)
		else:
			broken.append("")
		for bad in dict.fromkeys(broken):
			text = "".join(new[:i] + [bad] + new[i + 1:])
			if bad == line:
				continue
			if python:
				try:
					compile(text, rel, "exec", dont_inherit=True)
				except (SyntaxError, ValueError):
					continue
			ident = hashlib.sha1(("%s\n%s\n%s" % (rel, line, bad)).encode()).hexdigest()[:8]
			yield ident, i + 1, text, body, bad.strip()


def covering(folder, changed):
	"""The test files of FOLDER that belong to the changed files: those in the change, and those that name a changed file."""
	names = [re.compile(r"\b%s\b" % re.escape(Path(rel).stem.replace("-", "_"))) for rel in changed]
	found = [rel for rel in changed if Path(rel).name.startswith("test") and os.path.isfile(os.path.join(folder, rel))]
	for top, dirs, files in os.walk(folder):
		dirs[:] = [d for d in dirs if d not in batch_run.SKIP and d != "node_modules"]
		for name in files:
			rel = os.path.relpath(os.path.join(top, name), folder).replace(os.sep, "/")
			if name.startswith("test") and name.endswith((".py", ".js", ".sh")) and rel not in found:
				text = Path(top, name).read_text(encoding="utf-8", errors="replace").replace("-", "_")
				if any(n.search(text) for n in names):
					found.append(rel)
	return sorted(found)


def _find(job):
	"""(key, change) of JOB in the newest batch that holds it, else a change of its registered copy."""
	for _number, record in sorted(batch.read()["batches"].items(), key=lambda x: -int(x[0])):
		for change in record["changes"]:
			if change["job"] == job:
				return record["project"], change
	return (home.PROJECTS.current() if home.PROJECTS else "home"), {"job": job, "patch": None, "test": None, "tasks": []}


def check(job, out=print):
	"""Run the check; return the list of survivors as (id, place, original, broken)."""
	key, change = _find(job)
	source = batch_run.source_of(key)
	texts, problems = batch_run.measure(source, change)
	if problems:
		raise KitError("batch check: %s: %s" % (job, "; ".join(problems)))
	spec = batch.setting("check_test", key)
	C = batch_run._copies()
	harmless = batch.read().get("harmless", {}).get(job, {})
	limit = time.monotonic() + 60 * batch.setting("check_minutes", key)
	survivors, tried, reached = [], 0, False
	with batch_run.throwaway(source, source) as tmp:
		problems = batch_run.apply(tmp, change)
		if problems:
			raise KitError("batch check: " + "; ".join(problems))
		template = spec if isinstance(spec, str) or spec is None else " ".join(spec)
		commands = [template.replace("{test}", t) if template else '"%s" -I %s' % (sys.executable.replace("\\", "/"), t)
		            for t in covering(tmp, list(texts)) if template or t.endswith(".py")]
		if not commands:
			out("batch check %s: no test belongs to %s; nothing is checked" % (job, ", ".join(texts)))
			return [("none", rel, "no test", "") for rel in texts]

		def passes(these):
			"""Run the tests of these changes; true when all of them pass."""
			return all(C.run_tests(tmp, C.test_argv(c), "check-" + job)[0] for c in these)

		if not passes([change["test"]] * bool(change.get("test")) + commands):
			raise KitError("batch check %s: the tests fail without any break; nothing is checked" % job)
		for rel, (before, after) in texts.items():
			if Path(rel).name.startswith("test") or not rel.endswith((".py", ".js", ".java", ".sh")):
				continue
			path = Path(tmp, rel)
			if not path.is_file():
				continue
			original, stamp = path.read_bytes(), path.stat().st_mtime
			for ident, number, text, body, bad in mutants(rel, before.decode("utf-8", "surrogateescape"), after.decode("utf-8", "surrogateescape")):
				if ident in harmless:
					continue
				if time.monotonic() > limit:
					reached = True
					break
				path.write_bytes(text.encode("utf-8", "surrogateescape"))
				tried += 1
				os.utime(path, (stamp + 2 * tried, stamp + 2 * tried))	# Python takes a cached compile of the same size and second
				if passes(commands):
					survivors.append((ident, "%s:%d" % (rel, number), body, bad))
				path.write_bytes(original)
				os.utime(path, (stamp, stamp))
	out("batch check %s: %d break(s) tried, %d not noticed, %d marked harmless%s" %
	    (job, tried, len(survivors), len(harmless), "; TIME LIMIT reached, the rest is not checked" if reached else ""))
	for ident, place, body, bad in survivors:
		out("  %s %s: `%s` -> `%s`" % (ident, place, body, bad or "(removed)"))
	for ident, reason in harmless.items():
		out("  harmless %s: %s" % (ident, reason))
	batch._update(lambda data: data.setdefault("checks", {}).update({job: len(survivors)}))
	return survivors


def cli(args):
	"""Entry of `batch check`: check the new lines of a job or record a harmless break."""
	if len(args) == 1 and not args[0].startswith("-"):
		check(args[0])
		return
	if len(args) >= 4 and args[1] == "--harmless":
		job, ident, reason = args[0], args[2], " ".join(args[3:])
		batch._update(lambda data: data.setdefault("harmless", {}).setdefault(job, {}).update({ident: reason}))
		print("marked harmless: %s %s" % (job, ident))
		return
	raise KitError(batch.USAGE)
