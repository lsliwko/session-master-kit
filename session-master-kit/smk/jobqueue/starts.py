"""When an agent job of the queue may start: its conditions, the approval of the master, its brief, the room on this computer and the
provider. Nothing is started or written here. The service asks at every look and the wrapper (agent_job.py) asks again before the start.

An agent row is a job of kind "agent" with the dict `start` (a job without it is an ordinary one, whatever its kind): job, brief, sha, providers, options, follow_up, fence, base, base_id,
expect, when (the conditions), passed (what stays accepted), held (its own hold), begun (the start that was made), later (the wrapper
said no: not again before that time), told (what the master was woken for). A reminder is a row of kind "next": it has no room, provider or approval, only conditions and a text."""
import functools
import hashlib
import json
import os
import re
import shutil
import time

from smk.base.binding import for_master
from smk.ledger import access
from smk.agents.brief_files import writable_files  # noqa: F401  (old queue API)
from smk.agents import chain
from smk.agents import listening
from smk.agents import reviewers
from smk.agents import workdirs
from smk.base import platform_compat as PC
from smk.copies import patches
from smk.base.errors import KitError
from smk.base.flat import submod
from smk.jobqueue import plan
from smk.jobqueue import store
from smk.agents import registry
from smk.session import agent_asks
from smk.session import disk_guard
from smk.session import home
from smk.session import identity
from smk.session import inbox
from smk.session import listener
from smk.session import master_lock
from smk.session import processes

INCOMPLETE = "Incomplete ledger history. Restore missing revisions before starting this job."
PLACE = store.PLACE
KINDS = ("agent", "next")
SWITCHED_OFF = "agent jobs in the queue are switched off in the settings"
BLIND_SECONDS = 600	# a reading that is missing so long wakes the master once
_ANSWER = re.compile(r"\(?([a-z])\)?(?:[ \t.:]+(.*))?", re.S | re.I)
_NAMED = re.compile(r"[`\"']((?:/)[^`\"'\n]+)[`\"']|(?<![\w.~:/$}>*-])(/[\w.@+-]+(?:/[\w.@+-]+)+)(/?[*?<{\[$]?)")
POSTED = " [the job posted to the master: it counts as done when the posts are read]"


# ---- conditions ----

def parse_when(text):
	"""The conditions of --when, comma separated: the words of `t-block --on` (T5, Q8, agent JOB, date, version) and job N, Q8=a,
	file PATH, patch FILE in DIR. All of them must hold."""
	access.current(submod)	# the modules below need it loaded
	from smk.ledger import field_cmds
	refs = []
	for part in (" ".join(p.split()) for p in text.split(",")):
		word, _, arg = part.partition(" ")
		word = word.lower()
		choice = re.fullmatch(r"(?i)(q[1-9]\d*)=\(?([a-z])\)?", part)
		patch = re.fullmatch(r"(.+) in (.+)", arg) if word == "patch" else None
		if choice:
			refs.append("%s=%s" % (choice[1].upper(), choice[2].lower()))
		elif word == "job" and re.fullmatch(r"[1-9]\d*", arg):
			refs.append("job " + arg)
		elif word == "file" and arg:
			refs.append("file " + _full(arg))
		elif patch:
			refs.append("patch %s in %s" % (_full(patch[1]), _full(patch[2])))
		else:
			try:
				found = field_cmds._task_wait_refs(part)
			except KitError:
				found = ["author"]
			if found[0].startswith("author"):
				raise ValueError("--when needs Tn, Qn, Qn=a, agent JOB, job N, date ISO, version X.Y.Z, file PATH or patch FILE in DIR, "
				                 "not: %s" % (part or "nothing"))
			refs += found
	return list(dict.fromkeys(refs))


def _full(path):
	return os.path.abspath(os.path.expanduser(path))


class Facts:
	"""What the conditions look at, read once per look and only when a row needs it."""

	def __init__(self, state, now=None):
		self.state, self.now = state, now or time.time()
		self._posts = self._unread = self._ledger = self._values = self._threads = self._rows = self._by_agent = None

	def values(self):
		if self._values is None:
			access.current(submod)
			from smk.ledger import places, revisions
			self._ledger = revisions.load(places.ledger_path())
			self._values = self._ledger.values
		return self._values

	def threads(self):
		"""The question threads, for what only they tell: whether a closed question was answered."""
		if self._threads is None:
			access.current(submod)
			from smk.ledger import replay, store as ledger_store
			self._threads = replay.question_threads(ledger_store.ledger_events(False))
		return self._threads

	def posts(self):
		if self._posts is None:
			self._posts, read = inbox.read_inbox(wait=2)
			self._unread = [p for p in self._posts[read:] if not p.get("handled")]
		return self._posts

	def unread(self):
		self.posts()
		return self._unread

	def entry(self, job):
		rows = agent_asks.rows()	# a new list once the registry file changed
		if rows is not self._rows:
			self._rows, self._by_agent = rows, None
			return next((e for e in rows if e.get("agent") == job), None)
		if self._by_agent is None:	# asked again: one index instead of a search each time
			self._by_agent = {e.get("agent"): e for e in reversed(rows)}
		return self._by_agent.get(job)

	def version(self):
		return access.current(submod).host.up("kit_version")()


