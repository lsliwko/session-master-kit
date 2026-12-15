#!/usr/bin/env python3
"""Tests of state_files.py, the read/write/lock operations of every state file: damaged, unreadable and missing files, the lock for
commands and hooks on POSIX and (with a fake msvcrt) on Windows, parallel writers in separate processes, JSONL lines that are kept, and
the callers with rules of their own (providers, archiver, session statistics, quota overrides).
Usage: python3 -I tests/test-kit-state-files.py [KIT_ROOT]"""
import contextlib
import glob
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KIT = os.path.join(ROOT, "session-master-kit")
BASE = os.path.realpath(tempfile.mkdtemp(prefix="smk-state-files-"))


def load(name, filename):
	"""Load the kit file FILENAME as the module NAME."""
	spec = importlib.util.spec_from_file_location(name, os.path.join(KIT, filename))
	mod = importlib.util.module_from_spec(spec)
	sys.modules[name] = mod
	spec.loader.exec_module(mod)
	return mod


PC = load("smk_platform_compat", "platform_compat.py")
SF = PC.state_files()

WORKER = """
import importlib.util, sys
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("smk_platform_compat", sys.argv[1])
PC = importlib.util.module_from_spec(spec)
sys.modules["smk_platform_compat"] = PC
spec.loader.exec_module(PC)
SF = PC.state_files()
mode, path, me, n = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
for i in range(n):
	if mode == "update":
		def add(d):
			d["n"] = d.get("n", 0) + 1
			d["%s-%d" % (me, i)] = 1
			return d
		SF.update_json(path, add, fsync=False)
	else:
		with SF.locked(path):
			SF.append_jsonl(path, [{"by": me, "i": i}])
"""


