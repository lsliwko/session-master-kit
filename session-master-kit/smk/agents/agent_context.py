"""Plan agent context limits from existing task and run records."""
from math import ceil
import re
from statistics import median
from smk.base.binding import for_master
from smk.ledger import access
from smk.base.errors import KitError

M = globals().get("M")


def manual_limit(value):
	"""Parse --context-limit before the brief writes any state: a positive token count (int), `research`, `max` or `max-window` (str), or None."""
	if value is None:
		return None
	text = str(value).strip().lower()
	if text in ("research", "max", "max-window"):
		return text
	value = M.P.safe_int(text, 0) if re.fullmatch(r"[0-9]+", text) else 0
	if value <= 0:
		raise KitError("--context-limit needs a positive token count, `research`, `max` or `max-window` (e.g. --context-limit 150000)")
	return value


def _parse(manual, provider, model):
	"""Return (tokens, reason) of the MANUAL limit for MODEL of PROVIDER; KitError with the allowed range when it does not fit."""
	try:
		return M.P.parse_context_limit(manual, provider, model, M.CONFIG, M.P.saved_settings(M.STATE, M.CONFIG))
	except ValueError as ex:
		raise KitError(str(ex))


def is_review(kind):
	"""True when the job kinds KIND (`review`, `code,review`) include a review."""
	return "review" in str(kind or "").lower().split(",")


def review_limit(provider, model, manual, previous=None, why=None):
	"""Return the limit of a review agent: the `review` setting of the provider (default: the largest window of MODEL) unless somebody
	asked for another, a smaller one with a reason.

	MANUAL: the --context-limit value or its (tokens, reason); PREVIOUS: the limit of the brief or an earlier run, kept when somebody
	asked for it; WHY: --context-reason, needed with a smaller MANUAL. Empty when the model's window is unknown and nothing is named."""
	if manual is not None and not isinstance(manual, tuple):
		manual = _parse(manual, provider, model)
	if manual is not None and manual[1] == "model maximum":	# `max` asks for no smaller window
		manual = None
	if manual is None and previous and previous["reason"].startswith("manual override"):
		manual = (previous["tokens"], previous["reason"])	# a written limit needs its reason like a named one
	known = model and M.P.agent_context_ceiling(M.CONFIG, model, provider) < 10 ** 9
	setting = M.P.role_limit(provider, "review", M.CONFIG, M.P.saved_settings(M.STATE, M.CONFIG), model)
	at_max = setting["source"].startswith("max")
	largest = setting["tokens"] if known or not at_max else 0
	if manual is not None:
		tokens, reason = manual
		if tokens >= largest or "smaller review window:" in reason:
			return {"tokens": tokens, "reason": reason}
		why = " ".join(str(why or "").split())
		if not 20 <= len(why) <= 500:
			raise KitError("a review gets the limit of the Review setting (%s tokens for %s): leave --context-limit out, or give "
			               "--context-reason TEXT (20 to 500 characters) with the smaller one" % (format(largest, ","), model))
		return {"tokens": tokens, "reason": "manual override, smaller review window: " + why.replace("(", "[").replace(")", "]")}
	if previous and previous["reason"].startswith("earlier run"):
		return previous
	reason = "largest window (review)" if at_max else "review limit (%s)" % setting["source"]
	return {"tokens": largest, "reason": reason} if largest else previous or {}


def require(provider, model, manual, kind=None, why=None):
	"""Refuse a job on a top or deep MODEL without a context limit (one line, with an example), and a MANUAL limit outside the allowed
	range; before any state is written. Follow-ups (`--continue`) inherit their limit and do not call this.
	A review (KIND) needs no limit: it gets the largest one, and a smaller MANUAL one needs the reason WHY."""
	if is_review(kind):
		review_limit(provider, model, manual, why=why)
		return
	if manual is not None:
		_parse(manual, provider, model)
		return
	need, tier, hint = M.P.requires_context_limit(provider, model, M.P.saved_settings(M.STATE, M.CONFIG), M.CONFIG)
	if need:
		raise KitError(M.P.context_limit_missing(provider, model, tier))
	if hint:
		import sys
		print("# " + hint, file=sys.stderr)


def _estimates():
	"""Read planned durations from project progress records."""
	from smk.ledger import progress
	return {r["task_id"]: r["est_seconds"] for r in progress.rows() if (r.get("est_seconds") or 0) > 0}


def _change_size(fact):
	"""Compare change sizes in units of files, assets or roughly 100 changed lines."""
	files, plus, minus, assets = fact.get("size", (0, 0, 0, 0))
	return max(files, assets, (plus + minus) / 100)


def _estimate(tasks, kind):
	"""Return a context estimate and its evidence from up to 20 recent comparable finished runs."""
	ledger = access.current(M._submod)
	facts = ledger.task_facts(ledger.ledger_events(False))
	category = ledger.kind_category(kind) or kind or next((facts[n]["category"] for n in tasks if facts.get(n, {}).get("category")), "")
	if not category:
		return 0, ""
	project = M.project_for_tasks(tasks)
	estimates = _estimates()
	from smk.usage import agent_metadata
	sources = for_master(agent_metadata, M._submod).Sources()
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


def choose(provider, model, tasks, kind, manual=None, previous=None, why=None):
	"""Return the assigned limit and reason, or an empty mapping to keep the existing default."""
	if is_review(kind):
		return review_limit(provider, model, manual, previous, why)
	cfg = M.CONFIG.get("context_cap")
	if manual is not None:
		tokens, reason = _parse(manual, provider, model)
	elif previous:
		previous = M.P.narrow_derived_limit(provider, model, M.CONFIG, previous)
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
	asked = tokens if reason.startswith(("manual override", "earlier run", "largest window")) else 0
	cap = min(tokens, M.P.agent_context_ceiling(M.CONFIG, model, provider, asked))
	if cap < tokens:
		reason += f", bounded from {tokens:,} tokens"
	return {"tokens": cap, "reason": reason}