def condition(ref, row, facts):
	"""(verdict, text) of the condition REF. Verdict: "ok"; "wait"; "failed" (its job was not successful, somebody told the master);
	"never" and "ask" (the master must know); "drop" (another choice was made, for which another row waits)."""
	word, _, arg = ref.partition(" ")
	if ref in row["start"]["passed"] and word == "patch":
		return "ok", ""
	if re.fullmatch(r"T\d+", ref):
		return _task(ref, facts)
	if re.fullmatch(r"Q\d+(=[a-z])?", ref):
		return _question(ref, row, facts)
	if word in ("job", "agent"):
		verdict, text = _job(int(arg), row, facts) if word == "job" else _agent(arg, row, facts)
		if text.endswith(POSTED) and ref in row["start"]["passed"] and row["start"]["passed"][ref] == _run_of(ref, facts):
			return "ok", ""
		return verdict, text
	if word == "date":
		from smk.base import timefmt
		stamp = timefmt.parse_local(arg)
		return ("ok", "") if stamp is not None and facts.now >= stamp else ("wait", "waits for " + arg)
	if word == "version":
		access.current(submod)
		from smk.ledger import replay
		have, want = replay._release_version(facts.version() or ""), replay._release_version(arg)
		return ("ok", "") if have and want and have >= want else ("wait", "waits for version " + arg)
	if word == "file":
		return ("ok", "") if os.path.exists(arg) else ("wait", "waits for the file " + arg)
	name, _, folder = arg.rpartition(" in ")
	return ("ok", "") if patched(name, folder) else ("wait", "waits for %s in %s" % (os.path.basename(name), folder))


def _task(ref, facts):
	values = facts.values()
	if "gap" in values:
		return "wait", INCOMPLETE
	task = values.get(ref)
	if not task:
		return "never", "%s is not in the ledger" % ref
	if task.get("stage") == "prerelease":	# finished, as `t-block --on` counts it
		return "ok", ""
	if task.get("stage") != "closed":
		return "wait", "waits for " + ref
	outcome = (facts.values().get(task.get("completion")) or {}).get("outcome")
	return ("ok", "") if outcome in (None, "done") else ("never", "%s was closed as %s" % (ref, outcome))


def _answer(values, number):
	"""(the present answer to question NUMBER or None, the text which asked for it)."""
	answer, prompt = None, ""
	for i in range((values.get(number) or {}).get("last", 0), 0, -1):
		turn = values.get("%s/%d" % (number, i)) or {}
		kind = turn.get("turn")
		if answer is not None:
			if turn.get("side") == "master":
				prompt = str(turn.get("text") or "")
				break
		elif kind == "answer":
			answer = str(turn.get("text") or "")
		elif kind != "reply" and not turn.get("no_answer") or turn.get("ask"):
			break	# asked again, or the author wrote more
	return answer, prompt


def pin(ref, facts):
	"""Resolve one exact outstanding prompt at submission."""
	number, _, want = ref.partition("=")
	values = facts.values()
	if "gap" in values:
		raise ValueError(INCOMPLETE)
	q = values.get(number) or {}
	key = "%s/%s" % (number, q.get("last"))
	turn = values.get(key) or {}
	if q.get("turn") != "author" or turn.get("side") != "master":
		raise ValueError("Specify a current open prompt for " + number)
	if turn.get("approval"):
		if turn.get("all_pictures") or want.upper() not in "ABC"[:turn["approval"]]:
			raise ValueError("No matching picture on " + number)
	elif want not in {a["id"] for a in turn.get("proposed_answers", [])}:
		raise ValueError("No matching proposed answer on " + number)
	return "%s@%d" % (key, facts._ledger.versions[key])


def _pinned(ref, row, facts, expected):
	"""A pass can never acknowledge a changed or missing prompt."""
	values = facts.values()
	if "gap" in values:
		return "wait", INCOMPLETE
	number, _, want = ref.partition("=")
	key, _, version = expected.partition("@")
	stale = "ask", "%s changed or was lost. Set the wait again." % expected
	if not key.startswith(number + "/") or str(facts._ledger.versions.get(key)) != version:
		return stale
	q = values.get(number, {})
	if not q or "archive/" + number in values:
		return stale
	i = q.get("last", 0)
	last = "%s/%s" % (number, i)
	while i > 0 and last != key:
		turn = values.get(last, {})
		if turn.get("turn") != "reply" or turn.get("side") != "master" or turn.get("ask"):
			break
		i -= 1
		last = "%s/%s" % (number, i)
	if last == key:
		return ("wait", "waits for your answer to " + expected) if q.get("turn") == "author" else stale
	answer = values.get(last, {})
	if answer.get("prompt") != expected or answer.get("turn") != "answer" or not answer.get("tracked") or answer.get("closure"):
		return stale
	decision = answer.get("decision")
	if decision:
		if decision.get("action") != "approve":
			return "never", "Approval refused on " + expected
		chosen = decision.get("option", "").lower()
		remark = decision.get("note")
	else:
		chosen = answer.get("chosen")
		remark = not any(item["id"] == chosen and item["text"] == answer.get("text") for item in values[key].get("proposed_answers", []))
	if not chosen or remark:
		return "ask", "Review the answer to " + expected + " and set the wait again."
	if chosen != want:
		other = "%s=%s" % (number, chosen)
		if any(other in j.get("start", {}).get("when", []) for j in facts.state["jobs"] if j["id"] != row["id"]):
			return "drop", "Another option was chosen on " + expected
		return "never", "Another option was chosen on " + expected
	return "ok", ""


