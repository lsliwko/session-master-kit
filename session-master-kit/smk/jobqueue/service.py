"""The runner of the queue: one program per state root (`queue serve`), one thread and one open connection per machine."""
import base64
import hashlib
import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from smk.base import platform_compat as PC
from smk.base import timefmt
from smk.base.errors import KitError
from smk.jobqueue import agent_job
from smk.jobqueue import metrics
from smk.jobqueue import plan
from smk.jobqueue import starts
from smk.jobqueue import store
from smk.project import agent_env
from smk.session import home
from smk.session import services

HELD = "; the start is not confirmed, so it runs nowhere else until the machine answers (`queue cancel ID --give-up` gives it up)"
SKIP = (".git", "__pycache__", ".state", ".smk")	# never copied
_BOOT = "import sys;exec(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())))"
_HASHES = {}	# path -> (size, mtime_ns, sha)


def _payload():
	here = os.path.dirname(os.path.abspath(__file__))
	parts = []
	for name in (os.path.join(os.path.dirname(here), "project", "agent_env.py"), os.path.join(here, "sampler.py"), os.path.join(here, "agent.py")):
		with open(name, encoding="utf-8") as f:
			parts.append(f.read())
	return "\n".join(parts).encode("utf-8")


def _sha(path):
	with open(path, "rb") as f:
		return hashlib.file_digest(f, "sha256").hexdigest()


class Refused(OSError):
	"""The machine answered that it did not do what was asked."""


class Link:
	"""One connection to the agent on a machine."""

	def __init__(self, runner, cfg):
		self.runner, self.timeout, self.proc = runner, cfg["timeout"], None

	def open(self):
		if self.proc and self.proc.poll() is None:
			return
		self.close()
		r = self.runner
		if r.get("ssh"):
			argv = r["ssh"] + ["%s -u -c %s" % (r.get("python") or "python3", shlex.quote(_BOOT))]
		else:
			argv = [sys.executable, "-I", "-u", "-c", _BOOT]
		env = agent_env.clean(os.environ, agent_env.allowed(home.CONFIG))[0]
		self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
		                             **PC.detach_kwargs())
		payload = _payload()
		self.proc.stdin.write(b"%d\n" % len(payload) + payload)
		work = r.get("work") or ("~/.cache/smk-queue" if r.get("ssh") else store.path("work"))
		self.call("hello", work=work)

	def close(self):
		proc, self.proc = self.proc, None
		if proc:
			try:
				proc.kill()
				proc.wait(5)
				proc.stdout.close()
				proc.stdin.close()
			except (OSError, subprocess.TimeoutExpired):
				pass

	def _send(self, req, data=b""):
		self.proc.stdin.write(json.dumps(req).encode() + b"\n" + data)

	def call(self, op, seconds=None, **fields):
		"""Send one request and return the reply; OSError when the connection or the request fails (a hung one is cut)."""
		guard = threading.Timer(seconds or self.timeout, self.proc.kill)
		guard.start()
		try:
			self._send(dict(fields, op=op))
			self.proc.stdin.flush()
			line = self.proc.stdout.readline()
			if not line.endswith(b"\n"):
				raise OSError("the connection ended")
			answer = json.loads(line)
			if "error" in answer:
				raise Refused(answer["error"])
			if op == "read":
				answer["data"] = self.proc.stdout.read(answer["size"])
				if len(answer["data"]) != answer["size"]:
					raise OSError("the connection ended")
			return answer
		except ValueError as ex:
			raise OSError("bad reply (%s)" % ex)
		finally:
			guard.cancel()

	def upload(self, tree):
		"""Send what the machine does not have of the folder TREE; return (files, links) for "start"."""
		files, links, paths = [], [], {}
		root = os.path.realpath(tree)
		if not os.path.isdir(root):
			raise ValueError("the folder %s is gone" % tree)
		for folder, dirs, names in os.walk(root):
			for name in [d for d in dirs if d in SKIP or os.path.islink(os.path.join(folder, d))]:
				dirs.remove(name)
				if name not in SKIP:
					names.append(name)
			for name in names:
				full = os.path.join(folder, name)
				rel = os.path.relpath(full, root).replace(os.sep, "/")
				if os.path.islink(full):
					target = os.readlink(full)
					if not os.path.isabs(target) and (os.path.realpath(full) + os.sep).startswith(root + os.sep):
						links.append([rel, target])
					continue
				if not os.path.isfile(full):
					continue
				st = os.stat(full)
				known = _HASHES.get(full)
				if not known or known[:2] != (st.st_size, st.st_mtime_ns):
					known = _HASHES[full] = (st.st_size, st.st_mtime_ns, _sha(full))
				files.append([rel, known[2], st.st_mode & 0o777])
				paths[known[2]] = full
		for sha in self.call("have", 120, shas=sorted(paths))["missing"]:
			guard = threading.Timer(600, self.proc.kill)
			guard.start()
			try:
				with open(paths[sha], "rb") as f:
					data = f.read()
				self._send({"op": "blob", "sha": sha, "size": len(data)}, data)
			finally:
				guard.cancel()
		if self.call("have", 600, shas=sorted(paths))["missing"]:
			_HASHES.clear()
			raise OSError("the copy is incomplete (a file changed while it was copied)")
		return files, links

	def download(self, run, outs, target):
		"""Copy the files below the paths OUTS of the run's folder into the folder TARGET."""
		root = os.path.realpath(target)
		for rel, _, mode in self.call("outs", 120, run=run, paths=outs)["files"]:
			path = os.path.normpath(os.path.join(root, rel))
			if ".." in rel.split("/") or os.path.isabs(rel) or not os.path.realpath(path).startswith(root + os.sep):
				raise ValueError("an output path leads elsewhere: " + rel)
			os.makedirs(os.path.dirname(path), exist_ok=True)
			handle, part = tempfile.mkstemp(prefix=".smk-out-", suffix=".part", dir=os.path.dirname(path))	# a name no file has
			try:
				with os.fdopen(handle, "wb") as f:
					offset = 0
					while True:
						data = self.call("read", 300, run=run, path=rel, offset=offset)["data"]
						if not data:
							break
						f.write(data)
						offset += len(data)
				os.chmod(part, mode | 0o600)
				PC.replace_atomic(part, path)
			finally:
				if os.path.lexists(part):
					os.remove(part)


