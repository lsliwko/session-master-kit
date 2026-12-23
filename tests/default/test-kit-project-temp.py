"""`.smk/` in a project's top folder: the only place for temporary files inside its repo. It is made when it is needed and hides itself from git,
the kit's own temporary files go there, searches, copies and scans leave it out, and the daily maintenance cleans it, but never the databases."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
m = tkit.load("master")	# puts the package smk of this checkout on the path
from smk.agents import status_files  # noqa: E402
from smk.base import platform_compat as PC, side_files  # noqa: E402
from smk.copies import patches  # noqa: E402
from smk.install import favicon  # noqa: E402
from smk.project import folders  # noqa: E402
from smk.session import handover, home  # noqa: E402

copies, installer = m._submod("copies"), m._submod("installer")
DAY = 86400


def names(folder):
	"""The relative paths of all files, links and empty folders below FOLDER."""
	out = []
	for path, dirs, files in os.walk(folder):
		full = [os.path.join(path, n) for n in files] + [p for p in (os.path.join(path, d) for d in dirs) if os.path.islink(p) or not os.listdir(p)]
		out += [os.path.relpath(p, folder).replace(os.sep, "/") for p in full]
	return sorted(out)


class Case(unittest.TestCase):
	"""A temporary folder with a project `one` in it."""

	def setUp(self):
		"""Make the folder; patches end with the test."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		self.one = self.root / "one"
		(self.one / "docs").mkdir(parents=True)
		self.stack = contextlib.ExitStack()
		self.addCleanup(self.stack.close)

	def patch(self, owner, name, value):
		"""Replace NAME of OWNER until the end of the test."""
		return self.stack.enter_context(mock.patch.object(owner, name, value))

	def write(self, path, text="x"):
		"""Write TEXT to PATH, creating its folders; returns the path."""
		path = Path(path)
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text)
		return path