def recheck(row, state):
	"""Recheck ledger completeness and pinned choices under the launch lock."""
	facts = Facts(state)
	if any(re.fullmatch(r"[TQ]\d+(?:=[a-z])?", ref) for ref in row["start"]["when"]) and "gap" in facts.values():
		return INCOMPLETE
	for ref, expected in row["start"].get("_pins", {}).items():
		verdict, text = _pinned(ref, row, facts, expected)
		if verdict != "ok":
			return text
	return None


def _question(ref, row, facts):
	if ref in row["start"].get("_pins", {}):
		return _pinned(ref, row, facts, row["start"]["_pins"][ref])
	number, _, want = ref.partition("=")
	values = facts.values()
	if "gap" in values:
		return "wait", INCOMPLETE
	access.current(submod)
	from smk.ledger import merge
	# Only unversioned edges transfer waits, even in a chain with newer merges.
	stored = facts._ledger.stored if getattr(facts, "_ledger", None) is not None else {}
	links = merge.recorded({k: values[k] for k in values if "/merge/" in k and k not in stored})
	if int(number[1:]) in links and not _answer(values, number)[0]:	# merged without an answer of its own: the open one counts
		open_one = "Q%d" % merge.root(links, int(number[1:]))
		if want:	# its letters are not those of the open question
			return "never", "%s was merged into %s: give the condition again" % (number, open_one)
		number = ref = open_one
	question = values.get(number)
	if not question:
		return "never", "%s is not in the ledger" % number
	from smk.ledger import item_facts
	if question.get("turn") == "closed":
		if item_facts.unanswered(facts.threads(), int(number[1:])):
			return "never", "%s was closed without an answer" % number
	answer, prompt = _answer(values, number)
	# consent is not a wait: any other decision starts nothing, whatever was written after it, and no release makes it one
	if (answer is not None or question.get("turn") == "closed") and item_facts.refused(facts.threads(), int(number[1:])):
		return "never", "%s asks an approval and was not approved: reopen it, or give the condition again" % number
	if answer is None:
		if question.get("turn") == "closed":
			return ("never", "%s was closed without an answer" % number) if want else ("ok", "")
		return "wait", "waits for your answer to " + number
	if row["start"]["passed"].get(ref) == answer:
		return "ok", ""
	if not want:
		return "ok", ""
	approval = (facts.threads().get(int(number[1:])) or {}).get("approval")
	approved = approval and re.match(r"(?i)approved? ([A-C])(?: \([^\n]*\))?[.!]?[ \t]*(?:$|(\n\s*\S))", answer.strip())
	choice = approved[1].lower() if approved else clean_choice(answer, prompt)
	if choice is None or choice == want and approved and approved[2]:	# a note under another picture's approval does not make it this one's
		return "ask", "the answer to %s has a remark: %s" % (number, " ".join(answer.split())[:80])
	if choice == want:
		return "ok", ""
	other = "%s=%s" % (number, choice)
	if any(other in r["start"]["when"] for r in facts.state["jobs"] if r["kind"] in KINDS and r["id"] != row["id"] and "start" in r):
		return "drop", "%s was answered with (%s)" % (number, choice)
	return "never", "%s was answered with (%s), not (%s)" % (number, choice, want)


def _run_of(ref, facts):
	"""The id of the newest run of the agent that the condition REF (agent JOB, job N) names, when it has ended, or None."""
	word, _, arg = ref.partition(" ")
	other = store.job(facts.state, int(arg)) if word == "job" else None
	entry = facts.entry(((other or {}).get("start") or {}).get("job") if word == "job" else arg)
	return entry.get("run_id") or entry.get("added") if entry and not running(entry) else None


def accepts(ref, row, facts):
	"""What a release of ROW notes for its condition REF, which then holds: the present answer when it has a remark; the run of an
	agent that ended well but whose posts are not read yet. None: a release does not change this condition."""
	verdict, text = condition(ref, row, facts)
	if verdict == "ask" and ref in row["start"].get("_pins", {}):
		raise ValueError(text)
	if verdict == "ask":
		return answer_now(ref, facts)
	return _run_of(ref, facts) if verdict == "failed" and text.endswith(POSTED) else None


def answer_now(ref, facts):
	"""The text of the present answer to the question of REF, as `queue release` accepts it."""
	number, values = ref.partition("=")[0], facts.values()
	last = (values.get(number) or {}).get("last", 0)
	return next((str(t.get("text") or "") for t in (values.get("%s/%d" % (number, i)) or {} for i in range(last, 0, -1))
	             if t.get("turn") == "answer"), None)


def clean_choice(answer, prompt):
	"""The letter of an ANSWER that is one choice and nothing else: the letter alone, or with the words of that choice in PROMPT, as the
	page sends it. None for everything else."""
	m = _ANSWER.fullmatch(answer.strip())
	if not m:
		return None
	letter, rest = m[1].lower(), _plain(m[2] or "")
	if not rest:
		return letter
	for found in re.finditer(r"(?ims)^\W*\(%s\)[ \t]*(.*?)(?=^\W*\([a-z]\)|\n\s*\n|\Z)" % letter, prompt):
		if _plain(found[1]) == rest:
			return letter
	return None


def _plain(text):
	return " ".join(re.sub(r"[*_`]", "", text).split()).rstrip(".").lower()


