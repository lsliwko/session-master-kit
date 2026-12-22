#!/usr/bin/env python3
"""Worker CLI regression for file claims, rejected commands and completion across two tasks."""
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit
import fixture_cli
import ledger_fixture as lf
sys.path.pop(0)


class WorkerCommands(unittest.TestCase):
	"""Run the real CLI in a private project with one worker and a competing file owner."""

	def test_completion(self):
		"""A refusal preserves the project ledger and claims. A retry preserves the next owner's claim."""
		project = kit.temp_project()
		root, state = Path(project.proj), Path(project.state)
		master = Path(kit.copy_kit(root / kit.KIT_FOLDER, src=kit.kit_dir(sys.argv[1] if len(sys.argv) > 1 else None))) / "master.py"
		ledger, usage = root / "ledger.jsonl", state / "token-ledger.jsonl"
		registry = state / "procs.json"
		env = dict(project.env, SESSION_MASTER_PROJECT_DIR=str(root), SESSION_MASTER_DIR=str(state),
		           SESSION_MASTER_PID=str(os.getppid()), SESSION_MASTER_PROVIDER="claude", MASTER_NO_SELF_TEST="1",
		           MASTER_NO_BUILD_CHECK="1", MASTER_TEST_LOAD="1", SMK_QUOTA_CACHE_ONLY="1",
		           MASTER_QUESTIONS_FILE=kit.write(str(root / "questions.md"), "# Open questions\n\n## Open\n\n## Answered\n"),
		           MASTER_TASKS_FILE=kit.write(str(root / "tasks.md"), "# Open tasks\n\n## Open\n\n## Done\n"),
		           MASTER_LEDGER_FILE=str(ledger), SESSION_MASTER_KIT_LEDGER_OK="1")

		def command(*args, error=None):
			"""Check the exit status and the reason for any expected refusal."""
			result = fixture_cli.run([sys.executable, "-I", str(master), *map(str, args)], env=env, cwd=root, text=True)
			output = result.stdout + result.stderr
			self.assertEqual(result.returncode == 0, error is None, (args, output))
			if error:
				self.assertIn(error, output)

		def claims():
			"""The file claims in the ledger database, {path: record}."""
			db, = (state / "ledger-store").glob("*.sqlite")
			with contextlib.closing(sqlite3.connect(db)) as con:
				return {path: json.loads(claim) for path, claim in con.execute("SELECT path, claim FROM claims")}

		def snapshot():
			"""Include missing files so an accidental first charge is detected."""
			return [p.read_bytes() if p.exists() else None for p in (registry, ledger, usage)] + [claims()]

		command("ledger-import")
		for title in ("Parser", "Renderer"):
			command("t-add", "--title", title, "Review " + title)
		status = root / "review.md"
		kit.write(status, "Review started\n")
		command("agent-add", "--from", "lead", "review", "Check output", "--status", status, "--task", "1,2", "--no-work-dir")
		worker, = json.loads(kit.read(registry))
		self.assertEqual(worker["tasks"], [1, 2])
		self.assertTrue(worker["run_id"])
		command("lock-files", "review", "shared.txt")
		before = snapshot()
		command("lock-files", "editor", "free.txt", "shared.txt", error="file lock conflict")
		self.assertEqual(snapshot(), before)
		finish = ("agent-done", "review", "--tokens", "17", "--seconds")
		command(*finish, error="incomplete option")
		self.assertEqual(snapshot(), before)

		kit.write(status, "Review complete\nSTATUS: DONE\n")
		command(*finish, "5")
		closed, = json.loads(kit.read(registry))
		self.assertTrue(closed["done"])
		self.assertEqual(closed["run_id"], worker["run_id"])
		self.assertEqual(claims(), {})
		command("lock-files", "editor", "shared.txt")
		command(*finish, "5")
		self.assertEqual(claims()["shared.txt"]["owner"], "editor")

		self.assertFalse(usage.exists())
		row, = lf.runs(ledger)
		self.assertEqual((row["agent"], row["run_id"], row["tasks"], row["tokens"], row["seconds"]),
		                 ("review", worker["run_id"], [1, 2], 17, 5))
		events = lf.facts(ledger)
		charges = [(e["id"], e["agent"], e["run_id"], e["tokens"], e["seconds"]) for e in events if e["event"] == "tokens"]
		self.assertEqual(charges, [(1, "review", worker["run_id"], 9, 3), (2, "review", worker["run_id"], 8, 2)])


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
