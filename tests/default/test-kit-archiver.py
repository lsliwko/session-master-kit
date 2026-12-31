#!/usr/bin/env python3
"""archive-state: inbox, ledger, stats, procs and finished status files are archived by month, a second run changes nothing, unread
inbox posts and open items survive, ids never collide after archiving, a truncated line or non-UTF-8 bytes lose no other row, a writer
appending during the archive keeps its row, and the unit helpers (`_atomic_write_lines`, `_append_jsonl_groups`, `_month_of`,
`_parse_ts`) behave. Temp project and temp state folder only. Usage: python3 -I test-kit-archiver.py [KIT_ROOT]"""
import atexit
import glob, json, os, shutil, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitarch-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
MASTER = os.path.join(PROJ, "session-master-kit", "master.py")
LEDGER = os.path.join(PROJ, "ledger.jsonl")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8", MASTER_LEDGER_FILE=LEDGER, MASTER_QUESTIONS_FILE=os.path.join(PROJ, "q.md"),
           MASTER_TASKS_FILE=os.path.join(PROJ, "t.md"), MASTER_NO_INBOX_HINT="1", MASTER_NO_PLUGINS="1")
HEADER = "import importlib.util,sys,os,json,time\nspec=importlib.util.spec_from_file_location('m',%r)\nM=importlib.util.module_from_spec(spec);sys.modules['m']=M;spec.loader.exec_module(M)\n" % MASTER
INBOX = os.path.join(STATE, "master-inbox.jsonl")
CURSOR = os.path.join(STATE, "master-inbox.cursor")
STATS = os.path.join(STATE, "session-stats.jsonl")
ARCH = os.path.join(STATE, "archive")
OLD = "2026-01-15T10:00"
OLD2 = "2026-02-20T10:00"


def cli(*args, stdin=None):
	"""Run master.py ARGS in the temp project; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
	                   env=ENV, cwd=PROJ, timeout=600)
	return r.returncode, r.stdout, r.stderr


def py(code):
	"""Run CODE after loading master.py as M in the temp project; return stdout (raises on failure)."""
	r = subprocess.run([sys.executable, "-I", "-c", HEADER + code], env=ENV, cwd=PROJ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
	                   timeout=600)
	assert r.returncode == 0, r.stderr[-600:]
	return r.stdout


def wlines(path, rows, raw=False):
	"""Write ROWS (dicts, or raw bytes lines when RAW) to PATH as JSONL."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "wb") as f:
		for r in rows:
			f.write(r if raw else (json.dumps(r) + "\n").encode("utf-8"))


def rtext(path):
	"""Return the text of PATH."""
	with open(path, encoding="utf-8") as f:
		return f.read()


def wtext(path, text):
	"""Write TEXT to PATH."""
	with open(path, "w", encoding="utf-8") as f:
		f.write(text)


def rlines(path):
	"""Return the parsed JSON rows of PATH (invalid lines skipped); [] when absent."""
	out = []
	if not os.path.isfile(path):
		return out
	with open(path, "rb") as f:
		for l in f.read().decode("utf-8", "replace").splitlines():
			try:
				out.append(json.loads(l))
			except ValueError:
				pass
	return out


def tree():
	"""Return {relative path: bytes} of the state folder, the ledger and the docs/archive folders (to compare two runs)."""
	out = {}
	for base in (STATE, PROJ):
		for dp, dn, fn in os.walk(base):
			dn[:] = [d for d in dn if d not in ("session-master-kit", ".claude", "__pycache__")]
			for n in fn:
				if n.endswith((".flock", ".lock")) or n == "master.json":
					continue
				p = os.path.join(dp, n)
				with open(p, "rb") as f:
					out[p] = f.read()
	return out


