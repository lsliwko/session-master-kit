"""After a broad grep for a name of the code index: the matching index command (advice only).

At most once per name and three times per session (marker files); plain text, logs and docs get no hint."""
import os
import re

SESSION_HINTS = 3
NAME = re.compile(r"(?:(?:class|interface|enum|extends|implements|new|def|func|fun)\s+|::|\.)?([A-Za-z_][A-Za-z0-9_]{3,})(?:\(|\b)?$")
PLAIN = re.compile(r"(?:\\b|\\<|\\>|\^|\$|\\s[*+]?|\[\[:space:\]\][*+]?)")
NOT_CODE = re.compile(r"\.(?:log|jsonl|md|txt|json|csv|out|xml|html)\b|(?:^|[/\s=])(?:docs?|logs?)(?:/|$)", re.I)
RECURSIVE = re.compile(r"-[a-zA-Z]*[rR][a-zA-Z]*$|--(?:dereference-)?recursive$")
CALLABLE = ("method", "function", "ctor")


def names(pattern):
	"""The identifiers a grep PATTERN asks for: empty when any of its alternatives is plain text."""
	out = []
	for part in re.split(r"\\?\|", pattern):
		part = PLAIN.sub(lambda m: " " if m[0].startswith(("\\s", "[[")) else "", part).replace("\\.", ".").replace("\\(", "(").strip()
		match = NAME.match(part.strip("() "))
		if not match:
			return []
		out.append(match[1])
	return out


def searches(tool, tool_input, cwd):
	"""(pattern, searched paths) of each broad code search in one tool call."""
	if tool == "Grep":
		path = tool_input.get("path") or "."
		text = " ".join(str(tool_input.get(k) or "") for k in ("glob", "type"))
		if not os.path.isfile(os.path.join(cwd, path)) and not NOT_CODE.search(path + " " + text):
			yield str(tool_input.get("pattern") or ""), [path]
		return
	command = tool_input.get("command") or tool_input.get("cmd")
	if not command or not ("grep" in str(command) or "rg " in str(command)):
		return
	from smk.search import index_use
	for kind, exe, args in index_use.shell_calls(command):
		if kind != "greps" or not (exe == "rg" or (exe in ("grep", "egrep", "fgrep") and any(RECURSIVE.match(a) for a in args))):
			continue
		if any(a in ("--files", "--help", "--version") or NOT_CODE.search(a) for a in args if a.startswith("-")):
			continue
		values = [a for a in args if not a.startswith("-")]
		given = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "-e"]
		pattern, paths = ("|".join(given), [v for v in values if v not in given]) if given else (values[0] if values else "", values[1:])
		paths = paths or ["."]
		if pattern and not any(NOT_CODE.search(p) or os.path.isfile(os.path.join(cwd, p)) for p in paths):
			yield pattern, paths


def _claim(state, sid, name):
	"""True when this session may get the hint for NAME: not yet given, and fewer than SESSION_HINTS so far."""
	folder = os.path.join(state, "index-hints")
	lead = re.sub(r"[^A-Za-z0-9-]", "_", sid)[-48:] + "-name-"
	os.makedirs(folder, exist_ok=True)
	if sum(entry.startswith(lead) for entry in os.listdir(folder)) >= SESSION_HINTS:
		return False
	try:
		with open(os.path.join(folder, lead + name), "x"):
			return True
	except FileExistsError:
		return False


def hint(data, tool, tool_input, state, database, search_dir):
	"""The hint text for one tool call, or "". DATABASE() is the path of the code index; it is asked only for a broad grep."""
	sid = str(data.get("session_id") or data.get("transcript_path") or "")
	if not sid or tool not in ("Bash", "Grep") or not isinstance(tool_input, dict):
		return ""
	cwd = data.get("cwd") or os.getcwd()
	wanted = [name for pattern, _ in searches(tool, tool_input, cwd) for name in names(pattern)]
	if not wanted:
		return ""
	path = database()
	if not os.path.isfile(path):
		return ""
	import sqlite3
	from urllib.parse import quote	# urllib.request costs some 20 ms to import
	db = sqlite3.connect("file:" + quote(os.path.abspath(path).replace(os.sep, "/"), safe="/:") + "?mode=ro", uri=True, timeout=0)
	try:
		for name in dict.fromkeys(wanted):
			kinds = {kind for kind, in db.execute("select distinct kind from sym where name=?", (name,))}
			if not kinds & {"class", *CALLABLE} or not _claim(state, sid, name):
				continue
			tool_name = "python3 -I %s/code-search.py" % search_dir.rstrip("/")
			what, commands = ("class", ("def", "uses", "hier")) if "class" in kinds else ("method", ("def", "callers"))
			return (f"HINT: {name} is a {what} in the code index: " + "; ".join(f"{tool_name} {c} {name}" for c in commands)
			        + " (in a working copy set SESSION_MASTER_SEARCH_COPY to its top folder)")
	finally:
		db.close()
	return ""
