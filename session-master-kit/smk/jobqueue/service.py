"""The runner of the queue: one program per state root (`queue serve`), one thread and one open connection per machine."""
import base64
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time

from smk.base.binding import for_master
from smk.base import platform_compat as PC
from smk.base import suspension
from smk.base import reuse
from smk.base import timefmt
from smk.base.errors import KitError
from smk.jobqueue import agent_job
from smk.jobqueue import metrics
from smk.jobqueue import plan
from smk.jobqueue import queue_text
from smk.jobqueue import starts
from smk.jobqueue import store
from smk.jobqueue import waiters
from smk.project import agent_env
from smk.session import home
from smk.session import services

HELD = "; the start is not confirmed, so it runs nowhere else until the machine answers (`queue cancel ID --give-up` gives it up)"
SKIP = (".git", "__pycache__", ".state", ".smk")	# never copied
_BOOT = "import sys;exec(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())))"
_HASHES = {}	# path -> (size, mtime_ns, ctime_ns, inode, sha)
_DELIVERED = {}	# resumed run -> outputs already installed by this service


def _payload():
	here = os.path.dirname(os.path.abspath(__file__))
	parts = []
	for name in (os.path.join(os.path.dirname(here), "project", "agent_env.py"), os.path.join(here, "sampler.py"), os.path.join(here, "agent_care.py"),
	             os.path.join(here, "agent.py")):
		with open(name, encoding="utf-8") as f:
			parts.append(f.read())
	return "\n".join(parts).encode("utf-8")


def _sha(path):
	with open(path, "rb") as f:
		return hashlib.file_digest(f, "sha256").hexdigest()


QUIET_EVICTION = "the job ran alone and was stopped for lack of memory"


class Refused(OSError):
	"""The machine answered that it did not do what was asked."""


class NoRoom(ValueError):
	"""The folder of a job does not fit on the disk of the machine."""


