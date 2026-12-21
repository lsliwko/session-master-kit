"""The context-tune command."""
import json
import os
import sys

from smk.cli import options
from smk.session import handover
from smk.session import home
from smk.session.home import P
from smk.base.flat import submod as _submod


CONTEXT_TUNE_USAGE = ("usage: master.py context-tune [--json] [--dry-run] [--ledger FILE] [--apply MODEL] [--apply-claude [--only ITEM[,ITEM]] | --apply-gemini] [--settings FILE]\n"
                      "       master.py context-tune --history [N] [--model MODEL] [--json]\n")
APPLY_ITEMS = ("windows", "output-style", "builtin-mcp")	# what `--apply-claude --only` selects; a built-in server name selects that server


def _ktok(v):
	"""Return the token count V as "123k", or "-" when V is not a number."""
	return "%dk" % (v // 1000) if type(v) in (int, float) else "-"


def _context_tune_start_load():
	"""Return the start-load estimate in tokens (files loaded at session start, as `master.py start-load` counts them), or None."""
	try:
		import io
		saved = sys.stdout
		sys.stdout = io.StringIO()
		try:
			total = handover.start_load()
		finally:
			sys.stdout = saved
		return int(total) // int((home.CONFIG.get("start_load") or {}).get("token_chars", 4))
	except Exception:
		return None


def _context_tune_history(T, args):
	"""Print the newest N lines of the tuning history and the recommendation trend per model; return the exit code."""
	i = args.index("--history")
	n = int(args[i + 1]) if i + 1 < len(args) and args[i + 1].isdigit() else 20
	rows = T.read_history(home.STATE, n, options._opt(args, "--model"))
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
		model = r.get("model") or "?"
		if r.get("skipped"):
			kept = ", limit %s kept" % _ktok(r["hard"]) if r.get("hard") else ""
			print("  %s  %-24s skipped: %s%s" % (r.get("ts", "?"), model, r["skipped"], kept))
		else:
			state = "applied" if r.get("applied") else ("differs" if r.get("differs") else ("active" if r.get("hard") else "none"))
			print("  %s  %-24s %s -> %s %-7s (recommended %s, optimum %s)  sessions %s (measured %s)  start %s warm %s "
			      "+%.1fk/request  restart $%.2f" % (r.get("ts", "?"), model, _ktok(r.get("previous")), _ktok(r.get("hard")), state,
			      _ktok(r.get("recommended")), _ktok(r.get("optimum")), r.get("sessions", "-"), r.get("measured", "-"),
			      _ktok(r.get("base")), _ktok(r.get("warm")), float(r.get("growth") or 0) / 1000.0, float(r.get("restart_usd") or 0)))
		if type(r.get("recommended")) is int and (not trend.get(model) or trend[model][-1] != r["recommended"]):
			trend.setdefault(model, []).append(r["recommended"])
	for model, values in sorted(trend.items()):
		print("  trend %-24s %s (recommended)" % (model, " -> ".join(_ktok(v) for v in values)))
	return 0


def _context_tune_apply(T, doc, model, dry):
	"""Make the recommendation of MODEL in the tuning document DOC its active limit (not with DRY); print the result and return the exit code."""
	e = (doc.get("models") or {}).get(model)
	if not isinstance(e, dict) or type(e.get("recommended")) is not int:
		sys.stderr.write("context-tune: no recommendation for %s%s\n" % (model, ": " + e["skipped"] if isinstance(e, dict) and e.get("skipped") else
		                 " (models: %s)" % (", ".join(sorted(doc.get("models") or {})) or "none")))
		return 2
	hard, soft = e["recommended"], e.get("recommended_soft") or e["recommended"]
	if dry:
		print("apply: %s -> %s hard / %s soft (dry run, nothing written)" % (model, _ktok(hard), _ktok(soft)))
		return 0
	try:
		T.apply_limits(home.STATE, home.CONFIG, model, hard, soft, P.write_atomic, provider=e.get("provider") or "")
	except ValueError as ex:
		sys.stderr.write("context-tune: %s not changed: %s\n" % (model, ex))
		return 2
	print("apply: %s -> %s hard / %s soft (active, applied)" % (model, _ktok(hard), _ktok(soft)))
	win = T.native_window_update(home.PROJECT, home.CONFIG, e.get("provider"), model, hard, P)
	if win:
		print("apply: native window %s %s -> %s in %s (open sessions need a restart)" % (model, win["old"], win["new"], win["path"]))
	return 0


def context_tune_cmd(args):
	"""`context-tune [--json] [--dry-run] [--ledger FILE] [--apply-claude [--only ITEMS] [--settings FILE]] | --history [N]`: per-model master limits.

	Reads <state>/session-stats.jsonl (or FILE), prints per model the inputs (sessions, start and warm-up context, growth, restart
	cost) and the result (optimum, recommended and active limit, cost per useful request), or the JSON document, and saves it to
	<state>/context-limits.json plus one history line per model unless --dry-run. --history [N] prints the newest N history lines
	and the recommendation trend instead. The tuning only recommends: `--apply MODEL` makes the recommended hard and soft limit of MODEL its active
	limit (also when the tuning is off; a native Claude window that is already set in the settings file moves with it). --apply-claude also writes `modelSettings.<model>.autoCompactWindow` for the Claude models into the Claude
	settings file (default: main_context.auto_compact.claude_settings, else .claude/settings.local.json); when that file is the
	project's .claude/settings.local.json it also sets `outputStyle` to the recommended style unless a settings level already
	chooses another one (apply_output_style of the provider "claude"), and switches off the built-in MCP servers the provider
	recommends (apply_builtin_mcp). `--only ITEM[,ITEM]` limits --apply-claude to some of these items (APPLY_ITEMS, or the name
	of one built-in server). --apply-gemini writes
	model.compressionThreshold (default: main_context.auto_compact.gemini_settings, else .gemini/settings.json).
	Returns the exit code (2 = bad arguments or unwritable settings file).
	"""
	T = _submod("context_tuning")
	known = ("--json", "--dry-run", "--apply", "--apply-claude", "--apply-gemini", "--ledger", "--settings", "--history", "--model", "--only")
	bad = [a for i, a in enumerate(args) if a.startswith("-") and a not in known]
	if bad:
		sys.stderr.write(CONTEXT_TUNE_USAGE + "  unknown option: %s\n" % bad[0])
		return 2
	if "--history" in args:
		return _context_tune_history(T, args)
	if "--apply-claude" in args and "--apply-gemini" in args:
		sys.stderr.write(CONTEXT_TUNE_USAGE + "  select one provider to apply\n")
		return 2
	dry = "--dry-run" in args
	main_cfg = home.CONFIG.get("main_context") if isinstance(home.CONFIG.get("main_context"), dict) else {}
	ledger = options._opt(args, "--ledger")
	apply_model = options._opt(args, "--apply", usage=CONTEXT_TUNE_USAGE)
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
	doc = T.run_tune(home.STATE, home.CONFIG, P, ledger=ledger, save=not dry)
	if "--json" in args:
		print(json.dumps(doc, indent=1, sort_keys=True))
	else:
		models = doc.get("models") or {}
		tune = T.tune_config(home.CONFIG)
		tuned = sum(1 for e in models.values() if type(e.get("recommended")) is int)
		compact = doc.get("mode") == "compact"
		print("context-tune: %d model(s), %d with a recommendation, from %d ledger row(s); restart = %s%s" % (
		      len(models), tuned, doc.get("ledger_rows", 0),
		      "compaction" if compact else "new session (warm-up %d requests + handover)" % tune["warmup_requests"],
		      "" if dry else " -> " + T.tuned_path(home.STATE)))
		if not tune["enabled"]:
			print("  tuning is off: the hooks keep the configured limits (opt in: \"context_tuning\": {\"enabled\": true})")
		sl = _context_tune_start_load()
		if sl:
			print("  start-load estimate: ~%s tokens in the files loaded at session start (master.py start-load); the measured start "
			      "context below adds the system prompt and tools" % _ktok(sl))
		for model, e in sorted(models.items()):
			head = "  %s (%s, tier %s): %d session(s) in the window, %d in the ledger" % (
				model, e.get("provider"), e.get("tier"), e.get("sessions", 0), e.get("sessions_total", 0))
			if e.get("skipped"):
				print(head + "; skipped: %s%s" % (e["skipped"], "; previous limit %s kept" % _ktok(e["hard"]) if e.get("kept") else ""))
				continue
			print(head + " (%d with measured warm-up)" % e.get("measured", 0))
			print("    inputs: start %s, useful work from %s, growth +%.1fk/request, output %d/request, restart $%.2f (%s) + %d "
			      "request(s) at the limit" % (_ktok(e["base"]), _ktok(e["warm"]), e["growth"] / 1000.0, e.get("output_per_request", 0),
			      e["restart_usd"], "summary + cache write" if compact else "warm-up + handover output", e.get("handover_requests", 0)))
			if e.get("hard"):
				active = "active %s hard / %s soft%s" % (_ktok(e["hard"]), _ktok(e["soft"]), " (applied)" if e.get("applied") else "")
				active += "; the recommendation differs by more than %g %%" % (100.0 * float(tune["change_threshold"])) if e.get("differs") else ""
			else:
				active = "no active limit (the configured limits apply)"
			print("    recommended: %s hard / %s soft (optimum %s, floor %s, ceiling %s, window %s); %s" % (
			      _ktok(e["recommended"]), _ktok(e.get("recommended_soft")), _ktok(e["optimum"]), _ktok(e["floor"]), _ktok(e["ceiling"]),
			      _ktok(e.get("window")), active))
			print("    cost per useful request: $%.3f at the ceiling -> $%.3f at the recommended limit (-%.1f%%)%s" % (
			      e["usd_per_request_at_ceiling"], e["usd_per_request_recommended"], e["saving_pct"],
			      "; $%.3f at the active limit" % e["usd_per_request"] if e.get("usd_per_request") is not None else ""))
			if not (e.get("hard") == e["recommended"] and e.get("soft") == e.get("recommended_soft")):
				print("    apply: master.py context-tune --apply %s" % model)
		provs = sorted({e.get("provider") for e in models.values() if e.get("provider")})
		for p in provs:
			if T.compact_setting(p):
				print("  native auto-compaction (%s): %s" % (p, T.compact_setting(p)))
	if apply_model is not None:
		rc = _context_tune_apply(T, doc, apply_model, dry)
		if rc:
			return rc
	if "--apply-claude" in args:
		target = options._opt(args, "--settings") or T.compact_config(main_cfg)["claude_settings"] or P.provider("claude").COMPACT_SETTINGS_FILE
		path = target if os.path.isabs(target) else os.path.join(home.PROJECT, target)
		wanted = lambda item: only is None or item in only
		if wanted("windows"):
			windows = T.claude_windows(doc, home.CONFIG, P.saved_settings(home.STATE, home.CONFIG), P, home.STATE)
			try:
				changes = T.apply_claude_windows(path, windows, P.write_atomic, dry_run=dry)
			except (OSError, ValueError) as ex:
				sys.stderr.write("context-tune: %s not changed: %s\n" % (path, ex))
				return 2
			if not windows:
				print("apply-claude: no Claude model in the statistics yet; no window written")
			for model, old, new in changes:
				print("apply-claude: %s autoCompactWindow %s -> %d%s" % (model, old if old is not None else "unset", new, " (dry run)" if dry else ""))
			if windows and not changes:
				print("apply-claude: %s already up to date" % path)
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
	if "--apply-gemini" in args:
		target = os.path.expanduser(gemini_target or T.compact_config(main_cfg)["gemini_settings"] or P.provider("gemini").COMPACT_SETTINGS_FILE)
		path = target if os.path.isabs(target) else os.path.join(home.PROJECT, target)
		windows = T.gemini_windows(doc, home.CONFIG, P.saved_settings(home.STATE, home.CONFIG))
		try:
			changes = T.apply_gemini_windows(path, windows, P.write_atomic, dry_run=dry)
		except (OSError, ValueError) as ex:
			sys.stderr.write("context-tune: %s not changed: %s\n" % (path, ex))
			return 2
		if not windows:
			print("apply-gemini: no Gemini model with a known context window in the statistics yet; nothing written")
		for model, old, new in changes:
			print("apply-gemini: %s compressionThreshold %s -> %s%s" % (model, old if old is not None else "unset", new, " (dry run)" if dry else ""))
		if windows and not changes:
			print("apply-gemini: %s already up to date" % path)
	return 0