class Worker(threading.Thread):
	"""Everything that happens with one machine, in order: start the jobs the plan gave it, look, follow its jobs."""

	def __init__(self, runner, cfg):
		super().__init__(daemon=True)
		self.runner, self.cfg, self.machine = runner, cfg, runner["name"]
		self.link = Link(runner, cfg)
		self.wake, self.quit = threading.Event(), False
		self.look = {"ok": False, "error": "not looked at yet"}
		self.last_ok, self.swept = time.time(), 0.0
		self.starts = []
		self.waiting, self.feed, self.sampled = [], None, 0.0	# the metrics: jobs that could run here, the store, the last sample

	def run(self):
		while not self.quit:
			try:
				while self.starts and not self.quit:
					self.start_job(self.starts.pop(0))
				self.round()
			except Exception as ex:	# a fault of one round never ends the thread
				print("%s %s: %s: %s" % (timefmt.format_local(), self.machine, type(ex).__name__, ex), flush=True)
			self.rest()
			self.wake.clear()
		self.link.close()
		if self.feed:
			self.feed.store.close()

	def rest(self):
		"""Wait for the next round; meanwhile take a sample of the machine every `every` seconds over the same connection."""
		while True:
			settings = None if self.machine == starts.PLACE else metrics.limits(store.metrics_settings())
			if not settings or not settings["enabled"]:
				self.wake.wait()
				return
			due = self.sampled + settings["every"] - time.monotonic()
			if due > 0 and self.wake.wait(due):
				return
			try:
				self.sample(settings)
			except Exception as ex:	# the metrics never stop the queue
				print("%s %s metrics: %s: %s" % (timefmt.format_local(), self.machine, type(ex).__name__, ex), flush=True)
			if self.wake.is_set():
				return

	def sample(self, settings):
		self.sampled = time.monotonic()
		if not self.look.get("ok") and self.look.get("error") == "not looked at yet":
			return
		if self.feed is None:
			self.feed = metrics.Feed(metrics.Store(store.metrics_path()), self.machine, settings)
		self.feed.cfg = settings
		row, error = None, self.look.get("error")
		if self.look.get("ok"):
			try:
				self.link.open()
				row = self.link.call("sample", containers=self.runner.get("containers"))["sample"]
			except OSError as ex:
				self.link.close()
				error = str(ex)
		if row is None:
			found = self.feed.lost(error, time.time())
		else:
			running = [[j["run"], "job %d %s" % (j["id"], j["title"])] for j in store.load()["jobs"]
			           if j["machine"] == self.machine and j["state"] == "running" and "start" not in j]
			found = self.feed.take(row, {"running": running, "waiting": list(self.waiting)}, now=time.time())
		for line in found:
			print("%s %s: %s" % (timefmt.format_local(), self.machine, line), flush=True)
			if settings["tell"]:
				_post("%s: %s" % (self.machine, line))

	def round(self):
		try:
			self.link.open()
			look = self.link.call("probe")
			look.update(ok=True, last_seen=timefmt.format_local())
			if not self.runner.get("ssh"):
				look["quiet"] = _quiet_run()
			jobs = store.load()["jobs"]
			look["profile"] = self.profile(jobs)
			queued = {j["run"] for j in list(self.starts)}	# read after the queue: a job given to start is not followed yet
			for job in jobs:
				if job["machine"] == self.machine and job["state"] in store.ACTIVE and job["run"] not in queued:
					self.follow(job)
			if time.time() - self.swept > 300:
				self.sweep()
			self.look, self.last_ok = look, time.time()
		except (OSError, ValueError) as ex:
			self.link.close()
			self.swept = 0.0	# look for left runs as soon as it answers again
			self.look = dict(self.look, ok=False, error="%s: %s" % ("refused" if isinstance(ex, Refused) else "not reachable", str(ex)[:300]))
			self.lose()

	def profile(self, jobs):
		"""The stored measure of the machine; taken when missing or a week old, only while the queue runs nothing there."""
		if self.machine == starts.PLACE:
			return None
		row = store.read("profiles.json").get(self.machine) or {}
		if time.time() - row.get("at", 0) < 7 * 86400 or any(j["machine"] == self.machine and j["state"] in store.ACTIVE for j in jobs):
			return row or None
		try:
			row = dict(self.link.call("bench", 120), at=time.time())
		except Refused:
			row = {"at": time.time()}
		PC.state_files().update_json(store.path("profiles.json"), lambda rows: dict(rows, **{self.machine: row}))
		return row

	def lose(self):
		"""After lost_after seconds without an answer the machine's jobs go back into the queue."""
		if time.time() - self.last_ok < self.cfg["lost_after"]:
			return

		def change(state):
			for j in state["jobs"]:
				if j["machine"] == self.machine and j["state"] in store.ACTIVE and "start" not in j:	# an agent row stays: its agent may run
					why = "the machine does not answer; what is left is removed when it does"
					_lose(j, why if j["cancel"] else "lost: %s stopped answering" % self.machine, self.cfg)
		store.update(change)

	def follow(self, job):
		run = job["run"]
		if job["cancel"]:
			self.link.call("kill", run=run)
		# a job still "copying" here has a start without an answer: the machine says what became of it, and stops a late one
		row = self.link.call("poll", 60, runs={run: job["offset"]}, fence=[run] if job["state"] == "copying" else [])["runs"][run]
		if row["state"] == "starting":
			return
		data = base64.b64decode(row["data"])
		if data:
			with open(store.log_file(job["id"]), "ab") as f:
				f.write(data)
		if "start" in job and row["state"] in ("done", "gone"):
			if agent_job.settle(job["id"], run, row["state"] == "gone", (row["result"] or {}).get("code"), row["offset"], self.cfg):
				self.remove(run)
			return
		code, reason = None, None
		if row["state"] == "done":
			code, reason = row["result"]["code"], row["result"]["reason"]
			if job["outs"] and reason != "cancel" and not (reason or "").startswith("evicted"):	# it runs again: nothing to fetch
				try:
					self.link.download(run, job["outs"], job["out_to"])
				except (ValueError, OSError) as ex:
					if isinstance(ex, OSError) and self.link.proc.poll() is not None:
						raise	# the connection: the result is fetched at the next look
					reason = "the --out files did not come back: %s" % ex

		def change(state):
			j = store.job(state, job["id"])
			if not j or j["run"] != run or j["state"] not in store.ACTIVE:
				return None
			j["offset"] = row["offset"]
			unsure, j["unsure"] = j.get("unsure"), False
			if row["state"] == "done" and (reason or "").startswith("evicted") and not j["cancel"]:
				_evicted(j, reason)
			elif row["state"] == "running":
				j["state"] = "running"
				j["started_ts"] = j["started_ts"] or time.time()
			elif row["state"] == "done":
				if j["cancel"] or reason == "cancel":
					store.finish(j, "cancelled", code)
				elif code == 0 and reason is None:
					j["use"] = row["result"].get("use")
					store.finish(j, "done", 0)
					ended.append(dict(j))
					_keep_place(state, j, self.machine, self.cfg)
				elif j["tries"] < j["retries"]:
					j["tries"] += 1
					store.requeue(j, "failed with exit code %s, runs again" % code)
				else:
					store.finish(j, "failed", code, "time limit" if reason == "timeout" else reason or "exit code %s" % code)
			elif j["cancel"]:
				store.finish(j, "cancelled")
			elif row["state"] == "none" and j["state"] == "copying" and unsure and j["why"]:
				_lose(j, "the start did not reach %s" % self.machine, self.cfg)
			elif row["state"] == "none" and j["state"] == "copying":	# never started: the service ended while copying
				store.requeue(j, "the start was interrupted")
				j["attempt"] -= 1
			else:
				_lose(j, "lost: the job ended without a result (restart of the machine?)", self.cfg)
			return dict(j) if j["state"] == "failed" else None

		ended = []
		failed = store.update(change)
		for done in ended:
			store.remember_run(done, self.machine)
		if row["state"] != "running":
			self.remove(run)
		if failed:
			_tell(failed)

	def remove(self, run):
		"""True when the run is removed; False while it still ends."""
		return not self.link.call("remove", 120, run=run, containers=self.runner.get("containers")).get("running")

	def sweep(self):
		"""Remove what this queue left on the machine: runs that no job holds any more."""
		state = store.load()
		if not state.get("id"):
			return
		# read the list first: a run started after it is not in it
		found = self.link.call("list", prefix="smk-q-%s-" % state["id"])["runs"]
		# of every machine: two names may stand for one work folder
		keep = {j["run"] for j in store.load()["jobs"] if j["state"] in store.ACTIVE}
		removed = True
		for run in found:
			if run not in keep:
				self.link.call("kill", run=run)
				removed = self.remove(run) and removed
		self.link.call("prune", 120, days=self.cfg["cache_days"])
		self.swept = time.time() if removed else 0.0	# one that still ends is removed at the next look

	def background(self, job):
		"""What the machine needs to treat JOB as a background job; None for a main job and where there is no cgroup v2."""
		if job.get("class") != "background" or not self.look.get("cgroup2"):
			return None
		return {"mem_gb": job["mem_gb"], "min_free_gb": self.runner.get("min_mem_gb", 1), "containers": self.runner.get("containers")}

	def start_job(self, job):
		run, number, sent = job["run"], job["id"], False

		def send(j):	# written before the request goes out: from here on the job may run on the machine
			if j["cancel"]:
				store.finish(j, "cancelled")
				return False
			j["unsure"] = True
			return True

		try:
			self.link.open()
			began = time.monotonic()
			files, links = self.link.upload(job["tree"]) if job["tree"] else ([], [])
			copied = {"copy_s": round(time.monotonic() - began, 1), "tree_digest": digest(files, links)} if job["tree"] else {}
			if not store.update(lambda s: _while_copying(s, number, run, send)):
				return
			sent = True
			self.link.call("start", 600, run=run, files=files, links=links, argv=job["argv"],
			               env=dict(self.runner.get("env") or {}), marks=job.get("marks") or {},
			               minutes=job["minutes"], cwd=None if job["tree"] or self.runner.get("ssh") else job["cwd"],
			               log_cap=int(self.cfg["log_mb"] * 1048576), grace=agent_job.GRACE if "start" in job else 5,
			               background=self.background(job))
		except ValueError as ex:
			reason = str(ex)
			store.update(lambda s: _while_copying(s, number, run, lambda j: store.finish(j, "cancelled" if j["cancel"] else "failed", why=reason)))
			_tell(store.job(store.load(), number))
			return
		except OSError as ex:
			self.link.close()
			why = "could not start on %s: %s" % (self.machine, str(ex)[:200])
			unsure = sent and not isinstance(ex, Refused)	# no answer: it may run there, so it stays there until that is known

			def fail(j):
				j["unsure"] = unsure
				if unsure:
					j["why"] = why + HELD
				else:
					_lose(j, why, self.cfg)
			store.update(lambda s: _while_copying(s, number, run, fail))
			if "start" in job:
				_tell(store.job(store.load(), number))
			return
		store.update(lambda s: _while_copying(s, number, run, lambda j: j.update(state="running", unsure=False, started_ts=time.time(), **copied)))


