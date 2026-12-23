"""The outcome files: one short file per finished task in the project of the task, added to and never rewritten."""
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


class Outcomes(unittest.TestCase):
	"""The commands of an installed kit with two added projects."""

	def setUp(self):
		"""A home with the setting on and the projects one and two."""
		project = tkit.temp_project()
		self.home, self.env = Path(project.proj).resolve(), dict(project.env)
		self.folders = {"home": self.home}
		for key in ("one", "two"):
			self.folders[key] = Path(tkit.temp_dir(key + "-")).resolve()
		self.kit = Path(tkit.copy_kit(self.home / "session-master-kit"))
		self.configure()

	def configure(self, on=True, two=None, projects=True, **tooling):
		"""Write the configuration: the setting ON, more settings of project two and of TOOLING."""
		config = {"tooling": dict(tooling, task_outcomes=on)}
		if projects:
			config["projects"] = {"one": {"folder": str(self.folders["one"]), "name": "First"}, "two": dict({"folder": str(self.folders["two"])}, **(two or {}))}
		(self.kit / "session-master-config.json").write_text(json.dumps(config), encoding="utf-8")

	def run_kit(self, *args, **env):
		"""Run master.py ARGS; return its standard error."""
		rc, out, err = tkit.run_script(self.kit / "master.py", *args, env=dict(self.env, **env), cwd=self.home)
		self.assertEqual(rc, 0, (args, out, err))
		return err

	def add(self, title, project="home"):
		"""Record a task of PROJECT."""
		self.run_kit("t-add", *(("--project", project) if project != "home" else ()), "--title", title, "Text")

	def files(self, key):
		"""The files below the project folder KEY without the kit, relative."""
		root = self.folders[key]
		return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and self.kit not in p.parents and ".smk" not in p.parts)

	def outcome(self, key):
		"""The only outcome file of project KEY."""
		found = [p for p in self.files(key) if "/task-outcomes/" in p]
		self.assertEqual(len(found), 1, found)
		return self.folders[key] / found[0]

	def test_place_and_text(self):
		"""Each task goes into its own project and month, with result, checks and open points; other files do not appear there."""
		self.add("Fix: the Ärger / menu", "one")
		self.add("Second", "two")
		self.add("Home job")
		self.run_kit("t-done", "1", "Menu works", "--checks", "12 tests pass", "--open", "Speed", "--date", "2026-11-05")
		self.assertEqual(self.files("one"), ["docs/task-outcomes/2026-11/T1-fix-the-arger-menu.md"])
		self.assertEqual(self.files("two"), [])
		self.assertEqual(self.outcome("one").read_text(encoding="utf-8"), "# T1 Fix: the Ärger / menu\n\n- Project: First\n- Finished: 2026-11-05\n\n"
		                 "## What changed\n\nMenu works\n\n## Checks\n\n12 tests pass\n\n## Open\n\nSpeed\n")
		status = tkit.write(self.home / "docs" / "agent-status" / "t3-job.md", "STATUS: DONE\n")
		self.run_kit("agent-add", "--from", "m", "t3-job", "Works", "--status", str(status), "--task", "3")
		self.run_kit("t-done", "2,3", "Both")
		self.assertIn("## Checks\n\nNot recorded.\n\n## Open\n\nNot recorded.\n", self.outcome("two").read_text(encoding="utf-8"))
		self.assertRegex(self.outcome("home").name, "^T3-home-job.md$")
		self.assertRegex(self.outcome("home").read_text(encoding="utf-8"), r"\n- Agents: t3-job \(\S*docs/agent-status/t3-job\.md\)\n")
		self.assertNotIn("Agents", self.outcome("two").read_text(encoding="utf-8"))
		rows = [json.loads(line) for line in (self.home / "docs" / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
		done = [e for row in rows for e in row["put"].values() if e.get("stage") == "done"]
		self.assertEqual([(e.get("checks"), e.get("left")) for e in done], [("12 tests pass", "Speed"), (None, None), (None, None)])

	def test_again(self):
		"""Reopening and finishing again add to the file, in whatever month and under whatever title it lies; hand-made text stays."""
		self.add("Job", "one")
		month = self.folders["one"] / "docs" / "task-outcomes" / "2026-10"
		month.mkdir(parents=True)
		(month / "T11-other.md").write_text("other\n")
		(month / "T1-job.md.tmp.999999.1700000000000000.0").touch()	# left by a killed writer
		self.run_kit("t-done", "1", "First try", "--date", "2026-10-30")
		path = month / "T1-job.md"
		path.write_text(path.read_text(encoding="utf-8") + "\nBY HAND\n", encoding="utf-8")
		moved = path.rename(path.with_name("T1-renamed.md"))
		self.run_kit("t-reopen", "1", "--reason", "bug", "--note", "still wrong")
		self.run_kit("t-done", "1", "Second try", "--outcome", "failed", "--date", "2026-11-02")
		text = moved.read_text(encoding="utf-8")
		order = [text.index(part) for part in ("First try", "BY HAND", "## Reopened: ", "bug: still wrong", "## Failed again: 2026-11-02", "### What changed\n\nSecond try")]
		self.assertEqual(order, sorted(order))
		self.assertEqual(text.count("# T1 Job"), 1)
		self.assertEqual(self.files("one"), ["docs/task-outcomes/2026-10/T1-renamed.md", "docs/task-outcomes/2026-10/T11-other.md"])
		self.assertEqual(path.with_name("T11-other.md").read_text(), "other\n")

	def test_no_file(self):
		"""None for a cancelled, duplicate or replaced task, without the setting, for a project that is left out, and for another ledger."""
		for n in range(1, 8):
			self.add("Job %d" % n, "two" if n == 6 else "one")
		self.run_kit("t-done", "1", "x", "--outcome", "cancelled")
		self.run_kit("t-done", "2", "x", "--duplicate-of", "3")
		self.run_kit("t-done", "3", "x", "--superseded-by", "4")
		self.run_kit("t-reopen", "3")
		self.run_kit("t-done", "4", "x", MASTER_LEDGER_FILE=str(self.copied_ledger()))
		self.configure(on=False)
		self.run_kit("t-done", "5", "x")
		self.configure(two={"task_outcomes": False})
		self.run_kit("t-done", "6", "x")
		self.assertEqual((self.files("one"), self.files("two")), ([], []))
		self.run_kit("t-done", "7", "x")
		self.assertEqual(self.outcome("one").name, "T7-job-7.md")

	def copied_ledger(self):
		"""A copy of the ledger in another folder."""
		place = Path(tkit.temp_dir("ledger-")) / "ledger.jsonl"
		place.write_bytes((self.home / "docs" / "ledger.jsonl").read_bytes())
		return place

	def test_other_folder_and_single_home(self):
		"""The folder table decides about the place; a home without added projects writes its own tasks."""
		self.configure(two={"folders": {"task-outcomes": "notes/done"}})
		self.add("Job", "two")
		self.run_kit("t-done", "1", "x", "--date", "2026-12-01")
		self.assertEqual(self.files("two"), ["notes/done/2026-12/T1-job.md"])
		self.configure(projects=False)
		self.add("???")
		self.run_kit("t-done", "2", "x", "--date", "2026-12-01")
		self.assertTrue((self.home / "docs" / "task-outcomes" / "2026-12" / "T2.md").is_file())

	def test_other_project(self):
		"""The file follows its task into another project with all its text, whichever command moves it, and also when the move had failed."""
		self.add("Job", "one")
		self.run_kit("t-done", "1", "First - Project: One", "--date", "2026-11-05")
		place = self.outcome("one")
		place.write_text(place.read_text(encoding="utf-8") + "\nBY HAND\n", encoding="utf-8")
		text = place.read_text(encoding="utf-8")
		self.run_kit("t-project", "1", "two")
		self.assertEqual((self.files("one"), self.files("two")), ([], ["docs/task-outcomes/2026-11/T1-job.md"]))
		self.assertEqual(self.outcome("two").read_text(encoding="utf-8"), text.replace("- Project: First\n", "- Project: two\n"))
		self.run_kit("t-set", "1", "--project", "one")
		self.assertEqual((place.read_text(encoding="utf-8"), self.files("two")), (text, []))
		self.configure(two={"task_outcomes": False})
		self.assertIn("the outcome file of T1 is not moved: project two has no outcome files", self.run_kit("t-project", "1", "two"))
		self.assertEqual(place.read_text(encoding="utf-8"), text)
		self.configure()
		self.run_kit("t-reopen", "1")
		self.run_kit("t-done", "1", "Second")
		self.assertEqual(self.files("one"), [])
		self.assertRegex(self.outcome("two").read_text(encoding="utf-8"), r"(?s)First.*BY HAND.*## Reopened: .*Second")

	def test_linked_month(self):
		"""A month folder that leads into another project is refused with a warning, for a new file and for one that lies there."""
		self.add("Job", "one")
		month = self.folders["one"] / "docs" / "task-outcomes" / "2026-11"
		month.parent.mkdir(parents=True)
		month.symlink_to(self.folders["two"])
		for _ in range(2):
			self.assertIn("WARNING: no outcome file for T1: the outcome file must lie inside its project", self.run_kit("t-done", "1", "x", "--date", "2026-11-05"))
			self.assertEqual([p for p in self.files("two") if p != "T1-other.md"], [])
			(self.folders["two"] / "T1-other.md").write_text("other\n")
			self.run_kit("t-reopen", "1")
		self.assertEqual((self.folders["two"] / "T1-other.md").read_text(), "other\n")

	def test_not_writable(self):
		"""A project folder that is gone or refuses the write costs one warning; the task is closed."""
		self.add("Job", "one")
		self.add("Other", "two")
		(self.folders["one"] / "docs").write_text("a file, not a folder")
		self.folders["two"].rmdir()
		err = self.run_kit("t-done", "1,2", "x")
		self.assertEqual([line[:31] for line in err.splitlines() if "outcome file" in line], ["WARNING: no outcome file for T1", "WARNING: no outcome file for T2"])
		self.assertFalse(self.folders["two"].exists())
		_, out, _ = tkit.run_script(self.kit / "master.py", "t-list", env=self.env, cwd=self.home)
		self.assertNotIn("Job", out)


if __name__ == "__main__":
	unittest.main()
