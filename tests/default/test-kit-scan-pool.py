#!/usr/bin/env python3
"""Tests of the status-file memo (platform_compat.latest_agent_status) and the pooled read + hash of a full code-index scan
(search/scan_pool.py, search/smk_scan_worker.py): same results as the serial calls, a rewrite is seen, small scans stay serial.
Usage: python3 -I test-kit-scan-pool.py [KIT_ROOT]"""
import hashlib, os, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
from pathlib import Path  # noqa: E402

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
PC = tkit.load_path("kit_platform_compat_memo_t", tkit.kit_path("platform_compat", root=ROOT), register=True)
sys.path.insert(0, tkit.kit_dir(root=ROOT))
POOL = tkit.load_path("kit_scan_pool_t", tkit.kit_path("smk/search/scan_pool.py", root=ROOT), register=True)


class StatusMemo(unittest.TestCase):
	"""latest_agent_status reads a settled file once and sees every change."""

	def setUp(self):
		"""One status file, old enough to be cached."""
		self.dir = tempfile.TemporaryDirectory()
		self.addCleanup(self.dir.cleanup)
		self.path = os.path.join(self.dir.name, "job.md")
		self.write("a\nSTATUS: RUNNING\n", age=60)

	def write(self, text, age=0):
		"""Write TEXT; AGE seconds in the past for the modification time."""
		with open(self.path, "w") as f:
			f.write(text)
		if age:
			t = time.time() - age
			os.utime(self.path, (t, t))

	def test_read_once_and_rewrite_seen(self):
		"""A repeated call does not open the file; a rewrite of the same size is read again."""
		real, calls = PC.latest_agent_status_read, []
		PC.latest_agent_status_read = lambda p, d=False: calls.append(p) or real(p, d)
		self.addCleanup(setattr, PC, "latest_agent_status_read", real)
		self.assertEqual(PC.latest_agent_status(self.path), "STATUS: RUNNING")
		self.assertEqual(PC.latest_agent_status(self.path), "STATUS: RUNNING")
		self.assertEqual(len(calls), 1)
		self.assertEqual(PC.latest_agent_status(self.path, decorated=True), "STATUS: RUNNING")
		self.assertEqual(len(calls), 2)	# decorated is another key
		self.write("a\nSTATUS: DONE___\n", age=30)	# a different time
		self.assertEqual(PC.latest_agent_status(self.path), "STATUS: DONE___")
		self.write("a\nSTATUS: DONE\n\n", age=20)
		self.assertEqual(PC.latest_agent_status(self.path), "STATUS: DONE")

	def test_fresh_file_not_cached(self):
		"""A file written just now is read every time (same size and time stamp granularity)."""
		self.write("STATUS: ONE\n")
		self.assertEqual(PC.latest_agent_status(self.path), "STATUS: ONE")
		self.write("STATUS: TWO\n")
		self.assertEqual(PC.latest_agent_status(self.path), "STATUS: TWO")

	def test_missing_file(self):
		"""A missing file gives None and a file that appears later is read."""
		path = os.path.join(self.dir.name, "later.md")
		self.assertIsNone(PC.latest_agent_status(path))
		with open(path, "w") as f:
			f.write("STATUS: DONE\n")
		self.assertEqual(PC.latest_agent_status(path), "STATUS: DONE")


class PooledScan(unittest.TestCase):
	"""The pool returns what the worker function returns serially."""

	def setUp(self):
		"""Files of every state: text, empty, binary, too big, missing."""
		self.dir = tempfile.TemporaryDirectory()
		self.addCleanup(self.dir.cleanup)
		self.paths = []
		for i in range(40):
			p = os.path.join(self.dir.name, "f%02d.txt" % i)
			with open(p, "wb") as f:
				f.write(b"x" * i if i % 7 else b"")
			self.paths.append(p)
		with open(os.path.join(self.dir.name, "bin.dat"), "wb") as f:
			f.write(b"ab\0cd")
		with open(os.path.join(self.dir.name, "big.txt"), "wb") as f:
			f.write(b"y" * 100)
		self.paths += [os.path.join(self.dir.name, "bin.dat"), os.path.join(self.dir.name, "big.txt"), os.path.join(self.dir.name, "none.txt")]

	def test_worker_count(self):
		"""Small scans and one-cpu hosts stay serial; the count is at most 4."""
		self.assertEqual(POOL.worker_count(POOL.MIN_FILES - 1), 0)
		self.assertIn(POOL.worker_count(POOL.MIN_FILES), (0, *range(2, 5)))
		self.assertEqual(POOL.scan(self.paths, 50), {})	# below MIN_FILES

	def test_states_and_stamps(self):
		"""Each state and the stamp equal the serial result (and the stamp format of catalog.file_stamp)."""
		POOL.MIN_FILES = 1
		self.addCleanup(setattr, POOL, "MIN_FILES", 500)
		got = POOL.scan(self.paths, 50)
		if os.cpu_count() == 1:
			self.assertEqual(got, {})
			return
		worker = sys.modules["smk_scan_worker"]
		self.assertEqual(got, {p: worker.file_state(p, 50) for p in self.paths})
		states = {os.path.basename(p): s for p, (s, _) in got.items()}
		self.assertEqual((states["bin.dat"], states["big.txt"], states["none.txt"], states["f01.txt"]), ("skip", "big", "gone", "ok"))
		p = self.paths[1]
		st = os.stat(p)
		self.assertEqual(got[p][1], f"{st.st_mtime_ns}:{st.st_size}:{hashlib.sha256(b'x').hexdigest()}")
		self.assertEqual(sys.modules["__main__"].__file__, os.path.abspath(sys.argv[0]))
		self.assertEqual(sys.modules["__main__"].__spec__, None)	# a script run by path has no spec
		self.assertNotIn(POOL.HERE, sys.path)	# the path entry is removed again


if __name__ == "__main__":
	unittest.main()
