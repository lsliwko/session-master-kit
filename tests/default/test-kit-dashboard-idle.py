#!/usr/bin/env python3
"""Little work while nothing happens: the revision a waiting page asks for, the pace of the page, the Codex limit read behind the
dashboard and what the queue service keeps between two looks.
Usage: python3 test-kit-dashboard-idle.py KIT_PROJECT_ROOT"""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

HERE = Path(__file__).resolve()
ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else HERE.parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
import master  # noqa: E402
from smk.base import once, reuse  # noqa: E402


def constant(file, name):
	return next(node.value.value for node in ast.parse(HERE.with_name(file).read_text(encoding="utf-8")).body
	            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name)


class Scratch(unittest.TestCase):
	def setUp(self):
		scratch = tempfile.TemporaryDirectory()
		self.addCleanup(scratch.cleanup)
		self.root = Path(scratch.name).resolve()


class Revision(Scratch):
	def setUp(self):
		super().setUp()
		from smk.dashboard import revision
		self.revision = revision
		self.path = self.root / "ledger.jsonl"
		self.n = 0

	def add(self, key, path=None):
		self.n += 1
		with open(path or self.path, "a") as f:
			f.write(json.dumps({"n": self.n, "put": {key: {"text": "x"}}}) + "\n")

	def read(self):
		return self.revision.ledger_revision(str(self.path))

	def test_run_records_do_not_count(self):
		self.add("T1")
		first = self.read()
		self.add("R:abc")
		self.assertEqual(self.read(), first)
		self.add("Q7")
		self.assertNotEqual(self.read(), first)

	def test_unchanged_file_is_not_opened(self):
		self.add("Q1")
		first = self.read()
		with patch("builtins.open", side_effect=AssertionError("read again")):
			self.assertEqual(self.read(), first)

	def test_half_a_line_waits_for_its_end(self):
		self.add("T1")
		first = self.read()
		with open(self.path, "a") as f:
			f.write('{"n": 2, "put": {"Q2"')
		self.assertEqual(self.read(), first)
		with open(self.path, "a") as f:
			f.write(': {}}}\n')
		self.assertEqual(self.read(), 2)

	def test_rewrite_and_cut(self):
		for key in ("T1", "Q2", "Q3"):
			self.add(key)
		self.assertEqual(self.read(), 3)
		other, self.n = self.root / "new", 0
		self.add("Q9", other)
		os.replace(other, self.path)
		self.assertEqual(self.read(), 1)
		os.truncate(self.path, 0)
		self.assertEqual(self.read(), 0)


class CodexLimits(Scratch):
	"""The dashboard shows the last value and reads the next one behind it; every other caller waits for the read."""

	def setUp(self):
		super().setUp()
		self.quota = master._submod("provider_quota")
		self.gpt = master.P.get_provider("gpt")
		self.release, self.calls = threading.Event(), []

		def slow(codex_bin, timeout=10):
			self.calls.append(codex_bin)
			self.release.wait(50)
			return {"rateLimits": {"primary": {"usedPercent": 40, "windowDurationMins": 300}}}

		for patched in (patch.object(self.gpt, "_request_codex_rate_limits", slow),
		                patch.object(self.gpt.P.PC, "find_program", lambda *a: "codex")):
			patched.start()
			self.addCleanup(patched.stop)
		self.cache = self.root / "codex-rate-limits-cache.json"
		self.cache.write_text(json.dumps({"fetched_at": time.time() - 500, "codex_bin": "codex", "probe": {"remaining_pct": 90.0}}))

	def probe(self):
		return self.gpt._probe_codex_app_server(self.quota, state_dir=str(self.root))

	def test_last_value_while_the_read_runs(self):
		before = set(threading.enumerate())
		with patch.object(self.quota, "BACKGROUND", [True]):
			self.assertEqual(self.probe()["remaining_pct"], 90.0)
			self.assertEqual(self.probe()["remaining_pct"], 90.0)
			readers = [t for t in threading.enumerate() if t not in before]
			self.release.set()
			for reader in readers:
				reader.join(50)
			self.assertEqual(self.probe()["remaining_pct"], 60.0)
		self.assertEqual(len(self.calls), 1)

	def test_a_command_waits(self):
		self.release.set()
		self.assertEqual(self.probe()["remaining_pct"], 60.0)