class Link:
	"""One connection to the agent on a machine."""

	def __init__(self, runner, cfg):
		self.runner, self.timeout, self.proc = runner, cfg["timeout"], None
		self.cache_days = cfg["cache_days"]
		self.deadline = None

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
		if self.deadline is not None:
			seconds = min(seconds or self.timeout, self.deadline - time.monotonic())
			if seconds <= 0:
				raise TimeoutError("stop deadline reached")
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

	def prune(self, seconds, **fields):
		"""Clean the machine's file cache: age, size (cache_gb of the machine) and, with free_gb, room."""
		fields.setdefault("days", self.cache_days)
		return self.call("prune", seconds, cache_gb=self.runner.get("cache_gb"), **fields)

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
				stamp = (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)	# a restored mtime does not restore the change time
				if PC.is_windows() or not known or known[:4] != stamp:	# Windows: ctime is the creation time
					if len(_HASHES) >= 100000:
						_HASHES.clear()
					known = _HASHES[full] = stamp + (_sha(full),)
				files.append([rel, known[4], st.st_mode & 0o777])
				paths[known[4]] = full
		have = self.call("have", 120, shas=sorted(paths))
		try:
			self.room(have, files, paths)
			for sha in have["missing"]:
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
		except (OSError, ValueError):
			try:
				self.call("have", shas=[])	# no copy is under way: the machine may clean these files again
			except OSError:
				pass
			raise
		return files, links

	def room(self, have, files, paths):
		"""NoRoom when what is missing plus the job's own copy would leave less than min_disk_gb free; old cached files go first."""
		if "free_gb" not in have:
			return
		size = {sha: os.path.getsize(full) for sha, full in paths.items()}
		need = (sum(size[sha] for sha in have["missing"]) + sum(size[row[1]] for row in files)) / 2 ** 30
		keep = self.runner.get("min_disk_gb", 5)
		free = have["free_gb"]
		if free - need >= keep:
			return
		if need + keep <= have["total_gb"]:
			free = self.prune(600, days=36500, free_gb=need + keep)["free_gb"]
		if free - need < keep:
			raise NoRoom("the folder needs %.1f GB and %g GB must stay free, the machine has %.1f GB" % (need, keep, free))

	def download(self, run, outs, target, publish=lambda move: move()):
		"""Copy the files below the paths OUTS of the run's folder into the folder TARGET. All are fetched into private files first;
		PUBLISH(move) then calls MOVE, which puts them into place, or does not when the run no longer counts."""
		root, parts = os.path.realpath(target), []
		delivered = _DELIVERED.get(run)
		try:
			for rel, size, mode in self.call("outs", 120, run=run, paths=outs)["files"]:
				path = os.path.normpath(os.path.join(root, rel))
				if delivered and path in delivered:
					continue
				if ".." in rel.split("/") or os.path.isabs(rel) or not os.path.realpath(path).startswith(root + os.sep):
					raise ValueError("an output path leads elsewhere: " + rel)
				os.makedirs(os.path.dirname(path), exist_ok=True)
				handle, part = tempfile.mkstemp(prefix=".smk-out-", suffix=".part", dir=os.path.dirname(path))	# a name no file has
				parts.append((part, path))
				with os.fdopen(handle, "wb") as f:
					offset = 0
					while True:
						data = self.call("read", 300, run=run, path=rel, offset=offset)["data"]
						if not data:
							break
						f.write(data)
						offset += len(data)
				if offset != size:
					raise ValueError("%s came back with %d of %d bytes" % (rel, offset, size))
				os.chmod(part, mode | 0o600)

			def move():
				for _, path in parts:	# every target first
					if os.path.isdir(path):
						raise ValueError("an output is a folder here: " + path)
				for done, (part, path) in enumerate(parts):
					try:
						PC.replace_atomic(part, path)
						if delivered is not None:
							delivered.add(path)
					except OSError as ex:
						raise OSError("%s; %d of %d outputs are in place: %s" % (ex, done, len(parts), ", ".join(p for _, p in parts[:done]) or "none")) from ex
			return publish(move)
		finally:
			for part, _ in parts:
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
		self.groups = {}	# the processes of the declared groups here at the last look
		self.told = set()	# (job, declared work) that could not be ended and was told
		self.short, self.cleaned = False, 0.0	# the disk is below min_disk_gb: told once, cleaned every 5 minutes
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
		here = [j for j in store.load()["jobs"] if j["machine"] == self.machine and j["state"] == "running" and "start" not in j]
		works = {j["run"]: j["works"] for j in here if j.get("works")}	# the work of a held place, run outside the job
		if self.look.get("ok"):
			try:
				self.link.open()
				row = self.link.call("sample", containers=self.runner.get("containers"), works=works)["sample"]
			except OSError as ex:
				self.link.close()
				error = str(ex)
		if row is None:
			found = self.feed.lost(error, time.time())
		else:
			context = {"running": [[j["run"], "job %d %s" % (j["id"], j["title"])] for j in here], "waiting": list(self.waiting),
			           "held": [j["run"] for j in here if store.reservation(j) and not j.get("works")]}	# work nobody named: no hang alarm
			found = self.feed.take(row, context, now=time.time())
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
				if job["machine"] == self.machine and job.get("run") not in queued and (
				        job["state"] in store.ACTIVE or store.unconfirmed(job) and store.stop_requested(job)):
					self.follow(job)
			if suspension.active():
				self.end_left([j for j in store.load()["jobs"] if store.stop_requested(j) and j.get("end_works")])
				return
			if time.time() - self.swept > 300:
				self.sweep()
			self.make_room(look)
			try:
				self.end_left(jobs)
			except Refused as ex:	# tried again at the next look; the machine still takes jobs
				print("%s %s: declared work is not ended: %s" % (timefmt.format_local(), self.machine, ex), flush=True)
			self.look, self.last_ok = look, time.time()
		except (OSError, ValueError) as ex:
			self.link.close()
			self.swept = 0.0	# look for left runs as soon as it answers again
			self.look = dict(self.look, ok=False, error="%s: %s" % ("refused" if isinstance(ex, Refused) else "not reachable", str(ex)[:300]))
			self.lose()

	def end_left(self, jobs):
		"""End the work on this machine that jobs declared and left behind (evicted, cancelled, timed out, lost), never that of an
		attempt which goes on. The ages count from one moment that the machine told, so a request that arrives late changes nothing."""
		live = [row for job in jobs if job["state"] not in store.FINAL for row in job.get("started") or () if row[0] == self.machine]
		left = [(job["id"], row) for job in jobs for row in job.get("end_works") or () if row[0] == self.machine]
		self.told &= {(number, row[1]) for number, row in left}
		if not left and not live:
			self.groups = {}
			return
		asked = time.monotonic()
		now = self.link.call("clock")["now"]
		here, slack = time.time(), time.monotonic() - asked	# the machine's time was read up to SLACK seconds before HERE

		def ago(stamp):
			return max(0.0, here - stamp)

		def declaration(row):
			return "%s@%r" % (row[1][5:], row[2])	# each declaration has its own proof, also of a number declared again

		groups = {declaration(row): ago(row[2]) for row in [*(row for _, row in left), *live] if row[1].startswith("pgid:")}
		self.groups = self.link.call("watch", groups=groups, seen=self.groups, now=now, slack=slack)["groups"] if groups else {}
		for number, row in left:
			# read again: an attempt may have declared the same name meanwhile
			live = [[r[1], ago(min(r[2], j["started_ts"] or r[2]))] for j in store.load()["jobs"] if j["state"] not in store.FINAL
			        for r in j.get("started") or () if r[0] == self.machine]
			answer = self.link.call("end", 120, name=row[1], age=ago(row[2]), ended=ago(row[-1]), live=live, seen=self.groups.get(declaration(row)),
			                        containers=self.runner.get("containers"), now=now, slack=slack)
			if answer["left"]:
				if (number, row[1]) not in self.told:
					self.told.add((number, row[1]))
					print("%s %s: the work %s of job %d stays: %s" % (timefmt.format_local(), self.machine, row[1], number, answer["why"]), flush=True)
				if ago(row[-1]) < 86400 or store.stop_requested(store.job(store.load(), number) or {}):
					continue
				_post("job %d has ended, and its work %s on %s could not be ended (%s): look there" % (number, row[1], self.machine, answer["why"]))

			def change(state, number=number, row=row):
				j = store.job(state, number)
				if j and row in (j.get("end_works") or ()):
					j["end_works"].remove(row)
			store.update(change)

	def make_room(self, look):
		"""A disk below min_disk_gb: remove the queue's least recently used cached files and tell the master once."""
		low, free = self.runner.get("min_disk_gb", 5), look.get("disk_free_gb")
		if self.machine == starts.PLACE or free is None or free >= low:
			self.short = False
			return
		if time.time() - self.cleaned < 300:
			return
		self.cleaned = time.time()
		left = self.link.prune(600, free_gb=low + 5)["free_gb"]
		if not self.short:
			_post("%s: disk short, %.1f GB free, %g needed; after cleaning the queue's cache: %.1f GB%s" % (
				self.machine, free, low, left, "" if left >= low else " - other files fill the disk, it takes no job until they go"))
		self.short = True

	def profile(self, jobs):
		"""The stored measure of the machine; taken when missing or a week old, only while the queue runs nothing there."""
		if self.machine == starts.PLACE or suspension.active():
			return None
		row = store.read("profiles.json").get(self.machine) or {}
		if time.time() - row.get("at", 0) < 7 * 86400 or any(j["machine"] == self.machine and j["state"] in store.ACTIVE for j in jobs):
			return row or None
		try:
			if suspension.active():
				return row or None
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
					_silent(j, self.cfg)
		store.update(change)

	def follow(self, job):
		run = job["run"]
		stopping = store.stop_requested(job)
		if (stopping and not store.needs_exit(job)) or (not stopping and store.unconfirmed(job)):
			return
		if job.get("why") == store.STOPPED and job["cancel"]:
			return	# dispatch settles a confirmed cancellation without contacting the machine
		if stopping or job["cancel"]:
			self.link.call("kill", run=run)
		# a job still "copying" here has a start without an answer: the machine says what became of it, and stops a late one
		row = self.link.call("poll", 60, runs={run: job["offset"]}, fence=[run] if stopping or job["state"] == "copying" else [])["runs"][run]
		if row["state"] == "starting":
			return
		result = row["result"] or {}

		def advance(j):
			if row["data"] and j["offset"] < row["offset"]:
				with open(store.log_file(job["id"]), "ab") as f:
					f.write(base64.b64decode(row["data"])[j["offset"] - job["offset"]:])
			j["offset"] = max(j["offset"], row["offset"])

		if stopping:
			cancelled = row["state"] == "done" and result["reason"] == "cancel"
			if (row["state"] == "gone" or cancelled) and not self.remove(run, stopping=True):
				return

			def note(state):
				j = store.job(state, job["id"])
				if not j or j["run"] != run or not store.needs_exit(j) or not store.stop_requested(j):
					return
				advance(j)
				if row["state"] in ("done", "gone", "none"):
					j["unsure"] = False
					if row["state"] != "done" or cancelled:
						j["cancel"] = j["state"] in store.ACTIVE
					elif j.get("why") == store.STOPPING:
						j["cancel"] = False
					if result.get("code") != 0 or j["cancel"]:
						store.leave_works(j)
					j["why"] = store.STOPPED
			return store.update(note)
		if store.stop_requested(job):
			return
		if (row["state"] == job["state"] == "running" and row["offset"] == job["offset"] and job.get("unsure") is False and not job.get("why")
		    and job["started_ts"] and not row["data"]):
			return	# nothing new: the queue file is not read and compared for this job
		if "start" in job and row["state"] in ("done", "gone"):
			if agent_job.settle(job["id"], run, row["state"] == "gone", result.get("code"), row["offset"], self.cfg,
			                    result.get("ended"), result.get("reason") == "cancel", advance):
				self.remove(run)
			return

		def resume_id():
			if job.get("why") == store.STOPPED:
				try:
					with (suspension.marker(store.origin(job)).parent / "emergency" / "report.json").open("rb") as f:
						return json.load(f)["id"]
				except FileNotFoundError:
					return None

		def change(state, move=None):
			j = store.job(state, job["id"])
			if not j or j["run"] != run or j["state"] not in store.ACTIVE or store.needs_exit(j) != store.needs_exit(job) or store.stop_requested(j):
				return False
			if move and resumed != resume_id():
				return False
			if move and not j["cancel"]:
				move()
			advance(j)
			j.pop("away", None)
			unsure, j["unsure"] = j.get("unsure"), False
			if str(j["why"]).startswith(self.machine + " does not answer"):
				j["why"] = None
			if row["state"] == "done" and (reason or "").startswith("evicted") and not j["cancel"]:
				_evicted(j, reason, code)
			elif row["state"] == "running":
				j["state"] = "running"
				if str(j["why"]).endswith(HELD):
					j["why"] = None
				if not j["started_ts"]:
					j.update(started_ts=time.time(), started_mono=time.monotonic())
			elif row["state"] == "done":
				if j["cancel"] or reason == "cancel":
					store.finish(j, "cancelled", code)
				elif reason == "timeout" and store.reservation(j):
					store.finish(j, "cancelled", code, "the reservation expired: not released within %g minutes" % j["minutes"])
				elif code == 0 and reason is None:
					if row["result"].get("use") is not None:
						j["use"] = row["result"]["use"]
					else:
						j.pop("use", None)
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
		code, reason = result.get("code"), result.get("reason")
		if row["state"] == "done" and job["outs"] and reason != "cancel" and not (reason or "").startswith("evicted"):
			resumed = resume_id()
			if job.get("why") == store.STOPPED:
				_DELIVERED.setdefault(run, set())
			try:
				failed = self.link.download(run, job["outs"], job["out_to"], publish=lambda move: store.update(lambda s: change(s, move)))
			except (ValueError, OSError) as ex:
				if isinstance(ex, OSError) and self.link.proc.poll() is not None:
					raise	# the connection: the result is fetched at the next look
				reason = "the --out files did not come back: %s" % ex
				if job.get("why") == store.STOPPED:
					note = "\n[%s. End with queue cancel %d]\n" % (reason, job["id"])
					if not store.log_text(job["id"], len(note.encode())).endswith(note):
						with open(store.log_file(job["id"]), "ab") as f:
							f.write(note.encode())
					return
				failed = store.update(change)
		else:
			failed = store.update(change)
		for done in ended:
			store.remember_run(done, self.machine)
		if failed:
			_tell(failed)
		if row["state"] != "running" and failed is not False:
			self.remove(run)

	def remove(self, run, stopping=False):
		"""True when the run is removed; False while it still ends."""
		_DELIVERED.pop(run, None)
		try:
			return not self.link.call("remove", 120, run=run, containers=self.runner.get("containers")).get("running")
		except Refused:
			if stopping:
				return False
			if not self.runner.get("containers"):
				raise
			return not self.link.call("remove", 120, run=run).get("running")

	def sweep(self):
		"""Remove what this queue left on the machine: runs that no job holds any more."""
		state = store.load()
		if not state.get("id"):
			return
		# read the list first: a run started after it is not in it
		found = self.link.call("list", prefix="smk-q-%s-" % state["id"])["runs"]
		# of every machine: two names may stand for one work folder
		keep = {j["run"] for j in store.load()["jobs"] if j["state"] in store.ACTIVE or (store.unconfirmed(j) or j.get("why") == store.STOPPED) and store.stop_requested(j)}
		removed = True
		for run in found:
			if run not in keep:
				self.link.call("kill", run=run)
				removed = self.remove(run) and removed
		self.link.prune(120)
		store.drop_blobs()
		self.swept = time.time() if removed else 0.0	# one that still ends is removed at the next look

	def background(self, job):
		"""What the machine needs to treat JOB as a background job; None for a main job and where there is no cgroup v2."""
		if job.get("class") != "background" or not self.look.get("cgroup2"):
			return None
		return {"mem_gb": job["mem_gb"], "min_free_gb": self.runner.get("min_mem_gb", 1), "containers": self.runner.get("containers"),
		        "hold": store.reservation(job)}

	def start_job(self, job):
		run, number, sent = job["run"], job["id"], False

		if store.blocked(job):
			return

		def send(j):	# written before the request goes out: from here on the job may run on the machine
			if j["cancel"]:
				store.finish(j, "cancelled")
				return False
			j["unsure"] = True
			return True

		try:
			self.link.open()
			self.link.prune(120)
			began = time.monotonic()
			files, links = self.link.upload(job["tree"]) if job["tree"] else ([], [])
			copied = {"copy_s": round(time.monotonic() - began, 1), "tree_digest": digest(files, links)} if job["tree"] else {}
			if not store.update(lambda s: _while_copying(s, number, run, send)):
				return
			sent = True
			if store.blocked(job):
				return
			self.link.call("start", 600, run=run, files=files, links=links, argv=store.command(job),
			               env=dict(self.runner.get("env") or {}), marks=job.get("marks") or {},
			               minutes=job["minutes"], cwd=None if job["tree"] or self.runner.get("ssh") else job["cwd"],
			               log_cap=int(self.cfg["log_mb"] * 1048576), grace=agent_job.GRACE if "start" in job else 5,
			               background=self.background(job))
		except NoRoom as ex:
			reason = "%s: %s" % (self.machine, ex)
			(runners, cfg), looks = store.settings(), store.read("machines.json").get("machines") or {}

			def move_on(state, j):
				"""To another machine that can run it; this one is asked again after a while."""
				told = self.machine in (j.get("full") or {})
				full = dict(j.get("full") or {}, **{self.machine: time.time() + plan.FULL_SECONDS})
				if j["cancel"] or all(m["name"] in full and full[m["name"]] > time.time() or plan.why_never(j, m)
				                      for m in plan.machines(runners, state, looks, cfg)):
					store.finish(j, "cancelled" if j["cancel"] else "failed", why=reason)
					return True
				j["full"] = full
				store.requeue(j, reason)
				return not told
			if store.update(lambda s: _while_copying(s, number, run, lambda j: move_on(s, j))):
				_post("job %d does not fit, %s" % (number, reason))
			return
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
		store.update(lambda s: _while_copying(s, number, run, lambda j: j.update(state="running", unsure=False, started_ts=time.time(), started_mono=time.monotonic(), **copied)))