def digest(files, links):
	"""One checksum of a tree as it was sent: names, contents, modes and links."""
	return hashlib.sha256(json.dumps([sorted(files), sorted(links)]).encode()).hexdigest()


def _evicted(job, reason):
	"""A background job that was ended to free memory waits again; after the third time, for a machine where nothing else runs."""
	times = job.get("evictions", 0) + 1
	store.requeue(job, reason)	# the log of the run names it already
	job.update(evictions=times, quiet_only=times >= 3)


def _keep_place(state, job, machine, cfg):
	"""Keep the room of JOB a while for the next test of the same agent (keep_minutes, 0 = off): at most 2 follow-ups and 30 minutes."""
	if not cfg["keep_minutes"] or not job.get("agent") or job.get("class") == "background":
		return
	now = time.time()
	kept = state.setdefault("kept", {})
	for name in [n for n, row in kept.items() if row["since"] <= now - 1800 or row["agent"] == job["agent"] and n != machine]:
		del kept[name]
	old = kept.get(machine)
	row = dict(old, used=old["used"] + 1) if old and old["agent"] == job["agent"] else {"agent": job["agent"], "since": now, "used": 0}
	row.update(cpus=job["cpus"], until=min(now + cfg["keep_minutes"] * 60, row["since"] + 1800) if row["used"] < 2 else 0)
	kept[machine] = row


