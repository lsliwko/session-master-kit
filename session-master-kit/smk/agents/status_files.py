"""Agent status files: last lines, final state, hand-off hint and the report text."""
import glob
import hashlib
import os
import re
import time

from smk.base import timefmt
from smk.base.errors import KitError
from smk.session import handover
from smk.session import home
from smk.session import running
from smk.base import platform_compat as PC
open = PC.text_open  # text files are UTF-8 on every OS


def _norm_status(p):
	"""Absolute normalised path of a status file (relative paths are taken from the project)."""
	if not p:
		return None
	return os.path.normpath(p if os.path.isabs(p) else os.path.join(home.REPO, p))


# ---- status-file driven state (a finished agent is detected from its status file) ----
STATUS_FINAL = re.compile(r"^STATUS: (DONE|FAILED|PARTIAL|BLOCKED|CANCELLED|STOPPED)\b.*$")


def registered_status(path, entry):
	"""Match the job's exact status destination or its registered work-folder default."""
	registered = clean_status_path(entry.get("status"))
	if not registered and entry.get("work_dir"):
		registered = os.path.join(entry["work_dir"], "status.md")
	if not registered or os.path.normcase(_norm_status(path)) != os.path.normcase(_norm_status(registered)):
		raise KitError("status file conflicts with registered job")
	return PC.checked_write_path(_norm_status(registered))


def _append_agent_restart(path, entry=None):
	"""Supersede the prior run's status by appending the follow-up marker, preserving its report and line endings."""
	if entry is None:
		matches = _status_entries(running.read_procs()).get(_norm_status(path), [])
		if len(matches) != 1:
			raise KitError("expected one registered status file")
		entry = matches[0]
	with PC.protected_append(registered_status(path, entry)) as status:
		newline = b"\n"
		if status.seek(0, os.SEEK_END):
			status.seek(max(0, status.tell() - 8192))
			if b"\r\n" in status.read(8192):
				newline = b"\r\n"
		status.write(newline + (timefmt.format_local() + " Follow-up started.").encode() + newline)


def status_abspath(p):
	"""Absolute path of a status file, or None."""
	if not p:
		return None
	return p if os.path.isabs(p) else os.path.join(home.REPO, p)


def _status_lines(p, nbytes=16384):
	"""Last lines of a status file (reads only its tail)."""
	p = status_abspath(p)
	if not p:
		return []
	try:
		with open(p, "rb") as f:
			f.seek(0, 2)
			size = f.tell()
			f.seek(max(0, size - nbytes))
			return [l.rstrip() for l in f.read(nbytes).decode("utf-8", "replace").splitlines()]
	except Exception:
		return []


def status_final(p, decorated=False):
	"""Return the latest STATUS line if it declares the agent finished."""
	line = PC.latest_agent_status(status_abspath(p), decorated=decorated)
	return line if line and STATUS_FINAL.match(line) else None


def status_handoff(p, decorated=False):
	"""True when the latest STATUS declares a handoff."""
	return bool(re.match(r"STATUS: HANDOFF\b", PC.latest_agent_status(status_abspath(p), decorated=decorated) or ""))


def _status_mtime(e):
	"""Time of the last change of the status file of the registry entry E (now when it cannot be read)."""
	try:
		return os.path.getmtime(status_abspath(e.get("status")))
	except (OSError, TypeError):
		return time.time()


def handoff_hint(e):
	"""The next step for the registry entry E of an agent in the state HANDOFF."""
	return f" -> start its successor: master.py brief {e['agent']} --continue"


def status_last(p):
	"""Last `STATUS:` line, else last non-empty (log) line of the status file."""
	line = PC.latest_agent_status(status_abspath(p))
	return (line or next((l.strip() for l in reversed(_status_lines(p)) if l.strip()), ""))[:140]


def done_report_text(e, n=6):
	"""The agent's final report from its status file: its 6 report lines (DONE .. COST, the last complete block) when present, else the
	last N non-empty lines; each line cut to 300 characters."""
	lines = [l.strip() for l in _status_lines(e.get("status"), 65536) if l.strip()]
	while lines and lines[-1].startswith("TOKENS:"):
		lines.pop()
	labels = ("DONE", "CHECKS", "JUDGEMENT CALLS", "RULES", "QUESTIONS", "COST")
	rep = [l for l in lines if re.match(r"^\W*(%s)\W*:" % "|".join(labels), l, re.I)]
	tail = rep[-len(labels):] if len(rep) >= len(labels) else lines[-n:]
	return "\n".join(l[:300] for l in tail)


