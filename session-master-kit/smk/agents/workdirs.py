"""Work folders of agent jobs: create, remove, keep list."""
import os
import re
import shutil
import sys
import threading
import time
from contextlib import contextmanager

from smk.base.errors import KitError
from smk.agents import status_files
from smk.project import registry
from smk.session import home
from smk.base.flat import submod as _submod


def own_folders(extra=()):
	"""Folders whose processes belong to this project: the project, its state folder, the work-folder root of its agents, its working
	copies (copies.json) and EXTRA."""
	try:
		copies = [e.get("path") for e in _submod("copies").read_registry().values() if isinstance(e, dict)]
	except Exception:
		copies = []
	registered = [r["folder"] for k, r in home.PROJECTS.rows.items() if k != "home"] if home.PROJECTS else []
	return [f for f in [home.REPO, home.STATE, _work_root()] + registered + copies + list(extra) if isinstance(f, str) and f]


def project_folders(key):
	"""Folders that belong to the registered project KEY alone: its own folder and the working copies made from it."""
	try:
		copies = [e for e in _submod("copies").read_registry().values() if isinstance(e, dict)]
	except Exception:
		copies = []
	return [home.PROJECTS.folder(key)] + [e["path"] for e in copies if isinstance(e.get("path"), str) and isinstance(e.get("source"), str)
	                                      and home.PROJECTS.of(e["source"]) == key]


# ---- brief skeleton (briefs are generated from the template by a script) ----
def _norm(s):
	"""Lower-case alphanumerics of S (fuzzy name comparison)."""
	return re.sub(r"[^a-z0-9]", "", s.lower())


# ---- 9.6.0: keep-list, close-status, build hints, option questions with a default, context-cap check ----
_JOB_DATED = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*?-20\d{6}\b")


def _job_key(name):
	"""Job name without a trailing -YYYYMMDD (a cache folder `foo` and a status file `foo-20261208` are the same job)."""
	return re.sub(r"-20\d{6}$", "", os.path.basename(str(name)).rstrip("/"))


def _agent_cache_dir():
	"""Configured per-agent work-folder root (tooling.agent_cache_dir), or None."""
	d = home.TOOLING.get("agent_cache_dir")
	return os.path.expanduser(d) if d else None


def _work_root():
	"""Absolute work-folder root (tooling.agent_cache_dir; $VARS and ~ expanded, relative = from the project), or None."""
	d = home.TOOLING.get("agent_cache_dir")
	if not d:
		return None
	d = os.path.expanduser(os.path.expandvars(str(d)))
	return os.path.abspath(d if os.path.isabs(d) else os.path.join(home.REPO, d))


def agents_folder():
	"""The folder with one work folder per agent job: tooling.agent_cache_dir, else `agents` in the state folder."""
	return _work_root() or os.path.join(home.STATE, "agents")


def in_own_work(path, job):
	"""True when PATH lies below the work folder agents_folder()/JOB or the folder copies/JOB in the state folder, where `copy JOB` puts a
	working copy, links resolved. A link in the place of such a folder does not count."""
	if not job or job in (".", "..") or "/" in job or os.sep in job:
		return False
	for base in (agents_folder(), os.path.join(home.STATE, "copies")):
		own = os.path.join(registry.canonical(base), os.path.normcase(job))
		if registry.canonical(own) == own and registry.holder(os.path.dirname(registry.canonical(path)), {job: own}) == job:
			return True
	return False


def check_job_name(job):
	"""Exit 2 when JOB is not a plain agent name (whitespace, leading "-", "/" or ".." are refused)."""
	if not job or re.search(r"\s", job) or job.startswith("-") or "/" in job or ".." in job:
		raise KitError(f"invalid job name {job!r}: no whitespace, no leading '-', no '/' and no '..'", code=2)


def make_work_dir(job, override=None, skip=False):
	"""Create (mkdir -p) and return the absolute work folder of agent JOB: OVERRIDE, else <work root>/JOB; None when SKIP or when
	neither an override nor tooling.agent_cache_dir is set."""
	if skip:
		return None
	if override:
		d = os.path.abspath(os.path.expanduser(os.path.expandvars(override)))
	else:
		root = _work_root()
		if not root:
			return None
		if not job or job in (".", "..") or os.sep in job or "/" in job:
			raise KitError(f"work dir: job name {job!r} is not a plain folder name")
		d = os.path.join(root, job)
	if home.PROJECTS and home.PROJECTS.of(d) not in (None, "home"):
		raise KitError("work folder inside added project")
	os.makedirs(d, exist_ok=True)
	return d


