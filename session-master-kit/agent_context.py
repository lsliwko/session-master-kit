"""Plan agent context limits from existing task and run records."""
from contextlib import closing
from math import ceil
import os
import re
import sqlite3
from statistics import median
from smk.base.errors import KitError

M = globals().get("M")


def manual_limit(value):
	"""Parse a positive integer token count before the brief writes any state."""
	if value is None:
		return None
	value = M.P.safe_int(value, 0) if re.fullmatch(r"[0-9]+", str(value)) else 0
	if value <= 0:
		raise KitError("--context-limit needs a positive integer token count")
	return value


def _estimates():
	"""Read planned durations from the optional task progress database."""
	path = os.path.join(M.STATE, "plugins", "task_progress", "task_progress.db")
	if not os.path.isfile(path):
		return {}
	try:
		with closing(sqlite3.connect(M.P.sqlite_ro_uri(path), uri=True, timeout=1)) as conn:
			return dict(conn.execute("SELECT task_id, est_seconds FROM task_progress WHERE est_seconds > 0"))
	except sqlite3.Error:
		return {}


def _change_size(fact):
	"""Compare change sizes in units of files, assets or roughly 100 changed lines."""
	files, plus, minus, assets = fact.get("size", (0, 0, 0, 0))
	return max(files, assets, (plus + minus) / 100)


def _estimate(tasks, kind):
	"""Return a context estimate and its evidence from up to 20 recent comparable finished runs."""
	ledger = M._submod("ledger")
	facts = ledger.task_facts(ledger.ledger_events(False))
	category = ledger.kind_category(kind) or kind or next((facts[n]["category"] for n in tasks if facts.get(n, {}).get("category")), "")
	if not category:
		return 0, ""
	project = M.project_for_tasks(tasks)
	estimates = _estimates()
	sources = M._submod("agent_metadata").Sources()
	samples = []
	for row in reversed(M._jsonl(M.LEDGER)):
		if row.get("project_id", "home") != project:
			continue
		linked = ledger.task_ids(row.get("tasks"))
		peer = ledger.kind_category(row.get("kind")) or next((facts[n]["category"] for n in linked if facts.get(n, {}).get("category")), row.get("kind"))
		if peer != category or set(linked).intersection(tasks):
			continue
		stats = sources.transcript(row, {}, linked)
		tokens = M.P.safe_int(stats.get("peak_context") or row.get("tokens"), 0)
		if tokens > 0:
			samples.append((tokens, sum(estimates.get(n, 0) for n in linked), sum(_change_size(facts.get(n, {})) for n in linked)))
		if len(samples) == 20:
			break
	if not samples:
		return 0, ""
	reason = f"estimate: {len(samples)} finished {category} runs"
	scale = 1
	for col, current, label in ((1, sum(estimates.get(n, 0) for n in tasks), "planned duration"),
	                            (2, sum(_change_size(facts.get(n, {})) for n in tasks), "recorded change size")):
		peers = [s[col] for s in samples if s[col] > 0]
		if current > 0 and peers:
			scale = min(2, max(0.5, current / median(peers)))
			reason += f", adjusted for {label}"
			break
	return ceil(median(s[0] for s in samples) * scale * 1.25 / 10000) * 10000, reason


def choose(provider, model, tasks, kind, manual=None, previous=None):
	"""Return the assigned limit and reason, or an empty mapping to keep the existing default."""
	cfg = M.CONFIG.get("context_cap")
	if manual is not None:
		tokens, reason = manual, "manual override"
	elif previous:
		tokens, reason = previous["tokens"], previous["reason"]
	elif isinstance(cfg, dict) and cfg.get("estimate_per_agent") is True:
		tokens, reason = _estimate(tasks, kind)
		default = M.P.agent_limits(M.CONFIG, provider, model, M.P.saved_settings(M.STATE, M.CONFIG))[0]
		tokens = min(tokens, M.P.agent_context_ceiling(M.CONFIG, model))
		if tokens <= default:
			return {}
		return {"tokens": tokens, "reason": reason}
	else:
		return {}
	cap = min(tokens, M.P.agent_context_ceiling(M.CONFIG, model))
	if cap < tokens:
		reason += f", bounded from {tokens:,} tokens"
	return {"tokens": cap, "reason": reason}