def digest(files, links):
	"""One checksum of a tree as it was sent: names, contents, modes and links."""
	return hashlib.sha256(json.dumps([sorted(files), sorted(links)]).encode()).hexdigest()


def _evicted(job, reason, code=None):
	"""Retry after eviction, alone after three evictions, and fail if that run is evicted too."""
	job["evictions"] = times = job.get("evictions", 0) + 1
	if job.get("quiet_only"):
		store.leave_works(job)
		store.finish(job, "failed", code, QUIET_EVICTION)
	else:
		store.requeue(job, reason)
		job["quiet_only"] = times >= 3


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
	if j and j["run"] == run and j["state"] == "copying" and not store.blocked(j) and j.get("why") != store.STOPPED:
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


def _silent(job, cfg, gone=""):
	"""Job JOB, whose machine cannot be asked (silent, or GONE from the list): it stays while it is bound there, else it is given up."""
	if store.stop_requested(job):
		store.suspend(job)
		return
	if job.get("why") == store.STOPPED and job["cancel"]:
		store.finish(job, "cancelled")
		return
	if job.get("why") == store.STOPPED and job.get("outs"):
		return
	name = job["machine"]
	if job.get("unsure"):
		job["away"] = True
		_lose(job, "lost: %s is no longer in the machine list" % name if gone else
		      "the machine does not answer; what is left is removed when it does" if job["cancel"] else "lost: %s stopped answering" % name, cfg)
	elif store.bound(job, cfg):
		job["away"] = True
		if job.get("why") != store.STOPPED:
			job["why"] = "%s does not answer%s: the job may still run there, so it starts nowhere else before its time limit" % (name, gone)
	elif store.reservation(job) and not job["cancel"] and store.elapsed(job) >= job["minutes"] * 60 + cfg["lost_after"]:
		store.finish(job, "cancelled", why="the reservation expired: %s does not answer" % name)
	else:
		_lose(job, "lost: %s is no longer in the machine list" % name if gone else
		      "the machine does not answer; what is left is removed when it does" if job["cancel"] else "lost: %s stopped answering" % name, cfg)


