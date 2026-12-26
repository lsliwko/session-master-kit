"""Starter files of a project: docs/ and tools/ from templates/starter/. A file or folder that exists is never changed or replaced
(exclusive create); only places inside the project are written. Used by the installer, `master.py scaffold`, claim and install_check."""
import os
import posixpath
import re

from smk.base import platform_compat as PC
from smk.project import folders

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STARTER = os.path.join(KIT_DIR, "templates", "starter")


def _text(value):
	"""VALUE when it is a text with content, else None."""
	return value if isinstance(value, str) and value.strip() else None


def places(record, key="home"):
	"""(project folder, docs folder, tools folder, [(starter file, target)]) of the project KEY of RECORD. The settings name the places.
	A target is None, with the reason, when its place cannot be used. index.md comes last: it links what exists by then."""
	if key == "home":
		root, row = record.path, record.config
		docs, tools = os.path.join(root, "docs"), os.path.join(root, "tools")
		guard = row.get("precompact_guard")
		protected = row.get("protected_files")
		handover = (_text(guard.get("handover")) if isinstance(guard, dict) else None) or _text(row.get("handover_file")) or next(
			(f for f in (protected if isinstance(protected, list) else ()) if _text(f) and "handover" in posixpath.basename(f).lower()), None)
		rules = _text(row.get("hard_rules_file"))
		areas = _text(row.get("hard_rules_areas"))
	else:
		registry = record.registry
		registry.require(key)
		row = registry.rows[key]
		root, docs, tools = row["folder"], registry.place(key, "docs"), registry.place(key, "tools")
		handover, rules = _text(row.get("handover")), _text(row.get("hard_rules"))
		areas = _text(row.get("hard_rules_areas")) if rules else None	# without an own rules file the home's areas apply

	def below(kind, name):
		"""(target, reason) of the file NAME in the folder of KIND."""
		try:
			return os.path.join(folders.folder(key, kind, record), name), ""
		except ValueError as ex:
			return None, str(ex)

	def named(setting, name):
		"""(target, reason) of a root file: the file of the setting, else NAME in the docs folder."""
		return os.path.join(root, os.path.expanduser(setting)) if setting else os.path.join(docs, name), ""

	rows = [("docs/hard-rules.md", named(rules, "hard-rules.md")), ("docs/handover.md", named(handover, "handover.md")),
	        ("docs/tools.md", (os.path.join(docs, "tools.md"), "")), ("docs/guides/README.md", below("guides", "README.md")),
	        ("docs/reference/README.md", below("reference", "README.md")), ("docs/tasks/.gitkeep", below("tasks", ".gitkeep")),
	        ("docs/agent-status/.gitkeep", below("agent-status", ".gitkeep")), ("tools/README.md", (os.path.join(tools, "README.md"), "")),
	        ("tools/jobs/README.md", below("jobs", "README.md")), ("docs/index.md", (os.path.join(docs, "index.md"), ""))]
	if areas:	# split rules: the master's own area file beside the core
		rows.append(("docs/rules/master.md", (os.path.join(root, os.path.expanduser(areas), "master.md"), "")))
	return root, docs, tools, rows


def _inside(path, root):
	"""True when PATH, links resolved, lies in the folder ROOT."""
	real, top = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
	return real.startswith(os.path.join(top, ""))


def _content(source, target, docs, targets):
	"""The bytes of the starter file SOURCE for TARGET, with the real names of renamed places. TARGETS: starter file -> usable target."""
	if source.endswith(".gitkeep"):	# an empty file: the kit ships none, a patch or wheel would lose it
		return b""
	with open(os.path.join(STARTER, *source.split("/")), "rb") as f:
		text = f.read().decode("utf-8").replace("\r\n", "\n")
	root = targets.get("")

	def shown(path, base):
		"""PATH relative to BASE with forward slashes."""
		return os.path.relpath(path, base).replace(os.sep, "/")

	for name in ("docs/hard-rules.md", "docs/tools.md"):
		if name in targets:
			text = text.replace("`%s`" % name, "`%s`" % shown(targets[name], root))
	if source != "docs/index.md":
		return text.encode("utf-8")
	out = []
	for line in text.split("\n"):
		match = re.match(r"- (?:\[[^\]]*\]\(([^)]*)\)|`([^`]*)`)", line)
		if not match:
			out.append(line)
			continue
		link = match.group(1) or match.group(2)
		folder = link.endswith("/")
		path = targets.get("docs/" + link + (".gitkeep" if folder else ""))
		if path and folder:
			path = os.path.dirname(path)
		# only what exists, and no line for a folder that is the docs folder itself
		if not path or not os.path.exists(path) or os.path.normpath(path) == os.path.normpath(docs):
			continue
		new = shown(path, docs) + ("/" if folder else "")
		out.append(line.replace("[%s]" % link, "[%s]" % new).replace("(%s)" % link, "(%s)" % new).replace("`%s`" % link, "`%s`" % new))
	return "\n".join(out).encode("utf-8")


