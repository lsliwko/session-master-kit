"""The stored project names and the one function that normalizes them.

The list is the configuration itself: `project_name` with `project_aliases` (the home project) and the `projects` entries, each with a
`name`, optional `aliases` and, when it has one, a `folder`. An entry without a folder is a name only: it shares the home folder.
Without `project_aliases` and `projects` there is no list, and every one-line label is accepted as it is."""
import json
import os
import re

from smk.base import once
from smk.base.errors import KitError
from smk.project import config as config_mod


UNDECIDED = "(master decides)"	# ledger.PROJECT_UNDECIDED


def fold(label):
	"""Comparison form of a label: case, spaces, hyphens and underscores do not count."""
	return re.sub(r"[\s_-]+", "", label.casefold())


RESERVED = {fold(x) for x in ("home", "all", UNDECIDED)}


def valid(label):
	"""True when LABEL can serve as a project name or alias."""
	return (isinstance(label, str) and 0 < len(label.strip()) <= 120 and len(label.strip().splitlines()) == 1
	        and "\0" not in label and bool(fold(label)))


def name_only(entry):
	"""True when the `projects` entry is a name without a folder of its own."""
	return isinstance(entry, dict) and bool(entry.get("name")) and set(entry) <= {"name", "aliases"}


class Names:
	"""The list of one configuration. Rows: name, key (`home` or the `projects` key), aliases, folder (configured text or None).

	A key, name or alias belongs to exactly one project. A bad or doubly claimed one is never guessed: it is listed in
	`problems` and left out, and everything that is clear keeps working. An exact key always selects its project. A folder
	name stands for its project only while no key, name or alias says otherwise and no second folder is called the same."""

	def __init__(self, config, home):
		"""Build the rows and the index; never raises."""
		self.problems = []
		name = config.get("project_name")
		if name is not None and not valid(name):
			self.problems.append("project_name is not a one-line text of up to 120 characters")
		self.rows = [{"name": name.strip() if valid(name) else os.path.basename(home), "key": "home", "folder": home,
		              "aliases": self._aliases(config.get("project_aliases", []), "project_aliases")}]
		entries = config.get("projects") or {}
		if not isinstance(entries, dict):
			self.problems.append("projects must map keys to folders and settings")
			entries = {}
		for key, entry in entries.items():
			if not isinstance(entry, dict):
				self.problems.append("projects.%s is not an object" % key)
				continue
			label = entry.get("name") or key
			if not valid(label):
				self.problems.append("projects.%s.name is not a one-line text of up to 120 characters" % key)
				label = key
			self.rows.append({"name": label, "key": key, "folder": entry.get("folder"),
			                  "aliases": self._aliases(entry.get("aliases", []), "projects.%s.aliases" % key)})
		self._index, self.clashes, claims = {}, {}, {}
		for row in self.rows:
			folder = os.path.basename(os.path.normpath(os.path.join(home, row["folder"]))) if isinstance(row["folder"], str) else ""
			explicit = name if row["key"] == "home" else row["name"]
			# the rank of a claim: written in the settings, then the home's name taken from its folder, then a folder name
			for label, given, rank in ([(row["key"], False, 0), (row["name"], explicit is not None, 0 if explicit is not None else 1)]
			                           + [(a, True, 0) for a in row["aliases"]] + [(folder, False, 2)]):
				if not valid(label):
					continue
				if fold(label) in RESERVED and not (fold(label) == "home" and row["key"] == "home"):
					if given:
						self.problems.append("%r of %s is a reserved word" % (label, self._where(row)))
					continue
				claims.setdefault(fold(label), []).append((rank, label, row))
		self._vague, self._folder_only = set(), set()
		for word, found in claims.items():
			best = min(rank for rank, _, _ in found)
			top = [(label, row) for rank, label, row in found if rank == best]
			other = next(((label, row) for label, row in top if row is not top[0][1]), None)
			if other is None:
				self._index[word] = top[0][1]
				if best == 2 and top[0][1]["key"] != "home":	# the home folder's name still names it for `projects add`
					self._folder_only.add(word)
			elif best == 2:
				self._vague.add(word)
			else:
				self.clashes[word] = "%r is claimed by %s and %s" % (other[0], self._where(top[0][1]), self._where(other[1]))
		self.problems.extend(self.clashes.values())

	def _aliases(self, value, field):
		"""The usable aliases of VALUE; anything else is a problem."""
		if not isinstance(value, list) or not all(valid(x) for x in value):
			self.problems.append("%s must be a list of one-line texts" % field)
			return [x for x in value if valid(x)] if isinstance(value, list) else []
		return value

	@staticmethod
	def _where(row):
		"""The settings entry of ROW, for messages."""
		return "project_name (the home project)" if row["key"] == "home" else "projects." + row["key"]

	def row_of_key(self, key):
		"""The row with the stored project ID KEY, or None."""
		return next((row for row in self.rows if row["key"] == key), None)

	def find(self, label, folders=True):
		"""The row that LABEL (key, name, alias or, with FOLDERS, folder name) stands for, or None."""
		if not isinstance(label, str):
			return None
		return self.row_of_key(label) or (None if not folders and fold(label) in self._folder_only else self._index.get(fold(label)))

	def label(self, row):
		"""What ROW is called in the ledger and on screen: its name, or its key when another project claims the name too."""
		word = fold(row["name"])
		return row["key"] if word in self.clashes or self._index.get(word, row)["key"] != row["key"] else row["name"]

	def read(self, label, key=None):
		"""Canonical name of a stored LABEL (the one rule of CLI, server and page): a listed one by its name, another one as it
		is; without a label, or with one that two projects claim, the name of the stored project ID KEY."""
		if label == UNDECIDED:
			return label
		if label and fold(label) not in self.clashes and fold(label) not in self._vague:
			row = self._index.get(fold(label))
			return self.label(row) if row else label
		row = self.row_of_key(key or "home")
		return self.label(row) if row else key

	def known(self):
		"""The canonical names, home first."""
		return [self.label(row) for row in self.rows]

	def require(self, label):
		"""The label to store for LABEL, as `label` gives it; raise ValueError for an unknown or unclear one."""
		row = self.find(label)
		if row is None:
			if isinstance(label, str) and fold(label) in self.clashes:
				raise ValueError("unclear project: %s (fix session-master.json)" % self.clashes[fold(label)])
			raise ValueError("unknown project %r; known: %s (add one with: master.py projects add NAME [--alias A])" % (label, ", ".join(self.known())))
		return self.label(row)

	def key(self, label):
		"""Folder key of LABEL: its `projects` key when that entry has a folder, else `home`."""
		row = self.find(label)
		return row["key"] if row and row["folder"] else "home"


