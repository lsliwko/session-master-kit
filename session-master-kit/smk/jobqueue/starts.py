"""When an agent job of the queue may start: its conditions, the approval of the master, its brief, the room on this computer and the
provider. Nothing is started or written here. The service asks at every look and the wrapper (agent_job.py) asks again before the start.

An agent row is a job of kind "agent" with the dict `start` (a job without it is an ordinary one, whatever its kind): job, brief, sha, providers, options, follow_up, fence, base, base_id,
expect, when (the conditions), passed (what stays accepted), held (its own hold), begun (the start that was made), later (the wrapper
said no: not again before that time), told (what the master was woken for). A reminder is a row of kind "next": it has no room, provider or approval, only conditions and a text."""
import hashlib
import json
import os
import re
import shutil
import time

from smk.agents import chain
from smk.agents import listening
from smk.agents import workdirs
from smk.base import platform_compat as PC
from smk.copies import patches
from smk.base.errors import KitError
from smk.base.flat import submod
from smk.jobqueue import plan
from smk.jobqueue import store
from smk.session import agent_asks
from smk.session import disk_guard
from smk.session import home
from smk.session import identity
from smk.session import inbox
from smk.session import listener
from smk.session import master_lock
from smk.session import processes

PLACE = store.PLACE
KINDS = ("agent", "next")
SWITCHED_OFF = "agent jobs in the queue are switched off in the settings"
BLIND_SECONDS = 600	# a reading that is missing so long wakes the master once
# posts of these senders are written by the kit: the word stop in them is no order
KIT_SENDERS = ("agent-report", "dashboard", "maintenance", "master-hooks", "question-answer", "queue", "script-button", "services",
               "smk-server", "speed-watch", "task-loop")
STOP = chain._STOP
_ANSWER = re.compile(r"\(?([a-z])\)?(?:[ \t.:]+(.*))?", re.S | re.I)
_NAMED = re.compile(r"[`\"']((?:/)[^`\"'\n]+)[`\"']|(?<![\w.~:/$}>*-])(/[\w.@+-]+(?:/[\w.@+-]+)+)(/?[*?<{\[$]?)")
_WELL = {}	# (job, run id) -> the line of a run that ended well


# ---- conditions ----

def parse_when(text):
	"""The conditions of --when, comma separated: the words of `t-block --on` (T5, Q8, agent JOB, date, version) and job N, Q8=a,
	file PATH, patch FILE in DIR. All of them must hold."""
	submod("ledger")	# the modules below need it loaded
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
		self._posts = self._values = None

	def values(self):
		if self._values is None:
			submod("ledger")
			from smk.ledger import places, revisions
			self._values = revisions.load(places.ledger_path()).values
		return self._values

	def posts(self):
		if self._posts is None:
			self._posts = inbox.read_inbox(wait=2)[0]
		return self._posts

	def entry(self, job):
		return next((e for e in agent_asks.rows() if e.get("agent") == job), None)

	def version(self):
		return submod("ledger").host.up("kit_version")()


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
	if word == "job":
		return _job(int(arg), row, facts)
	if word == "agent":
		return _agent(arg, row, facts)
	if word == "date":
		from smk.base import timefmt
		stamp = timefmt.parse_local(arg)
		return ("ok", "") if stamp is not None and facts.now >= stamp else ("wait", "waits for " + arg)
	if word == "version":
		submod("ledger")
		from smk.ledger import replay
		have, want = replay._release_version(facts.version() or ""), replay._release_version(arg)
		return ("ok", "") if have and want and have >= want else ("wait", "waits for version " + arg)
	if word == "file":
		return ("ok", "") if os.path.exists(arg) else ("wait", "waits for the file " + arg)
	name, _, folder = arg.rpartition(" in ")
	return ("ok", "") if patched(name, folder) else ("wait", "waits for %s in %s" % (os.path.basename(name), folder))


