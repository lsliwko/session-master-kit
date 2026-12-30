#!/usr/bin/env python3
"""A killed writer: the ledger keeps every confirmed write, and the next write completes the copies in the project folders."""
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
# the runner's sandbox names list files elsewhere, and copies are only written for the ledger the configuration gives
for name in ("MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE"):
	os.environ.pop(name, None)

CHILD = sys.argv[2] if sys.argv[1:2] == ["--writer"] else None
ROOT = Path(sys.argv.pop(1)).resolve() if not CHILD and len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KILLS = 12


def ledger(root):
	"""The ledger package of the home below ROOT with two added projects; the copies are on."""
	config = {"projects": {"one": {"folder": "../one"}, "two": {"folder": "../two"}}, "tooling": {"project_history": True}}
	master = tkit.project_master(root / "local", root / "state", folder=tkit.kit_dir(root=ROOT), config=config, TOOLING=config["tooling"],
	                             KIT_FOLDER="session-master-kit", LOCK_WAIT=20, master_blocks=lambda me, locked=False: None, session_pid=os.getpid)
	return tkit.load("ledger", root=ROOT, attrs={"M": master})


def write(kit, put):
	"""Save the keys PUT as one revision; returns its number."""
	stamp = "2026-01-01T10:00:00+0000"
	for index, (key, value) in enumerate(put.items()):
		value.update(ts=stamp, order=[1, index], session="writer")
		if "/check/" in key:
			value.update(project_id="home", batch="test", jobs=[], tests=value.pop("text"))
		else:
			value.update(after=[], added="2026-01-01", source="test")
	return kit._with_ledger_lock(lambda: kit._load("revisions").publish(
		kit.ledger_path(), by="writer", project="home", ts=stamp, op="set", put=put))["n"]


def writer(root):
	"""Write for all projects without an end, one revision in ten moves an entry, and print the number of every saved revision."""
	kit, rnd = ledger(root), random.Random(os.getpid())
	while True:
		at = "%d.0" % time.time_ns()
		put = {"T1/check/" + at: {"text": "x" * rnd.randrange(3000)}}
		if rnd.random() < .5:
			put["T2/check/" + at] = {"text": "y" * rnd.randrange(3000)}
		if rnd.random() < .1:
			put["T2"] = {"title": "moves", "stage": "open", "project_id": rnd.choice(("home", "one", "two"))}
		print(write(kit, put), flush=True)


class Killed(unittest.TestCase):
	"""Real processes, stopped at any moment."""

	def test_kills(self):
		"""After every kill the next write finds each confirmed revision and leaves all copies complete."""
		with tempfile.TemporaryDirectory() as tmp:
			root, rnd = Path(tmp).resolve(), random.Random(3)
			for name in ("local/docs", "one", "two", "state"):
				(root / name).mkdir(parents=True)
			kit = ledger(root)
			write(kit, {"T%d" % n: {"title": key, "stage": "open", "project_id": key} for n, key in enumerate(("home", "one", "two"), 1)})
			for _ in range(KILLS):
				child = subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "--writer", str(root)], stdout=subprocess.PIPE)
				try:
					first = child.stdout.readline()
					time.sleep(rnd.uniform(0, .1))
				finally:
					child.kill()
				rest = child.communicate()[0]
				saved = [int(line) for line in (first + rest).splitlines()]
				self.assertTrue(saved, "the writer did not start")
				self.assertGreater(write(kit, {"T3/check/%d.0" % time.time_ns(): {"text": "next"}}), max(saved))
				lines, good = kit._load("project_history").check()
				self.assertTrue(good, "\n".join(lines))


if __name__ == "__main__":
	if CHILD:
		writer(Path(CHILD))
	unittest.main()
