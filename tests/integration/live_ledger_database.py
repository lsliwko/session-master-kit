#!/usr/bin/env python3
"""Ledger database under kill -9 and concurrent writers and readers.

Writers are child processes that load the kit like a command and publish revisions under the ledger lock; each confirmed write
prints one line. The parent kills them at random moments. Afterwards every confirmed revision must be in the text ledger and the
database must hold the same state as a restore of the file (also after a rebuild). LEDGER_DB_WRITES sets the number of writes.
"""
import atexit
from contextlib import closing
import glob
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitldb-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
WRITES = int(os.environ.get("LEDGER_DB_WRITES", "1000"))
WRITER = r'''
import sys
kit, tag, start, stop, seal = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
sys.path.insert(0, kit)
import master
path = master.ledger_path()
from smk.ledger import revisions as R, store
R.SEGMENT_BYTES = seal
for i in range(start, stop):
	ts = store.ts_now()
	put = {f"R:{tag}-{i}": dict(project_id="home", agent=tag, note=str(i)),
	       f"Q{tag}": dict(project_id="home", title=tag, starter="master", turn="author", last=i + 1, revision=i + 1),
	       f"Q{tag}/{i + 1}": dict(project_id="home", ts=ts, order=[1, 0], side="master", turn="reply", revision=i + 1, text=f"turn {i}")}
	row = store._with_ledger_lock(lambda: R.publish(path, by="w" + tag, project="home", ts=ts, op="test", put=put))
	print("saved", row["n"], tag, i, flush=True)
'''
READER = r'''
import os, sys
kit, stop = sys.argv[1], sys.argv[2]
sys.path.insert(0, kit)
import master
path = master.ledger_path()
from smk.ledger import revisions as R
last = reads = 0
while not os.path.exists(stop):
	state = R.load(path, fresh=reads % 2 == 1)
	assert state.n >= last, (state.n, last)
	last = state.n
	reads += 1
print("read", reads, last, flush=True)
'''