class Archiver(unittest.TestCase):
	"""archive-state against fixtures with dates in different months."""

	def setUp(self):
		"""Fresh state folder, ledger and master claim for every test."""
		shutil.rmtree(STATE, ignore_errors=True)
		for p in glob.glob(LEDGER + "*") + glob.glob(os.path.join(PROJ, "[qt].md*")) + glob.glob(os.path.join(PROJ, "archive")):
			shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.unlink(p)
		os.makedirs(STATE)
		self.assertEqual(cli("claim", "arch")[0], 0)

	def _inbox(self, n_acked_old=3, unread=2):
		"""Write an inbox of N_ACKED_OLD old posts (two months) acknowledged plus UNREAD fresh unread posts."""
		rows = [{"ts": OLD if i % 2 == 0 else OLD2, "from": "t", "text": "old %d" % i} for i in range(n_acked_old)]
		rows += [{"ts": time.strftime("%Y-%m-%dT%H:%M"), "from": "t", "text": "unread %d" % i} for i in range(unread)]
		wlines(INBOX, rows)
		with open(CURSOR, "w") as f:
			f.write(str(n_acked_old))

	def test_inbox_month_boundary_and_idempotent(self):
		"""Acked posts go to one archive file per month, unread posts stay and keep their order, the cursor is reset, a second run is a no-op."""
		self._inbox(4, 2)
		rc, out, err = cli("archive-state", "--only", "inbox", "--older-than", "1")
		self.assertEqual(rc, 0, err)
		self.assertIn("inbox: archived 4", out)
		jan = rlines(os.path.join(ARCH, "master-inbox-2026-01.jsonl"))
		feb = rlines(os.path.join(ARCH, "master-inbox-2026-02.jsonl"))
		self.assertEqual([p["text"] for p in jan], ["old 0", "old 2"])
		self.assertEqual([p["text"] for p in feb], ["old 1", "old 3"])
		kept = rlines(INBOX)
		self.assertEqual([p["text"] for p in kept], ["unread 0", "unread 1"])
		self.assertEqual(rtext(CURSOR).strip(), "0")
		snap = tree()
		rc, out, err = cli("archive-state", "--only", "inbox", "--older-than", "1")
		self.assertEqual(rc, 0, err)
		self.assertIn("inbox: archived 0", out)
		self.assertEqual(tree(), snap, "a second run changed files")

	def test_inbox_unread_never_archived_and_dry_run(self):
		"""With --older-than 0 every ACKED post goes but no unread one; --dry-run writes nothing."""
		self._inbox(2, 3)
		snap = tree()
		rc, out, err = cli("archive-state", "--only", "inbox", "--older-than", "0", "--dry-run")
		self.assertEqual(rc, 0, err)
		self.assertIn("[DRY-RUN] inbox: archived 2", out)
		self.assertEqual(tree(), snap, "dry-run wrote files")
		cli("archive-state", "--only", "inbox", "--older-than", "0")
		self.assertEqual(len(rlines(INBOX)), 3)

	def test_inbox_truncated_line_and_non_utf8(self):
		"""A cut last line stays a placeholder (not dropped, no traceback); a non-UTF-8 byte inside a post does not stop the run."""
		raw = [json.dumps({"ts": OLD, "from": "t", "text": "a"}).encode() + b"\n",
		       b'{"ts": "2026-01-10T10:00", "from": "t", "text": "caf\xe9\xff"}\n',
		       b'{"ts": "2026-01-16T10:00", "from": "t", "te']
		wlines(INBOX, raw, raw=True)
		with open(CURSOR, "w") as f:
			f.write("1")
		rc, out, err = cli("archive-state", "--only", "inbox", "--older-than", "1")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)
		kept = rlines(INBOX)
		self.assertEqual(len(kept), 2, "the cut post and the one after the cursor must both stay")
		self.assertEqual([p["text"] for p in rlines(os.path.join(ARCH, "master-inbox-2026-01.jsonl"))], ["a"])

	def test_ledger_closed_archived_open_kept_ids_never_collide(self):
		"""Archive marks retain full history and prevent ID reuse. Repeating the command is a no-op."""
		cli("t-add", "--title", "one", "first task")
		cli("t-add", "--title", "two", "second task")
		cli("q-add", "--title", "qq", "a question")
		cli("t-done", "1", "finished one")
		rows = rlines(LEDGER)
		for r in rows:
			for key, value in r["put"].items():
				if key.split("/")[0] == "T1":
					for k in ("ts", "date"):
						if value.get(k):
							value[k] = OLD + ":00Z" if k == "ts" else OLD[:10]
		wlines(LEDGER, rows)
		tkit.drop_ledger_database(state=STATE)	# accept the rewritten file
		rc, out, err = cli("archive-state", "--only", "ledger", "--older-than", "1")
		self.assertEqual(rc, 0, err)
		self.assertIn("archived 1 closed item", out)
		self.assertEqual(rlines(LEDGER)[:-1], rows)
		self.assertEqual(set(rlines(LEDGER)[-1]["put"]), {"archive/T1"})
		records, revisions = lf.modules()
		left = records.active(revisions.load(LEDGER))
		self.assertTrue(any(r["event"] == "watermark" for r in left))
		ids_left = {(r["kind"], r["id"]) for r in left if r["id"]}
		self.assertIn(("t", 2), ids_left)
		self.assertIn(("q", 1), ids_left)
		self.assertNotIn(("t", 1), ids_left)
		cli("t-done", "2", "finished two")
		cli("archive-state", "--only", "ledger", "--older-than", "0")
		rc, out, err = cli("t-add", "--title", "three", "third task")
		self.assertEqual(rc, 0, err)
		self.assertIn("T3", out, "an archived id was reused: " + out)
		snap = tree()
		rc, out, err = cli("archive-state", "--only", "ledger", "--older-than", "1")
		self.assertEqual(rc, 0, err)
		self.assertIn("archived 0 closed item", out)
		self.assertEqual(tree(), snap, "second ledger run changed files")

	def test_ledger_truncated_line_loses_no_other_event(self):
		"""A cut last line was never saved: the writer moves it aside unchanged, every saved event stays and archival goes on."""
		cli("t-add", "--title", "a", "task a")
		cli("t-add", "--title", "b", "task b")
		cli("t-done", "1", "finished one")
		saved = rlines(LEDGER)
		cut = b'{"ts": "2026-01-01T00:00", "event": "ad'
		with open(LEDGER, "ab") as f:
			f.write(cut)
		rc, out, err = cli("archive-state", "--only", "ledger", "--older-than", "0")
		self.assertEqual(rc, 0, err)
		self.assertNotIn("Traceback", err)
		self.assertIn("never saved", err)
		kept = glob.glob(os.path.join(STATE, "ledger-store", "*.sqlite.cut-*"))
		self.assertEqual(len(kept), 1, kept)
		with open(kept[0], "rb") as f:
			self.assertEqual(f.read(), cut)
		self.assertIn("archived 1 closed item", out)
		self.assertEqual(rlines(LEDGER)[:-1], saved)
		self.assertEqual(set(rlines(LEDGER)[-1]["put"]), {"archive/T1"})
		self.assertNotIn(cut, tkit.read(LEDGER).encode("utf-8"))

	def test_stats_rollup_and_row_appended_during_archive(self):
		"""Old stats rows leave a monthly rollup with the exact totals; a row appended between the read and the rewrite is kept (unit call)."""
		rows = [{"provider": "claude", "start": OLD, "requests": 2, "input": 10, "output": 5, "total_in": 10, "fresh": 10},
		        {"provider": "claude", "start": "2026-01-20T10:00", "requests": 3, "input": 20, "output": 7, "total_in": 20, "fresh": 20},
		        {"provider": "codex", "start": OLD2, "requests": 1, "input": 4, "output": 1, "total_in": 4, "fresh": 4},
		        {"provider": "claude", "start": time.strftime("%Y-%m-%dT%H:%M"), "requests": 9, "input": 1, "output": 1}]
		wlines(STATS, rows)
		rc, out, err = cli("archive-state", "--only", "stats", "--older-than", "1")
		self.assertEqual(rc, 0, err)
		left = rlines(STATS)
		roll = {(r["provider"], r["start"][:7]): r for r in left if r.get("kind") == "archive_rollup"}
		self.assertEqual(roll[("claude", "2026-01")]["requests"], 5)
		self.assertEqual(roll[("claude", "2026-01")]["input"], 30)
		self.assertEqual(roll[("claude", "2026-01")]["rows_archived"], 2)
		self.assertEqual(roll[("codex", "2026-02")]["requests"], 1)
		self.assertEqual(len([r for r in left if r.get("kind") != "archive_rollup"]), 1)
		self.assertEqual(len(rlines(os.path.join(ARCH, "session-stats-2026-01.jsonl"))), 2)
		snap = tree()
		cli("archive-state", "--only", "stats", "--older-than", "1")
		self.assertEqual(tree(), snap, "second stats run changed files (rollups archived again?)")

	def test_stats_append_during_rewrite_kept(self):
		"""A row appended by another writer after the archiver read the file is re-read before the rewrite and survives."""
		wlines(STATS, [{"provider": "claude", "start": OLD, "requests": 1, "input": 1}])
		code = ("import builtins\n_orig=M.archiver_mod if hasattr(M,'archiver_mod') else None\nA=M._submod('archiver')\n"
		        "w=A._append_jsonl_groups\n"
		        "def hook(d,p,g):\n    r=w(d,p,g)\n    open(%r,'ab').write(b'{\"provider\": \"claude\", \"start\": \"2099-01-01T00:00\", \"requests\": 42}\\n')\n    return r\n"
		        "A._append_jsonl_groups=hook\nprint(A._archive_stats(time.time()-86400))\n") % STATS
		py(code)
		texts = [r for r in rlines(STATS) if r.get("requests") == 42]
		self.assertEqual(len(texts), 1, "the row appended during the archive was lost")

	def test_procs_finished_archived_running_kept(self):
		"""Finished registry entries older than the cutoff go to procs-YYYY-MM.jsonl, running ones stay, second run no-op."""
		entries = [{"pid": 1, "what": "run", "added": OLD}, {"pid": 2, "what": "done-old", "done": OLD, "added": OLD},
		           {"pid": 3, "what": "done-feb", "ended": OLD2, "added": OLD2},
		           {"pid": 4, "what": "done-new", "done": time.strftime("%Y-%m-%dT%H:%M"), "added": OLD}]
		py("M.write_procs(%r)\n" % entries)
		rc, out, err = cli("archive-state", "--only", "procs", "--older-than", "1")
		self.assertEqual(rc, 0, err)
		self.assertIn("procs: archived 2, kept 2", out)
		self.assertEqual([e["what"] for e in rlines(os.path.join(ARCH, "procs-2026-01.jsonl"))], ["done-old"])
		self.assertEqual([e["what"] for e in rlines(os.path.join(ARCH, "procs-2026-02.jsonl"))], ["done-feb"])
		rc, out, err = cli("archive-state", "--only", "procs", "--older-than", "1")
		self.assertIn("procs: archived 0", out)

	def test_files_finished_status_archived_unfinished_kept(self):
		"""A status file whose last line is STATUS: DONE moves to archive/YYYY-MM, a running one stays; the matching brief moves with it."""
		sd = os.path.join(PROJ, "docs", "agent-status")
		bd = os.path.join(PROJ, "session-master-kit", "briefs")
		os.makedirs(sd, exist_ok=True)
		os.makedirs(bd, exist_ok=True)
		wtext(os.path.join(sd, "jobdone-20260101.md"), "Hard rules read: yes\nSTATUS: DONE\n")
		wtext(os.path.join(sd, "jobrun-20260101.md"), "Hard rules read: yes\nworking\n")
		wtext(os.path.join(bd, "jobdone-20260101.md"), "brief\n")
		old = time.time() - 90 * 86400
		for f in glob.glob(os.path.join(sd, "*.md")):
			os.utime(f, (old, old))
		try:
			rc, out, err = cli("archive-state", "--only", "files", "--older-than", "30")
			self.assertEqual(rc, 0, err)
			self.assertTrue(os.path.exists(os.path.join(sd, "jobrun-20260101.md")))
			self.assertFalse(os.path.exists(os.path.join(sd, "jobdone-20260101.md")))
			self.assertTrue(glob.glob(os.path.join(sd, "archive", "*", "jobdone-20260101.md")))
			self.assertTrue(glob.glob(os.path.join(bd, "archive", "*", "jobdone-20260101.md")))
		finally:
			shutil.rmtree(os.path.join(PROJ, "docs"), ignore_errors=True)
			for f in glob.glob(os.path.join(bd, "*20260101*")) + glob.glob(os.path.join(bd, "archive")):
				shutil.rmtree(f, ignore_errors=True) if os.path.isdir(f) else os.unlink(f)

	def test_cli_validation_and_master_only(self):
		"""Bad arguments exit non-zero with a usage text; a non-master session is blocked unless --dry-run."""
		self.assertNotEqual(cli("archive-state", "--only", "bogus")[0], 0)
		rc, out, err = cli("archive-state", "--older-than", "-3")
		self.assertNotEqual(rc, 0)
		self.assertIn("non-negative", out + err)
		self.assertNotEqual(cli("archive-state", "stray")[0], 0)
		sleeper = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
		try:
			lock = os.path.join(STATE, "master.json")
			j = json.load(open(lock))
			j["pid"] = sleeper.pid
			j.pop("start", None)
			j.pop("lstart", None)
			j["started_epoch"] = time.time()
			json.dump(j, open(lock, "w"))
			rc, out, err = cli("archive-state", "--only", "inbox")
			self.assertNotEqual(rc, 0, "a session that is not the master archived: " + out)
			self.assertIn("BLOCKED", out + err)
			self.assertEqual(cli("archive-state", "--only", "inbox", "--dry-run")[0], 0)
		finally:
			sleeper.kill()
			sleeper.wait()


