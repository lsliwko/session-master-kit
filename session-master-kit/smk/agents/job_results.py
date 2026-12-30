"""Save job artifacts before cleanup and expire old result folders."""
import difflib
import fnmatch
import hashlib
import math
import os
from pathlib import Path
import shutil
import stat
import sys
import time
from smk.base.binding import for_master
from smk.base import platform_compat, timefmt

M = globals().get("M")
MIB = 1024 * 1024
REQUIRED = ("report.md", "brief.md", "*.patch", "*.diff")
DEFAULT_PATTERNS = ("*.md", "*.markdown", "*.txt", "*.rst", "*.json", "*.csv", "*.tsv", "*.log")
MARKER = ".smk-results"
COPY_PATCH = "unmerged.patch"
RUNS = ".runs"
RUN_MARKER = ".smk-run"
USAGE = "usage: master.py results [JOB] [--run N]"


def settings():
	"""Return the results root, byte limits, retention days and extra patterns."""
	conf = M.CONFIG.get("results")
	conf = conf if isinstance(conf, dict) else {}

	def number(key, default):
		"""Return a finite nonnegative numeric setting or its default."""
		n = conf.get(key)
		return n if isinstance(n, (int, float)) and not isinstance(n, bool) and 0 <= n < math.inf else default

	d = conf.get("dir")
	root = Path(M.PROJECT, os.path.expanduser(os.path.expandvars(d))) if isinstance(d, str) and d else Path(M.STATE, "results")
	patterns = conf.get("patterns")
	patterns = tuple(p for p in patterns if isinstance(p, str)) if isinstance(patterns, list) else DEFAULT_PATTERNS
	return root.resolve(), int(number("max_file_mb", 2) * MIB), int(number("max_job_mb", 16) * MIB), number("keep_days", 30), patterns


def keep_runs():
	"""Return how many dated runs of one job are kept (results.keep_runs, default 10, at least 1)."""
	conf = M.CONFIG.get("results")
	n = conf.get("keep_runs") if isinstance(conf, dict) else None
	return int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and 1 <= n < 10000 else 10


def _component(name):
	"""Validate a single portable, literal path component."""
	return (bool(name) and name.rstrip(". ") == name and not platform_compat.windows_reserved(name)
	        and not any(ord(c) < 32 or c in '/\\:<>"|?*' for c in name))


def _private(parts):
	"""Detect private names in path components and their successive stems."""
	from smk.ledger import question_paths
	qp = for_master(question_paths, M._submod)
	for part in parts:
		while part:
			if qp._private_part(part) or part.lower() in ("key", "keys"):
				return True
			stem = Path(part).stem
			if stem == part:
				break
			part = stem
	return False


def _regular(root, rel):
	"""Return the regular file at REL only if every component stays within ROOT."""
	p = root
	parts = rel.split("/")
	for i, part in enumerate(parts):
		p = p / part
		st = p.lstat()
		if stat.S_ISLNK(st.st_mode) or p.resolve() != p:
			return None
		if i < len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
			return None
	return p if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 else None


def _read(path, limit):
	"""Return file bytes if they fit within the byte limit, or None."""
	if path.stat().st_size > limit:
		return None
	with M.PC.picture_path(str(path)) as f:
		data = f.read(limit + 1)
	return data if len(data) <= limit else None


def _selected(work, limit, patterns):
	"""Yield bounded result files, with explicit paths taking precedence."""
	explicit = set()
	try:
		index = _regular(work, "RESULTS")
	except FileNotFoundError:
		index = None
	if index is not None:
		data = _read(index, limit)
		if data is None:
			raise ValueError("RESULTS exceeds results.max_file_mb")
		explicit = {line.strip().replace("\\", "/") for line in data.decode("utf-8-sig").splitlines() if line.strip()}
	auto = {p.name for p in work.iterdir() if p.name != "RESULTS" and
	        any(fnmatch.fnmatchcase(p.name.lower(), pat.lower()) for pat in REQUIRED + patterns)}
	for start in work.glob("*.start"):	# the start versions of a saved patch are needed to merge it
		if start.is_dir() and not start.is_symlink() and start.stem + ".patch" in auto:
			auto.discard(start.name)
			auto.update(p.relative_to(work).as_posix() for p in start.rglob("*") if p.is_file())
	for rel in sorted(auto | explicit):
		parts = rel.split("/")
		if not all(map(_component, parts)) or _private(parts):
			continue
		path = _regular(work, rel)
		if path is None:
			continue
		data = _read(path, limit)
		required = rel in explicit or any(fnmatch.fnmatchcase(rel.lower(), pat) for pat in REQUIRED)
		if data is None:
			if required:
				raise ValueError(f"{rel} exceeds results.max_file_mb")
			continue
		if not required:
			try:
				from smk.ledger import question_paths
				if for_master(question_paths, M._submod)._BINARY_CONTROLS.search(data.decode("utf-8")):
					continue
			except UnicodeError:
				continue
		yield rel, data