def recent_files(e, n=3):
	"""Newest N files of an agent's work: tools/<job>/ (job = agent name and status-file stem) and repo files named in its status
	file. mtime only; no repo-wide walk; never walks TOOLING["skip_dirs"] (single files named in the status file are only stat-ed)."""
	jobs = {e.get("agent") or ""}
	if e.get("status"):
		jobs.add(os.path.splitext(os.path.basename(e["status"]))[0])
	files = set()
	for j in jobs:
		d = os.path.join(home.REPO, "tools", j)
		if j and os.path.isdir(d):
			k = 0
			for root, dirs, fs in os.walk(d):
				dirs[:] = [x for x in dirs if x not in ("__pycache__", ".git")]
				for f in fs:
					files.add(os.path.join(root, f))
					k += 1
				if k > 2000:
					break
	text = "\n".join(_status_lines(e.get("status"), 65536))
	for m in list(re.finditer(r"(?<![\w/.~-])((?:[\w.-]+/)+[\w.-]+\.\w{1,10})\b", text))[:300]:
		rel = m.group(1)
		if rel.split("/", 1)[0] in handover.skip_dirs():
			continue
		p = os.path.join(home.REPO, rel)
		if os.path.isfile(p):
			files.add(p)
	st = status_abspath(e.get("status"))
	files.discard(st)
	since = timefmt.parse_local(e.get("added"), "%Y-%m-%d %H:%M:%S") or 0	# only files changed since registration
	out = []
	for p in files:
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if t >= since:
			out.append((t, p))
	return [(t, home.rel_repo_path(p)) for t, p in sorted(out, reverse=True)[:n]]


def _looks_finished(p):
	"""Recognize a terminal status or a complete legacy report."""
	line = PC.latest_agent_status(status_abspath(p), decorated=True)
	if line and re.match(r"^STATUS: BLOCKED\b", line):
		return True	# A reported blocker needs attention, not a missing-status close suggestion.
	if line and (STATUS_FINAL.match(line) or not line.startswith("STATUS:") or line.startswith("STATUS: HANDOFF")):
		return bool(STATUS_FINAL.match(line))
	lines = [l.strip() for l in _status_lines(p) if l.strip()]
	while lines and lines[-1].startswith("TOKENS:"):
		lines.pop()
	return _ends_with_report(lines)


_REPORT_LABELS = ("DONE", "CHECKS", "JUDGEMENT CALLS", "RULES", "QUESTIONS", "COST")


def _ends_with_report(lines):
	"""T80: the tail is a complete 6-line report (DONE .. COST, in order, last non-empty line = COST) = the agent finished (old briefs)."""
	if not lines or not re.match(r"^\W*COST\W*:", lines[-1], re.I):
		return False
	i = len(_REPORT_LABELS) - 1
	for l in reversed(lines[-30:]):
		if re.match(r"^\W*%s\W*:" % _REPORT_LABELS[i], l, re.I):
			if i == 0:
				return True
			i -= 1
	return False


def _status_entries(procs):
	"""Group agent registry entries by normalized status path."""
	entries = {}
	for e in procs:
		if e.get("kind") == "agent" and e.get("status"):
			entries.setdefault(_norm_status(e["status"]), []).append(e)
	return entries


def _status_parent(p, entries):
	"""Return the closest registered primary status file of a suffixed helper."""
	p = _norm_status(p)
	if p in entries:
		return None
	folder = os.path.dirname(p)
	stem, ext = os.path.splitext(os.path.basename(p))
	for i in range(len(stem) - 2, 0, -1):
		if stem[i] in "-_.":
			parent = os.path.join(folder, stem[:i] + ext)
			if parent in entries:
				return parent
	return None


def unregistered_status_files(hours=24, *, procs=None, include_old_registered=False, helpers=None):
	"""9.3.0 (kit gap 1+2): agent status files (TOOLING["status_dir"]/*.md) changed in the last HOURS without a final
	`STATUS: DONE|FAILED ...` line and with no live registry entry: "UNREGISTERED" (no entry at all: an agent started without agent-add
	was invisible to claim/status-all) or "NO STATUS LINE" (the registry marks it done, the agent never wrote STATUS: died silently?).
	Returns [(path, mtime, quiet, kind)], newest first, then by name; quiet = unregistered and not updated for over 1 h, without a handoff."""
	sdir = os.path.join(home.REPO, home.TOOLING.get("status_dir", "docs/agent-status"))
	entries = _status_entries(running.read_procs() if procs is None else procs)
	now = time.time()
	out = []
	for p in glob.glob(os.path.join(sdir, "*.md")):
		p = _norm_status(p)
		es = entries.get(p, [])
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if now - t > hours * 3600 and not (include_old_registered and es):
			continue
		parent = _status_parent(p, entries)
		if parent:
			if helpers is not None:
				helpers.setdefault(parent, []).append(os.path.basename(p))
			continue
		if _looks_finished(p):
			continue
		if any(not e.get("done") and not e.get("archived") for e in es):
			continue	# registered and not done: status-all shows it as RUNNING/QUIET/ORPHANED
		if es and all(e.get("archived") for e in es):
			continue
		quiet = not es and now - t > 3600 and not status_handoff(p, decorated=True)
		out.append((p, t, quiet, "NO STATUS LINE" if es else "UNREGISTERED"))
	return sorted(out, key=lambda x: (-x[1], x[0]))


def clean_status_path(path):
	"""Remove surrounding brief markup without splitting quoted paths at spaces."""
	if not isinstance(path, str):
		return path
	clean = path.lstrip(" \t\r\n([{<`'\"*").rstrip(" \t\r\n)]}>`'\"*.,;:")
	return clean if clean.endswith(".md") else path


