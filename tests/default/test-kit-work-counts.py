#!/usr/bin/env python3
"""How often the hot commands and hooks repeat their expensive steps (path resolution, status-file reads, also across commands, parses, host lookups, imports), with
the results they must keep.
Usage: python3 -I test-kit-work-counts.py [KIT_ROOT]"""
import atexit, io, json, os, shutil, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitwork-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
os.makedirs(STATE)
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
for k in [k for k in os.environ if k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))]:
	del os.environ[k]
os.environ.update(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
                  MASTER_LEDGER_FILE=os.path.join(PROJ, "ledger.jsonl"), MASTER_NO_INBOX_HINT="1")
M = tkit.load_path("kit_master_work", os.path.join(PROJ, "session-master-kit", "master.py"), register=True)
from smk.agents import overview, registry, status_files, unregistered, workdirs  # noqa: E402
from smk.base import facts_cache as FC, platform_compat as PC  # noqa: E402
from smk.session import home  # noqa: E402
M._submod("ledger")	# registers the ledger host
from smk.ledger import host, item_facts, timing  # noqa: E402
from smk.session import processes, running  # noqa: E402


KIT_CACHE_FOLDER = FC._FOLDER	# as the kit set it up


def counted(owner, name):
	"""Patch OWNER.NAME with a mock that still calls the original; its call_count tells the work done."""
	return patch.object(owner, name, side_effect=getattr(owner, name))


class FolderForms(unittest.TestCase):
	"""A loop over process rows resolves its folders once."""

	def setUp(self):
		"""A real folder, a link to it and rows that name one, work in one, or have nothing to do with them."""
		self.real = os.path.join(TMP, "real")
		self.link = os.path.join(TMP, "link")
		os.makedirs(self.real, exist_ok=True)
		if not os.path.lexists(self.link):
			try:
				os.symlink(self.real, self.link)
			except OSError:
				self.skipTest("no symlinks here")
		self.cwds = {1: [TMP], 2: [os.path.join(self.real, "sub")], 3: [TMP], 4: []}
		self.rows = [{"pid": 1, "cmd": "tool %s/x.py" % self.real}, {"pid": 2, "cmd": "tool"}, {"pid": 3, "cmd": "tool"}, {"pid": 4, "cmd": "tool"}]

	def test_same_answers(self):
		"""Plain folders and prepared ones give the same answer; a link stands for its target and for its own name."""
		with patch.object(PC, "process_cwds", side_effect=lambda pids: self.cwds[pids[0]]):
			for folders in ([self.link], [self.real], [None, "", self.link]):
				forms = PC.folder_forms(folders)
				for row, expected in zip(self.rows, (True, True, False, None)):
					self.assertIs(PC.row_in_folders(row, folders), expected)
					self.assertIs(PC.row_in_folders(row, forms), expected)
			self.assertIs(PC.row_in_folders({"pid": 3, "cmd": "tool %s/x.py" % self.link}, PC.folder_forms([self.link])), True)
			self.assertIs(PC.row_in_folders(self.rows[1], ()), False)
		self.assertEqual(PC.folder_forms([None, ""]), ())

	def test_prepared_folders_are_not_resolved_again(self):
		"""row_in_folders uses folder_forms() as they are and still resolves plain folders."""
		forms = PC.folder_forms([self.link])
		with patch.object(PC, "process_cwds", return_value=[]), counted(PC.os.path, "realpath") as real:
			PC.row_in_folders(self.rows[1], forms)
			self.assertEqual(real.call_count, 0)
			PC.row_in_folders(self.rows[1], [self.link])
			self.assertEqual(real.call_count, 1)

	def test_loops_prepare_once(self):
		"""agent_live_signs and active_child: one folder list per loop, none when no row matches."""
		def rows(n, cmd):
			"""N matching rows of another project."""
			return [{"pid": 100 + i, "cmd": cmd, "start": "s", "age": 1, "ppid": 1} for i in range(n)]
		entry = {"agent": "job-a", "work_dir": self.real}
		loops = [(lambda r: overview.agent_live_signs(entry, 60), "py tools/job-a/run.py"),
		         (lambda r: overview.active_child(entry, r, []), "py tools/job-a/run.py")]
		for n, (loop, cmd) in enumerate(loops):
			for count in (0, 5):
				found = rows(count, cmd) + rows(1, "other")
				with patch.object(processes, "proc_rows", return_value=found), patch.object(processes, "command_rows", return_value=found), \
				     patch.object(PC, "process_cwds", return_value=[os.sep]), \
				     counted(workdirs, "own_folders") as own, counted(PC, "folder_forms") as forms:
					loop(found)
				# active_child looks at every row's folder in a second loop, with its own prepared list
				self.assertEqual((own.call_count, forms.call_count), (bool(count), bool(count) + (n == 1)), (n, count))


	def test_active_child_looks_in_the_work_folder(self):
		"""A row that works in the work folder outside the project counts: named after the job beside another root, or alone."""
		entry = {"agent": "job-a", "work_dir": self.real}
		named = [{"pid": pid, "cmd": "py tools/job-a/run.py", "start": "s", "age": age, "ppid": 1} for pid, age in ((2, 9), (5, 1))]
		cwds = {2: [os.path.join(self.real, "sub")], 5: [PROJ]}
		with patch.object(PC, "process_cwds", side_effect=lambda pids: cwds[pids[0]]):
			self.assertEqual(overview.active_child(entry, named, []), (named[0], 9))
			alone = [dict(named[0], cmd="tool")]
			self.assertEqual(overview.active_child(entry, alone, []), (alone[0], 9))


