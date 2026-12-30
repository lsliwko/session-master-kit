"""Read one task from the last committed revision without collecting unrelated panels."""
import copy
import os
import threading

from smk.base.binding import for_master
from smk.base import task_waits
from smk.dashboard import actions_core, api_core, api_panels, shared, snapshot_cache, task_tokens, tasks
from smk.ledger import records, replay, revisions


_lock = threading.Lock()
_latest = None
_usage_lock = threading.Lock()
_usage = None


class _Current:
	"""A published revision and its derived facts. Never mutate a reader's snapshot."""

	def __init__(self, path, archives, data, previous):
		"""Reuse a verified prefix only within one ledger and one sequence of sealed segments."""
		self.path, self.archives, self.data = path, archives, data
		if (previous and (path, archives) == (previous.path, previous.archives) and data.startswith(previous.data)
		        and (not previous.data or previous.data.endswith(b"\n"))):
			old = previous.state
			state = revisions.State()
			state.n, state.next_ids = old.n, old.next_ids.copy()
			state.values, state.versions = dict(old.values), old.versions.copy()
			state.stored = old.stored.copy()
			revisions.replay(data[len(previous.data):].splitlines(), state)
		else:
			state = revisions._restore(archives, data)
		self.state = state
		self.facts = records.facts(state)
		self.events = records.active(state, self.facts)
		self.runs = [row for _, row in records.run_rows(state)]
		self.editable = shared.ledger.editable_task_ids(events=self.events, started=shared.ledger.progress.started_ids(state))
		self.durations = shared.reporting.active_rows_from(state)
		self.done = api_panels._done_epochs(self.events)
		self.charges = [e for e in self.events if e["kind"] == "t" and (e["event"] in ("tokens", "done", "reopen", "pause", "resume")
		                or e["event"] == "status" and str(e.get("text")).lower().startswith("paused"))]
		self.links = shared.ledger.task_facts(self.facts)
		self.task_ids = {e["id"] for e in self.events if e["kind"] == "t" and e["event"] == "add"}

	def usage(self, n, registry):
		"""Reuse the run correlation across progress and description edits."""
		global _usage
		paths = [os.path.join(shared.M.STATE, name) for name in
		         ("session-stats.jsonl", "master.json", "codex-runs.jsonl", "agent-runs.jsonl", "general-settings.json")]
		key = (self.path, self.runs, self.charges, self.task_ids, registry, snapshot_cache._file_sig(*paths))
		with _usage_lock:
			if _usage is None or _usage[0] != key:
				_usage = key, task_tokens._collect_task_usage_by_id(events=self.events, runs=self.runs)
			return copy.deepcopy(_usage[1].get(n))

	def blocks(self, n, task, waits, dependencies):
		"""Replay the task, its direct dependencies and question provenance in ledger order."""
		refs = set(task.get("after", ()))
		refs.add("T%d" % n)
		questions = self.links.get(n, {}).get("q", ())
		source = self.facts if "T%d/bookmark" % n in self.state.values and "archive/T%d" % n in self.state.values else self.events
		events = [e for e in source if e["event"] == "watermark" or e["kind"].upper() + str(e["id"]) in refs
		          or (e["kind"] == "q" and e["event"] == "add" and e["id"] in questions)]
		opened, closed = replay.ledger_replay("t", events, active_waits=waits, dependencies=dependencies)
		return next(((block, is_open) for is_open, blocks in ((True, opened), (False, closed))
		             for block in blocks if shared.ledger.t_num(block) == n), (None, False))

	def questions(self, item):
		"""Resolve links and archived project labels from the same question heads as the task."""
		ids = set(item["waiting_questions"] + item["answered_questions"])
		ids.update(int(q) for q in self.links.get(item["id"], {}).get("q", ()) if str(q).isdigit())
		item["linked_questions"] = []
		for q in sorted(ids):
			ref = "Q%d" % q
			head = self.state.values.get(ref)
			if head:
				opened = head.get("turn") in ("author", "master")
				item["linked_questions"].append(dict(id=q, state="open" if opened else "answered"))
				if "archive/" + ref in self.state.values:
					project = head.get("project_id", "home") if shared.M.PROJECTS else head.get("project") or api_panels._repo_name()
					item.setdefault("archived_question_projects", {})[str(q)] = project


