"""Compare project plugin files with shipped examples without importing or changing either."""
import hashlib
import json
import os
import re


def _record(path):
	"""Read the last install's flat example hashes, allowing an absent or damaged record."""
	if not os.path.isfile(path):
		return {}
	try:
		with open(path, encoding="utf-8") as stream:
			data = json.load(stream)
		if isinstance(data, dict):
			return data
	except (OSError, ValueError, RecursionError):
		pass
	return {}


def _digest(path):
	"""Hash regular files only so a special file cannot block startup."""
	try:
		if os.path.isfile(path):
			with open(path, "rb") as stream:
				digest = hashlib.sha256()
				for block in iter(lambda: stream.read(65536), b""):
					digest.update(block)
				return digest.hexdigest()
	except OSError:
		pass
	return None


def _plugins(project, kit, config):
	"""Find project files in loader order, including configured plugins that are absent."""
	options = config.get("plugins") or {}
	paths = {}
	for folder in options.get("dirs") or [os.path.join(kit, "plugins")]:
		folder = os.path.join(project, os.path.expanduser(folder))
		try:
			names = os.listdir(folder)
		except FileNotFoundError:
			continue
		for name in names:
			if name.endswith(".py") and not name.startswith(("_", ".")):
				paths.setdefault(name, os.path.join(folder, name))
	for path in options.get("files") or []:
		path = os.path.join(project, os.path.expanduser(path))
		if not os.path.basename(path).startswith("_"):
			paths.setdefault(os.path.basename(path), path)
	for name in options.get("enabled") or []:
		if name not in (options.get("disabled") or []):
			paths.setdefault(name + ".py", None)
	return paths


def compare(project, kit, config, record_path, examples=None):
	"""Return drift rows and a proposed install record. Installed kits only need the saved hashes."""
	record = _record(record_path)
	older = record.get("_outdated")
	older = older if isinstance(older, dict) else {}
	previous = {n: v for n, v in record.items() if n.endswith(".py") and not n.startswith(("_", "."))}
	checkout = examples and os.path.isdir(examples)
	if checkout:
		current = {n: _digest(os.path.join(examples, n)) for n in sorted(os.listdir(examples))
		           if n.endswith(".py") and not n.startswith(("_", "."))}
	else:
		current = previous
	paths = _plugins(project, kit, config)
	installed = record.get("_installed")
	installed = installed if isinstance(installed, list) else older
	rows, outdated = [], {}
	for name in sorted(paths.keys() | current.keys()):
		path = paths.get(name)
		compare_path = None
		base = previous.get(name)
		if not path or not os.path.lexists(path):
			if name in paths or name in installed:
				reason = "missing"
			elif examples is None:
				continue  # Claims omit optional examples never seen in the project.
			else:
				reason = "missing (optional example)"
		elif name not in current:
			reason = "local only" if checkout or previous else "unknown baseline"
		else:
			digest = _digest(path)
			if digest is None or (checkout and current[name] is None):
				reason = "unknown (unreadable file)"
			elif digest == current[name]:
				continue
			else:
				compare_path = path if checkout else None
				if not isinstance(base, str) or not re.fullmatch("[0-9a-f]{64}", base):
					reason = "unknown baseline"
				elif digest in (base, older.get(name)):
					reason = "equals the example of the previous install (outdated)" if digest == base else "outdated"
					outdated[name] = digest
				else:
					reason = "local edits"
		rows.append((name, reason, compare_path))
	# Retain proof of an unchanged old copy across upgrades, without promoting local edits to examples.
	if not checkout or None in current.values():
		return rows, None
	present = sorted(name for name in current if paths.get(name) and os.path.isfile(paths[name]))
	if present:
		current["_installed"] = present
	if outdated:
		current["_outdated"] = outdated
	return rows, current


def claim_line(project, kit, config, state):
	"""Print one advisory line for a claim, grouped by reason and silent for exact matches."""
	rows, _ = compare(project, kit, config, os.path.join(state, "plugin-examples.json"))
	groups = {}
	for name, reason, _path in rows:
		groups.setdefault(reason, []).append(name)
	if groups:
		print("Project plugin drift: " + " | ".join("%s: %s" % (reason, ", ".join(names)) for reason, names in groups.items()))