def _patch_path(prefix, rel):
	"""Quote Git-style patch paths containing spaces or non-printing bytes."""
	raw = (prefix + rel).encode("utf-8", "surrogateescape")
	if all(32 < c < 127 and c not in b'"\\' for c in raw):
		return raw
	return b'"' + b"".join(bytes((c,)) if 32 <= c < 127 and c not in b'"\\' else b"\\%03o" % c for c in raw) + b'"'


def _copy_patch(cm, job, info, changes, limit):
	"""Build a bounded unified patch from the recorded base and copy bytes."""
	patch = bytearray()
	files = info["manifest"]["files"]
	for ch in changes:
		rel, kind = ch["path"], ch["kind"]
		parts = rel.split("/")
		if _private(parts):
			continue
		if not all(map(_component, parts)):
			raise ValueError(f"cannot save copy path {rel!r}")
		old_sha, old_mode = (files[rel][0], files[rel][3]) if kind != "A" else (None, 0)
		mode = ch["mode"]
		a, b = _patch_path("a/", rel), _patch_path("b/", rel)
		patch.extend(b"diff --git %s %s\n" % (a, b))
		# Git patches distinguish the executable bit. Other permission changes need the original folder.
		if kind == "M" and old_mode != mode and (old_mode ^ mode) & ~0o111:
			raise ValueError(f"cannot preserve the permission change of {rel} as a patch")
		if kind == "A":
			patch.extend(b"new file mode %06o\n" % (0o100755 if mode & 0o111 else 0o100644))
		elif kind == "D":
			patch.extend(b"deleted file mode %06o\n" % (0o100755 if old_mode & 0o111 else 0o100644))
		elif bool(old_mode & 0o111) != bool(mode & 0o111):
			patch.extend(b"old mode %06o\nnew mode %06o\n" % (
				0o100755 if old_mode & 0o111 else 0o100644, 0o100755 if mode & 0o111 else 0o100644))
		if old_sha != ch["sha"]:
			before = b"" if kind == "A" else cm._base_text(job, rel)
			path = _regular(Path(info["path"]), rel) if kind != "D" else None
			after = b"" if kind == "D" else (_read(path, limit) if path else None)
			if (before is None or after is None or b"\0" in before or b"\0" in after
			    or (old_sha and hashlib.sha256(before).hexdigest() != old_sha)
			    or (ch["sha"] and hashlib.sha256(after).hexdigest() != ch["sha"])):
				raise ValueError(f"cannot preserve {rel} as a patch (base or copy text unavailable)")
			old, new = cm._lines(before), cm._lines(after)
			if cm._cost(old, new) > cm.DIFF_COST_MAX:
				raise ValueError(f"cannot preserve {rel} as a patch (diff too large)")
			for line in difflib.diff_bytes(difflib.unified_diff, old, new, b"/dev/null" if kind == "A" else a,
			                               b"/dev/null" if kind == "D" else b):
				patch.extend(line if line.endswith(b"\n") else line + b"\n\\ No newline at end of file\n")
				if len(patch) > limit:
					raise ValueError("unmerged.patch exceeds the configured size limits")
		if len(patch) > limit:
			raise ValueError("unmerged.patch exceeds the configured size limits")
	return bytes(patch)


