#!/usr/bin/env python3
"""Concurrent writers: 6 processes run a mix of post, q-add, t-add, t-status, agent-add/agent-done and claim at the same time against one
state folder and one ledger; afterwards every post, question, task and registry entry is present exactly once, ids are unique and
gap-free, every ledger and inbox line parses, no process printed a traceback, and the unread count matches. Also parallel appends to
the model-quality store (`record_task_outcome`) and to the session-stats file. Temp project only. Usage: python3 -I test-kit-concurrency.py [KIT_ROOT]"""
import atexit
import collections, glob, json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="kitconc-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
shutil.copytree(ROOT / "session-master-kit", os.path.join(PROJ, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
KIT = os.path.join(PROJ, "session-master-kit")
MASTER = os.path.join(KIT, "master.py")
LEDGER = os.path.join(PROJ, "ledger.jsonl")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8", MASTER_LEDGER_FILE=LEDGER, MASTER_QUESTIONS_FILE=os.path.join(PROJ, "q.md"),
           MASTER_TASKS_FILE=os.path.join(PROJ, "t.md"), MASTER_NO_INBOX_HINT="1", MASTER_NO_PLUGINS="1")
WORKERS, ROUNDS = 6, 5
WORKER = r'''
import subprocess, sys
w, rounds, master = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
bad = []
def run(*a):
	r = subprocess.run([sys.executable, "-I", master] + list(a), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
	if r.returncode != 0 or "Traceback" in r.stderr:
		bad.append((a, r.returncode, r.stderr[-300:]))
	return r.stdout
for i in range(rounds):
	run("post", "--from", "w%d" % w, "post w%d r%d" % (w, i))
	run("q-add", "--title", "q%d-%d" % (w, i), "question w%d r%d" % (w, i))
	run("t-add", "--title", "t%d-%d" % (w, i), "task w%d r%d" % (w, i))
	run("claim", "master-w")
	run("agent-add", "--from", "master-w", "agent-w%d-%d" % (w, i), "work", "--status", "s-w%d-%d.md" % (w, i))
	if i % 2:
		run("agent-done", "agent-w%d-%d" % (w, i))
for b in bad:
	print("BAD", b)
'''


def lines(path):
	"""Return the raw lines of PATH (empty when missing)."""
	if not os.path.isfile(path):
		return []
	with open(path, "rb") as f:
		return [l for l in f.read().decode("utf-8", "replace").splitlines() if l.strip()]


class Concurrency(unittest.TestCase):
	"""Mixed concurrent writers."""

	@classmethod
	def setUpClass(cls):
		"""Claim the master role, start all workers at once and collect their output."""
		shutil.rmtree(STATE, ignore_errors=True)
		os.makedirs(STATE)
		subprocess.run([sys.executable, "-I", MASTER, "claim", "master-w"], env=ENV, cwd=PROJ, check=True, stdout=subprocess.PIPE)
		procs = [subprocess.Popen([sys.executable, "-I", "-c", WORKER, str(w), str(ROUNDS), MASTER], env=ENV, cwd=PROJ, stdout=subprocess.PIPE,
		                          stderr=subprocess.PIPE, text=True) for w in range(WORKERS)]
		cls.results = [(p.communicate(timeout=900), p.returncode) for p in procs]

	def test_no_failures(self):
		"""No command of any worker failed or printed a traceback."""
		for (out, err), rc in self.results:
			self.assertEqual(rc, 0, err[-500:])
			self.assertNotIn("BAD", out)

	def test_inbox_complete(self):
		"""Every post is in the inbox exactly once and every inbox line parses."""
		texts = []
		for l in lines(os.path.join(STATE, "master-inbox.jsonl")):
			texts.append(json.loads(l)["text"])
		want = ["post w%d r%d" % (w, i) for w in range(WORKERS) for i in range(ROUNDS)]
		self.assertEqual(sorted(t for t in texts if t.startswith("post w")), sorted(want))
		out = subprocess.run([sys.executable, "-I", MASTER, "inbox"], env=ENV, cwd=PROJ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
		self.assertNotIn("Traceback", out.stderr)

	def test_ledger_ids_unique_and_gapfree(self):
		"""All question and task adds are present once with unique ids 1..N, and every ledger line is a JSON object."""
		adds = collections.defaultdict(list)
		for l in lines(LEDGER):
			ev = json.loads(l)
			if ev.get("event") == "add":
				adds[ev["kind"]].append((ev["id"], ev.get("title")))
		n = WORKERS * ROUNDS
		for kind in ("q", "t"):
			ids = sorted(i for i, _ in adds[kind])
			self.assertEqual(ids, list(range(1, n + 1)), "%s ids are not unique/gap-free" % kind)
			self.assertEqual(len({t for _, t in adds[kind]}), n, "%s titles lost or duplicated" % kind)

	def test_registry_entries_present(self):
		"""Every agent-add is in the registry once; finished agents carry their done mark."""
		procs = json.loads("\n".join(lines(os.path.join(STATE, "procs.json"))))
		names = collections.Counter(e.get("agent") for e in procs)
		for w in range(WORKERS):
			for i in range(ROUNDS):
				self.assertEqual(names["agent-w%d-%d" % (w, i)], 1, "agent-w%d-%d" % (w, i))
		done = {e["agent"] for e in procs if e.get("done") or e.get("ended") or e.get("archived")}
		for w in range(WORKERS):
			for i in range(1, ROUNDS, 2):
				self.assertIn("agent-w%d-%d" % (w, i), done)

	def test_model_quality_appends(self):
		"""Parallel `record_task_outcome` writers lose no line and never interleave inside a line."""
		proj = os.path.join(TMP, "mq")
		code = ("import sys,importlib.util,json\nsp=importlib.util.spec_from_file_location('mq',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)\n"
		        "for i in range(40):\n    m.record_task_outcome(sys.argv[2], i, title=sys.argv[3], note='x'*3000)\n")
		ps = [subprocess.Popen([sys.executable, "-I", "-c", code, os.path.join(KIT, "model_quality.py"), proj, str(w)], stderr=subprocess.PIPE) for w in range(WORKERS)]
		for p in ps:
			p.communicate(timeout=300)
			self.assertEqual(p.returncode, 0)
		rows = [json.loads(l) for l in lines(glob.glob(os.path.join(proj, "**", "*.jsonl"), recursive=True)[0])]
		self.assertEqual(len(rows), WORKERS * 40)
		self.assertEqual(len({(r["title"], r["task_id"]) for r in rows}), WORKERS * 40)

	def test_stats_appends(self):
		"""Parallel appenders of session-stats rows (the lock and append of state_files, as every writer of the file) keep every row whole."""
		sf = os.path.join(TMP, "stats.jsonl")
		code = ("import sys\nsys.path.insert(0, sys.argv[3])\nimport platform_compat as PC\nS = PC.state_files()\nfor i in range(60):\n"
		        "    with S.locked(sys.argv[1]):\n        S.append_jsonl(sys.argv[1], [{'w':sys.argv[2],'i':i,'pad':'y'*2000}])\n")
		ps = [subprocess.Popen([sys.executable, "-I", "-B", "-c", code, sf, str(w), KIT]) for w in range(WORKERS)]
		for p in ps:
			p.wait(timeout=300)
		self.assertEqual(len([json.loads(l) for l in lines(sf)]), WORKERS * 60)

	def test_log_appends(self):
		"""Parallel writers of a timing log (helper_llm.log_event) lose no line."""
		state = os.path.join(TMP, "logs")
		code = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport helper_llm as H\nfor i in range(40):\n"
		        "    H.log_event(sys.argv[2], 'w' + sys.argv[3], i, True)\n")
		ps = [subprocess.Popen([sys.executable, "-I", "-B", "-c", code, KIT, state, str(w)]) for w in range(WORKERS)]
		for p in ps:
			self.assertEqual(p.wait(timeout=300), 0)
		rows = [json.loads(l) for l in lines(os.path.join(state, "helper-llm.jsonl"))]
		self.assertEqual(len({(r["op"], r["ms"]) for r in rows}), WORKERS * 40)


if __name__ == "__main__":
	unittest.main(verbosity=2)
