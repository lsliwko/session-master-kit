"""Task trace (lazy-loaded by master.py as a submodule): the whole stored history of one task in time order.

`master.py t-trace N [--md|--json]` and the dashboard task dialog use `trace(n)`. Read-only: it joins what is stored already
(ledger and its monthly archives, the process registry and its archives, status files, the copies registry) and names every
missing link ("no agent recorded") instead of guessing.
"""
import glob
import json
import os

M = globals().get("M")  # injected by master._submod()

_QUIET_KEYS = ("ts", "session", "kind", "id", "event", "batch", "date")


def _led():
	"""Return the ledger submodule."""
	return M._submod("ledger")


def _all_events():
	"""Ledger events of the live ledger and of its monthly archives (docs/archive/ledger-*.jsonl), oldest first."""
	led = _led()
	events = []
	arch = os.path.join(os.path.dirname(led.ledger_path()) or M.REPO, "archive")
	for p in sorted(glob.glob(os.path.join(arch, "ledger-*.jsonl"))):
		events.extend(ev for _i, ev, _raw in led.read_jsonl(p, led._is_event) if ev is not None)
	events.extend(led.ledger_events(False))
	return events


def _all_procs():
	"""Registry entries of kind agent, live and archived (.state/archive/procs-*.jsonl)."""
	rows = []
	for p in sorted(glob.glob(os.path.join(M.STATE, "archive", "procs-*.jsonl"))):
		rows.extend(e for _i, e, _raw in _led().read_jsonl(p, lambda r: isinstance(r, dict)) if e is not None)
	rows.extend(M.read_procs())
	return [e for e in rows if e.get("kind") == "agent"]


def _status_last_line(agent, status):
	"""(path, last STATUS line or last non-empty line) of an agent's status file (live, else archive/YYYY-MM/), or (path, "")."""
	cands = []
	if status:
		cands.append(status if os.path.isabs(status) else os.path.join(M.REPO, status))
	sdir = os.path.join(M.REPO, M.TOOLING.get("status_dir", "docs/agent-status"))
	cands += [os.path.join(sdir, agent + ".md")] + sorted(glob.glob(os.path.join(sdir, "archive", "*", agent + ".md")))
	for p in cands:
		if os.path.isfile(p):
			try:
				with open(p, encoding="utf-8", errors="replace") as f:
					lines = [x.strip() for x in f.read().splitlines() if x.strip()]
			except OSError:
				continue
			st = [x for x in lines if x.startswith("STATUS:")]
			return p, (st[-1] if st else (lines[-1] if lines else ""))[:160]
	return (cands[0] if cands else ""), ""


def _rest(ev):
	"""The fields of a ledger event as `key=value` text (long values cut)."""
	return " ".join("%s=%s" % (k, str(v)[:100]) for k, v in ev.items() if k not in _QUIET_KEYS and v not in (None, "", []))


def _when(ev):
	"""Timestamp text of a ledger event: `ts`, else its date."""
	return str(ev.get("ts") or ev.get("date") or "")[:19].replace("T", " ")