def _dir_size_text(path, limit=200000):
	"""'N files, X MB' of a folder (scan stops after `limit` entries)."""
	n = size = 0
	for dp, _dn, fn in os.walk(path):
		for f in fn:
			n += 1
			try:
				size += os.lstat(os.path.join(dp, f)).st_size
			except OSError:
				pass
			if n >= limit:
				return f">{n} files, >{size / 1048576:.1f} MB"
	return f"{n} files, {size / 1048576:.1f} MB"


dir_size_text = _dir_size_text


REMOVING = ".smk-removing-"	# prefix of a folder renamed for deletion: <root>/.smk-removing-<pid>-<random>-<name>
_DEFERRED = threading.local()


@contextmanager
def deferred_removal():
	"""Inside the block, remove_work_dir renames each folder to a hidden name in its root and the block's end deletes it.
	Wrap a GUARD hold in this block so the delete itself runs after the guard is released. Nested blocks share the outer one."""
	if getattr(_DEFERRED, "paths", None) is not None:
		yield
		return
	_DEFERRED.paths = []
	try:
		yield
	finally:
		paths, _DEFERRED.paths = _DEFERRED.paths, None
		for p in paths:
			shutil.rmtree(p, ignore_errors=True)	# a folder left behind is removed by purge_removals


def purge_removals(roots):
	"""Delete folders renamed for deletion in ROOTS whose renaming process has ended. Return how many were removed."""
	from smk.base import platform_compat as PC
	n = 0
	for root in {os.path.realpath(r) for r in roots if r and os.path.isdir(r)}:
		for entry in os.scandir(root):
			pid = entry.name[len(REMOVING):].split("-", 1)[0]
			if (entry.name.startswith(REMOVING) and pid.isdigit() and entry.is_dir(follow_symlinks=False)
			        and PC.pid_alive(int(pid)) is False):
				shutil.rmtree(entry.path, ignore_errors=True)
				n += not os.path.lexists(entry.path)
	return n


def remove_work_dir(path, root=None, job=None, guard=None):
	"""Delete the agent work folder PATH when it is a real folder strictly inside the configured root (never the root, never through a
	symlink, never the root of the filesystem, the home, the project or the state folder). Returns the line to print.
	The caller holds GUARD, or passes `guard`: a function that returns a context manager entered only around the rename, after the size count
	and the saving of results; it yields a refusal line (the folder stays) or None. ROOT replaces the configured work root for project
	copies. Inside deferred_removal() the folder is renamed into ROOT and deleted when that block ends."""
	from contextlib import ExitStack, nullcontext

	copy_only = root is not None
	root = root or _work_root()
	if not root or not path:
		return f"work dir kept (no configured root): {path}"
	rr = os.path.realpath(root)
	rp = os.path.realpath(path)
	if os.path.islink(path) or os.path.abspath(path) != rp:
		return f"work dir kept (symlink): {path}"
	if not os.path.isdir(rp):
		return f"work dir already gone: {path}"
	if rp == rr or not rp.startswith(rr.rstrip(os.sep) + os.sep):
		return f"work dir kept (not strictly inside {root}): {path}"
	for prot in (os.path.expanduser("~"), home.REPO, home.STATE, os.sep):
		pp = os.path.realpath(prot)
		if rp == pp or pp.startswith(rp.rstrip(os.sep) + os.sep):
			return f"work dir kept (protected folder): {path}"
	text = _dir_size_text(rp)
	with ExitStack() as locks:
		try:
			saved = _submod("job_results").save(job or os.path.basename(rp), rp, locks, copy_only=copy_only)
		except Exception as ex:
			return f"work dir kept (results save failed: {ex}): {path}"
		try:
			with guard() if guard else nullcontext() as refused:
				if refused:
					return refused
				later = getattr(_DEFERRED, "paths", None)
				if later is None:
					shutil.rmtree(rp)
				else:
					tomb = os.path.join(rr, "%s%d-%s-%s" % (REMOVING, os.getpid(), os.urandom(4).hex(), os.path.basename(rp)))
					try:
						os.rename(rp, tomb)
					except OSError:
						shutil.rmtree(rp)	# for example a folder with open files on Windows: delete in place as before
					else:
						later.append(tomb)
		except OSError as ex:
			return f"work dir kept (delete failed: {ex}): {path}\n{saved}"
	return f"work dir removed: {path} ({text})\n{saved}"