def _open_copy(job, locks):
	"""Find and lock the job's open copy without waiting under the registry lock."""
	from smk.copies import copies
	cm = for_master(copies, M._submod)
	status, reg, why = M.PC.state_files().load_json(cm.registry_path(), dict)
	if status == "missing":
		return cm, None, None, []
	if status != "ok":
		raise ValueError(f"cannot read copies registry ({why})")
	names = [n for n, e in reg.items() if M._job_key(n) == M._job_key(job) and e.get("path") and os.path.lexists(e["path"])]
	if not names:
		return cm, None, None, []
	name = job if job in names else names[0]
	if len(names) > 1 and name != job:
		raise ValueError(f"several copies match {job}")
	if not _component(name):
		raise ValueError(f"invalid copy name {name!r}")
	locks.enter_context(cm._copy_lock(name, wait=0))
	info = cm.copy_info(name, reg)
	if Path(info["path"]).resolve() != Path(info["path"]) or os.path.exists(cm._next_base_path(name)):
		raise ValueError(f"copy of {name} has a linked path or an interrupted refresh")
	changes = cm.scan_changes(info)
	merge = reg[name].get("merge") or {}
	if merge.get("state") == "applied" and merge.get("sha") == cm.changes_sha(changes):
		changes = []
	return cm, name, info, changes


def _saved(job_dir):
	"""Return the save marker for a kit-owned result folder, if present."""
	if not job_dir.is_symlink() and job_dir.resolve() == job_dir and job_dir.is_dir():
		try:
			marker = _regular(job_dir, MARKER)
			if marker and _read(marker, 1024) == os.fsencode(job_dir.name):
				return marker
		except FileNotFoundError:
			pass
	return None


def _files(job_dir):
	"""Yield saved relative paths and sizes without following links."""
	for folder, dirs, files in os.walk(job_dir):
		top = Path(folder)
		dirs[:] = sorted(d for d in dirs if not (top / d).is_symlink() and (top / d).resolve() == top / d)
		for name in sorted(files):
			if name != MARKER:
				rel = (top / name).relative_to(job_dir).as_posix()
				p = _regular(job_dir, rel)
				if p is not None:
					yield rel, p.stat().st_size


def _publish(dest, files, limit):
	"""Stage new files before committing them to the results folder."""
	saved = _saved(dest)
	if not saved and os.path.lexists(dest):
		raise ValueError(f"results folder already exists without a save marker: {dest}")
	existing = sum(n for rel, n in _files(dest) if rel not in files) if saved else 0
	if existing + sum(map(len, files.values())) > limit:
		raise ValueError("saved results exceed results.max_job_mb")
	dest.parent.mkdir(parents=True, exist_ok=True)
	write = M.PC.state_files().write_file
	stage = Path(M.P.temp_folder(M.PROJECT, "results", dir=str(dest.parent)))
	try:
		for rel, data in files.items():
			write(str(stage / rel), data)
		write(str(stage / MARKER), os.fsencode(dest.name))
		if not saved:
			M.PC.replace_atomic(stage, dest)
			return
		for rel in files:
			p = dest / rel
			if p.resolve() != p:
				raise ValueError(f"linked path in saved results: {rel}")
			p.parent.mkdir(parents=True, exist_ok=True)
			M.PC.replace_atomic(stage / rel, p)
		M.PC.replace_atomic(stage / MARKER, saved)
	finally:
		shutil.rmtree(stage, ignore_errors=True)


def save(job, path, locks, copy_only=False):
	"""Save selected files and an unmerged copy patch before deleting PATH."""
	if not _component(job):
		raise ValueError(f"invalid job name {job!r}")
	root, per_file, per_job, _, patterns = settings()
	dest, work = root / job, Path(path)
	work_key, root_key, dest_key = (M.PC.path_key(str(p)) for p in (work, root, dest))
	if (M.PC.path_under(root_key, work_key) or M.PC.path_under(dest_key, work_key)
	    or M.PC.path_under(work_key, dest_key)):
		raise ValueError("results directory overlaps the folder being removed")
	cm, name, info, changes = _open_copy(job, locks)
	files = {}
	if changes:
		if copy_only and M.PC.path_under(M.PC.path_key(info["path"]), work_key):
			raise ValueError("copy has unmerged changes during removal recheck")
		patch = _copy_patch(cm, name, info, changes, min(per_file, per_job))
		if patch:
			files[COPY_PATCH] = patch
	total = sum(map(len, files.values()))
	if not copy_only or not info or info["path"] != path:
		for rel, data in _selected(work, per_file, patterns):
			if rel in files:
				raise ValueError(f"{rel} would overwrite the generated copy patch")
			total += len(data)
			if total > per_job:
				raise ValueError("selected results exceed results.max_job_mb")
			files[rel] = data
	if files:
		_publish(dest, files, per_job)
	note = f", copy {name} had unmerged changes" if changes else ""
	return f"results: saved {len(files)} file(s) to {dest}{note}"


