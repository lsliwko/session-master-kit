#!/usr/bin/env python3
"""Crash safety of the kit's state files: a writer killed between the temp-file write and the rename (ledger, process registry, master
lock, fence counter, inbox, stop-chain) leaves the old file intact and the next command works; a truncated last JSONL line (ledger,
inbox) loses no earlier entry, warns once, and never swallows the next entry; a zero-length or garbage master.json is moved aside by
`claim`. Everything runs in a temp project and temp state folder. Usage: python3 -I test-kit-crash-safety.py [KIT_ROOT]"""
import atexit
import glob, json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitcrash-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
MASTER = os.path.join(PROJ, "session-master-kit", "master.py")
LEDGER = os.path.join(PROJ, "ledger.jsonl")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8", MASTER_LEDGER_FILE=LEDGER, MASTER_QUESTIONS_FILE=os.path.join(PROJ, "q.md"),
           MASTER_NO_INBOX_HINT="1")
ENV.pop("MASTER_TASKS_FILE", None)
ENV.pop("MASTER_NO_PLUGINS", None)
HEADER = "import importlib.util,sys,os,json,time\nspec=importlib.util.spec_from_file_location('m',%r)\nM=importlib.util.module_from_spec(spec);sys.modules['m']=M;spec.loader.exec_module(M)\n" % MASTER
# the writer dies at os.replace: the temp file is complete, the target not yet replaced (a power cut / SIGKILL at the worst moment)
DIE = "_r=os.replace\ndef _die(a,b):\n    os._exit(137)\nos.replace=_die\n"
# the project ledger is appended in place (smk.ledger.database: open O_APPEND, write, flush, close, then the database commit), not
# replaced: the writer dies when it opens the ledger to append (no byte written), or when it closes it (the line is in the file and
# flushed, the database commit not done: the worst moment of that design)
APPEND = "died at the ledger append"
_APPEND_HOOK = ("os.replace=_r\n_o,_c,_fds=os.open,os.close,set()\n"
                "def _is_append(p,f):\n    return bool(f & os.O_APPEND) and os.path.abspath(p) == os.path.abspath(os.environ['MASTER_LEDGER_FILE'])\n"
                "def _die_now():\n    print(%r, file=sys.stderr, flush=True)\n    os._exit(137)\n" % APPEND)
DIE_AT_APPEND = _APPEND_HOOK + ("def _open(p,f,*a,**k):\n    _die_now() if _is_append(p,f) else None\n    return _o(p,f,*a,**k)\n"
                                "os.open=_open\n")
DIE_AFTER_APPEND = _APPEND_HOOK + ("def _open(p,f,*a,**k):\n    fd=_o(p,f,*a,**k)\n    _fds.add(fd) if _is_append(p,f) else None\n    return fd\n"
                                   "def _close(fd):\n    _c(fd)\n    _die_now() if fd in _fds else None\n"
                                   "os.open,os.close=_open,_close\n")


