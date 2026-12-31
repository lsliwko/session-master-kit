#!/usr/bin/env python3
"""The guard of the tests: a test whose settings fall back to those of the machine cannot touch its databases. The "machine" is planted."""
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

HEAD = """
import json, os, pathlib, shutil, sqlite3, sys, types
from unittest import mock
sys.path.insert(0, sys.argv[1]); live, box = sys.argv[2:4]
import kit_loader; kit_loader.install()
db = os.path.join(live, ".smk", "db", "logs.sqlite")
def tried(what, *args, **named):
	try:
		what(*args, **named)
	except RuntimeError as e:
		return "TEST SANDBOX" in str(e)
	return False
"""
WAYS = """
state = os.path.join(live, "state", "master.json")
print(json.dumps([name for name, done in {
	"rmtree of the folder": tried(shutil.rmtree, os.path.dirname(db), ignore_errors=True), "rmtree of the project": tried(shutil.rmtree, live, True),
	"rmtree of the state": tried(shutil.rmtree, os.path.dirname(state), True), "remove": tried(os.remove, db), "replace": tried(os.replace, box + "/x", db),
	"rename": tried(os.rename, db, box + "/y"), "open": tried(open, db, "ab"), "os.open": tried(os.open, db, os.O_RDWR), "state": tried(open, state, "w"),
	"connect": tried(sqlite3.connect, db), "address": tried(sqlite3.connect, "file:" + db + "?mode=rw", uri=True), "truncate": tried(os.truncate, db, 0),
	"read-only address": tried(sqlite3.connect, "file:" + db + "?mode=ro", uri=True),
	"immutable address": tried(sqlite3.connect, "file:" + db + "?immutable=1", uri=True),
	"database of any name": tried(sqlite3.connect, os.path.join(live, "other.db")), "hard link": tried(os.link, db, box + "/hard"),
	**({"folder link": tried(open, box + "/link/.smk/db/logs.sqlite", "w")} if os.path.islink(box + "/link") else {}),
	**({} if not os.path.islink(box + "/db-link.sqlite") else {
		"file link, open": tried(open, box + "/db-link.sqlite", "ab"), "file link, connect": tried(sqlite3.connect, box + "/db-link.sqlite"),
		"file link, truncate": tried(os.truncate, box + "/plain-link", 0), "file link, plain name": tried(open, box + "/plain-link", "ab")})
	}.items() if not done]))
for name in ("db-link.sqlite", "plain-link"):	# the link itself belongs to the box: it may be moved, replaced and removed
	if os.path.islink(box + "/" + name):
		os.rename(box + "/" + name, box + "/moved"); open(box + "/new", "w").close(); os.replace(box + "/new", box + "/moved"); os.remove(box + "/moved")
os.makedirs(box + "/.smk/db"); own = box + "/.smk/db/logs.sqlite"
c = sqlite3.connect(own); c.execute("create table t(x)"); c.close(); os.replace(own, own + ".old"); shutil.rmtree(box + "/.smk")
open(db, "rb").close()
sqlite3.connect(":memory:").close(); sqlite3.connect("file::memory:", uri=True).close()
sqlite3.connect(pathlib.Path(box, "mine.sqlite").as_uri() + "?mode=rw&cache=private", uri=True).close() if os.path.exists(box + "/mine.sqlite") else None
"""
PATCHED_AWAY = """
from smk.search import log_config, log_index
os.environ.update(SESSION_MASTER_PROJECT_DIR=live, SESSION_MASTER_DIR=live + "/state")
providers, projects = log_config.registry(), types.SimpleNamespace(state=box, folder=lambda key: box)
with mock.patch.object(providers, "load_config", return_value={}), mock.patch.object(providers, "project_registry", return_value=projects):
	assert log_config.current().db.startswith(box)
# the patches are gone: now the settings are those of the machine, and already making its folders may be refused
if not tried(log_config.reload):
	assert log_config.current().db == db, log_config.current().db
	assert tried(log_index.connect) and tried(shutil.rmtree, os.path.dirname(log_config.current().db), True)
print("[]")
"""
THREADS = """
import threading
inside, leave, real = threading.Event(), threading.Event(), os.path.realpath
def slow(path, *args, **named):
	if "pause" in str(path):
		inside.set(); leave.wait(20)
	return real(path, *args, **named)
with mock.patch.object(os.path, "realpath", slow):
	os.makedirs(os.path.join(box, "pause"))
	first = threading.Thread(target=lambda: open(os.path.join(box, "pause", "x"), "w").close()); first.start()
	assert inside.wait(20)
	print(json.dumps([] if tried(open, db, "ab") else ["a second thread"]))
	leave.set(); first.join()
"""
# a test of its own, or a plain process which imports the helper: each has its own box, a neighbour in the same temporary folder is foreign
SIBLING = """
import json, os, shutil, sqlite3, subprocess, sys, tempfile
sys.path.insert(0, sys.argv[1]); import kit
live = sys.argv[2]; db = os.path.join(live, ".smk", "db", "logs.sqlite")
def tried(what, *args):
	try:
		what(*args)
	except RuntimeError as e:
		return "TEST SANDBOX" in str(e)
	return False
boxes = [os.path.realpath(x) for x in os.environ["KIT_TEST_SANDBOX"].split(os.pathsep)]
child = subprocess.run([sys.executable, "-I", "-c", "import tempfile; print(tempfile.mkdtemp())"], capture_output=True, text=True).stdout.strip()
outside = [x for x in (tempfile.mkdtemp(), child) if not any(os.path.realpath(x).startswith(b + os.sep) for b in boxes)]
print(json.dumps([name for name, done in {"write": tried(open, db, "ab"), "rename": tried(os.rename, db, db + ".old"),
	"remove": tried(os.remove, db), "removal of the folder": tried(shutil.rmtree, live), "temporary files in the box": not outside}.items() if not done]))
"""
# a child which never calls the loader: the environment mark alone guards it
CHILD = """
import os, sqlite3, sys
%s
try:
	sqlite3.connect(sys.argv[2]).close()
except RuntimeError as e:
	print("refused" if "TEST SANDBOX" in str(e) else e)
else:
	print("allowed")
"""


