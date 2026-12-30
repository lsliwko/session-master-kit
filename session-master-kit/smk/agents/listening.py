"""`master.py listen`: `inbox-wait` that also watches the agents, the listener of the master.

Posts: which agent post wakes at once is decided in smk/session/agent_asks.py; which task-loop posts are moot in smk/session/moot.py.
Agents: a new STATUS line of the present run, a process gone without one, or a new line with one of the agreed words (READY TO
INSTALL, PART n READY, ...) is reported once (state: STATE/agent-watch.json). A running agent without a sign of life gets one
notice, which never wakes on its own. Events are collected `listener.collect_seconds` from the first one and printed with the
unread posts; a failed agent does not wait, and a busy master is left alone up to `listener.busy_max_seconds`.
Where the master is woken by a background call that ends (MASTER_WAKE "background"), an agent this session started itself wakes it
through the host's notice when its launcher ends: it is reported here only when it still runs OWN_GRACE seconds after its STATUS.
"""
import hashlib
import os
import re
import sys
import time

from smk.agents import mailbox
from smk.agents import registry
from smk.agents import status_files
from smk.base import platform_compat as PC
from smk.session import agent_asks
from smk.session import home
from smk.session import identity
from smk.session import listener
from smk.base import timefmt
from smk.session import processes

BAD = re.compile(r"(?i)status\W+(failed|blocked)")
STATUS = re.compile(r"^ {0,3}(?:(?:[-+*]|\d+[.)])[ \t]+)?(?:\d{4}-\d\d-\d\d \d\d:\d\d(?::\d\d)?[ \t:,-]+)?[*_]{0,2}status[*_]{0,2}[ \t]*:"
                    r"[ \t]*[*_]{0,2}[ \t]*([A-Za-z]+)(?![\w|`/])", re.I)
WAKES = {"DONE", "COMPLETE", "COMPLETED", "FINISHED", "HANDOFF", "BLOCKED", "FAILED", "PARTIAL"}
RESTART = re.compile(r"^(?:- \d{4}-\d\d-\d\d \d\d:\d\d successor briefed: |"
                     r"[ \t]*(?:[-*+] )?(?:\d{4}-\d\d-\d\d \d\d:\d\d(?::\d\d)? )?Follow-up started\b)")
TAIL = 32768
GROUP = listener.DEFAULTS["collect_seconds"]	# agents that end close together are reported together
OWN_GRACE = 90
RECENT = 72 * 3600	# older runs are history
QUIET = 7200	# seconds: what never wakes on its own (silent agents) is given at the latest then
REPORT_LINE = re.compile(r"^\W{0,4}(DONE|QUESTIONS|BLOCKED)\b")
STILL = 6	# silent_minutes times this: processes of the agent no longer count as life
HELPERS = re.compile(r"caffeinate|mcp|language[-_]server", re.I)
CLOCK_JUMP = 60


class Report(BaseException):
	"""Agent events were printed: the wait ends."""


def _shown(line):
	"""A line of an agent's file as printed: cut, and without control characters."""
	return "".join(c if c.isprintable() else " " for c in line[:200])


def added(entry):
	return timefmt.parse_local(entry.get("added")) or 0


def run_lines(entry):
	"""Lines of the status file that the present run wrote, the last TAIL bytes; [] when there are none."""
	try:
		path = status_files.status_abspath(entry)
		with open(path, "rb") as f:
			size = f.seek(0, os.SEEK_END)
			f.seek(max(0, size - TAIL))
			lines = f.read().decode("utf-8", "replace").splitlines()
		if os.path.getmtime(path) < added(entry) - 2:	# nothing written in this run
			return []
	except (OSError, TypeError, ValueError):
		return []
	if size > TAIL:
		lines = lines[1:]
	for i in range(len(lines) - 1, -1, -1):
		if RESTART.match(lines[i]):
			lines = lines[i + 1:]
			break
	return lines


def status_of(entry, lines=None):
	"""-> (STATUS line of the present run or None, the line of work before it, or the last line without one)."""
	lines = run_lines(entry) if lines is None else lines
	found, fence, work = None, False, []
	for line in lines:
		if line.lstrip().startswith("```"):
			fence = not fence
			continue
		m = None if fence else STATUS.match(line)
		if m:
			found = (m.group(1).upper(), line.strip(), work[-1] if work else "")
		elif line.strip():
			work.append(line.strip())
	if found and found[0] in WAKES:
		return found[1], found[2]
	return None, work[-1] if work else ""