def _job(number, row, facts):
	other = store.job(facts.state, number)
	if other is None:	# it was there when the row was handed in and is not kept for ever
		return "never", "job %d is no longer in the queue" % number
	if other["state"] not in store.FINAL:
		below = other["state"] == "waiting" and plan.order(other) > plan.order(row)
		return "wait", "waits for job %d%s" % (number, " (below)" if below else "")
	if other["state"] == "cancelled":
		return "never", "job %d was cancelled" % number
	if other["kind"] == "agent" and "start" in other:
		verdict, text = _agent(other["start"]["job"], row, facts)
		if other["state"] != "done" and (verdict == "ok" or text.endswith(POSTED) and not str(other["why"]).endswith(POSTED)):	# another run of the same name does not count
			verdict, text = "failed", "waits for job %d, which failed" % number
		return verdict, text and ("job %d: %s" % (number, text) if not text.startswith("waits for job") else text)
	return ("ok", "") if other["state"] == "done" else ("never", "job %d failed" % number)


def _agent(job, row, facts):
	for other in facts.state["jobs"]:
		if other["kind"] == "agent" and "start" in other and other["start"]["job"] == job and other["id"] < row["id"] and other["state"] not in store.FINAL:
			return "wait", "waits for agent %s (job %d)" % (job, other["id"])
	entry = facts.entry(job)
	if not entry:
		return "wait", "waits for agent %s, which never ran" % job
	if running(entry):
		return "wait", "waits for the end of agent " + job
	state, line = result_of(entry, facts)
	if state == "reported":
		return "wait", "waits for agent " + line
	return ("ok", "") if state == "done" else ("failed", "waits for agent " + line)


def running(entry):
	"""True while the run of the registry ENTRY goes on, also when that cannot be told."""
	if entry.get("launcher_pid") and identity.identity_state(entry["launcher_pid"], entry.get("launcher_lstart")) != "dead":
		return True
	if entry.get("worker_exit"):
		return False
	if entry.get("worker_pid"):
		return identity.identity_state(entry["worker_pid"], entry.get("worker_lstart")) != "dead"
	return not (entry.get("done") or entry.get("ended") or entry.get("archived") or entry.get("launcher_pid"))


def verdict_of(entry, facts):
	"""Whether this run releases its followers, and the reason."""
	state, line = result_of(entry, facts)
	return state == "done", line


def result_of(entry, facts):
	"""Recheck the files at each decision. A report can be completed or amended after the worker exits."""
	job = entry["agent"]
	rc = entry.get("worker_rc") if entry.get("worker_exit") or not entry.get("worker_pid") else 1
	if rc != 0:
		return "failed", chain.job_result(job, rc or 1, float("inf"))[1]
	lines = listening.run_lines(entry)
	try:
		status, reports = listening.completion(entry, lines)
	except OSError as ex:
		return "failed", "%s: report not readable: %s" % (job, ex)
	if not reports or status not in (None, "STATUS: DONE"):
		return "failed", "%s: %s" % (job, status if reports else "no written report")
	line = "%s: %s (report %s)" % (job, status or "report written, no standalone STATUS: DONE", next(iter(reports)))
	if not status:
		return "reported", line
	texts = list(reports.values())
	if not any(chain._decided(t) for t in texts):
		if not all(chain._nothing_asked(t) for t in texts) or not chain._nothing_asked("\n".join(lines), require_none=False):
			return "failed", line + " [needs QUESTIONS: none with no open question]"
	if any(p.get("from") == job and agent_asks.of_run(entry, p) for p in facts.unread()):
		return "failed", line + POSTED
	return "done", line


def read_by_now(state, facts):
	"""Rows now complete after a missing status was supplied or a post was read."""
	found = []
	for row in state["jobs"]:
		if row["kind"] == "agent" and "start" in row and row["state_dir"] == home.STATE and (
			    row["state"] == "reported" or row["state"] == "failed" and str(row["why"]).endswith(POSTED)):
			entry = facts.entry(row["start"]["job"])
			if entry and owns(row, entry) and verdict_of(entry, facts)[0]:
				found.append(row["id"])
	return found


def patched(name, folder):
	"""True when every hunk of the patch file NAME is in FOLDER and none can be applied any more."""
	return os.path.isfile(name) and os.path.isdir(folder) and patches.is_applied(folder, name)


# ---- brief and base ----

def sha_of(path):
	try:
		with open(path, "rb") as f:
			return hashlib.sha256(f.read()).hexdigest()
	except OSError:
		return None


def named_files(text, work, job):
	"""The absolute paths that a brief names, without patterns, the job's own work folder and its status file."""
	found = []
	for m in _NAMED.finditer(text):
		path = m[1] or m[2]
		if m[1]:
			if re.search(r"[*?<>{}\[\]$|]", path):
				continue
			if not os.path.exists(path) and os.path.isfile(path.split(" ")[0]):
				path = path.split(" ")[0]	# a command with arguments; else the whole quoted text is the path
		elif m[3] and m[3].strip("/"):
			continue
		path = os.path.normpath(path.rstrip(".,;:"))
		top = "/" + path.strip("/").split("/")[0]
		if "/" in path.strip("/") and os.path.isdir(top) and not home.under(path, work) and os.path.basename(path) != job + ".md":
			found.append(path)
	return list(dict.fromkeys(found))


def missing_files(start):
	"""The files that the brief names or expects and that are not there."""
	with open(start["brief"], encoding="utf-8-sig", errors="replace") as f:
		named = named_files(f.read(), os.path.join(workdirs.agents_folder(), start["job"]), start["job"])
	return [p for p in dict.fromkeys(named + start["expect"]) if not os.path.exists(p)]


def tree_files(folder):
	"""{path: SHA-256} of the files below FOLDER, by the rules of the working copies."""
	from smk.copies import copies as copies_module
	copies = for_master(copies_module, submod)
	return {rel: copies._sha_file(path) for rel, path in copies._walk(folder)}


