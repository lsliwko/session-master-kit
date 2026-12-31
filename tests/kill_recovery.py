"""Kill the SMK server, the task loop and the index watcher at random moments and check that each recovers: the engine of
default/test-kit-kill-recovery.py (a short round) and integration/live_kill_recovery.py (--seconds).

Usage: ... [KIT_ROOT] [--seed N] [--seconds N]. The seed (also $SMK_KILL_SEED) is printed and fixes the order of the targets and
the delays; where a kill lands in the target's work still depends on the machine. Only processes that this run started are killed,
by pid, after their command line names this run's temporary folder."""
import argparse
import glob
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

import kit as tkit
import ledger_fixture as lf

TARGETS = ("server", "loop", "watcher")
TEMP = re.compile(r"\.tmp\.(\d+)\.(\d{15,17})\.(\d+)$")	# the temp names of state_files.write_file
CONFIG = {"plugins": {"enabled": ["task_progress"]}, "task_loop": {"interval_seconds": 1, "inbox_gap_seconds": 1}}
DROP_ENV = ("SESSION_MASTER_", "CLAUDE_", "GEMINI_", "CODEX_", "MASTER_", "SMK_")


class Fixture:
	"""A temporary project with its own kit copy, state, index folder and server port; the three services run for real."""

	def __init__(self, root):
		"""Build the project of the kit checkout ROOT and claim the master lock as this process."""
		self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kitkill-"))
		self.proj, self.state = os.path.join(self.tmp, "proj"), os.path.join(self.tmp, "state")
		self.kit = os.path.join(self.proj, "session-master-kit")
		self.ledger = os.path.join(self.proj, "docs", "ledger.jsonl")
		self.loop = None
		self.pids = set()	# every service pid seen
		for folder in (os.path.join(self.proj, "docs"), os.path.join(self.proj, ".claude"), os.path.join(self.tmp, "home")):
			os.makedirs(folder)
		tkit.copy_kit(self.kit, tkit.kit_dir(root=root), skip=("__pycache__", ".DS_Store", "plugins"))
		os.makedirs(os.path.join(self.kit, "plugins"))
		self.plugin = os.path.join(root, "examples", "plugins", "task_progress.py")
		env = {k: v for k, v in os.environ.items() if not k.startswith(DROP_ENV)}
		home = os.path.join(self.tmp, "home")
		env.update(HOME=home, USERPROFILE=home, SESSION_MASTER_DIR=self.state, CLAUDE_MASTER_DIR=self.state,
		           SESSION_MASTER_PROJECT_DIR=self.proj, CLAUDE_PROJECT_DIR=self.proj, CLAUDE_SESSION_PID=str(os.getpid()),
		           CLAUDE_RAG_DIR=os.path.join(self.tmp, "rag"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_INBOX_HINT="1",
		           MASTER_TEST_LOAD="1", PYTHONIOENCODING="utf-8", MASTER_LEDGER_FILE=self.ledger,
		           MASTER_QUESTIONS_FILE=os.path.join(self.proj, "docs", "q.md"), MASTER_TASKS_FILE=os.path.join(self.proj, "docs", "t.md"),
		           SESSION_MASTER_DASHBOARD_AUTO_RESTART="0", SESSION_MASTER_DASHBOARD_START_PORT=str(tkit.free_port()))
		self.env = env

	def cli(self, script, *args, timeout=900):
		"""Run a kit script in the project; return the completed process."""
		return subprocess.run([sys.executable, "-I", os.path.join(self.kit, script), *args], cwd=self.proj, env=self.env,
		                      capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)

	def must(self, script, *args):
		"""cli() that has to succeed."""
		r = self.cli(script, *args)
		if r.returncode:
			raise AssertionError("%s %s: exit %s %s" % (script, " ".join(args), r.returncode, (r.stdout + r.stderr)[-500:]))
		return r

	def processes(self, script, *words):
		"""Pids of the processes that run SCRIPT of this project's kit with all WORDS as arguments."""
		path, pc = os.path.join(self.kit, script), tkit.load("platform_compat")
		return [r["pid"] for r in pc.list_processes()
		        if pc.names_path(r["cmd"] or "", path) and all(w in r["cmd"].split() for w in words)]

	def of(self, target):
		"""Pids of the running processes of TARGET."""
		pids = self.processes(*{"server": ("dashboard.py",), "loop": ("master.py", "task-loop", "run"),
		                        "watcher": ("index-watch.py", "run")}[target])
		guards = self.guards() if target == "server" else []
		return [pid for pid in pids if pid not in guards]

	def guards(self):
		"""Pids of the server guards; their command lines name dashboard.py too."""
		return self.processes("dashboard.py", "server-guard")

	def record(self, *name):
		"""The JSON file NAME of the state folder, or {}."""
		try:
			with open(os.path.join(self.state, *name), encoding="utf-8") as f:
				return json.load(f)
		except (OSError, ValueError):
			return {}

	def recorded_pid(self, target):
		"""The pid that the record of TARGET names."""
		return self.record(*{"server": ("server.json",), "loop": ("plugins", "task_progress", "task-loop.pid.json"),
		                     "watcher": ("rag-index-watch.json",)}[target]).get("pid")

	def start(self, target):
		"""Start TARGET as a user does (the loop as a child of this process)."""
		if target == "server":
			self.must("kit_cli.py", "server", "--start", "--dir", self.proj)
		elif target == "watcher":
			self.must("index-watch.py", "start", "--every", "1")
		else:
			self.expire_lease()
			self.loop = subprocess.Popen([sys.executable, "-I", os.path.join(self.kit, "master.py"), "task-loop", "run"], cwd=self.proj,
			                             env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

	def expire_lease(self):
		"""Let the time to live of a killed loop's lease pass at once: the kit still reclaims it only from a dead owner."""
		path = os.path.join(self.state, "plugins", "task_progress", "task-loop.lease")
		try:
			with open(path, encoding="utf-8") as f:
				lease = json.load(f)
		except FileNotFoundError:
			return
		except ValueError:	# cut between its creation and its write: reclaimable by its age
			os.utime(path, (0, 0))
			return
		with open(path, "w", encoding="utf-8") as f:
			json.dump(dict(lease, heartbeat=0), f)

	def signal(self, pid):
		"""SIGKILL (Windows: end) PID while its command line still names this run's kit; True when it was sent. A helper process
		sends it: a detached service is no child of this process, and the test runner lets a test signal only its own children."""
		pc = tkit.load("platform_compat")
		if pid == os.getpid() or not pc.names_path(pc.command_line_of(pid) or "", self.kit):
			return False
		code = "import importlib, sys; sys.path.insert(0, sys.argv[1]); importlib.import_module('smk.base.platform_compat').kill_process(int(sys.argv[2]))"
		return subprocess.run([sys.executable, "-I", "-c", code, self.kit, str(pid)], capture_output=True, timeout=150,
		                      stdin=subprocess.DEVNULL).returncode == 0

	def kill(self, target):
		"""SIGKILL the running processes of TARGET; return how many."""
		sent = 0
		if target == "server":	# first the guard: it would start the killed server again
			for pid in self.guards():
				self.signal(pid)
			wait(lambda: not self.guards(), 20, "the server guard still runs after the kill")
		for pid in self.of(target):
			self.pids.add(pid)
			sent += self.signal(pid)
		if target == "loop" and self.loop:
			self.loop.wait(timeout=100)
			self.loop = None
		wait(lambda: not self.of(target), 20, "%s still runs after the kill" % target)
		return sent

	def ready(self, target):
		"""Wait until exactly one process of TARGET runs and its record names it; return the pid."""
		def one():
			"""Return the one process of the target when its record matches, else None."""
			pids = self.of(target)
			return pids[0] if len(pids) == 1 and pids[0] == self.recorded_pid(target) else None
		pid = wait(one, 60, lambda: "%s: not one recorded process: running %s, recorded %s" % (target, self.of(target), self.recorded_pid(target)))
		self.pids.add(pid)
		return pid

	def helpers(self):
		"""Pids of every process whose command line names this run's kit."""
		pc = tkit.load("platform_compat")
		return [r["pid"] for r in pc.list_processes() if pc.names_path(r["cmd"] or "", self.kit) and r["pid"] != os.getpid()]

	def remove_jobs(self):
		"""macOS: drop the launchd jobs of killed guards; without the kit's files they cannot remove themselves."""
		if sys.platform != "darwin":
			return
		def launchctl(*args):
			return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=150).stdout
		for line in launchctl("list").splitlines():
			label = line.split()[-1]
			if label.startswith("smk-server-") and os.path.basename(self.tmp) in launchctl("list", label):
				launchctl("remove", label)

	def close(self):
		"""End every process of this run and remove the folder."""
		try:
			self.cli("index-watch.py", "stop")
		except subprocess.TimeoutExpired:
			pass
		for pid in self.helpers():
			self.signal(pid)
		if self.loop:
			self.loop.wait(timeout=100)
		end = time.monotonic() + 60
		while self.helpers() and time.monotonic() < end:
			time.sleep(0.2)
		left = self.helpers()
		self.remove_jobs()
		shutil.rmtree(self.tmp, ignore_errors=True)
		return left


def wait(cond, secs, what):
	"""Poll COND for SECS seconds; return its value, AssertionError with WHAT when it never holds."""
	end = time.monotonic() + secs
	while True:
		value = cond()
		if value:
			return value
		if time.monotonic() >= end:
			raise AssertionError(what() if callable(what) else what)
		time.sleep(0.1)


class Load:
	"""Writes that run while a target is killed: tasks (through the server), inbox posts and documents for the watcher."""

	def __init__(self, fx):
		"""No writes yet."""
		self.fx, self.n, self.tasks, self.posts, self.docs, self.errors = fx, 0, [], [], [], []

	def one(self):
		"""One write of each kind."""
		self.n += 1
		mark = "kill-%04d" % self.n
		with open(os.path.join(self.fx.proj, "docs", mark + ".md"), "w", encoding="utf-8") as f:
			f.write("# %s\n\nnote %s\n" % (mark, mark))
		self.docs.append(mark)
		for kind, args, done in (("task", ("t-add", "--title", mark, "kill test " + mark), self.tasks),
		                         ("post", ("post", "--from", "writer", "post " + mark), self.posts)):
			r = self.fx.cli("master.py", *args)
			if r.returncode == 0 or kind == "task" and r.returncode == 75:	# 75: queued for the next server start
				done.append(mark)
			else:
				self.errors.append("%s %s: exit %s %s" % (kind, mark, r.returncode, r.stderr[-300:]))

	def run(self, stop):
		"""Write until STOP is set, at least once."""
		try:
			while True:
				self.one()
				if stop.is_set():
					return
		except Exception as ex:
			self.errors.append(repr(ex))


def problems(fx, load):
	"""What is wrong with the state of the project now, as a list of lines."""
	out = list(load.errors)
	# ledger: every line readable, revisions without a gap or repeat, every write once
	with open(fx.ledger, "rb") as f:
		data = f.read()
	try:
		numbers = [json.loads(line)["n"] for line in data.splitlines()]
	except (ValueError, KeyError, TypeError) as ex:
		out.append("ledger unreadable: %s" % ex)
		numbers = []
	if numbers and numbers != list(range(numbers[0], numbers[0] + len(numbers))):
		out.append("ledger revisions lost or doubled: %s" % numbers)
	rows = [e for e in lf.facts(fx.ledger) if e["kind"] == "t" and e["event"] == "add"]
	ids, titles = [e["id"] for e in rows], [e.get("title") for e in rows]
	if sorted(set(ids)) != sorted(ids):
		out.append("task number given twice: %s" % ids)
	out += ["task %s saved %d times" % (m, titles.count(m)) for m in load.tasks if titles.count(m) != 1]
	# inbox: every line readable, every post once, no reminder of the loop twice
	posts = []
	try:
		with open(os.path.join(fx.state, "master-inbox.jsonl"), encoding="utf-8") as f:
			posts = [json.loads(line) for line in f if line.strip()]
	except (OSError, ValueError) as ex:
		out.append("inbox unreadable: %s" % ex)
	texts = [p.get("text") for p in posts]
	out += ["post %s delivered %d times" % (m, texts.count("post " + m)) for m in load.posts if texts.count("post " + m) != 1]
	loop = [p.get("text") for p in posts if p.get("from") == "task-loop"]
	out += ["task-loop post delivered twice: %s" % t for t in sorted(set(loop)) if loop.count(t) > 1]
	# half-written state files; temp files of writers that still run
	for folder, _dirs, files in os.walk(fx.tmp):
		for name in files:
			path = os.path.join(folder, name)
			if name.endswith((".json", ".jsonl")) and folder.startswith(fx.state):
				try:
					with open(path, encoding="utf-8") as f:
						for text in (f if name.endswith(".jsonl") else [f.read()]):
							json.loads(text)
				except FileNotFoundError:
					pass
				except ValueError as ex:
					out.append("half-written %s: %s" % (os.path.relpath(path, fx.tmp), ex))
	# locks: none held by a process that is gone
	sf = tkit.load("platform_compat").state_files()
	for folder, _dirs, files in os.walk(fx.tmp):
		for name in files:
			if name.endswith((".lock", ".flock", ".guard")):
				path = os.path.join(folder, name)
				end = time.monotonic() + 60	# a running service holds its locks for a moment
				info = sf.lock_info(path)
				if info and name == "server-guard.lock":
					end = time.monotonic()	# held as long as its server runs
				while info and time.monotonic() < end:
					time.sleep(0.1)
					info = sf.lock_info(path)
				if info and not (name == "server-guard.lock" and info.get("owner_state") == "alive" and info["pid"] in fx.guards()):
					out.append("lock not free: %s %s" % (os.path.relpath(path, fx.tmp), info))
	return out


def unrecorded(fx):
	"""Lose the loop's record of its posts, as a kill between a post and its record does; return what goes wrong then."""
	inbox = os.path.join(fx.state, "master-inbox.jsonl")
	notified = os.path.join(fx.state, "plugins", "task_progress", "task-loop-notified.json")

	def posts():
		"""Return the messages in the inbox."""
		with open(inbox, encoding="utf-8") as f:
			return [json.loads(line) for line in f if line.strip()]

	def texts():
		"""Return the texts posted by the task loop."""
		return [p["text"] for p in posts() if p.get("from") == "task-loop"]

	def beat():
		"""Return the time of the restarted loop's last finished round, or 0."""
		rec = fx.record("plugins", "task_progress", "task-loop.pid.json")
		return rec.get("beat", 0) if rec.get("pid") == fx.loop.pid and "last_phase_seconds" in rec else 0

	def rounds():
		"""Wait for a round of the loop that started after this call."""
		seen = beat()
		for _ in range(2):
			seen = wait(lambda: beat() > seen and beat(), 60, "the loop finished no round")

	def restart(lose=False, age=0):
		"""Kill and restart the loop, optionally aging the posts or removing the notified record."""
		fx.kill("loop")
		if age:	# the posts are from long ago; one post of another sender has no plain text
			rows = [dict(p, ts=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - age))) for p in posts()]
			with open(inbox, "w", encoding="utf-8") as f:
				f.writelines(json.dumps(row) + "\n" for row in rows + [dict(rows[-1], **{"from": "other", "text": {"not": "text"}})])
		if lose:
			os.remove(notified)
		fx.start("loop")
		wait(beat, 60, "the restarted loop finished no round")

	def again(step):
		"""Run the step and return the texts it posted anew."""
		before = texts()
		step()
		after = texts()
		return [t for t in sorted(set(after)) if after.count(t) > before.count(t)]

	restart()	# its first round posts what the last writes made due
	rounds()
	out = ["posted again after the restart: %s" % t for t in again(lambda: restart(lose=True))]
	if not again(lambda: (os.remove(notified), rounds())):
		out.append("a running loop that lost its record posted nothing: it reads the inbox in every round")
	if not again(lambda: restart(lose=True, age=30 * 86400)):
		out.append("a reminder posted long ago was not sent again")
	return out