def _quiet_run():
	try:
		from smk.base import flat
		from smk.jobqueue import machine_runs
		return any(s.get("quiet") for s in for_master(machine_runs, flat.submod).slots())
	except Exception:
		return False


def _post(text):
	"""One line into the inbox of this project's master."""
	entry = {"ts": timefmt.format_local(offset=True), "from": "queue", "pid": os.getpid(), "text": text,
	         "project_id": home.PROJECTS.current() if home.PROJECTS else "home"}
	try:
		os.makedirs(home.STATE, exist_ok=True)
		with open(os.path.join(home.STATE, "master.json.flock"), "a+") as guard:
			if PC.lock_ex(guard, 5):
				PC.state_files().append_inbox(os.path.join(home.STATE, "master-inbox.jsonl"), entry)
	except KitError as ex:
		print(f"Queue warning not posted: {ex}", file=sys.stderr)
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
	"""Tell the master about a final eviction or a failed job nobody waits for."""
	if not job or job["state"] != "failed" or (job["why"] != QUIET_EVICTION and _waiter_alive(job)):
		return
	project = job.get("project") or "home"
	# Older submissions stored the checkout name. Only this master's registry can resolve its own jobs.
	if job.get("state_dir") == home.STATE and project == os.path.basename(home.PROJECT):
		if not home.PROJECTS:
			project = "home"
		elif project not in home.PROJECTS.rows:
			project = home.PROJECTS.of(job.get("cwd") or home.PROJECT) or "home"
	entry = {"ts": timefmt.format_local(offset=True), "from": "queue", "pid": os.getpid(), "project_id": project,
	         "text": "queue job %d (%s%s) failed on %s: %s. Log: master.py queue log %d" % (
		         job["id"], job["title"], ", agent " + job["agent"] if job["agent"] else "", job["machine"], job["why"], job["id"])}
	try:
		os.makedirs(job["state_dir"], exist_ok=True)	# a project whose master never ran has none yet
		with open(os.path.join(job["state_dir"], "master.json.flock"), "a+") as guard:
			if PC.lock_ex(guard, 5):
				PC.state_files().append_inbox(os.path.join(job["state_dir"], "master-inbox.jsonl"), entry)
	except KitError as ex:
		print(f"Queue failure not posted: {ex}", file=sys.stderr)
	except (OSError, KeyError, TypeError):
		pass