def _while_copying(state, number, run, change):
	"""CHANGE the job NUMBER when it is still the copy of attempt RUN; return what CHANGE returns."""
	j = store.job(state, number)
	if j and j["run"] == run and j["state"] == "copying":
		return change(j)


def _lose(job, why, cfg):
	"""The job's machine cannot go on with it: held while nobody knows whether it started (also when a cancel was asked: a retry
	could start a second one), else cancelled when that was asked, else it waits again."""
	if job.get("unsure"):
		job["why"] = why.split(HELD)[0] + HELD
		return
	if job["cancel"]:
		store.finish(job, "cancelled", why=why)
		return
	job["lost"] += 1
	with open(store.log_file(job["id"]), "ab") as f:
		f.write(("\n[%s]\n" % why).encode())
	if job["lost"] > cfg["lost_max"]:
		store.finish(job, "failed", why=why + "; given up after %d attempts" % job["lost"])
	else:
		store.requeue(job, why)


def _quiet_run():
	try:
		from smk.base import flat
		return any(s.get("quiet") for s in flat.submod("machine_runs").slots())
	except Exception:
		return False


def _post(text):
	"""One line into the inbox of this project's master."""
	entry = {"ts": timefmt.format_local(), "from": "queue", "pid": os.getpid(), "text": text}
	try:
		os.makedirs(home.STATE, exist_ok=True)
		with open(os.path.join(home.STATE, "master.json.flock"), "a+") as guard:
			if PC.lock_ex(guard, 5):
				PC.state_files().append_inbox(os.path.join(home.STATE, "master-inbox.jsonl"), entry)
	except (OSError, KeyError, TypeError):
		pass