def put(path, data):
	"""Write the bytes DATA to PATH."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "wb") as f:
		f.write(data)


def get(path):
	"""Return the bytes of PATH."""
	with open(path, "rb") as f:
		return f.read()


class Case(unittest.TestCase):
	"""A fresh folder per test; stderr is collected in self.err."""

	def setUp(self):
		"""Create the folder and redirect stderr."""
		self.dir = tempfile.mkdtemp(dir=BASE)
		self.path = os.path.join(self.dir, "state.json")
		self.err = io.StringIO()
		redirect = contextlib.redirect_stderr(self.err)
		redirect.__enter__()
		self.addCleanup(redirect.__exit__, None, None, None)

	def copies(self, tag="corrupt"):
		"""Return the backups of self.path."""
		return sorted(glob.glob(self.path + "." + tag + "-*"))

	def no_temp(self):
		"""No temp file is left in the folder."""
		self.assertEqual([n for n in os.listdir(self.dir) if ".tmp." in n], [])


class Json(Case):
	"""read_json, write_json and update_json."""

	def test_read(self):
		"""Missing, damaged and wrong-type files give the default and stay as they are."""
		self.assertEqual(SF.read_json(self.path, {"d": 1}), {"d": 1})
		for bad in (b'{"a": 1', b"", b"\xff\xfe", b"[" * 100000):
			put(self.path, bad)
			self.assertEqual(SF.load_json(self.path)[0], "damaged")
			self.assertIsNone(SF.read_json(self.path))
			self.assertEqual(get(self.path), bad)
		put(self.path, b"[1]")
		self.assertEqual(SF.read_json(self.path, {}, dict), {})
		self.assertEqual(SF.read_json(self.path), [1])
		self.assertEqual(self.copies(), [])

	def test_write_backs_up_a_damaged_file_once(self):
		"""The damaged bytes are in the copy, the report names it, an identical copy is reused and a different one gets its own name."""
		for _ in range(2):
			put(self.path, b'{"cut": ')
			SF.write_json(self.path, {"a": 1})
			self.assertEqual(SF.read_json(self.path), {"a": 1})
		self.assertEqual([get(c) for c in self.copies()], [b'{"cut": '])
		self.assertEqual(self.err.getvalue().count(self.copies()[0]), 1)
		put(self.path, b'{"other": ')
		SF.write_json(self.path, {"a": 2})
		self.assertEqual(sorted(get(c) for c in self.copies()), [b'{"cut": ', b'{"other": '])
		self.no_temp()

	def test_unreadable_is_never_overwritten(self):
		"""An OS error on the read: commands get OSError, a hook goes on, the file keeps its bytes."""
		put(self.path, b'{"keep": 1}')
		with mock.patch.object(SF, "_read_bytes", side_effect=PermissionError(13, "denied")):
			self.assertRaises(OSError, SF.write_json, self.path, {"a": 1})
			self.assertRaises(OSError, SF.update_json, self.path, lambda d: {"a": 1})
			self.assertEqual(SF.update_json(self.path, lambda d: {"a": 1}, hook=True), {"a": 1})
		self.assertEqual(get(self.path), b'{"keep": 1}')

	def test_failed_backup_stops_the_write(self):
		"""When the damaged file cannot be copied, it is not replaced."""
		put(self.path, b"{")
		with mock.patch.object(SF, "backup_damaged", side_effect=OSError("disk full")):
			self.assertRaises(OSError, SF.write_json, self.path, {"a": 1})
		self.assertEqual(get(self.path), b"{")

	def test_failed_replace_leaves_no_temp_file(self):
		"""The old file and no temp file remain; a hook does not see the error."""
		put(self.path, b'{"keep": 1}')
		with mock.patch.object(PC, "replace_atomic", side_effect=PermissionError("in use")):
			self.assertRaises(OSError, SF.write_json, self.path, {"a": 1})
			self.assertRaises(OSError, SF.update_json, self.path, lambda d: {"a": 1})
			SF.update_json(self.path, lambda d: {"a": 1}, hook=True)
		self.assertEqual(get(self.path), b'{"keep": 1}')
		self.no_temp()

	def test_update(self):
		"""The state of a missing and of a damaged file is the default; None leaves the file alone."""
		self.assertEqual(SF.update_json(self.path, lambda d: dict(d, a=1)), {"a": 1})
		SF.update_json(self.path, lambda d: dict(d, b=2))
		self.assertEqual(SF.read_json(self.path), {"a": 1, "b": 2})
		put(self.path, b"[]")
		self.assertIsNone(SF.update_json(self.path, lambda d: None))
		self.assertEqual((get(self.path), self.copies()), (b"[]", []))
		SF.update_json(self.path, lambda d: dict(d, c=3), tag="damaged")
		self.assertEqual(SF.read_json(self.path), {"c": 3})
		self.assertEqual([get(c) for c in self.copies("damaged")], [b"[]"])
		SF.update_json(os.path.join(self.dir, "list.json"), lambda rows: rows + [1], default=[])
		self.assertEqual(SF.read_json(os.path.join(self.dir, "list.json")), [1])

	def test_error_in_the_function(self):
		"""An exception of FN reaches the caller, the file stays and the lock is free again."""
		put(self.path, b'{"keep": 1}')
		for hook in (False, True):
			with self.assertRaises(KeyError):
				SF.update_json(self.path, lambda d: d["no"], hook=hook)
		SF.update_json(self.path, lambda d: d, wait=0)
		self.assertEqual(SF.read_json(self.path), {"keep": 1})


class Lock(Case):
	"""A lock that another process (here: another open file) holds."""

	def held(self):
		"""Hold the lock of self.path until the test ends."""
		f = open(self.path + ".lock", "a+")
		self.addCleanup(f.close)
		self.assertTrue(PC.lock_try(f))
		return f

	def check(self):
		"""A command fails, a hook skips the write after a short wait, and both work once the lock is free."""
		put(self.path, b'{"keep": 1}')
		f = self.held()
		with self.assertRaises(SF.LockTimeout) as cm:
			SF.update_json(self.path, lambda d: {"a": 1}, wait=0.05)
		self.assertIn(self.path + ".lock", str(cm.exception))
		calls, t0 = [], time.monotonic()
		with mock.patch.object(SF, "HOOK_WAIT", 0.1):
			self.assertEqual(SF.update_json(self.path, lambda d: calls.append(dict(d)) or {"a": 1}, hook=True), {"a": 1})
		self.assertLess(time.monotonic() - t0, 2)
		self.assertEqual(calls, [{"keep": 1}])
		self.assertEqual(get(self.path), b'{"keep": 1}')
		f.close()
		SF.update_json(self.path, lambda d: dict(d, a=1), wait=0.5)
		self.assertEqual(SF.read_json(self.path), {"keep": 1, "a": 1})

	def test_this_system(self):
		"""The real lock of this system."""
		self.check()

	def test_windows(self):
		"""The same rules with the Windows branch: msvcrt.locking refuses a byte that another open file holds."""
		owners = {}

		def locking(fd, mode, nbytes):
			"""Fake msvcrt.locking on inode level; a closed owner has lost its lock."""
			st = os.fstat(fd)
			key = (st.st_dev, st.st_ino)
			if mode == fake.LK_UNLCK:
				owners.pop(key, None)
				return
			owner = owners.get(key)
			if owner is not None and not owner.closed:
				raise OSError(36, "deadlock avoided")
			owners[key] = files[fd]

		fake = types.SimpleNamespace(LK_LOCK=1, LK_NBLCK=2, LK_RLCK=3, LK_NBRLCK=4, LK_UNLCK=0, locking=locking)
		files, real = {}, PC.lock_try

		def lock_try(f):
			"""Remember the file object of the descriptor, then run the real function."""
			files[f.fileno()] = f
			return real(f)

		with mock.patch.dict(sys.modules, {"msvcrt": fake}), mock.patch.object(PC, "PLATFORM", "win32"), mock.patch.object(PC, "lock_try", lock_try):
			self.assertTrue(PC.is_windows())
			self.check()
		self.assertTrue(owners, "the fake msvcrt was not used")

	def test_windows_read_during_a_replace(self):
		"""A sharing violation is retried on Windows and an error elsewhere."""
		put(self.path, b'{"a": 1}')
		real, fails = open, [2]

		def busy(*a, **kw):
			"""Refuse the first two opens."""
			if fails[0]:
				fails[0] -= 1
				raise PermissionError(13, "in use")
			return real(*a, **kw)

		for windows, status in ((True, "ok"), (False, "unreadable")):
			fails[0] = 2
			with mock.patch.object(PC, "is_windows", lambda w=windows: w), mock.patch.object(SF, "open", busy, create=True):
				self.assertEqual(SF.load_json(self.path)[0], status)

	def test_lock_file_cannot_be_opened(self):
		"""A folder in place of the lock file: error for a command, no write for a hook."""
		os.mkdir(self.path + ".lock")
		self.assertRaises(OSError, SF.update_json, self.path, lambda d: {"a": 1})
		self.assertEqual(SF.update_json(self.path, lambda d: {"a": 1}, hook=True), {"a": 1})
		self.assertFalse(os.path.exists(self.path))


class Parallel(Case):
	"""Writers in separate processes and threads."""

	def run_workers(self, mode, path, workers=4, n=25):
		"""Run WORKERS processes that write N times each."""
		procs = [subprocess.Popen([sys.executable, "-I", "-c", WORKER, os.path.join(KIT, "platform_compat.py"), mode, path, "w%d" % w, str(n)],
			stderr=subprocess.PIPE) for w in range(workers)]
		for p in procs:
			err = p.communicate(timeout=120)[1]
			self.assertEqual(p.returncode, 0, err)

	def test_updates(self):
		"""No update is lost."""
		self.run_workers("update", self.path)
		state = SF.read_json(self.path)
		self.assertEqual((state["n"], len(state)), (100, 101))
		self.no_temp()

	def test_appends(self):
		"""Every row is on its own line."""
		path = os.path.join(self.dir, "log.jsonl")
		self.run_workers("append", path)
		lines = SF.read_jsonl(path, SF.is_object)
		self.assertEqual(len({(r["by"], r["i"]) for _, r, _ in lines}), 100)

	def test_threads(self):
		"""Threads of one process exclude each other too."""
		def work():
			"""Count up ten times."""
			for _ in range(10):
				SF.update_json(self.path, lambda d: {"n": d.get("n", 0) + 1}, fsync=False)
		threads = [threading.Thread(target=work) for _ in range(5)]
		for t in threads:
			t.start()
		for t in threads:
			t.join()
		self.assertEqual(SF.read_json(self.path), {"n": 50})


class Jsonl(Case):
	"""read_jsonl, append_jsonl and rewrite_jsonl."""

	def setUp(self):
		"""Use a JSONL file."""
		super().setUp()
		self.path = os.path.join(self.dir, "log.jsonl")

	def test_bad_lines_are_skipped_reported_once_and_kept(self):
		"""Cut, non-UTF-8 and non-object lines have no row; a rewrite writes them back unchanged."""
		bad = [b'{"cut":', b'{"a": "\xff"}', b"[1]"]
		put(self.path, b'{"a": 1}\n' + b"\n".join(bad) + b'\n\n{"a": 2}\r\n')
		self.assertEqual(SF.read_rows(self.path), [{"a": 1}, {"a": 2}])
		SF.read_rows(self.path)
		self.assertEqual(self.err.getvalue().count("3 damaged line(s)"), 1)
		lines = SF.read_jsonl(self.path, SF.is_object)
		self.assertEqual([i for i, r, _ in lines if r is None], [2, 3, 4])
		SF.rewrite_jsonl(self.path, [raw if r is None else r for _, r, raw in lines])
		self.assertEqual(get(self.path), b'{"a": 1}\n' + b"\n".join(bad) + b'\n{"a": 2}\n')

	def test_line_separators_inside_a_text(self):
		"""U+2028 and U+0085 in a string do not split the row."""
		row = {"text": "one two\u0085three"}
		SF.append_jsonl(self.path, [row], ensure_ascii=False)
		self.assertEqual(SF.read_rows(self.path), [row])

	def test_append_after_a_cut_line(self):
		"""The cut line stays on its own line, the new row is readable."""
		put(self.path, b'{"a": 1}\n{"b": ')
		SF.append_jsonl(self.path, [{"c": 3}], fsync=True)
		self.assertEqual(get(self.path), b'{"a": 1}\n{"b": \n{"c": 3}\n')
		SF.append_jsonl(self.path, [])
		SF.append_jsonl(self.path, [b"raw", {"d": 4}])
		self.assertTrue(get(self.path).endswith(b'{"c": 3}\nraw\n{"d": 4}\n'))

	def test_missing_and_unreadable(self):
		"""A missing file has no rows; another OS error is raised by read_jsonl and gives no rows in read_rows."""
		self.assertEqual((SF.read_jsonl(self.path), SF.read_rows(self.path)), ([], []))
		os.mkdir(self.path)
		self.assertRaises(OSError, SF.read_jsonl, self.path)
		self.assertEqual(SF.read_rows(self.path), [])


class Callers(Case):
	"""Callers whose handling of damaged files or missed locks is part of the policy."""

	@classmethod
	def setUpClass(cls):
		"""Load the provider registry the way the kit scripts do."""
		spec = importlib.util.spec_from_file_location("smk_providers", os.path.join(KIT, "providers", "__init__.py"),
			submodule_search_locations=[os.path.join(KIT, "providers")])
		cls.P = importlib.util.module_from_spec(spec)
		sys.modules["smk_providers"] = cls.P
		spec.loader.exec_module(cls.P)

	def test_providers_update_for_hooks_and_commands(self):
		"""providers.locked_json_update skips the write without the lock; with hook=False it raises."""
		put(self.path, b'{"keep": 1}')
		with open(self.path + ".lock", "a+") as f, mock.patch.object(SF, "HOOK_WAIT", 0.05), mock.patch.object(SF, "COMMAND_WAIT", 0.05):
			self.assertTrue(PC.lock_try(f))
			self.P.locked_json_update(self.path, lambda d: {"a": 1})
			self.assertRaises(OSError, self.P.locked_json_update, self.path, lambda d: {"a": 1}, hook=False)
		self.assertEqual(get(self.path), b'{"keep": 1}')

	def archiver(self):
		"""Load archiver.py with a minimal main module whose state folder is self.dir."""
		mod = load("t_state_files_archiver", "archiver.py")
		mod.M = types.SimpleNamespace(PC=PC, P=self.P, STATE=self.dir, _submod=lambda name: types.SimpleNamespace(_epoch=lambda s: None))
		return mod

	def test_archive_stats_keeps_damaged_lines(self):
		"""The rewrite of the statistics keeps a damaged line and waits for the lock of session-stats.py."""
		arch = self.archiver()
		stats = os.path.join(self.dir, "session-stats.jsonl")
		row = {"session": "s1", "provider": "claude", "ts": "2026-01-10T10:00", "start": "2026-01-10T10:00", "end": "2026-01-10T11:00"}
		put(stats, json.dumps(row).encode() + b'\n{"cut": \n')
		with open(stats + ".lock", "a+") as f, mock.patch.object(SF.locked.__init__, "__defaults__", (0.05, ".lock")):
			self.assertTrue(PC.lock_try(f))
			self.assertRaises(SF.LockTimeout, arch._archive_stats, None)
		self.assertEqual(arch._archive_stats(None)["archived"], 1)
		self.assertIn(b'{"cut":\n', get(stats))

	def test_parse_jsonl_bytes(self):
		"""A row with U+2028 in a text is not lost."""
		raw = json.dumps({"t": "a b"}, ensure_ascii=False).encode("utf-8") + b"\nbad\n[1]\n"
		self.assertEqual(self.archiver()._parse_jsonl_bytes(raw), [{"t": "a b"}])


if __name__ == "__main__":
	try:
		unittest.main(verbosity=0)
	finally:
		shutil.rmtree(BASE, ignore_errors=True)
