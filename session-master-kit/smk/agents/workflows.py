"""Runs of a host's workflow tool in the master's session: agents, tokens, task links and token booking.

A run is a folder of the provider's `workflow_dir` (journal.jsonl, agent-<id>.jsonl, agent-<id>.meta.json), with
<session>/workflows/scripts/<name>-<run>.js from its start and <session>/workflows/<run>.json from its end. The layout is not a
public format: what is missing or unreadable is shown as unknown. Each file is read from where the last round stopped."""
import contextlib
import io
import json
import os
import re
import sys
import stat
import time

from smk.ledger import access
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
from smk.providers import registry as host_providers
from smk.session import home
from smk.session import master_lock
from smk.session import processes

BUDGET = 8 << 20	# bytes read per round over all files
CHUNK = 1 << 20	# bytes read from one file per round; a longer line is dropped
QUIET_SECONDS = 3600	# a run without an end record whose files nothing wrote to for this long has ended
SEEN = 64	# message ids of one transcript whose counts are remembered
ORPHAN_SECONDS = 86400	# an ended run of an earlier session without a task is told this long, then dropped
_TASK = re.compile(r"(?<![A-Za-z0-9])T(\d{1,6})(?![A-Za-z0-9])")


def _path():
	"""The record of the followed runs: task names, read positions, sums and booked tokens."""
	return os.path.join(home.STATE, "workflows.json")


def _state(sf):
	"""The record; {} only without a file, or for a damaged one, which is copied aside first. OSError when it cannot be read."""
	status, data, why = sf.load_json(_path(), dict)
	if status == "unreadable":
		raise OSError("%s could not be read (%s)" % (_path(), why))
	if status == "damaged":
		sf.backup_damaged(_path(), why)
	return data if status == "ok" else {}


def _text(value):
	"""A short plain string of an unknown field, else "?"."""
	if not isinstance(value, str):
		return "?"
	return " ".join(value.encode("utf-8", "replace").decode("utf-8").split())[:80] or "?"	# a lone surrogate cannot be printed


def _load(path, limit):
	"""The JSON object of PATH (at most LIMIT characters), else {}."""
	try:
		with open(path, encoding="utf-8", errors="replace") as f:
			data = json.loads(f.read(limit))
	except (OSError, ValueError, RecursionError):
		return {}
	return data if isinstance(data, dict) else {}


def _new_rows(path, at, budget):
	"""Yield the records of the complete lines of PATH after position AT["pos"]; AT["behind"] says that data is left."""
	try:
		size = os.path.getsize(path)
		pos = at.get("pos", 0)
		full = min(size - pos, CHUNK)
		want = min(full, budget[0])
		if full <= 0 or want <= 0:
			at["behind"] = full > 0
			return
		with open(path, "rb") as f:
			f.seek(pos)
			data = f.read(want)
	except (FileNotFoundError, NotADirectoryError):
		return
	except OSError:
		at["behind"] = True	# not readable now: asked again, the run is kept
		return
	budget[0] -= len(data)
	end = data.rfind(b"\n") + 1
	lines = data[:end].split(b"\n")
	if end and at.pop("skip", False):
		lines = lines[1:]	# the rest of a dropped line
	if not end and len(data) == CHUNK:
		end, lines, at["skip"] = len(data), [], True
	at["pos"] = pos + end
	at["behind"] = (bool(end) or want < full) and pos + end < size
	for line in lines:
		try:
			row = json.loads(line)
		except (ValueError, RecursionError):
			continue
		if isinstance(row, dict):
			yield row


def _count(prov, agent, row):
	"""Add the usage of one transcript record. A message is written several times: its last usage counts."""
	usage = prov.workflow_usage(row)
	if not usage:
		return
	key, model, effort, fresh = usage
	model = _text(model)
	agent["model"] = model
	if effort:
		agent["effort"] = _text(effort)
	seen = agent.setdefault("seen", {})	# {message id: its last count}, the latest SEEN ids
	if agent.get("last"):	# a record written before
		seen.update([agent.pop("last")])
	key = str(key)
	sums = agent.setdefault("tokens", {})
	sums[model] = sums.get(model, 0) + fresh - seen.pop(key, 0)
	seen[key] = fresh
	if len(seen) > SEEN:
		del seen[next(iter(seen))]