def waiting_by_machine(state, rows, why):
	"""{machine: [[job, title, why it waits]]} of the waiting jobs that could run there: none while the queue or the machine is paused,
	and not a job that still waits for another one."""
	done = {j["id"] for j in state["jobs"] if j["state"] == "done"}
	waiting = [] if state.get("paused") else [j for j in state["jobs"] if j["state"] == "waiting" and "start" not in j
	                                          and all(n in done for n in j.get("after") or [])]
	out = {m["name"]: [] for m in rows}
	for j in waiting:
		refused = plan.refused(j, rows)
		for m in rows:
			if m["name"] not in refused and m.get("state") not in ("paused", "offline") and not m.get("_disk"):
				out[m["name"]].append([j["id"], j["title"], why.get(j["id"]) or ""])
	return out


def _tell(job):
	"""A failed job that nobody waits for is posted into the inbox of its project's master."""
	if not job or job["state"] != "failed" or _waiter_alive(job):
		return
	entry = {"ts": timefmt.format_local(), "from": "queue", "pid": os.getpid(),
	         "text": "queue job %d (%s%s) failed on %s: %s. Log: master.py queue log %d" % (
		         job["id"], job["title"], ", agent " + job["agent"] if job["agent"] else "", job["machine"], job["why"], job["id"])}
	try:
		os.makedirs(job["state_dir"], exist_ok=True)	# a project whose master never ran has none yet
		with open(os.path.join(job["state_dir"], "master.json.flock"), "a+") as guard:
			if PC.lock_ex(guard, 5):
				PC.state_files().append_inbox(os.path.join(job["state_dir"], "master-inbox.jsonl"), entry)
	except (OSError, KeyError, TypeError):
		pass