def temps(fx):
	"""Temp files below the run's folder."""
	return sorted(os.path.join(folder, n) for folder, _dirs, files in os.walk(fx.tmp) for n in files if TEMP.search(n) or n.endswith(".tmp"))


def sweep(fx):
	"""Plant what a killed writer leaves, let the time pass and run the maintenance; return the temp files that stay."""
	dead = subprocess.Popen([sys.executable, "-I", "-c", ""])
	dead.wait()
	name = "planted.json.tmp.%d.%d.0" % (dead.pid, time.time() * 1e6)
	for parts in ((), ("plugins", "task_progress"), ("server-requests",), ("server-waiting",), ("server-waiting", "done")):
		folder = os.path.join(fx.state, *parts)
		os.makedirs(folder, exist_ok=True)
		with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
			f.write("{")
	for path in temps(fx):
		m = TEMP.search(path)
		if m:	# the file name carries the time of the write: make it two minutes old
			os.rename(path, "%s.tmp.%s.%d.%s" % (path[:m.start()], m[1], int(m[2]) - 120_000_000, m[3]))
	fx.must("master.py", "maintenance", "--part", "stale")
	return [os.path.relpath(p, fx.tmp) for p in temps(fx)]


def indexed(fx):
	"""Problems of the watcher's indexes: damaged database, or the newest documents never indexed."""
	with open(os.path.join(fx.proj, "docs", "final-note.md"), "w", encoding="utf-8") as f:
		f.write("# Final\n\nzanzibarquartz\n")
	databases = os.path.join(fx.tmp, "rag", "**", "*.sqlite")
	wait(lambda: "final-note" in fx.cli("doc-search.py", "q", "zanzibarquartz").stdout, 60, "the watcher no longer indexes new documents")
	out = []
	for path in glob.glob(databases, recursive=True):
		db = sqlite3.connect(path, timeout=150)
		try:
			result = db.execute("PRAGMA quick_check").fetchone()[0]
		finally:
			db.close()
		if result != "ok":
			out.append("damaged index %s: %s" % (os.path.basename(path), result))
	return out