def base_file(number):
	return store.path("logs", "%d.base" % number)


def base_change(row):
	"""How the base folder of ROW differs from the approved one, or None."""
	start = row["start"]
	if not start["base"]:
		return None
	files = tree_files(start["base"]) if os.path.isdir(start["base"]) else {}
	from smk.copies import copies
	if for_master(copies, submod)._base_id({k: [v] for k, v in files.items()}) == start["base_id"]:
		return None
	old = PC.state_files().read_json(base_file(row["id"]), {}, dict)
	return "base changed: %d files" % len({k for k in set(old) | set(files) if old.get(k) != files.get(k)})


# ---- room ----

def readings(state, row_id=None):
	"""The present numbers for room(). ROW_ID: the row that starts now, which does not count itself."""
	from smk.jobqueue import machine_runs
	mr = for_master(machine_runs, submod)
	with processes.proc_table_snapshot():
		mine = mr.agents({"state": home.STATE, "project": home.PROJECT})
		others = sum(len(mr.agents(e)) for e in mr.others())
	rows = {e.get("agent"): listening.added(e) for e in agent_asks.rows() if e.get("worker_pid") or e.get("launcher_pid")}
	for j in state["jobs"]:	# started, not in the registry yet
		if "start" in j and j["kind"] == "agent" and j["state"] in store.ACTIVE and j["id"] != row_id:
			name = j["start"]["job"]
			rows[name] = max(rows.get(name, 0), j["started_ts"] or 0)
			mine += [name] if name not in mine else []
	free = None
	try:
		free = min(shutil.disk_usage(p).free for p in (workdirs.agents_folder(), home.PROJECT, _temp()) if os.path.isdir(p)) / 2 ** 30
	except (OSError, ValueError):
		pass
	return {"load": PC.load_average(), "mem_pct": PC.memory_percent(), "mem_total_gb": PC.memory_total(), "disk_gb": free, "agents": len(mine) + others,
	        "last_start": max(rows.values(), default=0), "running_since": [rows[n] for n in mine if rows.get(n)],
	        "quiet": any(s.get("quiet") for s in mr.slots()), "max_agents": mr.settings()["max_agents"]}


def _temp():
	import tempfile
	return tempfile.gettempdir()


def room(r, cfg, now):
	"""(why no further agent may start with the readings R or None, True when a reading is missing). A limit of 0 is off."""
	for key, limit, name in (("load", "max_load", "load"), ("mem_pct", "min_free_mem_pct", "memory"), ("disk_gb", "min_disk_gb", "free disk")):
		if cfg[limit] and r[key] is None:
			return name + " cannot be read", True
	if r["quiet"]:
		return "a quiet heavy run holds this computer", False
	most = min([n for n in (cfg["max"], r["max_agents"]) if n] or [float("inf")])
	if r["agents"] >= most:
		return "%d agents run, limit %d" % (r["agents"], most), False
	age = now - r["last_start"]
	if -cfg["gap_seconds"] < age < cfg["gap_seconds"]:
		return "next start in %d s" % (cfg["gap_seconds"] - max(age, 0) + 0.999), False
	# the load average and the free memory lag behind a start
	young = sum(now - t < cfg["settle_seconds"] for t in r["running_since"])
	extra = " (%d young agent%s counted in)" % (young, "s" * (young > 1)) if young else ""
	if cfg["max_load"]:
		load = r["load"] + young * cfg["load_per_agent"]
		if load >= cfg["max_load"]:
			return "load %.1f, limit %g%s" % (load, cfg["max_load"], extra), False
	if cfg["min_free_mem_pct"]:
		free = r["mem_pct"] - (100.0 * young * cfg["mem_per_agent_gb"] / r["mem_total_gb"] if r["mem_total_gb"] else 0)
		if free < cfg["min_free_mem_pct"]:
			return "memory %.0f percent free, %g needed%s" % (free, cfg["min_free_mem_pct"], extra), False
	if cfg["min_disk_gb"] and r["disk_gb"] < cfg["min_disk_gb"]:
		return "disk %.0f GB free, %g needed" % (r["disk_gb"], cfg["min_disk_gb"]), False
	return None, False


def provider_block(name, lock, kind, cfg):
	"""Why no agent of the provider NAME may start now, from the saved numbers only, or None."""
	from smk.usage import provider_quota
	quota = for_master(provider_quota, submod)
	try:
		pq = home.CONFIG.get("provider_quotas") if isinstance(home.CONFIG, dict) else None
		budgets = pq.get("budgets") if isinstance(pq, dict) else None
		# the used tokens decide only against a budget of this provider: without one they are not counted
		counted = not isinstance(home.CONFIG, dict) or isinstance(budgets, dict) and str(name).strip().lower() in budgets
		with quota.cache_only_here():	# not for the other threads of this process
			seen = quota.probe_provider_quota(name, state_dir=home.STATE, config=home.CONFIG, _stats=None if counted else {})
	except Exception:
		seen = None	# no saved number does not block: the launcher asks the provider itself
	ok, why = quota.provider_usable(name, home.STATE, home.CONFIG, master_provider=lock.get("provider"), quota=seen, kind=kind)
	if not ok:
		return why
	left = seen.get("remaining_pct") if isinstance(seen, dict) else None
	if left is not None and left <= cfg["min_quota_pct"] and not home.P.get_provider(name).agent_quota_advisory(seen.get("source")):
		return "%s %g percent left, %g kept" % (name, left, cfg["min_quota_pct"])
	return None


