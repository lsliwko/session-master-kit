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
			out, err = p.communicate(timeout=120)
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
		r = subprocess.run([sys.executable, "-I", "-c", HEADER + code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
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
M._write_state_json(M.FILE_LOCKS,{'f%d'%i:{'owner':'o','pid':me,'since':'x'} for i in range(50)})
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
M._write_state_json(M.FILE_LOCKS,{'live.txt':{'owner':'a','pid':os.getppid(),'since':'x'},'dead.txt':{'owner':'b','pid':pid,'since':'x'}})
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
before=owners()
M.unlock_files('nobody')
print(json.dumps([before,owners(),os.path.exists(M.FILE_LOCKS)]))
"""), [{"both.txt": "new", "old.txt": "old"}] * 2 + [False])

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
print(json.dumps([rebuilt,sorted(M.read_file_locks()),time.monotonic()-t<10]))
"""), [[["a.txt"], True], ["a.txt", "b.txt"], True])


if __name__ == "__main__":
	unittest.main()
