#!/usr/bin/env python3
"""The provider contract of agent messages and master wake-ups, the mailbox, and what `listen` counts as an agent event."""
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

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
BOX_ROOT = Path(tempfile.mkdtemp(prefix="kit-listen-"))
PROJECT = BOX_ROOT / "proj"
shutil.copytree(ROOT / "session-master-kit", PROJECT / "session-master-kit",
                ignore=shutil.ignore_patterns("__pycache__", "plugins", "session-master*.json"))
(PROJECT / "session-master-kit" / "session-master-config.json").write_text("{}")
STATE = BOX_ROOT / "state"
STATE.mkdir()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
sys.path.pop(0)

for _key in list(os.environ):
	if _key.startswith(("SESSION_MASTER", "SMK_", "CLAUDE", "CODEX", "GEMINI")):
		del os.environ[_key]
os.environ.update(SESSION_MASTER_DIR=str(STATE), SESSION_MASTER_STATE_ROOT=str(BOX_ROOT / "roots"), HOME=str(BOX_ROOT), USERPROFILE=str(BOX_ROOT))
sys.path.insert(0, str(PROJECT / "session-master-kit"))
import master as M  # noqa: E402
import providers as P  # noqa: E402
from smk.agents import listening, mailbox  # noqa: E402
from smk.session import moot  # noqa: E402
from smk.cli import mail_commands  # noqa: E402
from smk.hooks import main_context  # noqa: E402
from smk.session import agent_asks, batching, identity, running  # noqa: E402
from smk.pluginhost import facade  # noqa: E402
session_commands = facade.module("smk.cli.session_commands", mail_commands.flat.MASTER)

assert Path(M.STATE) == STATE, M.STATE


def tearDownModule():
	shutil.rmtree(BOX_ROOT, ignore_errors=True)


class Contract(unittest.TestCase):
	def test_every_provider(self):
		for provider in P.iter_providers():
			with self.subTest(provider.NAME):
				self.assertIn(provider.AGENT_MAIL, ("hook", "mailbox", ""))
				self.assertIn(provider.MASTER_WAKE, ("background", "queue", "inbox"))
				box = Path(tempfile.mkdtemp(dir=BOX_ROOT))
				args = provider.agent_mail_args(["cli"], box, "the hook command")
				wake = provider.wake_command("thread", "text")
				if provider.MASTER_WAKE == "queue":
					self.assertTrue(wake and "thread" in wake and "text" in wake, wake)
				else:
					self.assertIsNone(wake)
				if provider.AGENT_MAIL != "hook":
					self.assertEqual((args, provider.AGENT_MAIL_EVENTS), (["cli"], ()))
					continue
				if provider.NAME == "copilot":  # command hooks in the private home, independent of the shell
					provider._prepare_worker(PROJECT, {"COPILOT_HOME": str(box)}, box, box, None, box)
					hooks = json.loads((box / "hooks/session-master.json").read_text())["hooks"]
					self.assertEqual(hooks["postToolUse"][0]["args"][2], "postToolUse")
				else:
					self.assertNotEqual(args, ["cli"])
					self.assertIn("the hook command", "".join(p.read_text() for p in box.iterdir()) + " ".join(args))
				for event in provider.AGENT_MAIL_EVENTS:
					out = io.StringIO()
					with mock.patch("sys.stdout", out):
						provider.emit_context(None, event, "words for the agent")
					self.assertIn("words for the agent", json.dumps(json.loads(out.getvalue())))

	def test_instructions_follow_the_way(self):
		texts = {way: mailbox.instructions(mock.Mock(AGENT_MAIL=way), "j1").decode() for way in ("hook", "mailbox", "")}
		for text in texts.values():
			self.assertIn('post --from j1 "QUESTION:', text)
		self.assertIn("between two tool calls", texts["hook"])
		self.assertNotIn("agent-mail", texts["hook"])
		with mock.patch.object(mailbox.PC, "is_windows", return_value=True), mock.patch.object(sys, "executable", "D:/Python Dir/python.exe"), mock.patch.object(mailbox, "KIT_DIR", Path("C:/O'Neil/Kit Dir")):
			command = "& 'D:/Python Dir/python.exe' -I 'C:/O''Neil/Kit Dir/master.py'"
			text = mailbox.instructions(P.get_provider("copilot"), "j1", ".").decode().replace("\\", "/")
			self.assertIn(command + " post --from j1", text)
		self.assertIn("agent-mail", texts["mailbox"])
		self.assertNotIn("message", texts[""].split("\n", 1)[1].split("To ask")[0])