class ForwardReports(unittest.TestCase):
	"""forward_done_reports looks at the registry fields before it opens files or checks processes."""

	def test_closed_agents_cost_no_file_read(self):
		"""An agent closed by agent-done is skipped unread; one closed through its status file is still forwarded."""
		status = os.path.join(PROJ, "docs", "agent-status")
		os.makedirs(status, exist_ok=True)
		entries = []
		for name, extra in (("closed", {"done": True, "done_by": "boss"}), ("closed-old", {"done": True}), ("by-status", {"done": True, "done_by": "status file"}), ("open", {})):
			path = os.path.join(status, name + ".md")
			with open(path, "w") as f:
				f.write("x\nSTATUS: DONE\n")
			entries.append(dict({"kind": "agent", "agent": name, "status": path, "owner": "other"}, **extra))
		read = []
		final = status_files.status_final
		with patch.object(running, "read_procs", return_value=entries), counted(registry, "foreground_launcher_alive") as alive, \
		     patch.object(status_files, "status_final", side_effect=lambda e, *a, **k: read.append(os.path.basename(e["status"])) or final(e, *a, **k)), \
		     redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
			unregistered.forward_done_reports()
		self.assertEqual([c.args[0]["agent"] for c in alive.call_args_list][:2], ["by-status", "open"])
		self.assertEqual(sorted(set(read)), ["by-status.md", "open.md"])


LOAD_PROVIDERS = ("import importlib.util as u\n"	# the providers package of the kit, as the kit loads it
                  "spec = u.spec_from_file_location('p', sys.argv[1] + '/providers/__init__.py'); P = u.module_from_spec(spec); sys.modules['p'] = P; spec.loader.exec_module(P)\n")