def _read_agents(prov, run_dir, rec, budget):
	"""Bring the agents of the run record REC up to date with the files of RUN_DIR."""
	agents = rec.setdefault("agents", {})
	try:
		names = sorted(os.listdir(run_dir))
	except OSError:
		rec["unlisted"] = True	# unread data: the run is kept
		return
	rec.pop("unlisted", None)
	for row in _new_rows(os.path.join(run_dir, "journal.jsonl"), rec.setdefault("journal", {}), budget):
		aid = row.get("agentId")
		if not isinstance(aid, str) or not re.fullmatch(r"[\w-]{1,128}", aid):
			continue
		agent = agents.setdefault(aid, {})
		if row.get("type") == "started":
			agent["done"] = False
			agent.update({k: _text(row[k]) for k in ("label", "phase") if k in row})
		elif row.get("type") == "result":
			agent["done"] = True
	for name in names:
		match = re.fullmatch(r"agent-([\w-]{1,128})\.jsonl", name)
		if not match:
			continue
		agent = agents.setdefault(match[1], {})
		if not agent.get("meta"):
			meta = _load(os.path.join(run_dir, name[:-6] + ".meta.json"), 65536)
			agent["meta"] = bool(meta)
			for key, field in (("label", "description"), ("phase", "workflowPhase"), ("model", "model")):
				if field in meta and not agent.get(key):
					agent[key] = _text(meta[field])
		for row in _new_rows(os.path.join(run_dir, name), agent.setdefault("at", {}), budget):
			_count(prov, agent, row)


def _name_and_task(session_dir, run):
	"""(name, task number or None) from the script's file name and its `meta` block, else from the run record."""
	name, texts = "", []
	scripts = os.path.join(session_dir, "workflows", "scripts")
	try:
		for entry in os.listdir(scripts):
			if entry.endswith("-%s.js" % run):
				name = entry[:-len(run) - 4]
				with open(os.path.join(scripts, entry), encoding="utf-8", errors="replace") as f:
					meta = re.search(r"\bmeta\s*=\s*\{(?:[^\n]*\}[ \t]*;?[ \t]*$|.*?^\})", f.read(8192), re.S | re.M)
				texts = [name, meta[0] if meta else ""]
	except OSError:
		pass
	if not name:
		record = _load(os.path.join(session_dir, "workflows", run + ".json"), 16 << 20)
		name = record.get("workflowName") if isinstance(record.get("workflowName"), str) else ""
		texts = [name, str(record.get("summary") or "")]
	found = re.match(r"t(\d{1,6})(?![A-Za-z0-9])", name) or next(filter(None, map(_TASK.search, texts)), None)
	return _text(name) if name else run, int(found[1]) if found else None


def _ended(prov, session_dir, run, rec, now):
	"""(ended, by its record): the run record says that the run is over, its session is gone, or nothing writes its files."""
	run_dir = os.path.join(prov.workflow_dir(session_dir), run)
	with os.scandir(run_dir) as entries:
		newest = max((e.stat().st_mtime for e in entries), default=0)
	path = os.path.join(session_dir, "workflows", run + ".json")
	try:
		written = os.path.getmtime(path)
	except OSError:
		written = None
	if written is not None and written >= newest - 5:	# a resumed run writes on after its old record
		if rec.get("record_at") != written:
			status = _load(path, 16 << 20).get("status")
			rec["record_at"], rec["record_over"] = written, isinstance(status, str) and status not in ("running", "paused")
		if rec["record_over"]:
			return True, True
	return prov.session_alive(os.path.basename(session_dir)) is False or now - newest > QUIET_SECONDS, False


def _session_dirs():
	"""{transcript folder of the master's session: provider}, for the providers that have workflow runs."""
	lock = master_lock.read_lock() or {}
	sid = lock.get("session_id")
	if not isinstance(sid, str) or not re.fullmatch(r"[\w-]{1,128}", sid):
		return {}
	roots = [home.PROJECTS.folder(k) for k in home.PROJECTS.rows] if home.PROJECTS else [home.PROJECT]
	dirs = {}
	for p in host_providers.iter_providers():
		for root in roots:
			folder = p.transcript_dir(os.fspath(root))
			if p.workflow_dir(folder):
				dirs[os.path.join(folder, sid)] = p
	return dirs


def _models(rec):
	"""{model: fresh tokens} over the agents of the run record REC."""
	models = {}
	for agent in rec.get("agents", {}).values():
		for model, n in agent.get("tokens", {}).items():
			models[model] = models.get(model, 0) + n
	return models