class Base(unittest.TestCase):
	def setUp(self):
		for path in STATE.iterdir():
			shutil.rmtree(path) if path.is_dir() else path.unlink()
		self.rows, self.procs = [], []
		agent_asks._procs[0] = None

	def tearDown(self):
		for p in self.procs:
			p.kill()
			p.wait()

	def agent(self, job, lines="", **more):
		p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
		self.procs.append(p)
		work = Path(tempfile.mkdtemp(dir=BOX_ROOT))
		status = work / "status.md"
		status.write_text(lines, encoding="utf-8")
		row = dict(kind="agent", agent=job, run_id="run-%s-%d" % (job, p.pid), worker_pid=p.pid, provider="claude",
		           worker_lstart=identity.process_identity(p.pid, "worker", M.PROJECT)["lstart"], status=str(status),
		           work_dir=str(work), added=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 5)), tasks=[7], pid=999999)
		row.update(more)
		self.rows.append(row)
		self.save()
		return p, status, work

	def save(self):
		running.locking._write_json_atomic(running.PROCS, self.rows)
		agent_asks._procs[0] = None

	def end(self, p):
		p.kill()
		p.wait()


class Mailbox(Base):
	def hook(self, box, event="PostToolUse", **more):
		out = io.StringIO()
		with mock.patch("sys.stdout", out):
			mailbox.hook(P.get_provider("claude"), box, dict(hook_event_name=event, **more))
		return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""

	def test_each_message_once_and_in_order(self):
		box = mailbox.prepare(self.agent("j")[2])
		first = "Zürich \"quoted\" 'single' $HOME `x` żółć"
		mailbox.send(box, first)
		mailbox.send(box, "ä" * 4000)
		text = self.hook(box)
		self.assertLess(text.index(first), text.index("ä" * 4000))
		self.assertEqual(self.hook(box) + self.hook(box, "Stop"), "")
		self.assertEqual(len([r for r in mailbox.listing(box) if "delivered 2" in r and "PostToolUse" in r]), 2)

	def test_cap_broken_subagent_leftover(self):
		box = mailbox.prepare(self.agent("j")[2])
		(box / "new" / "20260101-000000-000000-0000.msg").write_bytes(b"\xff\xfe")
		mailbox.send(box, "a" * 8000)
		mailbox.send(box, "b" * 8000)
		self.assertEqual(self.hook(box, agent_id="sub"), "")
		self.assertEqual(self.hook(box, "PreToolUse"), "")
		self.assertIn("aaaa", self.hook(box, "Stop"))
		self.assertEqual(len(list((box / "bad").iterdir())), 1)
		mailbox.prepare(box.parent)
		self.assertEqual(self.hook(box, "Stop"), "")
		self.assertIn("NOT delivered", "\n".join(mailbox.listing(box)))

	def test_failed_output_keeps_the_message(self):
		box = mailbox.prepare(self.agent("j")[2])
		mailbox.send(box, "keep me")
		with self.assertRaises(OSError):
			mailbox.take(box, mock.Mock(side_effect=OSError("closed")), "x")
		self.assertIn("keep me", self.hook(box))

	def test_bad_sends(self):
		box = mailbox.prepare(self.agent("j")[2])
		for text in ("  ", "x" * 8001):
			with self.assertRaises(ValueError):
				mailbox.send(box, text)

	def test_hook_command(self):
		box = mailbox.prepare(self.agent("j o'b")[2])
		command = mailbox.hook_command(box, "claude")
		shell = os.name != "nt"

		def run(data):
			return subprocess.run(["sh", "-c", command] if shell else command, input=data, capture_output=True)
		self.assertEqual((run(b"").returncode, run(b"").stdout), (0, b""))
		mailbox.send(box, "hello")
		self.assertEqual((run(b"garbage").returncode, run(b"garbage").stdout), (0, b""))
		self.assertIn("hello", json.loads(run(b'{"hook_event_name":"Stop"}').stdout)["hookSpecificOutput"]["additionalContext"])

	def cli(self, *args, **env):
		return subprocess.run([sys.executable, "-I", str(PROJECT / "session-master-kit" / "master.py")] + list(args), capture_output=True,
		                      text=True, encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8", **env))

	def test_tell_of_a_delivering_launcher(self):
		mailbox.prepare(self.agent("j", provider="gpt", followups=True)[2])
		self.assertIn("else in a follow-up run", self.cli("agent-tell", "j", "x").stdout)

	def test_tell_and_read(self):
		p, _status, work = self.agent("j", provider="gpt")
		self.assertIn("no mailbox", self.cli("agent-tell", "j", "x").stderr)
		mailbox.prepare(work)
		self.assertIn("no agent job nobody", self.cli("agent-tell", "nobody", "x").stderr)
		self.assertIn("only the master", self.cli("agent-tell", "j", "x", SMK_AGENT_JOB="other").stderr)
		sent = self.cli("agent-tell", "j", "Zürich now")
		self.assertIn("when the agent next reads", sent.stdout, sent.stderr)
		self.assertIn("if the run ends first it is NOT delivered", sent.stdout)
		self.assertIn("Zürich now", self.cli("agent-mail", SMK_AGENT_WORK=str(work)).stdout)
		self.assertEqual(self.cli("agent-mail", SMK_AGENT_WORK=str(work)).stdout, "")
		self.assertIn("read by the agent", self.cli("agent-tell", "j", "--list").stdout)
		self.assertNotEqual(self.cli("agent-mail").returncode, 0)
		self.end(p)
		late = self.cli("agent-tell", "j", "after the end")
		self.assertEqual(late.returncode, 1)
		self.assertIn("does not run", late.stderr)


class Events(Base):
	def events(self, notified=True, seeded=True, watch=None):
		return (watch or listening.Watch(notified)).events({"seen": []} if seeded else None)

	def texts(self, **more):
		return [text for text, _keys in self.events(**more)[0]]

	def test_urgent_posts(self):
		p, _status, _work = self.agent("asker")
		post = {"from": "asker", "text": "QUESTION: which?"}
		self.assertTrue(batching.urgent(post))
		self.assertTrue(batching.urgent(dict(post, text="BLOCKED: no")))
		self.assertFalse(batching.urgent(dict(post, text="progress")))
		self.assertFalse(batching.urgent(dict(post, text="my QUESTION: is")))
		self.assertFalse(batching.urgent(dict(post, **{"from": "stranger"})))
		self.end(p)
		self.assertFalse(batching.urgent(post))

	def test_status_lines(self):
		for line in ("STATUS: DONE", "- 2026-01-02 10:00 STATUS: complete", "**STATUS:** Completed, well", "status: FINISHED",
		             "**Status**: **HANDOFF**", "STATUS: BLOCKED waiting", "STATUS: FAILED no disk", "1. STATUS: PARTIAL"):
			self.rows = []
			self.agent("s", "work\nlast work line\n%s\n" % line)
			found = self.texts()
			self.assertEqual(len(found), 1, line)
			self.assertIn(line, found[0])
			self.assertIn("before: last work line", found[0])

	def test_mentions_and_old_runs_do_not_count(self):
		for text in ("not DONE yet\nSTATUS of it: DONE\n`STATUS: DONE`\n> STATUS: DONE\n    STATUS: DONE\n```\nSTATUS: DONE\n```\n",
		             "STATUS: DONE|FAILED <why>\nwe are COMPLETE\n", "STATUS: DONE\nSTATUS: RUNNING\n",
		             "STATUS: DONE\n2026-01-02 10:00:00 Follow-up started.\nnew work\n", "STATUS: DONE\n" + "work\n" * 20000):
			self.rows = []
			self.agent("m", text)
			self.assertEqual(self.texts(), [], text[:60])
		self.rows = []
		_p, status, _work = self.agent("u", "STATUS: DONE\n")
		os.utime(status, (time.time() - 600,) * 2)
		self.assertEqual(self.texts(), [])

	def test_silent_death_once_with_lost_messages(self):
		p, _status, work = self.agent("d", "half way\n")
		mailbox.send(mailbox.prepare(work), "never seen")
		self.end(p)
		tell, _quiet = self.events()
		self.assertIn("process gone without a STATUS line", tell[0][0])
		self.assertIn("last line: half way", tell[0][0])
		self.assertIn("1 message(s) of the master never reached it", tell[0][0])
		listening.Watch(True).record({}, tell[0][1])
		self.assertEqual(listening.Watch(True).events(listening.Watch(True).load()), ([], []))

	def test_first_start_ignores_history(self):
		p, _status, _work = self.agent("old", "STATUS: DONE\n")
		self.end(p)
		tell, quiet = self.events(seeded=False)
		self.assertEqual((tell, len(quiet)), ([], 1))

	def test_own_agent(self):
		with mock.patch.object(listening.processes, "session_pid", return_value=4242):
			p, _status, _work = self.agent("o", "STATUS: BLOCKED\n", pid=4242)
			watch = listening.Watch(True)
			self.assertEqual(self.texts(watch=watch), [])
			watch.own_seen = {k: v - listening.OWN_GRACE - 1 for k, v in watch.own_seen.items()}
			self.assertEqual(len(self.texts(watch=watch)), 1)
			self.assertEqual(len(self.texts(notified=False)), 1)	# a host without notices: at once
			self.end(p)
			self.assertEqual(self.texts(), [])	# the host's notice covers its end
			self.assertEqual(len(self.texts(notified=False)), 1)

	def test_group_and_once(self):
		self.agent("a", "STATUS: DONE\n")
		(STATE / "agent-watch.json").write_text('{"seen": []}')
		watch = listening.Watch(False)
		out = io.StringIO()
		with mock.patch("sys.stdout", out):
			watch.tick()	# waits for others that end close together
			self.assertEqual(out.getvalue(), "")
			self.agent("b", "STATUS: FAILED x\n")
			watch.since -= listening.GROUP + 1
			with self.assertRaises(listening.Report):
				watch.tick()
			self.assertIn("2 agent report(s)", out.getvalue())
			listening.Watch(False).tick()	# a second listener finds nothing
		self.assertEqual(out.getvalue().count("agent a (T7)"), 1)


class Repairs(Base):
	def test_a_run_which_fails_after_its_done_line_was_told(self):
		"""The process is gone and the launcher has not yet recorded the exit code: the run stays open until it has."""
		p, _status, _work = self.agent("late", "STATUS: DONE\n", launcher_pid=os.getpid(), detached=True)
		watch = listening.Watch(False)
		told = watch.events({"seen": []})
		seen = [key for _text, keys in told[0] for key in keys] + told[1]
		self.end(p)
		between = watch.events({"seen": seen})
		self.assertEqual([k for k in between[1] if k.endswith("|closed")], [])
		self.rows[0].update(worker_exit=time.time(), worker_rc=1)
		self.save()
		failed = watch.events({"seen": seen + between[1]})[0][0]
		self.assertIn("FAILED (exit 1)", failed[0])
		self.assertEqual((told[0][0].kind, failed.kind), ("end", "alarm"))

	def test_only_the_recorded_exit_closes_a_run(self):
		"""DONE is told while the worker runs or after it is gone; the launcher records exit 1 later, or is gone itself: told once, never lost."""
		gone = subprocess.Popen([sys.executable, "-c", ""])
		gone.wait()
		for launcher in (None, gone.pid, os.getpid()):
			for told_first in (True, False):
				with self.subTest(launcher=launcher, told_first=told_first):
					self.rows = []
					p, _status, _work = self.agent("late", "STATUS: DONE\n", launcher_pid=launcher, detached=True)
					watch, seen, texts = listening.Watch(False), [], []

					def look():
						tell, quiet = watch.events({"seen": seen})
						texts.extend(text for text, _keys in tell)
						seen.extend([key for _text, keys in tell for key in keys] + quiet)

					def recorded(_pid):	# the launcher ends between the look at its record and the look at its process
						self.rows[0].update(worker_exit=time.time(), worker_rc=1)
						self.save()
						return False
					if told_first:
						look()
					self.end(p)
					with mock.patch.object(listening.PC, "pid_alive", recorded if launcher == os.getpid() else listening.PC.pid_alive):
						look()
						look()
					recorded(0)
					look()
					look()
					self.assertEqual((len(texts), "FAILED (exit 1)" in texts[-1]), (2, True), texts)

	def test_asked_then_ended(self):
		p, _status, _work = self.agent("asker")
		self.end(p)
		ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 3))
		post = {"from": "asker", "text": "BLOCKED: no key", "ts": ts}
		self.assertFalse(batching.urgent(post))	# the end is not recorded: the watch reports it
		self.rows[0]["worker_exit"] = time.time()
		self.save()
		self.assertTrue(batching.urgent(post))
		self.rows[0]["worker_exit"] = time.time() - 600	# it ended before the post: not its run
		self.save()
		self.assertFalse(batching.urgent(post))

	def test_windows_hook_needs_no_shell(self):
		box = mailbox.prepare(self.agent("j")[2])
		with mock.patch.object(mailbox.PC, "is_windows", return_value=True):
			command = mailbox.hook_command(box, "claude")
		args = P.get_provider("claude").agent_mail_args([], box, command)
		hook = json.loads(Path(args[-1]).read_text())["hooks"]["Stop"][0]["hooks"][0]
		self.assertEqual([hook["command"]] + hook["args"], command)
		self.assertEqual(hook["command"], sys.executable)

	def test_emoji_count_twice(self):
		box = mailbox.prepare(self.agent("j")[2])
		with self.assertRaises(ValueError):
			mailbox.send(box, "\U0001F600" * 4001)
		mailbox.send(box, "\U0001F600" * 2500)
		mailbox.send(box, "\U0001F600" * 2500)
		given = []
		mailbox.take(box, given.append, "x")
		self.assertEqual(len(list((box / "new").glob("*.msg.json"))), 1)

	def test_list_while_taken(self):
		box = mailbox.prepare(self.agent("j")[2])
		mailbox.send(box, "here")
		with mock.patch.object(Path, "read_bytes", side_effect=FileNotFoundError()):
			self.assertEqual(mailbox.listing(box), [])

	def test_code_page_console_and_bom_file(self):
		_p, _status, work = self.agent("j", provider="gpt")
		mailbox.prepare(work)
		text = BOX_ROOT / "bom.txt"
		text.write_text("żółć \u2192 now", encoding="utf-8-sig")
		env = dict(os.environ, PYTHONIOENCODING="cp1252", SMK_AGENT_WORK=str(work))
		master = [sys.executable, str(PROJECT / "session-master-kit" / "master.py")]
		sent = subprocess.run(master + ["agent-tell", "j", "--file", str(text)], capture_output=True, env=env)
		self.assertEqual(sent.returncode, 0, sent.stderr)
		got = subprocess.run(master + ["agent-mail"], capture_output=True, env=env).stdout.decode("utf-8")
		self.assertIn("\n\n\u017c\u00f3\u0142\u0107 \u2192 now", got.replace("\r", ""))

	def test_end_between_check_and_send(self):
		_p, _status, work = self.agent("j", provider="gpt")
		mailbox.prepare(work)
		with mock.patch.object(agent_asks, "alive", side_effect=[True, False]), mock.patch("sys.stdout", io.StringIO()), \
				mock.patch.dict(os.environ, SMK_AGENT_JOB=""), mock.patch.object(mail_commands.master_lock, "master_blocks", return_value=None), \
				self.assertRaises(SystemExit) as stop:
			mail_commands.cmd_agent_tell("agent-tell", ["j", "too late"])
		self.assertIn("NOT delivered", str(stop.exception))
		box = mailbox.box_of(work)
		self.assertEqual(mailbox.carry(box, mailbox.run_of(box)), [])	# what was reported so never arrives later

	def test_carry_leaves_what_someone_else_took(self):
		box = mailbox.prepare(self.agent("j")[2])
		mailbox.send(box, "taken")
		with mock.patch.object(mailbox.os, "rename", side_effect=FileNotFoundError()):
			self.assertEqual(mailbox.carry(box, mailbox.run_of(box)), [])

	def test_read_before_the_end_is_not_reported_as_lost(self):
		_p, _status, work = self.agent("j", provider="gpt")
		box = mailbox.prepare(work)
		send = mailbox.send

		def read_at_once(*args, **metadata):
			name = send(*args, **metadata)
			mailbox.take(box, lambda text: None, "x")
			return name
		with mock.patch.object(agent_asks, "alive", side_effect=[True, False]), mock.patch("sys.stdout", io.StringIO()) as out, \
				mock.patch.dict(os.environ, SMK_AGENT_JOB=""), mock.patch.object(mail_commands.master_lock, "master_blocks", return_value=None), \
				mock.patch.object(mail_commands.mailbox, "send", read_at_once):
			mail_commands.cmd_agent_tell("agent-tell", ["j", "in time"])
		self.assertIn("sent to j", out.getvalue())

	def test_carried_messages(self):
		box = mailbox.prepare(self.agent("j")[2])
		mailbox.send(box, "of the run before", "earlier")
		(box / "new" / "20260101-000000-000000-0000.msg").write_bytes(b"\xff\xfe")
		(box / "new" / "20260101-000000-000000-0001.msg").write_bytes(b"  ")
		(box / "next").rmdir()	# a box of an earlier kit
		mailbox.send(box, "first")
		mailbox.send(box, "second")
		rows = mailbox.carry(box, mailbox.run_of(box))
		self.assertEqual([r["text"].rsplit("\n", 1)[1] for r in rows], ["first", "second"])
		self.assertEqual(len(list((box / "bad").iterdir())), 2)
		self.assertEqual(len([r for r in mailbox.listing(box) if "held for a follow-up run" in r]), 2)
		mailbox.prepare(box.parent)	# the start of the follow-up
		mailbox.settle(rows[:1], True)
		mailbox.settle(rows[1:], False)
		listed = mailbox.listing(box)
		self.assertEqual(len([r for r in listed if "in a follow-up run" in r and "first" in r]), 1)
		self.assertEqual(len([r for r in listed if "NOT delivered" in r and "second" in r]), 1)

	def test_own_agent_with_lost_message_is_reported(self):
		with mock.patch.object(listening.processes, "session_pid", return_value=4242):
			p, _status, work = self.agent("o", "STATUS: DONE\n", pid=4242)
			mailbox.send(mailbox.prepare(work), "unread")
			self.end(p)
			tell, _quiet = listening.Watch(True).events({"seen": []})
		self.assertIn("never reached it", tell[0][0])

	def test_damaged_state_loses_nothing(self):
		watch = listening.Watch(False)
		self.assertIsNone(watch.load())
		(STATE / "agent-watch.json").write_text("{broken")
		self.assertEqual(watch.load(), {})

	def test_control_characters_are_not_printed(self):
		self.agent("c", "work \x1b[2J\x07\nSTATUS: DONE \x1b]0;x\x07\n")
		text = listening.Watch(False).events({"seen": []})[0][0][0]
		self.assertNotIn("\x1b", text)
		self.assertNotIn("\x07", text)

	def test_only_the_master_takes_reports(self):
		for blocks, agent_job, takes in ((None, "", True), ("other", "", False), (None, "j1", False)):
			watched = []

			def wait(_name, _args, due):
				due()
			with mock.patch.object(session_commands, "cmd_inbox_wait", wait), \
					mock.patch.object(session_commands, "_batches_due", return_value=[]), \
					mock.patch.object(mail_commands.master_lock, "master_blocks", return_value=blocks), \
					mock.patch.dict(os.environ, SMK_AGENT_JOB=agent_job), \
					mock.patch.object(listening.Watch, "tick", lambda _self: watched.append(1)):
				mail_commands.cmd_listen("listen", [])
			self.assertEqual(bool(watched), takes, (blocks, agent_job))


