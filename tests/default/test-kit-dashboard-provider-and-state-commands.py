#!/usr/bin/env python3
"""Exercise command decisions with local state, simulated processes and fixed clocks."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]


def setUpModule():
	"""Load the scripts from one isolated installation with private project and provider state."""
	global PROJECT, STATE, M, D, CLI, HOOK, GUARD, PROCS
	tmp = tempfile.TemporaryDirectory()
	unittest.addModuleCleanup(tmp.cleanup)
	PROJECT = Path(tmp.name).resolve()
	STATE = PROJECT / "state"
	STATE.mkdir()
	kit = PROJECT / "session-master-kit"
	shutil.copytree(ROOT / kit.name, kit, ignore=shutil.ignore_patterns(".state", "__pycache__", "plugins", "session-master*.json"))
	env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(PROJECT), CLAUDE_PROJECT_DIR=str(PROJECT),
	                 SESSION_MASTER_DIR=str(STATE), CLAUDE_MASTER_DIR=str(STATE), CLAUDE_CONFIG_DIR=str(PROJECT / "config"),
	                 MASTER_NO_PLUGINS="1", SMK_QUOTA_CACHE_ONLY="1", REREAD_GUARD_OFF="0")
	env.start()
	unittest.addModuleCleanup(env.stop)
	with patch.object(sys, "path", [str(kit)] + sys.path):
		import master as M
		import dashboard as D
		import kit_cli as CLI
	HOOK = D._load("main-context-hook")
	GUARD = D._load("reread-guard-hook")
	PROCS = D._load("session-procs")


class DashboardCommands(unittest.TestCase):
	"""Check dashboard lifecycle and write commands without binding a socket or starting a child."""

	def setUp(self):
		"""Capture console output and replace the command runner and dashboard master environment."""
		self.out = io.StringIO()
		redirect = contextlib.redirect_stdout(self.out)
		redirect.__enter__()
		self.addCleanup(redirect.__exit__, None, None, None)
		for target, name, value in ((D, "_master_env", Mock(return_value=({}, {}))), (D.subprocess, "run", Mock())):
			p = patch.object(target, name, value)
			p.start()
			self.addCleanup(p.stop)
		self.run_cmd = D.subprocess.run
		self.run_cmd.return_value = Mock(returncode=0, stdout="posted #23", stderr="")

	def test_unconfirmed_stop(self):
		"""Even a matching command cannot authorize a stop with a missing birth token."""
		path = Path(CLI.__file__).parent / ".state" / "dashboard-8114.pid"
		path.parent.mkdir(exist_ok=True)
		path.write_text("51")
		self.addCleanup(lambda: path.unlink(missing_ok=True))
		with patch.object(CLI, "_port_open", return_value=False), patch.object(CLI.PC, "pid_alive", return_value=True), \
		     patch.object(CLI.PC, "process_row", return_value={"pid": 51, "start": "new", "cmd": "python -I " + D.__file__}), \
		     patch.object(CLI.PC, "command_line_of", return_value="python -I " + D.__file__), \
		     patch.object(CLI.PC, "terminate") as terminate, patch.object(CLI.PC, "stop_process_wait") as stop:
			self.assertEqual(CLI.cmd_dashboard(["--stop", "--port", "8114"]), 1)
			self.assertTrue(path.exists())
			terminate.assert_not_called()
			stop.assert_not_called()

	def test_open_port_is_not_ready(self):
		"""A different listener cannot acknowledge a stalled child."""
		with patch.object(CLI, "_port_open", side_effect=[False, True]), patch.object(CLI.subprocess, "Popen") as spawn, \
		     patch.object(CLI, "_child_env", return_value={}), patch.object(CLI.PC.time, "monotonic", side_effect=range(0, 200, 9)), \
		     patch.object(CLI.PC.time, "sleep"), patch.object(CLI.PC, "process_row", return_value=None):
			spawn.return_value.pid = 70
			spawn.return_value.poll.return_value = None
			self.assertEqual(CLI.cmd_dashboard(["--port", "8115"]), 1)
			spawn.return_value.kill.assert_called_once()
			spawn.return_value.wait.assert_called_once()
			self.assertFalse((Path(CLI.__file__).parent / ".state" / "dashboard-8115.pid").exists())

	def test_recorded_dashboard(self):
		"""Reuse a matching dashboard and discard stale records without stopping unrelated owners."""
		state = Path(CLI.__file__).parent / ".state"
		state.mkdir(exist_ok=True)
		record = state / "dashboard-8101.pid"
		record.write_text("42")
		other = state / "dashboard-8100.pid"
		other.write_text("broken")
		self.addCleanup(other.unlink)
		meta = {"data": {"project_key": CLI.PC.folder_key(str(PROJECT))}}
		with patch.object(CLI, "_port_open", return_value=True), patch.object(CLI.PC, "pid_alive", return_value=True) as alive, \
		     patch.object(CLI.PC, "command_line_of", return_value="dashboard.py") as command, \
		     patch.object(CLI.PC, "terminate") as stop, patch.object(CLI.subprocess, "Popen") as spawn, \
		     patch.object(CLI.urllib.request, "urlopen", side_effect=lambda *a, **k: io.BytesIO(json.dumps(meta).encode())):
			self.assertEqual(CLI.cmd_dashboard([]), 0)
			self.assertIn("already running", self.out.getvalue())
			self.assertEqual(CLI.cmd_dashboard(["--port", "8101"]), 0)
			meta["data"]["project_key"] = "foreign"
			self.assertEqual(CLI.cmd_dashboard(["--port", "8101"]), 1)
			self.assertEqual(CLI.cmd_dashboard(["--stop", "--port", "8101"]), 1)
			self.assertTrue(record.exists())
			self.addCleanup(lambda: record.unlink(missing_ok=True))
			meta["data"]["project_key"] = CLI.PC.folder_key(str(PROJECT))
			for pid, live, cmd in ((42, True, "other.py"), (42, True, "/other/dashboard.py"),
			                       (42, None, D.__file__), (42, False, D.__file__), (-1, True, D.__file__)):
				record.write_text(str(pid))
				alive.return_value, command.return_value = live, cmd
				self.assertEqual(CLI.cmd_dashboard(["--stop", "--port", "8101"]), 1)
			stop.assert_not_called()
			spawn.assert_not_called()

	def test_start_stop(self):
		"""Accept a scoped child receipt, preserve a failed stop and refuse escalation after PID reuse."""
		row = dict(pid=72, start="birth")
		child = Mock(pid=72)
		child.poll.return_value = None
		path = str(Path(CLI.__file__).parent / ".state" / "dashboard-8102.pid")

		def launch(argv, env, **kwargs):
			"""Return the ready receipt in the unique handoff directory."""
			row["cmd"] = " ".join(argv)
			rec = dict(pid=72, role="dashboard", port=8102, generation=argv[-1], project=CLI.PC.folder_key(str(PROJECT)),
			           server_id="server", detached=True, lstart="birth")
			Path(env["SESSION_MASTER_REPLACEMENT_READY"]).write_text(json.dumps(rec))
			return child

		with patch.object(CLI, "_port_open", return_value=False), patch.object(CLI.subprocess, "Popen", side_effect=launch), \
		     patch.object(CLI.PC, "process_row", return_value=row), patch.object(CLI.PC, "pid_alive", return_value=True), \
		     patch.object(CLI, "_child_env", return_value={}), patch.object(CLI.ownership, "serving", return_value=True), \
		     patch.object(CLI.PC, "stop_process_wait", return_value=False) as stop:
			self.assertEqual(CLI.cmd_dashboard(["--port", "8102"]), 0)
			self.assertEqual(CLI.cmd_dashboard(["--stop"]), 1)
			self.assertTrue(CLI.ownership.read(path)["stopping"])
			verify = stop.call_args.kwargs["still_owned"]
			self.assertTrue(verify(72))
			row["start"] = "reused"
			self.assertFalse(verify(72))
			row["start"] = "birth"
			stop.return_value = True
			self.assertEqual(CLI.cmd_dashboard(["--stop"]), 0)
			self.assertEqual(CLI.cmd_dashboard(["--stop"]), 1)
			child.poll.return_value = 7
			self.assertEqual(CLI.cmd_dashboard([]), 1)
			self.assertIn("exited with status 7", self.out.getvalue())

	def test_dashboard_role(self):
		"""Dashboard snapshots, mismatched ports and other projects cannot authorize signals."""
		row = dict(pid=71, start="birth")
		rec = dict(pid=71, lstart="birth", role="dashboard", port=8118, generation="live", project=CLI.PC.folder_key(str(PROJECT)))
		with patch.object(CLI.PC, "process_row", return_value=row), patch.object(CLI.PC, "pid_alive", return_value=True):
			for args in ("--json", "--port 8128", "--once", "--generation other"):
				row["cmd"] = "python -I " + D.__file__ + " " + args
				self.assertEqual(CLI.ownership.state_of(rec, 8118, str(PROJECT), D.__file__), "unknown")
			row["cmd"] = "python -I " + D.__file__ + " --port 8118"
			self.assertEqual(CLI.ownership.state_of(rec, 8118, str(PROJECT), D.__file__), "alive")
			self.assertEqual(CLI.ownership.state_of(rec, 8118, str(STATE), D.__file__), "unknown")

	def test_restart_generation(self):
		"""A late replacement cannot publish or remove a newer listener, even on the same port and PID."""
		from smk.dashboard import ownership
		state = str(STATE)
		path = ownership.marker(state, 8181)
		current = dict(pid=72, generation="new", port=8181)
		ownership.publish(path, current)
		late = dict(current, generation="old", version="next", server_id="foreign", detached=True)

		def stale(*args, accept, **kwargs):
			"""Supply a receipt from another launch."""
			accept(Mock(pid=72), json.dumps(late))

		with patch.object(CLI.PC, "start_replacement", side_effect=stale), self.assertRaises(OSError):
			ownership.launch(["python", "-I", D.__file__], state, str(PROJECT), 8181, "next")
		self.assertFalse(ownership.clear(path, late))
		self.assertEqual(ownership.read(path), current)

	def test_bind_failures(self):
		"""An exhausted search and an occupied explicit port report a failure without waiting."""
		with patch.object(D, "_DashboardServer", side_effect=OSError("occupied")) as bind, \
		     patch.object(D, "_port_holder", return_value=""), patch.object(D, "PORT_SEARCH_COUNT", 2), \
		     patch.dict(os.environ, SESSION_MASTER_DASHBOARD_BIND_WAIT="0", SESSION_MASTER_DASHBOARD_START_PORT="8100"), patch.object(D, "time") as clock, \
		     contextlib.redirect_stderr(self.out):
			clock.time.return_value = 10
			for port in (None, 8100):
				with self.assertRaises(M.KitError) as result:
					D._bind_server(None, port)
				self.assertEqual(result.exception.code, 1)
				self.assertIn("no free port" if port is None else "port 8100", str(result.exception))
			self.assertEqual(bind.call_count, 3)
			self.assertEqual(self.out.getvalue(), "")
			clock.sleep.assert_not_called()

	def test_invalid_writes(self):
		"""Invalid identifiers, outcomes and overlong text never reach the CLI."""
		for qid, text in (("Q?", "ok"), ("Q0", "ok"), (1, " "), (1, "x" * 4001)):
			self.assertFalse(D._answer_question(qid, text)[0])
		for tid, outcome, text in (("T?", "done", ""), ("T0", "done", ""), (1, "bad", ""), (1, "done", "x" * 4001)):
			self.assertFalse(D._close_task(tid, outcome, text)[0])
		self.run_cmd.assert_not_called()

	def test_close_notifications(self):
		"""Only successful closes trigger a post, and a failed post does not undo a close."""
		for close, args, expected in ((D._close_question, ("Q3", "  a\n b "), "a b"), (D._close_task, ("T2",), "Closed from dashboard (done)")):
			with self.subTest(close=close.__name__):
				self.run_cmd.reset_mock()
				self.run_cmd.side_effect = [Mock(returncode=1, stderr="denied")]
				self.assertEqual(close(*args), (False, "denied"))
				self.assertEqual(self.run_cmd.call_count, 1)
				self.run_cmd.side_effect = [OSError("unavailable")]
				self.assertIn("unavailable", close(*args)[1])
				self.run_cmd.side_effect = [Mock(returncode=0, stdout="ok"), OSError("no inbox")]
				self.assertTrue(close(*args)[0])
				write, post = self.run_cmd.call_args_list[-2:]
				if close is D._close_question:
					self.assertEqual(json.loads(write.kwargs["input"]), ["close-prompt", 3, expected, None, None])
				else:
					self.assertEqual(write.args[0][-2:], ["--", expected])
				self.assertIn("post", post.args[0])

	def test_priority(self):
		"""An invalid priority defaults to medium, critical is capped and failed writes skip the inbox."""
		task = {"id": 8, "importance": "critical"}
		with patch.object(D, "_lookup_open_task", return_value=(task, None)) as lookup, patch.object(D, "TP", object()):
			self.assertTrue(D._prioritize_task(8)[1]["already_max"])
			self.run_cmd.assert_not_called()
			task["importance"] = "unknown"
			ok, result = D._prioritize_task(8)
			self.assertTrue(ok)
			self.assertEqual((result["prev_importance"], result["importance"], result["inbox_post"]), ("medium", "high", 23))
			self.assertIn("t-est", self.run_cmd.call_args_list[0].args[0])
			self.run_cmd.reset_mock()
			self.run_cmd.side_effect = [OSError("offline"), Mock(returncode=1, stderr="locked")]
			self.assertIn("offline", D._prioritize_task(8)[1]["error"])
			self.assertEqual(D._prioritize_task(8), (False, {"error": "locked"}))
			lookup.return_value = None, "closed"
			self.assertEqual(D._prioritize_task(8), (False, {"error": "closed"}))
			self.assertEqual(self.run_cmd.call_count, 2)

	def test_output_sources(self):
		"""Empty names avoid refresh and full names with a common prefix select distinct sources."""
		prefix = "x" * 48
		sources = {prefix + suffix: {"transcript": suffix, "status": "status"} for suffix in ("a", "b")}
		with patch.object(D, "_AGENT_SOURCES", sources), patch.object(D, "shared_snapshot", side_effect=lambda: sources.update(
			worker={"transcript": "transcript", "status": "status"})) as refresh, \
		     patch.object(D._metrics, "agent_output_tail", return_value={"lines": ["ok"]}) as tail:
			self.assertIsNone(D.agent_output(""))
			for suffix in ("a", "b"):
				self.assertEqual(D.agent_output(prefix + suffix)["name"], prefix + suffix)
				tail.assert_called_with(suffix, "status")
			refresh.assert_not_called()
			self.assertEqual(D.agent_output("worker")["lines"], ["ok"])
			self.assertEqual(D.agent_output("worker")["name"], "worker")
			refresh.assert_called_once()
			self.assertIsNone(D.agent_output("absent"))
			tail.assert_called_with("transcript", "status")

	def test_stats_refresh(self):
		"""A failed statistics refresh still respects the retry interval."""
		with patch.dict(os.environ, MASTER_NO_STATS="0"), patch.object(D, "_LAST_STATS_REFRESH", [0]), \
		     patch.object(D.time, "time", return_value=10000), patch.object(D.M, "run_stats", side_effect=OSError) as record:
			D._maybe_refresh_stats()
			D._maybe_refresh_stats()
			record.assert_called_once_with(["record"], quiet=True)


class ProviderNotices(unittest.TestCase):
	"""Verify local transcript interpretation and provider routing without any external CLI."""

	def test_quota_recovery(self):
		"""A real completion clears a weekly limit while a synthetic completion leaves it active."""
		folder = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "fixture"
		folder.mkdir(parents=True, exist_ok=True)
		log = folder / "history.jsonl"
		provider = M.P.provider("claude")
		now = 1704067200
		error = {"timestamp": "2024-01-01T00:00:00Z", "apiErrorParams": {"rate_limit_info": {
			"status": "rejected", "rateLimitType": "seven_day", "resetsAt": "2024-01-02T00:00:00Z"}},
			"message": {"content": [{"type": "text", "text": "Weekly"}, {"type": "tool_use"}, " limit "]}}
		reply = {"timestamp": "2024-01-01T00:01:00Z", "type": "assistant",
		         "message": {"model": "<synthetic>", "usage": {"output_tokens": 1}}}
		log.write_text("partial\n{broken\n" + json.dumps(error) + "\n" + json.dumps(reply) + "\n")
		os.utime(log, (now, now))
		q = provider.quota_offline(D.PQ, now + 120)
		self.assertEqual((q["window"], q["remaining_pct"], q["detail"]), ("weekly", 0, "Weekly limit"))
		self.assertEqual(q["windows"][0]["used_pct"], 100)
		reply["message"]["model"] = "fixture"
		with log.open("a") as stream:
			stream.write(json.dumps(reply) + "\n")
		os.utime(log, (now, now))
		self.assertEqual(provider.quota_offline(D.PQ, now + 120)["last_reset_at"], q["resets_at"])
		self.assertIsNone(provider.quota_offline(D.PQ, now + 8 * 86400))

	def test_routing(self):
		"""Filter exhausted providers and unavailable local models before emitting routing instructions."""
		settings = {"follow_master_only": False, "enabled_providers": ["claude", "gpt", "ollama", "gpt"],
		            "provider_rules": {"gpt": {"instructions": "review\n  changes"}}, "delegation_instructions": "keep  scope"}
		(STATE / "general-settings.json").write_text(json.dumps(settings))
		(STATE / "master.json").write_text('{"provider":"claude"}')
		quota = Mock()
		quota.rank_providers_by_quota.side_effect = lambda usable, quotas: usable
		quota.probe_all_providers.return_value = {"claude": {"status": "exhausted", "remaining_pct": 0, "window": "weekly"},
		                                          "gpt": {"status": "low", "remaining_pct": 12}}
		quota.resolve_thresholds.return_value = {}
		with patch.object(HOOK, "_FULL_CFG", {"general_settings": {"follow_master_only": True}}), \
		     patch.object(HOOK, "_load_provider_quota", return_value=quota), \
		     patch.object(HOOK.P, "local_models", return_value=(None, [])) as models:
			text = HOOK.provider_policy_notice()
			quota.set_cache_only.assert_called_once_with(True)
			self.assertEqual(quota.probe_all_providers.call_args.kwargs["providers"], ["claude", "gpt", "ollama"])
			for piece in ("QUOTA SKIP:", "claude (0% weekly left)", "QUOTA LOW WARNING: gpt", "LOCAL MODELS UNAVAILABLE: ollama",
			              "gpt -> instructions: review changes", "DELEGATION INSTRUCTIONS: keep scope"):
				self.assertIn(piece, text)
			models.return_value = (None, ["local-model"])
			quota.resolve_thresholds.return_value = {"skip_exhausted": False}
			text = HOOK.provider_policy_notice()
			self.assertNotIn("QUOTA SKIP:", text)
			self.assertIn("local-model", text)
			self.assertNotIn("LOCAL MODELS UNAVAILABLE", text)

	def test_tier_reminder_per_session_and_claim(self):
		"""The prompt entry point delivers the tier reminder once and evaluates live policy on each turn."""
		from smk.session import tier_notice
		with tempfile.TemporaryDirectory(dir=STATE) as folder:
			lock = Path(folder) / "master.json"
			with patch.object(HOOK, "STATE", folder), patch.object(HOOK, "provider_policy_notice") as policy:
				def prompt(sid, notice, **extra):
					"""Run a prompt with a changing policy line and capture its context."""
					policy.return_value = tier_notice.NOTICE + "\n" + notice
					payload = dict(session_id=sid, hook_event_name="UserPromptSubmit", **extra)
					out = io.StringIO()
					with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(out):
						HOOK.main()
					return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""

				self.assertIn(tier_notice.NOTICE, prompt("one", "QUOTA LOW WARNING: 15%"))
				self.assertEqual(prompt("one", "QUOTA LOW WARNING: 10%"), "QUOTA LOW WARNING: 10%")
				lock.write_text(json.dumps({"name": "master", "session_id": "one", "fence_token": 1}))
				self.assertIn(tier_notice.NOTICE, prompt("one", "PROVIDER ROUTING: review"))
				self.assertEqual(prompt("one", "PROVIDER ROUTING: test"), "PROVIDER ROUTING: test")
				self.assertIn(tier_notice.NOTICE, prompt("two", "DELEGATION INSTRUCTIONS: keep scope"))
				self.assertEqual(prompt("two", "DELEGATION INSTRUCTIONS: update scope"), "DELEGATION INSTRUCTIONS: update scope")
				self.assertEqual(prompt("new", "QUOTA LOW WARNING: 5%", agent_id="sub"), "")
				self.assertIn(tier_notice.NOTICE, prompt("new", "PROVIDER ROUTING: review"))
				lock.write_text(json.dumps({"name": "master", "session_id": "one", "fence_token": 2}))
				self.assertEqual(prompt("two", "PROVIDER ROUTING: test"), "PROVIDER ROUTING: test")
				self.assertIn(tier_notice.NOTICE, prompt("one", "PROVIDER ROUTING: test"))
				self.assertIn(tier_notice.NOTICE, prompt(None, "PROVIDER ROUTING: review", codex_session_id="codex"))
				self.assertEqual(prompt(None, "PROVIDER ROUTING: test", codex_session_id="codex"), "PROVIDER ROUTING: test")

	def test_tier_reminder_context_start(self):
		"""A compacted or cleared context resets only its own delivery, while a resume retains it."""
		from smk.hooks import session_start
		from smk.session import tier_notice
		with tempfile.TemporaryDirectory(dir=STATE) as folder, patch.object(session_start.home, "STATE", folder), \
		     patch.object(session_start.home, "PROJECTS", None), patch.object(session_start, "resume_master", return_value=None), \
		     patch.object(session_start.inbox, "recover_archive"), patch.object(session_start.loader, "plugin_hook_event"), \
		     patch.object(session_start.common, "compaction_reinject_text"), patch.object(session_start.common, "_context_hook"), \
		     patch.object(session_start, "_submod", return_value=Mock()):
			self.assertTrue(tier_notice.first_notice(folder, "other"))
			self.assertTrue(tier_notice.first_notice(folder, "session"))
			for source, due in (("resume", False), ("compact", True), ("clear", True)):
				with self.subTest(source=source):
					payload = {"session_id": "session", "hook_event_name": "SessionStart", "source": source}
					with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
						self.assertEqual(session_start.session_hook(), 0)
					self.assertEqual(tier_notice.first_notice(folder, "session"), due)
					self.assertFalse(tier_notice.first_notice(folder, "other"))

	def test_tier_reminder_sweep(self):
		"""The hooks maintenance part previews and removes expired entries, retaining active sessions."""
		from smk.session import tier_notice
		from smk.upkeep import maintenance
		with tempfile.TemporaryDirectory(dir=STATE) as folder, patch.object(maintenance, "M", M), \
		     patch.object(M, "STATE", folder), patch.object(maintenance, "hook_warning", return_value=None):
			now = 1704067200
			path = Path(folder) / tier_notice.STATE_FILE
			records = {"old": {"fence": 1, "seen": now - 40 * 86400}, "active": {"fence": 2, "seen": now - 60}}
			path.write_text(json.dumps(records))
			self.assertIn("would remove 1 old tier reminder record(s)", maintenance.part_hooks({"state_days": 30}, True, now)[0])
			self.assertEqual(json.loads(path.read_text()), records)
			self.assertIn("removed 1 old tier reminder record(s)", maintenance.part_hooks({"state_days": 30}, False, now)[0])
			self.assertEqual(json.loads(path.read_text()), {"active": records["active"]})

	def test_read_guard(self):
		"""Reading a kit module twice changes the advice from a first-read tip to a repeat warning."""
		payload = {"tool_name": "Read", "session_id": "one", "tool_input": {"file_path": "session-master-kit/master.py"}}
		with patch.object(GUARD, "THRESHOLD", 2), patch.object(GUARD, "_emit_nudge") as emit, \
		     patch.object(GUARD.P, "normalize_hook_payload", return_value=("claude", payload)):
			for expected in ("TOKEN TIP", "REREAD GUARD"):
				with patch.object(sys, "stdin", io.StringIO("{}")):
					GUARD.main()
				self.assertIn(expected, emit.call_args.args[3])
		self.assertEqual(GUARD._count_lines_capped(STATE / "missing", 5), 0)


class StateCommands(unittest.TestCase):
	"""Exercise the queue, watcher and installation decisions with simulated process state."""

	def test_reindex_cooldown(self):
		"""Index text and code independently, allowing the next edit at the cooldown boundary."""
		with patch.dict(M.CONFIG, auto_reindex={"cooldown_seconds": 10}), patch.object(M.subprocess, "Popen") as spawn, \
		     patch.object(M.time, "time", return_value=100) as clock:
			M._maybe_auto_reindex("Read", {"file_path": "guide.md"})
			M._maybe_auto_reindex("Edit", {})
			M._maybe_auto_reindex("Write", {"Path": "guide.MD"})
			M._maybe_auto_reindex("Edit", {"file_path": "other.txt"})
			M._maybe_auto_reindex("Write", {"file_path": "script.py"})
			clock.return_value += 10
			M._maybe_auto_reindex("Edit", {"file_path": "other.txt"})
			self.assertEqual([Path(c.args[0][2]).name for c in spawn.call_args_list],
			                 ["doc-search.py", "code-search.py", "doc-search.py"])

	def test_after_demo_queue(self):
		"""Skip a previously started entry, run the next command once and record its exit code."""
		queue = [{"id": 1, "cmd": "old", "started": "earlier", "pid": 42}, {"id": 2, "cmd": "new"}]
		M._write_json(M.AFTER_Q, queue)
		with patch.object(M, "proc_start_time", return_value="start"), patch.object(M, "proc_alive", side_effect=[True, False]), \
		     patch.object(M, "busy_matches", side_effect=[False, True, False, False]), patch.object(M.time, "sleep") as pause, \
		     patch.object(M, "run_shell", return_value=3) as run, patch.object(M, "plugin_event") as event:
			M.after_demo_watch()
			self.assertEqual(pause.call_count, 4)
			run.assert_called_once()
			self.assertEqual(run.call_args.args[:2], ("new", M.REPO))
			self.assertEqual(M._read_json(M.AFTER_Q, None), [])
			unknown, record = map(json.loads, Path(M.AFTER_DONE).read_text().splitlines())
			self.assertEqual((unknown["id"], unknown["rc"], unknown["outcome"]), (1, None, "uncertain"))
			self.assertEqual((record["id"], record["rc"]), (2, 3))
			self.assertEqual(event.call_args.kwargs["id"], 2)

	def test_clear_while_waiting(self):
		"""Both wait modes re-read the queue while the blocker is still present."""
		for pid in (None, 42):
			M._write_json(M.AFTER_Q, [dict(id=4, pid=pid, cmd="old")])
			with patch.object(M, "proc_start_time", return_value="start"), patch.object(M, "proc_alive", return_value=True), \
			     patch.object(M, "busy_matches", return_value=True), patch.object(M, "run_shell") as run, \
			     patch.object(M.time, "sleep") as pause:
				def clear(_):
					"""Clear the queue during the first wait and fail on a second wait."""
					if pause.call_count > 1:
						self.fail("wait continued after clear")
					M.after_demo_clear()
				pause.side_effect = clear
				M.after_demo_watch()
				run.assert_not_called()
				self.assertEqual(pause.call_count, 1)

	def test_command_timeout(self):
		"""Persist uncertain execution and skip replay even if the queue write was interrupted."""
		import subprocess
		from smk.agents import demos
		entry = dict(id=6, cmd="sample")
		M._write_json(M.AFTER_Q, [entry])
		with patch.object(M, "AFTER_DONE", str(STATE / "timeout.jsonl")), patch.dict(M.TOOLING, after_demo_timeout_seconds=7), \
		     patch.object(M, "proc_start_time", return_value="start"), patch.object(M, "busy_matches", return_value=False), \
		     patch.object(M.time, "sleep"), patch.object(M, "plugin_event"), \
		     patch.object(M, "run_shell", side_effect=subprocess.TimeoutExpired("sample", 7)) as run:
			M.after_demo_watch()
			self.assertEqual(run.call_args.kwargs["timeout"], 7)
			M._write_json(M.AFTER_Q, [dict(entry, started="then")])
			M.after_demo_clear()
			self.assertTrue(M._read_json(M.AFTER_Q, []))
			M.after_demo_watch()
			run.assert_called_once()
			row = json.loads(Path(M.AFTER_DONE).read_text())
			self.assertEqual((row["rc"], row["outcome"], row["reason"]), (124, "uncertain", "command timeout"))
			self.assertEqual(M._read_json(M.AFTER_Q, None), [])
			for bad in (0, -1, True, "1", float("inf"), float("nan")):
				with patch.dict(demos.home.TOOLING, after_demo_timeout_seconds=bad), self.assertRaises(demos.KitError):
					demos.after_demo_watch()

	def test_stop_waiting(self):
		"""Stop safely at a busy guard without abandoning or starting a queued command."""
		from smk.agents import demos
		q = [dict(id=7, cmd="sample")]
		M._write_json(M.AFTER_Q, q)
		with patch.object(M, "proc_start_time", return_value="start"), patch.object(M, "run_shell") as run, \
		     patch.object(demos.PC, "lock_ex", return_value=False), patch.object(demos.PC, "stop_requests") as requests:
			requests.return_value.__enter__.return_value.side_effect = [None, None, demos.PC.StopRequested(15)]
			M.after_demo_watch()
			run.assert_not_called()
			self.assertEqual(M._read_json(M.AFTER_Q, None), q)
		M._write_json(M.AFTER_Q, [])

	def test_stale_foreground(self):
		"""Refuse uncertain ownership, recover a dead launch and deduplicate a torn history commit."""
		runner = M._submod("agent_run")
		entry = dict(kind="agent", agent="stale", run_id="first", agent_run={"provider": "gpt"},
		             launcher_pid=44, launcher_lstart="then", worker_pid=45, worker_lstart="old")
		history = STATE / "agent-runs.jsonl"
		with patch.object(runner.processes, "identity_state") as identity, patch.object(M.PC, "group_gone") as gone, \
		     patch.object(M.PC, "kill_tree") as kill:
			M.write_procs([entry])
			for states in (["alive"], ["unknown"], ["dead", "alive"], ["dead", "unknown"], ["dead", "dead"]):
				identity.side_effect = states
				gone.return_value = False
				with self.assertRaises(ValueError):
					runner._recover("stale")
				self.assertEqual(M.read_procs(), [entry])
			kill.assert_not_called()
			gone.return_value = True
			identity.side_effect = ["dead", "dead"]
			runner._recover("stale")
			saved = M.read_procs()[0]
			self.assertIsNone(saved["launcher_pid"])
			self.assertTrue(saved["worker_exit"])
			receipt = json.loads(history.read_text())
			self.assertEqual(receipt["status"], "INTERRUPTED")
			M.write_procs([dict(saved, pending_history=receipt)])
			runner._recover("stale")
			self.assertEqual(json.loads(history.read_text()), receipt)
			self.assertIsNone(M.read_procs()[0]["pending_history"])

	def test_watcher_restart(self):
		"""Restart a confirmed stuck watcher, but leave an unverifiable pid alone."""
		mod = M._submod("maintenance_indexes")
		rec = dict(pid=45, stopped=False, every=12, generation="gen", lstart="start", project=M.PC.folder_key(M.PROJECT), role="index-watch")
		(STATE / "rag-index-watch.json").write_text(json.dumps(rec))
		with patch.object(M, "_loaded_plugins", return_value=[]), patch.object(mod, "_round_age", return_value=10**6), \
		     patch.object(M.P.PC, "pid_alive", return_value=True), patch.object(M.P.PC, "process_row", return_value=dict(pid=45, start="start", cmd="")) as cmd, \
		     patch.object(mod.subprocess, "run", return_value=Mock(stdout="started pid 61")) as run:
			self.assertIn("cannot be confirmed", mod.check_watcher(False)[1][0])
			run.assert_not_called()
			cmd.return_value["cmd"] = "python -I " + str(Path(M.KIT_DIR) / "index-watch.py") + " run"
			self.assertIn("started the index watcher", mod.check_watcher(False)[0][0])
			self.assertEqual([c.args[0][3:] for c in run.call_args_list], [["start", "--automatic", "--every", "12", "--replace-generation", "gen"]])
			run.side_effect = OSError("missing executable")
			self.assertIn("missing executable", mod.check_watcher(False)[1][0])

	def test_shared_pid(self):
		"""Refreshing an ordinary process must preserve all agent siblings."""
		from smk.agents import registry
		rows = [dict(kind="agent", pid=44, lstart="start", agent=job) for job in ("a", "b")]
		with patch.object(registry.running, "read_procs", return_value=rows + [dict(pid=44, lstart="start")]), \
		     patch.object(registry.running, "write_procs") as write, patch.object(registry.processes, "proc_alive", return_value=True), \
		     patch.object(registry.processes, "proc_row", return_value=dict(pid=44, cmd="worker", start="start")):
			registry.proc_add("owner", 44, "monitor", detached=True)
		self.assertEqual(write.call_args.args[0][:-1], rows)

	def test_external_registration(self):
		"""A launch and a later link preserve the run, worker and observed model. Reject late callbacks."""
		from smk.agents import registry
		from smk.cli import agent_commands
		from smk.base.errors import KitError
		args = ["--from", "owner", "job", "work", "--status", "docs/agent-status/job.md", "--no-work-dir"]
		with patch.object(registry.processes, "session_pid", return_value=45), patch.object(registry.processes, "proc_start_time", return_value="parent"), \
		     patch.object(CLI.PC, "process_row", return_value=dict(pid=72, start="birth", cmd="worker")), \
		     patch.object(CLI.PC, "pid_alive", return_value=True), patch.object(agent_commands.overview, "load_warnings"):
			agent_commands.cmd_agent_add("agent-add", args + ["--run-id", "launch-1", "--worker-pid", "72", "--worker-start", "birth",
			                                                   "--provider", "gpt", "--model", "observed", "--effort", "high"])
			agent_commands.cmd_agent_add("agent-add", args + ["--task", "5"])
			row = next(e for e in registry.running.read_procs() if e.get("agent") == "job")
			self.assertEqual(row["run_id"], "launch-1")
			self.assertEqual((row["worker_pid"], row["worker_lstart"], row["observed_model"], row["observed_effort"]), (72, "birth", "observed", "high"))
			self.assertEqual(row["tasks"], [5])
			with self.assertRaises(KitError):
				registry.agent_add("owner", "second", "worker", "docs/agent-status/second.md", me=45, tasks=[5],
				                   run_id="other", worker_pid=72, worker_start="birth")
			with self.assertRaises(KitError):
				agent_commands.cmd_agent_add("agent-add", args + ["--run-id", "late", "--model", "wrong"])
			with self.assertRaises(KitError):
				agent_commands.cmd_agent_done("agent-done", ["job", "--run-id", "late"])
			self.assertEqual(next(e for e in registry.running.read_procs() if e.get("agent") == "job"), row)

	def test_external_recovery(self):
		"""A crash before replacement leaves recoverable evidence, without free text or automatic closure."""
		from smk.agents import external, registry
		row = dict(pid=88, start="start", cmd="worker")
		with patch.object(registry.processes, "proc_start_time", return_value="parent"), \
		     patch.object(CLI.PC, "process_row", return_value=row), patch.object(CLI.PC, "pid_alive", return_value=True):
			with patch.object(registry.running, "write_procs", side_effect=OSError), self.assertRaises(OSError):
				registry.agent_add("owner", "recover", "private prompt", "docs/agent-status/recover.md", me=50, tasks=[5],
				                   run_id="run", worker_pid=88, worker_start="start", model="observed", devices=["lab"])
			receipt, = (STATE / "external-launches").glob("*.json")
			self.assertNotIn("private prompt", receipt.read_text())
			self.assertEqual(len(external.recover(True)[0]), 1)
			self.assertTrue(receipt.exists())
			self.assertEqual(len(external.recover(False)[0]), 1)
			self.assertEqual(external.recover(False), ([], []))
			entry, = [r for r in registry.running.read_procs() if r.get("agent") == "recover"]
			self.assertEqual((entry["run_id"], entry["observed_model"], entry["tasks"]), ("run", "observed", [5]))
			self.assertEqual(entry["manual_devices"], ["lab"])
			row["start"] = "reused"
			self.assertEqual(registry.agent_state(entry), "STOPPED")
			self.assertNotIn("done", entry)

	def test_external_conflict(self):
		"""Never restore over another run or attach a worker with an incorrect start token."""
		from smk.agents import external, registry
		from smk.base.errors import KitError
		args = ("owner", "conflict", "worker", "docs/agent-status/conflict.md")
		with patch.object(registry.processes, "proc_start_time", return_value="parent"), \
		     patch.object(CLI.PC, "process_row", return_value=dict(pid=89, start="birth")), patch.object(CLI.PC, "pid_alive", return_value=True):
			with self.assertRaises(KitError):
				registry.agent_add(*args, me=50, tasks=[5], run_id="old", worker_pid=89, worker_start="wrong")
			with patch.object(registry.running, "write_procs", side_effect=OSError), self.assertRaises(OSError):
				registry.agent_add(*args, me=50, tasks=[5], run_id="old", worker_pid=89, worker_start="birth")
			registry.agent_add(*args, me=50, tasks=[5], fresh=True)
			before = registry.running.read_procs()
			self.assertEqual(len(external.recover(False)[1]), 1)
			self.assertEqual(external.recover(False), ([], []))
			self.assertEqual(registry.running.read_procs(), before)
			for path in (STATE / "external-launches").glob("*.json"):
				path.unlink()

	def test_queue_order(self):
		"""Skip dead owners and honor a quiet ticket ahead of the caller even with spare slots."""
		mod = M._submod("machine_runs")
		ticket = {"id": 4, "pid": 4, "quiet": False, "project": "here", "state": "here"}
		quiet = dict(ticket, id=2, pid=2, quiet=True)
		state = {"slots": [dict(ticket, id=1, pid=1, cmd_pid=3)], "queue": [quiet, ticket, dict(ticket, id=5, pid=5)]}
		with patch.object(mod, "_gone", side_effect=lambda pid, *a: pid in (1, 3)):
			self.assertEqual(mod._look(state, ticket, 2, True), ([], [quiet], False))
			quiet["quiet"] = False
			self.assertEqual(mod._look(state, ticket, 2, True), ([], [quiet], True))

	def test_session_processes(self):
		"""Exclude MCP servers and report only detached jobs matching the requested name."""
		rows = [{"pid": 10, "ppid": 1, "cmd": "session"}, {"pid": 11, "ppid": 10, "cmd": "python tools-mcp.py"},
		        {"pid": 12, "ppid": 1, "cmd": "python worker.py"}]
		out = io.StringIO()
		with patch.object(PROCS.M, "proc_rows", return_value=rows), patch.object(PROCS.M.PC, "is_orphan", side_effect=lambda r, _: r["pid"] == 12), \
		     patch.object(PROCS, "env_text", return_value="job-a"), patch.object(PROCS.M.PC, "names_path", return_value=True), \
		     patch.object(PROCS.os, "getpid", return_value=20), contextlib.redirect_stdout(out):
			self.assertEqual(PROCS.main(["invalid"]), 2)
			self.assertEqual(PROCS.main(["10", "job-b"]), 0)
			self.assertEqual(PROCS.main(["10", "job-a"]), 1)
			self.assertIn("DETACHED  12", out.getvalue())
			self.assertNotIn("CHILD", out.getvalue())

	def test_install_restart_advice(self):
		"""A known self-restarting dashboard gets different install guidance from an unknown version."""
		mod = M._submod("installer")
		cli = Mock()
		cli._running_dashboard.return_value = (8080, 42)
		with patch.object(mod, "_target_states", return_value=[str(STATE)]), patch.object(mod._KL, "load", return_value=cli), \
		     patch.object(CLI.urllib.request, "urlopen", side_effect=[io.BytesIO(b'{"data":{"kit_version":"99.0.0"}}'), OSError()]):
			for message in ("restarts itself", "keeps the old code"):
				with contextlib.redirect_stdout(io.StringIO()) as out:
					mod.running_processes(str(PROJECT))
				self.assertIn(message, out.getvalue())


if __name__ == "__main__":
	unittest.main()
