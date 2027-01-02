"""Dashboard panel "Projects": the rows, the date of the last commit (a fake git program answers; no real git runs), and the write of one
`git` value into the settings file."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401
import dashfix as F  # noqa: E402
from dash_request import Client  # noqa: E402

FAKE = r'''import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
	f.write(json.dumps(dict(args=args, cwd=os.getcwd(), alone=os.getsid(0) == os.getpid(), stdin=sys.stdin.read(),
	                        env={k: v for k, v in os.environ.items() if k.startswith("GIT_") or k == "LC_ALL"})) + "\n")
with open(os.path.join(".git", "answer"), encoding="utf-8") as f:
	answer = json.load(f)
time.sleep(answer.get("sleep", 0))
sys.stdout.write(answer.get("out", ""))
sys.stderr.write(answer.get("err", ""))
sys.exit(answer.get("rc", 0))
'''
DATE = "2026-01-02T03:04:05+01:00"
AGENT = ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SESSION_MASTER_PROJECT_ID")


@unittest.skipIf(os.name == "nt", "the fake git program is a script with a #! line")
class Panel(unittest.TestCase):
	"""One fixture home with added projects in folders of their own and a fake git first on PATH."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture, the fake git and the folders."""
		F.build()
		cls.env = mock.patch.dict(os.environ, F.ENV, clear=True)
		cls.env.start()
		cls.addClassCleanup(cls.env.stop)
		for name in AGENT:
			os.environ.pop(name, None)
		cls.tmp = Path(tkit.temp_dir("projects-panel-")).resolve()
		programs = cls.tmp / "bin"
		programs.mkdir()
		(programs / "git").write_text("#!%s\n%s" % (sys.executable, FAKE), encoding="utf-8")
		(programs / "git").chmod(0o755)
		os.environ.update(PATH=str(programs) + os.pathsep + os.environ["PATH"], FAKE_LOG=str(cls.tmp / "git.log"))
		cls.client = Client(F.KIT)
		from smk.dashboard import api_core, projects_panel
		cls.core, cls.p = api_core, projects_panel
		cls.config = Path(F.KIT) / "session-master-config.json"
		cls.original = cls.config.read_bytes()
		cls.addClassCleanup(cls.config.write_bytes, cls.original)

	def setUp(self):
		"""An empty cache and log and a settings file with the added projects."""
		for thread in list(self.p._READING.values()):
			thread.join(100)
		self.p._CACHE.clear()
		(self.tmp / "git.log").unlink(missing_ok=True)
		for name in ("one", "two"):
			shutil.rmtree(self.tmp / name, ignore_errors=True)
		self.one, self.two = self.repo("one"), self.repo("two")
		self.text = ('// settings\n{\n\t"project_name": "Home Name",\n\t"projects": {\n\t\t"one": {"folder": %s, "name": "First", "git": "read-only"},\n'
		             '\t\t"two": {\n\t\t\t\'folder\': %s, // c\n\t\t},\n\t\t"listed": {"name": "Listed"},\n\t},\n}\n') % (json.dumps(str(self.one)), json.dumps(str(self.two)))
		self.save(self.text)

	def repo(self, name, **answer):
		"""A folder that the fake git answers for."""
		folder = self.tmp / name
		(folder / ".git").mkdir(parents=True, exist_ok=True)
		self.answer(folder, **(answer or {"out": DATE + "\n"}))
		return folder

	def answer(self, folder, **answer):
		"""What the fake git says in FOLDER."""
		(Path(folder) / ".git" / "answer").write_text(json.dumps(answer), encoding="utf-8")

	def save(self, text):
		"""Write the settings file, byte for byte."""
		self.config.write_bytes(text.encode("utf-8"))

	def calls(self):
		"""What the fake git was asked."""
		try:
			return [json.loads(line) for line in (self.tmp / "git.log").read_text(encoding="utf-8").splitlines()]
		except FileNotFoundError:
			return []

	def api(self, method, path, body=None, expected=200, origin="http://127.0.0.1:8000"):
		"""One request against the dispatcher."""
		headers = {"Content-Type": "application/json"}
		if origin:
			headers["Origin"] = origin
		status, _, raw = self.client.request(method, "/api/v2" + path, headers, json.dumps(body).encode() if body is not None else b"")
		self.assertEqual(status, expected, (path, raw[:400]))
		reply = json.loads(raw)
		return reply["data" if reply["ok"] else "error"]

	def settle(self):
		"""Let the background reads of the configured folders end: a panel read shows "reading" for one that takes longer than its short
		wait, as git does on a loaded machine."""
		self.p.panel(None, {})
		for thread in list(self.p._READING.values()):
			thread.join()
		for thread in list(self.p._SCANNING.values()):
			thread.join()

	def rows(self):
		"""The rows of the panel by key, the folders read."""
		self.settle()
		return {r["key"]: r for r in self.api("GET", "/panels/projects")["rows"]}

	def switch(self, key, commit, expected=200, change=(), origin="http://127.0.0.1:8000"):
		"""Send the write as the page does."""
		rows = self.rows()
		body = dict(server_id=self.api("GET", "/meta")["server_id"], project=key, commit=commit,
		            stamp=rows.get(key, rows["home"])["stamp"])
		body.update(dict(change))
		return self.api("POST", "/git-setting", body, expected, origin)

	# ---- reading the repository ----
	def test_read_repository(self):
		"""Each answer of git has its status; only a folder with .git is asked, with a clean environment and no terminal."""
		with mock.patch.dict(os.environ, GIT_DIR="/elsewhere", GIT_WORK_TREE="/elsewhere"):
			self.assertEqual(self.p.read_repository(str(self.one)), ("ok", DATE))
		call = self.calls()[-1]
		self.assertEqual(call["args"], ["-c", "core.fsmonitor=false", "-c", "safe.bareRepository=explicit", "-c", "log.showSignature=false", "log","-1", "--format=%cI %H"])
		self.assertEqual((call["cwd"], call["alone"], call["stdin"]), (str(self.one), True, ""))
		self.assertEqual(call["env"], {"LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"})
		for answer, status in ((dict(rc=128, err="fatal: your current branch 'main' does not have any commits yet"), "no commits"),
		                       (dict(rc=128, err="fatal: not a git repository (or any parent)"), "no repository"),
		                       (dict(rc=128, err="fatal: detected dubious ownership"), "not readable"),
		                       (dict(rc=0, out=""), "not readable"),
		                       (dict(rc=1, out=DATE), "not readable")):
			self.answer(self.one, **answer)
			self.assertEqual(self.p.read_repository(str(self.one)), (status, ""), answer)

	def test_read_without_repository_or_git(self):
		"""A missing folder, a folder without .git or a file in the way is no repository; git is not asked."""
		(self.tmp / "file").write_text("x")
		(self.tmp / "plain").mkdir(exist_ok=True)
		for folder in ("missing", "plain", "file"):
			self.assertEqual(self.p.read_repository(str(self.tmp / folder)), ("no repository", ""), folder)
		with mock.patch.object(self.p.os, "stat", side_effect=PermissionError):
			self.assertEqual(self.p.read_repository(str(self.one)), ("not readable", ""))
		self.assertEqual(self.calls(), [])
		with mock.patch.dict(os.environ, PATH=str(self.tmp / "plain")):
			self.assertEqual(self.p.read_repository(str(self.one)), ("not readable", ""))
		with mock.patch.object(self.p.subprocess, "run", side_effect=OSError):
			self.assertEqual(self.p.read_repository(str(self.one)), ("not readable", ""))

	def test_slow_repository(self):
		"""A slow git is ended at the limit; a panel read does not wait for it and starts one reader only."""
		self.answer(self.one, out=DATE, sleep=30)
		from smk.session import git_commit
		real, go = git_commit.git, threading.Event()
		with mock.patch.object(self.p, "GIT_SECONDS", 1), mock.patch.object(git_commit, "git", side_effect=lambda *a, **kw: go.wait() and real(*a, **kw)) as git:
			self.assertEqual(self.p.last_commit(str(self.one), time.monotonic() + 0.2), ("reading", ""))
			self.assertTrue((thread := self.p._READING[str(self.one)]).daemon)
			self.assertEqual(self.p.last_commit(str(self.one), 0), ("reading", ""))
			self.assertIs(self.p._READING[str(self.one)], thread)
			go.set() or thread.join(100)	# the reader starts git only now: the checks above do not race with its limit
		self.assertEqual(self.p.last_commit(str(self.one), 0), ("not readable", ""))
		git.assert_called_once()	# not by its log: a slow start ends before the first line

	def test_first_read_waits(self):
		"""A folder without an entry is waited for until the deadline."""
		self.answer(self.one, out=DATE, sleep=0.3)
		self.assertEqual(self.p.last_commit(str(self.one), time.monotonic() + 15), ("ok", DATE))

	def test_cache(self):
		"""A date is kept for TTL seconds, then read again while the old one is shown."""
		folder = str(self.one)
		self.assertEqual(self.p.last_commit(folder, time.monotonic() + 15), ("ok", DATE))
		self.answer(self.one, out="later", sleep=0.5)
		self.assertEqual(self.p.last_commit(folder, time.monotonic() + 15), ("ok", DATE))
		self.assertEqual((len(self.calls()), self.p._READING), (1, {}))
		with mock.patch.object(self.p, "TTL", 0):
			self.assertEqual(self.p.last_commit(folder, time.monotonic() + 15), ("ok", DATE))
			self.p._READING[folder].join(100)
		self.assertEqual(self.p.last_commit(folder, 0), ("ok", "later"))

	def test_cache_time(self):
		"""Within TTL seconds the date is not read again, after them it is."""
		folder = str(self.one)
		with mock.patch.object(self.p, "TTL", 60):
			self.assertEqual(self.p.last_commit(folder, time.monotonic() + 15), ("ok", DATE))
			read_at = self.p._CACHE[folder][2]
			for later, reads in ((59, 1), (60, 2)):
				with mock.patch.object(self.p.time, "monotonic", return_value=read_at + later):
					self.p.last_commit(folder, 0)
				if folder in self.p._READING:
					self.p._READING[folder].join(100)
				self.assertEqual(len(self.calls()), reads, later)

	def test_failed_reader(self):
		"""An error in the reader leaves "not readable" and no reader behind."""
		with mock.patch.object(self.p, "read_repository", side_effect=RuntimeError("x")), mock.patch.object(threading, "excepthook", lambda _a: None):
			self.assertEqual(self.p.last_commit(str(self.one), time.monotonic() + 15), ("not readable", ""))
		self.assertEqual(self.p._READING, {})

	# ---- the rows ----
	def test_rows(self):
		"""Home first, then every project of the file with name, folder, date, setting and the stamp of the file that decides it."""
		self.settle()
		rows = self.api("GET", "/panels/projects")["rows"]
		self.assertEqual([r["key"] for r in rows], ["home", "one", "two", "listed"])
		stamp = hashlib.sha256(self.text.encode()).hexdigest()
		self.assertEqual(rows[1], dict(key="one", name="First", path=str(self.one), status="ok", date=DATE, git="read-only", stamp=stamp,
		                               archived=False, size=rows[1]["size"]))
		self.assertEqual((rows[0]["name"], rows[0]["path"], rows[0]["status"], rows[0]["git"]), ("Home Name", F.PROJ, "no repository", "read-only"))
		self.assertEqual((rows[2]["name"], rows[2]["git"]), ("two", "read-only"))
		self.assertEqual((rows[3]["path"], rows[3]["status"], rows[3]["date"]), ("", "no repository", ""))
		self.assertIn("projects", self.api("GET", "/panels?ids=projects")["panels"])

	def test_values_and_places(self):
		"""Relative and ~ folders resolve from the home; "deny" and "commit" are shown, a wrong value as read-only; no name: the folder's."""
		config = {"git": "deny", "projects": {"rel": {"folder": "../rel", "git": "commit"}, "user": {"folder": "~/u", "git": "yes"}, "odd": "text"}}
		self.save(json.dumps(config))
		with mock.patch.object(sys, "stderr"):
			rows = self.rows()
		self.assertEqual(list(rows), ["home", "rel", "user"])
		self.assertEqual((rows["home"]["name"], rows["home"]["git"]), ("fixproj", "deny"))
		self.assertEqual((rows["rel"]["path"], rows["rel"]["git"]), (os.path.join(os.path.dirname(F.PROJ), "rel"), "commit"))
		self.assertEqual((rows["user"]["path"], rows["user"]["git"]), (os.path.join(os.environ["HOME"], "u"), "read-only"))

	def test_file_that_decides(self):
		"""The older .claude file counts where the kit folder's file has no such field; each row is stamped with its own file."""
		older = Path(F.PROJ) / ".claude" / "session-master.json"
		older.parent.mkdir(exist_ok=True)
		text = '{"git": "commit", "projects": {}}'
		older.write_text(text, encoding="utf-8")
		self.addCleanup(older.unlink)
		rows = self.rows()
		self.assertEqual(rows["home"]["git"], "commit")
		self.assertEqual(rows["home"]["stamp"], hashlib.sha256(text.encode()).hexdigest())
		self.assertEqual(rows["one"]["stamp"], hashlib.sha256(self.text.encode()).hexdigest())
		kept = self.config.read_bytes()
		self.switch("home", False)
		self.assertEqual(older.read_text(encoding="utf-8"), text.replace("commit", "read-only"))
		self.assertEqual(self.config.read_bytes(), kept)

	# ---- the write ----
	def test_switch_changes_one_value(self):
		"""On and off change that value only, for the home and for projects with and without the field; comments and line ends stay."""
		for newline, bom in (("\n", ""), ("\r\n", "\ufeff")):
			text = bom + self.text.replace("\n", newline)
			self.save(text)
			self.switch("one", True)
			on = text.replace('"git": "read-only"', '"git": "commit"')
			self.assertEqual(self.config.read_bytes(), on.encode())
			self.assertEqual(self.rows()["one"]["git"], "commit")
			self.switch("one", False)
			self.assertEqual(self.config.read_bytes(), text.encode())
			self.switch("two", True)
			changed = self.config.read_bytes().decode()
			added = changed.replace('"git": "commit",' + newline + "\t\t\t", "", 1).replace('"git": "commit", ', "", 1)
			self.assertEqual(added, text)
			self.assertEqual(self.rows()["two"]["git"], "commit")
			self.save(text)
			self.switch("home", True)
			changed = self.config.read_bytes().decode()
			self.assertEqual(changed.replace('"git": "commit",' + newline + "\t", "", 1), text)
			self.assertEqual(self.rows()["home"]["git"], "commit")
			self.switch("home", False)
			self.assertEqual(self.config.read_bytes().decode(), changed.replace('"git": "commit"', '"git": "read-only"'))

	def test_repository_switch(self):
		"""The second extra repository has its own switch and the same protection as the project."""
		text = self.text.replace('"name": "First"', '"name": "First", repos: [{path: "~/first"}, /* other */ {path: "~/second", git: "read-only"}]')
		self.save(text)
		rows = self.rows()
		self.assertEqual(list(rows)[1:4], ["one", "one/0", "one/1"])
		with mock.patch.dict(os.environ, SMK_AGENT_JOB="job"):
			self.switch("one/1", True, 403)
		self.switch("one/1", True)
		self.assertEqual(self.config.read_bytes(), text.replace('git: "read-only"', 'git: "commit"').encode())
		self.switch("one/0", True)
		self.assertEqual([r["git"] for r in self.rows().values()][1:4], ["read-only", "commit", "commit"])

	def test_archive(self):
		"""The same GitHub answer marks the row and refuses a switch and a commit."""
		from smk.session import git_commit
		gh = self.tmp / "bin" / "gh"
		gh.write_text('#!%s\nimport sys\nassert sys.argv[1:] == ["repo","view","demo/maps","--json","isArchived"]\nprint(\'{"isArchived":true}\')\n' % sys.executable)
		gh.chmod(0o755)
		self.addCleanup(gh.unlink)
		(self.one / ".git/config").write_text('[remote "origin"]\nurl = git@github.com:demo/maps.git\n')
		self.assertEqual(self.p.registry.github_repository(self.one), "demo/maps")
		(self.one / ".git/config").write_text('[remote "origin"]\nurl = https://alice@github.com/demo/maps.git\n')
		self.assertIn("archived", self.switch("one", True, 422)["message"])
		with self.assertRaisesRegex(git_commit.KitError, "demo/maps is archived"):
			git_commit._check_archive(str(self.one))
		row = self.rows()["one"]
		self.assertEqual((row["archived"], row["status"], row["date"]), (True, "ok", DATE))

	def test_without_gh(self):
		"""An unavailable CLI leaves the project switch usable."""
		from smk.session import git_commit
		(self.one / ".git/config").write_text('[remote "origin"]\nurl = https://github.com/demo/atlas.git\n')
		with mock.patch.dict(os.environ, PATH=str(self.tmp / "bin")):
			git_commit._check_archive(str(self.one))
			self.assertFalse(self.rows()["one"]["archived"])
			self.switch("one", True)

	def test_repository_size(self):
		"""The scan includes .git, counts a hard link once and leaves link targets alone."""
		root = self.tmp / "size"
		store = root / ".git"
		store.mkdir(parents=True)
		blob = store / "blob"
		blob.write_bytes(b"x" * 8192)
		os.link(blob, root / "copy")
		link = root / "outside"
		link.symlink_to(self.one)
		alias = self.tmp / "checkout"
		alias.symlink_to(root)
		root = alias
		self.assertIsNone(self.p._size(str(root), "a"))
		if worker := self.p._SCANNING.get(str(root)):
			worker.join()
		self.assertEqual(self.p._size(str(root), "a"), sum(p.lstat().st_blocks * 512 for p in (root.resolve(), store, blob, link)))

	def test_message_and_mode(self):
		"""The reply names project and value, the file keeps its permission bits and the next snapshot is fresh."""
		self.config.chmod(0o640)
		self.addCleanup(self.config.chmod, 0o644)
		with mock.patch.object(self.core, "_invalidate") as fresh:
			reply = self.switch("one", True)
			self.assertEqual(reply["message"], "Saved: one commit")
		fresh.assert_called_once()
		self.assertEqual(reply["rows"], self.api("GET", "/panels/projects")["rows"])	# the page needs no second read
		self.assertEqual(self.config.stat().st_mode & 0o777, 0o640)

	def test_protection(self):
		"""No Origin, another Origin, another server id, an agent's server or a wrong body change nothing."""
		before = self.config.read_bytes()
		self.switch("one", True, 403, origin="")
		self.switch("one", True, 403, origin="http://localhost:8000")
		self.switch("one", True, 409, change={"server_id": "other"})
		for name in AGENT:
			with mock.patch.dict(os.environ, {name: "x"}):
				self.assertIn("agent", self.switch("one", True, 403)["message"])
		for change in (dict(commit="yes"), dict(commit=1), dict(project=1), dict(extra=1)):
			self.switch("one", True, 400, change)
		self.assertEqual(self.config.read_bytes(), before)

	def test_refusals(self):
		"""An unknown project, one without folder, a stale stamp and "deny" change nothing."""
		before = self.config.read_bytes()
		for key in ("none", "listed"):
			self.switch(key, True, 404)
		self.assertIn("changed", self.switch("one", True, 409, change={"stamp": "0" * 64})["message"])
		self.assertEqual(self.config.read_bytes(), before)
		denied = self.text.replace('"git": "read-only"', '"git": "deny"')
		self.save(denied)
		for commit in (True, False):
			self.assertIn("deny", self.switch("one", commit, 422)["message"])
		self.assertEqual(self.config.read_bytes(), denied.encode())

	def test_not_changeable_alone(self):
		"""A file where the edit would not give exactly the wanted settings is left alone."""
		with mock.patch.object(self.p, "with_git", lambda text, _key, _value: text):
			self.assertIn("by hand", self.switch("one", True, 422)["message"])
		self.assertEqual(self.config.read_bytes(), self.text.encode())

	def test_last_of_doubled_field(self):
		"""Of a doubled field the last one counts and is the one changed."""
		entry = '{"projects": {"one": {"folder": %s, "git": "read-only", "git": "read-only"}}}' % json.dumps(str(self.one))
		self.save(entry)
		self.switch("one", True)
		head, _, tail = entry.rpartition("read-only")
		self.assertEqual(self.config.read_bytes(), (head + "commit" + tail).encode())
		self.assertEqual(self.rows()["one"]["git"], "commit")

	def test_last_of_doubled_project(self):
		"""Of a doubled project entry the last one counts and is the one changed."""
		entry = '"one": {"folder": %s, "git": "read-only"}' % json.dumps(str(self.one))
		text = '{"projects": {%s, %s}}' % (entry, entry)
		self.save(text)
		self.switch("one", True)
		head, _, tail = text.rpartition("read-only")
		self.assertEqual(self.config.read_bytes(), (head + "commit" + tail).encode())

	def test_link_and_no_file(self):
		"""A settings file that is a link is not replaced."""
		target = self.tmp / "linked.json"
		target.write_bytes(self.text.encode())
		self.config.unlink()
		self.config.symlink_to(target)
		self.addCleanup(self.save, self.text)
		self.addCleanup(self.config.unlink)
		self.switch("one", True, 422)
		self.assertTrue(self.config.is_symlink())
		self.assertEqual(target.read_bytes(), self.text.encode())

	def test_broken_file(self):
		"""A broken older .claude file counts as absent; a broken kit file is named by the panel and by the write, and stays."""
		older = Path(F.PROJ) / ".claude" / "session-master.json"
		older.parent.mkdir(exist_ok=True)
		self.addCleanup(older.unlink)
		for broken in ("{ broken", "[1]"):
			older.write_text(broken, encoding="utf-8")
			self.assertEqual(list(self.rows()), ["home", "one", "two", "listed"])
		self.switch("one", True)
		self.assertEqual(older.read_text(encoding="utf-8"), "[1]")
		body = dict(server_id=self.api("GET", "/meta")["server_id"], project="one", commit=False, stamp=self.rows()["one"]["stamp"])
		for broken in (b"{ broken", b"[1]", b"\xff"):
			self.config.write_bytes(broken)
			for reply in (self.api("GET", "/panels/projects", expected=422), self.api("POST", "/git-setting", body, 422)):
				self.assertIn(str(self.config.name), reply["message"])
				self.assertIn("not readable", reply["message"])
			self.assertEqual(self.config.read_bytes(), broken)

	def test_broken_file_keeps_the_page(self):
		"""A broken kit file is an error entry of this panel only; the other panels of the same read answer."""
		self.config.write_bytes(b"{ broken")
		panels = self.api("GET", "/panels?ids=projects,sqlite,ledger")["panels"]
		self.assertIn("not readable", panels["projects"]["error"])
		self.assertEqual(["data" in panels[p] for p in ("sqlite", "ledger")], [True, True])
		self.api("GET", "/panels?ids=sqlite,nothing", expected=404)

	def test_older_file_cannot_be_opened(self):
		"""An older .claude file that cannot be opened counts as absent."""
		older = Path(F.PROJ) / ".claude" / "session-master.json"
		older.parent.mkdir(exist_ok=True)
		older.write_text("{}", encoding="utf-8")
		self.addCleanup(older.unlink)

		def refuse(path, *args):
			"""Refuse to open the older file and open others."""
			if Path(path) == older:
				raise PermissionError(13, "Permission denied")
			return open(path, *args)

		with mock.patch.object(self.p, "open", refuse, create=True):
			self.assertEqual(list(self.rows()), ["home", "one", "two", "listed"])

	def test_projects_that_are_no_object(self):
		"""A `projects` value the kit ignores leaves the home row."""
		self.save('{"projects": ["a"]}')
		self.assertEqual(list(self.rows()), ["home"])

	def test_read_only_file(self):
		"""A read-only settings file is not replaced."""
		self.config.chmod(0o444)
		self.addCleanup(self.config.chmod, 0o644)
		self.assertIn("read-only.", self.switch("one", True, 422)["message"])
		self.assertEqual(self.config.read_bytes(), self.text.encode())
		self.assertEqual(self.config.stat().st_mode & 0o777, 0o444)

	def test_no_settings_file(self):
		"""Without any settings file there is nothing to change."""
		self.config.unlink()
		self.addCleanup(self.save, self.text)
		rows = self.api("GET", "/panels/projects")["rows"]
		self.assertEqual([(r["key"], r["stamp"]) for r in rows], [("home", "")])
		self.assertIn("no settings file", self.switch("home", True, 422)["message"])
		self.assertFalse(self.config.exists())

	def test_field_in_no_file(self):
		"""With both settings files and the field in neither, the value goes into the kit folder's file, which decides."""
		older = Path(F.PROJ) / ".claude" / "session-master.json"
		older.parent.mkdir(exist_ok=True)
		older.write_text('{"project_name": "Old"}', encoding="utf-8")
		self.addCleanup(older.unlink)
		self.switch("home", True)
		self.assertEqual(older.read_text(encoding="utf-8"), '{"project_name": "Old"}')
		self.assertEqual(self.rows()["home"]["git"], "commit")
		self.assertIn(b'"git": "commit"', self.config.read_bytes())

	def test_git_gets_no_input(self):
		"""git does not read what the server's own input holds."""
		source = self.tmp / "input"
		source.write_text("for the server")
		saved = os.dup(0)
		try:
			with open(source) as stream:
				os.dup2(stream.fileno(), 0)
				self.assertEqual(self.p.read_repository(str(self.one)), ("ok", DATE))
		finally:
			os.dup2(saved, 0)
			os.close(saved)
		self.assertEqual(self.calls()[-1]["stdin"], "")

	def test_live(self):
		"""The panel needs no statistics: it is read from the quick snapshot and the page refreshes it with the live panels."""
		from smk.dashboard import api_views
		self.assertIn("projects", api_views.LIVE_PANELS)
		with mock.patch.object(self.core, "_snapshot", side_effect=AssertionError("statistics")):
			self.api("GET", "/panels?ids=projects")

	def test_changed_while_saving(self):
		"""A change of the file between the read and the replace wins."""
		other = self.text + "// someone else\n"
		original = self.p.with_git

		def meanwhile(*args):
			"""Save the other change first, then make the original call."""
			self.save(other)
			return original(*args)

		with mock.patch.object(self.p, "with_git", meanwhile):
			self.switch("one", True, 409)
		self.assertEqual(self.config.read_bytes(), other.encode())

	def test_lock_and_errors(self):
		"""The write takes the kit's lock: held by another, it answers busy; a failed write says so. The file stays."""
		from smk.base import platform_compat as PC
		state_files = PC.state_files()
		state = self.client.api.D.M.STATE
		holding, release = threading.Event(), threading.Event()

		def hold():
			"""Hold the lock until released."""
			with state_files.locked(os.path.join(state, "git-setting")):
				holding.set()
				release.wait(150)

		thread = threading.Thread(target=hold)
		thread.start()
		holding.wait(100)
		before = self.config.read_bytes()
		try:
			with mock.patch.object(self.p, "LOCK_WAIT", 0.2):
				self.switch("one", True, 503)
		finally:
			release.set()
			thread.join(100)
		with mock.patch.object(state_files, "write_file", side_effect=PermissionError(13, "Permission denied")):
			self.assertIn("Permission denied", self.switch("one", True, 500)["message"])
		self.assertEqual(self.config.read_bytes(), before)