def mismatches(listed, items, undecided):
	"""Read-only check of ITEMS (mapping (kind, number) -> (label, stored project ID)): the lines of those whose label stands for
	another folder than the stored ID, or whose label is not listed. Entries without a label must still carry a listed folder ID."""
	folders = {"home"} | {row["key"] for row in listed.rows if row["folder"]}
	out = []
	for (kind, number), (label, stored) in sorted(items.items()):
		named = label and label != undecided
		if named and listed.find(label) is None:
			why = "name %r is claimed by two projects" % label if fold(label) in listed.clashes else "name %r is not listed" % label
		elif named and listed.key(label) != stored:
			why = "name %r belongs to folder %s" % (label, listed.key(label))
		elif not named and stored not in folders:
			why = "folder %s is not registered" % stored
		else:
			continue
		out.append("%s%s: stored project_id %s, %s" % (kind.upper(), number, stored, why))
	return out


def of(config, home):
	"""The Names of CONFIG, or None when it holds no list."""
	if not config or not (config.get("projects") or "project_aliases" in config):
		return None
	return once.shared(("names", id(config), home), lambda: Names(config, home))	# a dashboard request asks for every row


def set_field(text, key, value):
	"""TEXT (a JSON5 object) with the top-level field KEY set to VALUE; everything outside that value stays as it is.
	A field that stands there twice is changed at its last place, the one every reader takes."""
	bom = "\ufeff" if text.startswith("\ufeff") else ""
	parser = config_mod._Json5Parser(text)
	body = parser.s
	parser.ws()
	parser.i += 1	# the opening brace of an object that was parsed before
	place = None
	while True:
		parser.ws()
		if body[parser.i] == "}":
			break
		found = parser.key()
		parser.ws()
		parser.i += 1	# the colon
		parser.ws()
		start = parser.i
		parser.value()
		if found == key:
			place = start, parser.i
		parser.ws()
		if body[parser.i] == ",":
			parser.i += 1
	if place:
		start, end = place
		line = body[body.rfind("\n", 0, start) + 1:start]
		indent = line[:len(line) - len(line.lstrip(" \t"))]
		newline = "\r\n" if "\r\n" in body else "\n"
		dumped = json.dumps(value, ensure_ascii=False, indent="\t" if "\t" in indent else 2).replace("\n", newline + indent)
		return bom + body[:start] + dumped + body[end:]
	return config_mod.insert_first_field(text, config_mod.json5_loads(body), key, value)


