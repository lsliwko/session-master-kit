#!/usr/bin/env python3
"""Concurrent file appenders. The mixed command workload runs in live-concurrent-writers."""
import atexit
import collections, json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitconc-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
KIT = os.path.join(PROJ, "session-master-kit")
MASTER = tkit.kit_path("master", folder=KIT)
LEDGER = os.path.join(PROJ, "ledger.jsonl")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8", MASTER_LEDGER_FILE=LEDGER, MASTER_QUESTIONS_FILE=os.path.join(PROJ, "q.md"),
           MASTER_TASKS_FILE=os.path.join(PROJ, "t.md"), MASTER_NO_INBOX_HINT="1", MASTER_NO_PLUGINS="1")
WORKERS = 6
def lines(path):
	"""Return the raw lines of PATH (empty when missing)."""
	if not os.path.isfile(path):
		return []
	with open(path, "rb") as f:
		return [l for l in f.read().decode("utf-8", "replace").splitlines() if l.strip()]


class Concurrency(unittest.TestCase):
	"""Mixed concurrent writers."""

	def test_model_quality_appends(self):
		"""Parallel `record_task_outcome` writers lose no line and never interleave inside a line."""
		proj = os.path.join(TMP, "mq")
		ledger = os.path.join(proj, "ledger.jsonl")
		env = dict(os.environ, MASTER_LEDGER_FILE=ledger)
		code = ("import sys,importlib.util,json\nsp=importlib.util.spec_from_file_location('mq',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)\n"
		        "for i in range(1, 41):\n    m.record_task_outcome(sys.argv[2], i, title=sys.argv[3], note='x'*3000)\n")
		ps = [subprocess.Popen([sys.executable, "-I", "-c", code, tkit.kit_path("model_quality", folder=KIT), proj, str(w)], env=env, stderr=subprocess.PIPE) for w in range(WORKERS)]
		for p in ps:
			_, err = p.communicate(timeout=1500)
			self.assertEqual(p.returncode, 0, err.decode("utf-8", "replace")[-2000:])
		revisions = [json.loads(line) for line in lines(ledger)]
		self.assertEqual([r["n"] for r in revisions], list(range(1, WORKERS * 40 + 1)))
		rows = [dict(value, task_id=key.split("/")[0][1:]) for r in revisions for key, value in r["put"].items()]
		self.assertEqual(len(rows), WORKERS * 40)
		self.assertEqual(len({(r["title"], r["task_id"]) for r in rows}), WORKERS * 40)

	def test_stats_appends(self):
		"""Parallel appenders of session-stats rows (the lock and append of state_files, as every writer of the file) keep every row whole."""
		sf = os.path.join(TMP, "stats.jsonl")
		code = ("import sys\nsys.path.insert(0, sys.argv[3])\nimport platform_compat as PC\nS = PC.state_files()\nfor i in range(60):\n"
		        "    with S.locked(sys.argv[1]):\n        S.append_jsonl(sys.argv[1], [{'w':sys.argv[2],'i':i,'pad':'y'*2000}])\n")
		ps = [subprocess.Popen([sys.executable, "-I", "-B", "-c", code, sf, str(w), KIT]) for w in range(WORKERS)]
		for p in ps:
			p.wait(timeout=1500)
		self.assertEqual(len([json.loads(l) for l in lines(sf)]), WORKERS * 60)

	def test_log_appends(self):
		"""Parallel writers of a timing log (helper_llm.log_event) lose no line."""
		state = os.path.join(TMP, "logs")
		code = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport helper_llm as H\nfor i in range(40):\n"
		        "    H.log_event(sys.argv[2], 'w' + sys.argv[3], i, True)\n")
		ps = [subprocess.Popen([sys.executable, "-I", "-B", "-c", code, KIT, state, str(w)]) for w in range(WORKERS)]
		for p in ps:
			self.assertEqual(p.wait(timeout=1500), 0)
		rows = [json.loads(l) for l in lines(os.path.join(state, "helper-llm.jsonl"))]
		self.assertEqual(len({(r["op"], r["ms"]) for r in rows}), WORKERS * 40)


if __name__ == "__main__":
	unittest.main(verbosity=2)