class Gate(Base):
	def events(self, seeded=True):
		watch = listening.Watch(False)
		return watch.events((watch.load() or {"seen": []}) if seeded else watch.load())

	def test_message_is_for_one_run(self):
		box = mailbox.prepare(self.agent("j")[2])
		old = mailbox.run_of(box)
		mailbox.prepare(box.parent)	# the next run in the same work folder
		mailbox.send(box, "for the run before", old)
		given = []
		mailbox.take(box, given.append, "x")
		self.assertEqual(given, [])
		self.assertIn("NOT delivered", mailbox.listing(box)[0])

	def test_tell_while_the_next_run_starts(self):
		_p, _status, work = self.agent("j", provider="gpt")
		box = mailbox.prepare(work)
		checks = []

		def alive(_entry):
			if not checks:
				mailbox.prepare(work)	# the run ends and the next one starts after the first check
			checks.append(1)
			return True
		with mock.patch.object(agent_asks, "alive", alive), mock.patch("sys.stdout", io.StringIO()), \
				mock.patch.dict(os.environ, SMK_AGENT_JOB=""), mock.patch.object(mail_commands.master_lock, "master_blocks", return_value=None), \
				self.assertRaises(SystemExit) as stop:
			mail_commands.cmd_agent_tell("agent-tell", ["j", "for A"])
		self.assertIn("NOT delivered", str(stop.exception))
		given = []
		mailbox.take(box, given.append, "x")
		self.assertEqual(given, [])

	def test_blank_lines_count(self):
		box = mailbox.prepare(self.agent("j")[2])
		each = mailbox.MAX_GIVEN // 2 - len(mailbox.HEAD % ("0000-00-00 00:00:00", ""))
		for letter in "ab":
			mailbox.send(box, letter * each)
		given = []
		mailbox.take(box, given.append, "x")
		self.assertLessEqual(len(given[0]), mailbox.MAX_GIVEN)
		mailbox.take(box, given.append, "x")
		self.assertEqual(len(given), 2)

	def test_unconfirmed_delivery_is_reported(self):
		with mock.patch.object(listening.processes, "session_pid", return_value=4242):
			p, _status, work = self.agent("o", "STATUS: DONE\n", pid=4242)
			box = mailbox.prepare(work)
			name = mailbox.send(box, "taken")
			os.rename(box / "new" / name, box / "done" / name)	# the reader died before it confirmed
			self.end(p)
			tell, _quiet = listening.Watch(True).events({"seen": []})
		self.assertIn("1 message(s) of the master taken, delivery not confirmed", tell[0][0])
		self.assertNotIn("never reached", tell[0][0])
		mailbox.prepare(work)
		self.assertIn("delivery not confirmed", mailbox.listing(box)[0])
		given = []
		mailbox.take(box, given.append, "x")
		self.assertEqual(given, [])	# never sent a second time

	def test_detached_failure_before_the_first_listen(self):
		p, _status, _work = self.agent("d", "STATUS: FAILED x\n", detached=True)
		self.end(p)
		tell, quiet = self.events(seeded=False)
		self.assertEqual((len(tell), quiet), (1, []))
		self.assertFalse(moot.Facts().told("d"))
		listening.Watch(False).record({}, tell[0][1])
		self.assertEqual(self.events()[0], [])
		self.assertTrue(moot.Facts().told("d"))

	def test_listen_quiet_is_the_time_of_silent_notices(self):
		silent = [listening.Item("x", ["k"], "silent", "j")]
		for given, seconds in ((["--quiet", "0"], 0), (["--quiet", "1"], 1), ([], listening.QUIET)):
			seen = []

			def wait(_name, _args, due):
				seen.append(due.watch)
			with mock.patch.object(session_commands, "cmd_inbox_wait", wait), \
					mock.patch.object(mail_commands.master_lock, "master_blocks", return_value=None), mock.patch.dict(os.environ, SMK_AGENT_JOB=""):
				mail_commands.cmd_listen("listen", list(given))
			watch = seen[0]
			watch.quiet_since = time.monotonic() - seconds - 1
			self.assertTrue(watch._due(silent, []), given)
			if seconds:
				watch.quiet_since = time.monotonic() - seconds + 0.9
				self.assertFalse(watch._due(silent, []), given)

	def test_question_of_the_present_run_only(self):
		def at(second):
			return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(second))
		start = int(time.time()) - 100
		p, _status, _work = self.agent("j", added=at(start))
		post = {"from": "j", "text": "QUESTION: which?"}
		self.assertFalse(agent_asks.asks(dict(post, ts=at(start - 89))))	# a namesake runs now
		self.assertTrue(agent_asks.asks(dict(post, ts=at(start))))
		self.end(p)
		self.rows[0]["worker_exit"] = start + 10
		self.save()
		self.assertFalse(agent_asks.asks(dict(post, ts=at(start - 89))))
		self.assertTrue(agent_asks.asks(dict(post, ts=at(start + 10))))	# at the second of the exit
		self.assertFalse(agent_asks.asks(dict(post, ts=at(start + 11))))


