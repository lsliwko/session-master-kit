"""Validate and run bounded index requests for the MCP search tools."""
import contextlib
import functools
import io
import json
import os
import sqlite3
import sys
import time

from smk.dashboard import shared
from smk.search import queries
from smk.search.queries import MAX_LIMIT, MAX_QUERY_LENGTH, QUERY_OPS


SCRIPTS = {"code": "code-search.py", "docs": "doc-search.py"}
MAX_SOURCE_LINES = 2000
MAX_PICK = 1000000


def query_options(kind, params):
	"""Validate an MCP query and return the operation and normalized worker options."""
	op = params.get("op", "q")
	if op not in QUERY_OPS[kind]:
		raise ValueError("invalid index operation")
	limit = params.get("limit")
	if "limit" in params:
		limit = queries.limit(limit if type(limit) is int else None)
	fields = {"query", "file"} if op == "section" else {"query"}
	optional = {"op", "limit"}
	options = {"limit": limit}
	if op == "local":
		options["adapter"] = queries.adapter(params.get("adapter"))
		optional.add("adapter")
	if op == "decision" and "since" in params:
		options["since"] = queries.date(params["since"])
		optional.add("since")
	boolean = {("code", "writers"): "no_init", ("docs", "q"): "hybrid"}.get((kind, op))
	if boolean and boolean in params:
		flag = params[boolean]
		if type(flag) is not bool:
			raise ValueError(f"{boolean} must be a boolean")
		options[boolean] = flag
		optional.add(boolean)
	if op == "show":
		optional.update(("pick", "lines"))
	if params.keys() - optional != fields:
		raise ValueError(f"expected query and, for section only, file (1-{MAX_QUERY_LENGTH} characters each)")
	options["q"] = queries.text(params["query"])
	if op in ("toc", "usage"):
		queries.relative(options["q"])
	if op == "section":
		options["file"] = queries.text(params["file"])
	if op == "show":
		if "lines" in params and limit is not None:
			raise ValueError("use either lines or limit for show")
		for field, maximum in (("pick", MAX_PICK), ("lines", MAX_SOURCE_LINES)):
			if field not in params:
				continue
			value = params[field]
			if type(value) is not int or not 1 <= value <= maximum:
				raise ValueError(f"{field} must be 1-{maximum}")
			options[field] = value
	return op, options


def _inside(root, path):
	"""Accept only forward-slash project paths resolving inside the project, including deleted files."""
	if path.startswith("/") or ".." in path.split("/") or any(ch in path for ch in ("\\", ":", "\0")):
		return False
	try:
		target = os.path.realpath(os.path.join(root, path))
		return target != root and os.path.commonpath((root, target)) == root
	except (OSError, ValueError):
		return False


def _query(tool, db, kind, op, allowed, q, limit, file=None, pick=None, lines=None, no_init=False, since=None, adapter=None, hybrid=None):
	"""Call the same command functions as the CLI against one read-only WAL snapshot."""
	allowed = functools.lru_cache(maxsize=1024)(allowed)

	def checked_row(cursor, row):
		"""Check actual matches too, including file suffix matches in a pre-existing index."""
		for i, column in enumerate(cursor.description):
			if column[0] == "path" and not allowed(row[i]):
				raise PermissionError
		return row

	db.row_factory = checked_row
	argv = [op, "--no-index"]
	if no_init:
		argv.append("--no-init")
	if hybrid is not None:
		argv.append("--hybrid" if hybrid else "--no-hybrid")
	if since:
		argv.extend(["--since", since])
	if op == "show":
		if pick is not None:
			argv.extend(["--pick", str(pick)])
		if lines is not None or limit is not None:
			argv.extend(["--lines", str(lines if lines is not None else limit)])
	elif op == "refs":
		argv.extend(["-n", str(limit or MAX_LIMIT)])
	elif limit and op not in ("outline", "section"):
		argv.extend(["-k" if op == "q" else "-n", str(limit)])
	args = tool.parse_args(argv + ["--"] + [x for x in (file, adapter, q) if x is not None])
	if op == "outline":
		args.limit = limit or MAX_LIMIT
	if op == "show":
		args.choice_limit = MAX_LIMIT
	start = time.perf_counter()
	with contextlib.redirect_stdout(io.StringIO()) as output:
		count = args.f(args, c=db)
	tool._record_sqlite_metric(op, (time.perf_counter() - start) * 1000, result_count=count)
	return {"index": kind, "op": op, "count": count, "text": output.getvalue()}


