"""The context-tune command."""
import json
import os
import sys

from smk.cli import options
from smk.session import home
from smk.session.home import P
from smk.base.flat import submod as _submod


CONTEXT_TUNE_USAGE = ("usage: master.py context-tune [--json] [--dry-run] [--ledger FILE] [--apply PROVIDER:master|agent] [--apply-host | --apply-claude [--only ITEM[,ITEM]] | --apply-gemini] [--settings FILE]\n"
                      "       master.py context-tune --history [N] [--provider PROVIDER] [--json]\n")
APPLY_ITEMS = ("windows", "output-style", "builtin-mcp")	# what `--apply-claude --only` selects; a built-in server name selects that server


def _ktok(v):
	"""Return the token count V as "123k", or "-" when V is not a number."""
	return "%dk" % (v // 1000) if type(v) in (int, float) else "-"


def _context_tune_history(T, args):
	"""Print the newest N lines of the tuning history and the recommendation trend per provider and role; return the exit code."""
	i = args.index("--history")
	n = int(args[i + 1]) if i + 1 < len(args) and args[i + 1].isdigit() else 20
	rows = T.read_history(home.STATE, n, options._opt(args, "--provider"))
	if "--json" in args:
		for r in rows:
			print(json.dumps(r, sort_keys=True))
		return 0
	if not rows:
		print("context-tune history: no recompute recorded yet (%s)" % T.history_path(home.STATE))
		return 0
	print("context-tune history: newest %d line(s) of %s" % (len(rows), T.history_path(home.STATE)))
	trend = {}
	for r in rows:
		key = "%s %s" % (r.get("provider") or "?", T.ROLE_LABELS.get(r["role"], r["role"]))
		if type(r.get("recommended")) is not int:
			print("  %s  %-18s skipped: %s" % (r.get("ts", "?"), key, r.get("skipped", "?")))
			continue
		print("  %s  %-18s recommended %s (floor %s, ceiling %s)  sessions %s  restart: %s" % (r.get("ts", "?"), key, _ktok(r["recommended"]),
		      _ktok(r.get("floor")), _ktok(r.get("ceiling")), r.get("sessions", "-"), r.get("restart", "-")))
		if not trend.get(key) or trend[key][-1] != r["recommended"]:
			trend.setdefault(key, []).append(r["recommended"])
	for key, values in sorted(trend.items()):
		print("  trend %-18s %s (recommended)" % (key, " -> ".join(_ktok(v) for v in values)))
	return 0


def _context_tune_apply(T, doc, target, dry):
	"""Make the recommendation for TARGET ("provider:role") of the tuning document DOC the limit in use (not with DRY); print it, return the exit code."""
	provider, _, role = target.partition(":")
	entry = (doc["providers"].get(provider) or {}).get(role) if role in T.TUNED_ROLES else None
	if not entry or type(entry.get("recommended")) is not int:
		sys.stderr.write("context-tune: no recommendation for %s: %s\n" % (target, entry["skipped"] if entry else "use PROVIDER:master or PROVIDER:agent of: %s" % (
		                 ", ".join(sorted(doc["providers"])) or "no provider with sessions yet")))
		return 2
	hard = entry["recommended"]
	moved = None
	if not dry:
		try:
			moved = T.apply_role_limits(home.STATE, home.PROJECT, home.CONFIG, provider, {role: hard}, P)
		except (OSError, ValueError) as ex:
			sys.stderr.write("context-tune: %s not changed: %s\n" % (target, ex))
			return 2
	print("apply: %s %s limit -> %s%s" % (provider, T.ROLE_LABELS[role], format(hard, ","), " (dry run, nothing written)" if dry else ""))
	if moved:
		print("apply: host window %s -> %s in %s (open sessions need a restart)" % (format(moved["old"], ","), format(moved["new"], ","), moved["path"]))
	return 0


ROLE_PROVIDERS = ("claude", "gpt", "gemini")	# providers with a host compaction setting; the role lines list these


def _role_lines(T, doc):
	"""Print per provider the limit in use and the recommendation of each role, the host setting and ignored leftover keys."""
	settings = P.saved_settings(home.STATE, home.CONFIG)
	for pid in sorted(set(ROLE_PROVIDERS) | set(doc["providers"]), key=lambda p: (p not in ROLE_PROVIDERS, p)):
		entry = doc["providers"].get(pid) or {}
		print("  %s%s" % (pid, "; %d session(s) of unknown role left out" % entry["unknown"] if entry.get("unknown") else ""))
		for role in P.ROLES:
			v = T.role_view(P, home.STATE, home.CONFIG, settings, pid, role, doc)
			line = "    %-14s limit %s (%s)%s" % (T.ROLE_LABELS[role], format(v["limit"], ","), v["source"], "; " + v["note"] if v["note"] else "")
			if role in T.TUNED_ROLES:
				cost = "" if v["cost_change_pct"] is None else ", cost %+d %%" % v["cost_change_pct"]
				line += "; " + ("recommended %s%s: %s" % (format(v["recommended"], ","), cost, v["reason"]) if v["recommended"] else "no recommendation: " + v["reason"])
				line += "; %d deep-research session(s) left out" % v["research"] if v["research"] else ""
			print(line)
			if role in T.TUNED_ROLES and v["recommended"] and not v["matches"]:
				print("                   apply: master.py context-tune --apply %s:%s" % (pid, role))
		if T.compact_setting(pid):
			print("    host setting:  %s" % T.compact_setting(pid))
	for line in P.leftover_limit_keys(home.CONFIG, settings):
		print("  " + line)


def _apply_host(path, dry):
	"""Write the Claude top-level autoCompactWindow = master limit + HOST_MARGIN (all models) into PATH; report per-model leftovers."""
	claude = P.provider("claude")
	hard = P.role_limit("claude", "master", home.CONFIG, P.saved_settings(home.STATE, home.CONFIG))["tokens"]
	try:
		changes = claude.apply_master_window(path, hard, home.CONFIG, P.write_atomic, dry_run=dry)
	except (OSError, ValueError) as ex:
		sys.stderr.write("context-tune: %s not changed: %s\n" % (path, ex))
		return 2
	for _, old, new in changes:
		print("apply-host: autoCompactWindow %s -> %d (master limit %s + %s)%s" % (old if old is not None else "unset", new, _ktok(hard),
		      _ktok(P.HOST_MARGIN), " (dry run)" if dry else ""))
	if not changes:
		print("apply-host: %s already up to date (autoCompactWindow %s)" % (path, claude.held_compact_window(path, None)))
	for key in claude.compact_leftovers(path):
		print("apply-host: %s still set: it overrides the top-level window for that model" % key)
	return 0


def context_tune_cmd(args):
	"""`context-tune [--json] [--dry-run] [--ledger FILE] [--apply PROVIDER:ROLE] [--apply-claude [--only ITEMS] [--settings FILE]] | --history [N]`:
	the recommended context limit of the master and of the sub-agents, per provider.

	Reads <state>/session-stats.jsonl (or FILE), prints per provider and role the limit in use, the recommendation with its reason and the
	sessions left out, or the JSON document, and saves it to <state>/context-limits.json plus one history line per role unless --dry-run.
	--history [N] prints the newest N history lines and the recommendation trend instead. The tuning only recommends: `--apply PROVIDER:master`
	or `PROVIDER:agent` makes one recommendation the limit in use.

	--apply-host writes the top-level `autoCompactWindow` = Claude master limit + HOST_MARGIN (every model) into the Claude settings file and
	names per-model leftovers; --apply-claude does the same for its "windows" item and also works on the Claude settings file (default:
	main_context.auto_compact.claude_settings, else .claude/settings.local.json); when that file is the project's
	.claude/settings.local.json it also sets `outputStyle` to the recommended style unless a settings level already chooses another one
	(apply_output_style of the provider "claude"), and switches off the built-in MCP servers the provider recommends (apply_builtin_mcp).
	`--only ITEM[,ITEM]` limits --apply-claude to some of these items (APPLY_ITEMS, or the name of one built-in server). --apply-gemini
	writes model.compressionThreshold for the Gemini master limit (default file: main_context.auto_compact.gemini_settings, else
	.gemini/settings.json).
	Returns the exit code (2 = bad arguments or unwritable settings file).
	"""
	T = _submod("context_tuning")
	known = ("--json", "--dry-run", "--apply", "--apply-host", "--apply-claude", "--apply-gemini", "--ledger", "--settings", "--history", "--provider", "--only")
	bad = [a for i, a in enumerate(args) if a.startswith("-") and a not in known]
	if bad:
		sys.stderr.write(CONTEXT_TUNE_USAGE + "  unknown option: %s\n" % bad[0])
		return 2
	if "--history" in args:
		return _context_tune_history(T, args)
	if sum(1 for o in ("--apply-host", "--apply-claude", "--apply-gemini") if o in args) > 1:
		sys.stderr.write(CONTEXT_TUNE_USAGE + "  select one provider to apply\n")
		return 2
	dry = "--dry-run" in args
	main_cfg = home.CONFIG.get("main_context") if isinstance(home.CONFIG.get("main_context"), dict) else {}
	ledger = options._opt(args, "--ledger")
	apply_target = options._opt(args, "--apply", usage=CONTEXT_TUNE_USAGE)
	claude = P.provider("claude")
	servers = [name for name, _ in claude.BUILTIN_MCP_OFF]
	only = options._opt(args, "--only", usage=CONTEXT_TUNE_USAGE)
	if only is not None:
		only = {item.strip() for item in only.split(",") if item.strip()}
		unknown = sorted(only - set(APPLY_ITEMS) - set(servers))
		if "--apply-claude" not in args or not only or unknown:
			sys.stderr.write(CONTEXT_TUNE_USAGE + "  --only needs --apply-claude and items of: %s\n" % ", ".join(APPLY_ITEMS + tuple(servers)))
			return 2
	gemini_target = None
	if "--apply-gemini" in args:
		gemini_target = options._opt(args, "--settings", usage=CONTEXT_TUNE_USAGE)
		if gemini_target and gemini_target.startswith("--"):
			sys.stderr.write(CONTEXT_TUNE_USAGE + "  missing: a value after --settings\n")
			return 2
	old = T.old_tuned(home.STATE)	# read before the new result replaces it
	doc = T.run_tune(home.STATE, home.CONFIG, P, ledger=ledger, save=not dry)
	if "--json" in args:
		print(json.dumps(doc, indent=1, sort_keys=True))
	else:
		print("context-tune: %d ledger row(s)%s" % (doc["ledger_rows"], "" if dry else " -> " + T.tuned_path(home.STATE)))
		if old:
			print("  " + old)
		_role_lines(T, doc)
	if apply_target is not None:
		rc = _context_tune_apply(T, doc, apply_target, dry)
		if rc:
			return rc
	if "--apply-claude" in args:
		target = options._opt(args, "--settings") or T.compact_config(main_cfg)["claude_settings"] or P.provider("claude").COMPACT_SETTINGS_FILE
		path = target if os.path.isabs(target) else os.path.join(home.PROJECT, target)
		wanted = lambda item: only is None or item in only
		if wanted("windows"):	# one top-level window from the master limit; per-model windows are no longer written
			rc = _apply_host(path, dry)
			if rc:
				return rc
		styles, offs = [], []
		picked = [s for s in servers if wanted("builtin-mcp") or wanted(s)]
		if os.path.abspath(path) == os.path.abspath(os.path.join(home.PROJECT, claude.COMPACT_SETTINGS_FILE)):	# never another file
			try:
				if wanted("output-style"):
					styles = claude.apply_output_style(home.PROJECT, P.write_atomic, dry_run=dry)
				if picked:
					offs = claude.apply_builtin_mcp(home.PROJECT, P.write_atomic, servers=picked, dry_run=dry)
			except (OSError, ValueError) as ex:
				sys.stderr.write("context-tune: %s not changed: %s\n" % (path, ex))
				return 2
		for old, new in styles:
			print("apply-claude: %s %s -> %s (%s)%s" % (claude.OUTPUT_STYLE_KEY, old if old is not None else "unset", new,
			      claude.OUTPUT_STYLE_NOTE, " (dry run)" if dry else ""))
		for name, setting in offs:
			print("apply-claude: %s off: %s (%s)%s" % (name, setting, claude.BUILTIN_MCP_NOTE, " (dry run)" if dry else ""))
	if "--apply-host" in args:
		target = options._opt(args, "--settings") or T.compact_config(main_cfg)["claude_settings"] or claude.COMPACT_SETTINGS_FILE
		rc = _apply_host(target if os.path.isabs(target) else os.path.join(home.PROJECT, target), dry)
		if rc:
			return rc
	if "--apply-gemini" in args:
		target = os.path.expanduser(gemini_target or T.compact_config(main_cfg)["gemini_settings"] or P.provider("gemini").COMPACT_SETTINGS_FILE)
		path = target if os.path.isabs(target) else os.path.join(home.PROJECT, target)
		hard = P.role_limit("gemini", "master", home.CONFIG, P.saved_settings(home.STATE, home.CONFIG))["tokens"]
		try:
			changes = P.provider("gemini").apply_master_window(path, hard, home.CONFIG, P.write_atomic, dry_run=dry)
		except (OSError, ValueError) as ex:
			sys.stderr.write("context-tune: %s not changed: %s\n" % (path, ex))
			return 2
		for model, before, new in changes:
			print("apply-gemini: %s compressionThreshold %s -> %s%s" % (model, before if before is not None else "unset", new, " (dry run)" if dry else ""))
		if not changes:
			print("apply-gemini: %s already up to date" % path)
	return 0