class QueueKept(Scratch):
	def setUp(self):
		super().setUp()
		patched = patch.dict(os.environ, {"SMK_QUEUE_DIR": str(self.root)})
		patched.start()
		self.addCleanup(patched.stop)
		from smk.jobqueue import store
		self.store = store
		row = {"id": 1, "state": "waiting", "argv": ["a"], "title": "a", "task": None, "agent": None, "kind": "test",
		       "needs": [], "only": [], "not": [], "cpus": 1, "mem_gb": 0, "minutes": 1, "priority": 0, "after": [],
		       "tree": None, "cwd": ".", "outs": [], "out_to": ".", "retries": 0, "project": "home", "state_dir": str(self.root),
		       "machine": None, "run": None, "attempt": 1, "tries": 0, "lost": 0, "exit_code": None, "why": None, "added_ts": 1,
		       "waiting_since": 1, "started_ts": None, "ended_ts": None, "cancel": False, "offset": 0, "waiter": None, "marks": {}}
		store.update(lambda state: state.update(jobs=[row], next=2))

	def test_an_unchanged_queue_is_parsed_once(self):
		first = self.store.load()
		with patch.object(self.store, "read", side_effect=AssertionError("parsed again")):
			first["jobs"][0]["argv"].append("changed by the caller")
			self.assertEqual(self.store.load()["jobs"][0]["argv"], ["a"])

	def test_a_change_is_seen_and_no_change_writes_nothing(self):
		self.store.load()
		path = self.root / "queue.json"
		before = path.stat().st_ino
		self.store.update(lambda state: None)
		self.assertEqual(path.stat().st_ino, before)
		self.store.update(lambda state: state["jobs"][0].update(state="done"))
		self.assertEqual(self.store.load()["jobs"][0]["state"], "done")

	def test_quota_sums_of_an_unchanged_file(self):
		quota = master._submod("provider_quota")
		(self.root / "session-stats.jsonl").write_text('{"provider": "claude", "fresh": 5}\n')
		with patch.object(quota, "_collect_local_stats_usage", wraps=quota._collect_local_stats_usage) as collect:
			for _ in range(2):
				with reuse.on(), once.reads():
					quota._shared_stats_usage(str(self.root), {}, None)
			self.assertEqual(collect.call_count, 1)
			with open(self.root / "session-stats.jsonl", "a") as f:
				f.write('{"provider": "claude", "fresh": 7, "session": "b"}\n')
			with reuse.on(), once.reads():
				self.assertEqual(quota._shared_stats_usage(str(self.root), {}, None)["claude"]["tokens_24h"], 12)


class Pace(unittest.TestCase):
	"""The page's own functions, run by node."""

	def node(self, body):
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		harness = constant("test-kit-project-names.py", "PAGE_HARNESS") + constant("test-kit-dashboard-page.py", "SERVE")
		with tempfile.TemporaryDirectory() as folder:
			script = Path(folder, "page.js")
			script.write_text(harness + body + "\n})();", encoding="utf-8")
			done = subprocess.run([node, str(script), str(ROOT / "session-master-kit" / "assets" / "v2" / "app.js")],
			                      capture_output=True, text=True, timeout=300)
		self.assertEqual(done.returncode, 0, done.stderr)
		return json.loads(done.stdout)

	def test_pace(self):
		out = self.node("""
const p = view(); p.meta.refresh_seconds = 5; p.layout.refresh = 5; p.shownPanels = [];
const out = {};
p.usedAt = Date.now(); out.used = p.pace();
p.usedAt = Date.now() - 61000; out.idle = p.pace();
p.modal = {kind: 'question'}; out.dialog = p.pace(); p.modal = {kind: null};
p.shownPanels = ['queue']; p.queue.data = {jobs: [{state: 'running'}]}; out.running = p.pace();
p.queue.data = {jobs: [{state: 'done'}]}; out.done = p.pace();
p.layout.refresh = 60; out.slow = p.pace(); p.layout.refresh = 0; out.off = p.pace();
p.layout.refresh = 5; let polls = 0; p.poll = () => polls++; p.timer = 1;
p.used(); p.used(); out.woken = polls;
print(out);
""")
		self.assertEqual(out, {"used": 5, "idle": 15, "dialog": 5, "running": 5, "done": 15, "slow": 60, "off": 0, "woken": 1})

	def test_waiting_asks_the_revision_only(self):
		out = self.node("""
const p = view(); p.layout.refresh = 5; p.shownPanels = []; p.usedAt = 0; p.meta.server_id = 's';
let now = '7', polls = 0, waits = [];
serve = () => [200, {revision: now, server_id: 's'}];
p.poll = () => polls++;
const queue = [];
globalThis.later = (fn, ms) => { waits.push(ms); queue.push(fn); return 1; };
p.later = globalThis.later;
p.revision = '7'; p.schedule();
await queue.shift()(); await queue.shift()(); const quiet = {polls, paths: sent.map(x => x[1])};
await queue.shift()();
const full = polls;
p.schedule(); now = '8'; await queue.pop()();
print({quiet, full, changed: polls, waits});
""")
		self.assertEqual(out["quiet"], {"polls": 0, "paths": ["/revision", "/revision"]})
		self.assertEqual((out["full"], out["changed"]), (1, 2))
		self.assertEqual(out["waits"][:3], [5000, 5000, 5000])

	def test_statistics_do_not_move_the_revision_of_the_live_panels(self):
		out = self.node("""
const p = view(); p.meta.server_id = 's'; p.shownPanels = ['tasks'];
let now = '1';
serve = () => [200, {revision: now, server_id: 's', generated_at: 'g', panels: {tasks: {version: now, data: {open: [], recent_done: []}}, x: {version: now, data: {}}}}];
await p.load(['tasks'], 'live', 100);
now = '2';
await p.load(['x'], 'stats', 100);
const after = p.revision;
await p.load([], 'live', 100);
await p.load(['x'], 'stats', 100);
print({after, alone: p.revision});
""")
		self.assertEqual(out, {"after": "1", "alone": "2"})


if __name__ == "__main__":
	unittest.main()
