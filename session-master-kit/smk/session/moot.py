"""Task-loop posts that need nothing any more at the moment of a wake: they never wake the master and are dropped then.

Only posts of the task loop can be moot; anything that cannot be checked counts as still wanted."""
import json
import os
import re

from smk.base import platform_compat as PC
from smk.session import agent_asks
from smk.session import home
from smk.session import processes

WORKING_SECONDS = 60 * 60	# an answer the master got this recently is being worked on
_START = re.compile(r"^Start (T\d+(?:, T\d+)*)\.")
_AGENT = re.compile(r"^(?P<job>\S+) (?:may be done:|finished, T\d+ open:)")
_DONE = re.compile(r"^T\d+: agents done \((?P<jobs>.*)\): close or next step\.")
_WATCHDOG = re.compile(r"^WATCHDOG (?P<job>[^:\s]+): (?P<why>.*)")
_ANSWERED = re.compile(r"^ANSWERED, NOT HANDLED: Q(\d+)\b")
_LEFTOVER = re.compile(r"\bpid (\d+) still runs")


class Facts:
	"""What the checks look at, read once and only when a post needs it."""

	def __init__(self, reported=()):
		self.reported = set(reported)	# jobs whose end the listener reports or reported
		self._pending = False
		self._answer_ids = {}
		self._seen = None

	def entry(self, job):
		return next((e for e in agent_asks.rows() if e.get("agent") == job), None)

	def told(self, job):
		"""True when the end of JOB needs no second post: reported, marked done, and the job does not run again."""
		e = self.entry(job)
		if not e or agent_asks.alive(e):
			return False
		if job in self.reported or e.get("done"):
			return True
		if self._seen is None:
			status, data, _why = PC.state_files().load_json(os.path.join(home.STATE, "agent-watch.json"), dict)
			self._seen = set(data.get("seen") or ()) if status == "ok" else set()
		return "%s|closed" % e.get("run_id") in self._seen

	def overloaded(self):
		load = PC.load_average()
		return load is not None and bool(processes.load_limit_reason(load))

	def answered(self):
		"""Numbers of the questions with an answer nobody handled, or None when the ledger cannot tell."""
		if self._pending is False:
			try:
				from smk.ledger import question_cmds, store
				found = question_cmds.unhandled_answers(store.ledger_events(False))
				for ev in found:
					self._answer_ids.setdefault(ev["id"], set()).add(ev.get("answer_id"))
				self._pending = set(self._answer_ids)
			except Exception:
				self._pending = None
		return self._pending

	def in_hand(self, number):
		"""True when the waiting answer to Q<NUMBER> itself (by its answer_id, a mention of the number is not enough) reached the
		master less than WORKING_SECONDS ago."""
		from smk.session import batching
		from smk.session import inbox
		from smk.session import master_lock
		done = batching.delivered((master_lock.read_lock() or {}).get("fence_token"))[1]
		self.answered()
		ids = self._answer_ids.get(number) or ()
		return any(p.get("from") == "dashboard" and p.get("answer_id") in ids and batching.age(p) < WORKING_SECONDS
		           and (str(p.get("inbox_id")) in done or p.get("handled")) for p in inbox.read_inbox(wait=2)[0])


def moot(post, facts=None):
	"""True when POST needs nothing now. Never raises."""
	try:
		if post.get("from") != "task-loop":
			return False
		facts, text = facts or Facts(), str(post.get("text") or "")
		if _START.match(text):
			return facts.overloaded()
		m = _AGENT.match(text)
		if m:
			return facts.told(m["job"])
		m = _DONE.match(text)
		if m:
			jobs = [j for j in m["jobs"].split(", ") if not j.startswith("+")]
			return bool(jobs) and all(facts.told(j) for j in jobs)
		m = _WATCHDOG.match(text)
		if m:
			left = _LEFTOVER.search(m["why"])
			if left:
				return PC.pid_alive(int(left[1])) is False
			return facts.told(m["job"])
		m = _ANSWERED.match(text)
		if m:
			pending = facts.answered()
			return pending is not None and int(m[1]) not in pending or facts.in_hand(int(m[1]))
		return False
	except Exception:
		return False