class NetworkImports(unittest.TestCase):
	"""Commands without a request load no network module."""

	def test_local_commands(self):
		"""version and t-list run without http.client, urllib.request and ssl; the request code still imports what it uses."""
		for command in ("version", "t-list"):
			run = subprocess.run([sys.executable, "-X", "importtime", os.path.join(PROJ, "session-master-kit", "master.py"), command],
			                     capture_output=True, text=True, cwd=PROJ, timeout=300)
			self.assertEqual(run.returncode, 0, run.stderr[-2000:])
			loaded = {line.rsplit("|", 1)[1].strip() for line in run.stderr.splitlines() if line.startswith("import time:")}
			self.assertIn("json", loaded)
			self.assertEqual(loaded & {"http.client", "urllib.request", "ssl"}, set(), command)

	def fresh(self, code):
		"""Run CODE in a new process that has loaded no network module; return its output."""
		head = "import sys; sys.path.insert(0, sys.argv[1])\n"
		run = subprocess.run([sys.executable, "-c", head + code, os.path.join(PROJ, "session-master-kit"), TMP], capture_output=True, text=True, timeout=300)
		self.assertEqual(run.returncode, 0, run.stderr[-2000:])
		return run.stdout.strip()

	def test_request_without_earlier_import(self):
		"""The server client sends a request in such a process: the refused connection comes back, no NameError."""
		self.assertEqual(self.fresh(
			"import socket; s0 = socket.socket(); s0.bind(('127.0.0.1', 0)); port = s0.getsockname()[1]; s0.close()\n"
			"from smk.session import server_client as s\n"
			"s.read_record = lambda state: {'port': port}; s.read_key = lambda state: 'k'\n"
			"assert 'urllib.request' not in sys.modules\n"
			"r = s._call_once(sys.argv[2], 'GET', '/x', None, 2); print('urllib.request' in sys.modules, r)"), "True (None, False)")

	def test_kimi_quota_request_without_earlier_import(self):
		"""The Kimi quota request imports what it uses: a server that refuses the connection gives no reading, no error."""
		self.assertEqual(self.fresh(
			"import json, os, socket, time; s0 = socket.socket(); s0.bind(('127.0.0.1', 0)); port = s0.getsockname()[1]; s0.close()\n"
			+ LOAD_PROVIDERS +
			"path = os.path.join(sys.argv[2], 'kimi-cred.json')\n"
			"json.dump({'access_token': 'x', 'expires_at': time.time() + 3600}, open(path, 'w'))\n"
			"p = P.get_provider('kimi')\n"
			"p._quota_endpoint = lambda *a: ('http://127.0.0.1:%d/u' % port, path)\n"
			"assert 'urllib.request' not in sys.modules\n"
			"r = p._request_quota(None, time.time()); print('urllib.request' in sys.modules, r)"), "True (None, [])")


	def test_opencode_self_compact_without_earlier_import(self):
		"""The call to the OpenCode service imports what it uses: a refused connection asks for nothing."""
		self.assertEqual(self.fresh(
			"import json, os, socket; s0 = socket.socket(); s0.bind(('127.0.0.1', 0)); port = s0.getsockname()[1]; s0.close()\n"
			+ LOAD_PROVIDERS +
			"path = os.path.join(sys.argv[2], 'service.json')\n"
			"json.dump({'url': 'http://127.0.0.1:%d' % port}, open(path, 'w'))\n"
			"p = P.get_provider('opencode'); p._service_file = lambda: path\n"
			"assert 'urllib.request' not in sys.modules\n"
			"print(p.self_compact('s', 'go', 0, None, None, None), 'urllib.request' in sys.modules)"), "False True")


