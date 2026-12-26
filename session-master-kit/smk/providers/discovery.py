"""Discovery of provider state: session folders, transcript files and the per-session records the kit writes."""
import json
import os
import re
import time

from smk.base import once
from smk.base import platform_compat as PC
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL
from smk.providers.environment import env_state_dir, path_inside, state_owner, state_root
from smk.providers.files import write_atomic
from smk.providers.registry import PROVIDERS, provider, providers


# ---- Multi-Provider Transcript Discovery & Normalization ----

def claude_projects_dir(project_dir):
	"""Return the folder where Claude Code keeps the transcripts of PROJECT_DIR (Provider.transcript_dir); public for other kit modules."""
	return provider("claude").transcript_dir(project_dir)


_PROJ_MENTION_CACHE = {}
_PROJ_MENTION_CACHE_FILE = None
_PROJ_MENTION_CACHE_DIRTY = False


def _project_mention_cache_path(project_dir):
	"""Return the file that caches which transcripts mention PROJECT_DIR (in the state folder), or None when there is no state folder."""
	sd = env_state_dir()
	if sd and os.path.isdir(sd):
		return os.path.join(sd, "session-project-cache.json")
	local_sd = _KL.kit_state(os.path.join(os.path.abspath(project_dir), "session-master-kit"))
	if os.path.isdir(local_sd) and os.listdir(local_sd) != ["pycache"]:	# a folder with only compiled code (kit_loader.py) is no state folder
		return os.path.join(local_sd, "session-project-cache.json")
	return None


def _load_project_mention_cache(project_dir):
	"""Load the project-mention cache of PROJECT_DIR into memory once per cache file."""
	global _PROJ_MENTION_CACHE, _PROJ_MENTION_CACHE_FILE
	cp = _project_mention_cache_path(project_dir)
	if not cp or cp == _PROJ_MENTION_CACHE_FILE:
		return
	_PROJ_MENTION_CACHE_FILE = cp
	try:
		with open(cp, encoding="utf-8") as f:
			d = json.load(f)
		if isinstance(d, dict):
			_PROJ_MENTION_CACHE = d
	except Exception:
		_PROJ_MENTION_CACHE = {}


def _flush_project_mention_cache():
	"""Write the project-mention cache to disk when it changed, keeping at most the newest 400 entries once it passes 500."""
	global _PROJ_MENTION_CACHE_DIRTY
	if not _PROJ_MENTION_CACHE_DIRTY or not _PROJ_MENTION_CACHE_FILE:
		return
	try:
		if len(_PROJ_MENTION_CACHE) > 500:
			keys = list(_PROJ_MENTION_CACHE.keys())[-400:]
			trimmed = {k: _PROJ_MENTION_CACHE[k] for k in keys}
		else:
			trimmed = _PROJ_MENTION_CACHE
		write_atomic(_PROJ_MENTION_CACHE_FILE, json.dumps(trimmed), fsync=False)
		_PROJ_MENTION_CACHE_DIRTY = False
	except Exception:
		pass


def _file_mentions_project(path, project_dir, head_bytes=131072):
	"""Return True when the first `head_bytes` of the file `path` contain the project path as a whole path (not a longer prefix match).

	Results are cached per file, keyed by size and modification time.
	"""
	global _PROJ_MENTION_CACHE_DIRTY
	norm_p = PC.strip_trailing_sep(os.path.abspath(project_dir))
	_load_project_mention_cache(norm_p)
	try:
		st = os.stat(path)
		sz = st.st_size
		mt = int(st.st_mtime)
	except OSError:
		return False
	ckey = f"v4|{path}|{norm_p}|{head_bytes}"	# v4: older rows were also written for sessions that fit other projects (v3: boundary-aware match)
	ent = _PROJ_MENTION_CACHE.get(ckey)
	if isinstance(ent, dict):
		# Once file exceeds head_bytes, first head_bytes are immutable; otherwise validate size+mtime
		if ent.get("match") is True:
			return True
		if sz >= head_bytes and int(ent.get("sz") or 0) >= head_bytes:
			return False
		if int(ent.get("sz") or -1) == sz and int(ent.get("mt") or -1) == mt:
			return False
	try:
		with open(path, "rb") as f:
			chunk = f.read(head_bytes).decode("utf-8", "replace")
	except OSError:
		return False
	# 10.8.1: the path must end at a quote, separator, whitespace or end of text: /x/proj never matches /x/proj-b
	matched = any(re.search(re.escape(c) + r"(?=[\"'/\\\s,}\]]|$)", chunk)
	              for c in dict.fromkeys((norm_p, PC.posix_path(norm_p), json.dumps(norm_p)[1:-1])) if c)
	_PROJ_MENTION_CACHE[ckey] = {"match": matched, "sz": sz, "mt": mt}
	_PROJ_MENTION_CACHE_DIRTY = True
	return matched


