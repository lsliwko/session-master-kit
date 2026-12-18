"""Discover independent installations and read their work without loading their code or plugins."""
import os

from smk.base import timefmt
from smk.dashboard import api_core, questions, shared


def catalog():
	"""Map stable, namespaced IDs to private routing data. The serving project needs no registration."""
	home = "machine:" + shared.P.project_id(shared.M.PROJECT)
	rows = {}
	for key, project, state in shared.submod("machine_runs").projects():
		key = "machine:" + key
		if key != home:
			config = shared.P.load_config(project, os.path.join(project, shared.M.KIT_FOLDER))
			rows[key] = (project, state, config)
	return home, rows


def names(home, rows):
	"""Return public display names only. A duplicate name gets its stable suffix in the selector."""
	return {home: shared.P.home_project_name(shared.M.PROJECT, shared.M.CONFIG),
	        **{key: shared.P.home_project_name(path, cfg) for key, (path, _, cfg) in rows.items()}}


def resolve(key, home, rows):
	"""Prefer explicit coordination keys. A folder name is a shortcut only when unambiguous."""
	if key in ("", "all", "home", home) or shared.M.PROJECTS and key in shared.M.PROJECTS.rows:
		return None
	if key in rows:
		return key
	matches = [k for k, (path, _, _) in rows.items() if os.path.basename(path) == key]
	if len(matches) == 1 and key != os.path.basename(shared.M.PROJECT):
		return matches[0]
	raise api_core.ApiError(400, "bad_request", "Project not registered or ambiguous. Run install or claim in the same state root, then choose its ID from /api/v2/meta.")


def _work(project, state, config):
	"""Replay the selected ledger or its legacy Markdown files using this installation's readers."""
	ledger = shared.ledger
	from smk.ledger import host, replay, store, views
	tooling = config.get("tooling") or {}
	q = os.path.join(project, tooling.get("questions_file", "docs/open-questions.md"))
	t = os.path.join(project, tooling.get("tasks_file", "docs/open-tasks.md"))
	path = os.path.join(project, tooling.get("ledger_file") or os.path.join(os.path.dirname(q), "ledger.jsonl"))
	author = {}
	if os.path.isfile(path):
		# Token events require activity lookups in the serving project's cache. This view only shows ledger status.
		events = [e for _, e, _ in store.read_jsonl(path, store._is_event) if e and e["event"] != "tokens"]

		def version():
			"""Resolve version waits against the installed project."""
			with open(os.path.join(project, shared.M.KIT_FOLDER, "VERSION"), encoding="utf-8") as f:
				return f.read().strip()

		with host.read_scope(PROJECTS=None, STATE=state, kit_version=version,
		                     read_procs=lambda: shared.PC.state_files().read_json(os.path.join(state, "procs.json"), [], list),
		                     status_final=lambda p, **kw: shared.M.status_final(os.path.join(project, p), **kw)):
			tasks, done = replay.ledger_replay("t", events)
			opened, answered = replay.ledger_replay("q", events, author=author)
	else:
		_, tasks, done = views._legacy_t_load(t)
		_, opened, answered = views._legacy_q_load(q)

	def item(block, task):
		"""Expose text and status only, without pictures, file references or edit actions."""
		fields, _ = questions._parse_md_fields(block)
		return {"id": ledger.t_num(block) if task else ledger.q_num(block), "title": ledger.q_title(block),
		        "status": fields.get("Status", ""), "project": fields.get("Project") or shared.P.home_project_name(project, config),
		        "task" if task else "question": fields.get("Task" if task else "Question", ""),
		        "result" if task else "answer": fields.get("Result" if task else "Answer", "")}

	return {"tasks": {"open": [item(b, True) for b in tasks], "recent_done": [item(b, True) for b in reversed(done[-20:])]},
	        "questions": {"open": [item(b, False) for b in opened],
	                      "other": [item(b, False) for b in list(author.values()) + list(reversed(answered))]}}


def panels(row, ids):
	"""Build the selected installation's read-only panels from its ledger and current master lock."""
	project, state, config = row
	if set(ids) - {"tasks", "questions", "context"}:
		raise api_core.ApiError(400, "bad_request", "Machine projects support tasks, questions and context only.")
	data = _work(project, state, config) if set(ids) - {"context"} else {}
	if "context" in ids:
		lock = shared.PC.state_files().read_json(os.path.join(state, "master.json"), {}, dict)
		status = shared.M.owner_state(lock)
		master = {k: lock.get(k) for k in ("name", "pid", "provider", "since")}
		data["context"] = {"master": dict(master, state=status, alive=status == "alive")}
	return {key: data[key] for key in ids}


def aggregate(ctx, query, row):
	"""Use the standard panel envelope for one machine project."""
	ids = (query.get("ids", [""])[0] or "tasks,questions,context").split(",")
	return {"generated_at": timefmt.format_local(), "server_id": ctx["server_id"], "page_version": api_core._page_assets()[0],
	        "panels": {key: {"version": api_core.version_of(value), "data": value} for key, value in panels(row, ids).items()}}
