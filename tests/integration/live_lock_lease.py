"""Live scenarios for test-kit-lock-lease.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-lock-lease")
M = base.M
TMP = base.TMP
WIN = base.WIN
json = base.json
py = base.py
time = base.time


class Lease(base.Lease):
	"""Exercise competing lease holders, expiry and recovery."""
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
		reader = py("print(json.dumps(M.read_file_locks(prune=False)))")
		locks = json.loads(reader.communicate(timeout=60)[0].strip().splitlines()[-1])
		self.assertEqual(sorted(k for k in locks if k.startswith("final")), ["final%d" % i for i in range(10)], "file-claim registry lost entries")
		self.assertFalse(os.path.exists(lease_path))

	@unittest.skipIf(WIN, "SIGKILL is POSIX only; Windows uses terminate() through the same dead-owner path")
	def test_killed_holder_reclaimed_after_ttl(self):
		"""A lease whose holder was killed is not reclaimable before its TTL has passed and is taken over afterwards."""
		lp = self.path("killed")
		ttl = 3.0	# timings are measured from the victim's own heartbeat timestamp (no wall-clock race on a loaded runner)
		p = py("tok=M.lease_acquire(sys.argv[1],%r,'victim');print('ready',flush=True);time.sleep(60)" % ttl, lp)
		self.assertEqual(p.stdout.readline().strip(), "ready")
		hb = json.load(open(lp))["heartbeat"]
		self.assertEqual(M.lease_state(lp, now=hb + 0.1), "held")
		p.kill()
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


if __name__ == "__main__":
	cases.run(Lease)
