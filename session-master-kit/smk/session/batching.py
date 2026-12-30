"""Collected wake-ups of the master: posts and ended agents wait for one common window, `task_loop.wake_batch_seconds`
(default 300, 0 = off). A launcher can also chain jobs and group them.

The window counts from the first waiting item and later items never make it longer. Author posts, STOP, live service failures,
allowance or disk alarms and failed agents do not wait and take what is waiting with them. Nothing here moves the inbox read
cursor, and every error leads to delivery at once."""
import math
import os
import re
import sys
import time
from functools import lru_cache

from smk.session import agent_asks
from smk.base import platform_compat as PC
from smk.session import home
from smk.session import identity
from smk.session import master_lock
from smk.session import processes

SETTING = "wake_batch_seconds"
DEFAULT_SECONDS = 300
GRACE_SECONDS = 10	# held agents let a running inbox-wait deliver first
GROUP_SECONDS = 2 * 60 * 60
GROUP_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
URGENT_SENDERS = ("dashboard", "services", "smk-server", "script-button")	# author messages, service failures, the end of a button's script
STOP = re.compile(r"\bSTOP\b|^\s*[Ss]top\b")
_ALARM = re.compile(r"(?i)\ballowance\b|\b(low|full) disk\b|\bdisk\b[^.\n]{0,40}\b(full|low|below|space|free)\b|\bfree space\b")
_STATE_LINES = (	# task-loop posts that only repeat the state of one task
	(re.compile(r"^T(\d+)\b.*: no owner, update or t-block\.$"), "no owner"),
	(re.compile(r"^T(\d+): agents done \((.*)\): close or next step\.$"), "agents done"),
	(re.compile(r"^(?P<job>\S+) finished, T(?P<task>\d+) open: review, t-done or follow up\.$"), "finished"),
)
KEPT_HOURS = 24 * 35


def window(config=None):
	"""The window in seconds; 0 = off. An unusable value gives the default."""
	loop = (home.CONFIG if config is None else config).get("task_loop")
	value = loop.get(SETTING) if isinstance(loop, dict) else None
	if isinstance(value, bool) or not isinstance(value, (int, float)) or not (math.isfinite(value) and value >= 0):
		return DEFAULT_SECONDS
	return value


def urgent(post):
	"""True for a post that never waits."""
	text = str(post.get("text") or "")
	if post.get("from") in URGENT_SENDERS or post.get("answer_id") or STOP.search(text) or _ALARM.search(text):
		return True
	return agent_asks.asks(post)	# reads the registry only for QUESTION: and BLOCKED: posts


@lru_cache(maxsize=8192)
def _fields(text):
	"""The time fields of a stored time; the task loop asks for those of the whole registry at every round."""
	return time.strptime(text, "%Y-%m-%d %H:%M:%S")


def age(post, now=None):
	"""Seconds since POST was written (wall clock); 0 for an unreadable or future time."""
	try:
		stamp = str(post.get("ts"))
		if stamp[10:11] == "T" or stamp[19:20] in ("+", "-", "Z"):
			from smk.base import timefmt
			then = timefmt.parse_local(stamp)
			if then is None:
				return 0
		else:
			then = time.mktime(_fields(stamp[:19]))
	except (ValueError, OverflowError):
		return 0
	return max(0, (time.time() if now is None else now) - then)


def state_task(text):
	"""(task number, kind, job or None) of a task-loop state line, else None."""
	for pattern, kind in _STATE_LINES:
		m = pattern.match(str(text))
		if m:
			job = m.group("job") if kind == "finished" else m.group(2) if kind == "agents done" else None
			return int(m.group("task") if kind == "finished" else m.group(1)), kind, job
	return None


def merge_state_posts(unread):
	"""{post id: line} of the task-loop posts of UNREAD ((id, post) pairs) that share a task with another one: the first id
	carries one line for all of them, the others an empty one."""
	groups = {}
	for i, e in unread:
		found = state_task(e.get("text")) if e.get("from") == "task-loop" else None
		if found:
			groups.setdefault((e.get("project_id", "home"), found[0]), []).append((i, e, found))
	out = {}
	for (project, task), rows in groups.items():
		if len(rows) < 2:
			continue
		facts = []
		for _i, _e, (_t, kind, job) in rows:
			fact = "%s (%s)" % (kind, job) if kind == "agents done" else "%s %s" % (job, kind) if job else kind
			if fact not in facts:
				facts.append(fact)
		tag = "[%s] " % project if home.PROJECTS else ""
		out.update((i, "") for i, _e, _f in rows)
		out[rows[0][0]] = "%s#%s %s task-loop: T%d: %s: close, next step or t-block." % (
			tag, ",#".join(str(i) for i, _e, _f in rows), rows[-1][1].get("ts", ""), task, "; ".join(facts))
	return out


