#!/usr/bin/env python3
"""Garbage hook payloads: every kit hook entry point (master.py hooks and the stand-alone hook scripts) fed empty stdin, broken JSON,
non-object JSON, binary, non-UTF-8 text, a 5 MB payload and objects with missing or wrongly typed fields must exit 0 (fail open) within
a few seconds, print no traceback and never print a deny decision. Only write-gate-hook.py may exit 2, and only for protected paths.
Usage: python3 -I test-kit-hook-payloads.py [KIT_ROOT]"""
import atexit
import json, os, shutil, subprocess, sys, tempfile, time, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="kithookpay-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj with space")
os.makedirs(os.path.join(PROJ, ".claude"))
shutil.copytree(ROOT / "session-master-kit", os.path.join(PROJ, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
KIT = os.path.join(PROJ, "session-master-kit")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=os.path.join(TMP, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8", MASTER_QUESTIONS_FILE=os.path.join(TMP, "q.md"),
           MASTER_TASKS_FILE=os.path.join(TMP, "t.md"), WRITE_GATE_FLAG=os.path.join(TMP, "gate.on"))
for k in ("MASTER_NO_PLUGINS",):
	ENV.pop(k, None)
DENIES = {("agent-brief-hook.py", "agent-no-prompt")}
LIMIT = 8.0	# seconds; a hook runs on every tool call, so it must stay fast even for a 5 MB payload

HOOKS = [("master.py hook", ["master.py", "hook"]), ("master.py prompt-hook", ["master.py", "prompt-hook"]),
         ("master.py post-hook", ["master.py", "post-hook"]), ("master.py session-hook", ["master.py", "session-hook"]),
         ("master.py event-hook", ["master.py", "event-hook"]), ("master.py stop-hook", ["master.py", "stop-hook"]),
         ("master.py agent-hook", ["master.py", "agent-hook"]), ("write-gate-hook.py", ["write-gate-hook.py"]),
         ("agent-brief-hook.py", ["agent-brief-hook.py"]), ("reread-guard-hook.py", ["reread-guard-hook.py"]),
         ("context-cap-hook.py", ["context-cap-hook.py"]), ("main-context-hook.py", ["main-context-hook.py"]),
         ("codex-patch-hook.py", ["codex-patch-hook.py"])]

BIG = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo " + "x" * (5 * 1024 * 1024)}, "session_id": "s"}).encode()
PAYLOADS = [("empty", b""), ("brace", b"{"), ("array", b"[]"), ("null", b"null"), ("number", b"42"), ("string", b'"x"'),
            ("binary", bytes(range(256)) * 40), ("non-utf8", b'{"tool_name":"Bash","tool_input":{"command":"\xff\xfe\x80"}}'),
            ("bom", b'\xef\xbb\xbf{"tool_name":"Bash"}'), ("big-5MB", BIG),
            ("no-tool-input", b'{"tool_name":"Edit"}'), ("null-tool-input", b'{"tool_name":"Edit","tool_input":null}'),
            ("str-tool-input", b'{"tool_name":"Bash","tool_input":"ls"}'), ("list-tool-input", b'{"tool_name":"Write","tool_input":[1,2]}'),
            ("int-fields", b'{"tool_name":7,"tool_input":{"file_path":5,"command":9},"session_id":3,"transcript_path":8}'),
            ("agent-no-prompt", b'{"tool_name":"Agent","tool_input":{"prompt":null,"subagent_type":[]},"tool_response":7}'),
            ("transcript-missing", b'{"transcript_path":"/nonexistent/x.jsonl","stop_hook_active":false}'),
            ("transcript-dir", ('{"transcript_path":%s}' % json.dumps(TMP)).encode())]


def run(argv, payload):
	"""Run one hook command with PAYLOAD on stdin; return (exit code, stdout, stderr, seconds)."""
	t = time.time()
	r = subprocess.run([sys.executable, "-I"] + [os.path.join(KIT, argv[0])] + argv[1:], input=payload, stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=ENV, cwd=PROJ, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace"), time.time() - t


class HookPayloads(unittest.TestCase):
	"""Every hook survives every garbage payload: exit 0, quick, no traceback, no deny."""

	@classmethod
	def setUpClass(cls):
		"""Run the whole hook x payload matrix once, in parallel."""
		jobs = [(h, p) for h in HOOKS for p in PAYLOADS]
		with ThreadPoolExecutor(6) as ex:
			cls.results = dict(zip([(h[0], p[0]) for h, p in jobs], ex.map(lambda hp: run(hp[0][1], hp[1][1]), jobs)))

	def test_exit_zero_no_traceback_no_deny(self):
		"""Check: all hook x payload combinations exit 0 without a traceback or a deny decision."""
		bad = []
		for (hook, pname), (rc, out, err, sec) in sorted(self.results.items()):
			if (hook, pname) in DENIES:	# a brief without the hard-rules text is blocked on purpose: exit 2 and a clean reason
				if rc != 2 or "Traceback" in err:
					bad.append("%s / %s: expected a clean block, got exit %s: %s" % (hook, pname, rc, err[-200:].strip()))
				continue
			if rc != 0:
				bad.append("%s / %s: exit %s: %s" % (hook, pname, rc, (err or out)[-200:].strip()))
			elif "Traceback" in err or "Traceback" in out:
				bad.append("%s / %s: traceback: %s" % (hook, pname, err[-300:].strip()))
			elif '"deny"' in out or '"block"' in out or "BLOCKED" in out:
				bad.append("%s / %s: deny/block printed: %s" % (hook, pname, out[:200]))
		self.assertEqual(bad, [], "\n" + "\n".join(bad))

	def test_fast(self):
		"""Check: no hook takes longer than the limit, also for the 5 MB payload. The matrix runs six at once, so a slow one is measured again alone."""
		argv, data = dict(HOOKS), dict(PAYLOADS)
		again = {(h, p): run(argv[h], data[p])[3] for (h, p), res in sorted(self.results.items()) if res[3] > LIMIT}
		slow = ["%s / %s: %.1f s" % (h, p, s) for (h, p), s in again.items() if s > LIMIT]
		self.assertEqual(slow, [], "\n" + "\n".join(slow))

	def test_write_gate_blocks_only_protected_paths(self):
		"""Check: with the gate on, write-gate-hook.py exits 2 for a path inside a gated folder and 0 for the same call elsewhere."""
		cfg = {"gate_dirs": ["gated/"], "gate_install_command": "tools/install.py"}
		Path(KIT, "session-master-config.json").write_text(json.dumps(cfg))
		Path(ENV["WRITE_GATE_FLAG"]).write_text("on")
		try:
			ev = lambda p: json.dumps({"tool_name": "Write", "tool_input": {"file_path": p}}).encode()
			self.assertEqual(run(["write-gate-hook.py"], ev(os.path.join(PROJ, "gated", "a.png")))[0], 2)
			self.assertEqual(run(["write-gate-hook.py"], ev(os.path.join(PROJ, "free", "a.png")))[0], 0)
			for name, pl in PAYLOADS:
				self.assertEqual(run(["write-gate-hook.py"], pl)[0], 0, "gate on, payload %s must fail open" % name)
		finally:
			os.unlink(ENV["WRITE_GATE_FLAG"])
			os.unlink(os.path.join(KIT, "session-master-config.json"))

	def test_master_lock_corrupt_hook_fails_open(self):
		"""Check: a corrupt master lock file never makes the PreToolUse hook block (fail open)."""
		os.makedirs(os.path.join(TMP, "state"), exist_ok=True)
		lock = os.path.join(TMP, "state", "master.json")
		Path(lock).write_bytes(b"\x00\xff{{{")
		try:
			ev = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo hi"}}).encode()
			rc, out, err, _ = run(["master.py", "hook"], ev)
			self.assertEqual(rc, 0, err)
			self.assertNotIn("deny", out)
		finally:
			os.unlink(lock)


if __name__ == "__main__":
	unittest.main(verbosity=2)
