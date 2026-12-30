"""Per-kind evidence from the agent ledger and advisory updates to the improvement ledger."""
from contextlib import nullcontext
import json
import os
import re
import statistics
import time
from smk.base.binding import for_master
from smk.base import platform_compat as PC
from smk.base import timefmt
from smk.project import folders

M = globals().get("M")
RESULTS = ("good", "fixed", "partial", "bad")


def handover_test():
	"""Return a test telling whether a run row is a handover to a successor, which is no verdict about the model."""
	entries, seen = {}, {}
	def handed_off(entry):
		"""True when the status file of ENTRY holds a hand-off line (a successor may have appended lines after it)."""
		path = M.status_abspath(entry)
		if path not in seen:
			lines = M._status_lines(path, 65536)
			seen[path] = any(re.match(r"STATUS: HANDOFF\b", line) for line in lines)
		return seen[path]
	def test(row):
		"""A given verdict counts; else the row's own mark, its note, or (rows without both) the status file of its job."""
		if row.get("verdict"):
			return False
		if row.get("handover"):
			return True
		if row.get("result") != "partial":
			return False
		note = str(row.get("note") or "")
		if note:
			return note.startswith("continued by ")
		if not entries:
			entries[None] = []
			for e in M.read_procs():
				for key in (e.get("run_id"), (e.get("project_id", "home"), e.get("agent")), e.get("agent")):
					entries.setdefault(key, []).append(e)
		found = entries.get(row.get("run_id")) if row.get("run_id") else None
		found = found or entries.get((row.get("project_id", "home"), row.get("agent"))) or entries.get(row.get("agent"), [])
		# By name last: an older entry can lack the project that its row has.
		return any(handed_off(e) for e in found if e.get("status"))
	return test


def table(kind=None, stats_rows=None, runs=None):
	"""Group the supplied project runs or the entire ledger before computing shares and medians."""
	groups = {}
	from smk.usage import agent_metadata
	metadata = for_master(agent_metadata, M._submod)
	sources = metadata.Sources(stats_rows)
	handed_over = handover_test()
	for index, row in enumerate(M._jsonl(M.LEDGER) if runs is None else runs):
		if kind and metadata.known(row.get("kind")) not in ("", kind):
			continue
		provider, model, job = (value or metadata.NOT_RECORDED for value in sources.resolve(row))
		if kind and job != kind:
			continue
		key = provider, model, job
		group = groups.setdefault(key, dict(provider=provider, model=model, kind=job, runs=0, judged=0,
		                                   counts=dict.fromkeys(RESULTS, 0), handovers=0, notes=[], tokens=[], seconds=[], last=-1))
		group["runs"] += 1
		if handed_over(row):
			group["handovers"] += 1
		elif row.get("result") in RESULTS:
			group["counts"][row["result"]] += 1
			group["judged"] += 1
			group["last"] = index
		if row.get("note"):
			group["notes"] = (group["notes"] + [str(row["note"])])[-3:]
		for field in ("tokens", "seconds"):
			value = row.get(field)
			if type(value) in (int, float) and value >= 0:
				group[field].append(value)
	for group in groups.values():
		for field in ("tokens", "seconds"):
			values = group.pop(field)
			group["median_" + field] = statistics.median(values) if values else None
		n, counts = group["judged"], group["counts"]
		group["unjudged"] = group["runs"] - n
		group["shares"] = {k: v / n if n else None for k, v in counts.items()}
		group["quality"] = (counts["good"] + counts["fixed"] / 2) / n if n else None
	return [groups[key] for key in sorted(groups)]


def project_table(kind, project=None, minimum=3, runs=None):
	"""Return (rows, label) of the verdicts of PROJECT only, for ranking models in that project.

	PROJECT None keeps the pooled ledger. Rows count only when the project has at least MINIMUM judged runs of the model and kind;
	without any, the rows are empty and the label says that quota decides."""
	if project is None:
		rows = table(kind, runs=runs)
		return rows, ""
	source = M._jsonl(M.LEDGER) if runs is None else runs
	rows = table(kind, runs=[r for r in source if r.get("project_id", "home") == project])
	good = supported(rows, minimum)
	if not good:
		return [], "using quota, too few reviews"
	judged = sum(r["judged"] for r in good)
	return rows, "%d local review%s" % (judged, "" if judged == 1 else "s")


def show(kind, as_json):
	"""Print the model summary as JSON or one line per provider, model and job kind."""
	rows = table(kind)
	if as_json:
		print(json.dumps(rows, ensure_ascii=False))
		return
	print("provider model kind runs judged not-judged good fixed partial bad median-tokens median-seconds last notes")
	for r in rows:
		values = [r[k] for k in ("provider", "model", "kind", "runs", "judged", "unjudged")]
		values += ["-" if v is None else f"{v:.0%}" for v in r["shares"].values()]
		values.append(r["median_tokens"] if r["median_tokens"] is not None else "-")
		values.append(PC.format_seconds(r["median_seconds"], unit=False) if r["median_seconds"] is not None else "-")
		print(*values, " | ".join(" ".join(s.split()) for s in r["notes"]))