class Page(unittest.TestCase):
	"""The card and the script of the page (the browser check is in tests/integration)."""

	def test_page(self):
		"""The checkbox is bound to the setting, asks before switching on and sends the stamp."""
		assets = Path(tkit.kit_dir()) / "assets" / "v2"
		page, app = (assets / "index.html").read_text(encoding="utf-8"), (assets / "app.js").read_text(encoding="utf-8")
		for text in ("""<div data-panel="projects" :class="panelClass('projects')" x-show="!isHidden('projects')">""", "SMK commits and pushes here",
		             """:checked="!r.archived && r.git === 'commit'" :disabled="busy || !!machineKey || r.archived || r.git === 'deny' || !r.path" @change="setCommit(r, $el)\"""",
		             "d('projects')?.rows || []", "openModal('panel', { pid: 'projects' })"):
			self.assertIn(text, page)
		for text in ("box.checked = row.git === 'commit';", "this.askConfirm('Commit and push', 'SMK will commit and push in ' + row.name + ' (' + row.path + ').'",
		             "server_id: this.meta.server_id, project: row.key, commit: on, stamp",
		             "this.showProjects(data.rows);", "'speed', 'ledger', 'projects'];",
		             "{ id: 'projects', title: 'Projects' }"):
			self.assertIn(text, app)


if __name__ == "__main__":
	unittest.main()
