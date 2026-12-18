"""Token and time totals per task and the rows of the token tables; value lists of the ledger fields."""
import os
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import format
from smk.ledger import timing


def task_token_summary(events, cut=None):
	"""{task number: {"tokens", "seconds", "agents" (set of names), "manual" (entries without an agent)}} from the "tokens" events of
	kind "t". cut: 'YYYY-MM-DD HH:MM:SS', only events from then on."""
	out = {}
	for ev in events:
		if ev.get("kind") != "t" or ev.get("event") != "tokens":
			continue
		if cut and str(ev.get("ts", "")).replace("T", " ") < cut:
			continue
		try:
			n, t, sec = int(ev["id"]), int(ev.get("tokens") or 0), int(ev.get("seconds") or 0)
		except Exception:
			continue
		s = out.setdefault(n, {"tokens": 0, "seconds": 0, "agents": set(), "manual": 0, "models": {}})
		s["tokens"] += t
		s["seconds"] += sec
		mk = ev.get("model_id") or ev.get("model") or "?"
		s["models"][mk] = s["models"].get(mk, 0) + t
		if ev.get("agent"):
			s["agents"].add(ev["agent"])
		else:
			s["manual"] += 1
		end = format._epoch(ev.get("ts"))
		if end and sec > 0:
			s.setdefault("intervals", []).append([end - sec, end])
			s.setdefault("activity", [])
			if ev.get("agent"):	# only real activity (status-file milestones) counts; a token event end is not activity
				s["activity"].extend(timing.status_activity(ev["agent"]))
	for s in out.values():
		union = timing.merge_intervals(s.get("intervals", []))
		if union:
			s["elapsed"] = int(sum(b - a for a, b in union))
			act = [timing.active_seconds(u, s.get("activity", [])) for u in union]
			if all(x is not None for x in act):
				s["active"] = sum(act)
	return out


def task_token_rows(cut=None, metric="tokens", project_id=None):
	"""[(task number, value, note, title)] by METRIC (tokens | time = agent seconds), biggest first; [] without tokens events."""
	try:
		if not os.path.exists(places.ledger_path()):
			return []
		evs = store.ledger_events(False)
	except Exception:
		return []
	titles = {int(e["id"]): e.get("title", "") for e in evs if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
	if project_id:
		evs = [e for e in evs if e.get("project_id", "home") == project_id]
	sp = timing.task_spans(evs)
	key = "seconds" if metric == "time" else "tokens"
	s = task_token_summary(evs, cut)
	return sorted(((n, v[key], timing.tokens_note(v, timing.span_text(sp.get(n))), titles.get(n, "")) for n, v in s.items()), key=lambda r: (-r[1], r[0]))


def task_token_lines(rows, limit=10):
	"""Return up to LIMIT formatted rows (task number, note, title) of the token table ROWS."""
	return [f"T{n:<4d} {note:40s} {title}".rstrip() for n, _, note, title in rows[:limit]]


Q_CATEGORIES = tuple(host.up("CONFIG").get("question_categories") or ("taste", "story", "technical", "rules", "spend", "release"))


T_OUTCOMES = ("done", "failed", "superseded", "cancelled", "duplicate")


REWORK_REASONS = ("markup", "taste", "bug", "misread", "other")


WAIT_REASONS = ("question", "demo", "review", "other")


Q_SOURCES = ("chat", "demo", "review", "agent-report")


ANSWER_TYPES = ("default-ok", "option", "free-text", "superseded")