def word_pattern(words):
	"""One pattern for the agreed WORDS, upper case as written; "N" stands for a number."""
	parts = [r"\s+".join(r"\d+" if w == "N" else re.escape(w) for w in word.split()) for word in words]
	return re.compile(r"(?<![A-Za-z])(?:%s)(?![A-Za-z])" % "|".join(parts)) if parts else None


def ready_lines(lines, pattern):
	"""The lines with an agreed word, outside code blocks and STATUS lines."""
	out, fence = [], False
	for line in lines:
		if line.lstrip().startswith("```"):
			fence = not fence
		elif not fence and pattern and pattern.search(line) and not STATUS.match(line):
			out.append(line.strip())
	return out


def report_paths(entry):
	"""Current report paths, newest first. A follow-up can reuse a work folder."""
	work = entry.get("work_dir")
	if not work:
		return []
	found = []
	for name in ("report.md", "final.md"):
		path = os.path.join(work, name)
		try:
			if os.path.getmtime(path) >= added(entry) - 2:
				found.append((os.path.getmtime(path), path))
		except OSError:
			pass
	return [path for _, path in sorted(found, reverse=True)]


def completion(entry, lines):
	"""Latest status per file and nonempty reports. An explicit failure or handoff takes precedence over DONE."""
	reports = {}
	for path in report_paths(entry):
		with open(path, encoding="utf-8", errors="replace") as f:
			text = f.read()
		if text.strip():
			reports[path] = text
	done = None
	for source in [lines] + [text.splitlines() for text in reports.values()]:
		status, fence = None, None
		for line in source:
			if line.lstrip().startswith(("```", "~~~")):
				marker = line.lstrip()[:3]
				fence = None if marker == fence else fence or marker
			elif not fence and STATUS.match(line):
				status = line
		if status and STATUS.match(status)[1].upper() in ("FAILED", "HANDOFF", "PARTIAL", "BLOCKED", "CANCELLED", "STOPPED"):
			return status.strip(), reports
		if status == "STATUS: DONE":
			done = status
	return done, reports


def report_of(entry):
	"""The DONE / QUESTIONS / BLOCKED lines of the run's final report and its path, or ""."""
	paths = report_paths(entry)
	if not paths:
		return ""
	path = paths[0]
	try:
		with open(path, "rb") as f:
			text = f.read(TAIL).decode("utf-8", "replace")
	except OSError:
		return ""
	lines = [_shown(x.strip()) for x in text.splitlines() if REPORT_LINE.match(x)][:3]
	return "".join("\n  " + x for x in lines) + "\n  report: " + path


def _mtime(path):
	try:
		return os.path.getmtime(path) if path else 0
	except (OSError, TypeError, ValueError):
		return 0


class Item(tuple):
	"""(text, keys to record) of one event, with its kind ("end", "alarm", "ready", "silent") and job."""

	def __new__(cls, text, keys, kind, job):
		item = super().__new__(cls, (text, keys))
		item.kind, item.job = kind, job
		return item


