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
	return _unique(events)


def _unique(events):
	"""Drop exact repeats, as an archive replayed into the live ledger holds the same events twice; order is kept."""
	seen, out = set(), []
	for e in events:
		key = json.dumps(e, sort_keys=True, default=str)
		if key not in seen:
			seen.add(key)
			out.append(e)
	return out


def _question_ids(events, n):
	"""Question numbers of task N in first-seen order: questions added with the task or as a blocker, and every question linked to
	the task later (`t-link --q`) or waited on."""
	ids = []

	def add(q):
		"""Append question Q to the result list once, ignoring empty ids."""
		if q not in ids and q not in (None, ""):
			ids.append(q)
	for e in events:
		if e.get("kind") == "q" and e.get("event") == "add":
			if str(n) in [str(x).lstrip("Tt") for x in list(e.get("blocks") or []) + _led().task_ids(e.get("task"))]:
				add(e.get("id"))
		elif e.get("kind") == "t" and str(e.get("id")) == str(n) and e.get("event") in ("link", "wait") and e.get("q") not in (None, ""):
			for q in (e["q"] if isinstance(e["q"], (list, tuple)) else [e["q"]]):
				try:
					add(int(q))
				except (TypeError, ValueError):
					add(q)
	return ids


def _deciding(events, q):
	"""(deciding answer event, its handling receipt or None) of question Q: the last answer, and the receipt written for that answer
	(matched by answer id; without ids the first receipt after the answer)."""
	answers = [e for e in events if e.get("kind") == "q" and e.get("id") == q and e.get("event") == "answer"]
	if not answers:
		return None, None
	ans = answers[-1]
	after = False
	for e in events:
		if e is ans:
			after = True
		elif e.get("kind") == "q" and e.get("id") == q and e.get("event") == "handled":
			if ans.get("answer_id"):
				if e.get("answer_id") == ans["answer_id"]:
					return ans, e
			elif after:
				return ans, e
	return ans, None


def _check_text(e):
	"""One line for a check event: counts of a manual `t-check`, or scope, outcome and batch of a merge attempt."""
	if e.get("batch") is None:
		return _rest(e)
	jobs = e.get("jobs") or []
	return "batch %s: %s checks %s (%d job%s in the batch)%s" % (e["batch"], e.get("scope", "?"), e.get("outcome", "?"), len(jobs),
	                                                           "" if len(jobs) == 1 else "s", " " + str(e["tests"]) if e.get("tests") else "")