def main(seconds=0):
	"""Run the kill rounds: each target once per pass; one pass, or passes until SECONDS are over. Exit status 0 when all held."""
	ap = argparse.ArgumentParser(description=__doc__)
	ap.add_argument("root", nargs="?", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
	ap.add_argument("--seed", type=int)
	ap.add_argument("--seconds", type=float, default=seconds)
	a = ap.parse_args()
	seed = a.seed if a.seed is not None else int(os.environ.get("SMK_KILL_SEED") or random.randrange(1 << 30))
	print("seed %d (repeat with --seed %d or SMK_KILL_SEED=%d)" % (seed, seed, seed), flush=True)
	rng = random.Random(seed)
	fx = Fixture(os.path.abspath(a.root))
	began, kills, found = time.monotonic(), dict.fromkeys(TARGETS, 0), []
	try:
		fx.must("master.py", "claim", "kill-master")	# before the plugin is there, so the claim starts no loop of its own
		shutil.copy(fx.plugin, os.path.join(fx.kit, "plugins"))
		with open(os.path.join(fx.kit, "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump(CONFIG, f)
		load = Load(fx)
		load.one()
		for target in TARGETS:
			fx.start(target)
			fx.ready(target)
		rounds = 0
		while not found and (not rounds or time.monotonic() - began < a.seconds):
			rounds += 1
			for target in rng.sample(TARGETS, len(TARGETS)):
				delay = rng.uniform(0, 1.0)
				stop = threading.Event()
				writer = threading.Thread(target=load.run, args=(stop,))
				writer.start()
				try:
					time.sleep(delay)
					kills[target] += fx.kill(target)
				finally:
					stop.set()
					writer.join()
				fx.start(target)
				for other in TARGETS:
					fx.ready(other)
				found = problems(fx, load)
				print("round %d: killed %s after %.2f s, %d tasks, %d posts%s" % (rounds, target, delay, len(load.tasks), len(load.posts),
				                                                            ": FAILED" if found else ""), flush=True)
				if found or (a.seconds and time.monotonic() - began >= a.seconds and all(kills.values())):
					break
		tkit.ok(not found, "ledger, inbox, locks, state files and one process each after every kill", "\n".join(found))
		tkit.ok(all(kills.values()), "every target was killed: %s" % kills)
		tkit.ok(not indexed(fx), "the indexes are whole and follow new documents")
		again = unrecorded(fx)
		tkit.ok(not again, "a lost record of a post: not sent twice by a new loop, sent again when it is old", "\n".join(again))
		for target in TARGETS:
			fx.kill(target)
		wait(lambda: not fx.helpers(), 30, lambda: "processes left: %s" % fx.helpers())
		left = sweep(fx)
		tkit.ok(not left, "no temp file left after the maintenance", "\n".join(left))
	finally:
		left = fx.close()
		tkit.ok(not left, "no process of this run is left", str(left))
	print("%.1f s, %d failures, seed %d" % (time.monotonic() - began, tkit.failures(), seed))
	return 1 if tkit.failures() else 0