def _waiter_alive(job):
	w = job.get("waiter")
	return bool(w and PC.pid_alive(w["pid"]) and PC.lock_process_start(w["pid"]) == w["start"])


def dispatch(workers, cfg, agents=None):
	"""Give the waiting jobs that fit to their machines, and to the place of the agent jobs what AGENTS (starts.decide) names."""
	runners = [w.runner for w in workers.values() if w.machine != starts.PLACE]

	def change(state):
		for j in state["jobs"]:	# a machine taken out of the list no longer reports
			if runners and j["state"] in store.ACTIVE and j["machine"] not in workers and "start" not in j:
				_lose(j, "lost: %s is no longer in the machine list" % j["machine"], cfg)
		rows = plan.machines(runners, state, {n: w.look for n, w in workers.items()}, cfg)
		history = store.history()
		orders = plan.plan(state, rows, cfg, history=history)
		now = time.time()
		for j in state["jobs"]:
			if j["state"] == "waiting" and "start" not in j:
				plan.note_wait(j, orders["kind"].get(j["id"]), now)
		for number, why in orders["cancel"].items():
			store.finish(store.job(state, number), "cancelled", why=why)
		started = []
		for number, machine in orders["start"]:
			j = store.job(state, number)
			plan.note_wait(j, None, now)
			need = plan.weighted(j, history)
			if need is not j:	# what it holds is what its runs used
				j.setdefault("declared", [j["cpus"], j["mem_gb"]])
				j.update(cpus=need["cpus"], mem_gb=need["mem_gb"])
			j.update(state="copying", machine=machine, run="smk-q-%s-%d-%s" % (state["id"], number, os.urandom(3).hex()),
			         offset=0, why=None, started_ts=time.time())
			workers[machine].starts.append(dict(j))	# before the file is written: see Worker.round
		for name, rows_waiting in waiting_by_machine(state, rows, orders.get("why") or {}).items():
			if name in workers:
				workers[name].waiting = rows_waiting
		row = agents and agent_job.Starter.apply(state, agents)
		if row:
			workers[starts.PLACE].starts.append(dict(row))
		store.tidy(state, cfg)

	store.update(change)