class Folder(Case):
	"""The folder itself and what the kit writes there."""

	def test_made_when_needed(self):
		"""The first call makes the folder and its .gitignore; nothing that is there is changed."""
		place = folders.project_temp(str(self.one))
		self.assertEqual(place, str(self.one / ".smk" / "tmp"))
		self.assertEqual(names(self.one / ".smk"), [".gitignore", "tmp"])
		self.assertEqual((self.one / ".smk" / ".gitignore").read_text(), "*\n")
		self.write(self.one / ".smk" / ".gitignore", "mine\n")
		self.write(self.one / ".smk" / "tmp" / "a")
		self.assertEqual(folders.project_temp(str(self.one)), place)
		self.assertEqual((self.one / ".smk" / ".gitignore").read_text(), "mine\n")
		self.assertTrue((self.one / ".smk" / "tmp" / "a").is_file())

	def test_empty_gitignore(self):
		"""An empty .gitignore, which a process that ended too early left, is filled at the next call; a link stays."""
		hidden = self.one / ".smk" / ".gitignore"
		self.write(hidden, "")
		folders.project_temp(str(self.one))
		self.assertEqual(hidden.read_text(), "*\n")
		hidden.unlink()
		self.write(self.root / "other", "")
		hidden.symlink_to(self.root / "other")
		folders.project_temp(str(self.one))
		self.assertEqual((self.root / "other").read_text(), "")

	def test_not_usable(self):
		"""A link or a file in its place is refused and stays, a missing project is not made."""
		with self.assertRaises(FileNotFoundError):
			folders.project_temp(str(self.root / "none"))
		self.assertFalse((self.root / "none").exists())
		(self.root / "other").mkdir()
		for part in (".smk", ".smk/tmp"):
			for make in (lambda p: p.symlink_to(self.root / "other", target_is_directory=True), lambda p: p.write_text("x")):
				place = self.one / part
				place.parent.mkdir(exist_ok=True)
				make(place)
				with self.assertRaises(NotADirectoryError):
					folders.project_temp(str(self.one))
				self.assertIsNone(folders.temp_place([str(self.one)])(str(self.one / "a")))
				self.assertTrue(place.is_symlink() or place.is_file())
				place.unlink()
				shutil.rmtree(self.one / ".smk", ignore_errors=True)
		self.assertEqual(names(self.root / "other"), [])

	def test_place_of_a_path(self):
		"""Each project has its own; the state folder, other places and an unusable folder have none."""
		two = self.root / "two"
		(two / "state").mkdir(parents=True)
		(two / "docs").mkdir()
		place = folders.temp_place([str(self.one), str(two)], str(two / "state"))
		self.assertIsNone(place(str(self.root / "a")))
		self.assertIsNone(place(str(self.root / "one2" / "a")))
		self.assertIsNone(place(str(two / "state" / "a.json")))
		self.assertEqual(names(two), ["docs", "state"], "nothing is made for a question that ends with None")
		self.assertEqual(place(str(two / "docs" / "a")), str(two / ".smk" / "tmp"))
		self.assertEqual(place(str(self.one / "a")), str(self.one / ".smk" / "tmp"))
		(self.root / "link").symlink_to(self.one, target_is_directory=True)
		self.assertEqual(place(str(self.root / "link" / "docs" / "a")), str(self.one / ".smk" / "tmp"))
		real = os.stat

		def other_disk(path, **kw):
			"""os.stat with another device number for .smk/tmp."""
			info = list(real(path, **kw))
			return os.stat_result([*info[:2], 7 if str(path).endswith("tmp") else info[2], *info[3:]])
		with mock.patch.object(folders.os, "stat", other_disk):
			self.assertIsNone(place(str(self.one / "a")), "another disk: a move from there is no single step")
		with mock.patch.object(folders.os, "access", return_value=False):
			self.assertIsNone(place(str(self.one / "a")))

	def test_the_kits_temporary_files(self):
		"""A file of a project is written in .smk/tmp and moved over its place; elsewhere the temporary file lies beside it."""
		self.patch(PC, "TEMP_PLACE", folders.temp_place([str(self.one)]))
		files, seen = PC.state_files(), []

		def replace(tmp, path):
			"""Note where the temporary file is, then move it."""
			seen.append(os.path.dirname(tmp))
			self.assertRegex(os.path.basename(tmp), r"^a\.md\.tmp\.%d\.\d{15,17}\.\d+$" % os.getpid())
			os.replace(tmp, path)
		files.write_file(str(self.one / "docs" / "a.md"), "new", replace=replace)
		files.write_file(str(self.root / "a.md"), "new", replace=replace)
		self.assertEqual(seen, [str(self.one / ".smk" / "tmp"), str(self.root)])
		self.assertEqual(names(self.one), [".smk/.gitignore", ".smk/tmp", "docs/a.md"])
		with self.assertRaises(OSError):
			files.write_file(str(self.one / "docs" / "a.md"), "newer", replace=mock.Mock(side_effect=OSError))
		self.assertEqual((names(self.one / ".smk" / "tmp"), (self.one / "docs" / "a.md").read_text()), ([], "new"))
		self.patch(PC, "TEMP_PLACE", None)
		self.assertEqual(files.temp_folder("a.md"), os.getcwd())

	def test_installer_files(self):
		"""The files of an update wait in the target's .smk/tmp; files of one name from many folders do not collide."""
		self.patch(PC, "TEMP_PLACE", folders.temp_place([str(self.one)]))
		staged = [installer._stage(str(self.one / "kit" / n / "__init__.py"), n) for n in "abc"]
		self.assertEqual({os.path.dirname(p) for p in staged}, {str(self.one / ".smk" / "tmp")})
		self.assertEqual([Path(p).read_text() for p in staged], ["a", "b", "c"])
		self.assertTrue(all(side_files._TEMP.search(p) for p in staged), "the clean-up knows the files of a killed install")
		installer._atomic_write(str(self.one / "kit" / "x"), "text")
		self.assertEqual((self.one / "kit" / "x").read_text(), "text")

	def test_install_uses_the_target(self):
		"""An installation writes its temporary files into the project it installs into, not beside the kit's files."""
		moved, real = [], PC.replace_atomic
		self.patch(PC, "TEMP_PLACE", None)
		self.patch(PC, "replace_atomic", lambda a, b, **k: (moved.append(str(a)), real(a, b, **k))[1])
		with mock.patch.dict(os.environ, SESSION_MASTER_DIR=str(self.root / "state")), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			self.assertEqual(installer.install_kit(str(self.one), dry=True, report_hooks=False), 0)
			self.assertEqual(names(self.one), ["docs"], "a preview writes nothing")
			self.assertEqual(installer.install_kit(str(self.one), self_test=False, report_hooks=False), 0)
		inside = [p for p in moved if p.startswith(str(self.one))]
		self.assertGreater(len(inside), 50)
		self.assertEqual({os.path.dirname(p) for p in inside}, {str(self.one / ".smk" / "tmp")})
		self.assertEqual(names(self.one / ".smk" / "tmp"), [])

	def test_merges(self):
		"""The stage of a patch merge and of a letter-case change lie in .smk/tmp of the target."""
		seen = []
		target = self.write(self.one / "a.txt", "old\n").parent
		real = tempfile.mkdtemp
		self.patch(tempfile, "mkdtemp", lambda *a, **k: seen.append(k.get("dir")) or real(*a, **k))
		state = patches._read(target / "a.txt")
		with mock.patch.object(side_files, "note", return_value=str(self.write(self.root / "note"))):
			patches._install(target, {"a.txt": state}, {"a.txt": (b"new\n", state[1])}, {"a.txt": "p"})
		PC.rename_case(str(target), "a.txt", "A.txt", folders.temp_place([str(target)]))
		self.assertEqual(seen, [str(self.one / ".smk" / "tmp")] * 2)
		self.assertEqual(names(self.one), [".smk/.gitignore", ".smk/tmp", "A.txt", "docs"])
		PC.rename_case(str(target), "A.txt", "a.txt")
		self.assertEqual(seen[-1], str(target), "without a place beside the entry, as before")

	def test_letter_case_changes(self):
		"""A restore and an install change the letter case of a kit file through .smk/tmp; a restored file waits there too."""
		place = folders.temp_place([str(self.one)])
		self.patch(installer.PC, "TEMP_PLACE", place)
		dest, store = self.one / "kit", self.root / "store"
		kept = self.write(store / "files" / "a.txt", "old")
		self.write(dest / "a.txt", "new")
		renamed, moved, real = [], [], installer.PC.replace_atomic
		self.patch(installer.PC, "case_alias", lambda _dest, rel: "A.txt")
		self.patch(installer.PC, "rename_case", lambda *a: renamed.append(a))
		self.patch(installer.PC, "replace_atomic", lambda a, b, **k: (moved.append(os.path.dirname(str(a))), real(a, b, **k))[1])
		self.patch(installer, "kit_payload", lambda kit_dir=None: [])
		manifest = {"files": {"a.txt": installer._sha256(str(kept))}, "added": []}
		self.assertEqual(installer._restore_previous(str(store), str(dest), manifest), [])
		self.assertEqual(renamed, [(str(dest), "A.txt", "a.txt", place)])
		self.assertEqual(moved, [str(self.one / ".smk" / "tmp")])
		del renamed[:]
		self.patch(installer.M, "KIT_DIR", str(store / "files"))
		self.patch(installer, "kit_payload", lambda kit_dir=None: ["A.txt"] if kit_dir else ["a.txt"])
		with contextlib.redirect_stdout(io.StringIO()):
			installer._copy_kit(str(dest))
		self.assertEqual(renamed, [(str(dest), "A.txt", "a.txt", place)])

	def test_decision_export(self):
		"""The export of a decision is written there too, and published only over a file of its own."""
		self.patch(PC, "TEMP_PLACE", folders.temp_place([str(self.one)]))
		topics, seen = m._submod("question_topics"), []
		real = PC.move_exclusive
		self.patch(topics.M.PC, "move_exclusive", lambda a, b, **k: seen.append(os.path.dirname(str(a))) or real(a, b, **k))
		state, real_stat = str(self.write(self.root / "state" / "x").parent), os.stat
		self.patch(topics.M, "STATE", state)
		topics._publish(self.one / "docs" / "s.md", b"text", "mark", False)
		self.assertEqual(seen, [state], "on one volume with the project: built in the state folder, outside the repo")
		seen.clear()

		def other_volume(path, *a, **k):
			"""The state folder lies on another device than the project."""
			found = real_stat(path, *a, **k)
			return mock.Mock(st_dev=found.st_dev + 1) if path == state else found
		with mock.patch.object(os, "stat", other_volume):
			topics._publish(self.one / "docs" / "d.md", b"text", "mark", False)
		self.assertEqual(seen, [str(self.one / ".smk" / "tmp")])
		self.assertEqual(names(self.one), [".smk/.gitignore", ".smk/tmp", "docs/d.md", "docs/s.md"])

	def test_place_of_a_running_kit(self):
		"""A started kit uses the folder of the project that holds the file: the home's or that of an added project."""
		kit = Path(tkit.copy_kit(str(self.root / "home" / "session-master-kit")))
		code = "import sys\nsys.path.insert(0, sys.argv[1])\nimport master\nfrom smk.base import platform_compat as PC\nfor p in sys.argv[2:]: print(PC.TEMP_PLACE(p))"
		env = {k: v for k, v in os.environ.items() if not any(part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "SMK_"))}
		env.update(SESSION_MASTER_DIR=str(self.root / "home" / ".state"), SESSION_MASTER_SERVER="off", HOME=str(self.root), USERPROFILE=str(self.root))
		paths = [self.root / "home" / "docs" / "a", self.one / "docs" / "a", self.root / "home" / ".state" / "a.json", self.root / "a"]
		(self.root / "home" / "docs").mkdir()
		(self.root / "home" / ".state").mkdir()
		for config, second in (({}, "None"), ({"projects": {"one": {"folder": "../one"}}}, str(self.one / ".smk" / "tmp"))):
			(kit / "session-master-config.json").write_text(json.dumps(config))
			r = subprocess.run([sys.executable, "-I", "-c", code, str(kit), *map(str, paths)], env=env, cwd=self.root, capture_output=True, text=True, timeout=60)
			self.assertEqual(r.stdout.split("\n")[:4], [str(self.root / "home" / ".smk" / "tmp"), second, "None", "None"], r.stderr)


