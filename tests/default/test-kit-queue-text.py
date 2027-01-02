"""The queue file in the queue service: unchanged text is not parsed again, unchanged jobs are not encoded again, same bytes."""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, tkit.KIT)
import master  # noqa: E402,F401
from smk.jobqueue import queue_text  # noqa: E402
from smk.jobqueue import store  # noqa: E402


def jobs(count=3):
	"""COUNT ended jobs with a long command."""
	return [{"id": n, "state": "done", "argv": ["bash", "-c", "é \"x\"\n" * 200], "use": {"mem": 1.5}, "why": None} for n in range(1, count + 1)]


class QueueText(unittest.TestCase):
	"""A queue folder of its own."""

	def setUp(self):
		"""A queue of three jobs, kept as the service keeps it."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		env = patch.dict(os.environ, {"SMK_QUEUE_DIR": folder.name})
		env.start()
		self.addCleanup(env.stop)
		self.addCleanup(queue_text.drop)
		queue_text.keep()
		self.file = os.path.join(folder.name, "queue.json")
		# Pre-versioning records allow the deliberate hand edits and tuple values below.
		store.write("queue.json", dict(store._empty(), jobs=jobs()))
		store.update(lambda state: None)

	def counted(self, run):
		"""(json.loads calls of a queue size, json.dumps calls of a job) during RUN."""
		loads, dumps = [], []
		real_loads, real_dumps = json.loads, json.dumps

		def load(text, *args, **kwargs):
			if len(text) > 1000:
				loads.append(1)
			return real_loads(text, *args, **kwargs)

		def dump(value, *args, **kwargs):
			if isinstance(value, dict) and "argv" in value:
				dumps.append(value["id"])
			return real_dumps(value, *args, **kwargs)

		with patch.object(json, "loads", load), patch.object(json, "dumps", dump):
			run()
		return len(loads), dumps

	def test_only_the_changed_job_is_encoded_and_nothing_parsed(self):
		"""An own write is not parsed again, and only the job it changed is encoded."""
		def round_():
			store.update(lambda state: store.job(state, 2).update(why="again"))
			self.assertEqual(store.job(store.load(), 2)["why"], "again")
			store.update(lambda state: None)

		self.assertEqual(self.counted(round_), (0, [2]))

	def test_bytes_are_those_of_json(self):
		"""The file is what json.dumps of its content gives."""
		store.update(lambda state: state["jobs"].pop(0))
		with open(self.file, encoding="utf-8") as f:
			text = f.read()
		self.assertEqual(text, json.dumps(json.loads(text)))
		self.assertEqual([j["id"] for j in store.load()["jobs"]], [2, 3])

	def test_a_write_of_another_process_counts(self):
		"""A text that differs, even in one letter of equal length, is read afresh by load and update."""
		with open(self.file, encoding="utf-8") as f:
			text = f.read()
		with open(self.file, "w", encoding="utf-8") as f:
			f.write(text.replace('"state": "done"', '"state": "gone"', 1))
		later = os.stat(self.file).st_mtime_ns + 10 ** 9	# written in place within one step of the file clock: tell load() the time
		os.utime(self.file, ns=(later, later))
		seen = []
		store.update(lambda state: seen.append(state["jobs"][0]["state"]))
		self.assertEqual(seen, ["gone"])
		self.assertEqual(store.load()["jobs"][0]["state"], "gone")

	def test_a_restored_file_of_the_same_size_and_time_counts(self):
		"""Only the bytes tell what the file holds: a copy that keeps the time is written in place."""
		store.load()
		before = os.stat(self.file)
		with open(self.file, "r+b") as f:
			text = f.read()
			f.seek(0)
			f.write(text.replace(b'"state": "done"', b'"state": "gone"', 1))
		os.utime(self.file, ns=(before.st_atime_ns, before.st_mtime_ns))
		self.assertEqual(os.stat(self.file).st_size, before.st_size)
		with patch.object(queue_text, "_checked", wraps=queue_text._checked) as checked:
			for _ in range(2):
				self.assertEqual(store.load()["jobs"][0]["state"], "gone")
			self.assertEqual(checked.call_count, 1)
			store.update(lambda state: state.update(paused=True))
			self.assertEqual(checked.call_count, 3)

	def test_two_jobs_made_of_one_list_stay_apart(self):
		"""What comes back shares nothing, as after a parse."""
		argv = ["true"]
		store.update(lambda state: [row.update(argv=argv) for row in state["jobs"][:2]])
		store.update(lambda state: state["jobs"][0]["argv"].append("x"))
		self.assertEqual([row["argv"] for row in store.load()["jobs"][:2]], [["true", "x"], ["true"]])

	def test_a_job_with_a_list_as_number_is_saved(self):
		"""A row changed by hand does not stop the changes of the others."""
		store.update(lambda state: state["jobs"][0].update(id=[1]))
		store.update(lambda state: state.update(paused=True))
		self.assertTrue(store.load()["paused"])
		with open(self.file, encoding="utf-8") as f:
			self.assertEqual(json.load(f)["jobs"][0]["id"], [1])

	def test_tuples_come_back_as_lists(self):
		"""A value that a parse would change is not kept."""
		store.update(lambda state: state["jobs"][0].update(use=(1, 2)))
		self.assertEqual(store.load()["jobs"][0]["use"], [1, 2])


if __name__ == "__main__":
	unittest.main()
