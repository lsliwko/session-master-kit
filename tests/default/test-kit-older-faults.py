#!/usr/bin/env python3
"""Small faults of claims, copies, patches, the ledger database, briefs and commands. Temp folders only."""
import atexit
import contextlib
import errno
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitolder-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
for _name in [n for n in os.environ if n.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "CONTEXT_CAP"))]:
	del os.environ[_name]
os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(TMP, "cache"), SESSION_MASTER_PROJECT_DIR=TMP, SESSION_MASTER_SERVER="off",
                  SESSION_MASTER_DIR=os.path.join(TMP, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1")
M = tkit.load("master")
hard_rules = tkit.load("hard_rules")
from smk.agents import briefs, overview, status_files  # noqa: E402
from smk.base import platform_compat as PC  # noqa: E402
from smk.base.errors import KitError  # noqa: E402
from smk.cli import item_commands  # noqa: E402
from smk.copies import copies, patches  # noqa: E402
from smk.dashboard import snapshot  # noqa: E402
from smk.ledger import busy, database, entries, field_cmds, store  # noqa: E402
from smk.project import names  # noqa: E402
from smk.providers import limits  # noqa: E402
from smk.session import disk_guard, file_locks, locking, running, server_client  # noqa: E402


def folder():
	return tempfile.mkdtemp(dir=TMP)


def put(path, text):
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8", newline="") as f:
		f.write(text)


def got(path):
	with open(path, encoding="utf-8") as f:
		return f.read()


class Records(unittest.TestCase):
	def test_an_edited_default_of_an_imported_question_shows(self):
		raw = "### Q1 | t\n- Question: q\n- Default (OK =): old\n- Status: open\n"
		out = entries._raw_with_edits("q", {"raw": raw, "default": "new"})
		self.assertEqual(out, raw.replace("old", "new"))
		self.assertIn("- Default (OK =): new\n- Status:", entries._raw_with_edits("q", {"raw": raw.replace("- Default (OK =): old\n", ""), "default": "new"}))
		self.assertEqual(entries._raw_with_edits("q", {"raw": raw}), raw)

	def test_the_price_of_the_known_model_does_not_depend_on_the_last_one(self):
		cfg = {"known-model": [10, 1, 1, 10]}
		tokens = [1000, 0, 0, 0, 0]
		last = dict(model="known-model", input=2000, price_other={"mystery": tokens})
		first = dict(model="mystery", input=2000, price_other={"known-model": tokens})
		self.assertAlmostEqual(limits.estimate_usd(last, cfg), 0.01)
		self.assertAlmostEqual(limits.estimate_usd(first, cfg), 0.01)

	def test_the_other_kind_letter_is_refused(self):
		with self.assertRaises(KitError) as caught:
			field_cmds.ledger_field_cmd("t-set", ["Q12", "--title", "x"])
		self.assertIn("usage", str(caught.exception))

	def test_a_question_reference_is_no_pause_reason(self):
		with mock.patch.object(item_commands, "_submod") as ledger, self.assertRaises(SystemExit):
			item_commands.cmd_t_pause("t-pause", ["Q2", "--project", "demo"])
		ledger.return_value.t_pause_project.assert_not_called()

	def test_reopen_takes_its_own_letter_only(self):
		with mock.patch.object(item_commands, "_submod") as ledger:
			item_commands.cmd_reopen("t-reopen", ["Q12"])
		ledger.return_value.item_reopen.assert_not_called()


class Commands(unittest.TestCase):
	def cleans(self, line):
		words = line.split()
		return disk_guard._only_cleans(words[0], words[1:])

	def test_a_target_behind_a_flag_is_a_target(self):
		for line in ("make -j4 all clean", "make --keep-going all clean", "make -j all clean"):
			self.assertFalse(self.cleans(line), line)
		for line in ("make -j4 clean", "make -j 4 clean", "make -f other.mk clean"):
			self.assertTrue(self.cleans(line), line)


class Gate(unittest.TestCase):
	def test_two_unrelated_commands_pass(self):
		from smk.hooks import write_gate
		flag = os.path.join(folder(), "flag")
		put(flag, "")
		wrong = []
		for command, blocked in (("cat gated/a.png; cp one two", False), ("cp one gated/a.png", True), ("cd gated && cp ../one a.png", True),
		                         ("for f in gated/*; do rm $f; done > log", True), ("D=gated/; cp one $D", True)):
			if gate_blocks(write_gate, flag, command) != blocked:
				wrong.append(command)
		self.assertEqual(wrong, [])


class Settings(unittest.TestCase):
	def test_a_failing_second_read_keeps_the_projects(self):
		work = folder()
		path = os.path.join(work, "settings.json")
		put(path, json.dumps({"projects": {"alpha": {"name": "Alpha", "folder": "a"}}}))
		os.makedirs(os.path.join(work, "a"))
		real, reads = names.config_mod.json5_load, []

		def once(p):
			reads.append(p)
			if len(reads) > 1:
				raise OSError(errno.EIO, "transient")
			return real(p)
		with mock.patch.object(names.config_mod, "json5_load", once), mock.patch.object(names.config_mod, "config_paths", return_value=[path]):
			names.add(work, os.path.join(work, "kit"), "Beta")
		self.assertIn("alpha", json.loads(got(path))["projects"])


class Server(unittest.TestCase):
	def test_an_unreadable_key_is_not_replaced(self):
		state = folder()
		key = server_client.ensure_key(state)
		real = open

		def failing(path, *args, **kw):
			if path == server_client.key_path(state):
				raise OSError(errno.EIO, "transient")
			return real(path, *args, **kw)
		with mock.patch("builtins.open", failing):
			with self.assertRaises(OSError):
				server_client.ensure_key(state)
			self.assertIsNone(server_client.read_key(state))
		self.assertEqual(server_client.read_key(state), key)


class Archive(unittest.TestCase):
	def refusal(self, rows, unreadable=False):
		work = os.path.join(TMP, "work")
		keep = mock.patch.object(overview.workdirs, "keep_jobs", return_value={})
		with keep, mock.patch.object(overview.running, "read_procs", return_value=rows), \
		     mock.patch.object(overview.locking, "_STATE_UNREADABLE", {overview.running.PROCS} if unreadable else set()):
			return overview._archive_refusal("done-job", work, None, {})

	def test_an_unreadable_registry_keeps_the_folder(self):
		self.assertIn("kept", self.refusal([], unreadable=True) or "")

	def test_a_worker_below_the_folder_keeps_it(self):
		row = {"kind": "agent", "agent": "new", "work_dir": os.path.join(TMP, "work", "sub")}
		self.assertIn("in use by new", self.refusal([row]) or "")
		self.assertIsNone(self.refusal([dict(row, work_dir=os.path.join(TMP, "work-other"))]))


class Briefs(unittest.TestCase):
	def test_every_form_names_its_kinds(self):
		for text, kinds in (("run master.py rules --project x --kind sweep", "sweep"), ("Read the hard rules (kinds: sweep)", "sweep"),
		                    ("the hard rules for this job (kinds: text,code)", "text,code"), ("Read the rules areas (kinds: ui, test)", "ui,test")):
			self.assertEqual(briefs._launch_kinds(text), kinds, text)


class Rules(unittest.TestCase):
	def fixed(self, kind, files):
		root = folder()
		for name, text in files.items():
			put(os.path.join(root, name), text)
		area = os.path.join(root, "docs", "ui.md")
		master = SimpleNamespace(PROJECTS=None, REPO=root)
		with mock.patch.object(hard_rules, "M", master, create=True), mock.patch.object(hard_rules, "rules_path", return_value=os.path.join(root, "rules.md")), \
		     mock.patch.object(hard_rules, "areas", return_value={"ui": (area, {"ui"}, ())}):
			return hard_rules.fixed_part("home", kind, root, "docs/handover.md")[0]

	def test_a_list_of_kinds_gives_the_tagged_rules(self):
		self.assertIn("AREA-UI", self.fixed("ui,test", {"rules.md": "core", "docs/ui.md": "AREA-UI"}))

	def test_agents_file_without_a_host_file(self):
		self.assertIn("PROJECT-TEXT", self.fixed("code", {"rules.md": "core", "AGENTS.md": "PROJECT-TEXT"}))
		self.assertNotIn("PROJECT-TEXT", self.fixed("code", {"rules.md": "core", "AGENTS.md": "PROJECT-TEXT", "CLAUDE.md": "@AGENTS.md\n"}))


class Claims(unittest.TestCase):
	def test_a_dead_claim_does_not_hide_a_live_one_of_an_older_kit(self):
		old = {"x": {"owner": "live", "pid": os.getpid()}}
		mine = {"x": {"owner": "gone", "pid": 999999999}}
		with mock.patch.object(file_locks.PC.state_files(), "load_json", return_value=("ok", old, "")), \
		     mock.patch.object(file_locks.database, "read_claims", return_value=mine):
			self.assertEqual(file_locks._stored(object())["x"]["owner"], "live")

	def test_the_unknown_row_shows_in_every_project(self):
		with mock.patch.object(snapshot.shared, "M", SimpleNamespace(PROJECTS=SimpleNamespace(rows={"other": {"name": "Other"}}, flat=False)), create=True):
			view = snapshot.project_snapshot({"file_locks": {"not known: x": {"owner": "?"}}}, "other", set())
		self.assertIn("not known: x", view["file_locks"])


class Ledger(unittest.TestCase):
	def refused(self, code):
		path = os.path.join(folder(), "ledger")
		put(path, "kept\n")
		error = sqlite3.OperationalError("database or disk is full")
		error.sqlite_errorcode = code
		with self.assertRaises(KitError) as caught:
			with busy.refusal("DB", 1), closing(sqlite3.connect(":memory:", autocommit=True)) as con, \
			     busy.transaction(con, undo=lambda ex: busy.cut_back(path, 5, "DB", ex)):
				with open(path, "a") as f:
					f.write("half\n")
				raise error
		self.assertEqual(got(path), "kept\n")
		return str(caught.exception)

	def test_a_full_disk_saves_nothing(self):
		self.assertIn("nothing was saved", self.refused(sqlite3.SQLITE_FULL))

	def test_damage_names_the_file_to_delete(self):
		self.assertIn("Delete that file", self.refused(sqlite3.SQLITE_CORRUPT))

	def test_what_a_killed_rebuild_left_goes(self):
		work = folder()
		ledger, db = os.path.join(work, "ledger.jsonl"), os.path.join(work, "l.sqlite")
		put(ledger, "")
		put(db + ".new", "left by a killed rebuild")
		database.rebuild(ledger, db)
		self.assertEqual(sorted(n for n in os.listdir(work) if ".new" in n), [])

	def test_a_locked_earlier_database_is_not_waited_for_without_end(self):
		work = folder()
		old, new = os.path.join(work, "old.sqlite"), os.path.join(work, "new.sqlite")
		with contextlib.closing(sqlite3.connect(old, autocommit=True)) as con:
			con.execute("CREATE TABLE t(x)")
			con.execute("BEGIN EXCLUSIVE")
			used = []
			with mock.patch.object(store, "CARRY_WAIT", -1.0, create=True):
				waiter = threading.Thread(target=lambda: used.append(store._carried_over(old, new)), daemon=True)
				waiter.start()
				waiter.join(50)
			self.assertEqual(used, [old])
		self.assertFalse(os.path.exists(new))

	def test_a_read_error_is_no_empty_start(self):
		work = folder()
		old, new = os.path.join(work, "old.sqlite"), os.path.join(work, "new.sqlite")
		put(old, "x")
		real = os.stat

		def failing(path, *args, **kw):
			if path == old:
				raise OSError(errno.EIO, "transient")
			return real(path, *args, **kw)
		with mock.patch("os.stat", failing):
			self.assertEqual(store._carried_over(old, new), old)


class Status(unittest.TestCase):
	def test_a_report_written_after_the_backup_is_kept(self):
		work, copy = folder(), folder()
		rel = os.path.join("docs", "agent-status", "job.md")
		put(os.path.join(copy, rel), "new\nSTATUS: DONE\n")
		dst = os.path.join(work, rel)
		put(dst, "earlier\n")
		files = status_files.PC.state_files()
		write = files.write_file

		def meanwhile(path, data, **kw):
			write(path, data, **kw)
			if ".prev-" in str(path):
				put(dst, "written meanwhile\n")
		with mock.patch.object(status_files.home, "REPO", work), mock.patch.object(status_files.home, "PROJECTS", None), \
		     mock.patch.object(files, "write_file", meanwhile), self.assertRaises(FileExistsError):
			status_files.collect_status("job", copy, rel, force=True)
		self.assertEqual(got(dst), "written meanwhile\n")


class Patches(unittest.TestCase):
	def install(self, target, original, result):
		return patches._install(Path(target), original, result, {rel: "p" for rel in result})

	def state(self, path):
		return patches._read(Path(path))

	def test_an_interrupt_keeps_the_originals(self):
		work = folder()
		put(os.path.join(work, "a"), "old")
		put(os.path.join(work, "b"), "old")
		original = {n: self.state(os.path.join(work, n)) for n in "ab"}
		result = {n: (b"new", original[n][1]) for n in "ab"}
		real, calls = PC.replace_atomic, []

		def second(src, dst, *args, **kw):
			if os.path.basename(dst) in "ab":
				calls.append(dst)
				if len(calls) == 2:
					raise KeyboardInterrupt
			return real(src, dst, *args, **kw)
		with mock.patch.object(PC, "replace_atomic", second), self.assertRaises(patches.PatchError) as caught:
			try:
				self.install(work, original, result)
			except KeyboardInterrupt:
				self.fail("the interrupt left without naming the originals")
		kept = str(caught.exception).split("kept in ")[1]
		self.assertEqual(got(os.path.join(kept, "a")), "old")

	def test_a_file_another_writer_made_is_not_replaced(self):
		work = folder()
		link = os.link

		def late(src, dst, *args, **kw):
			put(dst, "theirs")
			return link(src, dst, *args, **kw)
		with mock.patch("os.link", late), mock.patch.object(PC, "is_windows", return_value=False), self.assertRaises(patches.PatchError):
			self.install(work, {"n": None}, {"n": (b"ours", 0o644)})
		self.assertEqual(got(os.path.join(work, "n")), "theirs")

	def test_a_work_folder_that_cannot_be_removed_is_no_failure(self):
		work, real = folder(), shutil.rmtree

		def vanishing(path, ignore_errors=False, **kw):
			if not ignore_errors:
				raise FileNotFoundError(path)
			real(path, ignore_errors=True)
		with mock.patch("shutil.rmtree", vanishing):
			self.assertEqual(self.install(work, {"n": None}, {"n": (b"ours", 0o644)}), 1)


class Merge(unittest.TestCase):
	def test_a_new_file_of_another_writer_stays(self):
		target = folder()
		apply_mode = PC.apply_mode

		def late(path, mode):
			put(os.path.join(target, "n.txt"), "theirs")
			return apply_mode(path, mode)
		with mock.patch.object(PC, "apply_mode", late), self.assertRaises(copies.MergeStop):
			copies.apply_actions(target, [{"path": "n.txt", "op": "write", "data": b"ours", "mode": 0o644, "orig": None}])
		self.assertEqual(got(os.path.join(target, "n.txt")), "theirs")

	def test_a_stopped_case_rename_is_finished(self):
		work, copy = folder(), folder()
		put(os.path.join(work, "name.txt"), "base")
		put(os.path.join(copy, "name.txt"), "ours")
		sha = copies.hashlib.sha256(b"base").hexdigest()
		info = {"path": copy, "manifest": {"files": {"Name.txt": [sha, 4, 0, 0o644]}}}
		changes = [{"path": "Name.txt", "kind": "D", "sha": None, "mode": 0o644}, {"path": "name.txt", "kind": "A", "sha": copies.hashlib.sha256(b"ours").hexdigest(), "mode": 0o644}]
		with mock.patch.object(copies, "_base_zip_path", return_value=os.path.join(work, "none.zip")):
			actions = copies.plan_merge("job", info, changes, work)[0]
		self.assertIn(("name.txt", "write"), [(a["path"], a["op"]) for a in actions])

	def test_a_save_during_a_case_rename_stays(self):
		target = folder()
		put(os.path.join(target, "Name.txt"), "base")
		rename = PC.rename_case

		def saved(root, old, new):
			rename(root, old, new)
			put(os.path.join(target, "name.txt"), "saved meanwhile")
		sha = copies.hashlib.sha256(b"base").hexdigest()
		actions = [{"path": "Name.txt", "op": "delete", "orig": sha}, {"path": "name.txt", "op": "write", "data": b"ours", "mode": 0o644}]
		with mock.patch.object(PC, "rename_case", saved), self.assertRaises(copies.MergeStop):
			copies.apply_actions(target, actions)
		self.assertEqual(got(os.path.join(target, "name.txt")), "saved meanwhile")


class LogHint(unittest.TestCase):
	def test_a_transcript_search_is_hinted_once(self):
		from smk.search import index_use
		project = folder()
		tool = os.path.join(project, "tools", "search", "log-search.py")
		data = {"session_id": "s1", "tool_input": {"command": "grep -r x ~/.claude/projects"}}
		with mock.patch.object(index_use, "M", SimpleNamespace(PROJECT=project, STATE=os.path.join(project, "state"))):
			self.assertEqual(index_use.log_hint(data["tool_input"]["command"], "s0"), "")	# no tool, no hint
			put(tool, "")
			for command in ("grep -rl x ~/.claude/projects", "rg word /u/.codex/sessions | head", "python3 -c 'open(\".claude/projects/a\")'",
			                "python3 - <<'E'\nimport glob; glob.glob('/u/.codex/archived_sessions/*')\nE"):
				self.assertTrue(index_use.reads_transcripts(command), command)
			for command in ("ls ~/.claude/projects", "grep x docs/a.md", "cat ~/.claude/projects/m/memory/MEMORY.md", "python3 -I tools/x.py"):
				self.assertFalse(index_use.reads_transcripts(command), command)
			self.assertIn("log-search.py", index_use.hint(data))
			self.assertEqual(index_use.log_hint(data["tool_input"]["command"], "s1"), "")


def gate_blocks(write_gate, flag, command):
	"""True when the install gate refuses the shell COMMAND."""
	payload = io.StringIO(json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}))
	with mock.patch.object(write_gate, "DIRS", ["gated/"]), mock.patch.object(write_gate, "FLAG", flag), mock.patch.object(sys, "stdin", payload), \
	     mock.patch.object(write_gate.P, "emit_pre_tool_result", lambda p, denied_reason=None, **kw: denied_reason is not None):
		return write_gate.main()


if __name__ == "__main__":
	unittest.main()