class StateFileWrites(unittest.TestCase):
	"""A state file is parsed once per content and, before Python 3.13, a list is written one row per line."""

	def setUp(self):
		"""A fresh state_files module path."""
		self.sf = PC.state_files()
		self.path = os.path.join(TMP, self.id().rsplit(".", 1)[1] + ".json")

	def put(self, text):
		"""Replace the file as another writer does."""
		with open(self.path + ".new", "w") as f:
			f.write(text)
		os.replace(self.path + ".new", self.path)

	def test_read_then_write_parses_once(self):
		"""write_json after read_json of the same content does not parse again; after a change it does and keeps a damaged copy."""
		self.put("[1]")
		self.assertEqual(self.sf.read_json(self.path, kind=list), [1])
		with counted(self.sf.json, "loads") as loads:
			self.sf.write_json(self.path, [2], indent=1)
			self.assertEqual(loads.call_count, 0)
		self.assertEqual(self.sf.read_json(self.path), [2])
		self.put("[2, damaged")
		with redirect_stderr(io.StringIO()):
			self.sf.write_json(self.path, [3], indent=1)
		self.assertEqual([p for p in os.listdir(TMP) if p.startswith(os.path.basename(self.path) + ".corrupt-")].__len__(), 1)

	def test_another_type_is_checked_again(self):
		"""A file parsed as a list is still damaged for a writer of an object."""
		self.put("[1]")
		self.sf.read_json(self.path, kind=list)
		with redirect_stderr(io.StringIO()) as err:
			self.sf.write_json(self.path, {"a": 1})
		self.assertIn("corrupt", err.getvalue())

	def test_wrong_type_read_is_not_remembered(self):
		"""An object read where a list was wanted is backed up before a list replaces it."""
		self.put('{"a": 1}')
		self.assertIsNone(self.sf.read_json(self.path, kind=list))
		with redirect_stderr(io.StringIO()) as err:
			self.sf.write_json(self.path, [2])
		self.assertIn("corrupt", err.getvalue())

	def test_stamp_where_ctime_is_the_creation_time(self):
		"""Windows: with a ctime that never changes, another size, modification time or inode alone is noticed."""
		self.put("[1]")
		real = os.stat
		base = {"st_ino": 5, "st_size": 3, "st_mtime_ns": 7, "st_ctime_ns": 1}
		now = dict(base)
		def stat(path, *a, **k):
			"""The stat of the state file as faked, all others as they are."""
			return type("St", (), dict(now))() if path == self.path else real(path, *a, **k)
		with patch.object(self.sf.os, "stat", side_effect=stat):
			for field in (None, "st_size", "st_mtime_ns", "st_ino"):
				now.clear()
				now.update(base)
				self.sf.read_json(self.path, kind=list)
				if field:
					now[field] += 1
				with patch.object(self.sf, "load_json", side_effect=self.sf.load_json) as load:
					self.sf.protect(self.path, list)
				self.assertEqual(load.call_count, bool(field), field)

	def test_new_change_time_is_checked_again(self):
		"""Another ctime alone (permissions, owner) reads the file again."""
		self.put("[1]")
		real = os.stat
		base = {"st_ino": 5, "st_size": 3, "st_mtime_ns": 7, "st_ctime_ns": 1}

		def stat(path, *a, **k):
			"""Return the fixed stat for the watched path and the real one for others."""
			return type("St", (), dict(base))() if path == self.path else real(path, *a, **k)

		with patch.object(self.sf.os, "stat", side_effect=stat):
			self.sf.read_json(self.path, kind=list)
			base["st_ctime_ns"] += 1
			with patch.object(self.sf, "load_json", side_effect=self.sf.load_json) as load:
				self.sf.protect(self.path, list)
		self.assertEqual(load.call_count, 1)

	def test_permission_change_is_checked_again(self):
		"""A file that became unreadable since it was read is not overwritten."""
		if os.name == "nt" or os.geteuid() == 0:
			self.skipTest("needs file permissions")
		self.put("[1]")
		self.sf.read_json(self.path, kind=list)
		os.chmod(self.path, 0)
		try:
			with self.assertRaises(OSError):
				self.sf.write_json(self.path, [2])
		finally:
			os.chmod(self.path, 0o600)
		self.assertEqual(self.sf.read_json(self.path), [1])

	def test_file_replaced_during_the_read(self):
		"""The content that arrives while the file is read is parsed before it is replaced."""
		self.put("[1]")
		read = self.sf._read_bytes
		def swap(path):
			"""Return the old bytes, then let another writer put damaged content."""
			data = read(path)
			self.put("damaged content")
			return data
		with patch.object(self.sf, "_read_bytes", side_effect=swap):
			self.sf.read_json(self.path, kind=list)
		with redirect_stderr(io.StringIO()) as err:
			self.sf.write_json(self.path, [2])
		self.assertIn("corrupt", err.getvalue())

	def test_row_form(self):
		"""An indented list: the same data, one row per line before 3.13; objects, empty lists and unindented lists as json.dumps writes them."""
		rows = [{"b": "\u00e9", "a": [1, 2]}, {"c": None}]
		for version, per_row in (((3, 12, 9), True), ((3, 13, 0), False)):
			with patch.object(self.sf.sys, "version_info", version):
				self.sf.write_json(self.path, rows, indent=1, ensure_ascii=False)
				with open(self.path, encoding="utf-8") as f:
					text = f.read()
				self.assertEqual(json.loads(text), rows)
				expected = '[\n{"b": "\u00e9", "a": [1, 2]},\n{"c": null}\n]' if per_row else json.dumps(rows, indent=1, ensure_ascii=False)
				self.assertEqual(text, expected)
				for data, options in (([], {"indent": 1}), ({"a": [1]}, {"indent": 1}), (rows, {})):
					self.assertEqual(self.sf._dumps(data, options), json.dumps(data, **options))


class TaskFacts(unittest.TestCase):
	"""task_facts asks the host once and builds the fields of a task once."""

	def test_one_lookup_for_all_events(self):
		"""Same facts for many events of two tasks, with and without projects."""
		events = [{"kind": "t", "id": n, "event": "add", "category": "c%d" % n, "project_id": "p%d" % n} for n in (1, 2)] * 5
		events.append({"kind": "q", "id": 9, "event": "add", "blocks": [1]})
		real = host.up
		for projects in (True, False):
			with patch.object(host, "up", side_effect=lambda name: projects if name == "PROJECTS" else real(name)) as up:
				facts = item_facts.task_facts(events)
			self.assertEqual([c.args[0] for c in up.call_args_list].count("PROJECTS"), 1)
			self.assertEqual({n: (f["category"], f.get("project_id"), f["q"]) for n, f in facts.items()},
			                 {1: ("c1", "p1" if projects else None, [9]), 2: ("c2", "p2" if projects else None, [])})
			self.assertIsNot(facts[1]["rework"], facts[2]["rework"])