def _write_new(target, data):
	"""Create TARGET with DATA; a file that exists is left (FileExistsError), one that could not be written whole is removed again."""
	out = open(target, "xb")
	try:
		with out:
			out.write(data)
	except BaseException:
		os.unlink(target)
		raise


def run(record, key="home", dry=False, show_kept=True):
	"""Create what is missing of the starter files of the project KEY -> number of places that could not be made. DRY writes nothing."""
	root, docs, tools, rows = places(record, key)
	if not os.path.isdir(root):
		print("scaffold: no such project folder: " + root)
		return 1
	targets = {"": root}
	targets.update((source, target) for source, (target, _why) in rows if target and _inside(target, root))
	made = kept = failed = 0
	for source, (target, why) in rows:
		if target and source not in targets:
			why = "leaves the project: " + target
		if source not in targets:
			print("scaffold: refused %s (%s)" % (source, why))
			failed += 1
			continue
		shown = os.path.relpath(target, root).replace(os.sep, "/")
		# .gitkeep only keeps a new folder; anything at a path stays, also a broken link
		if os.path.lexists(target) or (source.endswith(".gitkeep") and os.path.isdir(os.path.dirname(target))):
			kept += 1
			if show_kept:
				print("kept %s" % shown)
			continue
		if dry:
			made += 1
			print("would create %s" % shown)
			continue
		try:
			data = _content(source, target, docs, targets)
			os.makedirs(os.path.dirname(target), exist_ok=True)
			_write_new(target, data)
		except FileExistsError as ex:
			if not os.path.isfile(target):
				failed += 1
				print("scaffold: could not create %s (%s)" % (shown, ex))
			else:
				kept += 1
			continue
		except OSError as ex:
			failed += 1
			print("scaffold: could not create %s (%s)" % (shown, ex))
			continue
		made += 1
		print("created %s" % shown)
	if key != "home" and not _text(record.registry.rows[key].get("hard_rules")):
		print("note: briefs of project %s use the home's rules until projects.%s.hard_rules names its own file" % (key, key))
	print("scaffold%s %s: %d %s, %d kept%s" % (" --dry-run" if dry else "", key, made, "to create" if dry else "created", kept,
	                                          ", %d not made" % failed if failed else ""))
	return failed


def missing_lines(record):
	"""One line per project (home and registered) without its docs folder, tools folder or rules file. Writes nothing."""
	out = []
	registry = record.registry
	for key in ["home"] + [k for k in (registry.rows if registry else ()) if k != "home"]:
		try:
			root, docs, tools, rows = places(record, key)
			if not os.path.isdir(root):
				continue
			wanted = [docs + os.sep, tools + os.sep]
			if key == "home" or _text(registry.rows[key].get("hard_rules")):
				wanted.append(dict(rows)["docs/hard-rules.md"][0])
				if "docs/rules/master.md" in dict(rows):
					wanted.append(os.path.dirname(dict(rows)["docs/rules/master.md"][0]) + os.sep)
			paths = [p for p in wanted if not (os.path.isdir(p) if p.endswith(os.sep) else os.path.isfile(p))]
			gone = [os.path.relpath(p, root).replace(os.sep, "/") + ("/" if p.endswith(os.sep) else "") for p in paths]
		except (OSError, ValueError, KeyError, TypeError):
			continue	# a wrong setting is named by `master.py projects`
		outside = [name for name, p in zip(gone, paths) if not _inside(p, root)]
		if outside:
			out.append("MISSING %s in project %s: the place leaves the project (a link or the setting), so scaffold cannot create it; make the "
			           "file yourself, or change the link or the setting" % (", ".join(outside), key))
		gone = [name for name in gone if name not in outside]
		if gone:
			out.append("MISSING %s in project %s: python3 -I %s/master.py scaffold%s --dry-run, then without --dry-run" % (
				", ".join(gone), key, PC.posix_path(record.kit_rel), "" if key == "home" else " --project " + key))
	return out