class Unnoticed(Base):
	"""Lines of the mailbox and of `listen` that no other case looks at."""
	def test_entry_without_a_start_time(self):
		for entry in ({}, {"added": "soon"}):
			self.assertEqual(listening.added(entry), 0)

	def test_no_registry_yet(self):
		self.assertEqual(agent_asks.rows(), [])

	def test_a_recorded_exit_wins_over_a_live_process(self):
		self.agent("j", worker_exit=1)
		self.assertFalse(agent_asks.alive(self.rows[-1]))

	def test_hook_error_is_named(self):
		err = io.StringIO()
		with mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(b"garbage"))), mock.patch("sys.stderr", err):
			self.assertEqual(mailbox.main(["claude", str(BOX_ROOT)]), 0)
		self.assertIn("agent mail:", err.getvalue())

	def test_command_refusals_are_named(self):
		cli = Mailbox.cli
		mailbox.prepare(self.agent("j", provider="gpt")[2])
		empty = cli(self, "agent-tell", "j", "   ")
		self.assertEqual((empty.returncode, empty.stderr.strip()), (1, "agent-tell: empty message, nothing sent"))
		work = str(Path(self.rows[-1]["work_dir"]))
		for args, env in ((("extra",), {"SMK_AGENT_WORK": work}), ((), {})):
			self.assertIn("usage: master.py agent-mail", cli(self, "agent-mail", *args, **env).stderr)

	def with_watch(self, wait, tick):
		with mock.patch.object(session_commands, "cmd_inbox_wait", wait), \
				mock.patch.object(session_commands, "_batches_due", return_value=[]), \
				mock.patch.object(mail_commands.master_lock, "master_blocks", return_value=None), \
				mock.patch.object(mail_commands.batching, "count") as count, \
				mock.patch.object(listening.Watch, "tick", tick), mock.patch("sys.stdout", io.StringIO()) as out:
			mail_commands.cmd_listen("listen", [])
		return out.getvalue(), count.call_args_list

	def test_broken_watch_is_said_once(self):
		def wait(_name, _args, due):
			due()
			due()

		def tick(_self):
			raise RuntimeError("boom")
		self.assertEqual(self.with_watch(wait, tick), ("agent watch: RuntimeError: boom\n", []))

	def test_a_report_counts_as_a_wake(self):
		def wait(_name, _args, due):
			raise listening.Report()
		self.assertEqual(self.with_watch(wait, lambda _self: None)[1], [mock.call("inbox-wait")])