def _current():
	"""Catch up with dashboard and CLI commits before each read, including replacements at the same sequence."""
	global _latest
	with _lock:
		path = os.path.abspath(shared.ledger.ledger_path())
		archives, data = revisions._parts(path)
		if not _latest or (path, archives, data) != (_latest.path, _latest.archives, _latest.data):
			_latest = _Current(path, archives, data, _latest)
		return _latest


def _progress(current, n, block, is_open, agents, history):
	"""Project the current estimate and live worker observations for this task only."""
	plugin = shared.TP
	if plugin is None:
		return {}, {}
	ledger = shared.ledger
	row = ledger.progress.row(current.state.values, n)
	rows = [row] if row else []
	if callable(getattr(plugin, "project_progress", None)):
		meta = dict(open=is_open, ledger_status=ledger.q_field(block, "Status"), project_id=current.state.values["T%d" % n].get("project_id", "home"))
		for event in current.events:
			if event["kind"] == "t" and event["id"] == n and event["event"] == "resume":
				meta["resumed_at"] = ledger.epoch(event.get("ts"))
		rows = plugin.project_progress(rows, {n: meta}, agents, shared.M.REPO, shared.M)
	elif callable(getattr(plugin, "current_progress", None)):
		rows = plugin.current_progress(rows, shared.M, agents)
	return {r["task_id"]: plugin.compute_view(r) for r in rows}, history


def _detail(current, n, history):
	"""Use the shared open and completed row builders with one pinned ledger revision."""
	from smk.agents import state
	ledger = shared.ledger
	task = current.state.values.get("T%d" % n)
	waits, dependencies = {}, {}
	block, is_open = current.blocks(n, task, waits, dependencies) if task else (None, False)
	if not block:
		raise api_core.ApiError(404, "not_found", "task T%d not found" % n)
	registry = shared.M.read_procs()
	agents = [e for e in registry if e.get("kind") == "agent" and n in ledger.task_ids(e.get("tasks"))]
	progress = _progress(current, n, block, is_open, agents, history)
	preferences = {str(n): task}
	models = actions_core._load_task_model_overrides(preferences)
	usage = {n: current.usage(n, registry)}
	if is_open:
		workers = []
		for agent in agents:
			if agent.get("archived") or shared.M.entry_key(agent) != task.get("project_id", "home"):
				continue
			facts = state.resolve(agent, shared.M.REPO, shared.M.STATE, probe=shared.M.owner_state, locate=shared.M.status_abspath)
			if facts["active"]:
				workers.append(dict(agent, execution=facts["state"], wait=facts.get("wait")))
		priorities = actions_core._load_task_priority_overrides(preferences)
		_, items = tasks._collect_tasks_detail(usage, dependencies, workers, progress, priorities, models,
		                                      current=current, block=block, active_waits=waits)
		item = items[0]
		from smk.agents import workflows	# the session modules load only once the kit loader is set up
		own = [dict(agent=w["agent"], run_id=w.get("run_id"), state=w["execution"], wait=w["wait"]) for w in workers]
		item["live_workers"] = workflows.live_workers(n, own, workflows.safe_scan())
		for worker in workers:
			if worker["wait"]:
				item["blockers"].append(task_waits.worker(worker["agent"], worker["wait"]))
	else:
		item = tasks._collect_recent_done_tasks(task_usage=usage, progress=progress, only=n, model_overrides=models, current=current, block=block)[0]
	if shared.M.PROJECTS:
		item["project_id"] = task.get("project_id", "home")
	current.questions(item)
	done = current.done
	if item.get("archived"):
		done = {**done, **api_panels._done_epochs(shared.ledger.archived_task_events({n}))}
	return item, is_open, done


def read(n, include_history):
	"""Keep current reads independent of trace construction and historical progress scans."""
	try:
		current = _current()
		history = {}
		if include_history and shared.TP is not None:
			history = task_tokens._progress_history(current.state.n, n)
			if _current() is not current:
				raise api_core.ApiError(409, "conflict", "Ledger changed while loading history. Reopen History to retry.")
		item, is_open, done = _detail(current, n, history)
		if include_history:
			from smk.ledger import task_trace
			item["trace"] = for_master(task_trace, shared.submod).trace(n, events=current.facts)
		else:
			item.pop("history", None)
		return item, is_open, done
	except api_core.ApiError:
		raise
	except Exception as exc:
		raise api_core.ApiError(503, "unavailable", "Task details could not be read. Try again.") from exc
