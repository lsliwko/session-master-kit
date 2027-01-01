"""How merged and split questions appear in the replayed threads, task waits and question blocks."""
import re

from smk.ledger import item_facts
from smk.ledger import merge


def _merged_threads(threads, events):
	"""A merged question is closed and listed at the question it is read in now."""
	links = merge.direct(events)
	if not links:
		return
	when = {int(ev["id"]): ev.get("ts", "") for ev in events if ev.get("event") == "merge" and ev.get("kind") == "q"}
	active = {ev["id"]: ev.get("_edge") for ev in events if ev.get("kind") == "q" and ev["event"] == "merge"}
	for source in links:
		if source not in threads:
			continue
		into = merge.root(links, source)
		threads[source].update(merged_into=into, local_turn=threads[source]["turn"], turn="closed", status_at=when.get(source) or threads[source].get("status_at", ""))
		at, step, replied = -1, source, False	# the master wrote where the question was read, after it came there: by the order in the ledger
		while step in links:
			at, step = max(at, threads.get(step, {}).get("merge_order", -1)), links[step]
			replied = replied or threads.get(step, {}).get("master_order", -1) > at
		threads[source]["replied"] = replied
		if active.get(source):
			threads[source]["merge"] = active[source]
		if into in threads:
			threads[into].setdefault("merged", []).append(source)


def _follow_merge(waits, source, into, answered):
	"""Tasks which wait for the merged question wait for the one it was merged into. ANSWERED: the questions which have their
	answer; a wait for one of them is over and stays as it is."""
	if source in answered:
		return
	old, new = "Q%d" % source, "Q%d" % into
	for tid, (refs, note, date) in list(waits.items()):
		if old in refs:
			waits[tid] = (list(dict.fromkeys(new if ref == old else ref for ref in refs)), note, date)


def _link_lines(blocks, state, closed, threads):
	"""Show the merge and split links in the question blocks; a merged question is closed."""
	for n in list(blocks):
		thread = threads.get(n)
		if not thread:
			continue
		lines = []
		if "split_from" in thread:
			lines.append("- Split from: Q%d" % thread["split_from"])
		if "split_into" in thread:
			lines.append("- Split into: " + ", ".join("Q%d" % q for q in thread["split_into"]))
		if "merged" in thread:
			lines.append("- Merged questions: " + ", ".join("Q%d" % q for q in thread["merged"]))
		if lines:
			blocks[n] = item_facts._insert_after_status(blocks[n], lines)
		if "merged_into" in thread:
			status = "- Status: Closed (merged into Q%d)" % thread["merged_into"]
			blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: status, blocks[n], count=1)
			if state[n] == "open":
				state[n] = "closed"
				closed[n] = None