class TaskReplay(unittest.TestCase):
	"""One command replays the ledger once per state; the question threads ask the host once."""

	def test_one_lookup_for_all_question_events(self):
		"""question_threads asks for PROJECTS once, with and without registered projects, and marks the same threads."""
		replay = M._submod("ledger").t_load.__globals__["replay"]	# the module that the commands use
		host = replay.host
		events = [{"kind": "q", "id": 1, "event": "add", "title": "a", "text": "x", "project_id": "p"},
		          {"kind": "q", "id": 1, "event": "reply", "text": "y", "project_id": "p"}]
		real = host.up
		for projects in (None, {"home": {}}):
			with patch.object(host, "up", side_effect=lambda name: projects if name == "PROJECTS" else real(name)) as up:
				threads = replay.question_threads(events)
			self.assertEqual([c.args[0] for c in up.call_args_list].count("PROJECTS"), 1)
			self.assertEqual(threads[1].get("project_id"), "p" if projects else None)

	def test_status_all_replays_the_tasks_once(self):
		"""Its two reads of the tasks share one replay, and the next command replays again."""
		replay = M._submod("ledger").t_load.__globals__["replay"]
		for _ in range(2):
			with counted(replay, "ledger_replay") as made, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
				overview.status_all()
			self.assertEqual([c.args[0] for c in made.call_args_list].count("t"), 1)


