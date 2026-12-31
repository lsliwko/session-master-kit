#!/usr/bin/env python3
"""Side files of project files lie outside the project (smk/base/side_files.py): one place for every process, also from hook.sh; a kit before
15.1.0 and this one exclude each other; hand edits are kept; old side files move once; leftovers of killed processes go; no kit command
leaves one in a project; a moved project keeps them; an interrupted upgrade never replaces a newer ledger. Temporary home, state and projects only.
Usage: python3 -I tests/default/test-kit-side-files.py [KIT_ROOT]"""
import glob
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import kit_loader  # noqa: E402
kit_loader.install()
from smk.base import flat, side_files  # noqa: E402
flat.KL, flat.KIT = kit_loader, KIT
from smk.dashboard import ownership  # noqa: E402
from smk.install import installer, ledger_upgrade  # noqa: E402
from smk.upkeep import side_cleanup  # noqa: E402
POSIX = os.name == "posix"
OLD_KIT = """import sys, time
sys.path.insert(0, sys.argv[1])
from smk.base import platform_compat
with platform_compat.state_files().locked(sys.argv[2], 5, ".flock"):	# the ledger lock of the kits before 15.1.0
	print("held", flush=True)
	sys.stdin.read()
"""


class SideFiles(unittest.TestCase):
	"""Functions of the module, called in this process with a temporary state root."""

	def setUp(self):
		"""Make a project folder and a state root."""
		self.tmp = os.path.realpath(tkit.temp_dir("kit-side-"))
		self.docs = os.path.join(self.tmp, "proj", "docs")
		os.makedirs(self.docs)
		self.file = tkit.write(os.path.join(self.docs, "ledger.jsonl"), "{}\n")
		env = patch.dict(os.environ, SESSION_MASTER_STATE_ROOT=os.path.join(self.tmp, "root"))
		env.start()
		self.addCleanup(env.stop)
		self.S, self.SF = side_files, side_files.PC.state_files()
		self.flock = self.file + ".flock"

	def project_files(self):
		"""Names in the docs folder of the project."""
		return sorted(os.listdir(self.docs))

	def record(self, pid, age, start="Mon Jan  1 00:00:00 2024"):
		"""Write the old lock file with an owner PID that took it AGE seconds ago."""
		with open(self.flock, "w+") as f:
			self.SF.record_lock(f, (pid, start))
		raw = tkit.read(self.flock)
		raw = re.sub(r'("acquired": ?)[0-9.]+', lambda m: m.group(1) + repr(time.time() - age), raw)
		tkit.write(self.flock, raw)
		return raw

	def ended_pid(self):
		"""The pid of a process that has ended."""
		child = subprocess.Popen([sys.executable, "-c", ""])
		child.wait()
		return child.pid

	def old_kit(self, waits=False):
		"""Start a process that holds the lock of an old kit; with WAITS it is still waiting for it."""
		code = OLD_KIT.replace("with ", "print('starts', flush=True)\nwith ", 1)
		child = subprocess.Popen([sys.executable, "-I", "-c", code, KIT, self.file], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
		self.addCleanup(lambda: (child.kill(), child.wait(), child.stdin.close(), child.stdout.close()))
		self.assertEqual(child.stdout.readline(), "starts\n")
		if not waits:
			self.assertEqual(child.stdout.readline(), "held\n")
		return child

	def test_place(self):
		"""One folder per real folder path, whatever the state folder of the process is; shortened names stay apart."""
		want = os.path.join(self.tmp, "root", "machine", "files", self.docs.strip("/").replace("/", "+"), "ledger.jsonl.flock")
		if POSIX:
			self.assertEqual(self.S.path(self.file, ".flock"), want)
		before = self.S.path(self.file, ".flock")
		with patch.dict(os.environ, SESSION_MASTER_DIR=os.path.join(self.tmp, "other"), CLAUDE_MASTER_DIR=os.path.join(self.tmp, "third")):
			self.assertEqual(self.S.path(self.file, ".flock"), before)
		if POSIX:
			link = os.path.join(self.tmp, "link")
			os.symlink(self.docs, link)
			self.assertEqual(self.S.path(os.path.join(link, "ledger.jsonl")), self.S.path(self.file))
			self.assertEqual(tkit.kit_state(link), tkit.kit_state(self.docs))
		plus, plain = (os.path.join(self.tmp, *n) for n in (("a+b",), ("a", "b")))
		self.assertNotEqual(tkit.side(plus + "/x"), tkit.side(plain + "/x"))
		self.assertRegex(os.path.basename(os.path.dirname(tkit.side(plus + "/x"))), r"\+[0-9a-f]{16}$")
		deep = [os.path.join(self.tmp, *["d" * 60] * 5, last) for last in ("one", "two")]
		names = [os.path.basename(os.path.dirname(tkit.side(d + "/x"))) for d in deep]
		self.assertNotEqual(*names)
		self.assertLess(max(map(len, names)), 100)

	def test_letter_case(self):
		"""On a disk that ignores the letter case every spelling of a folder leads to the same side files."""
		folder = os.path.join(self.tmp, "Case+Folder")
		os.makedirs(folder)
		typed = os.path.join(self.tmp, "case+folder")
		if not os.path.isdir(typed):
			self.skipTest("the disk tells letter cases apart")
		self.S.keep(tkit.write(os.path.join(folder, "x"), "text"), "old")
		self.assertEqual(self.S.path(os.path.join(folder, "x")).lower(), self.S.path(os.path.join(typed, "x")).lower())
		self.assertEqual(len(tkit.kept(os.path.join(typed, "x"), "old")), 1)

	@unittest.skipUnless(POSIX, "sh")
	def test_hook_launcher(self):
		"""hook.sh finds the server file of the same folder without Python; a path with a "+" goes to the Python client."""
		tools = os.path.join(self.tmp, "bin")
		log = os.path.join(self.tmp, "calls")
		for name, body in (("curl", 'echo "curl $3" >> "%s"; exit 22' % log), ("python3.14", '[ "$1" = -c ] || echo "python $2" >> "%s"' % log)):
			os.chmod(tkit.write(os.path.join(tools, name), "#!/bin/sh\n%s\n" % body), 0o755)
		env = {"PATH": tools + ":/usr/bin:/bin", "HOME": self.tmp, "TMPDIR": self.tmp, "SESSION_MASTER_STATE_ROOT": os.environ["SESSION_MASTER_STATE_ROOT"]}
		tkit.write(os.path.join(tkit.kit_state(os.path.join(self.tmp, "a", "b")), "server.curl"), "# pid %d\n" % os.getpid())	# not the one of a+b
		for folder, calls in (("plain kit", ["curl", "python"]), ("a+b", ["python"])):
			kit = os.path.join(self.tmp, folder)
			hook = tkit.write(os.path.join(kit, "hook.sh"), tkit.read(os.path.join(KIT, "hook.sh")))
			curl = tkit.write(os.path.join(tkit.kit_state(kit), "server.curl"), "# pid %d\n" % os.getpid())
			tkit.write(os.path.join(self.tmp, "other", folder, "x"), "")	# CDPATH must not lead there
			env["CDPATH"] = os.path.join(self.tmp, "other")
			for root in (env["SESSION_MASTER_STATE_ROOT"], None):
				if root is None:	# the default root below the home folder
					run = dict(env)
					del run["SESSION_MASTER_STATE_ROOT"]
					curl = tkit.write(os.path.join(tkit.kit_state(kit, run), "server.curl"), "# pid %d\n" % os.getpid())
				else:
					run = env
				tkit.write(log, "")
				done = subprocess.run(["sh", os.path.relpath(hook, self.tmp), "stop"], input=b"{}", env=run, cwd=self.tmp, timeout=150, check=True, capture_output=True)
				self.assertEqual(done.stdout, b"")
				lines = tkit.read(log).splitlines()
				self.assertEqual([n.split()[0] for n in lines], calls, (folder, root))
				if "curl" in calls:
					self.assertEqual(os.path.realpath(lines[0][5:]), os.path.realpath(curl))

	def test_old_kit_excludes(self):
		"""While an old kit holds its lock beside the ledger, this kit waits; afterwards it takes both and names no new owner."""
		child = self.old_kit()
		began = time.monotonic()
		with self.assertRaises(self.SF.LockTimeout):
			with self.S.lock(self.file, 0.3, ".flock"):
				self.fail("both kits hold the ledger")
		self.assertLess(time.monotonic() - began, 60)
		child.stdin.close()
		child.wait()
		before = tkit.read(self.flock)
		with self.S.lock(self.file, 5, ".flock"):
			busy = subprocess.run([sys.executable, "-I", "-c", OLD_KIT.replace(", 5,", ", 0.2,"), KIT, self.file], input="", capture_output=True, text=True)
			self.assertIn("LockTimeout", busy.stderr)
		self.assertEqual(tkit.read(self.flock), before, "the record of the old owner is unchanged")

	def test_old_kit_waits(self):
		"""An old kit that starts while this one holds the ledger finds a lock beside it, though none lay there, and then excludes this kit."""
		with self.S.lock(self.file, 1, ".flock"):
			child = self.old_kit(waits=True)
			with self.assertRaises(subprocess.TimeoutExpired):
				child.wait(0.3)
			with open(self.flock, "rb") as f:
				self.assertFalse(self.SF.PC.lock_try(f), "the old kit finds the lock taken")
		self.assertEqual(child.stdout.readline(), "held\n")
		with self.assertRaises(self.SF.LockTimeout):
			self.S.lock(self.file, 0.1, ".flock").__enter__()

	def test_two_state_roots(self):
		"""Processes with different state roots exclude each other too, and leave no file in the project."""
		with self.S.lock(self.file, 1, ".flock"):
			with patch.dict(os.environ, SESSION_MASTER_STATE_ROOT=os.path.join(self.tmp, "root2")):
				with self.assertRaises(self.SF.LockTimeout):
					self.S.lock(self.file, 0.1, ".flock").__enter__()
		with patch.dict(os.environ, SESSION_MASTER_STATE_ROOT=os.path.join(self.tmp, "root2")), self.S.lock(self.file, 0, ".flock"):
			pass
		self.assertEqual(self.project_files(), ["ledger.jsonl"])

	def test_new_kits_exclude(self):
		"""Two processes of this kit exclude each other; the lock beside the file goes with it, also the one of a killed process."""
		with self.S.lock(self.file, 1, ".flock"):
			pass
		os.link(self.S.path(self.file, ".flock"), self.flock)
		with self.S.lock(self.file, 1, ".flock"):
			with self.assertRaises(self.SF.LockTimeout):
				self.S.lock(self.file, 0.1, ".flock").__enter__()
		with self.S.lock(self.file, 0, ".flock"):
			pass
		self.assertEqual(self.project_files(), ["ledger.jsonl"])

	def test_failed_old_lock_releases_the_new_one(self):
		"""A timeout at the old lock leaves the new lock free."""
		child = self.old_kit()
		with self.assertRaises(self.SF.LockTimeout):
			self.S.lock(self.file, 0.1, ".flock").__enter__()
		with self.SF.locked(self.S.path(self.file, ".flock"), 0, ""):
			pass
		child.stdin.close()

	def test_old_lock_retires(self):
		"""The old lock and its files go only when the owner has ended and an hour has passed; no recorded owner starts the hour."""
		views = self.file + ".views.json"
		ended = self.ended_pid()
		start = self.SF.lock_identity()[1]
		for pid, age, began, stays in ((ended, 7200, "x", False), (ended, 600, "x", True), (os.getpid(), 7200, start, True)):
			self.record(pid, age, began)
			tkit.write(views, "{}")
			with self.S.lock(self.file, 1, ".flock", (".views.json",)):
				pass
			self.assertEqual([os.path.exists(n) for n in (self.flock, views)], [stays] * 2, (pid, age))
		self.assertEqual(self.SF.read_json(self.S.path(self.file, ".views.json")), {})
		tkit.write(self.flock, "")
		with self.S.lock(self.file, 1, ".flock", (".views.json",)):
			pass
		self.assertTrue(os.path.exists(self.flock))
		with open(self.flock) as f:
			self.assertEqual(self.SF.lock_record(f)["pid"], os.getpid())

	def test_old_hashes_move(self):
		"""The hashes of the old kit go to the new place with its lock: the one of the present file counts, else the newer one."""
		same, edited = (tkit.write(os.path.join(self.docs, n), n) for n in ("same.md", "edited.md"))
		now = hashlib.sha256(b"same.md").hexdigest()
		tkit.write(self.S.path(self.file, ".views.json"), json.dumps({same: now, edited: "older", "x": "older"}))
		os.utime(self.S.path(self.file, ".views.json"), (1, 1))
		tkit.write(self.file + ".views.json", json.dumps({same: "newer", edited: "newer"}))
		self.record(self.ended_pid(), 7200)
		with self.S.lock(self.file, 1, ".flock", (".views.json",)):
			pass
		self.assertEqual(self.SF.read_json(self.S.path(self.file, ".views.json")), {same: now, edited: "newer", "x": "older"})
		self.assertEqual(self.project_files(), ["edited.md", "ledger.jsonl", "same.md"])

	def test_unwritable_place(self):
		"""Without write access to the side folder nothing is written, and the message names the setting."""
		os.makedirs(os.path.dirname(self.S.path(self.file)))
		os.mkdir(self.S.path(self.file, ".flock"))
		with self.assertRaisesRegex(OSError, "SESSION_MASTER_STATE_ROOT"):
			self.S.lock(self.file, 0, ".flock").__enter__()

	def test_keep(self):
		"""Every different content is kept once, also two in one second."""
		texts = ("one", "two", "one", "two", "three")
		with patch.object(self.S.time, "strftime", return_value="20260101-000000"):
			names = [self.S.keep(tkit.write(self.file, t), "hand-edit") for t in texts]
		self.assertEqual(names[:2], names[2:4])
		self.assertEqual(sorted(tkit.read(n) for n in tkit.kept(self.file)), ["one", "three", "two"])
		self.assertEqual(len(set(names)), 3)
		self.assertEqual({tkit.read(n) for n in names}, {"one", "two", "three"})

	def test_temporary_files_of_the_project(self):
		"""The project clean-up removes from .smk/tmp what an ended process left there, not the files of a living one."""
		project = os.path.join(self.tmp, "proj")
		now = int(time.time() * 1e6)
		old = tkit.write(os.path.join(project, ".smk", "tmp", "a.tmp.%d.%d.1" % (99999999, now - int(1e9))), "x")
		live = tkit.write(os.path.join(project, ".smk", "tmp", "a.tmp.%d.%d.2" % (os.getpid(), now)), "x")
		side_cleanup.clean(project, os.path.join(project, "session-master-kit"), self.file, self.file + "-quality", (), ())
		self.assertEqual((os.path.exists(old), os.path.exists(live)), (False, True))

	def test_temporary_files_of_the_running_services(self):
		"""The clean-up removes leftovers from the state folder, also one with [ in its name, its plugin folders and the kit's
		running files."""
		project = os.path.join(self.tmp, "proj")
		kit, state = os.path.join(project, "session-master-kit"), os.path.join(self.tmp, "state[1]")
		name = "a.tmp.%d.%d.1" % (99999999, int(time.time() * 1e6 - 1e9))
		folders = (state, os.path.join(state, "plugins", "x"), kit_loader.kit_state(kit), os.path.join(state, "server-requests"),
		           os.path.join(state, "server-waiting"), os.path.join(state, "server-waiting", "done"))
		old = [tkit.write(os.path.join(f, name), "x") for f in folders]
		side_cleanup.clean(project, kit, self.file, self.file + "-quality", (), (), state)
		self.assertEqual([os.path.exists(p) for p in old], [False] * len(old))

	@unittest.skipUnless(POSIX, "access rights of POSIX")
	def test_private_copies(self):
		"""A copy never has more access rights than its source, also while it is written."""
		os.chmod(tkit.write(self.file, "secret"), 0o600)
		modes, replace = [], self.SF.PC.replace_atomic
		with patch.object(self.SF.PC, "replace_atomic", side_effect=lambda a, b: (modes.append(os.stat(a).st_mode & 0o777), replace(a, b))):
			name = self.S.keep(self.file, "old")
		self.assertEqual(modes + [os.stat(name).st_mode & 0o777], [0o600] * 2)
		os.chmod(name, 0o644)
		self.assertEqual(self.S.keep(self.file, "old"), name)
		self.assertEqual(os.stat(name).st_mode & 0o777, 0o600)

	def test_unwritable_docs(self):
		"""Settings in a folder without write access are copied once and stay there; later changes count and make no copies."""
		beside = tkit.write(self.file + ".decision-exports.json", "{}")
		kit = os.path.join(self.tmp, "proj", "session-master-kit")
		with patch.object(self.S.os, "remove", side_effect=PermissionError(13, "Permission denied")):
			self.assertNotIn(beside, side_cleanup.clean(os.path.dirname(self.docs), kit, self.file, self.file + "-quality", (), ()))
			place = self.S.adopt(self.file, ".decision-exports.json")
			tkit.write(place, "changed")
			step = os.stat(beside).st_mtime_ns	# written within the same step of the file clock as the old file
			os.utime(place, ns=(step, step))
			for _ in range(2):
				self.assertEqual(tkit.read(self.S.adopt(self.file, ".decision-exports.json")), "changed")
		self.assertTrue(os.path.exists(beside))
		self.assertLessEqual(len(tkit.kept(self.file, "decision-exports.json")), 1)

	def test_moved_project(self):
		"""After its folder moved, a project finds its side files again; a copy and a new project at the old place never get them."""
		def settle(name):
			"""Settle the side files of the project NAME -> its settings and its kept settings."""
			file = os.path.join(self.tmp, name, "docs", "ledger.jsonl")
			self.S.settle(file, lambda n: hashlib.sha256(tkit.read(n).encode()).hexdigest() if os.path.exists(n) else "", (".exports.json",))
			place = self.S.path(file, ".exports.json")
			return tkit.read(place) if os.path.exists(place) else None
		tkit.write(self.S.path(self.file, ".exports.json"), "mine")
		self.assertEqual(settle("proj"), "mine")
		tkit.write(os.path.join(self.tmp, "copy", "docs", "ledger.jsonl"), "{}\n")
		self.assertIsNone(settle("copy"))
		os.rename(os.path.join(self.tmp, "proj"), os.path.join(self.tmp, "moved"))
		tkit.write(self.file, "another project")
		self.assertIsNone(settle("proj"), "a new project at the old place starts without settings")
		waiting = glob.glob(glob.escape(self.S.path(self.file, ".origin.json")) + ".*")
		self.assertEqual([len(n.rsplit(".", 1)[1]) for n in waiting if not n.endswith("lock")], [16], "short names for Windows paths")
		self.assertEqual(settle("moved"), "mine")
		self.assertEqual(settle("proj"), None)
		os.rename(os.path.join(self.tmp, "moved"), os.path.join(self.tmp, "again"))
		self.assertEqual(settle("again"), "mine")

	def test_state_folder_in_the_kit(self):
		"""KIT/.state stays when it is the state folder of the project: given by the caller, or seen by its files."""
		kit = os.path.join(self.tmp, "proj", "session-master-kit")
		state = os.path.join(kit, ".state")
		note = tkit.write(os.path.join(state, "note"), "{}")
		self.assertEqual(side_cleanup.move_kit_state(kit, state), [])
		self.assertEqual(side_cleanup.move_kit_state(kit, os.path.join(state, "inner")), [])
		master = tkit.write(os.path.join(state, "master.json"), "{}")
		self.assertEqual(side_cleanup.move_kit_state(kit, os.path.join(self.tmp, "state")), [])
		os.remove(master)
		self.assertEqual(side_cleanup.move_kit_state(kit, os.path.join(self.tmp, "state")), [note])

	def test_interrupted_upgrade(self):
		"""The recovery files of an interrupted upgrade replace only what it wrote: a ledger with later entries stays, and so do hand edits."""
		root = os.path.join(self.tmp, "proj")
		upgrade = ledger_upgrade.Upgrade(root, os.path.join(root, "session-master-kit"), {}, os.path.join(self.tmp, "state"))
		tkit.write(str(upgrade.tasks), "tasks")
		changes = {upgrade.path: b"converted", upgrade.tasks: b"new tasks"}
		for later in ("{}\n", "converted"):
			tkit.write(self.file, "{}\n")
			upgrade._save(changes)
			tkit.write(self.file, later)
			tkit.write(str(upgrade.tasks), "by hand")
			upgrade.restore()
			self.assertEqual((tkit.read(self.file), tkit.read(str(upgrade.tasks))), ("{}\n", "tasks"))
			self.assertFalse(upgrade.recovery.exists())
		self.assertEqual([tkit.read(n) for n in tkit.kept(str(upgrade.tasks), "old")], ["by hand"])
		upgrade._save(changes)
		tkit.write(self.file, "{}\n{}\n")
		upgrade.restore()
		self.assertEqual(tkit.read(self.file), "{}\n{}\n")
		self.assertFalse(upgrade.recovery.exists())
		self.assertEqual([tkit.read(os.path.join(n, "0")) for n in glob.glob(glob.escape(str(upgrade.recovery)) + ".kept-*")], ["{}\n"])

	def test_unwritable_marker(self):
		"""An install that cannot write its marker says where and how to go on, and does not start."""
		root = tkit.write(os.path.join(self.tmp, "file"), "")
		with patch.dict(os.environ, SESSION_MASTER_STATE_ROOT=root), patch("sys.stderr", new_callable=io.StringIO) as err, \
				patch.object(installer, "M", SimpleNamespace(INSTALL_MARKER="install.pending", lock_try=side_files.PC.lock_try)):
			self.assertEqual(installer._with_marker(os.path.join(self.tmp, "proj", "session-master-kit"), self.fail), 2)
		self.assertRegex(err.getvalue(), "(?s)^install: [^\n]*%s[^\n]*SESSION_MASTER_STATE_ROOT[^\n]*\n$" % re.escape(root))

	def test_accents(self):
		"""macOS takes both spellings of an accented letter for one folder: one side folder."""
		for name in ("Caf\u00e9", "Caf\u00e9+x"):
			folders = [os.path.join(self.tmp, unicodedata.normalize(form, name)) for form in ("NFC", "NFD")]
			with patch.object(sys, "platform", "darwin"):
				self.assertEqual(*map(kit_loader.side_folder, folders))

	def test_long_side_folder_on_windows(self):
		"""A side folder that leaves no room below 260 characters gets the short name; one that exists stays in use."""
		windows = SimpleNamespace(name="nt", path=os.path, environ=os.environ, fsencode=os.fsencode)
		deep = os.path.join(os.path.abspath(os.sep), *["folder" * 5] * 5)	# 155 characters wherever the test runs
		with patch.dict(os.environ, SESSION_MASTER_STATE_ROOT=os.path.join(self.tmp, "s")), patch.object(kit_loader, "os", windows):
			short = kit_loader.side_folder(deep)
			self.assertLess(len(os.path.basename(short)), 60)
			made = os.path.join(os.path.dirname(short), os.path.realpath(deep).replace("\\", "/").replace(":", "").strip("/").replace("/", "+"))
			if os.name != "nt":
				os.makedirs(made)
				self.assertEqual(kit_loader.side_folder(deep), made)

	def test_adopt(self):
		"""An old side file moves; when both exist, the newer one counts and the other one is kept as a backup."""
		tkit.write(self.file + ".exports.json", "first")
		place = self.S.adopt(self.file, ".exports.json")
		self.assertEqual(tkit.read(place), "first")
		newer = os.stat(place).st_mtime + 5  # two writes in one clock tick have the same time
		os.utime(tkit.write(self.file + ".exports.json", "second"), (newer, newer))
		self.S.adopt(self.file, ".exports.json")
		self.assertEqual(tkit.read(place), "second")
		self.assertEqual([tkit.read(n) for n in tkit.kept(self.file, "exports.json")], ["first"])
		os.utime(tkit.write(self.file + ".exports.json", "third"), (1, 1))
		self.S.adopt(self.file, ".exports.json")
		self.assertEqual(tkit.read(place), "second")
		self.assertEqual(sorted(tkit.read(n) for n in tkit.kept(self.file, "exports.json")), ["first", "third"])
		self.assertEqual(self.project_files(), ["ledger.jsonl"])

	def test_export_settings(self):
		"""The settings of the decision exports: the file beside the ledger moves out once, a new one is made outside."""
		ledger = SimpleNamespace(settle_side_files=lambda: None)
		with patch.object(flat, "MASTER", SimpleNamespace(ledger_path=lambda: self.file, _submod=lambda name: ledger)), patch.dict(flat.MODS):
			topics = flat.submod("question_topics")
			place = self.S.path(self.file, ".decision-exports.json")
			self.assertEqual(topics.state_path(), place)
			tkit.write(self.file + ".decision-exports.json", "{}")
			self.assertEqual(topics.state_path(), place)
		self.assertEqual(self.project_files(), ["ledger.jsonl"])
		self.assertEqual(tkit.read(place), "{}")

	def test_two_movers(self):
		"""A process that waited for the move of another one takes its result."""
		beside, locked = tkit.write(self.file + ".exports.json", "first"), self.SF.locked

		def after_the_other(place, *args, **kw):
			"""Let the other process move the file before this one gets the lock."""
			if os.path.exists(beside):
				tkit.write(place, "first")
				os.remove(beside)
			return locked(place, *args, **kw)
		with patch.object(self.SF, "locked", after_the_other):
			place = self.S.adopt(self.file, ".exports.json")
		self.assertEqual(tkit.read(place), "first")
		self.assertEqual(tkit.kept(self.file, "exports.json"), [])

	def test_moved_backups(self):
		"""Backups of old kits move with their content; files with other names stay."""
		view = tkit.write(os.path.join(self.docs, "open-tasks.md"), "view")
		tkit.write(view + ".hand-edit.bak", "edited")
		tkit.write(view + ".pre-ledger.bak", "older")
		settings = tkit.write(os.path.join(self.docs, "settings.json"), "{}")
		tkit.write(settings + ".bak", "s1")
		tkit.write(settings + ".bak.1766400000000000000", "s2")
		mine = [tkit.write(n, "mine") for n in (view + ".bak", view + ".hand-edit.bak.txt", settings + ".bak.txt")]
		self.S.clean_project([view], settings=[settings])
		self.assertEqual([tkit.read(n) for n in tkit.kept(view)], ["edited"])
		self.assertEqual([tkit.read(n) for n in tkit.kept(view, "pre-ledger")], ["older"])
		self.assertEqual({tkit.read(n) for n in tkit.kept(settings, "old")}, {"s1", "s2"})
		self.assertEqual(self.project_files(), sorted([os.path.basename(n) for n in mine] + ["ledger.jsonl", "open-tasks.md", "settings.json"]))

	def test_failed_copy_keeps_the_old_backup(self):
		"""A backup stays beside its file when its copy cannot be written."""
		tkit.write(self.file + ".hand-edit.bak", "edited")
		with patch.object(self.SF, "write_file", side_effect=OSError("full")):
			self.assertEqual(self.S.clean_project([self.file]), [])
		self.assertEqual(tkit.read(self.file + ".hand-edit.bak"), "edited")

	def test_leftover_temps(self):
		"""Temp files of a killed writer go after a minute, those of a running process after an hour; other names stay."""
		now, ended = time.time(), self.ended_pid()
		cases = {(ended, 120): False, (ended, 10): True, (os.getpid(), 120): True, (os.getpid(), 7200): False}
		names = {c: tkit.write("%s.tmp.%d.%d.0" % (self.file, c[0], int((now - c[1]) * 1e6)), "x") for c in cases}
		mine = tkit.write(self.file + ".tmp.1", "mine")
		self.S.clean_project([], folders=[self.docs])
		self.assertEqual({c: os.path.exists(n) for c, n in names.items()}, cases)
		self.assertTrue(os.path.exists(mine))

	def test_killed_writer(self):
		"""The temp name of a writer that is killed before its rename is one that the cleaning knows."""
		start = ("import os, sys\nsys.path.insert(0, sys.argv[1])\nimport kit_loader\nkit_loader.install()\nfrom smk.base import platform_compat\n"
		         "platform_compat.replace_atomic = lambda *a: os._exit(9)\n")
		for code in ("platform_compat.state_files().write_file(sys.argv[2], 'new')\n",
		             "from smk.install import installer\ninstaller._atomic_write(sys.argv[2], 'new')\n"):
			run = subprocess.run([sys.executable, "-I", "-c", start + code, KIT, self.file], capture_output=True, text=True)
			self.assertEqual(run.returncode, 9, run.stderr)
			self.assertEqual(len(self.project_files()), 2)
			self.assertEqual(len(self.S.clean_temps(self.docs, time.time() + 61)), 1)
			self.assertEqual(self.project_files(), ["ledger.jsonl"])

	def test_killed_merge(self):
		"""What a killed merge leaves in any folder of the project goes at the next cleaning; its temp folder moves out with the kept files."""
		root, temp = os.path.join(self.tmp, "proj"), os.path.join(self.tmp, "proj", ".smk", "tmp")
		start = ("import os, sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\nfrom smk.base import platform_compat\nfrom smk.copies import copies, patches\n"
		         "platform_compat.replace_atomic = lambda a, b: os._exit(9) if str(b).endswith('a.txt') else os.replace(a, b)\nroot = Path(sys.argv[2])\n")
		tkit.write(os.path.join(root, "a.txt"), "the original")
		write = "copies.apply_actions(str(root), [{'op': 'write', 'path': 'src/deep/a.txt', 'data': b'new', 'mode': 0o644}])\n"
		for code in (write, "from smk.project import folders\nplatform_compat.TEMP_PLACE = folders.temp_place([str(root)])\n" + write,	# as in a running kit
		             "old = patches._read(root / 'a.txt')\npatches._install(root, {'a.txt': old}, {'a.txt': (b'new', 0o644)}, {'a.txt': 'p'})\n"):
			run = subprocess.run([sys.executable, "-I", "-c", start + code, KIT, root], capture_output=True, text=True)
			self.assertEqual(run.returncode, 9, run.stderr)
		self.assertEqual(len(os.listdir(os.path.join(root, "src", "deep"))), 1)
		self.assertEqual(len(os.listdir(temp)), 2)
		stage, = [os.path.join(temp, n) for n in os.listdir(temp) if "merge-patches" in n]
		running = self.S.note(root, [os.path.join(root, "src")])
		self.assertEqual(len(self.S.clean_noted(root)), 3)
		self.assertEqual((os.listdir(os.path.join(root, "src", "deep")), os.listdir(temp)), ([], []))
		self.assertEqual(sorted(os.listdir(root)), [".smk", "a.txt", "docs", "src"])
		self.assertEqual(tkit.read(self.S.path(os.path.join(root, os.path.basename(stage))) + "/old/a.txt"), "the original")
		self.assertTrue(os.path.exists(running))
		self.assertEqual(self.S.clean_noted(root), [])

	@unittest.skipUnless(POSIX, "folder names with a drive letter are not read back")
	def test_running_dashboard(self):
		"""The record and the lock of a running dashboard of an old kit stay until it ends; the other running files move at once."""
		kit = os.path.join(self.tmp, "proj", "session-master-kit")
		old, new = os.path.join(kit, ".state"), kit_loader.kit_state(kit)
		pid = tkit.write(os.path.join(old, "dashboard-9001.pid"), str(os.getpid()))
		for name in ("dashboard-9001.pid.json", "dashboard.lock", "dashboard-9001.log", "server.log"):
			tkit.write(os.path.join(old, name), "{}")
		side_cleanup.move_kit_state(kit)
		self.assertEqual(sorted(os.listdir(old)), ["dashboard-9001.pid", "dashboard-9001.pid.json", "dashboard.lock"])
		self.assertEqual(sorted(os.listdir(new)), ["dashboard-9001.log", "server.log"])
		self.assertEqual(ownership.records(*ownership.folders(kit)), [(9001, pid)])
		tkit.write(pid, str(self.ended_pid()))
		side_cleanup.move_kit_state(kit)
		self.assertFalse(os.path.exists(old))

	def test_dashboard_lock(self):
		"""A dashboard start waits for a transition of an old kit while records lie in its folder; later only the new lock is used."""
		kit = os.path.join(self.tmp, "proj", "session-master-kit")
		old = os.path.join(kit, ".state")
		with ownership.transition(kit, wait=0) as state:
			self.assertEqual(state, kit_loader.kit_state(kit))
		self.assertFalse(os.path.exists(old))
		tkit.write(os.path.join(old, "dashboard-9001.pid"), "1")
		with self.SF.locked(os.path.join(old, "dashboard"), 5):
			with self.assertRaises(OSError):
				with ownership.transition(kit, wait=0):
					self.fail("two transitions at once")
		with ownership.transition(kit, wait=0):
			with self.assertRaises(OSError):
				with self.SF.locked(os.path.join(old, "dashboard"), 0):
					self.fail("two transitions at once")

	def test_deleted_projects(self):
		"""The side folder of a deleted folder goes after 30 days; one with a backup, a recovery folder, retired or merged files or a living
		source stays, and all stay when the source folder cannot be entered."""
		later, made = time.time() + 31 * 86400, {}
		for name in ("gone", "backup", "upgrade", "pruned", "stage", "alive"):
			made[name] = os.path.join(self.tmp, name, "docs")
			tkit.write(self.S.path(os.path.join(made[name], "x"), ".lock"), "")
		tkit.write(self.S.path(os.path.join(made["backup"], "x"), ".hand-edit-20260101-000000.bak"), "edit")
		os.makedirs(self.S.path(os.path.join(made["upgrade"], "ledger-upgrade")))
		tkit.write(self.S.path(os.path.join(made["pruned"], "pruned-20260101-000000", "x.py")), "")
		os.makedirs(self.S.path(os.path.join(made["pruned"], "pruned-20260101-000000")))
		os.makedirs(self.S.path(os.path.join(made["stage"], ".merge-patches-x")))
		os.makedirs(made["alive"])
		self.assertEqual(self.S.clean_side_folders(), [])
		with patch.object(self.S.os, "lstat", side_effect=PermissionError(13, "Permission denied")):
			self.assertEqual(self.S.clean_side_folders(now=later), [])
		gone = [os.path.dirname(self.S.path(os.path.join(made["gone"], "x")))] if POSIX else []	# Windows: a name does not give back its path
		self.assertEqual(self.S.clean_side_folders(now=later), gone)


class Project(unittest.TestCase):
	"""Kit commands in a temporary project with the kit installed."""

	@classmethod
	def setUpClass(cls):
		"""Install the kit into an empty project."""
		cls.proj = tkit.temp_project("kit-side-proj-")
		cls.root = os.path.realpath(cls.proj.proj)
		cls.env = dict(cls.proj.env, SESSION_MASTER_PID=str(os.getpid()), MASTER_NO_PLUGINS="1")
		cls.kit = os.path.join(cls.root, "session-master-kit")
		cls.install()
		os.remove(os.path.join(cls.kit, "session-master-config.json"))	# the tests are about a project without the list places of a new one

	@classmethod
	def install(cls):
		"""Run the installer of the checkout for the project."""
		code, out, err = cls.proj.run(os.path.join(KIT, "installer.py"), "install", cls.root, "--no-self-test", env=cls.env)
		assert code == 0, out + err
		return out

	def call(self, *args):
		"""Run a kit command in the project."""
		code, out, err = self.proj.run(os.path.join(self.kit, "master.py"), *args, env=self.env)
		self.assertEqual(code, 0, out + err)
		return out + err

	def leftovers(self):
		"""Every file in the project that is a lock, a backup, a record of hashes, a temp file or a running file of the kit."""
		found = []
		for folder, _, names in os.walk(self.root):
			for name in names:
				full = os.path.join(folder, name)
				rel = os.path.relpath(full, self.root).replace(os.sep, "/")
				if not POSIX and name == "install.pending" and not os.path.getsize(full):	# see test_4_upgrade
					continue
				if re.search(r"\.(lock|flock|guard|bak|pid|log|db)\b|\.views\.json|\.decision-exports|\.tmp\.|(^|/)\.state/", rel):
					found.append(rel)
		return found

	def test_1_commands(self):
		"""Install, claim, questions, tasks, a hand edit and a second install leave no side file in the project; the hand edit is kept."""
		self.call("claim", "alpha")
		self.call("t-add", "--title", "First", "First task")
		self.call("q-add", "--title", "First", "First question")
		view = os.path.join(self.root, "docs", "open-tasks.md")
		tkit.write(view, tkit.read(view) + "\nmy line\n")
		said = self.call("t-add", "--title", "Second", "Second task")
		self.assertIn("edited by hand", said)
		self.assertIn("my line", tkit.read(tkit.kept(view, env=self.env)[0]))
		self.assertIn("Second task", tkit.read(view))
		self.assertEqual(len(tkit.kept(view, env=self.env)), 1)
		self.call("t-done", "1", "ready")
		self.install()
		self.assertEqual(self.leftovers(), [])
		self.assertFalse(os.path.exists(os.path.join(self.root, ".gitignore")))
		self.assertEqual(len(tkit.kept(view, env=self.env)), 1, "a view the kit wrote is no hand edit")

	def test_2_new_computer(self):
		"""Without the record of the last hashes an unknown view is kept before it is written again."""
		view = os.path.join(self.root, "docs", "open-tasks.md")
		self.call("t-add", "--title", "Third", "Third task")
		os.remove(tkit.side(os.path.join(self.root, "docs", "ledger.jsonl"), ".views.json", self.env))
		tkit.write(view, tkit.read(view) + "\nunseen line\n")
		before = len(tkit.kept(view, env=self.env))
		self.call("t-add", "--title", "Fourth", "Fourth task")
		kept = tkit.kept(view, env=self.env)
		self.assertEqual(len(kept), before + 1)
		self.assertTrue(any("unseen line" in tkit.read(n) for n in kept))

	def test_3_old_hashes(self):
		"""The hashes of a kit before 15.1.0 are read while its file exists: its last view is no hand edit, a later edit is one."""
		ledger, view = (os.path.join(self.root, "docs", n) for n in ("ledger.jsonl", "open-tasks.md"))
		self.call("t-add", "--title", "Fifth", "Fifth task")
		new = tkit.side(ledger, ".views.json", self.env)
		text = tkit.read(view) + "\nwritten by the old kit\n"
		tkit.write(view, text)
		key = next(k for k in json.loads(tkit.read(new)) if k.endswith("open-tasks.md"))
		tkit.write(ledger + ".views.json", json.dumps({key: hashlib.sha256(text.encode()).hexdigest()}))
		before = len(tkit.kept(view, env=self.env))
		self.assertNotIn("edited by hand", self.call("t-add", "--title", "Sixth", "Sixth task"))
		self.assertEqual(len(tkit.kept(view, env=self.env)), before)
		self.assertFalse(os.path.exists(ledger + ".views.json"))

	def test_4_upgrade(self):
		"""The install over an older kit moves its side files and running files once and says how many."""
		docs = os.path.join(self.root, "docs")
		view, settings = os.path.join(docs, "open-questions.md"), os.path.join(self.root, ".claude", "settings.json")
		tkit.write(view + ".hand-edit.bak", "an old edit")
		tkit.write(settings + ".bak", "{}")
		tkit.write(os.path.join(docs, "ledger.jsonl.decision-exports.json"), '{"docs/x.md": "1"}')
		old = os.path.join(self.kit, ".state")
		tkit.write(os.path.join(old, "server.log"), "log\n")
		tkit.write(os.path.join(old, "pycache", "x.bin"), "x")
		code = "import sys\nsys.path.insert(0, sys.argv[1])\nfrom smk.base import side_files\nprint(side_files.note(sys.argv[2], [sys.argv[3]]))\n"
		pid = int(subprocess.run([sys.executable, "-I", "-c", code, KIT, self.root, docs], capture_output=True, text=True,
		                         env=self.env, check=True).stdout.rsplit("-", 2)[1])
		tkit.write(os.path.join(docs, "b.md.tmp.%d.%d.1" % (pid, time.time_ns() // 1000)), "half")
		tkit.write(os.path.join(self.root, ".claude", "skills", "handover-session-master", "SKILL.md.tmp.%d.%d.0" % (pid, time.time_ns() // 1000 - 10 ** 8)), "half")
		self.assertRegex(self.install(), r"moved \d+ side file\(s\) of an older kit out of the project")
		self.assertEqual(self.leftovers(), [])
		if POSIX:
			self.assertFalse(os.path.exists(old))
		else:	# Windows cannot remove the marker of the install under its lock: it stays, empty, which means nothing
			self.assertEqual({n: os.path.getsize(os.path.join(old, n)) for n in os.listdir(old)}, {"install.pending": 0})
		self.assertIn("an old edit", [tkit.read(n) for n in tkit.kept(view, env=self.env)])
		self.assertEqual(tkit.read(tkit.side(os.path.join(docs, "ledger.jsonl"), ".decision-exports.json", self.env)), '{"docs/x.md": "1"}')
		self.assertEqual(tkit.read(os.path.join(tkit.kit_state(self.kit, self.env), "server.log")), "log\n")
		self.assertNotIn("moved", self.install())

	def test_5_unfinished_old_install(self):
		"""An upgrade that an older installer did not finish is finished by this one: the kit is closed until then and open afterwards."""
		marker = tkit.write(os.path.join(self.kit, ".state", "install.pending"), "upgrade")
		tkit.write(os.path.join(self.kit, ".state", "ledger-upgrade", "note"), "recovery")
		seen = []

		def stopped(held):
			"""Read what the installer sees and stop like a failed step does."""
			held.seek(0)
			seen.append(held.read())
			return 1
		with patch.dict(os.environ, self.env), patch.object(installer, "M", SimpleNamespace(
				INSTALL_MARKER="install.pending", lock_try=side_files.PC.lock_try)):
			self.assertEqual(installer._with_marker(self.kit, stopped), 1)
		self.assertEqual(seen, ["upgrade"])
		self.assertEqual(tkit.read(os.path.join(tkit.kit_state(self.kit, self.env), "ledger-upgrade", "note")), "recovery")
		self.assertIn("upgrade", tkit.read(marker) + tkit.read(os.path.join(tkit.kit_state(self.kit, self.env), "install.pending")))
		self.install()
		for name in (marker, os.path.join(tkit.kit_state(self.kit, self.env), "install.pending")):
			if POSIX:
				self.assertFalse(os.path.exists(name))
			else:	# Windows: an install marker stays, empty
				self.assertEqual(os.path.getsize(name), 0, name)
		self.assertEqual(self.leftovers(), [])

	def test_6_state_folder_in_the_kit(self):
		"""An install and the maintenance leave KIT/.state alone when SESSION_MASTER_DIR or the setting names it as the state folder."""
		note, config = os.path.join(self.kit, ".state", "note"), os.path.join(self.kit, "session-master-config.json")
		old = Path(config).read_bytes() if os.path.exists(config) else None
		setting = {key: value for key, value in self.env.items() if key not in ("SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR")}
		for env, text in ((dict(setting, SESSION_MASTER_DIR=os.path.dirname(note)), "{}"), (setting, '{"state_dir": "session-master-kit/.state"}')):
			tkit.write(config, text)
			tkit.write(note, "")
			with patch.object(type(self), "env", env):
				self.install()
				self.assertTrue(os.path.exists(note), text)
				self.call("maintenance", "--part", "stale")
			self.assertTrue(os.path.exists(note), text)
			shutil.rmtree(os.path.dirname(note))
		os.remove(config) if old is None else Path(config).write_bytes(old)

	def test_7_renamed_project(self):
		"""After the project folder was renamed the export settings are found again and the views are no hand edits."""
		self.call("t-add", "--title", "Seventh", "Seventh task")
		tkit.write(tkit.side(os.path.join(self.root, "docs", "ledger.jsonl"), ".decision-exports.json", self.env), '{"a": 1}')
		new = self.root + "-renamed"
		os.rename(self.root, new)
		try:
			code, out, err = self.proj.run(os.path.join(new, "session-master-kit", "master.py"), "t-add", "--title", "Eighth", "Eighth task",
			                               env=dict(self.env, CLAUDE_PROJECT_DIR=new), cwd=new)
			self.assertEqual((code, "edited by hand" in err), (0, False), out + err)
			self.assertEqual(tkit.kept(os.path.join(new, "docs", "open-tasks.md"), env=self.env), [])
			self.assertEqual(tkit.read(tkit.side(os.path.join(new, "docs", "ledger.jsonl"), ".decision-exports.json", self.env)), '{"a": 1}')
		finally:
			os.rename(new, self.root)


if __name__ == "__main__":
	unittest.main(verbosity=0)
