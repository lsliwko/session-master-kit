#!/usr/bin/env python3
"""T63 lease guard rechecks, backoff, concurrent ledger writes and file claims. Timed contenders run in live-lock-lease.
Usage: python3 -I test-kit-lock-lease.py [KIT_ROOT]"""
import atexit
import shutil
import importlib.util, json, os, signal, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
MASTER = tkit.kit_path("master", root=ROOT)
TMP = tempfile.mkdtemp(prefix="kitlease-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
ENV = dict(os.environ, CLAUDE_MASTER_DIR=os.path.join(TMP, "state"), CLAUDE_PROJECT_DIR=TMP, MASTER_NO_CAFFEINE="1")
HEADER = "import importlib.util,sys,os,json,time\nspec=importlib.util.spec_from_file_location('m',%r)\nM=importlib.util.module_from_spec(spec);sys.modules['m']=M;spec.loader.exec_module(M)\n" % MASTER
WIN = sys.platform.startswith("win")


def py(code, *args, **kw):
	"""Start a Python process that runs CODE after the lease helpers header."""
	return subprocess.Popen([sys.executable, "-I", "-c", HEADER + code, *args], env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)


M = tkit.load_path("lease_master", MASTER, register=True)


class Lease(unittest.TestCase):
	"""Lease locks under contention: no lost writes, dead holders reclaimed after the TTL, live or unknown holders kept."""

	def path(self, name):
		"""Return the lease file path for NAME."""
		return os.path.join(TMP, name + ".lease")

	def test_ledger_writes_parallel(self):
		"""Check: ledger writes parallel."""
		proj = os.path.join(TMP, "ledgerproj")
		os.makedirs(os.path.join(proj, ".claude"))
		import shutil
		tkit.copy_kit(os.path.join(proj, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
		env = dict(ENV, CLAUDE_PROJECT_DIR=proj, CLAUDE_MASTER_DIR=os.path.join(proj, "st"), MASTER_LEDGER_FILE=os.path.join(proj, "ledger.jsonl"),
		           MASTER_QUESTIONS_FILE=os.path.join(proj, "q.md"))
		env.pop("MASTER_TASKS_FILE", None)	# kit.sh exports an existing tasks file = legacy (non-ledger) mode
		ps = [subprocess.Popen([sys.executable, "-I", os.path.join(proj, "session-master-kit/master.py"), "q-add", "--title", "c%d" % i, "q%d" % i],
		                       env=env, cwd=proj, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(10)]
		for p in ps:
			out, err = p.communicate(timeout=600)
			self.assertEqual(p.returncode, 0, out + err)
			self.assertNotIn("Traceback", err)
		ids = sorted(e["id"] for e in lf.facts(env["MASTER_LEDGER_FILE"]) if e["event"] == "add")
		self.assertEqual(ids, list(range(1, 11)))

	def test_confirmed_death_rechecked_under_guard(self):
		"""Check: confirmed death rechecked under guard."""
		lp = self.path("recheck")
		json.dump({"pid": 999999, "lstart": "gone", "heartbeat": 1, "ttl": 1, "token": "old", "holder": "dead"}, open(lp, "w"))
		self.assertEqual(M.lease_state(lp), "stale")
		real = M.lease_state
		calls = []
		def flaky(path, ttl=None, now=None):	# first check says stale; the holder heartbeats before the guarded recheck
			"""Fake staleness check: first call reports stale, then the holder heartbeats."""
			calls.append(1)
			if len(calls) == 2:
				json.dump({"pid": os.getpid(), "lstart": M.proc_start_time(os.getpid()), "heartbeat": time.time(), "ttl": 30, "token": "new", "holder": "revived"}, open(lp, "w"))
			return real(path, ttl, now)
		M.lease_state = flaky
		try:
			with self.assertRaises(TimeoutError):
				M.lease_acquire(lp, 1, "thief", timeout=0.5)
		finally:
			M.lease_state = real
		self.assertEqual(json.load(open(lp))["holder"], "revived")

	def test_backoff_bounded_and_jittered(self):
		"""Check: backoff bounded and jittered."""
		vals = [M._backoff(a, 0.02, 0.5) for a in range(40)]
		self.assertTrue(all(0.01 <= v <= 0.5 for v in vals))
		self.assertGreater(len({round(M._backoff(5), 6) for _ in range(20)}), 1)


class ShortLocks(unittest.TestCase):
	"""What runs under the shared locks: no lookup that can be done before, one process lookup per process, and no claim lost to a blind lookup."""

	def test_file_claim_renewal(self):
		"""Use the PID when a session ID is unavailable and preserve each renewed claim's identity."""
		from smk.session import file_locks
		locks = {"one": {"owner": "job", "pid": 10, "session_id": "a"}, "two": {"owner": "job", "pid": 10}}
		with patch.object(file_locks, "read_file_locks") as read, patch.object(file_locks, "write_file_locks") as write, \
				patch.object(file_locks, "norm_lock_path", side_effect=str), patch.object(file_locks.home, "PROJECTS", None):
			for path, pid, sid in (("one", 20, ""), ("two", 20, ""), ("two", 20, "a"), ("one", 10, "b")):
				read.return_value = locks.copy()
				with self.subTest(path=path, pid=pid, sid=sid), self.assertRaisesRegex(file_locks.KitError, "file lock conflict"):
					file_locks._lock_files_locked("job", ["free", path], pid, sid)
			write.assert_not_called()
			read.return_value = locks
			file_locks._lock_files_locked("job", ["one", "two"], 10, "")
			self.assertEqual(locks["one"]["session_id"], "a")
			self.assertNotIn("session_id", locks["two"])
			file_locks._lock_files_locked("job", ["two"], 10, "b")
			self.assertEqual(locks["two"]["session_id"], "b")
			file_locks._lock_files_locked("job", ["one"], 20, "a")
			self.assertEqual(locks["one"]["pid"], 20)

	def run_code(self, name, code):
		"""Run CODE in a child process with its own state folder; return its last output line as JSON."""
		state = os.path.join(TMP, name)
		os.makedirs(state)
		env = dict(ENV, CLAUDE_MASTER_DIR=state, SESSION_MASTER_DIR=state, SESSION_MASTER_PID=str(os.getpid()), MASTER_NO_STATS="1",
		           SESSION_MASTER_NO_TASK_LOOP="1", MASTER_LEDGER_FILE=os.path.join(state, "ledger.jsonl"),
		           MASTER_TASKS_FILE=os.path.join(state, "tasks.md"), MASTER_QUESTIONS_FILE=os.path.join(state, "questions.md"))
		r = subprocess.run([sys.executable, "-I", "-c", HEADER + code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=600)
		self.assertEqual(r.returncode, 0, r.stderr)
		return json.loads(r.stdout.strip().splitlines()[-1])

	def test_session_lookups_run_before_the_locks(self):
		"""The session, its ids and the tasks of a job name are looked up while the state guard is free and no claim transaction is open."""
		seen = self.run_code("lookups", """
seen=[]
def probe(name):
    real=getattr(M,name)
    def run(*a,**k):
        with open(M.GUARD,'a+') as f:
            seen.append([name, M.lock_try(f) and not M._FILE_LOCKS_HELD.get()])
        return real(*a,**k)
    setattr(M,name,run)
os.makedirs(M.STATE,exist_ok=True)
for n in ('session_pid','session_ids','infer_tasks'): probe(n)
import smk.install.master_hooks as H
H.refresh=lambda fields: None   # a claim writes the hook settings of the project that owns the kit: here the tree under test
M.claim('boss')
M._submod('ledger').t_add('text','title')
M.agent_add('boss','t1-job','what','s.md')
M.proc_add('boss',os.getpid(),'what')
M.post('boss','text')
M.ack(1)
M.lock_files('own',['a.txt'])
M.unlock_files('own')
print(json.dumps(seen))
""")
		self.assertEqual([s for s in seen if not s[1]], [])
		self.assertEqual({s[0] for s in seen}, {"session_pid", "session_ids", "infer_tasks"})

	def test_one_lookup_for_many_entries(self):
		"""Fifty claims of one process cost one process lookup; fifty registry entries one read of the process table."""
		self.assertEqual(self.run_code("count", """
me=os.getppid()
M.write_file_locks({'f%d'%i:{'owner':'o','pid':me,'since':'x'} for i in range(50)})
M.write_procs([{'pid':me,'lstart':M.proc_start_time(me),'owner':'old','what':'w'} for i in range(50)])
n=[0,0]
row,rows=M.PC.process_row,M.proc_rows
def one(pid): n[0]+=1; return row(pid)
def table(): n[1]+=1; return rows()
M.PC.process_row,M.proc_rows=one,table
kept=len(M.read_file_locks()); a=list(n)
live=len(M.adopt('new')); b=list(n)
print(json.dumps([kept,a,live,b]))
"""), [50, [1, 0], 50, [1, 1]])

	def test_claims_survive_an_unreadable_process_table(self):
		"""A host that may not list processes drops only the claims of processes that are proven gone."""
		self.assertEqual(self.run_code("blind", """
import subprocess
gone=subprocess.Popen([sys.executable,'-I','-c','pass']); gone.wait(); pid=gone.pid; del gone
M.write_file_locks({'live.txt':{'owner':'a','pid':os.getppid(),'since':'x'},'dead.txt':{'owner':'b','pid':pid,'since':'x'}})
M.PC.process_row=lambda p: None
first=sorted(M.read_file_locks())
print(json.dumps([first,sorted(M.read_file_locks(prune=False))]))
"""), [["live.txt"], ["live.txt"]])

	def test_claims_of_an_older_kit_move_into_the_database(self):
		"""The old claims file is read at once; the first write moves it into the database, where a claim of the same path wins."""
		self.assertEqual(self.run_code("moved", """
me=os.getppid()
M.lock_files('new',['both.txt'])
M._write_state_json(M.FILE_LOCKS,{p:{'owner':'old','pid':me,'since':'x'} for p in ('both.txt','old.txt')})
def owners(): return {k:v['owner'] for k,v in M.read_file_locks(prune=False).items()}
before=owners(); there=os.path.exists(M.FILE_LOCKS)
M.unlock_files('nobody')
print(json.dumps([before,owners(),there,os.path.exists(M.FILE_LOCKS)]))
"""), [{"both.txt": "new", "old.txt": "old"}] * 2 + [True, False])

	def test_a_claim_of_an_older_kit_saved_meanwhile_is_met_and_kept(self):
		"""An older kit saves its claim of X after the look for its file and before the claims are compared: a refusal, twice."""
		self.assertEqual(self.run_code("late", """
from smk.session import file_locks
L=M._submod('ledger'); real=L.claims_transaction
def late(*a):
    M._write_state_json(M.FILE_LOCKS,{'x':{'owner':'old','pid':os.getppid(),'since':'x'}})
    L.claims_transaction=real
    return real(*a)
M.lock_files('own',['y'])
L.claims_transaction=late
said=[]
for _ in range(2):
    try: M.lock_files('new',['x']); said.append('locked')
    except M.KitError as ex: said.append('held by old' in str(ex))
    said.append(os.path.exists(M.FILE_LOCKS))
print(json.dumps([said,{k:v['owner'] for k,v in M.read_file_locks(prune=False).items()}]))
"""), [[True, True, True, True], {"x": "old", "y": "own"}])

	def test_a_read_leaves_the_file_of_an_older_kit(self):
		"""Its writer may still hold its lock: a read, also one that drops ended claims, changes only the database."""
		self.assertEqual(self.run_code("readonly", """
import subprocess
gone=subprocess.Popen([sys.executable,'-I','-c','pass']); gone.wait()
M.write_file_locks({'dead.txt':{'owner':'b','pid':gone.pid,'lstart':'x','since':'x'},'own.txt':{'owner':'own','pid':os.getppid(),'since':'x'}})
M._write_state_json(M.FILE_LOCKS,{'old.txt':{'owner':'old','pid':os.getppid(),'since':'x'},'over.txt':{'owner':'c','pid':gone.pid,'lstart':'x','since':'x'}})
before=open(M.FILE_LOCKS).read()
seen=[sorted(M.read_file_locks()) for _ in range(2)]
print(json.dumps([seen,sorted(M._submod('ledger').file_claims()),open(M.FILE_LOCKS).read()==before]))
"""), [[["old.txt", "own.txt"]] * 2, ["own.txt"], True])

	def test_an_old_file_that_cannot_be_read_is_no_empty_one(self):
		"""A disk error while the old claims file is read refuses and leaves it there; a damaged one counts as empty and a copy of it is kept."""
		self.assertEqual(self.run_code("unreadable", """
from unittest import mock
sf=M.PC.state_files()
M._write_state_json(M.FILE_LOCKS,{'old.txt':{'owner':'old','pid':os.getppid(),'since':'x'}})
load=sf.load_json
with mock.patch.object(sf,'load_json',lambda p,*a: ('unreadable',None,'planted') if str(p)==M.FILE_LOCKS else load(p,*a)):
    said=[]
    for do in (M.read_file_locks, lambda: M.lock_files('new',['b.txt'])):
        try: do(); said.append('done')
        except M.KitError as ex: said.append('planted' in str(ex))
seen=sorted(M.read_file_locks())
with open(M.FILE_LOCKS,'w') as f: f.write('{"cut')
after=sorted(M.read_file_locks())
kept=[n for n in os.listdir(M.STATE) if n.startswith('file-locks.json.corrupt-')]
print(json.dumps([said,seen,after,len(kept)]))
"""), [[True, True], ["old.txt"], [], 1])

	def test_claims_that_cannot_be_read_are_not_an_empty_list(self):
		"""The database is locked or gives a read error, with and without an old claims file: a refusal, and the claims are there afterwards."""
		self.assertEqual(self.run_code("unknown", """
import sqlite3
from unittest import mock
from smk.session import file_locks, locking
L=M._submod('ledger')
from smk.ledger import database, store
locking.LOCK_WAIT=0; database.BUSY_MS=1
M.lock_files('own',['a.txt'])
db=store._database_for(L.ledger_path())
def failing(con):
    ex=sqlite3.OperationalError('disk I/O error'); ex.sqlite_errorcode=sqlite3.SQLITE_IOERR_READ
    raise ex
found=[]
for old in (False,True):
    for fault in ('locked','read error'):
        if old: M._write_state_json(M.FILE_LOCKS,{'old.txt':{'owner':'old','pid':os.getppid(),'since':'x'}})
        said=[]
        con=sqlite3.connect(db,autocommit=True)
        if fault=='locked': con.execute('BEGIN EXCLUSIVE')
        with mock.patch.object(database,'read_claims',failing if fault!='locked' else database.read_claims), \\
             mock.patch.object(file_locks.database,'read_claims',failing if fault!='locked' else database.read_claims):
            for do in (lambda: M.read_file_locks(prune=False), lambda: M.lock_files('new',['a.txt']), lambda: M.unlock_files('own')):
                try: said.append(sorted(do() or ()))
                except M.PC.state_files().LockTimeout: said.append('locked')
                except M.KitError: said.append('read error')
        con.close()
        found.append(said==[fault]*3 or said)
        found.append(sorted(M.read_file_locks(prune=False)))
        M.unlock_files('old',quiet=True)
print(json.dumps([found,[n for n in os.listdir(os.path.dirname(db)) if '.bad-' in n]]))
"""), [[True, ["a.txt"]] * 2 + [True, ["a.txt", "old.txt"]] * 2, []])

	def test_a_read_inside_the_transaction_sees_its_writes(self):
		"""A nested read uses the open transaction: it sees what was written in it, and other processes do not yet."""
		self.assertEqual(self.run_code("nested", """
from smk.session import file_locks
rec={'owner':'own','pid':os.getppid(),'since':'x'}
def inside():
    M.write_file_locks({'x':rec})
    return sorted(M.read_file_locks(prune=False)), sorted(M._submod('ledger').file_claims())
print(json.dumps([file_locks._with_file_locks_lease(inside),sorted(M.read_file_locks(prune=False))]))
"""), [[["x"], []], ["x"]])

	def test_an_old_file_written_again_is_taken_in_again(self):
		"""An older kit writes its file anew after the move: its claims come in with the next write; the database wins for the same path."""
		self.assertEqual(self.run_code("twice", """
def rec(o): return {'owner':o,'pid':os.getppid(),'since':'x'}
for claims in ({'a.txt':rec('a')},{'a.txt':rec('later'),'b.txt':rec('b')}):
    M._write_state_json(M.FILE_LOCKS,claims)
    M.unlock_files('nobody', quiet=True)
print(json.dumps([{p:c['owner'] for p,c in M.read_file_locks(prune=False).items()},os.path.exists(M.FILE_LOCKS)]))
"""), [{"a.txt": "a", "b.txt": "b"}, False])

	def test_claims_survive_a_new_database_and_a_killed_writer(self):
		"""A rebuild of the ledger database keeps the claims; a writer killed in its transaction leaves the saved ones and no lock."""
		self.assertEqual(self.run_code("kept", """
import signal, sqlite3, subprocess
from smk.ledger import database
M.lock_files('own',['a.txt'])
L=M._submod('ledger')
db=os.path.join(M.STATE,'ledger-store',os.listdir(os.path.join(M.STATE,'ledger-store'))[0])
con=sqlite3.connect(db); con.execute("UPDATE meta SET v='\\"1\\"' WHERE k='schema'"); con.commit(); con.close()
L._with_ledger_lock(lambda: database.ensure(L.ledger_path(),db))
rebuilt=sorted(M.read_file_locks()), database._usable(db,L.ledger_path())
code="import sys,time; sys.path.insert(0,sys.argv[1]); from smk.ledger import database as d\\nwith d.claims_transaction(sys.argv[2],5) as c:\\n d.write_claims(c,{}); print('in',flush=True); time.sleep(60)"
p=subprocess.Popen([sys.executable,'-I','-c',code.replace('\\\\n','\\n'),M.KIT_DIR,db],stdout=subprocess.PIPE)
p.stdout.readline(); p.kill(); p.wait(); p.stdout.close()
t=time.monotonic(); M.lock_files('own',['b.txt'])
print(json.dumps([rebuilt,sorted(M.read_file_locks()),time.monotonic()-t<60]))
"""), [[["a.txt"], True], ["a.txt", "b.txt"], True])

	def test_a_healthy_database_is_never_replaced(self):
		"""Reads of the database fail for a moment, or every time: it stays where it is with its claims, and a write is refused at most."""
		self.assertEqual(self.run_code("healthy", """
import sqlite3
from unittest import mock
L=M._submod('ledger')
from smk.ledger import database, store
M.lock_files('own',['a.txt'])
db=store._database_for(L.ledger_path())
inode=os.stat(db).st_ino
found=[]
for code in (sqlite3.SQLITE_IOERR_READ,sqlite3.SQLITE_CANTOPEN,sqlite3.SQLITE_CORRUPT):
    for times in (1,99):
        left=[times]
        def meta(con,real=database._meta):
            if left[0]:
                left[0]-=1
                ex=sqlite3.DatabaseError('planted'); ex.sqlite_errorcode=code
                raise ex
            return real(con)
        with mock.patch.object(database,'_meta',meta):
            try: M.lock_files('own',['b%d.txt'%times]); done=True
            except (M.KitError,OSError): done=False
        found.append(done==(times==1))
print(json.dumps([found,os.stat(db).st_ino==inode,sorted(M.read_file_locks(prune=False)),[n for n in os.listdir(os.path.dirname(db)) if '.bad-' in n or '.new-' in n]]))
"""), [[True] * 6, True, ["a.txt", "b1.txt"], []])

	def test_a_damaged_database_is_replaced_as_the_last_step(self):
		"""The disk is full while the new one is built, while the damaged one is copied, or at the exchange: the damaged one stays with its
		bytes. Then it is rebuilt with the claims that can be read, and its copy is kept."""
		self.assertEqual(self.run_code("damaged", """
import shutil, sqlite3
from contextlib import closing
from unittest import mock
L=M._submod('ledger')
from smk.ledger import database, store
L.t_add('text','title'); M.lock_files('own',['a.txt'])
db=store._database_for(L.ledger_path()); folder=os.path.dirname(db)
with closing(sqlite3.connect(db,autocommit=True)) as con:
    root,size=(con.execute(q).fetchone()[0] for q in ("SELECT rootpage FROM sqlite_master WHERE name='meta'","PRAGMA page_size"))
with open(db,'r+b') as f:
    f.seek((root-1)*size); f.write(b'z'*size)
with open(db,'rb') as f: raw=f.read()
def full(*a,**k): raise OSError(28,'planted')
def part(src,dst):
    with open(dst,'wb') as f: f.write(b'part')
    full()
found=[]
for place,name,fault in ((database,'_fill',full),(shutil,'copyfile',part),(database.PC,'replace_atomic',full)):
    with mock.patch.object(place,name,fault):
        try: M.lock_files('own',['b.txt']); said='done'
        except OSError as ex: said=ex.errno
    with open(db,'rb') as f: found.append([said,f.read()==raw,[n for n in os.listdir(folder) if '.bad-' in n or '.new-' in n]])
M.lock_files('own',['b.txt'])
bad=[n for n in os.listdir(folder) if '.bad-' in n]
with open(os.path.join(folder,bad[0]),'rb') as f: copy=f.read()==raw
print(json.dumps([found,sorted(M.read_file_locks(prune=False)),len(bad),copy,database._usable(db,L.ledger_path())]))
"""), [[[28, True, []]] * 3, ["a.txt", "b.txt"], 1, True, True])

	def test_damaged_claims_are_repaired_by_the_next_read(self):
		"""Only the page of the claims is damaged: they are lost, but the database is rebuilt once and can be used again."""
		self.assertEqual(self.run_code("lostclaims", """
import sqlite3
from contextlib import closing
L=M._submod('ledger')
from smk.ledger import store
L.t_add('text','title'); M.lock_files('own',['a.txt'])
db=store._database_for(L.ledger_path())
with closing(sqlite3.connect(db,autocommit=True)) as con:
    root,size=(con.execute(q).fetchone()[0] for q in ("SELECT rootpage FROM sqlite_master WHERE name='claims'","PRAGMA page_size"))
with open(db,'r+b') as f:
    f.seek((root-1)*size); f.write(b'z'*size)
first=sorted(M.read_file_locks())
M.lock_files('own',['b.txt'])
print(json.dumps([first,sorted(M.read_file_locks()),len([n for n in os.listdir(os.path.dirname(db)) if '.bad-' in n])]))
"""), [[], ["b.txt"], 1])


class FullDisk(unittest.TestCase):
	def test_a_lease_which_cannot_be_written_is_removed(self):
		from smk.session import leases
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		path = os.path.join(folder.name, "x.lease")
		with patch.object(leases.json, "dumps", side_effect=OSError(28, "full")), self.assertRaises(OSError):
			leases.lease_acquire(path, 30, "test", 1.0)
		self.assertFalse(os.path.exists(path))

if __name__ == "__main__":
	unittest.main()