class CacheAndPrices(unittest.TestCase):
	def test_lifetimes(self):
		for name, minutes in (("gpt", 30), ("gemini", 5), ("ollama", 5), ("claude", 5), ("aider", None)):
			self.assertEqual(P.get_provider(name).cache_lifetime_minutes(None), minutes, name)

	def test_claude_reads_the_transcript(self):
		claude, path = P.get_provider("claude"), BOX_ROOT / "t.jsonl"

		def row(five, hour, **more):
			return json.dumps(dict(more, message={"usage": {"cache_creation": {
				"ephemeral_5m_input_tokens": five, "ephemeral_1h_input_tokens": hour}}}))
		path.write_text("\n".join([row(9, 0), row(0, 9), row(0, 0), "ephemeral_ broken", row(9, 0, isSidechain=True)]))
		self.assertEqual(claude.cache_lifetime_minutes(str(path)), 60)
		path.write_text("\n".join([row(0, 9), row(9, 0)]))
		self.assertEqual(claude.cache_lifetime_minutes(str(path)), 5)

	def test_warning_waits_for_the_lifetime(self):
		now = time.time()
		with mock.patch.object(main_context.P, "last_request_timestamp", return_value=now - 20 * 60), \
				mock.patch.object(main_context, "IDLE_MINUTES", 0.0), mock.patch.object(main_context, "IDLE_ENABLED", True), \
				mock.patch.object(main_context, "IDLE_MIN_CTX", 1000):
			for name, warns in (("gpt", False), ("gemini", True), ("aider", True)):
				with mock.patch.object(main_context, "provider_for", return_value=name):
					self.assertEqual(bool(main_context.idle_cold_cache_message(5000, path="x", now=now)), warns, name)
			with mock.patch.object(main_context, "IDLE_MINUTES", 15.0), mock.patch.object(main_context, "provider_for", return_value="gpt"):
				self.assertTrue(main_context.idle_cold_cache_message(5000, path="x", now=now))	# the setting wins

	def test_no_warning_before_the_default_lifetime(self):
		now = time.time()
		with mock.patch.object(main_context.P, "last_request_timestamp", return_value=now - 5 * 60), \
				mock.patch.object(main_context, "IDLE_MINUTES", 0.0), mock.patch.object(main_context, "IDLE_ENABLED", True), \
				mock.patch.object(main_context, "IDLE_MIN_CTX", 1000), mock.patch.object(main_context, "provider_for", return_value="aider"):
			self.assertFalse(main_context.idle_cold_cache_message(5000, path="x", now=now))

	def test_each_row_is_priced_by_its_date(self):
		from smk.dashboard import metrics_usage_rows
		from smk.providers import limits
		model = "gemini-3.8-flash"
		for row, usd in (({"start": "2026-12-20T10:00"}, 0.75), ({"start": "2027-01-02T10:00"}, 1.5), ({"time": "2026-12-20 10:00"}, 0.75),
		                 ({"ts": time.mktime((2027, 1, 2, 12, 0, 0, 0, 0, -1))}, 1.5)):
			self.assertEqual(limits.estimate_usd(dict(row, model=model, input=1000000)), usd, row)
		old = {"model": model, "start": "2026-12-20", "price_extra": [1000000, 0, 0, 0, 0]}
		self.assertEqual(limits.estimate_usd(old), 0.75)
		with mock.patch.object(limits.time, "strftime", return_value="2027-01-02"):	# a process that runs over the change
			self.assertEqual(limits.model_rates(model)[0], 1.5)
			self.assertEqual(limits.estimate_usd({"model": model, "input": 1000000}), 1.5)
		stamp = time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))
		real = time.strftime
		with mock.patch.object(limits.time, "strftime", lambda form, *when: real(form, *when) if when else "2027-01-02"):
			events = [("gemini", ("m", stamp, "s", "/", model, 1000000, 0, 0, 0, None))]
			totals = metrics_usage_rows._store_usage_totals(events, {}, now=stamp + 60)
		self.assertEqual(totals["all"]["gemini"]["est_usd"], 0.75)

	def test_gemini_prices_by_date(self):
		prices = type(P.get_provider("gemini")).emit_context.__globals__["_prices"]
		before, january, later = (prices(d) for d in ("2026-12-31", "2027-01-01", "2027-01-12"))
		self.assertEqual(before["gemini-4-neon"], (3.0, 0.15, 3.0, 15.0))
		self.assertEqual(before["gemini-helium"], (1.5, 0.075, 1.5, 7.5))
		self.assertEqual((before["gemini-3.8-flash"][0], january["gemini-3.8-flash"][0]), (0.75, 1.5))
		self.assertEqual(january["gemini-4-carbon"][2], 4.0)
		self.assertEqual(later["gemini-4-carbon"], (4.0, 0.2, 5.0, 20.0))
		self.assertEqual(later["gemini-helium"][2], 1.875)
		self.assertEqual(later["gemini-3.8-flash"][2], 1.5)
		for key in ("gemini-3.8-flash", "gemini-3.6-flash", "flash"):
			self.assertEqual((before[key][0], january[key]), (0.75, (1.5, 0.15, 1.5, 7.5)), key)
		from smk.providers import limits
		for model in P.get_provider("gemini").TIERS.values():
			self.assertIsNotNone(limits.model_rates(model), model)


if __name__ == "__main__":
	unittest.main()
