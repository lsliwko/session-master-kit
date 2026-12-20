"""Explicit document pairs to omit from consolidation suggestions in this project."""
import json
import os
from pathlib import Path
import re


def _pair(paths):
	"""Validate scanner paths and give both input orders the same key."""
	if len(paths) != 2 or not all(isinstance(p, str) and re.fullmatch(r"docs/(?:[\w-]+/)*[\w-]+\.md", p) for p in paths):
		raise ValueError("Use two project-relative Markdown guide paths under docs/ with forward slashes")
	if paths[0].casefold() == paths[1].casefold():
		raise ValueError("Choose two distinct documents")
	return tuple(sorted(paths))


def load_pairs(state):
	"""Read exclusions strictly so a damaged file cannot silently reset past decisions."""
	try:
		data = json.loads((Path(state) / "doc-exclusions.json").read_text(encoding="utf-8"))
	except FileNotFoundError:
		return set()
	if not isinstance(data, dict) or set(data) != {"pairs"} or not isinstance(data["pairs"], list):
		raise ValueError("Invalid doc-exclusions.json")
	pairs = set()
	for row in data["pairs"]:
		if not isinstance(row, list):
			raise ValueError("Invalid pair in doc-exclusions.json")
		pairs.add(_pair(row))
	return pairs


def cmd_doc_exclude(name, args):
	"""Exclude or restore a pair under the same guard as a change of master."""
	from smk.base.errors import KitError
	from smk.session import home, locking, master_lock, processes

	undo = args[:1] == ["--undo"]
	try:
		pair = _pair(args[1:] if undo else args)
	except ValueError as exc:
		raise KitError(f"{exc}. Usage: {name} [--undo] docs/a.md docs/b.md", code=2) from exc
	if not os.path.isdir(home.STATE):
		raise KitError("BLOCKED (master lock): doc-exclude requires the active master")
	with locking.master_guard(master_lock.GUARD, False):
		owner = master_lock.read_lock() or {}
		if (os.environ.get("SESSION_MASTER_DASHBOARD_WRITE") or not owner.get("name")
		        or processes.owner_state(owner) != "alive" or master_lock.owner_mismatch(owner, processes.session_pid())):
			raise KitError("BLOCKED (master lock): doc-exclude requires the active master")
		try:
			pairs = load_pairs(home.STATE)
			if (pair in pairs) == undo:
				if undo:
					pairs.remove(pair)
				else:
					pairs.add(pair)
				locking._write_state_json(os.path.join(home.STATE, "doc-exclusions.json"), {"pairs": sorted(pairs)})
		except (OSError, ValueError) as exc:
			raise KitError(f"Cannot update doc-exclusions.json: {exc}") from exc
	print("Pair eligible:" if undo else "Pair excluded:", *pair)