def supported(rows, minimum=3):
	"""Return rows with enough judged evidence and a known model and kind. A row filed under a provider that neither claims
	its model nor lists it in its tiers is left out: the history keeps it."""
	from smk.usage import agent_metadata
	known = for_master(agent_metadata, M._submod).known
	P = getattr(M, "P", None)	# without the provider registry no model can be told apart
	tiers = P.model_tiers(M.CONFIG, P.saved_settings(M.STATE, M.CONFIG)) if P else {}
	def belongs(row):
		"""False for a model of another provider that the row's provider does not serve."""
		owner = P.infer_provider_from_model(row["model"]) if P else ""
		return not owner or owner == row["provider"] or row["model"] in tiers.get(row["provider"], {}).values()
	return [r for r in rows if r["judged"] >= minimum and all(known(r[k]) for k in ("kind", "model", "provider")) and belongs(r)]


def patterns(rows, config):
	"""Propose at most one instruction per affected model and kind, comparing against the latest judged model."""
	minimum = config.get("min_judged", 3)
	threshold = config.get("failure_share", 0.5)
	gap = config.get("quality_gap", 0.25)
	if type(minimum) is not int or minimum < 1:
		minimum = 3
	if type(threshold) not in (int, float) or not 0 < threshold <= 1:
		threshold = 0.5
	if type(gap) not in (int, float) or not 0 < gap <= 1:
		gap = 0.25
	eligible = supported(rows, minimum)
	current, best = {}, {}
	for r in rows:
		k = r["kind"]
		if r["judged"] and (k not in current or current[k]["last"] < r["last"]):
			current[k] = r
	for r in eligible:
		k = r["kind"]
		if k not in best or best[k]["quality"] < r["quality"]:
			best[k] = r
	for r in eligible:
		p, m, k, n = r["provider"], r["model"], r["kind"], r["judged"]
		key = json.dumps([p, m, k])
		failures = r["counts"]["partial"] + r["counts"]["bad"]
		winner = best[k]
		details = f"{p}/{m} on {k} jobs had {failures}/{n} partial or bad results and {r['quality']:.1%} quality."
		proposal = ""
		if failures / n >= threshold:
			proposal = f"Require an independent check of {k} jobs assigned to {p}/{m} before acceptance."
		if current[k] is r and winner is not r and winner["quality"] - r["quality"] >= gap:
			target = f"{winner['provider']}/{winner['model']}"
			details += f" {target} scored {winner['quality']:.1%} over {winner['judged']} judged runs."
			proposal = f"Prefer {target} for {k} jobs when quota and capability requirements allow."
		yield key, r, details, proposal


def maintain(dry, now):
	"""Reconcile model observations under the MI writer lock. Missing evidence never closes a note."""
	config = M.CONFIG.get("model_feedback") or {}
	if not os.path.isfile(M.LEDGER) or not isinstance(config, dict) or config.get("enabled") is False:
		return []
	from smk.usage import provider_self_test
	mi = for_master(provider_self_test, M._submod)
	path = folders.improvement_ledger(M.PROJECT_RECORD)
	lock = os.path.join(M.STATE, "plugins", "master_notes", "master-notes-ledgers.lock")
	stamp = timefmt.format_utc(now)
	actions = []
	with nullcontext() if dry else mi._locked(path, lock):
		events = mi._read_rows(path)
		notes = {v["feedback_key"]: v for v in mi._replay(events).values() if v.get("feedback_key")}
		rows = table()
		found = list(patterns(rows, config))
		# A note whose figures rested on handovers, with too few verdicts left to propose anything, is closed.
		judged = {key for key, *_ in found}
		for r in rows:
			key = json.dumps([r["provider"], r["model"], r["kind"]])
			old = notes.get(key, {})
			if r["handovers"] and key not in judged and old.get("status") in mi.OPEN_STATUSES:
				event = dict(ts=stamp, note_id=old["note_id"], master="model-feedback", event="done", status="done",
				             details=f"{r['provider']}/{r['model']} on {r['kind']} jobs has {r['judged']} judged runs; {r['handovers']} runs were handovers.",
				             result="Handovers are no verdicts; too few judged runs remain.")
				if not dry:
					mi._append(path, event)
				events.append(event)
				actions.append(f"done {old['note_id']} ({event['details']})")
		for key, r, details, proposal in found:
			old = notes.get(key, {})
			active = old.get("status") in mi.OPEN_STATUSES
			if not proposal and not active:
				continue
			if active and proposal and old.get("details") == details and old.get("recommendation") == proposal:
				continue
			event = dict(ts=stamp, note_id=old.get("note_id") or mi._next_id(events), master="model-feedback", details=details)
			if not proposal:
				event.update(event="done", status="done", result="Model feedback no longer meets the alert threshold.")
			elif old:
				event.update(event="update" if active else "reopen", status=old["status"] if active else "open", recommendation=proposal)
			else:
				event.update(event="add", status="open", created_at=stamp, provider=r["provider"], feedback_key=key,
				             kind="improvement", priority="medium", title=f"Review {r['provider']}/{r['model']} for {r['kind']}",
				             recommendation=proposal)
			if not dry:
				mi._append(path, event)
			events.append(event)
			actions.append(f"{event['event']} {event['note_id']} ({details})")
	return actions