def run(kind, op, options, *, resolve_project=False):
	"""Check the configured database and its owner before using the project's search tool."""
	providers = shared._kit_loader().providers(shared.KIT)
	registry = providers.project_registry(shared.KIT)
	options = dict(options)
	key = options.pop("project", None)
	if not registry and key is None:
		return _run(kind, op, options, resolve_project)
	key = key if key is not None else registry.current()
	if not registry or not isinstance(key, str) or (key not in registry.rows and key != "all"):
		return {"error": [400, "bad_request", "unknown project"]}
	prior = os.environ.get("SESSION_MASTER_PROJECT_ID")
	results = []
	try:
		for target in (registry.rows if key == "all" else [key]):
			os.environ["SESSION_MASTER_PROJECT_ID"] = target
			data = _run(kind, op, options, True)
			if "error" in data:
				data["error"][2] = "[" + target + "] " + data["error"][2]
				return data
			data["project_id"] = target
			if "text" in data:
				data["text"] = "[" + target + "]\n" + data["text"]
			results.append(data)
	finally:
		if prior is None:
			os.environ.pop("SESSION_MASTER_PROJECT_ID", None)
		else:
			os.environ["SESSION_MASTER_PROJECT_ID"] = prior
	if key != "all":
		return results[0]
	return {"index": kind, "op": results[0]["op"], "count": sum(r["count"] or 0 for r in results),
	        "text": "\n".join(r["text"] for r in results), "projects": results}


def _run(kind, op, options, resolve_project):
	"""Execute one request with the selected project and its own read snapshot."""
	root = os.path.realpath(os.getcwd())
	script = SCRIPTS[kind]
	source = os.path.join(shared.KIT, script)
	if not os.path.isfile(source):
		return {"error": [503, "unavailable", script + " is not installed"]}
	tool = shared._kit_loader().load("smk_index_" + kind, source)
	if resolve_project:
		root = os.path.realpath(tool.main_repo(tool.find_project()))
	if kind == "code":
		tool.load_config(root)

	def allowed(path):
		"""Apply the same boundary to explicit paths and to the paths of result rows."""
		return _inside(root, path)

	paths = set()
	if op == "section":
		paths.add(options["file"])
	if op in ("outline", "toc", "usage"):
		paths.add(options["q"])
	if op == "local" and options["adapter"] not in tool.CFG.get("queries", {}):
		return {"error": [400, "bad_request", "unknown project query"]}
	if not all(allowed(path) for path in paths):
		return {"error": [400, "bad_request", "expected a relative path inside the project"]}
	path = tool.db_path()
	missing = {"error": [404, "not_found", "index missing or incomplete; run " + script + " index"]}
	if not os.path.isfile(path):
		return missing
	uri = tool._registry().sqlite_ro_uri(path)
	with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
		db.execute("begin")
		if not db.execute("select 1 from sqlite_master where type='table' and name='meta'").fetchone():
			return missing
		meta = dict(db.execute("select k,v from meta"))
		if not meta.get("last_index") or not meta.get("root"):
			return missing
		if os.path.normcase(os.path.realpath(meta["root"])) != os.path.normcase(root):
			return {"error": [409, "conflict", "index belongs to a different project"]}
		try:
			return _query(tool, db, kind, op, allowed, **options)
		except PermissionError:
			return {"error": [409, "conflict", "index contains a path outside the project; run " + script + " index"]}


if __name__ == "__main__":
	print(json.dumps(run(sys.argv[1], sys.argv[2], json.load(sys.stdin), resolve_project="--resolve-project" in sys.argv[3:])))