def _changed():
	try:
		return os.stat(store.path("queue.json")).st_mtime_ns
	except OSError:
		return None


def _agents(starter, enabled):
	"""The decision for the agent rows; a fault in it does not stop the other jobs."""
	try:
		return starter.look(enabled)
	except Exception as ex:
		print("%s agent jobs: %s: %s" % (timefmt.format_local(), type(ex).__name__, ex), flush=True)
		return None


def serve():
	"""Run until SIGTERM. Return 0, or 3 when a service already runs."""
	lock = store.lock_service()
	if not lock:
		print("the queue service runs already")
		return 3
	stop = threading.Event()
	for name in ("SIGTERM", "SIGINT"):
		signal.signal(getattr(signal, name), lambda *a: stop.set())
	try:
		owner = json.loads(os.environ.get("SESSION_MASTER_SERVICE_OWNER") or "null")
	except ValueError:
		owner = None
	store.write("service.json", {"pid": os.getpid(), "project": home.PROJECT, "owner": owner, "since": timefmt.format_local(),
	                              "version": home.kit_version(), "start": PC.lock_process_start(os.getpid())})
	retire_old()
	for row in store.elsewhere():
		print("%s %s" % (timefmt.format_local(), store.elsewhere_line(row)), flush=True)
	workers, last, stamp, saved, starter = {}, -1e9, None, None, agent_job.Starter()
	while not stop.is_set():
		runners, extra = store.own_settings()
		if runners and (runners, extra) != saved:
			saved = (runners, extra)
			store.write("runners.json", {"runners": runners, "queue": extra, "metrics": store.metrics_settings()})
		runners, cfg = store.settings()
		jobs = store.load()["jobs"]
		agents = store.agent_settings()["enabled"] and all(r["name"] != starts.PLACE for r in runners)
		if agents or any("start" in j and j["kind"] == "agent" and j["state"] in store.ACTIVE for j in jobs) and all(r["name"] != starts.PLACE for r in runners):
			runners = runners + [{"name": starts.PLACE, "local": True}]
		for name in [n for n, w in workers.items() if w.runner not in runners]:
			workers[name].quit = True
			workers[name].wake.set()
			del workers[name]
		for r in runners:
			if r["name"] not in workers:
				workers[r["name"]] = Worker(r, cfg)
				workers[r["name"]].start()
		changed = _changed()
		busy = any(j["state"] not in store.FINAL for j in jobs)
		now = time.monotonic()
		if now - last >= (cfg["interval"] if busy else cfg["idle_interval"]) or changed != stamp and now - last >= min(1.0, cfg["interval"]):
			try:
				dispatch(workers, cfg, _agents(starter, agents))
				store.write("machines.json", {"at": time.time(), "machines": {n: w.look for n, w in workers.items() if n != starts.PLACE}})
				agent_job.deliver()
			except (OSError, KitError) as ex:	# a busy or unwritable file: the next look tries again
				print("%s %s" % (timefmt.format_local(), ex), flush=True)
			for w in workers.values():
				w.wake.set()
			last, stamp = now, _changed()
		stop.wait(min(1.0, cfg["interval"]))
	for w in workers.values():
		w.quit = True
		w.wake.set()
	for w in workers.values():
		w.join(3)
		w.link.close()
	PC.lock_un(lock)
	return 0


# ---- start and stop ----