_set_field = set_field


def add(project, kit_dir, name, aliases=(), folder=None):
	"""Add the project NAME, or aliases and a folder to a listed one, in the settings file. Return (canonical name, file path)."""
	for label in (name, *aliases):
		if not valid(label):
			raise KitError("a project name or alias is one line of 1 to 120 characters")
	paths = config_mod.config_paths(project, kit_dir)
	if not paths:
		raise KitError("there is no settings file to store the project in")
	from smk.base import side_files
	with side_files.lock(paths[-1]):	# from the read to the write: two adds keep both
		return _add(project, kit_dir, paths, name, aliases, folder)


def _add(project, kit_dir, paths, name, aliases, folder):
	"""The reading, merging and replacing of add()."""
	merged = {}	# as load_config() merges, from the one checked read of each file
	for p in paths:
		try:
			read = config_mod.json5_load(p)
			if not isinstance(read, dict):
				raise ValueError("not an object")
			from smk.base import local_rows
			local_rows.check(read, p)
			merged.update(read)
		except (OSError, ValueError) as ex:
			raise KitError("the settings file %s is not readable (%s); nothing was changed" % (p, str(ex)[:120]))
	listed = Names(merged, project)
	row = listed.find(name, folders=False)
	for label in (name, *aliases):
		if fold(label) in RESERVED:
			raise KitError("%r is a reserved word and cannot name a project" % label)
	if row is None and fold(name) in listed.clashes:
		raise KitError(listed.clashes[fold(name)] + " (fix session-master.json)")
	for alias in aliases:
		other = listed.find(alias, folders=False)
		if other is not None and other is not row:
			raise KitError("%r already belongs to %s" % (alias, other["name"]))
	if folder and row is not None and row["folder"]:
		if os.path.normpath(os.path.join(project, folder)) != os.path.normpath(os.path.join(project, row["folder"])):
			where = "the home folder" if row["key"] == "home" else "projects.%s.folder in session-master.json" % row["key"]
			raise KitError("%s has its folder already (%s); to change it on purpose edit %s" % (row["name"], row["folder"], where))
		folder = None
	new = [a for a in dict.fromkeys(a.strip() for a in aliases) if row is None or listed.find(a, folders=False) is None]
	entries = dict(merged.get("projects") or {})
	if row is not None and row["key"] == "home":
		field, value = "project_aliases", list(merged.get("project_aliases", [])) + new
	else:
		if row is None:
			key = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48]
			number = len(entries)
			while not re.fullmatch("[a-z][a-z0-9_-]*", key) or key in ("home", "all") or key in entries:
				number += 1
				key = "project-%d" % number
			entry = {"name": name.strip()}
		else:
			key = row["key"]
			entry = dict(entries[key])
		if new:
			entry["aliases"] = list(entry.get("aliases", [])) + new
		if folder:
			entry["folder"] = folder
		entries[key] = entry
		field, value = "projects", entries
	changed = dict(merged, **{field: value})
	after = Names(changed, project)
	added = [x for x in after.problems if x not in listed.problems]
	if added:
		raise KitError("; ".join(added))
	if folder:
		from smk.project import folders, registry
		try:
			registry.Registry(project, folders.state_dir(project, changed), changed, folders.env_rag_dir())
		except ValueError as ex:
			raise KitError(str(ex))
	path = paths[-1]
	with open(path, encoding="utf-8", newline="") as stream:
		text = stream.read()
	from smk.base import platform_compat as PC
	mode = PC.mode_bits(os.stat(path))

	def replace(tmp, dest):
		"""Keep the settings file's permission bits."""
		PC.apply_mode(tmp, mode)
		PC.replace_atomic(tmp, dest)

	updated = _set_field(text, field, value)
	PC.state_files().write_file(path, config_mod.versioned(updated, dict(read, **{field: value})), replace=replace)
	return row["name"] if row else name.strip(), path