class FactsCache(unittest.TestCase):
	"""Within on(), facts of status files are kept for the next command while the file, the kit's parsers and the time zone are unchanged."""

	def setUp(self):
		"""An own cache folder, the cache switched on and one old status file."""
		self.folder = tempfile.mkdtemp(dir=TMP)
		self.addCleanup(FC.use, FC._FOLDER)
		self.addCleanup(FC._KINDS.clear)
		FC.use(self.folder)
		FC._KINDS.clear()
		self.addCleanup(FC._ON.reset, FC._ON.set(True))
		self.path = self.status("a.md")
		self.calls = []

	def status(self, name, text="- 2026-01-02 03:04 step\nSTATUS: DONE\n", old=True):
		"""A status file, by default last written long ago."""
		path = os.path.join(self.folder, name)
		with open(path, "w") as f:
			f.write(text)
		if old:
			os.utime(path, (1700000000, 1700000000))
		return path

	def fact(self, value="v", key="k", of=str, path=None, kind="x"):
		"""One FC.fact() whose parser records that it ran and returns VALUE."""
		return FC.fact(kind, key, os.stat(path or self.path), lambda: self.calls.append(1) or value, of)

	def again(self, **kwargs):
		"""Save, forget the memory as a new process does, ask again: (value, the parser ran)."""
		FC.save()
		FC._KINDS.clear()
		del self.calls[:]
		return self.fact(**kwargs), bool(self.calls)

	def fill(self, n=FC.SAVE_AFTER):
		"""N new entries, the first one under the key k."""
		for i in range(n):
			self.fact(key="k" if not i else "k%d" % i)

	def fresh(self):
		"""Forget the memory and remove the cache file."""
		FC._KINDS.clear()
		if os.path.exists(self.file()):
			os.unlink(self.file())

	def file(self):
		"""The cache file of the kind x."""
		return os.path.join(self.folder, "x-cache.json")

	def saved(self):
		"""The entries of the cache file."""
		with open(self.file()) as f:
			return json.load(f)["entries"]

	def test_kept_from_enough_new_entries(self):
		"""Below the threshold nothing is written; from it the next process parses nothing; what was written is not written again."""
		self.fill(FC.SAVE_AFTER - 1)
		FC.save()
		self.assertFalse(os.path.exists(self.file()))
		self.fact(key="last")
		FC.save()
		self.assertTrue(os.path.exists(self.file()))
		os.unlink(self.file())
		FC.save()	# the same box as written above
		self.assertFalse(os.path.exists(self.file()), "nothing new since the last write")
		self.fill()
		FC._KINDS.clear()
		self.fill()
		self.assertEqual(self.again(value="new"), ("v", False))

	def test_changed_file_is_parsed(self):
		"""Another size, modification time or inode drops the entry."""
		for change in (lambda: self.status("a.md", "longer text than the file had before, much longer\n"), lambda: os.utime(self.path, (1600000000, 1600000000)),
		               lambda: os.replace(self.status("b.md"), self.path)):
			self.status("a.md")
			self.fresh()
			self.fill()
			FC.save()
			before = os.stat(self.path)
			change()
			after = os.stat(self.path)
			self.assertNotEqual((before.st_ino, before.st_size, before.st_mtime_ns), (after.st_ino, after.st_size, after.st_mtime_ns))
			self.assertEqual(self.again(value="new"), ("new", True))

	def test_young_files_are_not_kept(self):
		"""A file written just now is parsed by every process."""
		path = self.status("young.md", old=False)
		self.fill()
		self.fact(key="z", path=path)
		self.assertEqual(self.again(value="new", key="z", path=path), ("new", True))

	def test_none_is_neither_stored_nor_counted(self):
		"""A result None: not in the box, not one of the new entries that lead to a write."""
		for i in range(FC.SAVE_AFTER):
			self.assertIsNone(self.fact(value=None, key="n%d" % i))
		box = FC._KINDS[self.file()]
		self.assertEqual(box[1:], [{}, 0])
		FC.save()
		self.assertFalse(os.path.exists(self.file()))

	def test_time_zone_with_the_entries_in_memory(self):
		"""Another time zone empties the kind, also in a process that runs on."""
		for name, value in (("tzname", ("AAA", "BBB")), ("timezone", 12345), ("altzone", 12345)):
			self.fresh()
			self.fill()
			with patch.object(FC.time, name, value):
				del self.calls[:]
				self.assertEqual((self.fact(value="new"), bool(self.calls)), ("new", True), name)

	def test_result_type(self):
		"""An entry of another type, or a list with anything but floats, is parsed again."""
		self.fill()
		self.assertEqual(self.again(value=[1.0], of=list), ([1.0], True))
		for bad in (["a"], [1], [None], [[1.0]]):
			FC._KINDS[self.file()][1]["k"][1] = bad
			del self.calls[:]
			self.assertEqual((self.fact(value=[2.0], of=list), bool(self.calls)), ([2.0], True), bad)
		del self.calls[:]
		self.assertEqual((self.fact(value=[3.0], of=list), bool(self.calls)), ([2.0], False))

	def test_damaged_cache(self):
		"""A missing, damaged or foreign cache file and a damaged entry cost a parse only."""
		self.fill()
		FC.save()
		with open(self.file()) as f:
			good = json.load(f)
		stamp = good["entries"]["k"][0]
		for bad in (b"{", b"[1]", b"{}", b'"x"', b"[" * 100000, {"tag": good["tag"], "entries": []}, {"tag": "other", "entries": good["entries"]},
		            {"tag": good["tag"], "entries": {"k": 5}}, {"tag": good["tag"], "entries": {"k": "ab"}}, {"tag": good["tag"], "entries": {"k": [stamp]}},
		            {"tag": good["tag"], "entries": {"k": [stamp, 5]}}):
			with open(self.file(), "wb") as f:
				f.write(bad if isinstance(bad, bytes) else json.dumps(bad).encode())
			FC._KINDS.clear()
			self.assertEqual(self.fact(value="new"), "new", bad)
		with patch.object(FC.json, "loads", side_effect=MemoryError):
			FC._KINDS.clear()
			self.assertEqual(self.fact(value="new"), "new")

	def test_stored_entry_moves_to_the_end(self):
		"""At most LIMIT entries are written: those stored last, also one whose key was already there."""
		self.fill()
		path = self.status("r.md", "rewritten")
		self.fact(value="again", key="k", path=path)
		with patch.object(FC, "LIMIT", 3):
			FC.save()
		self.assertEqual(list(self.saved()), ["k%d" % (FC.SAVE_AFTER - 2), "k%d" % (FC.SAVE_AFTER - 1), "k"])

	def test_failed_write_is_ignored(self):
		"""A cache that cannot be written raises nothing and is tried again."""
		self.fill()
		for error in (PermissionError("busy"), RuntimeError("changed size")):
			with patch.object(PC.state_files(), "write_file", side_effect=error):
				FC.save()
		self.assertEqual(self.again(value="new"), ("v", False))

	def test_off_and_without_a_folder(self):
		"""Outside on(), before use() and without the parser files the parser runs and nothing is kept or read."""
		self.fill()
		FC.save()
		for off in (patch.object(FC, "_FOLDER", None), patch.object(FC, "_LOADED", None)):
			FC._KINDS.clear()
			with off:
				self.assertEqual((self.fact(value="new"), FC._KINDS), ("new", {}))
		token = FC._ON.set(False)
		try:
			with counted(FC, "_load") as load:
				self.assertEqual(self.fact(value="new"), "new")
			self.assertEqual(load.call_count, 0)
		finally:
			FC._ON.reset(token)

	def test_on_switches_and_saves(self):
		"""on() holds for its block or the decorated function only and writes at its end, also after an error."""
		FC._ON.set(False)
		@FC.on()
		def command():
			"""A command with many lookups."""
			self.fill()
			raise KeyError("end")
		with self.assertRaises(KeyError):
			command()
		self.assertFalse(FC._ON.get())
		self.assertEqual(len(self.saved()), FC.SAVE_AFTER)

	def test_commands_that_switch_it_on(self):
		"""t-list, status-all and the dashboard snapshot use the cache."""
		from smk.agents import overview
		from smk.dashboard import snapshot_live
		from smk.ledger import task_cmds
		seen = []
		class Stop(Exception):
			"""Ends the command at its first step."""
		def stop(*a, **k):
			"""Record whether the cache is on."""
			seen.append(FC._ON.get())
			raise Stop
		FC._ON.set(False)
		with patch.object(task_cmds.places, "ledger_mode", side_effect=stop), self.assertRaises(Stop):
			task_cmds.t_list()
		with patch.object(overview.running, "read_procs", side_effect=stop), self.assertRaises(Stop):
			overview.status_all()
		with patch.object(snapshot_live.shared, "M", None), self.assertRaises(Stop):
			snapshot_live._with_proc_table(stop)
		self.assertEqual(seen, [True, True, True])

	def test_loaded_code_tag(self):
		"""The tag is that of the code of this process: after a change of the kit version or of any parser module on disk nothing is saved, and
		a process started then does not take what was saved before."""
		kit = os.path.join(TMP, "tagkit", "kit")
		tkit.copy_kit(kit, tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
		version = os.path.join(kit, "VERSION")
		with open(version, "w") as f:
			f.write("1.0.0\n")
		code = ("import sys, os; sys.path.insert(0, sys.argv[1]); from smk.base import facts_cache as f; f.use(sys.argv[2]); f._ON.set(True)\n"
		        "ran = []; st = os.stat(sys.argv[3])\n"
		        "def ask(n): return [f.fact('x', str(i), st, lambda: ran.append(1) or sys.argv[4], str) for i in range(n)]\n"
		        "if len(sys.argv) > 5:\n"
		        "\twith open(os.path.join(sys.argv[1], sys.argv[5]), 'a') as out: out.write('2.0.0\\n' if sys.argv[5] == 'VERSION' else '\\n')\n"
		        "r = ask(f.SAVE_AFTER); f.save(); print(r[0], len(ran))")
		def run(value, *change):
			"""A new process: (the value, parses)."""
			out = subprocess.run([sys.executable, "-B", "-c", code, kit, self.folder, self.path, value] + list(change), capture_output=True, text=True, timeout=300)
			self.assertEqual(out.returncode, 0, out.stderr[-2000:])
			return out.stdout.split()
		self.fresh()
		self.assertEqual(run("one"), ["one", str(FC.SAVE_AFTER)])
		self.assertEqual(run("two"), ["one", "0"])
		for name in ("VERSION", "smk/base/platform_compat.py", "smk/base/timefmt.py", "smk/ledger/format.py", "smk/ledger/timing.py"):
			self.fresh()
			self.assertEqual(run("old", name), ["old", str(FC.SAVE_AFTER)], name)
			self.assertFalse(os.path.exists(self.file()), "old code wrote after %s changed" % name)
			self.assertEqual(run("one"), ["one", str(FC.SAVE_AFTER)], name)
			with open(os.path.join(kit, name), "a") as f:
				f.write("3\n")
			self.assertEqual(run("new"), ["new", str(FC.SAVE_AFTER)], name)

	def test_the_kits_own_version_and_each_parser_stat(self):
		"""The VERSION of the kit folder counts, not that of the folder above; size and modification time of a parser count each on its own."""
		top = tempfile.mkdtemp(dir=TMP)
		smk = os.path.join(top, "kit", "smk")
		for name in FC.PARSERS:
			os.makedirs(os.path.dirname(os.path.join(smk, name)), exist_ok=True)
			Path(smk, name).write_text("x\n")
		Path(top, "VERSION").write_text("9.0.0\n")
		Path(top, "kit", "VERSION").write_text("1.0.0\n")
		parser = os.path.join(smk, FC.PARSERS[-1])
		os.utime(parser, (1700000000, 1700000000))
		with patch.object(FC, "_SMK", smk):
			first = FC._code()
			Path(top, "VERSION").write_text("9.0.1\n")
			self.assertEqual(FC._code(), first)
			Path(top, "kit", "VERSION").write_text("1.0.1\n")
			self.assertNotEqual(FC._code(), first)
			Path(top, "kit", "VERSION").write_text("1.0.0\n")
			self.assertEqual(FC._code(), first)
			Path(parser).write_text("xx\n")
			os.utime(parser, (1700000000, 1700000000))
			self.assertNotEqual(FC._code(), first, "size alone")
			Path(parser).write_text("x\n")
			os.utime(parser, (1600000000, 1600000000))
			self.assertNotEqual(FC._code(), first, "modification time alone")

	def test_off_in_a_new_process(self):
		"""Without on() a new process parses every time and keeps and writes nothing."""
		code = ("import sys, os; sys.path.insert(0, sys.argv[1]); from smk.base import facts_cache as f; f.use(sys.argv[2])\n"
		        "ran = []; st = os.stat(sys.argv[3])\n"
		        "for i in range(f.SAVE_AFTER): f.fact('x', str(i), st, lambda: ran.append(1) or 'v', str)\n"
		        "f.save(); print(len(ran) == f.SAVE_AFTER, len(f._KINDS))")
		out = subprocess.run([sys.executable, "-B", "-c", code, os.path.join(PROJ, "session-master-kit"), self.folder, self.path], capture_output=True, text=True, timeout=300)
		self.assertEqual((out.returncode, out.stdout.split()), (0, ["True", "0"]), out.stderr[-2000:])
		self.assertFalse(os.path.exists(self.file()))

	def test_one_file_per_kind_of_fact(self):
		"""Status lines and milestone times go into cache files of their own."""
		timing._ACTIVITY.clear()
		timing._STATUS_PATHS.clear()
		PC._STATUS_MEMO.clear()
		with patch.object(FC, "SAVE_AFTER", 1):
			PC.latest_agent_status(self.path)
			timing.status_activity("a", lambda: {"a": [self.path]})
			FC.save()
		self.assertEqual(sorted(n for n in os.listdir(self.folder) if n.endswith("-cache.json")), ["milestones-cache.json", "status-lines-cache.json"])

	def test_parser_module_gone(self):
		"""A kit file removed under a running process: lookups still answer, nothing is written."""
		self.fill()
		with patch.object(FC, "_SMK", os.path.join(TMP, "gone")):
			self.assertIsNone(FC._code())
			FC.save()
			self.assertEqual(self.fact(value="new", key="new"), "new")
		self.assertFalse(os.path.exists(self.file()))

	def test_the_kit_folder(self):
		"""The state folder of a command is the cache folder."""
		self.assertEqual(KIT_CACHE_FOLDER, home.STATE)

	def test_status_lines_and_milestones(self):
		"""A second process reads no status file for the last STATUS line or the milestone times, with the same results."""
		paths = [self.status("s%d.md" % i) for i in range(FC.SAVE_AFTER)]
		def ask():
			"""Both facts of all files, as a new process."""
			PC._STATUS_MEMO.clear()
			timing._ACTIVITY.clear()
			timing._STATUS_PATHS.clear()
			return [(PC.latest_agent_status(p), PC.latest_agent_status(p, decorated=True), timing.status_activity(str(i), lambda i=i, p=p: {str(i): [p]}))
			        for i, p in enumerate(paths)]
		first = ask()
		self.assertEqual(first[0][:2], ("STATUS: DONE", "STATUS: DONE"))
		self.assertEqual(len(first[0][2]), 1)
		FC.save()
		FC._KINDS.clear()
		with counted(PC, "latest_agent_status_read") as lines, counted(timing, "_milestones") as times:
			self.assertEqual(ask(), first)
		self.assertEqual((lines.call_count, times.call_count), (0, 0))

	def test_decorated_and_plain_lines_are_apart(self):
		"""The two forms of the last STATUS line have their own entries."""
		path = self.status("d.md", "**STATUS: DONE**\n")
		for _ in range(2):
			PC._STATUS_MEMO.clear()
			self.assertEqual((PC.latest_agent_status(path, decorated=True), PC.latest_agent_status(path)), ("STATUS: DONE**", None))

	def test_without_the_cache_module(self):
		"""A script that loaded platform_compat alone reads the file."""
		PC._STATUS_MEMO.clear()
		with patch.dict(sys.modules, {"smk.base.facts_cache": None}), counted(FC, "fact") as fact:
			self.assertEqual(PC.latest_agent_status(self.path), "STATUS: DONE")
		self.assertEqual(fact.call_count, 0)


if __name__ == "__main__":
	unittest.main()