def recent_tasks(agents, config=None, now=None):
	"""Numbers of the tasks whose agent was started or ended within the window: no state post for them yet."""
	seconds, now, out = window(config), time.time() if now is None else now, set()
	held = set()
	for group in _load("wake-groups.json").values():
		try:
			if now - group["held"] < GROUP_SECONDS:
				held.update(job for job, m in group["members"].items() if m.get("done") and not m.get("out"))
		except (KeyError, TypeError, AttributeError):
			pass
	for e in agents:
		if e.get("agent") in held or seconds and any(e.get(key) and 0 < age({"ts": e[key]}, now) < seconds for key in ("added", "ended")):
			out.update(t for t in e.get("tasks") or () if isinstance(t, int))
	return out


# ---- what was delivered, the running waiter, counts ----

def _path(name):
	return os.path.join(home.STATE, name)


def _load(name):
	status, data, _why = PC.state_files().load_json(_path(name), dict)
	return data if status == "ok" else {}


def _update(name, change):
	"""Apply CHANGE to the dict of the state file NAME under its lock; return what CHANGE returns."""
	sf = PC.state_files()
	os.makedirs(home.STATE, exist_ok=True)
	with sf.locked(_path(name), sf.HOOK_WAIT):
		data = _load(name)
		result = change(data)
		sf.write_json(_path(name), data)
	return result


def delivered(fence):
	"""-> (number of the last delivery, {post id: number of the delivery}) for the master of FENCE. A delivery to another
	master does not count."""
	data = _load("wake-delivered.json")
	posts = data.get("posts") if data.get("fence") == fence else None
	seq = data.get("seq")
	return seq if isinstance(seq, int) else 0, posts if isinstance(posts, dict) else {}


def mark_delivered(fence, ids):
	"""Record that the posts IDS reached the master of FENCE (call it after the delivery). Never raises."""
	def change(data):
		if data.get("fence") != fence or not isinstance(data.get("posts"), dict):
			data.update(fence=fence, posts={})
		seq = data["seq"] = (data.get("seq") if isinstance(data.get("seq"), int) else 0) + 1
		for i in ids:
			data["posts"].setdefault(str(i), seq)
		data["posts"] = {k: data["posts"][k] for k in sorted(data["posts"], key=int)[-500:]}
	try:
		_update("wake-delivered.json", change)
	except Exception as ex:
		print("wake record not written: %s" % ex, file=sys.stderr)


def _new_window(data, fence, first):
	failed = data.get("failed")
	data.clear()
	if failed:
		data["failed"] = failed
	data.update(open=True, fence=fence, first=first, batch=os.urandom(8).hex(), jobs=[])


def posts_window(fence, since):
	"""inbox-wait of the master of FENCE: a post waits since SINCE (wall clock). Join the common window or open it; -> (its end,
	released). Released: a failed agent or a delivery ended the window after the post was written."""
	seconds = window()

	def change(data):
		first, closed = data.get("first"), data.get("closed")
		mine = data.get("fence") == fence and isinstance(first, float) and first <= time.time() + 1
		if mine and first <= since < first + seconds and (data.get("open") or since <= (closed or 0)):
			pass
		elif mine and data.get("open") and since < first < since + seconds:
			data["first"] = since	# the post came first
		else:
			_new_window(data, fence, since)
		data["posts"] = True
		return data["first"] + seconds, not data.get("open")
	return _update("wake-batch.json", change)


def close_window(fence=None, failure=False):
	"""End the window: held agents go on at once. FAILURE also releases the finished members of groups. Never raises."""
	def change(data):
		if data.get("open") and (fence is None or data.get("fence") == fence):
			data.update(open=False, closed=time.time())
		if failure:
			data["failed"] = time.time()
	try:
		_update("wake-batch.json", change)
	except Exception:
		pass


