"""SQLite file selection shared by search, maintenance, hooks and reporting."""
import os

from smk.project import folders


def _configured(project, value, default):
	"""Resolve a configured file from the project root without touching the filesystem."""
	if isinstance(value, str) and value.strip():
		return os.path.abspath(os.path.join(project, os.path.expanduser(value)))
	return default


def indexes(project, config, rag, projects=None, key="home"):
	"""Keep registered projects isolated from the home index settings and environment."""
	if projects:
		rag = projects.index(key)
	paths = {"code": os.path.join(rag, "code.sqlite"), "doc": os.path.join(rag, "docs.sqlite")}
	if key == "home":
		for kind in paths:
			section = config.get(kind + "_search")
			value = section.get("db") if isinstance(section, dict) else None
			paths[kind] = _configured(project, value, paths[kind])
		if os.environ.get("CODE_SEARCH_DB"):
			paths["code"] = os.path.abspath(os.path.expanduser(os.environ["CODE_SEARCH_DB"]))
	return paths


def embedding(project, config, state):
	"""Return the shared embedding cache, independent of the active search project."""
	section = config.get("helper_llm") if isinstance(config, dict) else None
	value = section.get("embed_db") if isinstance(section, dict) else None
	return _configured(project, value, None) or os.path.join(folders.shared_database_folder(project, state), "helper-embed.sqlite")


def metric_name(path, state, kind, rag=None):
	"""Report paths relative to state. Distinguish external files without exposing local directories."""
	try:
		rel = os.path.relpath(path, state).replace(os.sep, "/")
		if not rel.startswith("../"):
			return rel
	except ValueError:  # different drives
		pass
	name = os.path.basename(path)
	if kind == "helper":
		return "helper/" + name
	if path == os.path.join(rag, "docs.sqlite" if kind == "doc" else "code.sqlite"):
		return name
	return "rag/" + kind + "/" + name