_CWD_CACHE = {}


def transcript_cwd(path):
	"""Return the working folder a JSONL transcript starts in (the first `cwd` of its first records, also inside `payload`), or None.

	Only the first lines are read. A found folder never changes; a miss is tried again once the file has grown.
	"""
	try:
		size = os.path.getsize(path)
	except OSError:
		return None
	ent = _CWD_CACHE.get(path)
	if ent and (ent[1] or ent[0] == size):
		return ent[1]
	cwd = None
	try:
		with open(path, "rb") as f:
			for _ in range(12):
				line = f.readline(4194304)
				if not line:
					break
				try:
					rec = json.loads(line.decode("utf-8", "replace"))
				except ValueError:
					continue
				pay = rec.get("payload") if isinstance(rec, dict) else None
				val = rec.get("cwd") if isinstance(rec, dict) else None
				val = val or (pay.get("cwd") if isinstance(pay, dict) else None)
				if isinstance(val, str) and val:
					cwd = val
					break
	except OSError:
		return None
	_CWD_CACHE[path] = (size, cwd)
	return cwd


_KNOWN = {}	# state_root() -> (time, project folders): asked once per transcript


def known_project_dirs():
	"""Return the project folders the kit knows on this machine: the owners of the default state folders (read again after 10 s)."""
	root = state_root()
	at, dirs = _KNOWN.get(root, (None, []))
	if at is None or time.monotonic() - at > 10:
		try:
			dirs = [x for x in (state_owner(os.path.join(root, name)) for name in os.listdir(root)) if x]
		except OSError:
			dirs = []
		_KNOWN[root] = (time.monotonic(), dirs)
	return dirs


_REAL = {}	# path -> resolved path; emptied after 10 s or 4096 entries (one realpath = one lstat per path part)
_REAL_AT = [0.0]


def _realpath(path):
	"""os.path.realpath of PATH, remembered for 10 s."""
	now = time.monotonic()
	if now - _REAL_AT[0] > 10 or len(_REAL) > 4096:
		_REAL.clear()
		_REAL_AT[0] = now
	real = _REAL.get(path)
	if real is None:
		real = _REAL[path] = os.path.realpath(path)
	return real


def _inside_either(path, folder):
	"""True when PATH is FOLDER or lies below it, by the path as written or by the resolved paths."""
	return path_inside(path, folder) or path_inside(_realpath(path), _realpath(folder))


def _same_dir(a, b):
	"""True when the folders A and B are the same, by the path as written or resolved."""
	return PC.strip_trailing_sep(os.path.abspath(a)) == PC.strip_trailing_sep(os.path.abspath(b)) or _realpath(a) == _realpath(b)


def cwd_belongs(cwd, project_dir):
	"""True when the working folder CWD is PROJECT_DIR or lies inside it and no deeper known kit project holds it."""
	if not _inside_either(cwd, project_dir):
		return False
	return not any(not _same_dir(q, project_dir) and _inside_either(q, project_dir) and _inside_either(cwd, q) for q in known_project_dirs())


def transcript_fits_project(path, project_dir, head_bytes=131072):
	"""True when the transcript PATH belongs to PROJECT_DIR: its working folder decides; without one, the file counts only when
	it names PROJECT_DIR and no other known kit project."""
	cwd = transcript_cwd(path)
	if cwd:
		return cwd_belongs(cwd, project_dir)
	if not _file_mentions_project(path, project_dir, head_bytes=head_bytes):
		return False
	return not any(not _same_dir(q, project_dir) and _file_mentions_project(path, q, head_bytes=head_bytes) for q in known_project_dirs())


def discover_sessions(project_dir, provider=None):
	"""Discover session transcripts for PROJECT_DIR across providers (each provider finds its own, Provider.discover).

	Returns list of dicts: {provider, sid, main_path, mtime, files: [(path, kind), ...]}.
	"""
	provs = providers()
	exclusive = [p for p in provs if p.TRANSCRIPT_EXCLUSIVE_OVERRIDE]
	if provider in PROVIDERS:
		wanted = {provider}
	elif exclusive and all(any(os.environ.get(k) for k in p.TRANSCRIPT_DIR_ENVS) for p in exclusive) and not any(
			os.environ.get(k) for p in provs if p not in exclusive for k in p.TRANSCRIPT_DIR_ENVS):
		wanted = {p.NAME for p in exclusive}
	else:
		wanted = set(PROVIDERS)
	sessions = []
	for p in provs:
		if p.NAME in wanted:
			sessions.extend(once.shared(("discover", p.NAME, project_dir), lambda: p.discover(project_dir)))
	_flush_project_mention_cache()
	sessions.sort(key=lambda s: s["mtime"], reverse=True)
	return sessions