def copy_status_path(job, root, status):
	"""Map only this job's relative report or its exact absolute path inside the copy."""
	if not root or not status or os.path.realpath(root) == os.path.realpath(home.REPO):
		return None
	folder = os.path.normpath(home.TOOLING.get("status_dir", "docs/agent-status"))
	name = os.path.basename(status)
	if (os.path.isabs(folder) or ".." in folder.split(os.sep)
	        or not re.fullmatch(re.escape(job) + r"(?:-\d{8})?\.md", name)):
		return None
	relative = os.path.join(folder, name)
	path = os.path.abspath(os.path.join(root, relative))
	if os.path.normpath(status) in (relative, path):
		return PC.checked_write_path(path)


def registered_copy_status(path):
	"""Recognize the exact absolute report of a registered copy after the launch environment is gone."""
	if os.path.isabs(path):
		for row in running.read_procs():
			if (row.get("kind") == "agent" and row.get("status_root") and row.get("agent")
			    and _norm_status(row.get("status")) == _norm_status(path)):
				return copy_status_path(row["agent"], row["status_root"], path)


def collect_status(job, root, status, *, force=False, dry=False):
	"""Return whether a final report needs copying. Publish only that file, preserving its bytes. A forced replacement first keeps the
	earlier report as `<job>.prev-<sha256 prefix>.md` (a suffixed helper of the job's status file; the same report is kept once)."""
	src = copy_status_path(job, root, status)
	if not src or not status_final(src, decorated=True):
		return False
	dst = PC.checked_write_path(os.path.join(home.REPO, home.TOOLING.get("status_dir", "docs/agent-status"), os.path.basename(src)))
	with open(src, "rb") as report:
		data = report.read()
	if os.path.exists(dst):
		with open(dst, "rb") as existing:
			old = existing.read()
		if old == data:
			return False
		if not force:
			raise FileExistsError(f"keeping different project status {dst} (use --force to replace it)")
		if not dry:	# the report of the earlier run stays next to the new one, named by its content
			kept = PC.checked_write_path("%s.prev-%s.md" % (os.path.splitext(dst)[0], hashlib.sha256(old).hexdigest()[:12]))
			if not os.path.exists(kept):
				PC.state_files().write_file(kept, old)

	def exclusive(tmp, path):
		"""A concurrent creator wins even after the existence check."""
		if not PC.move_exclusive(tmp, path, atomic=True):
			raise FileExistsError(path)

	if not dry:
		PC.state_files().write_file(dst, data, replace=None if force else exclusive)
	return True


def validate_status(status, name):
	"""Reject paths outside the project and auxiliary files before touching the registry."""
	status = validate_status_path(status)
	if status is None or (os.path.basename(status).lower().endswith((".brief.md", "-brief.md", ".report.md", "-report.md"))
	        and os.path.basename(status) != name + ".md"):
		raise KitError("agent-add: expected a Markdown status file")
	return status


def validate_status_path(path):
	"""Clean a declared report path; allow a missing file and an explicitly configured external status directory."""
	if path is None:
		return None
	path = clean_status_path(path)
	if not isinstance(path, str) or not path.endswith(".md") or any(c in path for c in "\0\r\n"):
		raise KitError("agent status must be a Markdown file path")
	full = _norm_status(path)
	root = os.path.abspath(home.REPO)
	status_dir = os.path.abspath(os.path.join(root, home.TOOLING.get("status_dir", "docs/agent-status")))
	roots = [root] if home.under(status_dir, root) else [root, status_dir]
	if os.path.isdir(full) or not any(home.under(full, base) and home.under(os.path.realpath(full), os.path.realpath(base)) for base in roots):
		raise KitError("agent status must be a file inside the project or configured status directory")
	return os.path.normpath(path).replace(os.sep, "/")


def status_res():
	"""(after 'Status file:', anywhere) regexes for <status_dir>/<job>.md in a brief (TOOLING["status_dir"])."""
	sd = PC.posix_path(home.TOOLING.get("status_dir", "docs/agent-status")).rstrip("/")
	absolute = re.escape(PC.posix_path(os.path.join(home.REPO, sd)))
	prefix = r"""(?:[^\s`"'(\[{<*]+/)?""" + re.escape(sd.strip("/"))
	path = r"""((?:%s|%s)/[\w.\-]+\.md)(?=[)`"'\]}>*.,;:]*(?:\s|$))"""
	# An explicitly named absolute copy path may contain spaces before the status directory.
	named = r"""(?i)status file(?:\*\*)?:?\s*[`"'(\[{<* \t]*"""
	copy = r"""(?:[A-Za-z]:)?/[^\r\n`"'<>]*?/""" + re.escape(sd.strip("/"))
	return re.compile(named + path % (absolute, copy + "|" + prefix)), re.compile(path % (absolute, prefix))


def briefs_dir():
	"""tooling.briefs_dir (relative to the project), default <kit folder>/briefs (10.0.0; was tools/session-master/briefs)."""
	return home.TOOLING.get("briefs_dir") or home.KIT_REL + "/briefs"