def review_block(start, name):
	"""Why the provider NAME may not run the review START, or None (also for every other job)."""
	from smk.agents import agent_context
	if not (start.get("review") or for_master(agent_context, submod).is_review(start["options"].get("kind"))):
		return None
	allowed = reviewers.reviewers(explicit=True)
	return None if allowed is None or name in allowed else reviewers.refusal(name, allowed)


# ---- the approval ----

def live_lock():
	"""The lock of a master that lives, or None. It only reads: master_lock.live_lock() would elect one."""
	lock = master_lock.read_lock()
	return lock if lock and processes.owner_state(lock) == "alive" and lock.get("fence_token") is not None else None


OLD_HOLD = "agents-hold.json"	# the one hold of all installations, written by kits before 15.9.0


def _hold_name():
	"""The queue is shared by the user's installations; each has a hold of its own."""
	return "agents-hold-%s.json" % _state_digest(home.STATE)


@functools.lru_cache(maxsize=8)
def _state_digest(state):
	"""The short name of the installation whose state folder is STATE, resolved once: it does not move while a process runs."""
	return hashlib.sha1(os.path.realpath(state).encode()).hexdigest()[:12]


def _released_name():
	return _hold_name().replace("hold", "released", 1)


def holds_seen():
	"""{name: stamp} of the hold files there are now: what a release covers."""
	found = {}
	for name in (_hold_name(), OLD_HOLD):
		try:
			st = os.stat(store.path(name))
		except FileNotFoundError:
			continue
		found[name] = [st.st_mtime_ns, st.st_ino]
	return found


def held_all():
	"""The hold of all agent rows of this installation, {} without one. A file of its own: it is written also while the queue file is locked.
	A hold file is never removed: a release notes which writing of it it covers, so a newer one holds, as does the old shared one for every
	installation which has not released it."""
	done = PC.state_files().read_json(store.path(_released_name()), {}, dict)
	name = next((n for n, stamp in holds_seen().items() if done.get(n) != stamp), None)
	return (PC.state_files().read_json(store.path(name), {}, dict) or {"why": "held"}) if name else {}


RESUME_SECONDS = 1800	# a master of the same name back within this time keeps the jobs free which were free before
LOST_CODES = (129, 137, 143)	# 128 + SIGHUP, SIGKILL, SIGTERM
_ENDED_STATUS = re.compile(r": STATUS: (?:DONE|FAILED|HANDOFF|PARTIAL|BLOCKED|CANCELLED|STOPPED)\b")


def _master_name():
	"""The record of this installation's last named master."""
	return _hold_name().replace("hold", "master", 1)


def _open_rows(state):
	"""The agent rows of this installation which are not over."""
	return [j for j in state["jobs"] if j["kind"] == "agent" and "start" in j and j["state_dir"] == home.STATE and j["state"] not in store.FINAL]


def seen_master(lock=None, now=None):
	"""Note that the named master of LOCK (default: the live one) is there. -> {"name", "fence", "at"} of the one before it, or None.
	An elected session without a name is no master here, and without open agent rows there is nothing to remember: both leave the record."""
	lock = lock or live_lock()
	if not (lock and lock.get("name")) or not _open_rows(store.load()):
		return None
	rec = store.read(_master_name())
	before = rec.get("prev") if rec.get("fence") == lock["fence_token"] else {k: rec.get(k) for k in ("name", "fence", "at")} if rec else None
	store.write(_master_name(), {"name": lock["name"], "fence": lock["fence_token"], "at": now or time.time(), "prev": before})
	return before


def resume(now=None):
	"""At a claim: when the same name is back within RESUME_SECONDS, the agent rows which were free for it before stay free (rows held on
	their own, the hold of all rows stays). -> the numbers of the waiting rows which need a release for this master."""
	lock, now = live_lock(), now or time.time()
	if not lock:
		return []
	before = seen_master(lock, now)
	same = bool(before and before["name"] == lock["name"] and now - (before["at"] or 0) <= RESUME_SECONDS)

	def keep(state):
		for j in _open_rows(state):
			if same and j["start"]["fence"] == before["fence"] and not j["start"]["held"]:
				j["start"]["fence"] = lock["fence_token"]
		return [j["id"] for j in _open_rows(state) if j["state"] == "waiting" and not j["start"]["held"] and j["start"]["fence"] != lock["fence_token"]]

	if not _open_rows(store.load()):
		return []
	return store.update(keep)


def lost_to_signal(row, code, why, gone, entry):
	"""True when the run of ROW was ended by a signal or vanished without a result, not by its agent, and was not put back before."""
	if row["start"].get("again") or _ENDED_STATUS.search(why or ""):
		return False
	rc = (entry or {}).get("worker_rc")
	if entry:
		silent = not entry.get("worker_exit")
	else:	# never registered; a run which was seen and whose record is another's now is not restarted
		silent = not (row["start"].get("begun") or {}).get("seen")
	return code in LOST_CODES or rc in LOST_CODES or bool(gone and code is None and silent)


def hold_all(why, only_waiting=False):
	"""Hold all agent rows. ONLY_WAITING: not when none waits. True when they are held now."""
	if only_waiting:
		try:
			if not any("start" in j and j["kind"] == "agent" and j["state_dir"] == home.STATE and j["state"] not in store.FINAL and not j["start"]["begun"]
			           for j in store.load()["jobs"]):
				return False
		except (OSError, KeyError, TypeError):
			pass	# not readable now: held to be sure
	store.write(_hold_name(), {"why": why, "at": time.time()})
	return True