def cli(*args, env=None, stdin=None):
	"""Run master.py ARGS in the temp project; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
	                   env=env or ENV, cwd=PROJ, timeout=120)
	return r.returncode, r.stdout, r.stderr


def crash(code):
	"""Run CODE in a process that loads master.py and dies (exit 137, no cleanup) at the first os.replace; return its exit code."""
	r = subprocess.run([sys.executable, "-I", "-c", HEADER + DIE + code], env=ENV, cwd=PROJ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
	                   timeout=120)
	assert r.returncode == 137, "the writer did not reach os.replace: %s %s" % (r.returncode, r.stderr[-400:])
	assert APPEND in r.stderr or APPEND not in code, "the writer died before the ledger append: " + r.stderr[-400:]
	return r.returncode


def rb(path):
	"""Return the bytes of PATH."""
	with open(path, "rb") as f:
		return f.read()


def wb(path, data):
	"""Overwrite PATH with DATA (bytes)."""
	with open(path, "wb") as f:
		f.write(data)


def jload(path):
	"""Return the parsed JSON file PATH."""
	with open(path, encoding="utf-8") as f:
		return json.load(f)


def ledger_ids():
	"""Question IDs in command order."""
	return [e["id"] for e in lf.facts(LEDGER) if e["kind"] == "q" and e["event"] == "add"]


class CrashSafety(unittest.TestCase):
	"""State files survive a writer that dies mid-write and a truncated last line."""

	def setUp(self):
		"""Fresh state folder and ledger for every test."""
		shutil.rmtree(STATE, ignore_errors=True)
		for p in glob.glob(LEDGER + "*") + glob.glob(os.path.join(PROJ, "q.md*")):
			os.unlink(p)
		os.makedirs(STATE)

	def test_ledger_crash_before_rename(self):
		"""A q-add killed before its line reaches the file leaves the ledger byte-identical and the next q-add gets the next id; one
		killed after the line is in the file but before the database commit has saved it, and the next q-add imports it."""
		for i in range(3):
			self.assertEqual(cli("q-add", "--title", "c%d" % i, "question %d" % i)[0], 0)
		before = rb(LEDGER)
		crash(DIE_AT_APPEND + "M.q_add('lost question', title='lost')\n")
		self.assertEqual(rb(LEDGER), before, "ledger changed by a writer killed before its append")
		rc, out, err = cli("q-add", "--title", "next", "after the crash")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)
		self.assertEqual(ledger_ids(), [1, 2, 3, 4])
		before = rb(LEDGER)
		crash(DIE_AFTER_APPEND + "M.q_add('saved question', title='saved')\n")
		lines = rb(LEDGER).splitlines(keepends=True)
		self.assertEqual(b"".join(lines[:-1]), before, "an earlier entry changed")
		self.assertEqual(json.loads(lines[-1])["n"], len(lines), "the appended line is not the next whole revision")
		rc, out, err = cli("q-add", "--title", "after", "after the second crash")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)
		self.assertEqual(ledger_ids(), [1, 2, 3, 4, 5, 6])
		rc, out, err = cli("q-list")
		self.assertEqual(rc, 0, err)
		self.assertIn("saved question", out + rb(os.path.join(PROJ, "q.md")).decode("utf-8"), "the saved line was not imported")

	def test_question_waits_survive_first_rename(self):
		"""Interrupt q-add immediately after its first ledger write. All task waits must already be present."""
		lf.append(LEDGER, *(dict(kind="t", id=n, event="add", title=f"Task {n}") for n in (7, 8)))
		crash(DIE_AFTER_APPEND + 'M.q_add("Choose", title="Decision", prov={"blocks": [7, 8]})\n')
		self.assertEqual(len(rb(LEDGER).splitlines()), 3)
		rows = lf.facts(LEDGER)
		question = next(e for e in rows if e["kind"] == "q" and e["event"] == "add")
		self.assertEqual([(e["id"], e["q"], e["action"], e["reason"]) for e in rows if e["kind"] == "t" and e["event"] == "wait"],
		                 [(n, question["id"], "start", "question") for n in (7, 8)])

	def test_ledger_truncated_last_line(self):
		"""A saved last revision cut short on disk is completed from the database; a cut-off line that was never saved is left out by
		readers (one notice) and moved aside by the next writer. Every earlier entry stays and the next entry is not swallowed."""
		for i in range(3):
			self.assertEqual(cli("q-add", "--title", "c%d" % i, "question %d" % i)[0], 0)
		data = rb(LEDGER)
		cut = data[:-25]	# last event cut inside its JSON, no trailing newline
		self.assertFalse(cut.endswith(b"\n"))
		wb(LEDGER, cut)
		rc, out, err = cli("q-add", "--title", "after", "after the cut")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)
		self.assertIn("cut short; completed it from the database", err)
		self.assertTrue(rb(LEDGER).startswith(data), "the saved event was not completed")
		self.assertEqual(ledger_ids(), [1, 2, 3, 4])
		rc, out, err = cli("q-list")
		self.assertEqual(rc, 0, err)
		self.assertIn("after the cut", out + rb(os.path.join(PROJ, "q.md")).decode("utf-8"), "the entry after the cut was swallowed")
		whole = rb(LEDGER)
		torn = b'{"v":2,"n":%d,"by":"master","pro' % (len(whole.splitlines()) + 1)	# a write cut off before its line end: never saved
		wb(LEDGER, whole + torn)
		rc, out, err = cli("q-list")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)
		self.assertEqual(err.count("has no line end and is no whole revision"), 1, err)
		self.assertEqual(rb(LEDGER), whole + torn, "a read command changed the ledger")
		rc, out, err = cli("q-add", "--title", "later", "after the torn write")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)
		self.assertTrue(rb(LEDGER).startswith(whole), "an earlier entry changed")
		moved = glob.glob(os.path.join(STATE, "ledger-store", "*.sqlite.cut-*"))
		self.assertEqual([rb(p) for p in moved], [torn], "the torn line was not kept aside")
		self.assertEqual(ledger_ids(), [1, 2, 3, 4, 5])

	def test_process_registry_crash_and_garbage(self):
		"""procs.json: a writer killed before the rename keeps the old registry; a garbage registry is backed up once and the next write works."""
		procs = os.path.join(STATE, "procs.json")
		subprocess.run([sys.executable, "-I", "-c", HEADER + "M.write_procs([{'pid': 1, 'what': 'old'}])\n"], env=ENV, check=True)
		before = rb(procs)
		crash("M.write_procs([{'pid': 2, 'what': 'new'}])\n")
		self.assertEqual(rb(procs), before)
		self.assertTrue(glob.glob(procs + ".tmp.*"), "no leftover temp file: the crash was not simulated at the right place")
		wb(procs, b'[{"pid": 1, "wha')
		rc, out, err = cli("procs")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)
		out = subprocess.run([sys.executable, "-I", "-c", HEADER + "M.write_procs([{'pid': 3, 'what': 'fresh'}])\nprint(M.read_procs())"], env=ENV,
		                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
		self.assertEqual(out.returncode, 0, out.stderr)
		self.assertIn("fresh", out.stdout)
		self.assertTrue(glob.glob(procs + ".corrupt-*"), "garbage registry not backed up")

	def test_server_record_crash(self):
		"""A writer of the server record killed before the rename keeps the old record, and its temp file has the name that the
		maintenance removes."""
		record = os.path.join(STATE, "server.json")
		code = "from smk.session import server_client as S\nS.write_record(%r, {'port': %d})\n"
		subprocess.run([sys.executable, "-I", "-c", HEADER + code % (STATE, 1)], env=ENV, check=True)
		before = rb(record)
		crash(code % (STATE, 2))
		self.assertEqual(rb(record), before)
		left = glob.glob(record + ".tmp.*")
		self.assertEqual(len(left), 1, os.listdir(STATE))
		from_maintenance = "from smk.base import side_files\nprint(side_files.clean_temps(%r, time.time() + 61))\n" % STATE
		subprocess.run([sys.executable, "-I", "-c", HEADER + from_maintenance], env=ENV, check=True, stdout=subprocess.DEVNULL)
		self.assertEqual(glob.glob(record + ".*tmp*"), [])

	def test_hook_conf_crash(self):
		"""A server killed while it writes the hook launchers' config, which holds the key, leaves a temp file that the
		maintenance removes."""
		conf = os.path.join(STATE, "server.curl")
		code = "from smk.dashboard import hook_api, shared\nshared.M = M\nhook_api.publish(%d)\n"
		subprocess.run([sys.executable, "-I", "-c", HEADER + code % 1], env=ENV, cwd=PROJ, check=True)
		before = rb(conf)
		crash(code % 2)
		self.assertEqual(rb(conf), before)
		left = glob.glob(conf + ".*tmp*")
		self.assertEqual(len(left), 1, os.listdir(STATE))
		if os.name == "posix":
			self.assertEqual(os.stat(left[0]).st_mode & 0o777, 0o600)
		from_maintenance = "from smk.base import side_files\nprint(side_files.clean_temps(%r, time.time() + 61))\n" % STATE
		subprocess.run([sys.executable, "-I", "-c", HEADER + from_maintenance], env=ENV, check=True, stdout=subprocess.DEVNULL)
		self.assertEqual(glob.glob(conf + ".*tmp*"), [])

	def test_inbox_truncated_last_line(self):
		"""An inbox whose last post is cut (no newline): earlier posts stay, a placeholder + one warning appear, and the next post is not merged into the cut line."""
		for i in range(3):
			self.assertEqual(cli("post", "--from", "tester", "post number %d" % i)[0], 0)
		inbox = os.path.join(STATE, "master-inbox.jsonl")
		data = rb(inbox)
		wb(inbox, data[:-20])
		rc, out, err = cli("inbox", "--full")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)
		self.assertIn("post number 0", out)
		self.assertIn("post number 1", out)
		self.assertEqual(err.count("WARNING: inbox line 3"), 1, err)
		rc, out, err = cli("post", "--from", "tester", "post after the cut")
		self.assertEqual(rc, 0, err)
		rc, out, err = cli("inbox", "--full")
		self.assertIn("post after the cut", out, "the post after the cut line was swallowed:\n" + out)

	def test_master_lock_crash_and_garbage(self):
		"""master.json: a claim killed before the rename keeps the old lock; zero-length and garbage locks are moved aside by claim, fence stays monotonic."""
		self.assertEqual(cli("claim", "m1")[0], 0)
		lock = os.path.join(STATE, "master.json")
		fence1 = jload(lock)["fence_token"]
		before = rb(lock)
		crash("M.claim('m2')\n")
		self.assertEqual(rb(lock), before, "lock changed by a claim that never renamed")
		for junk in (b"", b"\x00\xff{{{", b'{"name": "x", "pid"'):
			wb(lock, junk)
			rc, out, err = cli("claim", "m3")
			self.assertEqual(rc, 0, err)
			self.assertIn("MASTER = m3", out)
			self.assertTrue(glob.glob(lock + ".corrupt-*"), "unreadable lock not moved aside")
			for b in glob.glob(lock + ".corrupt-*"):
				os.unlink(b)
			self.assertGreater(jload(lock)["fence_token"], fence1, "fence token went backwards after a corrupt lock")
			fence1 = jload(lock)["fence_token"]

	def test_fence_counter_garbage(self):
		"""A garbage fence counter file does not lower the fence token of a readable lock."""
		self.assertEqual(cli("claim", "m1")[0], 0)
		lock = os.path.join(STATE, "master.json")
		first = jload(lock)["fence_token"]
		for fn in glob.glob(os.path.join(STATE, "*fence*")):
			wb(fn, b"\xff\xfegarbage")
		rc, out, err = cli("claim", "m1")
		self.assertEqual(rc, 0, err)
		self.assertGreater(jload(lock)["fence_token"], first)

	def test_stop_chain_crash(self):
		"""stop-hook: a garbage or cut stop-chain.json never blocks the stop forever and never raises."""
		chain = os.path.join(STATE, "stop-chain.json")
		wb(chain, b'{"lines": ["a", "b')
		rc, out, err = cli("stop-hook", stdin=json.dumps({"stop_hook_active": True}))
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)


if __name__ == "__main__":
	unittest.main(verbosity=2)