def _waiter_alive(job):
	return bool(job.get("waiter")) and not waiters.abandoned(job, store.log_file(job["id"]))


def dispatch(workers, cfg, agents=None):
	"""Give the waiting jobs that fit to their machines, and to the place of the agent jobs what AGENTS (starts.decide) names."""
	runners = [w.runner for w in workers.values() if w.machine != starts.PLACE]

	lost = {}	# looked up outside the queue lock: a look at a process can take a moment
	for j in store.load()["jobs"]:
		if store.reservation(j) and j["state"] not in store.FINAL and not j["cancel"] and waiters.abandoned(j, store.log_file(j["id"])):
			lost[j["id"]] = j["waiter"]

	def change(state):
		for j in state["jobs"]:
			if j["state"] not in store.FINAL and store.blocked(j):
				store.suspend(j)
			elif j["state"] in store.ACTIVE and j["cancel"] and j.get("why") == store.STOPPED:
				store.finish(j, "cancelled")
			elif j["id"] in lost and j.get("waiter") == lost[j["id"]] and j["state"] not in store.FINAL and not j["cancel"]:
				j["abandoned"] = True
				if j["state"] == "waiting":
					store.finish(j, "cancelled")
				else:
					j["cancel"] = True
		for j in state["jobs"]:	# a machine taken out of the list no longer reports
			if runners and j["state"] in store.ACTIVE and j["machine"] not in workers and "start" not in j:
				_silent(j, cfg, " (no longer in the machine list)")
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
			if store.blocked(j):
				continue
			plan.note_wait(j, None, now)
			j["moved"] = orders["moved"].get(number)
			need = plan.weighted(j, history)
			if j.get("alone"):
				need = plan.on(need, next(r for r in rows if r["name"] == machine))
			if need is not j:	# what it holds is what its runs used
				j.setdefault("declared", [j["cpus"], j["mem_gb"]])
				j.update(cpus=need["cpus"], mem_gb=need["mem_gb"])
			j.update(state="copying", machine=machine, run="smk-q-%s-%d-%s" % (state["id"], number, os.urandom(3).hex()),
			         offset=0, why=None, started_ts=time.time(), started_mono=time.monotonic())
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
		with reuse.on():	# the quota sums of an unchanged statistics file are not computed again for each look
			return starter.look(enabled)
	except Exception as ex:
		print("%s agent jobs: %s: %s" % (timefmt.format_local(), type(ex).__name__, ex), flush=True)
		return None