def release_all(seen=None):
	"""Release this installation's holds as SEEN (holds_seen) found them, without SEEN as they are now."""
	seen = holds_seen() if seen is None else seen
	if seen:
		done = PC.state_files().read_json(store.path(_released_name()), {}, dict)
		store.write(_released_name(), {**done, **seen})


# ---- the verdict on one row ----

def by_hand(row, facts):
	"""The run of ROW's job that somebody else began after the row was handed in, or None."""
	start, entry = row["start"], facts.entry(row["start"]["job"])
	if not entry or entry.get("run_id") in (None, start["run_seen"]) or not (entry.get("worker_pid") or entry.get("launcher_pid")):
		return None
	if start["follow_up"] and not (entry.get("agent_run") or {}).get("follow_up"):
		return None	# the first part it follows
	return None if any(owns(j, entry) for j in facts.state["jobs"]) else entry


def owns(row, entry):
	"""True when the queue job ROW started the run of the registry ENTRY."""
	begun = row["start"]["begun"] if "start" in row and row["kind"] == "agent" else None
	if not (begun and row["start"]["job"] == entry.get("agent")):
		return False
	run = begun.get("run_id")	# the kit's launcher: the run has the id that the start named
	if run and entry.get("run_id") == run:
		return True	# also when the clock moved between the start and the registration
	if begun.get("offer") and entry.get("run_id") == begun["offer"]:
		return True	# a launcher of the settings took the offered run id over
	if not begun["at"] - 2 <= listening.added(entry) <= (row["ended_ts"] or float("inf")):
		return False
	if entry.get("launcher_pid"):	# a launcher keeps the process id of the start
		return entry["launcher_pid"] == begun["pid"]
	# the launcher has left the record: a follow-up of its own run, else no other run of the kit's launcher
	if not run:	# a launcher of the settings: only the process of the start shows that the run is its own
		# such a launcher clears its process id when its worker has ended, the start of its process stays
		return entry.get("worker_pid") == begun["pid"] or bool(begun["start"]) and entry.get("launcher_lstart") == begun["start"]
	from smk.agents import agent_run
	return bool(entry.get("followup_from")) and for_master(agent_run, submod)._history_contains(run)


def second_copy(row):
	"""Why `queue retry` of the agent ROW would start a second copy of an agent that runs or ran, or None."""
	job, begun = row["start"]["job"], row["start"]["begun"]
	if row["state"] == "done":
		return "agent %s ran and finished" % job
	entry = Facts({"jobs": []}).entry(job)
	if not entry or not (entry.get("worker_pid") or entry.get("launcher_pid")):
		return None
	if running(entry):
		return "agent %s runs" % job
	if str(row["why"]).startswith("start not confirmed") and begun and listening.added(entry) >= begun["at"] - 2:
		return "agent %s ran after this start: read its status file" % job
	return None


def newest_run(job):
	"""The run id of the newest registry entry of JOB; None without one and for a registration that was never started,
	whose start keeps its id."""
	entry = next((e for e in agent_asks.rows() if e.get("agent") == job), None)
	return None if registry.unstarted_run(entry) else (entry or {}).get("run_id")


def stopped(row, state, lock):
	"""What can change between the check of ROW and its start, read again under the queue lock. Why it must not start, or None."""
	start, hold = row["start"], held_all()
	if why := recheck(row, state):
		return why
	if not store.agent_settings()["enabled"]:
		return SWITCHED_OFF
	if row["kind"] == "agent" and sha_of(start["brief"]) != start["sha"]:
		return "the brief %s changed" % start["brief"]
	if start["held"]:
		return "held: " + start["held"]["why"]
	if hold:
		return "held: %s (`queue release all`)" % hold.get("why")
	if state.get("paused"):
		return "the queue is paused"
	if not lock:
		return "waits for a live master"
	return None if lock["fence_token"] == start["fence"] else "held: new master (`queue release %d` or `queue release all`)" % row["id"]