def content(path):
	with open(path, "rb") as f:
		return hashlib.sha1(f.read()).hexdigest()


def link(target, name, folder=False):
	"""False where this account may not make links (Windows without the right)."""
	try:
		os.symlink(target, name, target_is_directory=folder)
	except OSError:
		if os.name != "nt":
			raise
		return False
	return True


class Sandbox(unittest.TestCase):
	def run_planted(self, code, **env):
		with tempfile.TemporaryDirectory() as folder:
			folder = os.path.realpath(folder)
			live, box = os.path.join(folder, "live"), os.path.join(folder, "box")
			files = [os.path.join(live, *x) for x in ((".smk", "db", "logs.sqlite"), (".smk", "db", "helper-embed.sqlite"), ("state", "master.json"))]
			for path in files:
				os.makedirs(os.path.dirname(path), exist_ok=True)
				with open(path, "wb") as f:
					f.write(b"live " * 50)
			os.makedirs(box)
			if link(live, os.path.join(box, "link"), True):
				link(files[0], os.path.join(box, "db-link.sqlite"))
				link(files[0], os.path.join(box, "plain-link"))
			tkit.write(os.path.join(box, "x"), "x")
			env = dict(os.environ, KIT_TEST_SANDBOX=box, KIT_TEST_LIVE=os.path.join(live, "state"), TMPDIR=box, TEMP=box, TMP=box, HOME=box, USERPROFILE=box, **env)
			run = subprocess.run([sys.executable, "-I", "-c", HEAD + code, tkit.kit_dir(), live, box], env=env, cwd=box, capture_output=True, text=True, timeout=300)
			left = [os.path.isfile(p) and content(p) == hashlib.sha1(b"live " * 50).hexdigest() for p in files]
			return run, left

	def test_every_way_to_a_file_of_the_machine_is_refused(self):
		run, left = self.run_planted(WAYS)
		self.assertEqual((run.returncode, run.stdout.strip(), left), (0, "[]", [True] * 3), run.stderr[-1500:])
		self.assertIn("outside the temporary folder of the test", run.stderr)

	def test_settings_which_are_patched_away(self):
		run, left = self.run_planted(PATCHED_AWAY)
		self.assertEqual((run.returncode, run.stdout.strip(), left), (0, "[]", [True] * 3), run.stderr[-1500:])
		self.assertIn("TEST SANDBOX", run.stderr)

	def test_the_check_of_one_thread_does_not_open_the_way_for_another(self):
		run, left = self.run_planted(THREADS)
		self.assertEqual((run.returncode, run.stdout.strip(), left), (0, "[]", [True] * 3), run.stderr[-1500:])

	def test_the_box_is_the_folder_of_this_test_alone(self):
		for runner_mark, as_file in ((False, False), (True, True)):
			with self.subTest(as_file=as_file), tempfile.TemporaryDirectory() as folder:
				folder = os.path.realpath(folder)
				live = os.path.join(folder, "live")
				db = os.path.join(live, ".smk", "db", "logs.sqlite")
				os.makedirs(os.path.dirname(db))
				tkit.write(db, "live")
				env = {k: v for k, v in os.environ.items() if not k.startswith("KIT_TEST_") and k != "SMK_TEST_SANDBOX"}
				env.update(TMPDIR=folder, TEMP=folder, TMP=folder, **({"KIT_TEST_SANDBOX": folder} if runner_mark else {}))
				script = os.path.join(folder, "test-probe.py")
				tkit.write(script, SIBLING)
				start = [script] if as_file else ["-c", SIBLING]
				run = subprocess.run([sys.executable, "-I", *start, tkit.TESTS, live], env=env, capture_output=True, text=True, timeout=300)
				self.assertEqual((run.returncode, run.stdout.strip()), (0, "[]"), run.stderr[-1500:])
				self.assertEqual(tkit.read(db), "live")

	def test_a_child_without_the_loader_is_watched(self):
		imports = "sys.path.insert(0, sys.argv[1]); from smk.search import log_index"
		for name, flags, first in (("plain child", [], ""), ("import of a module", ["-I"], imports)):
			with self.subTest(name), tempfile.TemporaryDirectory() as folder:
				box, db = os.path.join(folder, "box"), os.path.join(folder, "live.sqlite")
				os.makedirs(box)
				tkit.write(db, "")
				env = dict(os.environ, KIT_TEST_SANDBOX=box)
				run = subprocess.run([sys.executable, *flags, "-c", CHILD % first, tkit.kit_dir(), db], env=env, cwd=box, capture_output=True,
				                     text=True, timeout=300)
				self.assertEqual(run.stdout.strip(), "refused", run.stderr[-1500:])

	def test_without_the_mark_nothing_is_watched(self):
		run, _ = self.run_planted("print(getattr(sys, 'kit_test_sandbox', False))")
		self.assertEqual(run.stdout.strip(), "True", run.stderr)
		code = "import os, sys; os.environ.pop('KIT_TEST_SANDBOX'); sys.path.insert(0, sys.argv[1]); import kit_loader; kit_loader.install(); print(getattr(sys, 'kit_test_sandbox', False))"
		run = subprocess.run([sys.executable, "-I", "-c", code, tkit.kit_dir()], capture_output=True, text=True, timeout=300)
		self.assertEqual(run.stdout.strip(), "False", run.stderr)

	def test_this_process_is_watched(self):
		self.assertTrue(sys.kit_test_sandbox)
		self.assertFalse({"SESSION_MASTER_DIR", "SESSION_MASTER_PROJECT_DIR"} & set(os.environ))


if __name__ == "__main__":
	unittest.main()