def beat(session, every):
	"""Note that an inbox-wait for SESSION runs. Never raises."""
	try:
		_update("inbox-wait.json", lambda d: d.update(pid=os.getpid(), session=session, ts=time.time(), every=every))
	except Exception:
		pass


def beat_end():
	"""Remove the note of this waiter. Never raises."""
	try:
		if _load("inbox-wait.json").get("pid") == os.getpid():
			os.remove(_path("inbox-wait.json"))
	except Exception:
		pass


def waiter_live(session):
	"""True only when an inbox-wait of SESSION certainly runs, so held posts will reach it."""
	try:
		rec = _load("inbox-wait.json")
		return (rec.get("session") == session and abs(time.time() - rec["ts"]) <= 3 * rec["every"] + 30
		        and PC.pid_alive(rec["pid"]) is True and not PC.pid_zombie(rec["pid"]))
	except Exception:
		return False


def stop_due(unread, owner, config=None):
	"""May the Stop hook hand UNREAD ((id, post) pairs) to OWNER now? Posts wait only while an inbox-wait runs to deliver them."""
	try:
		seconds = window(config)
		if not seconds or not waiter_live(owner.get("pid")):
			return True
		seen = delivered(owner.get("fence_token"))[1]
		fresh = [e for i, e in unread if str(i) not in seen]
		if not fresh or any(urgent(e) for e in fresh) or max(age(e) for e in fresh) >= seconds:
			return True
		data, now = _load("wake-batch.json"), time.time()
		if data.get("fence") != owner.get("fence_token") or not isinstance(data.get("first"), float):
			return False
		edge = data["first"] + seconds if data.get("open") else data.get("closed", 0)
		return edge <= now and any(now - age(e) <= edge for e in fresh)	# the common window is over
	except Exception:
		return True


def count(source, nothing=False):
	"""Add one wake-up of SOURCE to the hourly counts in wake-hours.json; NOTHING: it brought nothing to do. Never raises."""
	def change(data):
		row = data.setdefault(time.strftime("%Y-%m-%d %H"), {"wakes": 0, "nothing": 0})
		row["wakes"] += 1
		row["nothing"] += bool(nothing)
		row[source] = row.get(source, 0) + 1
		for hour in sorted(data)[:-KEPT_HOURS]:
			del data[hour]
	try:
		_update("wake-hours.json", change)
	except Exception:
		pass


# ---- ended agents ----

def _urgent_since(last, wait=2):
	"""(an urgent post newer than number LAST waits, newest number); WAIT = seconds for a busy lock, None = as a command."""
	from smk.session import inbox
	posts, cursor = inbox.read_inbox(wait=wait)
	newest = posts[-1]["inbox_id"] if posts else 0
	return any(p["inbox_id"] > last and urgent(p) and not p.get("handled") for p in posts[cursor:]), newest


def _master_fence():
	"""The fence of the live master lock when this process is its session's, else None."""
	lock = master_lock.live_lock()
	return lock.get("fence_token") if lock and lock.get("pid") == processes.session_pid() else None


def newest():
	"""Number of the newest inbox post. An agent start reads it: a busy lock is waited out like by any command."""
	return _urgent_since(sys.maxsize, None)[1]


def hold_end(job, rc, group=None, lines=(), failed=None):
	"""Called by an agent launcher after its records are written, as the last step before it exits: wait for the end of the
	common window, so that the master wakes once. A failed run is not held and releases what waits. A member of GROUP first
	waits for the others; LINES are its report lines there, FAILED overrides the exit code. Only the launcher of the live master
	session waits; a signal ends it at once. A detached launcher never waits: the listener collects. Never raises."""
	try:
		from smk.session import detach
		if detach.detached():
			return
		seconds, fence = window(), _master_fence()
		failed = bool(rc) if failed is None else failed
		if fence is None:
			return
		if group and seconds and not _group_wait(group, job, list(lines), failed, fence):
			return
		if failed or not seconds:
			count("agent-end")
			if seconds:
				close_window(failure=True)
			return

		def join(data):
			now, first = time.time(), data.get("first")
			if not (data.get("open") and data.get("fence") == fence and isinstance(first, float) and 0 <= now - first < seconds):
				_new_window(data, fence, now)
			opener = not data["jobs"] and not data.get("posts")
			data["jobs"].append(job)
			return data["batch"], max(0, min(seconds, data["first"] + seconds - now)), opener
		batch, rest, opener = _update("wake-batch.json", join)
		if opener:
			count("agent-end")
		sys.stdout.flush()
		last = newest()
		deadline = time.monotonic() + rest
		data = _load("wake-batch.json")
		while True:
			left = deadline - time.monotonic()
			if left <= 0:	# posts wait in this window: the inbox-wait delivers them and closes it
				if not (data.get("posts") and left > -GRACE_SECONDS and waiter_live(processes.session_pid())):
					break
				left = 2
			time.sleep(min(2, left))
			data = _load("wake-batch.json")
			if data.get("batch") != batch or not data.get("open") or _urgent_since(last)[0]:
				break
			if (master_lock.read_lock() or {}).get("fence_token") != fence:
				break
			if isinstance(data.get("first"), float):	# an earlier post moves the start back, never forward
				deadline = min(deadline, time.monotonic() + data["first"] + seconds - time.time())
		data = _load("wake-batch.json")
		if opener and data.get("batch") == batch and len(data["jobs"]) > 1:
			print("also ended in this window: %s" % ", ".join(j for j in data["jobs"] if j != job))
	except KeyboardInterrupt:
		pass
	except Exception as ex:
		print("wake batch skipped: %s" % ex, file=sys.stderr)


