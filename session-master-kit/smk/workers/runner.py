"""Target-side worker. The only process that signals a test is the one that launched it."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

if __name__ == "__main__":
	sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from smk.base import platform_compat as PC


TERMINAL = ("done", "failed", "stopped")
LEASE = 15


def messages(stream):
	"""Read complete protocol lines without making a stalled connection hold a frozen tree."""
	lines = queue.Queue()

	def read():
		"""EOF and read failures both end the lease."""
		try:
			for line in stream:
				lines.put(line)
		finally:
			lines.put(None)

	threading.Thread(target=read, daemon=True).start()
	return lines


def receive(lines, timeout=LEASE):
	"""Refuse a silent or closed channel."""
	try:
		line = lines.get(timeout=timeout)
	except queue.Empty:
		raise TimeoutError("worker heartbeat expired")
	if not line:
		raise EOFError("worker channel closed")
	return json.loads(line)


def last_line(path):
	"""Read only the tail of the combined output."""
	try:
		with path.open("rb") as f:
			f.seek(max(0, f.seek(0, 2) - 4096))
			lines = f.read().decode("utf-8", "replace").splitlines()
			return lines[-1][:240] if lines else ""
	except FileNotFoundError:
		return ""


class Runner:
	"""Advance one command on each controller request. A checkpoint survives process replacement."""

	def __init__(self, spec):
		"""Prepare the command environment and initial state without starting a process."""
		self.spec = spec
		self.root = Path(spec["work_root"]).expanduser().resolve()
		folder = self.root / ".smk-workers" / spec["id"]
		self.checkpoint = folder / "checkpoint"
		self.pause = folder / "pause"
		self.ack = self.checkpoint / "ack"
		self.log = folder / "output.log"
		self.env = dict(os.environ, SMK_WORKER_ID=spec["id"], SMK_PAUSE_FILE=str(self.pause),
		                SMK_CHECKPOINT_DIR=str(self.checkpoint))
		self.proc = self.hook = self.slot = None
		self.state = "starting"
		self.note = ""
		self.deadline = None
		self.info = dict(checkpoint=str(self.checkpoint), pid=None, lstart=None, frozen_until=None)

	def gate(self):
		"""Recheck the target's current load on every start, restart and thaw."""
		limit = self.spec["max_load"]
		if limit:
			load = PC.load_average()
			if load is None or load >= limit:
				return "load gate (load %s, limit %s)" % (load, limit)
		if not self.slot:
			path = self.root / Path(self.spec["lock_path"]).expanduser()
			path.parent.mkdir(parents=True, exist_ok=True)
			for n in range(self.spec["max_workers"]):
				f = open(str(path) + (".%d" % n if n else ""), "a+b")
				if PC.lock_try(f):
					self.slot = f
					break
				f.close()
			else:
				return "device lock busy"
		return ""

	def launch(self, argv):
		"""Keep child output out of the control channel."""
		args, kw = PC.worker_command(argv, self.spec["priority"])
		with self.log.open("ab") as log:
			return subprocess.Popen(args, cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
			                        stdout=log, stderr=subprocess.STDOUT, **kw)

	def resume(self):
		"""An acknowledged pause restarts from the same directory. A frozen group retains its PID."""
		self.note = self.gate()
		if self.note:
			if self.state == "starting":
				self.state = "failed"
			return
		if self.state == "frozen":
			PC.suspend_worker(self.proc, False)
			self.info["frozen_until"] = None
		else:
			argv = self.spec["command"]
			if self.state == "paused" and self.info["pid"] is not None:
				argv = self.spec["resume"] or argv
			self.proc = self.launch(argv)
			row = PC.process_row(self.proc.pid) or {}
			self.info.update(pid=self.proc.pid, lstart=row.get("start"))
		self.state = "running"

	def release(self):
		"""Close a slot only after the command group and any checkpoint helper have gone."""
		for proc in (self.hook, self.proc):
			if proc is not None:
				PC.kill_tree(proc)
				proc.wait()
		self.proc = self.hook = None
		if self.slot:
			self.slot.close()
			self.slot = None

	def request(self, now):
		"""Discard the previous acknowledgement before publishing this request."""
		self.ack.unlink(missing_ok=True)
		self.pause.touch()
		self.deadline = now + self.spec["pause_timeout"]
		self.state = "pausing"
		if self.spec["checkpoint_cmd"]:
			self.hook = self.launch(self.spec["checkpoint_cmd"])

	def freeze(self, now):
		"""A freeze has a hard deadline even when a device gate has no expiry."""
		if self.hook:
			PC.kill_tree(self.hook)
			self.hook.wait()
			self.hook = None
		self.pause.unlink(missing_ok=True)
		try:
			PC.suspend_worker(self.proc, True)
		except OSError as ex:
			self.note = str(ex)
			self.state = "running"
			return
		self.state = "frozen"
		self.deadline = now + self.spec["freeze_seconds"]
		self.info["frozen_until"] = time.time() + self.spec["freeze_seconds"]

	def tick(self, action, now):
		"""Return an observation after processing one control frame."""
		if action == "stop" or (self.state == "frozen" and now >= self.deadline):
			self.note = "freeze limit reached" if action != "stop" else ""
			self.state = "stopped"
		elif self.state == "pausing":
			if self.ack.is_file() and (not self.hook or self.hook.poll() == 0):
				self.release()
				self.pause.unlink(missing_ok=True)
				self.state = "paused"
			elif now >= self.deadline or action == "freeze":
				if self.proc.poll() is None:
					self.freeze(now)
				else:
					self.note = "command ended without checkpoint acknowledgement"
					self.state = "failed"
		elif self.proc and self.proc.poll() is not None:
			self.info["rc"] = self.proc.returncode
			self.state = "failed" if self.proc.returncode else "done"
		elif self.state == "starting" and action == "pause":
			self.state = "paused"
		elif self.state == "starting" or (action == "run" and self.state in ("paused", "frozen")):
			self.resume()
		elif self.state == "running":
			if action == "run":
				self.note = ""
			elif not self.note:
				if action == "pause":
					self.request(now)
				elif action == "freeze":
					self.freeze(now)
		if self.state in TERMINAL:
			self.release()
		return dict(self.info, state=self.state, note=self.note, last_line=last_line(self.log))


def serve(stream):
	"""The runner never resumes after losing contact with its controller."""
	lines = messages(stream)
	PC.on_stop_signals(lambda *_: lines.put(None))
	runner = Runner(receive(lines))
	try:
		runner.checkpoint.mkdir(parents=True, exist_ok=False)
		while True:
			timeout = LEASE
			if runner.state == "frozen":
				timeout = max(0, min(LEASE, runner.deadline - time.monotonic()))
			try:
				action = receive(lines, timeout)
			except TimeoutError:
				if runner.state != "frozen" or time.monotonic() < runner.deadline:
					raise
				action = "freeze"
			result = runner.tick(action, time.monotonic())
			print(json.dumps(result), flush=True)
			if result["state"] in TERMINAL:
				return
	except (OSError, ValueError) as ex:
		runner.release()
		print(json.dumps(dict(runner.info, state="failed", note=str(ex), last_line="")), flush=True)
	finally:
		runner.release()


if __name__ == "__main__":
	serve(open(sys.stdin.fileno(), "rb", closefd=False))