def trace(n, events=None, procs=None):
	"""Return {"task", "title", "request", "timeline", "agents", "questions", "files", "pushes", "release", "missing"} for task N.

	timeline rows are {"time", "kind", "text"} in time order (ledger events of the task and of its questions, agent start/end,
	merges, release); `missing` names every link that has no stored data."""
	n = int(n)
	events = _all_events() if events is None else events
	mine = [e for e in events if e.get("kind") == "t" and str(e.get("id")) == str(n)]
	if not mine:
		return None
	add = next((e for e in mine if e.get("event") == "add"), {})
	out = {"task": n, "title": add.get("title", ""), "request": add.get("text", ""), "source": add.get("source", ""), "added": _when(add),
	       "timeline": [], "agents": [], "questions": [], "files": [], "checks": [], "pushes": [], "release": None, "missing": []}
	rows = out["timeline"]
	qids = []
	for e in events:
		if e.get("kind") == "q" and e.get("event") == "add":
			ids = [str(x).lstrip("Tt") for x in list(e.get("blocks") or []) + _led().task_ids(e.get("task"))]
			if str(n) in ids and e.get("id") not in qids:
				qids.append(e.get("id"))
	names = []
	for e in mine:
		ev = e.get("event")
		if ev == "tokens" and e.get("agent") and e["agent"] not in names:
			names.append(e["agent"])
		if ev == "check":
			out["checks"].append({"time": _when(e), "text": _rest(e)})
		if ev == "merge":
			out["files"].append({"time": _when(e), "agent": e.get("agent", ""), "files": e.get("files"), "plus": e.get("plus"),
			                     "minus": e.get("minus"), "paths": e.get("paths") or [], "state": e.get("state", "")})
		if ev == "release":
			out["release"] = {"time": _when(e), "push": e.get("push", ""), "version": e.get("version", ""), "note": e.get("note", "")}
		if ev != "add":
			rows.append({"time": _when(e), "kind": "task " + str(ev), "text": _rest(e)})
		else:
			rows.append({"time": _when(e), "kind": "task add", "text": "%s (source %s)" % (add.get("title", ""), add.get("source", "?"))})
	for q in qids:
		for e in events:
			if e.get("kind") == "q" and e.get("id") == q and e.get("event") in ("add", "asked", "answer", "superseded", "reopen"):
				text = e.get("text") or ""
				rows.append({"time": _when(e), "kind": "Q%s %s" % (q, e["event"]), "text": str(text)[:200]})
				if e["event"] == "answer":
					out["questions"].append({"id": q, "answered": _when(e), "answer": str(text)[:200]})
		if not any(x["id"] == q for x in out["questions"]):
			out["questions"].append({"id": q, "answered": "", "answer": ""})
	tokens = {}
	for e in mine:
		if e.get("event") == "tokens" and e.get("agent"):
			t = tokens.setdefault(e["agent"], {"tokens": 0, "model": ""})
			t["tokens"] += int(e.get("tokens") or 0)
			t["model"] = e.get("model") or t["model"]
	for e in (procs if procs is not None else _all_procs()):
		if n in [int(x) for x in e.get("tasks") or [] if str(x).lstrip("Tt").isdigit()] or e.get("agent") in names:
			if e.get("agent") in [a["agent"] for a in out["agents"]]:
				continue
			path, last = _status_last_line(e.get("agent", ""), e.get("status"))
			tk = tokens.get(e.get("agent"), {})
			out["agents"].append({"agent": e.get("agent", ""), "model": tk.get("model", ""), "started": e.get("added", ""), "ended": e.get("ended", ""),
			                      "tokens": tk.get("tokens"), "status_file": path, "last_line": last, "done_by": e.get("done_by", "")})
			rows.append({"time": e.get("added", ""), "kind": "agent start", "text": e.get("agent", "")})
			if e.get("ended"):
				rows.append({"time": e["ended"], "kind": "agent end", "text": "%s %s" % (e.get("agent", ""), last)})
	for a in names:	# agents known only from tokens events
		if a not in [x["agent"] for x in out["agents"]]:
			t = tokens.get(a, {})
			out["agents"].append({"agent": a, "model": t.get("model", ""), "started": "", "ended": "", "tokens": t.get("tokens"), "status_file": "",
			                      "last_line": "", "done_by": ""})
	for e in events:
		if e.get("kind") == "push" and out["release"] and str(e.get("hash", "")).startswith(str(out["release"]["push"])[:7]):
			out["pushes"].append({"time": _when(e), "hash": e.get("hash")})
	rows.sort(key=lambda r: r["time"])
	if not out["agents"]:
		out["missing"].append("no agent recorded")
	elif not any(a["last_line"] for a in out["agents"]):
		out["missing"].append("no status file found for the agents")
	if not out["files"]:
		out["missing"].append("no merge record (changed files)")
	if not out["checks"]:
		out["missing"].append("no checks recorded")
	if any(e.get("event") == "done" for e in mine):
		if not out["release"]:
			out["missing"].append("no commit/push or release recorded")
	else:
		out["missing"].append("not done yet")
	return out


def render(t, md=False):
	"""Text (or markdown with md=True) of a trace dict."""
	h = (lambda s: "\n## " + s if md else "\n" + s.upper())
	lines = [("# " if md else "") + "T%d %s" % (t["task"], t["title"]), "Request (%s, %s): %s" % (t["source"] or "?", t["added"], t["request"])]
	lines.append(h("Timeline"))
	lines += [("- " if md else "  ") + "%s  %s  %s" % (r["time"], r["kind"], r["text"]) for r in t["timeline"]]
	lines.append(h("Questions"))
	lines += [("- " if md else "  ") + "Q%s %s" % (q["id"], ("answered %s: %s" % (q["answered"], q["answer"])) if q["answered"] else "open") for q in t["questions"]] or ["  none"]
	lines.append(h("Agents"))
	for a in t["agents"]:
		lines.append(("- " if md else "  ") + "%s model=%s %s -> %s tokens=%s status=%s last=%s" % (
			a["agent"], a["model"] or "?", a["started"] or "?", a["ended"] or "?", a["tokens"] if a["tokens"] is not None else "?",
			a["status_file"] or "?", a["last_line"] or "?"))
	if not t["agents"]:
		lines.append("  none")
	lines.append(h("Changed files"))
	for f in t["files"]:
		lines.append(("- " if md else "  ") + "%s: %s file(s) +%s -%s: %s" % (f["agent"], f["files"], f["plus"], f["minus"], ", ".join(f["paths"][:20])))
	if not t["files"]:
		lines.append("  none")
	lines.append(h("Checks"))
	lines += [("- " if md else "  ") + "%s  %s" % (c["time"], c["text"]) for c in t["checks"]] or ["  none"]
	lines.append(h("Release"))
	r = t["release"]
	lines.append(("  " if not md else "- ") + ("%s push %s version %s %s" % (r["time"], r["push"] or "?", r["version"] or "?", r["note"]) if r else "none"))
	if t["missing"]:
		lines.append(h("Missing"))
		lines += [("- " if md else "  ") + m for m in t["missing"]]
	return "\n".join(lines)


def command(args):
	"""`t-trace N [--md|--json]`: print the trace of task N."""
	md, js = "--md" in args, "--json" in args
	args = [a for a in args if a not in ("--md", "--json")]
	if len(args) != 1 or not args[0].lstrip("Tt").isdigit() or (md and js):
		raise SystemExit("usage: master.py t-trace N [--md|--json]")
	t = trace(int(args[0].lstrip("Tt")))
	if t is None:
		raise SystemExit("no events for T%s (see t-list --all)" % args[0].lstrip("Tt"))
	print(json.dumps(t, indent=1, ensure_ascii=False) if js else render(t, md))