def _jobs(root):
	"""Yield saved job directories and their marker modification times in path order."""
	try:
		for p in sorted(root.iterdir()):
			if _component(p.name) and (marker := _saved(p)):
				yield p, marker.stat().st_mtime
	except FileNotFoundError:
		return


def prune(now, dry):
	"""Remove expired kit-owned result folders, preserving jobs on the keep-list."""
	root, _, _, days, _ = settings()
	expired = [p for p, stamp in _jobs(root) if stamp < now - days * 86400]
	runs = [(r[3], r[1], r[4]) for r in _run_rows(root)]
	old_runs = [(p, job) for p, job, stamp in runs if stamp < now - days * 86400]
	limit = keep_runs()
	per_job = {}
	for p, job, _ in runs:
		per_job.setdefault(p.parent, []).append(p)
	surplus = [p for folder, ps in per_job.items() for p in sorted(ps, key=lambda x: int(x.name))[:max(len(ps) - limit, 0)]]
	if not expired and not old_runs and not surplus:
		return 0
	keep = M.keep_jobs(known_jobs=[p.name for p in expired] + [j for _, j in old_runs], strict=True)
	expired = [p for p in expired if not M.keep_match(p.name, keep)]
	doomed = {p for p, job in old_runs if not M.keep_match(job, keep)} | set(surplus)
	if not dry:
		for p in expired:
			shutil.rmtree(p)
		for p in sorted(doomed):
			shutil.rmtree(p, ignore_errors=True)
	return len(expired) + len(doomed)


def _project_key():
	"""Return the selected project id, or "home" without projects."""
	selected = getattr(getattr(M, "PROJECTS", None), "selected", None) if getattr(M, "PROJECTS", None) else None
	return selected if isinstance(selected, str) and _component(selected) else "home"


def _run_dir(root, project, job):
	"""Return the folder that holds the dated runs of PROJECT and JOB (separate from the flat folder of the old layout)."""
	return root / RUNS / project / job


def _run_numbers(folder):
	"""Return {run number: folder} of the kept runs below FOLDER."""
	found = {}
	try:
		for p in folder.iterdir():
			if p.name.isdigit() and not p.is_symlink() and p.is_dir() and (p / RUN_MARKER).is_file():
				found[int(p.name)] = p
	except FileNotFoundError:
		pass
	return found


def _digest(files):
	"""Return one hash over relative names and contents."""
	h = hashlib.sha256()
	for rel in sorted(files):
		h.update(rel.encode() + b"\0" + hashlib.sha256(files[rel]).digest())
	return h.hexdigest()


def _trim_runs(folder, limit):
	"""Remove the oldest runs of one job beyond LIMIT; return the count."""
	runs = _run_numbers(folder)
	old = sorted(runs)[:max(len(runs) - limit, 0)]
	for n in old:
		shutil.rmtree(runs[n], ignore_errors=True)
	return len(old)