class LeftOut(Case):
	"""Searches, copies and scans do not see the folder."""

	def test_searches(self):
		"""Code search and document search, also when a setting names the folder."""
		project = tkit.temp_project()
		proj = Path(project.proj)
		kit = Path(tkit.copy_kit(str(proj / "session-master-kit")))
		(kit / "session-master-config.json").write_text(json.dumps({
			"code_search": {"roots": ["."], "exclude_dirs": []}, "doc_search": {"globs": ["docs/*.md", ".smk/**/*.md", "sub/.smk/*.md"]}}))
		for name in ("src/a.py", ".smk/tmp/job/b.py", ".smk/c.py"):
			self.write(proj / name, "def in_%s():\n\treturn 1\n" % Path(name).stem)
		for name in ("docs/a.md", ".smk/tmp/job/b.md", ".smk/c.md", "sub/.smk/d.md"):
			self.write(proj / name, "# frobnicate %s\n\nfrobnicate text\n" % Path(name).stem)
		for script, query, found in (("code-search.py", ("def", "in_a"), "src/a.py"), ("doc-search.py", ("q", "frobnicate"), "docs/a.md")):
			code, _, err = tkit.run_script(kit / script, "index", env=project.env, cwd=project.proj)
			self.assertEqual(code, 0, err)
			_, out, err = tkit.run_script(kit / script, *query, env=project.env, cwd=project.proj)
			self.assertIn(found, out, err)
			self.assertNotIn(".smk", out)
		for name in ("in_b", "in_c"):
			_, out, _ = tkit.run_script(kit / "code-search.py", "def", name, env=project.env, cwd=project.proj)
			self.assertNotIn(".smk", out)

	def test_copies(self):
		"""A work copy leaves it out at every level, whatever its other rules say."""
		for name, ignored in ((".smk", True), (".smk/tmp/a", True), ("src/.smk/a", True), ("src/a.smk", False), ("smk/a", False)):
			self.assertEqual(copies._ignored(name, name.rsplit("/", 1)[-1], {}, lambda: "docs/agent-status"), ignored, name)

	def test_scans(self):
		"""The search for an icon, the files changed since the handover, the recent files of a job, the check for a stale build."""
		self.assertTrue(favicon._skip_dir(".smk", "session-master-kit"))
		ten, one = time.time() - 600, time.time() - 60
		os.utime(self.write(self.one / "docs" / "state.md"), (ten, ten))
		self.write(self.one / "src" / "new.py")
		self.write(self.one / ".smk" / "tmp" / "new.py")
		self.patch(home, "REPO", str(self.one))
		self.patch(handover, "HANDOVER", "docs/state.md")
		self.assertEqual(handover.handover_age()[1], 1)
		status = self.write(self.root / "t1.md", "changed src/new.py and .smk/tmp/new.py\n")
		recent = str(status_files.recent_files({"status": str(status), "agent": "t1", "kind": "agent"}))
		self.assertIn("src/new.py", recent)
		self.assertNotIn(".smk", recent)
		os.utime(self.one / "src" / "new.py", (ten, ten))
		os.utime(self.write(self.one / "build" / ".build-stamp"), (one, one))
		check = (tkit.kit_path("build-stale"), "--src", self.one, "--out", self.one / "build", "--ext", ".py")
		code, out, err = tkit.run_script(*check, cwd=str(self.one))
		self.assertEqual(code, 0, out + err)
		self.write(self.one / "src" / "newer.py")
		self.assertEqual(tkit.run_script(*check, cwd=str(self.one))[0], 1)


