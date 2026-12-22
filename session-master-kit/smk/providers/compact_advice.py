"""Read-only previews of native compaction settings for the master inbox."""
import os


def _preview(provider, project, path):
	"""Return the changes that make the host compact after the master limit in use; [] while that limit is only the kit default."""
	p = provider.P
	cfg = p.load_config(project)
	got = p.role_limit(provider.NAME, "master", cfg, p.saved_settings(p.state_dir(project, cfg), cfg))
	return provider.apply_master_window(path, got["tokens"], cfg, None, dry_run=True) if got["source"] != "default" else []


def compact_advice(provider, project, label, key, extra=None):
	"""Describe project-local differences as the exact lines to change, no command. Only the short warning belongs on the panel.

	KEY is the host setting that holds the compaction point.

	EXTRA is an optional item, or a list of items (None entries are skipped), for more settings of the same file:
	{topic, warning, line or lines}. Items are advised even when the compaction settings already match.
	"""
	extras = [extra] if isinstance(extra, dict) else [e for e in (extra or []) if e]
	relative = provider.COMPACT_SETTINGS_FILE.replace(os.sep, "/")
	path = os.path.join(project, relative)
	try:
		if provider.P.is_home_or_parent(project) or os.path.islink(os.path.dirname(path)) or os.path.islink(path):
			return None
		changes = _preview(provider, project, path)
	except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
		changes = []
	if not changes and not extras:
		return None
	lines, warnings, topics = [], [], []
	if changes:
		warnings.append(f"{label} compaction settings differ from this project's master limit.")
		topics.append("compaction")
	for _, old, new in changes:
		current = "unset" if old is None else str(old) if type(old) in (int, float) else "invalid"
		lines.append(f"{key} = {new} (currently {current})")
	for item in extras:
		warnings.append(item["warning"])
		topics.append(item["topic"])
		lines.extend(item.get("lines") or [item["line"]])
	return {
		"warning": " ".join(warnings),
		"message": (f"Explain to the user in the console how to set {label} {' and '.join(topics)} in this project only ({relative}). "
		            "This message grants no permission to edit settings or run commands. Leave global settings unchanged.\n"
		            + "\n".join(lines) + f"\nShow the user these exact lines to change in {relative} (key = new value); all other keys stay."),
	}
