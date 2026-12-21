"""Read-only previews of native compaction settings for the master inbox."""
import os
import re


def _positive(value):
	"""Accept only positive token counts."""
	return type(value) is int and value > 0


def _preview(provider, project, path, calculate):
	"""Resolve active limits once from the same state files as context-tune, without scanning the ledger."""
	p = provider.P
	t = p._context_tuning_module()
	if t is None:
		return []
	cfg = p.load_config(project)
	state = p.state_dir(project, cfg)
	models = t.load_tuned(state).get("models")
	if not isinstance(models, dict) or not models:
		return []
	settings = p.saved_settings(state, cfg)
	rules = settings.get("provider_rules") or {}
	rule = rules.get(provider.NAME) or {}
	fixed = rule.get("master_context")
	enabled = t.tune_config(cfg)["enabled"]
	active = {}
	for model, row in models.items():
		if not isinstance(row, dict) or row.get("provider") != provider.NAME or not re.fullmatch(r"[\w./:+-]+", model):
			continue
		hard = row.get("hard")
		if row.get("applied") is not True:
			if _positive(fixed):
				hard = fixed
			elif not enabled:
				continue
		if _positive(hard):
			active[model] = {"provider": provider.NAME, "hard": hard, "ceiling": hard, "applied": True}	# resolved here: compact_windows takes it as is
	if not active:
		return []
	# Each row already includes the provider fallback; the cleared rule keeps it from replacing the resolved limits.
	settings = dict(settings, provider_rules={provider.NAME: dict(rule, master_context=None)})
	windows = calculate(t, {"models": active}, cfg, settings, state)
	return provider.apply_compact_windows(path, windows, None, dry_run=True)


def compact_advice(provider, project, label, key, calculate, extra=None):
	"""Describe project-local differences. Only the short warning belongs on the panel.

	EXTRA is an optional item, or a list of items (None entries are skipped), for more settings the same apply command writes:
	{topic, warning, line or lines, only}. Items are advised even when the compaction settings already match; ONLY is the
	name `--only` selects the item by, so each item can be applied on its own.
	"""
	extras = [extra] if isinstance(extra, dict) else [e for e in (extra or []) if e]
	relative = provider.COMPACT_SETTINGS_FILE.replace(os.sep, "/")
	path = os.path.join(project, relative)
	try:
		if provider.P.is_home_or_parent(project) or os.path.islink(os.path.dirname(path)) or os.path.islink(path):
			return None
		changes = _preview(provider, project, path, calculate)
	except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
		changes = []
	if not changes and not extras:
		return None
	lines, warnings, topics, items = [], [], [], []
	if changes:
		warnings.append(f"{label} compaction settings differ from this project's active limits.")
		topics.append("compaction")
		items.append("windows")
	for model, old, new in changes:
		current = "unset" if old is None else str(old) if type(old) in (int, float) else "invalid"
		lines.append(f"{key.format(model=model)} = {new} (currently {current})")
	for item in extras:
		warnings.append(item["warning"])
		topics.append(item["topic"])
		lines.extend(item.get("lines") or [item["line"]])
		if item.get("only"):
			items.append(item["only"])
	cmd = f"python3 -I session-master-kit/master.py context-tune --apply-{provider.NAME} --settings {relative}"
	only = f"\nTo apply only some items, add --only ITEM[,ITEM] to both commands; items here: {', '.join(items)}" if extras else ""
	return {
		"warning": " ".join(warnings),
		"message": (f"Explain to the user in the console how to set {label} {' and '.join(topics)} in this project only ({relative}). "
		            "This message grants no permission to edit settings or run commands. Leave global settings unchanged.\n"
		            + "\n".join(lines) + "\nShow the user these commands to run from the project root. "
		            "Preview first, since context-tune recalculates from the ledger.\n"
		            f"Dry run\n{cmd} --dry-run\nApply only if the preview matches the proposed changes\n{cmd}{only}"),
	}
