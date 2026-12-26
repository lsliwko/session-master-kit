"""Parse an edited .py or .json file after the edit; say something only for a syntax error. Used by post-hook and context-cap."""
import json
import os
import re
import stat
import sys
import warnings

from smk.base import platform_compat as PC
from smk.hooks import edit_paths
from smk.project import registry
from smk.session import tier_notice

LIMIT_BYTES = 1 << 20	# read in one call at most, over all its files
# .json files that their readers take with comments or trailing commas
_JSONC_NAMES = re.compile(r"(?:[tj]sconfig(?:[.-].*)?|\.?devcontainer)\.json", re.I)


def _parse_error(path, source):
	"""(line, message) of the syntax error of SOURCE (the bytes of a .py or .json file), else None."""
	try:
		if path.endswith(".py"):
			with warnings.catch_warnings():	# a warning is no error, also where warnings are errors
				warnings.simplefilter("ignore")
				compile(source, path, "exec", dont_inherit=True)	# in memory: nothing runs, no bytecode file
		elif source.strip():
			json.loads(source)
	except SyntaxError as ex:
		return ex.lineno, "%s (Python %d.%d)" % (ex.msg, *sys.version_info[:2])
	except json.JSONDecodeError as ex:
		# strings are matched first, so "//" in a URL is no comment
		if any(m.group().startswith("/") for m in re.finditer(r'"(?:[^"\\\n]|\\.)*"|//|/\*', ex.doc)):
			return None
		return ex.lineno, ex.msg
	except UnicodeDecodeError as ex:
		return None, "not valid %s" % ex.encoding
	except (ValueError, RecursionError, MemoryError, SystemError):	# limits of this parser, not faults of the file
		return None
	return None


def _roots(record):
	"""The folders whose files are read: the project and the registered ones, and the work folder and copy of this agent's job
	(as workdirs.in_own_work, which needs the whole session code)."""
	folders = [record.path] + [row["folder"] for row in (record.registry.rows.values() if record.registry else ())]
	roots = [registry.canonical(folder) for folder in folders]
	job = os.environ.get("SMK_AGENT_JOB") or ""
	if job and job not in (".", "..") and "/" not in job and os.sep not in job:
		work = (record.config.get("tooling") or {}).get("agent_cache_dir")
		work = os.path.join(record.path, os.path.expanduser(os.path.expandvars(str(work)))) if work else os.path.join(record.state, "agents")
		for base in (work, os.path.join(record.state, "copies")):
			own = os.path.join(registry.canonical(base), os.path.normcase(job))
			if registry.canonical(own) == own:	# a link in the place of the folder does not count
				roots.append(own)
	return dict(enumerate(roots))


def _read(path, left):
	"""(stat, bytes) of the regular file PATH, the bytes None when it is larger than LEFT. PATH is resolved: a link that took
	its place since is not followed, and a pipe does not block."""
	flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
	fd = os.open(path, flags)
	try:
		info = os.fstat(fd)	# of the opened file, not of the name
		if not stat.S_ISREG(info.st_mode):
			raise OSError("not a regular file")
		source = None
		if info.st_size <= left:
			with os.fdopen(fd, "rb", closefd=False) as f:
				source = f.read(min(info.st_size + 1, left))
	finally:
		os.close(fd)
	return info, source


def nudge(data, record):
	"""One line per edited .py or .json file that does not parse, and one that names the files over the size limit; else None.
	RECORD is the project (smk.project.build). Two hooks of one call report a fault once (recorded in its state folder)."""
	if data.get("tool_name") not in ("Edit", "Write", "MultiEdit", "apply_patch"):
		return None
	session = str(data.get("session_id") or "no-session")	# the key of a fault holds file time and size, so both hooks of a call agree

	def first(key):
		"""True when KEY was not reported yet; a failed record reports it."""
		try:
			return tier_notice.once(record.state, session, key)
		except Exception:
			return True
	left, roots, seen, lines, skipped = LIMIT_BYTES, None, set(), [], []
	for named, gone in edit_paths.targets(data, record.path):
		path = os.path.realpath(named)
		if gone or path in seen or not path.endswith((".py", ".json")):
			continue
		parts = PC.posix_path(path).split("/")
		if path.endswith(".json") and (".vscode" in parts or _JSONC_NAMES.fullmatch(parts[-1])):
			continue
		seen.add(path)
		roots = roots or _roots(record)
		if registry.holder(os.path.normcase(path), roots) is None:	# outside: not read
			continue
		try:
			info, source = _read(path, left)
		except (OSError, ValueError):
			continue
		if source is None or len(source) > info.st_size:	# too large, or it grew while it was read
			left -= len(source or b"")
			skipped.append((path, "%s:%d:%d" % (path, info.st_mtime_ns, info.st_size)))
			continue
		left -= len(source)
		error = _parse_error(path, source)
		if error and first("syntax:%s:%d:%d:%s" % (path, info.st_mtime_ns, info.st_size, error)):
			lines.append("SYNTAX ERROR in %s%s: %s" % (path, " line %d" % error[0] if error[0] else "", error[1]))
	if skipped and first("syntax-skip:" + "|".join(key for _, key in skipped)):
		more = " and %d more" % (len(skipped) - 3) if len(skipped) > 3 else ""
		lines.append("SYNTAX CHECK skipped (at most 1 MiB per call): %s%s" % (", ".join(path for path, _ in skipped[:3]), more))
	return "\n".join(lines) or None
