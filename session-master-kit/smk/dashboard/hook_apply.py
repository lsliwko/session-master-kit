"""The Apply button of a "hooks missing" warning: `installer.py setup . --provider HOST` for one host, limited to the hooks the warning
names (hooks left out on purpose are not added). The caller names a host and, to write, the token of the preview."""
import hashlib
import json
from pathlib import Path

from smk.base import side_files
from smk.dashboard import hook_notice, shared

installer = hook_notice.installer

TRUST = "Type /hooks in Codex and trust the new entries."


class Refused(Exception):
	"""Nothing was written; the text says why."""


def _missing(template, rows):
	"""TEMPLATE with only the hooks of the hook_status ROWS."""
	want = {(r["event"], r["matcher"], r["hook"]) for r in rows}

	def wanted(event, matcher, hook):
		nid = installer._kit_hook_id(hook.get("bash") or hook.get("command"))
		if not nid:
			return False
		return (event, matcher or "", " ".join(nid).strip()) in want

	key = next((k for k in ("hooks", "session-master") if k in template), None)
	events = {}
	for event, entries in (template[key] if key else template).items():
		kept = []
		for entry in entries:
			if "hooks" not in entry:
				kept += [entry] if wanted(event, entry.get("matcher"), entry) else []
				continue
			hooks = [h for h in entry["hooks"] if wanted(event, entry.get("matcher"), h)]
			kept += [dict(entry, hooks=hooks)] if hooks else []
		if kept:
			events[event] = kept
	return dict(template, **{key: events}) if key else events


def _plan(master, host):
	"""(project, hook file, its bytes now, its new bytes) for the warning of HOST that the panel of MASTER shows."""
	if host not in installer._HOOK_HOSTS:
		raise Refused("Unknown host.")
	if not any(i.get("apply") and i.get("host") == host for i in hook_notice.warnings(master)):
		raise Refused("There are no missing hooks of this host to add here. Refresh the panel.")
	root, kit = Path(shared.M.PROJECT).resolve(), Path(shared.M.KIT_DIR).resolve()
	provider = installer._PM.provider(installer._HOOK_HOSTS[host])
	path = root / provider.hook_file(host)
	rows = hook_notice.missing_rows(root, kit, host, hook_notice._ignored() or frozenset())
	try:
		if path.resolve() != path:
			raise ValueError("refusing linked settings")
		template = json.loads((kit / "templates" / ("hooks.%s.example.json" % provider.hook_template(host))).read_text(encoding="utf-8"))
		original, data = installer._hook_change(path, _missing(template, rows))
	except (OSError, ValueError, TypeError, KeyError, AttributeError) as ex:
		raise Refused("cannot merge %s: %s. Choose Ignore to hide this warning." % (path, ex)) from ex
	if data is None:
		raise Refused("Nothing to add to %s." % path)
	return root, path, original, data, not any(k in template for k in ("hooks", "session-master"))


def _token(path, original, data):
	return hashlib.sha256(repr((str(path), original, data)).encode()).hexdigest()


def _lines(data, standalone):
	"""(event, kit hook or command) of the hook file bytes DATA; STANDALONE: the events are its top keys, as in the host's template."""
	settings = json.loads(data) if data else {}
	return [(event, hook_notice._hook_name(" ".join(nid).strip()) if isinstance(nid, tuple) else nid)
	        for event, nid, _ in installer._hook_lines(settings, standalone)]


def preview(master, host):
	"""What Apply would add: the file, the hooks by event and the token that Apply wants back."""
	root, path, original, data, standalone = _plan(master, host)
	old, added = _lines(original, standalone), {}
	for line in _lines(data, standalone):
		if line in old:
			old.remove(line)
		else:
			added.setdefault(line[0], []).append(line[1])
	return dict(host=host, title=hook_notice._HOSTS.get(host, host), file=path.relative_to(root).as_posix(), new_file=original is None,
	            add=[dict(event=e, hooks=h) for e, h in added.items()], token=_token(path, original, data))


def apply(master, host, token):
	"""Write what the preview with TOKEN showed; the old file is kept."""
	def checked():
		"""The plan as it is now, when TOKEN is its token."""
		plan = _plan(master, host)
		if _token(*plan[1:4]) != token:
			raise Refused("The hook file or the warning changed since the preview: preview again.")
		return plan

	path = checked()[1]	# before anything is created
	try:
		path.parent.mkdir(parents=True, exist_ok=True)
		with side_files.lock(path):
			root, path, original, data, _ = checked()
			backup = installer._save_hooks(path, original, data)
	except (OSError, ValueError) as ex:
		raise Refused("%s. Choose Ignore to hide this warning." % ex) from ex
	backup = backup and Path(backup)
	if backup and backup.is_relative_to(root):
		backup = backup.relative_to(root)
	message = "Hooks added to %s. %s" % (path.relative_to(root).as_posix(), "Backup: %s" % backup.as_posix() if backup else "The file is new: no backup.")
	if installer._HOOK_HOSTS[host] == "gpt":
		message += " " + TRUST
	return dict(message=message, backup=backup.as_posix() if backup else None)
