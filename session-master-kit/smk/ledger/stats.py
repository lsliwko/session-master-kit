"""Counts and medians of the ledger (ledger-stats)."""
from smk.base import timefmt
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import token_sums
from smk.ledger import replay


def ledger_stats():
	"""Print per-kind counts (open, closed, closed today), the median time to close, the most re-asked questions and token totals."""
	evs = store.ledger_events()
	if not evs:
		print("ledger is empty")
		return
	today = timefmt.format_local(fmt="%Y-%m-%d")
	for kind, word, closers in (("q", "questions", ("answer", "superseded")), ("t", "tasks", ("done",))):
		opn, closed = replay.ledger_replay(kind, evs)
		added, spans, asked, today_n = {}, [], {}, 0
		for e in evs:
			if e.get("kind") != kind:
				continue
			n = e["id"]
			if e["event"] == "add":
				added[n] = e
			elif e["event"] == "asked":
				asked[n] = asked.get(n, 0) + 1
			elif e["event"] in closers:
				if str(e.get("ts", ""))[:10] == today and not e.get("imported"):
					today_n += 1
				a = added.get(n)
				if a and not a.get("imported") and not e.get("imported"):
					try:
						spans.append((timefmt.parse_local(e["ts"]) - timefmt.parse_local(a["ts"])) / 3600.0)
					except Exception:
						pass
		spans.sort()
		med = (spans[len(spans) // 2] if len(spans) % 2 else (spans[len(spans) // 2 - 1] + spans[len(spans) // 2]) / 2) if spans else None
		top = sorted(asked.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
		line = f"{word}: {len(opn)} open, {len(closed)} {'answered' if kind == 'q' else 'done'}, {today_n} closed today"
		line += f"; median time to close {med:.1f} h ({len(spans)} measured)" if med is not None else "; median time to close: no data"
		if kind == "q":
			line += "; most re-asked: " + (", ".join(f"Q{n} ({c}x)" for n, c in top) if top else "none")
		print(line)
	rows = token_sums.task_token_rows()
	if rows:	# 10.2.0: only when the ledger has tokens events
		unl = [r for _, r, _ in store.read_jsonl(host.up("LEDGER"), lambda r: isinstance(r, dict)) if r is not None and not r.get("tasks")]
		print(f"tokens: {sum(r[1] for r in rows):,} on {len(rows)} task(s); unlinked agents in the token ledger: {len(unl)} "
		      f"({sum(r.get('tokens', 0) for r in unl):,} tokens)")
		print("tokens per task (top 10):")
		for line in token_sums.task_token_lines(rows, 10):
			print("  " + line)
	print(f"events: {len(evs)} in {places.rel_repo(places.ledger_path())}")