def keep_run(job, work):
	"""Keep the selected files of the folder WORK as the next dated run of JOB before a relaunch or follow-up clears them.

	Same size limits, exclusions and private-name rules as `save`. Empty files and a state equal to the latest kept run are skipped, so a
	failing launch never replaces a kept report. Returns the run number, or None when nothing was kept."""
	if not _component(job) or not Path(work).is_dir():
		return None
	root, per_file, per_job, _, patterns = settings()
	files, total = {}, 0
	report = Path(work) / "report.md"
	if not report.is_file() or report.stat().st_size == 0:
		return None
	for rel, data in _selected(Path(work), per_file, patterns):
		if data and rel != COPY_PATCH:
			total += len(data)
			if total > per_job:
				raise ValueError("selected results exceed results.max_job_mb")
			files[rel] = data
	if not files:
		return None
	folder = _run_dir(root, _project_key(), job)
	runs = _run_numbers(folder)
	digest = _digest({"report.md": files["report.md"]})
	if runs:
		last = runs[max(runs)]
		try:
			if (last / RUN_MARKER).read_text(encoding="utf-8").split()[:1] == [digest]:
				return None
		except OSError:
			pass
	number = max(runs, default=0) + 1
	dest = folder / str(number)
	folder.mkdir(parents=True, exist_ok=True)
	write = M.PC.state_files().write_file
	stage = Path(M.P.temp_folder(M.PROJECT, "results", dir=str(folder)))
	try:
		for rel, data in files.items():
			write(str(stage / rel), data)
		write(str(stage / RUN_MARKER), ("%s %s\n" % (digest, timefmt.format_local())).encode())
		M.PC.replace_atomic(stage, dest)
	finally:
		shutil.rmtree(stage, ignore_errors=True)
	_trim_runs(folder, keep_runs())
	return number


def _run_files(run):
	"""Yield (relative path, size) of one kept run without the marker."""
	for rel, size in _files(run):
		if rel != RUN_MARKER:
			yield rel, size


def _run_rows(root, job=None):
	"""Yield (project, job, run number, folder, saved time) of the kept runs, oldest first per job."""
	base = root / RUNS
	try:
		projects = sorted(p for p in base.iterdir() if p.is_dir() and not p.is_symlink() and _component(p.name))
	except FileNotFoundError:
		return
	for proj in projects:
		for jp in sorted(p for p in proj.iterdir() if p.is_dir() and not p.is_symlink() and _component(p.name)):
			if job is not None and jp.name != job:
				continue
			for n, run in sorted(_run_numbers(jp).items()):
				yield proj.name, jp.name, n, run, (run / RUN_MARKER).stat().st_mtime


def _show_run(root, job, number):
	"""Print the files of one kept run, and the text of its report."""
	rows = [r for r in _run_rows(root, job) if r[2] == number]
	if not rows:
		print("results: no run %d of %s" % (number, job), file=sys.stderr)
		return 1
	for proj, _, n, run, stamp in rows:
		files = list(_run_files(run))
		print("%s run %d | %s | %s | %s,%d file(s)" % (job, n, proj, timefmt.format_local(stamp),
		                                          "%s bytes " % format(sum(s for _, s in files), ","), len(files)))
		for rel, _ in files:
			print("  " + rel)
		report = run / "report.md"
		if report.is_file() and report.stat().st_size <= 65536:
			print("--- report.md ---")
			print(report.read_text(encoding="utf-8", errors="replace"), end="")
	return 0


def cli(args):
	"""List saved jobs or the paths saved for one job."""
	if args in (["-h"], ["--help"]):
		print(USAGE)
		return 0
	run = None
	if len(args) == 3 and args[1] == "--run" and args[2].isdigit():
		run, args = int(args[2]), args[:1]
	if len(args) > 1 or (args and (args[0].startswith("-") or not _component(args[0]))) or (run is not None and not args):
		print(USAGE, file=sys.stderr)
		return 2
	try:
		root, _, _, _, _ = settings()
		if run is not None:
			return _show_run(root, args[0], run)
		found = False
		for p, stamp in _jobs(root):
			if args and p.name != args[0]:
				continue
			found = True
			files = list(_files(p))
			date = timefmt.format_local(stamp)
			print(f"{p.name} | {date} | {sum(n for _, n in files):,} bytes | {len(files)} file(s)")
			for rel, _ in files:
				print(f"  {rel}")
		for proj, name, n, folder, stamp in _run_rows(root, args[0] if args else None):
			found = True
			files = list(_run_files(folder))
			print("  run %d | %s | %s | %s bytes | %d file(s) | %s" % (n, name, timefmt.format_local(stamp),
			                                                         format(sum(s for _, s in files), ","), len(files), proj))
		if not found:
			print(f"results: no saved files for {args[0]}" if args else "results: no saved jobs")
	except (OSError, ValueError) as ex:
		print(f"results: {ex}", file=sys.stderr)
		return 1
	return 0