def scan(usage=True, now=None):
	"""Follow the runs of the master's session and the earlier ones that are not booked -> list of runs. USAGE False: only task and
	ended, no agent file is read."""
	now = time.time() if now is None else now
	dirs = _session_dirs()
	sf = PC.state_files()
	if not os.path.isfile(_path()) and not any(os.path.isdir(p.workflow_dir(d)) for d, p in dirs.items()):
		return []
	with sf.locked(_path(), wait=sf.HOOK_WAIT):
		state = _state(sf)
		before = json.dumps(state, sort_keys=True)
		runs = state.setdefault("runs", {})
		for session_dir, prov in dirs.items():
			try:
				names = os.listdir(prov.workflow_dir(session_dir))
			except OSError:
				continue
			for run in names:
				if re.fullmatch(r"wf_[\w-]{1,64}", run):
					runs.setdefault(run, {}).update(dir=session_dir, provider=prov.NAME)
		budget, out = [BUDGET], []
		for run, rec in sorted(runs.items()):
			session_dir, prov = rec["dir"], host_providers.get_provider(rec["provider"])
			run_dir = os.path.join(prov.workflow_dir(session_dir), run)
			try:
				there = stat.S_ISDIR(os.stat(run_dir).st_mode)
			except (FileNotFoundError, NotADirectoryError):
				there = False
			except OSError:	# not readable now: kept
				continue
			if not there:
				if session_dir not in dirs:
					del runs[run]
				continue
			try:
				if not rec.get("task"):
					rec["name"], rec["task"] = _name_and_task(session_dir, run)
				ended, recorded = _ended(prov, session_dir, run, rec, now)
				if usage:
					_read_agents(prov, run_dir, rec, budget)
				task = state.get("tasks", {}).get(run) or rec.get("task")
				orphan = ended and session_dir not in dirs and not task
				rec["orphan_at"] = (rec.get("orphan_at") or now) if orphan else None
				if (orphan and now - rec["orphan_at"] > ORPHAN_SECONDS
				        or usage and ended and session_dir not in dirs and not rec.get("unlisted") and rec.get("booked") and rec["booked"] == _models(rec)
				        and not any(a.get("at", {}).get("behind") for a in rec.get("agents", {}).values())):
					del runs[run]
					continue
				agents, models = [], _models(rec)
				for aid, a in rec.get("agents", {}).items():
					agents.append(dict(id=aid, label=a.get("label") or "?", phase=a.get("phase") or "?", model=a.get("model") or "?",
					                   effort=a.get("effort") or "?", tokens=sum(a["tokens"].values()) if "tokens" in a else None,
					                   state="DONE" if a.get("done") else "STOPPED" if ended else "RUNNING"))
				behind = not usage or rec.get("unlisted", False) or any(a.get("at", {}).get("behind") for a in rec.get("agents", {}).values())
				out.append(dict(run=run, name=rec.get("name") or run, task=task, ended=ended, recorded=recorded,
				                current=session_dir in dirs, behind=behind, agents=agents, models=models,
				                tokens=sum(models.values()), booked=dict(rec.get("booked", {}))))
			except Exception:
				continue	# one unreadable run never hides the others
		if json.dumps(state, sort_keys=True) != before:
			sf.write_file(_path(), json.dumps(state))
	return out


def safe_scan(usage=True):
	"""scan(), or [] when it fails: a run of an unknown shape never breaks a page or a command."""
	try:
		return scan(usage)
	except Exception:
		return []


def live_workers(task, workers, found):
	"""The live workers of TASK: WORKERS (registry rows) and the running agents of its live runs; a live run without one is itself
	a worker."""
	out = list(workers)
	for r in found:
		if r["task"] == task and not r["ended"]:
			names = ["%s/%s" % (r["run"], a["id"]) for a in r["agents"] if a["state"] == "RUNNING"] or [r["run"]]
			out += [dict(agent=name, run_id=r["run"], state="RUNNING", wait=None) for name in names]
	return out


def live_tasks():
	"""Numbers of the tasks with a run that has not ended."""
	return {r["task"] for r in safe_scan(usage=False) if r["task"] and not r["ended"]}


def assign(run, task):
	"""Name the task of RUN (master only)."""
	sf = PC.state_files()
	with sf.locked(_path()):
		state = _state(sf)
		state.setdefault("tasks", {})[run] = task
		sf.write_file(_path(), json.dumps(state))