class Cleaning(Case):
	"""The daily maintenance."""

	def setUp(self):
		"""Two projects, a registry of jobs and the clock of the maintenance."""
		super().setUp()
		self.F, self.now = m._submod("maintenance_files"), time.time()
		self.two = self.root / "two"
		self.two.mkdir()
		self.patch(home, "PROJECTS", mock.Mock(rows={"home": {"folder": str(self.one)}, "two": {"folder": str(self.two)}, "gone": {"folder": str(self.root / "gone")}}))
		self.patch(self.F.M, "PROCS", str(self.root / "procs.json"))
		self.patch(self.F.M, "agent_state", lambda e: e["state"])
		self.guard = mock.Mock()
		self.patch(self.F, "_Guard", lambda: self.guard)
		self.patch(side_files, "clean_noted", mock.Mock())
		self.jobs()

	def jobs(self, *rows):
		"""Register ROWS: (name, state, seconds since its start)."""
		(self.root / "procs.json").write_text(json.dumps([{
			"kind": "agent", "agent": name, "state": state, "done": state == "DONE",
			"added": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.now - age))} for name, state, age in rows]))

	def old(self, path, text="1234"):
		"""A file of PATH, last changed now; the clean-up runs later. Returns it."""
		return self.write(path, text)

	def clean(self, days=0, dry=False):
		"""Run the clean-up DAYS later; returns (actions, warnings)."""
		return self.F._project_temps(dry, time.time() + 1 + days * DAY, time.monotonic() + 60)

	def left(self, project="one"):
		"""What is left in .smk of PROJECT."""
		return names(self.root / project / ".smk")

	def test_old_files(self):
		"""Files that nobody changed for 14 days go, with the folders that are empty then; newer ones, the databases and .gitignore stay."""
		folders.project_temp(str(self.one))
		for name in ("tmp/a", "tmp/job/deep/b", "loose", "db/x.sqlite", "tmp/lock.lock"):
			self.old(self.one / ".smk" / name)
		self.old(self.one / "docs" / "a")
		before = self.left()
		self.assertEqual(self.clean(13.9), ([], []))
		self.assertEqual(self.left(), before)
		self.assertEqual(self.clean(14.1, dry=True), ([".smk of project home: would remove 4 file(s), 0.0 MB"], []))
		self.assertEqual(self.left(), before)
		self.assertEqual(self.clean(14.1), ([".smk of project home: removed 4 file(s), 0.0 MB"], []))
		self.assertEqual(self.left(), [".gitignore", "db/x.sqlite", "tmp"])
		self.assertTrue((self.one / "docs" / "a").is_file())
		self.assertEqual(self.clean(14.1), ([], []))
		self.assertFalse((self.root / "gone").exists())

	def test_age_per_file(self):
		"""Age counts per file, not per folder; an old time that a copy keeps does not make a new file old."""
		copied = self.old(self.one / ".smk" / "tmp" / "d" / "copied")
		os.utime(copied, (self.now - 30 * DAY,) * 2)
		self.assertEqual(self.clean(1), ([], []))
		self.write(self.one / ".smk" / "tmp" / "d" / "new")
		real = os.lstat
		with mock.patch.object(self.F.os, "lstat", lambda p: mock.Mock(st_mode=real(p).st_mode, st_mtime=real(p).st_mtime, st_ctime=real(p).st_mtime, st_size=4)):
			self.assertEqual(self.clean()[0], [".smk of project home: removed 1 file(s), 0.0 MB"])
		self.assertEqual(self.left(), [".gitignore", "tmp/d/new"])

	def test_jobs(self):
		"""What a closed job left goes at once, in every project. What a running one has under its name stays however old, and so does what was
		changed since its start."""
		for project in (self.one, self.two):
			for name in ("closed/a", "closed.log", "closed-2/a", "runs/a", "runs.txt", "loose"):
				self.old(project / ".smk" / "tmp" / name)
		self.jobs(("closed", "DONE", 5000), ("runs", "RUNNING", 1000), ("runs", "DONE", 9000))
		self.assertEqual(self.clean()[0], [".smk of project home: removed 2 file(s), 0.0 MB", ".smk of project two: removed 2 file(s), 0.0 MB"])
		self.assertEqual(self.left(), [".gitignore", "tmp/closed-2/a", "tmp/loose", "tmp/runs.txt", "tmp/runs/a"])
		self.assertEqual(self.left("two"), self.left())
		self.clean(20)
		self.assertEqual(self.left(), [".gitignore", "tmp/closed-2/a", "tmp/loose", "tmp/runs.txt", "tmp/runs/a"])
		self.jobs(("runs", "RUNNING", -10 * DAY))	# started ten days from now, before the clean-up
		self.clean(20)
		self.assertEqual(self.left(), [".gitignore", "tmp/runs.txt", "tmp/runs/a"])
		self.jobs(("runs", "DONE", 0))
		self.clean()
		self.assertEqual(self.left(), [".gitignore", "tmp"])

	def test_archived_job(self):
		"""An archived entry closes its job, also without `done`."""
		self.old(self.one / ".smk" / "tmp" / "gone" / "a")
		(self.root / "procs.json").write_text(json.dumps([{"kind": "agent", "agent": "gone", "state": "ORPHANED", "archived": True,
		                                                   "added": "2020-01-01 00:00:00"}]))
		self.clean()
		self.assertEqual(self.left(), [".gitignore", "tmp"])

	def test_job_without_a_known_worker(self):
		"""A job that is neither closed nor seen alive counts as running until its entry and its status file are 14 days old."""
		status = self.write(self.root / "status.md")
		self.patch(self.F.M, "status_abspath", lambda e: str(status))
		state = sorted(set(self.F.RESERVED) - set(self.F.LIVE))[0]
		self.old(self.one / ".smk" / "tmp" / "job" / "a")
		self.jobs(("job", state, 20 * DAY))
		self.clean(13.9)
		self.assertIn("tmp/job/a", self.left())
		os.utime(status, (time.time() + 5 * DAY,) * 2)
		self.clean(15)
		self.assertIn("tmp/job/a", self.left(), "its status file is newer")
		self.clean(19.1)
		self.assertNotIn("tmp/job/a", self.left())

	def test_in_use(self):
		"""What a process works in or names stays, and a lock file that is held."""
		for name in "ab":
			self.old(self.one / ".smk" / "tmp" / name)

		def check(path):
			"""Somebody uses `a`."""
			if path.endswith("a"):
				raise self.F._Keep("a process runs in it")
		self.guard.check = check
		self.clean(15)
		self.assertEqual(self.left(), [".gitignore", "tmp/a"])
		self.guard.check = lambda path: None
		self.old(self.one / ".smk" / "tmp" / "x.lock")
		with mock.patch.object(self.F, "_lock_held", lambda path: True):
			self.clean(15)
		self.assertEqual(self.left(), [".gitignore", "tmp/x.lock"])

	def test_links_and_letter_case_folders(self):
		"""A link is removed, never followed; a folder that is a link is not cleaned; the only copy of a renamed file is reported and kept."""
		outside = self.old(self.root / "outside" / "a")
		folders.project_temp(str(self.one))
		(self.one / ".smk" / "tmp" / "l").symlink_to(outside.parent, target_is_directory=True)
		self.old(self.one / ".smk" / "tmp" / (PC.CASE_PREFIX + "x") / "entry")
		_, warnings = self.clean(15)
		self.assertEqual(self.left(), [".gitignore", "tmp/%sx/entry" % PC.CASE_PREFIX])
		self.assertIn("can hold the only copy of a file", warnings[0])
		self.write(outside.parent / ".gitignore")
		for place in (self.two / ".smk", self.two / ".smk" / "tmp"):
			place.parent.mkdir(exist_ok=True)
			if place.name == "tmp":
				self.write(place.parent / ".gitignore")
			place.symlink_to(outside.parent, target_is_directory=True)
			self.clean(15)
			place.unlink()
		self.assertTrue(outside.is_file())

	def test_folder_made_by_hand(self):
		"""It gets the .gitignore that hides it, not in a preview; a write error is a warning, and a late run goes on the next day."""
		self.old(self.one / ".smk" / "tmp" / "a")
		self.clean(dry=True)
		self.assertEqual(self.left(), ["tmp/a"])
		self.clean()
		self.assertEqual((self.one / ".smk" / ".gitignore").read_text(), "*\n")
		with mock.patch.object(self.F.os, "unlink", side_effect=PermissionError(13, "denied")):
			self.assertIn("cannot be removed (denied)", self.clean(15)[1][0])
		self.assertIn("time limit reached", self.F._project_temps(False, self.now + 15 * DAY, time.monotonic() - 1)[1][0])
		self.assertIn("tmp/a", self.left())

	def test_part_of_the_maintenance(self):
		"""part_temp runs it and reports it; what a killed merge had set aside moves out first; one project is cleaned like several."""
		self.patch(tempfile, "tempdir", str(self.write(self.root / "sys" / "x").parent))
		self.patch(self.F.M, "STATE", str(self.root / "state"))
		self.old(self.one / ".smk" / "tmp" / "a")
		conf = {"temp_days": 2, "state_days": 30}
		self.assertIn(".smk of project home: removed 1 file(s), 0.0 MB", self.F.part_temp(conf, False, self.now + 15 * DAY)[0])
		side_files.clean_noted.assert_any_call(str(self.one))
		side_files.clean_noted.reset_mock()
		self.F.part_temp(conf, True, self.now)
		side_files.clean_noted.assert_not_called()
		self.patch(home, "PROJECTS", None)
		self.patch(home, "PROJECT", str(self.two))
		self.old(self.two / ".smk" / "tmp" / "a")
		self.assertEqual(self.clean(15)[0], [".smk of project home: removed 1 file(s), 0.0 MB"])


if __name__ == "__main__":
	unittest.main()