class Watch:
	def __init__(self, notified):
		"""NOTIFIED: the master's host itself announces the end of a background call of the session."""
		self.path = os.path.join(home.STATE, "agent-watch.json")
		self.notified = notified
		self.since = None	# when the oldest unreported event was first seen
		self.quiet = QUIET	# `listen --quiet`
		self.own_seen = {}
		self.collect = None	# seconds; None = GROUP
		self.busy = None	# () -> the master is at work
		self.stopped_by = None	# (registry row of an ended run) -> the line of the queued jobs it stops
		self.before = None	# (reported jobs) -> prints the unread posts, ahead of the report
		self.quiet_since = None
		self._files = {}	# status file -> (stamp, run, lines)
		self._offset = time.time() - time.monotonic()
		self._grace = 0

	def load(self):
		"""-> the saved state; None on the very first start. A damaged file: {} (report again rather than lose a report)."""
		status, data, _why = PC.state_files().load_json(self.path, dict)
		return data if status == "ok" else None if status == "missing" else {}

	def _lines(self, entry):
		"""run_lines(ENTRY), read again only when the status file changed."""
		try:
			st = os.stat(status_files.status_abspath(entry))
		except (OSError, TypeError, ValueError):
			return []
		stamp, run = (st.st_mtime_ns, st.st_size, st.st_ino), entry.get("run_id")
		path = str(entry.get("status"))
		old = self._files.get(path)
		if not old or old[:2] != (stamp, run):
			old = self._files[path] = (stamp, run, run_lines(entry))
		return old[2]

	def _silent(self, entry, seen, rows):
		"""The notice for a running ENTRY that showed no sign of life, or None. ROWS: () -> the process list."""
		minutes = listener.setting("silent_minutes")
		if not minutes or time.monotonic() < self._grace:
			return None
		work = entry.get("work_dir")
		logs = [entry.get("log") or (entry.get("agent_run") or {}).get("log")]
		if work:
			logs += [os.path.join(work, name) for name in ("claude.log", "claude.err", "agent.log")]
		try:
			status = status_files.status_abspath(entry)
		except (TypeError, ValueError):
			status = None
		last = max([added(entry), _mtime(status)] + [_mtime(p) for p in logs])
		idle = time.time() - last
		if not last or idle < minutes * 60:
			return None
		key = "%s|silent|%d" % (entry.get("run_id"), last)
		if key in seen:
			return None
		if idle < minutes * 60 * STILL:	# a command of the agent that runs is a sign of life: a wait for load or a lock
			pid = entry.get("worker_pid")
			if any(r["pid"] != pid and not HELPERS.search(r.get("cmd") or "") for _depth, r in PC.descendant_rows(rows(), {pid})):
				return None
		return key, "no new status line or log output for %d min and no command running" % (idle // 60)

	def _asked(self, posts, entry, line):
		"""True when the master has this QUESTION: / BLOCKED: of JOB as a post already."""
		m = agent_asks.ASK.search(line)
		if not m:
			return False
		words = " ".join(line[m.end():].split())[:40]
		return bool(words) and any(p.get("from") == entry.get("agent") and agent_asks.of_run(entry, p)
		                          and words in " ".join(str(p.get("text")).split()) for p in posts())

	def events(self, data):
		"""-> ([(text, keys to record with it)], [keys to record without a report])."""
		offset = time.time() - time.monotonic()
		if abs(offset - self._offset) > CLOCK_JUMP:	# a clock change or a sleep of the machine: every age looks old now
			self._offset, self._grace = offset, time.monotonic() + listener.setting("silent_minutes") * 60
		pattern, cache = word_pattern(listener.setting("ready_words")), {}

		def posts():
			if "posts" not in cache:
				from smk.session import inbox
				cache["posts"] = inbox.read_inbox(wait=2)[0]
			return cache["posts"]

		def rows():
			if "rows" not in cache:
				cache["rows"] = PC.list_processes()
			return cache["rows"]
		seen = set((data or {}).get("seen") or ())
		me, now = processes.session_pid(), time.time()
		tell, quiet = [], []
		for e in agent_asks.rows():
			run, job = e.get("run_id"), e.get("agent")
			ended = bool(e.get("worker_exit"))	# the launcher's record, written once: only it closes the run
			closed, gone = "%s|closed" % run, "%s|gone" % run
			stage = closed if ended else gone
			if not run or not e.get("worker_pid") or e.get("external") or closed in seen or now - added(e) > RECENT:
				continue
			is_running = agent_asks.alive(e) or not e.get("worker_exit") \
				and identity.identity_state(e["worker_pid"], e.get("worker_lstart")) == "unknown"	# before the file: a process that is gone wrote all it ever will
			# the very first start: what ended earlier is not news; the host announced nothing of a detached run
			if data is None and not is_running and (not e.get("detached") or e.get("done")):
				quiet.append(stage)
				continue
			if not is_running and stage in seen:	# all is told, but how the run ended
				continue
			lines = self._lines(e)
			line, before = status_of(e, lines)
			key = "%s|%s" % (run, line)
			tasks = " ".join("T%s" % t for t in e.get("tasks") or ())
			head = "agent %s%s: " % (job, " (%s)" % tasks if tasks else "")
			for found in ready_lines(lines, pattern):
				mark = "%s|line|%s" % (run, hashlib.sha1(found.encode("utf-8", "replace")).hexdigest()[:16])
				if mark in seen:
					continue
				if self._asked(posts, e, found):
					quiet.append(mark)
					continue
				tell.append(Item(head + _shown(found) + "\n  in: " + str(status_files.status_abspath(e)), [mark], "ready", job))
			launcher = e.get("launcher_pid")
			own = self.notified and bool(me) and e.get("pid") == me and not e.get("detached") \
				and (not launcher or PC.pid_alive(launcher) is True)
			work = e.get("work_dir")
			box = None if is_running or not work else mailbox.box_of(work)
			mail = box and (e.get("mail_run") or mailbox.run_of(box))	# the folder keeps the messages of earlier runs
			left = len(mailbox.undelivered(box, mail)) if box else 0
			lost = len(mailbox.unconfirmed(box, mail)) if box else 0
			failed = ended and bool(line) and not BAD.search(line) and registry.agent_state(e) == "FAILED"	# a failed run behind a good status line
			if not is_running:
				waits = (left or lost) and gone not in seen	# the host's notice says nothing about lost messages
				known = own or (key if line else gone) in seen
				if known and not waits and not (failed and key in seen):
					quiet.append(stage)
					continue
			elif not line or key in seen:
				silent = None if line else self._silent(e, seen, rows)
				if silent:
					tell.append(Item(head + silent[1], [silent[0]], "silent", job))
				continue
			elif own and now - self.own_seen.setdefault(key, now) < OWN_GRACE:
				continue
			if line:
				text = head + _shown(line) + ("\n  before: " + _shown(before) if before else "")
				kind = "alarm" if failed or BAD.search(line) else "end"
				if failed:
					text += "\n  the run FAILED (exit %s)" % e.get("worker_rc")
			else:
				rc = e.get("worker_rc")
				text = head + "process gone without a STATUS line%s" % ("" if rc is None else " (exit %s)" % rc) \
					+ ("\n  last line: " + _shown(before) if before else "")
				kind = "alarm"
				if ended and rc == 0:
					try:
						status, reports = completion(e, lines)
						if reports and status in (None, "STATUS: DONE"):
							text = head + (status or "report written, no standalone STATUS: DONE") + " (exit 0)"
							kind = "end"
					except OSError:
						pass
			text += report_of(e) + (self.stopped_by(e) if self.stopped_by else "")
			if left:
				text += "\n  %d message(s) of the master never reached it (master.py agent-tell %s --list)" % (left, job)
			if lost:
				text += ("\n  %d message(s) of the master taken, delivery not confirmed: check before sending again "
				         "(master.py agent-tell %s --list)" % (lost, job))
			tell.append(Item(text, ([key] if line else []) + ([] if is_running else [stage]), kind, job))
		return tell, quiet

	def record(self, data, keys):
		old = [k for k in (data or {}).get("seen") or () if k not in set(keys)]
		PC.state_files().write_json(self.path, {"seen": (old + keys)[-4000:]})

	def tick(self):
		"""Raise Report after printing the agents' news; under a lock, so that two listeners never report the same."""
		sf = PC.state_files()
		os.makedirs(home.STATE, exist_ok=True)
		with sf.locked(self.path, sf.HOOK_WAIT):
			data = self.load()
			tell, quiet = self.events(data)
			waking = [t for t in tell if t.kind != "silent"]
			self.since = (self.since or time.monotonic()) if waking else None
			self.quiet_since = (self.quiet_since or time.monotonic()) if tell else None
			if not self._due(tell, waking):
				if quiet or data is None:
					self.record(data, quiet)
				return
			self._print(data, tell, quiet)
		raise Report()

	def _due(self, tell, waking):
		if not tell:
			return False
		if any(t.kind == "alarm" for t in tell):
			return True
		now = time.monotonic()
		if waking:
			waited = now - self.since
			if waited < (GROUP if self.collect is None else self.collect):
				return False
		elif now - self.quiet_since < self.quiet:
			return False
		else:
			waited = now - self.quiet_since
		return waited >= listener.setting("busy_max_seconds") or not (self.busy and self.busy())

	def _print(self, data, tell, quiet):
		if self.before:
			self.before({t.job for t in tell if t.kind in ("end", "alarm")})
		print("%d agent report(s):" % len(tell))
		for text, _keys in tell:
			print(text)
		sys.stdout.flush()	# recorded only once it is out
		self.record(data, quiet + [k for _text, keys in tell for k in keys])

	def flush(self):
		"""Posts wake the master: give what waits here along. Never raises."""
		try:
			sf = PC.state_files()
			os.makedirs(home.STATE, exist_ok=True)
			with sf.locked(self.path, sf.HOOK_WAIT):
				data = self.load()
				tell, quiet = self.events(data)
				if tell:
					self.since = self.quiet_since = None
					self._print(data, tell, quiet)
		except Exception as exc:	# the posts are out already
			print("agent watch: %s: %s" % (type(exc).__name__, exc), flush=True)