def _task(ref, facts):
	task = facts.values().get(ref)
	if not task:
		return "never", "%s is not in the ledger" % ref
	if task.get("stage") == "prerelease":	# finished, as `t-block --on` counts it
		return "ok", ""
	if task.get("stage") != "closed":
		return "wait", "waits for " + ref
	outcome = (facts.values().get(task.get("completion")) or {}).get("outcome")
	return ("ok", "") if outcome in (None, "done") else ("never", "%s was closed as %s" % (ref, outcome))


def _question(ref, row, facts):
	number, _, want = ref.partition("=")
	values = facts.values()
	question = values.get(number)
	if not question:
		return "never", "%s is not in the ledger" % number
	answer, prompt = None, ""
	for i in range(question.get("last", 0), 0, -1):
		turn = values.get("%s/%d" % (number, i)) or {}
		kind = turn.get("turn")
		if answer is not None:
			if turn.get("side") == "master":
				prompt = str(turn.get("text") or "")
				break
		elif kind == "answer":
			answer = str(turn.get("text") or "")
		elif kind != "reply" or turn.get("ask"):
			break	# asked again, or the author wrote more
	if answer is None:
		if question.get("turn") == "closed":
			return ("never", "%s was closed without an answer" % number) if want else ("ok", "")
		return "wait", "waits for your answer to " + number
	if not want or row["start"]["passed"].get(ref) == answer:
		return "ok", ""
	choice = clean_choice(answer, prompt)
	if choice is None:
		return "ask", "the answer to %s has a remark: %s" % (number, " ".join(answer.split())[:80])
	if choice == want:
		return "ok", ""
	other = "%s=%s" % (number, choice)
	if any(other in r["start"]["when"] for r in facts.state["jobs"] if r["kind"] in KINDS and r["id"] != row["id"] and "start" in r):
		return "drop", "%s was answered with (%s)" % (number, choice)
	return "never", "%s was answered with (%s), not (%s)" % (number, choice, want)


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
		return verdict, text and "job %d: %s" % (number, text)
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
	ok, line = verdict_of(entry, facts)
	return ("ok", "") if ok else ("failed", "waits for agent " + line)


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
	"""(ended well, line) of an ended run by the rule of the chains: exit 0, STATUS: DONE, `QUESTIONS: none`, no post to the master."""
	job, key = entry["agent"], (entry["agent"], entry.get("run_id"))
	if key in _WELL:
		return True, _WELL[key]
	rc = entry.get("worker_rc") if entry.get("worker_exit") or not entry.get("worker_pid") else 1
	ok, line = chain.job_result(job, rc or 0, float("inf"))
	if ok and any(p.get("from") == job and agent_asks.of_run(entry, p) for p in facts.posts() + _archived(job)):
		ok, line = False, line + " [the job posted to the master]"
	if ok and entry.get("run_id"):
		_WELL[key] = line
	return ok, line


def _archived(job):
	folder, sf, found = os.path.join(os.path.dirname(master_lock.INBOX), "archive"), PC.state_files(), []
	names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
	for name in names:
		if name.startswith("master-inbox-") and name.endswith(".jsonl"):
			found += [p for _, p, _ in sf.read_jsonl(os.path.join(folder, name), sf.is_object, errors="replace") if p and p.get("from") == job]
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
			path = path if os.path.exists(path) else path.split(" ")[0]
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
	copies = submod("copies")
	return {rel: copies._sha_file(path) for rel, path in copies._walk(folder)}


def base_file(number):
	return store.path("logs", "%d.base" % number)


def base_change(row):
	"""How the base folder of ROW differs from the approved one, or None."""
	start = row["start"]
	if not start["base"]:
		return None
	files = tree_files(start["base"]) if os.path.isdir(start["base"]) else {}
	if submod("copies")._base_id({k: [v] for k, v in files.items()}) == start["base_id"]:
		return None
	old = PC.state_files().read_json(base_file(row["id"]), {}, dict)
	return "base changed: %d files" % len({k for k in set(old) | set(files) if old.get(k) != files.get(k)})


# ---- room ----