def _booking_id(run, model):
	"""A stable run key even for model names containing punctuation."""
	import hashlib
	return "workflow-" + hashlib.sha256(json.dumps([run, model]).encode()).hexdigest()


def _had(events, run, model):
	"""Tokens that the ledger's own events hold for the run ids of RUN and MODEL."""
	rid = "%s:%s" % (run, model)
	prefix = _booking_id(run, model) + "."
	return sum(e.get("tokens") or 0 for e in events
	           if e.get("event") == "tokens" and (e.get("run_id") == rid or str(e.get("run_id")).startswith((rid + ":", prefix))))


def book():
	"""Book the tokens of each ended run with a task, once per run and model (master only; else nothing happens). Prints nothing on
	stdout: a prompt hook reads that."""
	try:
		ready = [r for r in scan() if r["ended"] and r["task"] and not r["behind"]
		         and any(n > r["booked"].get(m, 0) for m, n in r["models"].items())]
		if not ready or master_lock.master_blocks(processes.session_pid()):
			return
		ledger = access.current(_submod)
		_, opened, closed = ledger.t_load()
		known = {ledger.t_num(b) for b in opened + closed}
		for r in ready:
			if r["task"] not in known:
				continue
			events = ledger.ledger_events(False)
			for model, total in r["models"].items():
				had = _had(events, r["run"], model)
				if total <= had:
					continue
				with contextlib.redirect_stdout(io.StringIO()):
					ledger.task_tokens_add([r["task"]], total - had, agent=r["run"], model=None if model == "?" else model, agent_kind="workflow",
					                       strict=False, run_id=f'{_booking_id(r["run"], model)}.{had}')
			events = ledger.ledger_events(False)
			done = {m: _had(events, r["run"], m) for m in r["models"]}
			sf = PC.state_files()
			with sf.locked(_path()):
				state = _state(sf)
				state.get("runs", {}).get(r["run"], {}).setdefault("booked", {}).update(done)
				sf.write_file(_path(), json.dumps(state))
	except Exception as ex:
		print("WARNING: workflow tokens not booked (%s)" % (str(ex)[:160] or type(ex).__name__), file=sys.stderr)


def _tokens(n):
	"""A token count for a text line."""
	return "? tokens" if n is None else "{:,} tokens".format(n)


def _status(r):
	"""The state word of a run."""
	return "RUNNING" if not r["ended"] else "ENDED" if r["recorded"] else "ENDED, no record"


def lines(show_all=False):
	"""Text lines of the runs for status-all and procs: live runs, ended runs without a task, with SHOW_ALL every run."""
	out = []
	for r in safe_scan():
		if r["ended"] and not r["task"] and not r["current"]:
			out.append("workflow %s ended without a task: %s not booked, name it with `master.py workflow %s N`"
			           % (r["run"], _tokens(r["tokens"]), r["run"]))
			continue
		if not (show_all or not r["ended"] or not r["task"]):
			continue
		running = sum(a["state"] == "RUNNING" for a in r["agents"])
		task = "T%d" % r["task"] if r["task"] else "no task (master.py workflow %s N)" % r["run"]
		out.append("%s workflow %s %s %s: %d running, %d done, %s" % (task, r["name"], r["run"], _status(r),
		           running, sum(a["state"] == "DONE" for a in r["agents"]), _tokens(r["tokens"])))
		out += ["    %s [%s] %s effort %s, %s, %s" % (a["label"], a["phase"], a["model"], a["effort"], _tokens(a["tokens"]), a["state"].lower())
		        for a in r["agents"]]
	return [PC.terminal_text(line) for line in out]


def proc_rows(found):
	"""Rows of the agents view for the runs of the master's session, and the live ones of earlier sessions, out of FOUND."""
	rows = []
	for r in found:
		if r["ended"] and not r["current"]:
			continue
		for a in r["agents"]:
			rows.append(dict(kind="agent", source="workflow", name="%s/%s" % (r["run"], a["id"]), owner="", devices=[], status="",
			                 state=a["state"], model=a["model"], effort=a["effort"], run_id=r["run"],
			                 what="workflow %s, %s [%s], %s%s" % (r["name"], a["label"], a["phase"], _tokens(a["tokens"]),
			                                                     ("" if r["task"] else ", no task") + (", ended, no record" if r["ended"] and not r["recorded"] else "")),
			                 **({"tasks": [r["task"]]} if r["task"] else {})))
	return rows