def _batch_notes(checks):
	"""Notes on merge batches: a failed batch belongs to all its jobs, and a later targeted pass is not a full pass."""
	notes = []
	failed = [c for c in checks if c.get("outcome") == "failed" and c.get("scope") == "default"]
	for c in failed:
		later = [d for d in checks if d.get("batch") != c["batch"] and d.get("scope") == "targeted" and d.get("outcome") == "passed"
		         and (d.get("ts") or "") >= (c.get("ts") or "")]
		full = [d for d in checks if d.get("batch") != c["batch"] and d.get("scope") == "default" and d.get("outcome") == "passed"
		        and (d.get("ts") or "") >= (c.get("ts") or "")]
		if full:
			continue
		note = "batch %s failed" % c["batch"]
		note += ", only targeted checks rerun" if later else ", no rerun recorded"
		notes.append(note + " (shared by %s; not blamed on one job)" % ", ".join(c.get("jobs") or ["its jobs"]))
	return notes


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
	events = _all_events() if events is None else _unique(events)
	mine = [e for e in events if e.get("kind") == "t" and str(e.get("id")) == str(n)]
	if not mine:
		return None
	add = next((e for e in mine if e.get("event") == "add"), {})
	out = {"task": n, "title": add.get("title", ""), "request": add.get("text", ""), "source": add.get("source", ""), "added": _when(add),
	       "timeline": [], "agents": [], "questions": [], "files": [], "checks": [], "batch_notes": [], "pushes": [], "release": None, "missing": []}
	rows = out["timeline"]
	qids = _question_ids(events, n)
	names = []
	for e in mine:
		ev = e.get("event")
		if ev == "tokens" and e.get("agent") and e["agent"] not in names:
			names.append(e["agent"])
		if ev == "check":
			out["checks"].append({"time": _when(e), "text": _check_text(e), "batch": e.get("batch"), "scope": e.get("scope"),
			                      "outcome": e.get("outcome"), "jobs": e.get("jobs") or [], "ts": e.get("ts") or ""})
		if ev == "merge":
			out["files"].append({"time": _when(e), "agent": e.get("agent", ""), "files": e.get("files"), "plus": e.get("plus"),
			                     "minus": e.get("minus"), "paths": e.get("paths") or [], "state": e.get("state", "")})
		if ev == "release":
			out["release"] = {"time": _when(e), "push": e.get("push", ""), "version": e.get("version", ""), "note": e.get("note", "")}
		if ev != "add":
			rows.append({"time": _when(e), "kind": "task " + str(ev), "text": _check_text(e) if ev == "check" else _rest(e)})
		else:
			rows.append({"time": _when(e), "kind": "task add", "text": "%s (source %s)" % (add.get("title", ""), add.get("source", "?"))})
	for q in qids:
		ans, receipt = _deciding(events, q)
		seen = set()
		for e in events:
			if e.get("kind") != "q" or e.get("id") != q:
				continue
			if e.get("event") in ("add", "asked", "superseded", "reopen") or e is ans or e is receipt:
				if id(e) in seen:
					continue
				seen.add(id(e))
				text = e.get("text") or ""
				if e is receipt:
					text = "handled by %s%s" % (e.get("by") or "?", (": " + str(e["note"])) if e.get("note") else "")
				rows.append({"time": _when(e), "kind": "Q%s %s%s" % (q, e["event"], " (deciding)" if e is ans else ""), "text": str(text)[:200]})
		if ans is not None:
			out["questions"].append({"id": q, "answered": _when(ans), "answer": str(ans.get("text") or "")[:200],
			                         "handled_by": (receipt or {}).get("by", ""), "handled_at": _when(receipt) if receipt else "",
			                         "reopened": any(e.get("kind") == "q" and e.get("id") == q and (e["event"] == "reopen" or _led()._asks_author(e))
			                                         for e in events[events.index(ans) + 1:])})
		else:
			out["questions"].append({"id": q, "answered": "", "answer": "", "handled_by": "", "handled_at": ""})
	tokens = {}	# (agent, run id or None) -> counts; events with a run id stay apart per run, those without one are never assigned to a run
	for e in mine:
		if e.get("event") == "tokens" and e.get("agent"):
			t = tokens.setdefault((e["agent"], e.get("run_id") or None), {"tokens": None, "model": ""})	# None = no count recorded (not 0)
			if e.get("tokens") is not None:
				t["tokens"] = (t["tokens"] or 0) + int(e["tokens"])
			t["model"] = e.get("model") or t["model"]

	matched, seen_runs = [], set()	# registry entries of this task; one entry per (agent, run id)
	for e in (procs if procs is not None else _all_procs()):
		linked = [int(x) for x in e.get("tasks") or [] if str(x).lstrip("Tt").isdigit()]
		ident = (e.get("agent"), e.get("run_id") or None)
		# an entry explicitly linked only to other tasks joins this one only through token events of its own run id
		if n in linked or (e.get("agent") in names and (not linked or (ident[1] and ident in tokens))):
			if ident not in seen_runs:
				seen_runs.add(ident)
				matched.append(e)
	runs_of = {}
	for e in matched:
		runs_of[e.get("agent")] = runs_of.get(e.get("agent"), 0) + 1

	def run_tokens(agent, run):
		"""Return (bucket key, counts) of the token events of this agent run: its own run id; the events without a run id only when this
		is the agent's single run on the task (with several runs they cannot be told apart and stay a separate row); no counts for a
		run that other runs' events cannot be assigned to."""
		mine_keys = [k for k in tokens if k[0] == agent]
		sole = runs_of.get(agent, 0) == 1
		if run and (agent, run) in tokens:
			return (agent, run), tokens[(agent, run)]
		if run and any(k[1] for k in mine_keys):
			return None, {}
		if (agent, None) in tokens and sole:
			return (agent, None), tokens[(agent, None)]
		if not run and sole and len(mine_keys) == 1:
			return mine_keys[0], tokens[mine_keys[0]]
		return None, {}
	used = set()
	for e in matched:
		path, last = _status_last_line(e.get("agent", ""), e.get("status"))
		key, tk = run_tokens(e.get("agent"), e.get("run_id") or None)
		if key:
			used.add(key)
		out["agents"].append({"agent": e.get("agent", ""), "model": tk.get("model", ""), "started": e.get("added", ""), "ended": e.get("ended", ""),
		                      "tokens": tk.get("tokens"), "status_file": path, "last_line": last, "done_by": e.get("done_by", ""),
		                      "run_id": e.get("run_id") or ""})
		if e.get("done") and tk.get("tokens") is None:
			out["missing"].append("no token count recorded for agent %s" % e.get("agent", ""))
		rows.append({"time": e.get("added", ""), "kind": "agent start", "text": e.get("agent", "")})
		if e.get("ended"):
			rows.append({"time": e["ended"], "kind": "agent end", "text": "%s %s" % (e.get("agent", ""), last)})
	for key, t in tokens.items():	# runs known only from tokens events
		if key not in used:
			out["agents"].append({"agent": key[0], "model": t.get("model", ""), "started": "", "ended": "", "tokens": t.get("tokens"), "status_file": "",
			                      "last_line": "", "done_by": "", "run_id": key[1] or ""})
	for e in events:
		if e.get("kind") == "push" and out["release"] and str(e.get("hash", "")).startswith(str(out["release"]["push"])[:7]):
			out["pushes"].append({"time": _when(e), "hash": e.get("hash")})
	out["batch_notes"] = _batch_notes([c for c in out["checks"] if c.get("batch") is not None])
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
	lines += [("- " if md else "  ") + "Q%s %s%s" % (q["id"], ("answered %s: %s" % (q["answered"], q["answer"])) if q["answered"] else "open",
	                                               (", handled by %s %s" % (q.get("handled_by"), q.get("handled_at"))) if q.get("handled_by") else
	                                               (", not handled yet" if q["answered"] and not q.get("reopened") else "")) for q in t["questions"]] or ["  none"]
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
	lines += [("- " if md else "  ") + note for note in t.get("batch_notes", [])]
	lines.append(h("Release"))
	r = t["release"]
	lines.append(("  " if not md else "- ") + ("%s push %s version %s %s" % (r["time"], r["push"] or "?", r["version"] or "?", r["note"]) if r else "none"))
	if t["missing"]:
		lines.append(h("Missing"))
		lines += [("- " if md else "  ") + m for m in t["missing"]]
	return "\n".join(lines)


def command(args):
	"""`t-trace N [--md|--json]`: print the trace of task N."""
	from smk.base.errors import KitError
	md, js = "--md" in args, "--json" in args
	args = [a for a in args if a not in ("--md", "--json")]
	if len(args) != 1 or not args[0].lstrip("Tt").isdigit() or (md and js):
		raise KitError("usage: master.py t-trace N [--md|--json]")
	t = trace(int(args[0].lstrip("Tt")))
	if t is None:
		raise KitError("no events for T%s (see t-list --all)" % args[0].lstrip("Tt"))
	print(json.dumps(t, indent=1, ensure_ascii=False) if js else render(t, md))