def readings(state, row_id=None):
	"""The present numbers for room(). ROW_ID: the row that starts now, which does not count itself."""
	mr = submod("machine_runs")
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
	quota = submod("provider_quota")
	before, quota.CACHE_ONLY[0] = quota.CACHE_ONLY[0], True
	try:
		seen = quota.probe_provider_quota(name, state_dir=home.STATE, config=home.CONFIG)
	except Exception:
		seen = None	# no saved number does not block: the launcher asks the provider itself
	finally:
		quota.CACHE_ONLY[0] = before
	ok, why = quota.provider_usable(name, home.STATE, home.CONFIG, master_provider=lock.get("provider"), quota=seen, kind=kind)
	if not ok:
		return why
	left = seen.get("remaining_pct") if isinstance(seen, dict) else None
	if left is not None and left <= cfg["min_quota_pct"]:
		return "%s %g percent left, %g kept" % (name, left, cfg["min_quota_pct"])
	return None


# ---- the approval ----

def live_lock():
	"""The lock of a master that lives, or None. It only reads: master_lock.live_lock() would elect one."""
	lock = master_lock.read_lock()
	return lock if lock and processes.owner_state(lock) == "alive" and lock.get("fence_token") is not None else None


def held_all():
	"""The hold of all agent rows, {} without one. A file of its own: it is written also while the queue file is locked."""
	path = store.path("agents-hold.json")
	if not os.path.exists(path):
		return {}
	return PC.state_files().read_json(path, {}, dict) or {"why": "held"}


def hold_all(why, only_waiting=False):
	"""Hold all agent rows. ONLY_WAITING: not when none waits. True when they are held now."""
	if only_waiting:
		try:
			if not any("start" in j and j["kind"] == "agent" and j["state"] not in store.FINAL and not j["start"]["begun"] for j in store.load()["jobs"]):
				return False
		except (OSError, KeyError, TypeError):
			pass	# not readable now: held to be sure
	store.write("agents-hold.json", {"why": why, "at": time.time()})
	return True


def release_all():
	try:
		os.remove(store.path("agents-hold.json"))
	except FileNotFoundError:
		pass


def stop_post(state, facts):
	"""The first post with the word stop since the rows were approved that is neither of an agent job nor of the kit, or None."""
	jobs = {e.get("agent") for e in agent_asks.rows()}
	since = state.get("agents_since", 0)
	return next((p for p in facts.posts() if p.get("inbox_id", 0) > since and not p.get("run_id") and p.get("from") not in jobs
	             and p.get("from") not in KIT_SENDERS and STOP.search(str(p.get("text") or ""))), None)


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
	if not begun["at"] - 2 <= listening.added(entry) <= (row["ended_ts"] or float("inf")):
		return False
	if entry.get("launcher_pid"):	# a launcher keeps the process id of the start
		return entry["launcher_pid"] == begun["pid"]
	# the launcher has left the record: a follow-up of its own run, else no other run of the kit's launcher
	if not run:	# a launcher of the settings: only the process of the start shows that the run is its own
		# such a launcher clears its process id when its worker has ended, the start of its process stays
		return entry.get("worker_pid") == begun["pid"] or bool(begun["start"]) and entry.get("launcher_lstart") == begun["start"]
	return bool(entry.get("followup_from")) and submod("agent_run")._history_contains(run)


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
	"""The run id of the newest registry entry of JOB, or None."""
	return next((e.get("run_id") for e in agent_asks.rows() if e.get("agent") == job), None)


def stopped(row, state, lock):
	"""What can change between the check of ROW and its start, read again under the queue lock. Why it must not start, or None."""
	start, hold = row["start"], held_all()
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
	whys = [look["provider"](name, start["options"].get("kind")) for name in start["providers"]]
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
		if numbers and not verdict_of(dict(entry, worker_exit=True, worker_rc=entry.get("worker_rc") or 0), Facts(state))[0]:
			return "\n  stopped in the queue: " + ", ".join(map(str, numbers))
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