def keep_jobs(known_jobs=(), strict=False):
	"""9.6.0. Jobs whose work files must
	survive any cleanup -> {job: [reasons]}:
	  - every job named in an OPEN question of the questions file (dated names like foo-20261208, also inside paths; undated names of
	    known jobs = status files and agent cache folders, as whole words);
	  - every job whose status file, live or archived (changed in the last TOOLING["keep_days"] days, default 14) says in its last 15 lines
	    TOOLING["keep_patterns"] (default: NOT installed / ready to install / waiting)."""
	files = status_files.status_globs(archive=True)
	known = {os.path.splitext(os.path.basename(p))[0] for p in files}
	known.update(known_jobs)
	cd = _agent_cache_dir()
	if cd and os.path.isdir(cd):
		known |= {n for n in os.listdir(cd) if os.path.isdir(os.path.join(cd, n))}
	keep = {}
	try:
		opn = _submod("ledger").q_load()[1]
		threads, author = _submod("ledger").conversations()
		opn.extend(block for n, block in author.items() if threads[n]["turn"] != "closed")
	except Exception:
		if strict:
			raise
		opn = []
	for e in opn:
		qn = "Q%d" % _submod("ledger").q_num(e)
		names = set(_JOB_DATED.findall(e))
		# The sweep repeats this check under the master guard. Only test boundaries for literal hits.
		names |= {k for k in known if k in e and len(_job_key(k)) >= 8 and "-" in k and re.search(r"(?<![\w-])" + re.escape(k) + r"(?![\w-])", e)}
		for n in names:
			r = keep.setdefault(n, [])
			if "open " + qn not in r:
				r.append("open " + qn)
	pat = re.compile(home.TOOLING.get("keep_patterns", r"\bnot installed\b|\bready to install\b|\bwaiting\b"), re.I)
	days = float(home.TOOLING.get("keep_days", 14))
	now = time.time()
	for p in files:
		try:
			if now - os.path.getmtime(p) > days * 86400:
				continue
		except OSError:
			continue
		lines = [l.strip() for l in status_files._status_lines(p) if l.strip()][-15:]
		hit = next((m.group(0) for m in (pat.search(l) for l in lines) if m), None)
		if hit:
			keep.setdefault(os.path.splitext(os.path.basename(p))[0], []).append('status says "%s"' % hit)
	return keep


def keep_match(name, keep=None):
	"""Reasons to keep a folder/job NAME (dated or not), [] = not kept. For cleanup tools: never delete when this is not empty.
	Raises when the keep-list cannot be computed, so a failed read never looks like "nothing to keep"."""
	keep = keep_jobs(strict=True) if keep is None else keep
	k = _job_key(name)
	return [r for j, rs in sorted(keep.items()) if j == name or _job_key(j) == k for r in rs]


def keep_list(names_only=False):
	"""Print the jobs that no cleanup may delete (or only their names). Exits with an error when the list cannot be computed."""
	try:
		keep = keep_jobs(strict=True)
	except Exception as ex:
		raise KitError(f"keep-list failed: {ex}") from ex
	if not keep:
		print("keep-list: nothing (no open question names a job, no status file says NOT installed/ready to install/waiting)")
		return
	cd = _agent_cache_dir()
	for j in sorted(keep):
		if names_only:
			print(j)
			continue
		cache = ""
		if cd:
			hits = [n for n in (os.listdir(cd) if os.path.isdir(cd) else []) if n == j or _job_key(n) == _job_key(j)]
			cache = " | cache: " + (", ".join(hits) if hits else "none")
		print("%-45s keep (%s)%s" % (j, "; ".join(keep[j]), cache))
	print("# cleanup tools must not delete these (they import keep_match() from master.py or read `master.py keep-list --names`)",
	      file=sys.stderr)
