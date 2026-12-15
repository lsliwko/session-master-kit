#!/usr/bin/env python3
"""Clock skew: lease TTL, heartbeat, process-identity comparison (`same_start`, `_lstart_epochs`, `etime_seconds`) and the master claim /
fence token with the wall clock stepped back 1 h or forward 1 day, and with writer and reader in different time zones. A live holder is
never reclaimed, a dead holder's lease is reclaimed whatever the clock says, the fence token only grows. Runs in temp folders.
Usage: python3 -I test-kit-clock-skew.py [KIT_ROOT]"""
import atexit
import glob, importlib.util, json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="kitskew-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
shutil.copytree(ROOT / "session-master-kit", os.path.join(PROJ, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
MASTER = os.path.join(PROJ, "session-master-kit", "master.py")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", MASTER_NO_INBOX_HINT="1", PYTHONIOENCODING="utf-8")
ENV.pop("MASTER_NO_PLUGINS", None)
# header of a child process: loads master.py, then steps the clock by SKEW seconds (time.time only: process start times stay real)
HEADER = ("import importlib.util,sys,os,json,time\nspec=importlib.util.spec_from_file_location('m',%r)\n"
          "M=importlib.util.module_from_spec(spec);sys.modules['m']=M;spec.loader.exec_module(M)\n"
          "if os.environ.get('FAKE_SESSION'):\n    M.session_pid_and_provider=lambda start=None:(int(os.environ['FAKE_SESSION']),'claude')\n_real=time.time\nSKEW=float(os.environ.get('SKEW','0'))\ntime.time=lambda:_real()+SKEW\n") % MASTER
SKEWS = (("1 h back", -3600.0), ("1 day forward", 86400.0))
WIN = sys.platform.startswith("win")


def child(code, skew=0.0, env=None, stdin=None):
	"""Run CODE after HEADER in a child process with the clock stepped by SKEW seconds; return the CompletedProcess."""
	e = dict(env or ENV, SKEW=str(skew))
	return subprocess.run([sys.executable, "-I", "-c", HEADER + code], env=e, cwd=PROJ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)


def sleeper():
	"""Start a long-lived harmless process and return the Popen."""
	return subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(600)"])


def jload(path):
	"""Return the parsed JSON file PATH."""
	with open(path, encoding="utf-8") as f:
		return json.load(f)


class Skew(unittest.TestCase):
	"""Time arithmetic of leases, process identity and the master claim under stepped clocks."""

	def setUp(self):
		"""Fresh state folder."""
		shutil.rmtree(STATE, ignore_errors=True)
		os.makedirs(STATE)

	def lease_file(self, pid, lstart, heartbeat, ttl=30):
		"""Write a lease file of the process PID with the given heartbeat; return its path."""
		p = os.path.join(TMP, "x.lease")
		with open(p, "w") as f:
			json.dump({"pid": pid, "lstart": lstart, "token": "t-%d" % pid, "heartbeat": heartbeat, "ttl": ttl, "holder": "h"}, f)
		return p

	def test_live_holder_never_reclaimed(self):
		"""A lease of a LIVE process with an old (or future) heartbeat is 'held'/'alive', never 'stale', for every clock step."""
		sp = sleeper()
		try:
			lstart = child("print(M.proc_start_time(%d))" % sp.pid).stdout.strip()
			for name, skew in SKEWS + (("no skew", 0.0),):
				for age in (0, 10, 4000, -4000):
					path = self.lease_file(sp.pid, lstart, time.time() - age)
					r = child("print(M.lease_state(%r))" % path, skew)
					self.assertEqual(r.returncode, 0, r.stderr)
					self.assertIn(r.stdout.strip(), ("held", "alive"), "%s, heartbeat age %d: live holder is %s" % (name, age, r.stdout.strip()))
		finally:
			sp.kill()
			sp.wait()

	@unittest.skipIf(WIN, "uses a killed child's start time text")
	def test_dead_holder_reclaimed_after_ttl_whatever_the_clock(self):
		"""A DEAD holder's lease is 'stale' once its heartbeat is older than the TTL, also when the clock was stepped back 1 h (heartbeat in the future)."""
		sp = sleeper()
		lstart = child("print(M.proc_start_time(%d))" % sp.pid).stdout.strip()
		sp.kill()
		sp.wait()
		for name, skew in SKEWS:
			path = self.lease_file(sp.pid, lstart, time.time())
			r = child("print(M.lease_state(%r))" % path, skew)
			self.assertEqual(r.returncode, 0, r.stderr)
			if skew > 0:
				self.assertEqual(r.stdout.strip(), "stale", "%s: dead holder with an old heartbeat must be reclaimable" % name)
			else:
				self.assertEqual(r.stdout.strip(), "stale", "%s: dead holder whose heartbeat lies 1 h in the future blocks the lease" % name)
		# fresh heartbeat of a dead holder, clock not stepped: still held until the TTL passes (no early steal)
		path = self.lease_file(sp.pid, lstart, time.time())
		self.assertEqual(child("print(M.lease_state(%r))" % path, 0.0).stdout.strip(), "held")

	def test_lease_acquire_and_heartbeat_under_skew(self):
		"""Acquire, heartbeat and release of a lease work with the clock stepped back or forward; the heartbeat follows the skewed clock."""
		for name, skew in SKEWS:
			path = os.path.join(TMP, "acq-%d.lease" % int(skew))
			r = child("with M.lease(%r, 3, 'skew', timeout=20) as tok:\n    time.sleep(1.5)\n    print(abs(M._lease_read(%r)['heartbeat'] - time.time()) < 5)\n" % (path, path), skew)
			self.assertEqual(r.returncode, 0, r.stderr)
			self.assertEqual(r.stdout.strip(), "True", name)
			self.assertFalse(os.path.exists(path), "lease left behind after the block (%s)" % name)

	def test_same_start_across_time_zones(self):
		"""same_start accepts a stored start written in the local zone (lock files of older kits) or in UTC against the UTC-rendered current start (+-1 s) and rejects a start 7 s later, in every zone."""
		code = ("E=1_800_000_000\nfmt=M._LSTART_FMT\nutc=time.strftime(fmt,time.gmtime(E))\nloc=time.strftime(fmt,time.localtime(E))\n"
		        "later=time.strftime(fmt,time.gmtime(E+7))\n"
		        "print(M.same_start(loc,utc), M.same_start(utc,utc), M.same_start(loc,later))\n")
		for tz in ("UTC0", "America/Los_Angeles", "Pacific/Auckland", "Asia/Kolkata", "Europe/London"):
			r = child(code, 0.0, dict(ENV, TZ=tz))
			self.assertEqual(r.returncode, 0, r.stderr)
			self.assertEqual(r.stdout.split(), ["True", "True", "False"], "TZ=%s: %s" % (tz, r.stdout))

	def test_same_start_independent_of_clock(self):
		"""Process identity does not use the wall clock: a skewed clock leaves same_start and owner_state of a live process unchanged."""
		sp = sleeper()
		try:
			lstart = child("print(M.proc_start_time(%d))" % sp.pid).stdout.strip()
			for name, skew in SKEWS:
				r = child("print(M.owner_state({'pid': %d, 'lstart': %r}))" % (sp.pid, lstart), skew)
				self.assertEqual(r.stdout.strip(), "alive", name)
		finally:
			sp.kill()
			sp.wait()

	def test_etime_seconds_formats(self):
		"""etime_seconds parses ps elapsed times mm:ss, hh:mm:ss and dd-hh:mm:ss, with padding."""
		spec = importlib.util.spec_from_file_location("kit_lock", os.path.join(PROJ, "session-master-kit", "platform_compat.py"))
		src = Path(spec.origin).read_text(encoding="utf-8")
		start = src.index("def etime_seconds")
		ns = {}
		exec(src[start:src.index("\n\n\n", start)], ns)
		f = ns["etime_seconds"]
		self.assertEqual(f("00:05"), 5)
		self.assertEqual(f(" 12:34 "), 754)
		self.assertEqual(f("01:02:03"), 3723)
		self.assertEqual(f("3-04:05:06"), 3 * 86400 + 4 * 3600 + 5 * 60 + 6)
		self.assertEqual(f("00:00"), 0)

	@unittest.skipIf(WIN, "claim needs a verifiable session process")
	def test_claim_after_dead_master_under_skew(self):
		"""A dead master is replaced by `claim` whatever the clock says; the fence token grows with every claim, also across skews."""
		fences, last = [], 0
		for name, skew in (("none", 0.0),) + SKEWS + (("none again", 0.0),):
			sp = sleeper()
			try:
				env = dict(ENV, FAKE_SESSION=str(sp.pid))
				r = child("M.claim('m-%s')" % name.replace(" ", "-"), skew, env)
				self.assertEqual(r.returncode, 0, "%s: %s%s" % (name, r.stdout, r.stderr))
				fence = jload(os.path.join(STATE, "master.json"))["fence_token"]
				self.assertGreater(fence, last, "fence token not monotonic under clock skew (%s)" % name)
				last = fence
			finally:
				sp.kill()
				sp.wait()
		# a corrupt fence counter file must not lower the next fence
		for fn in glob.glob(os.path.join(STATE, "*fence*")):
			with open(fn, "wb") as f:
				f.write(b"\xff\x00junk")
		r = child("M.claim('m-final')", 0.0, dict(ENV, FAKE_SESSION=str(os.getpid())))
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertGreater(jload(os.path.join(STATE, "master.json"))["fence_token"], last)

	def test_live_master_kept_as_older_session(self):
		"""Claiming while an older master is alive never kills it or drops it: it is listed in `previous` (also under skew)."""
		sp = sleeper()
		try:
			r = child("M.claim('old-master')", 0.0, dict(ENV, FAKE_SESSION=str(sp.pid)))
			self.assertEqual(r.returncode, 0, r.stderr)
			for name, skew in SKEWS:
				r = child("M.claim('new-master')", skew, dict(ENV, FAKE_SESSION=str(os.getpid())))
				self.assertEqual(r.returncode, 0, r.stderr)
				prev = jload(os.path.join(STATE, "master.json")).get("previous") or []
				self.assertIn(sp.pid, [p.get("pid") for p in prev], "live older master dropped under skew %s" % name)
				self.assertIsNone(sp.poll(), "the live older master was terminated")
		finally:
			sp.kill()
			sp.wait()


if __name__ == "__main__":
	unittest.main(verbosity=2)