class Project:
	"""A private project with a copy of the kit, its ledger file and its state dir."""

	def __init__(self, name):
		"""Copy the kit and set up the environment of the writers."""
		self.proj = os.path.join(TMP, name)
		self.state = os.path.join(TMP, name + "-state")
		os.makedirs(os.path.join(self.proj, ".claude"))
		os.makedirs(self.state)
		self.kit = os.path.join(self.proj, "session-master-kit")
		tkit.copy_kit(self.kit, tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
		self.ledger = os.path.join(self.proj, "ledger.jsonl")
		self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=self.state, SESSION_MASTER_PROJECT_DIR=self.proj,
		                SESSION_MASTER_DIR=self.state, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		                PYTHONIOENCODING="utf-8", MASTER_LEDGER_FILE=self.ledger, MASTER_QUESTIONS_FILE=os.path.join(self.proj, "q.md"),
		                MASTER_TASKS_FILE=os.path.join(self.proj, "t.md"), MASTER_NO_INBOX_HINT="1", MASTER_NO_PLUGINS="1")

	def writer(self, tag, start, stop, seal=20000):
		"""Start one writer child; its stdout lines are the confirmed writes."""
		return subprocess.Popen([sys.executable, "-I", "-c", WRITER, self.kit, tag, str(start), str(stop), str(seal)], cwd=self.proj,
		                        env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

	def reader(self, stop):
		"""Start one reader child that loads the ledger until the file STOP exists."""
		return subprocess.Popen([sys.executable, "-I", "-c", READER, self.kit, stop], cwd=self.proj, env=self.env,
		                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

	def databases(self):
		"""Paths of the databases of this project."""
		return glob.glob(os.path.join(self.state, "**", "ledger-store", "*.sqlite"), recursive=True)

	def check(self, test, confirmed):
		"""Every confirmed write is in the file once; database, file restore and a rebuild agree (key order included)."""
		sys.path.insert(0, self.kit)
		try:
			from smk.ledger import database, revisions as R
		finally:
			sys.path.pop(0)
		rows = list(R.history(self.ledger))
		test.assertEqual([r["n"] for r in rows], list(range(1, len(rows) + 1)))
		where = {}
		for r in rows:
			for key in r["put"]:
				if key.startswith("R:"):
					where.setdefault(key, []).append(r["n"])
		for n, key in confirmed:
			test.assertEqual(where.get("R:" + key.replace("/", "-")), [n], key)
		archives, data = R._parts(self.ledger)
		file_state = R._restore(archives, data)
		db, = self.databases()
		with closing(database._connect(db, readonly=True)) as con:
			test.assertEqual(database._meta(con)["mark"]["end"], file_state.n)
			db_doc = _doc(database._state(con))
		test.assertEqual(db_doc, _doc(file_state))
		other = os.path.join(TMP, "rebuilt-%d.sqlite" % random.randrange(1 << 30))
		database.rebuild(self.ledger, other)
		with closing(database._connect(other, readonly=True)) as con:
			test.assertEqual(_doc(database._state(con)), db_doc)
		return len(rows)


def _doc(state):
	"""Everything a reader sees of a state, key order included."""
	return state.n, list(state.values.items()), dict(state.versions), dict(state.next_ids)


def _collect(proc, into):
	"""Read the confirmed writes of PROC until it ends."""
	for line in proc.stdout:
		parts = line.split()
		if parts[:1] == ["saved"]:
			into.append((int(parts[1]), "%s/%s" % (parts[2], parts[3])))


def _file_events(path):
	"""Number of whole revision lines in the text ledger (sealed segments plus the active file)."""
	n = sum(int(Path(p).name.split("-")[1]) - int(Path(p).name.split("-")[0]) + 1 for p in glob.glob(path + ".history/*.jsonl"))
	try:
		data = Path(path).read_bytes()
	except FileNotFoundError:
		return n
	return n + data.count(b"\n")


class LedgerDatabase(unittest.TestCase):
	"""Kill -9 and concurrent writers and readers."""

	def test_kill_9_loses_no_confirmed_write(self):
		"""WRITES writes, the writer killed at random moments; then one clean writer; no confirmed write is lost."""
		p = Project("kill")
		rnd = random.Random(int(os.environ.get("LEDGER_DB_SEED", "1344")))
		confirmed, kills, behind, index = [], 0, 0, 0
		while index < WRITES:
			got = []
			proc = p.writer("1", index, WRITES)
			reader = threading.Thread(target=_collect, args=(proc, got))
			reader.start()
			time.sleep(rnd.uniform(0.08, 0.3))	# start-up takes about 0.1 s, one write a few ms
			killed = proc.poll() is None
			if killed:
				proc.kill()
				kills += 1
			proc.wait()
			reader.join()
			err = proc.stderr.read()
			proc.stdout.close()
			proc.stderr.close()
			if not killed:
				self.assertEqual((proc.returncode, "Traceback" in err), (0, False), err[-800:])
			confirmed += got
			# the write in flight at the kill may or may not be in the ledger: its key is never used again
			index = (int(got[-1][1].split("/")[1]) + 1 if got else index) + 1
			behind += self._behind(p)
		final = p.writer("1", WRITES, WRITES + 1)
		out, err = final.communicate(timeout=1500)
		self.assertEqual(final.returncode, 0, err[-800:])
		confirmed += [(int(l.split()[1]), "1/%s" % l.split()[3]) for l in out.splitlines() if l.startswith("saved")]
		total = p.check(self, confirmed)
		cut = len(glob.glob(os.path.join(p.state, "**", "ledger-store", "*.cut-*"), recursive=True))
		print("kill -9: %d writes confirmed, %d revisions in the file, %d kills, %d left a file event the database lacked, "
		      "%d left a cut last line" % (len(confirmed), total, kills, behind, cut), file=sys.stderr)
		self.assertGreaterEqual(kills, min(10, WRITES // 50))

	def _behind(self, p):
		"""1 when the file holds an event after the last one of the database (a kill between the two steps)."""
		import sqlite3
		found = p.databases()
		if not found:
			return 0
		with closing(sqlite3.connect(found[0])) as con:
			top = con.execute("SELECT COALESCE(MAX(n), 0) FROM events").fetchone()[0]
		return int(_file_events(p.ledger) > top)

	def test_concurrent_writers_and_readers(self):
		"""Four writers and two readers at once: all writes kept once, readers never fail or go back, same state everywhere."""
		p = Project("concurrent")
		count = max(20, WRITES // 5)
		stop = os.path.join(TMP, "stop-readers")
		readers = [p.reader(stop) for _ in range(2)]
		procs = [p.writer(str(w), 0, count, seal=30000) for w in (1, 2, 3, 4)]
		got = [[] for _ in procs]
		threads = [threading.Thread(target=_collect, args=(proc, into)) for proc, into in zip(procs, got)]
		for t in threads:
			t.start()
		for proc in procs:
			proc.wait(timeout=4500)
		for t in threads:
			t.join()
		Path(stop).touch()
		for proc in procs + readers:
			out, err = proc.communicate(timeout=1500)
			self.assertEqual((proc.returncode, "Traceback" in err), (0, False), err[-800:])
		confirmed = [c for g in got for c in g]
		self.assertEqual(len(confirmed), 4 * count)
		self.assertEqual(p.check(self, confirmed), 4 * count)


if __name__ == "__main__":
	unittest.main(verbosity=2)