class Units(unittest.TestCase):
	"""Pure helpers of archiver.py."""

	@classmethod
	def setUpClass(cls):
		"""Load master.py and the archiver submodule in a subprocess-free way against the temp state."""
		cls.out = None

	def test_helpers(self):
		"""_month_of, _parse_ts, _parse_jsonl_bytes, _atomic_write_lines and _append_jsonl_groups on edge input."""
		out = py("A=M._submod('archiver')\n"
		         "print(json.dumps([A._month_of('2026-03-04T10:00'), A._month_of('', 0), A._month_of(None, 86400*40),\n"
		         "  A._parse_ts(''), A._parse_ts(None), A._parse_ts('garbage'), A._parse_ts('2026-01-02') is not None,\n"
		         "  A._parse_ts('2026-01-02 10:00') is not None, len(A._parse_jsonl_bytes(b'{\"a\":1}\\n\\nnot json\\n[1]\\n{\"b\":2}\\n\\xff\\xfe{\"c\":3}\\n'))]))\n"
		         "d=os.path.join(M.STATE,'ut');os.makedirs(d,exist_ok=True)\nf=os.path.join(d,'x.jsonl')\n"
		         "A._atomic_write_lines(f,[{'k':'\\u00e9'},{'k':2}])\nprint(open(f,encoding='utf-8').read().count(chr(10)))\n"
		         "w=A._append_jsonl_groups(os.path.join(d,'a'),'p',{'2026-01':[{'a':1}],'2026-02':[]})\nprint(len(w),os.path.basename(w[0]))\n"
		         "A._append_jsonl_groups(os.path.join(d,'a'),'p',{'2026-01':[{'a':2}]})\nprint(open(w[0]).read().count(chr(10)))\n"
		         "print(len([n for n in os.listdir(d) if '.tmp' in n]))\n").splitlines()
		res = json.loads(out[0])
		self.assertEqual(res[0], "2026-03")
		self.assertRegex(res[1], r"^\d{4}-\d{2}$")
		self.assertRegex(res[2], r"^\d{4}-\d{2}$")
		self.assertEqual(res[3:6], [None, None, None])
		self.assertEqual(res[6:8], [True, True])
		self.assertEqual(res[8], 2, "dict rows only: bad lines, non-objects and a garbage-prefixed line skipped")
		self.assertEqual(out[1], "2")
		self.assertEqual(out[2], "1 p-2026-01.jsonl", "an empty month must not create a file")
		self.assertEqual(out[3], "2", "append twice = two lines")
		self.assertEqual(out[4], "0", "no temp file left behind")


if __name__ == "__main__":
	unittest.main(verbosity=2)