def publish(block, own, saved):
	"""Write what other projects read of the settings BLOCK (OWN = its runners and queue options) when it is not SAVED; return what
	is written now."""
	if not own[0]:
		return saved
	shared = {"runners": own[0], "queue": own[1], "metrics": store.metrics_settings(block)}
	if shared != saved:
		store.write("runners.json", shared)
	return shared


def serve():
	"""Run until SIGTERM. Return 0, or 3 when a service already runs."""
	suspension.require_start()
	if os.path.exists(store.path("stopped")):
		raise OSError("queue stopped on purpose")
	lock = store.lock_service()
	if not lock:
		print("the queue service runs already")
		return 3
	stop = threading.Event()
	for name in ("SIGTERM", "SIGINT"):
		signal.signal(getattr(signal, name), lambda *a: stop.set())
	if hasattr(signal, "SIGHUP"):
		signal.signal(signal.SIGHUP, signal.SIG_IGN)	# the end of the program which hosted the master is no stop order
	try:
		owner = json.loads(os.environ.get("SESSION_MASTER_SERVICE_OWNER") or "null")
	except ValueError:
		owner = None
	store.write("service.json", {"pid": os.getpid(), "project": home.PROJECT, "owner": owner, "since": timefmt.format_local(),
	                              "version": home.kit_version(), "blobs": True, "start": PC.lock_process_start(os.getpid())})
	if not suspension.ready():
		PC.lock_un(lock)
		return 1
	queue_text.keep()
	retire_old()
	for row in store.elsewhere():
		print("%s %s" % (timefmt.format_local(), store.elsewhere_line(row)), flush=True)
	workers, last, stamp, saved, starter = {}, -1e9, None, None, agent_job.Starter()
	drain = None
	while not stop.is_set():
		if suspension.active() and drain is None:
			drain = time.monotonic() + 60
			def hold(state):
				for j in state["jobs"]:
					if store.blocked(j):
						store.suspend(j)
			store.update(hold)
		if drain is not None and time.monotonic() >= drain:
			break
		block = store._machine_config()	# read once: every setting of this look comes from the same text
		own = store.own_settings(block)
		saved = publish(block, own, saved)
		runners, cfg = store.settings(own)
		try:
			jobs = store.load()["jobs"]
		except (OSError, ValueError) as ex:	# a damaged queue file: the next look tries again
			print("%s %s" % (timefmt.format_local(), ex), flush=True)
			if drain is not None:
				break
			stop.wait(min(cfg["idle_interval"], 1))
			continue
		if drain is not None or any(store.needs_exit(j) and store.stop_requested(j) for j in jobs):
			for worker in workers.values():
				worker.wake.set()
		if drain is not None and not any((store.needs_exit(j) or j.get("end_works")) and store.stop_requested(j) for j in jobs):
			break
		agents = store.agent_settings(block)["enabled"] and all(r["name"] != starts.PLACE for r in runners)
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
		if now - last >= (min(cfg["interval"], plan.ROUND) if busy else cfg["idle_interval"]) or changed != stamp and now - last >= min(1.0, cfg["interval"]):
			try:
				if not suspension.active():
					dispatch(workers, cfg, _agents(starter, agents))
				store.write("machines.json", {"at": time.time(), "machines": {n: w.look for n, w in workers.items() if n != starts.PLACE}})
				if not suspension.active():
					agent_job.deliver()
				starts.seen_master()	# how long a master has been away counts from here
			except (OSError, KitError, ValueError) as ex:	# a busy, unwritable or damaged file: the next look tries again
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
		record = PC.state_files().read_json(os.path.join(folder, "service.json"), {}, dict)
		pid = record.get("pid")
		if not _is_service(pid, record.get("start")):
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
	suspension.require_start()
	if env is not None and os.path.exists(store.path("stopped")):
		raise OSError("queue stopped on purpose")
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