def _is_service(pid, start=None):
	"""True when the process PID is the queue service of a record: the one that began at START, else (a record without it) a `queue serve`."""
	if type(pid) is not int or pid <= 1:
		return False
	if start:
		return PC.lock_process_start(pid) == start
	row = PC.fresh_process_row(pid)
	return bool(re.search(r"master\.py\W+queue\W+serve\b", ((row or {}).get("cmd") or "").replace("\0", " ")))


def stop_old(folder):
	"""Stop the service that holds the other queue folder FOLDER: only the process named in its service.json, and only when that is a
	queue service. True when nothing holds the folder (any more)."""
	held = store.lock_service(folder)
	if not held:
		pid = PC.state_files().read_json(os.path.join(folder, "service.json"), {}, dict).get("pid")
		if not _is_service(pid):
			return False
		try:
			PC.terminate(pid)
		except OSError:
			return False
		for _ in range(150):
			held = store.lock_service(folder)
			if held:
				break
			time.sleep(0.1)
		else:
			return False
	PC.lock_un(held)
	held.close()
	return True


def retire_old():
	"""Stop services of an earlier version on other queue folders and take their waiting jobs over."""
	for folder in store.old_folders():
		if not stop_old(folder):
			print("%s WARNING: a service on %s cannot be stopped; stop it by hand" % (timefmt.format_local(), folder), flush=True)
			continue
		try:
			moved = store.take_over(folder)
		except Exception as ex:	# a file this version cannot read: its jobs stay and are named
			print("%s WARNING: nothing taken over from %s: %s" % (timefmt.format_local(), folder, type(ex).__name__), flush=True)
			continue
		if moved:
			print("%s %d waiting job(s) taken over from %s" % (timefmt.format_local(), moved, folder), flush=True)


def start(env=None):
	"""Start the service detached; OSError when it does not come up."""
	if store.service_alive():
		return
	for name in ("stopped", "service.json"):
		try:
			os.remove(store.path(name))
		except OSError:
			pass
	with open(store.path("service.log"), "ab") as log:
		if log.tell() > 1 << 20:
			log.truncate(0)
		subprocess.Popen([sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py"), "queue", "serve"],
		                 env=env or agent_env.clean(os.environ, agent_env.allowed(home.CONFIG))[0], cwd=home.PROJECT,
		                 stdin=subprocess.DEVNULL, stdout=log, stderr=log, **PC.detach_kwargs())
	for _ in range(100):
		if store.service_alive() and store.read("service.json").get("pid"):
			return
		time.sleep(0.1)
	raise OSError("the queue service did not start; see " + store.path("service.log"))


def stop(on_purpose=False):
	"""Stop the service; running jobs go on and are found again."""
	if on_purpose:
		open(store.path("stopped"), "w").close()
	held = [folder for folder in store.old_folders() if not stop_old(folder)]
	if held:
		raise OSError("a queue service on %s does not stop; stop it by hand" % ", ".join(held))
	if not store.service_alive():
		return
	rec = store.read("service.json")	# after the look at the lock: a service that started in between has written its own
	if type(rec.get("pid")) is not int:
		return
	if not _is_service(rec["pid"], rec.get("start")):
		raise OSError("the process named in service.json (pid %d) is not the queue service; stop it by hand" % rec["pid"])
	PC.terminate(rec["pid"])
	for _ in range(150):
		if not store.service_alive():
			return
		time.sleep(0.1)
	raise OSError("the queue service does not stop (pid %d)" % rec["pid"])


def check():
	"""The state for the master's services."""
	rec = store.read("service.json")
	if store.service_alive():
		if rec.get("project") != home.PROJECT:
			return {"state": "foreign", "pid": rec.get("pid"), "detail": "the queue of another project serves this machine"}
		return {"state": "alive", "pid": rec.get("pid"), "owner": rec.get("owner")}
	if os.path.exists(store.path("stopped")):
		return {"state": "stopped", "detail": "queue stop"}
	return {"state": "dead"}


def service():
	"""The queue as a service of the master: used when the project's config names machines or lets the queue start agent jobs."""
	return services.Service("queue", check, start, stop, lambda: bool(store.own_settings()[0]) or store.agent_settings()["enabled"])
