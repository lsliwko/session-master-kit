#!/usr/bin/env python3
"""T63 lease locks and contention: >= 8 parallel processes (no lost writes, no exceptions), SIGKILLed holder reclaimed after its TTL,
live/hung-but-alive holder never reclaimed, unknown owner preserved. Usage: python3 -I test-kit-lock-lease.py [KIT_ROOT]"""
import atexit
import shutil
import importlib.util, json, os, signal, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
MASTER = str(ROOT / "session-master-kit/master.py")
TMP = tempfile.mkdtemp(prefix="kitlease-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
ENV = dict(os.environ, CLAUDE_MASTER_DIR=os.path.join(TMP, "state"), CLAUDE_PROJECT_DIR=TMP, MASTER_NO_CAFFEINE="1")
HEADER = "import importlib.util,sys,os,json,time\nspec=importlib.util.spec_from_file_location('m',%r)\nM=importlib.util.module_from_spec(spec);sys.modules['m']=M;spec.loader.exec_module(M)\n" % MASTER
WIN = sys.platform.startswith("win")


def py(code, *args, **kw):
	"""Start a Python process that runs CODE after the lease helpers header."""
	return subprocess.Popen([sys.executable, "-I", "-c", HEADER + code, *args], env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)


spec = importlib.util.spec_from_file_location("lease_master", MASTER)
M = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = M
spec.loader.exec_module(M)


class Lease(unittest.TestCase):
	"""Lease locks under contention: no lost writes, dead holders reclaimed after the TTL, live or unknown holders kept."""

	def path(self, name):
		"""Return the lease file path for NAME."""
		return os.path.join(TMP, name + ".lease")

	def test_contention_no_lost_writes(self):
		"""Ten processes incrementing a counter under one lease lose no update, and the file-claim registry keeps every entry."""
		counter, lease_path = os.path.join(TMP, "counter"), self.path("hammer")
		open(counter, "w").write("0")
		code = """
lp,counter,until,i=sys.argv[1],sys.argv[2],float(sys.argv[3]),sys.argv[4]
os.environ['CLAUDE_SESSION_PID']=str(os.getppid())	# file claims belong to a pid that outlives every worker (the test runner)
n=0
while time.time()<until:
    with M.lease(lp,5,'w'+i,timeout=60):
        v=int(open(counter).read()); open(counter,'w').write(str(v+1)); n+=1
    M.lock_files('owner'+i,['f%s_%d'%(i,n%3)])
    M.unlock_files('owner'+i,['f%s_%d'%(i,n%3)],quiet=True)
M.lock_files('owner'+i,['final'+i])
print(n)
"""
		until = time.time() + 4
		procs = [py(code, lease_path, counter, str(until), str(i)) for i in range(10)]
		done = 0
		for p in procs:
			out, err = p.communicate(timeout=120)
			self.assertEqual(p.returncode, 0, err)
			self.assertEqual(err.strip(), "")
			done += int(out.strip().splitlines()[-1])
		self.assertEqual(int(open(counter).read()), done, "lost writes under the lease")
		self.assertGreater(done, 10)
		locks = json.load(open(os.path.join(TMP, "state", "file-locks.json")))
		self.assertEqual(sorted(k for k in locks if k.startswith("final")), ["final%d" % i for i in range(10)], "file-claim registry lost entries")
		self.assertFalse(os.path.exists(lease_path))

	def test_ledger_writes_parallel(self):
		"""Check: ledger writes parallel."""
		proj = os.path.join(TMP, "ledgerproj")
		os.makedirs(os.path.join(proj, ".claude"))
		import shutil
		shutil.copytree(ROOT / "session-master-kit", os.path.join(proj, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
		env = dict(ENV, CLAUDE_PROJECT_DIR=proj, CLAUDE_MASTER_DIR=os.path.join(proj, "st"), MASTER_LEDGER_FILE=os.path.join(proj, "ledger.jsonl"),
		           MASTER_QUESTIONS_FILE=os.path.join(proj, "q.md"))
		env.pop("MASTER_TASKS_FILE", None)	# kit.sh exports an existing tasks file = legacy (non-ledger) mode
		ps = [subprocess.Popen([sys.executable, "-I", os.path.join(proj, "session-master-kit/master.py"), "q-add", "--title", "c%d" % i, "q%d" % i],
		                       env=env, cwd=proj, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(10)]
		for p in ps:
			out, err = p.communicate(timeout=120)
			self.assertEqual(p.returncode, 0, out + err)
			self.assertNotIn("Traceback", err)
		ids = sorted(json.loads(l)["id"] for l in open(env["MASTER_LEDGER_FILE"], encoding="utf-8") if l.strip())
		self.assertEqual(ids, list(range(1, 11)))

	@unittest.skipIf(WIN, "SIGKILL is POSIX only; Windows uses terminate() through the same dead-owner path")
	def test_killed_holder_reclaimed_after_ttl(self):
		"""A lease whose holder was killed is not reclaimable before its TTL has passed and is taken over afterwards."""
		lp = self.path("killed")
		ttl = 3.0	# timings are measured from the victim's own heartbeat timestamp (no wall-clock race on a loaded runner)
		p = py("tok=M.lease_acquire(sys.argv[1],%r,'victim');print('ready',flush=True);time.sleep(60)" % ttl, lp)
		self.assertEqual(p.stdout.readline().strip(), "ready")
		hb = json.load(open(lp))["heartbeat"]
		self.assertEqual(M.lease_state(lp, now=hb + 0.1), "held")
		os.kill(p.pid, signal.SIGKILL)
		p.wait()
		self.assertEqual(M.lease_state(lp, now=hb + ttl / 2), "held", "not reclaimable before the TTL has passed")
		tok = M.lease_acquire(lp, 5, "heir", timeout=30)
		self.assertGreaterEqual(time.time(), hb + ttl, "reclaimed before the victim's TTL ran out")
		self.assertEqual(json.load(open(lp))["holder"], "heir")
		M.lease_release(lp, tok)
		self.assertFalse(os.path.exists(lp))

	def test_live_holder_with_heartbeat_never_reclaimed(self):
		"""A live holder keeps its lease beyond the TTL through the automatic heartbeat; a second taker times out."""
		lp = self.path("live")
		p = py("with M.lease(sys.argv[1],2.0,'live'):\n    print('ready',flush=True);time.sleep(7)\n", lp)
		self.assertEqual(p.stdout.readline().strip(), "ready")
		time.sleep(4.5)	# > 2 TTLs: only the heartbeat (every ttl/3) keeps it fresh
		self.assertEqual(M.lease_state(lp), "held")
		with self.assertRaises(TimeoutError):
			M.lease_acquire(lp, 2, "thief", timeout=1.0)
		self.assertEqual(json.load(open(lp))["holder"], "live")
		p.communicate(timeout=30)
		M.lease_release(lp, M.lease_acquire(lp, 1, "after", timeout=5))

	def test_hung_but_alive_holder_kept(self):
		"""Check: hung but alive holder kept."""
		lp = self.path("hung")
		p = py("M.lease_acquire(sys.argv[1],0.5,'hung');print('ready',flush=True);time.sleep(8)", lp)
		self.assertEqual(p.stdout.readline().strip(), "ready")
		time.sleep(1.0)
		self.assertEqual(M.lease_state(lp), "alive")
		with self.assertRaises(TimeoutError):
			M.lease_acquire(lp, 0.5, "thief", timeout=1.0)
		self.assertEqual(json.load(open(lp))["holder"], "hung")
		p.kill()
		p.communicate()

	def test_unknown_owner_preserved(self):
		"""A lease with unverifiable owner facts is kept; an empty file older than twice the TTL is reclaimable."""
		lp = self.path("unknown")
		for rec in ({"pid": None, "heartbeat": 1, "ttl": 1, "token": "x", "holder": "mystery"}, {"pid": "bad", "heartbeat": 1, "ttl": 1, "token": "x", "holder": "mystery"}):
			json.dump(rec, open(lp, "w"))
			self.assertEqual(M.lease_state(lp), "unknown")
			with self.assertRaises(TimeoutError):
				M.lease_acquire(lp, 1, "thief", timeout=0.4)
			self.assertEqual(json.load(open(lp))["holder"], "mystery")
		open(lp, "w").write("")	# unreadable and fresh: a writer may be between create and write
		self.assertEqual(M.lease_state(lp), "unknown")
		old = time.time() - 100	# empty and unchanged for > 2 * ttl: the creator crashed before writing -> reclaimable
		os.utime(lp, (old, old))
		self.assertEqual(M.lease_state(lp, 15), "stale")
		t0 = time.time()
		M.lease_release(lp, M.lease_acquire(lp, 15, "heir", timeout=5))
		self.assertLess(time.time() - t0, 5)
		self.assertFalse(os.path.exists(lp))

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
		"""The session, its ids and the tasks of a job name are looked up while the state guard and the file-claim lease are free."""
		seen = self.run_code("lookups", """
seen=[]
def probe(name):
    real=getattr(M,name)
    def run(*a,**k):
        with open(M.GUARD,'a+') as f:
            seen.append([name, M.lock_try(f) and not os.path.exists(M.FILE_LOCKS+'.lease')])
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
print(json.dumps([first,sorted(json.load(open(M.FILE_LOCKS)))]))
"""), [["live.txt"], ["live.txt"]])


if __name__ == "__main__":
	unittest.main()
