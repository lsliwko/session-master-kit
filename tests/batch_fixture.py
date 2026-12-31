"""Temp project, commands and patch helpers of the `master.py batch` flow tests."""
import atexit
import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
import kit as tkit  # noqa: E402  (shared test helper)

if hasattr(time, "tzset"):	# five past twelve here: no test runs over the full hour or the midnight at which a waiting batch starts by itself
	_now = time.gmtime()
	_off = _now.tm_hour * 60 + _now.tm_min - 725
	os.environ["TZ"] = "TST%s%d:%02d" % ("-" if _off < 0 else "+", abs(_off) // 60, abs(_off) % 60)
	time.tzset()
ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
T = tempfile.mkdtemp(prefix="kitflow-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
PROJ = os.path.join(T, "proj")
STATE = os.path.join(T, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
ENV = tkit.clean_env(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
                     MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
                     SESSION_MASTER_SERVER="off", PYTHONIOENCODING="utf-8")
PY = sys.executable.replace("\\", "/")


def run(*args):
	"""Run master.py in the test project -> (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(PROJ, "session-master-kit", "master.py")] + list(args), stdout=subprocess.PIPE,
	                   stderr=subprocess.STDOUT, env=ENV, cwd=PROJ, timeout=3000)
	return r.returncode, r.stdout.decode("utf-8", "replace")


class BatchCase(unittest.TestCase):
	"""Base of the batch tests: a fresh test project with two small files."""
	def setUp(self):
		"""Recreate the project and its state."""
		for path in (STATE, os.path.join(T, "cache")):
			shutil.rmtree(path, ignore_errors=True)
		for name in ("docs", ".smk", "calc.py", "other.py"):
			path = os.path.join(PROJ, name)
			shutil.rmtree(path, ignore_errors=True)
			if os.path.isfile(path):
				os.remove(path)
		os.makedirs(STATE)
		tkit.write(os.path.join(PROJ, "calc.py"), "def add(a, b):\n\treturn a + b\n\n\ndef name():\n\treturn 'x'\n")
		tkit.write(os.path.join(PROJ, "test_calc.py"), "import os, sys\nsys.path.insert(0, os.getcwd())\nimport calc\nassert calc.add(2, 3) == 5\n")
		self.test = '"%s" -I -B test_calc.py' % PY
		self.config()
		self.ok("claim", "boss")

	def config(self, **batch):
		"""Write the batch settings of the test project."""
		tkit.write(os.path.join(PROJ, "session-master-kit", "session-master-config.json"),
		           json.dumps({"batch": dict({"auto_check": False}, **batch), "copies": {"dir": os.path.join(T, "cache", "copies")}}))

	def ok(self, *args):
		"""Run a command that must succeed and return its output."""
		code, out = run(*args)
		self.assertEqual(code, 0, out)
		return out

	def fail_with(self, *args):
		"""Run a command that must fail and return its output."""
		code, out = run(*args)
		self.assertNotEqual(code, 0, out)
		return out

	def change(self, job, rel, old, new):
		"""Add a patch that replaces OLD by NEW in REL, or writes the new file REL (OLD None)."""
		before = tkit.read(os.path.join(PROJ, rel)) if old is not None else ""
		after = before.replace(old, new) if old is not None else new
		path = os.path.join(T, job + ".patch")
		lines = difflib.unified_diff(before.splitlines(True), after.splitlines(True), "a/" + rel if old is not None else "/dev/null", "b/" + rel)
		tkit.write(path, "".join(lines))
		return self.ok("batch", "add", job, "--patch", path, "--test", self.test)

	def batches(self):
		"""Return the recorded batches."""
		return json.loads(tkit.read(os.path.join(STATE, "batches.json")))["batches"]

	def joint(self):
		"""Return the folder of the joint copy of batch 1."""
		return json.loads(tkit.read(os.path.join(STATE, "copies.json")))["batch-1"]["path"]

	def joined(self):
		"""Start the waiting batch and join its changes."""
		self.ok("batch", "start", "--now")
		return self.ok("batch", "run", "1")

	def state(self):
		"""Return the state of batch 1."""
		return self.batches()["1"]["state"]

	def text(self, rel):
		"""Return a file of the test project."""
		return tkit.read(os.path.join(PROJ, rel))

	def edit(self, rel, old, new):
		"""Replace text in a file of the joint copy."""
		path = os.path.join(self.joint(), rel)
		tkit.write(path, tkit.read(path).replace(old, new))

	def open_faults(self):
		"""Return the open faults of batch 1."""
		return [f for f in self.batches()["1"]["faults"] if f["open"]]

	def reviewed(self):
		"""The verdict of a review job which is no coder, for every change of batch 1."""
		tkit.write(os.path.join(STATE, "review-results.json"), json.dumps({"runs": [
			{"job": "reader", "batch": "1", "verdict": "ok", "why": "", "changes": [c["job"] for c in self.batches()["1"]["changes"]]}]}))

	def two(self):
		"""Add two changes to different files."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.change("b", "other.py", None, "B = 1\n")