# ---- groups ----

def check_group(group):
	if group is not None and not GROUP_NAME.fullmatch(group):
		raise ValueError("--group takes a name of letters, digits, '_', '.' and '-' (at most 64)")


def group_join(group, job):
	"""Register JOB, run by this launcher process, as a member of GROUP. Never raises."""
	try:
		from smk.session import detach
		if detach.detached():
			return
		fence = _master_fence()
		if fence is None or not window():
			return
		try:
			start = identity.process_identity(os.getpid(), "launcher", home.PROJECT)["lstart"]
		except OSError:
			start = None

		def change(data):
			for name in list(data):	# finished and abandoned groups
				old = data[name]
				if old.get("fence") != fence or all(m.get("out") or identity.identity_state(m.get("pid"), m.get("lstart")) == "dead"
				                                    for m in old["members"].values()):
					del data[name]
			row = data.setdefault(group, {"fence": fence, "members": {}})
			row["members"][job] = {"pid": os.getpid(), "lstart": start}
		_update("wake-groups.json", change)
	except Exception as ex:
		print("wake group skipped: %s" % ex, file=sys.stderr)


def _gone(member):
	"""A member that did not report its end and whose launcher process certainly is gone."""
	return not member.get("done") and identity.identity_state(member.get("pid"), member.get("lstart")) == "dead"


def _group_wait(group, job, lines, failed, fence):
	"""Mark JOB ended and hold it until the group is over. -> True: go on to the common window; False: exit now."""
	def change(data, end=False, late=False):
		row = data.get(group)
		member = row and row["members"].get(job)
		if not member or row.get("fence") != fence:
			return "none", []
		if end:
			member.update(done=True, lines=lines, failed=failed)
			row.setdefault("held", time.time())
		if member.get("out"):
			return "out", []	# reported by another member: go on to the common window with it
		over = all(m.get("done") or m.get("out") or _gone(m) for m in row["members"].values())
		if not (over or failed or late or time.time() - row.get("held", 0) >= GROUP_SECONDS):
			return "wait", []
		told = []
		for name, m in row["members"].items():
			if not m.get("out") and (m.get("done") or _gone(m)):
				m["out"] = True
				told += m.get("lines") or ["%s: launcher gone, no result" % name]
		row.pop("held", None)
		return "report", told

	last = newest()
	sys.stdout.flush()
	if failed:
		close_window(failure=True)	# before the records: the finished members end now
	state, told = _update("wake-groups.json", lambda d: change(d, end=True))
	start, wall = time.monotonic(), time.time()
	while state == "wait":
		time.sleep(2)
		if (master_lock.read_lock() or {}).get("fence_token") != fence or _urgent_since(last)[0]:
			return False
		if _load("wake-batch.json").get("failed", 0) > wall:
			return False	# a failed agent wakes the master now
		state, told = _update("wake-groups.json", lambda d: change(d, late=time.monotonic() - start >= GROUP_SECONDS))
	if state == "report" and (len(told) > 1 or failed):
		print("group %s:" % group)
		print("\n".join("  " + line for line in told))
		sys.stdout.flush()
	if failed:
		count("agent-end")
		return False
	return True