def blocked(row, facts, cfg, look):
	"""Why ROW cannot start now: (act, text), or None when it may. Act: "wait"; "tell" (wake the master once); "drop" (remove it).
	LOOK: {"lock", "hold", "room", "provider": (name, kind) -> why or None, "listens": the master hears of the end of a run}."""
	start = row["start"]
	if start["held"]:
		return "wait", "held: " + start["held"]["why"]
	if row["state_dir"] != home.STATE:
		return "wait", "belongs to another installation than the one that runs the service"
	agent = row["kind"] == "agent"
	if agent and look["hold"]:
		return "wait", "held: %s (`queue release all`)" % look["hold"].get("why")
	if agent and facts.state.get("paused"):
		return "wait", "the queue is paused"
	if start["later"] and facts.now < start["later"]["until"]:
		return "wait", start["later"]["why"]
	found = []
	for ref in sorted(start["when"], key=lambda r: r.startswith("patch ")):	# the expensive ones last
		if found and ref.startswith("patch "):
			break
		verdict, text = condition(ref, row, facts)
		if verdict == "ask" and ref in start.get("_pins", {}):
			return "tell", text
		if verdict == "ok":
			if ref.startswith("patch "):
				start["passed"][ref] = True
		else:
			found.append((verdict, text))
	for act, verdicts in (("drop", ("drop",)), ("tell", ("never", "ask") + (() if look["listens"] else ("failed",)))):
		hit = next((text for verdict, text in found if verdict in verdicts), None)
		if hit:
			return act, hit
	if found:
		return "wait", "; ".join(text for _, text in found)
	if not look["lock"]:
		return "wait", "waits for a live master"
	if not agent:
		return None
	if look["lock"]["fence_token"] != start["fence"]:
		return "wait", "held: new master (`queue release %d` or `queue release all`)" % row["id"]
	if sha_of(start["brief"]) != start["sha"]:
		return "tell", "held: the brief %s changed" % start["brief"]
	gone = missing_files(start)
	if gone:
		return "wait", "waits for the file " + ", ".join(gone[:3])
	entry = facts.entry(start["job"])
	if entry and (entry.get("worker_pid") or entry.get("launcher_pid")) and running(entry):
		return "wait", "agent %s still runs" % start["job"]
	if by_hand(row, facts):
		return "tell", "held: agent %s was started by hand meanwhile" % start["job"]
	whys = [review_block(start, name) or look["provider"](name, start["options"].get("kind")) for name in start["providers"]]
	if all(whys):
		return "wait", "; ".join(whys)
	if look["room"]:
		return "wait", look["room"]
	full = disk_guard.agent_start(home.PROJECT_RECORD, start["root"])
	if full:
		return "wait", full
	changed = base_change(row)
	return ("tell", "held: " + changed) if changed else None


def look_now(state, cfg, facts, row=None):
	"""The LOOK of blocked() from the present readings, with "blind": True when one cannot be read."""
	lock, seen = live_lock(), {}
	why, blind = room(readings(state, row and row["id"]), cfg, facts.now)

	def provider(name, kind):
		if (name, kind) not in seen:
			seen[name, kind] = provider_block(name, lock or {}, kind, cfg)
		return seen[name, kind]

	return {"lock": lock, "hold": held_all(), "room": why, "blind": blind, "provider": provider, "listens": listens(lock)}


def listens(lock):
	"""True when the listener of the master LOCK runs: it reports the end of every run."""
	data = listener._read() if lock else None
	return bool(data) and data.get("session") == lock.get("pid") and listener._runs(data)


def decide(state, facts, cfg, look):
	"""{"start": id or None, "remind": [ids], "drop": {id: why}, "tell": {id: why}, "why": {id: text}, "passed": {id: {...}}}: at most one
	agent per look."""
	out = {"start": None, "remind": [], "drop": {}, "tell": {}, "why": {}, "passed": {}}
	for row in sorted((j for j in state["jobs"] if j["state"] == "waiting" and "start" in j), key=plan.order):
		number = row["id"]
		try:
			found = blocked(row, facts, cfg, look)
		except Exception as ex:	# a check that fails is a reason not to start
			found = "wait", "cannot be checked: %s: %s" % (type(ex).__name__, ex)
		if row["start"]["passed"]:
			out["passed"][number] = json.loads(json.dumps(row["start"]["passed"]))
		if found:
			out["why"][number] = found[1]
			if found[0] != "wait":
				out[found[0]][number] = found[1]
		elif row["kind"] == "next":
			out["remind"].append(number)
		elif out["start"] is None:
			out["start"] = number
		else:
			out["why"][number] = "starts after job %d" % out["start"]
	return out


def followers(state, job):
	"""The numbers of the waiting rows that wait for the agent JOB."""
	refs = {"agent " + job} | {"job %d" % r["id"] for r in state["jobs"] if r["kind"] == "agent" and "start" in r and r["start"]["job"] == job}
	return [r["id"] for r in sorted(state["jobs"], key=plan.order) if r["state"] == "waiting" and "start" in r and refs & set(r["start"]["when"])]


def stopped_by(entry):
	"""The listener's line of the agent jobs that wait for the ended run ENTRY, when it did not end well."""
	try:
		state = store.load()
		numbers = followers(state, entry["agent"])
		if not numbers:
			return ""
		state, line = result_of(dict(entry, worker_exit=True, worker_rc=entry.get("worker_rc") or 0), Facts(state))
		if state == "reported":
			return "\n  waiting for a standalone STATUS: DONE in the queue: " + ", ".join(map(str, numbers))
		if state == "failed":
			return ("\n  wait in the queue until its posts are read: " if line.endswith(POSTED) else "\n  stopped in the queue: ") + ", ".join(map(str, numbers))
	except Exception:
		pass
	return ""


# ---- the view ----

def section(state):
	"""The part "agents" of the queue's view: the waiting agent rows and reminders with the texts of the service's last look."""
	saved, hold = store.read("agents.json").get("why") or {}, held_all()
	rows = []
	for row in sorted((j for j in state["jobs"] if j["state"] == "waiting" and "start" in j), key=plan.order):
		start = row["start"]
		why = "held: " + start["held"]["why"] if start["held"] else saved.get(str(row["id"])) or "not looked at yet"
		if hold and row["kind"] == "agent" and not start["held"]:
			why = "held: %s (`queue release all`)" % hold.get("why")
		rows.append({"id": row["id"], "kind": row["kind"], "title": row["title"], "project": row["project"], "task": row["task"], "job": start["job"],
		             "providers": start["providers"], "when": start["when"], "why": why, "priority": row["priority"],
		             "held": bool(start["held"]), "by_hand": (start["held"] or {}).get("by") == "hand", "base_pinned": bool(start["base"])})
	return {"enabled": store.agent_settings()["enabled"], "hold": hold.get("why"), "rows": rows}
