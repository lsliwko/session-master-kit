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
			self.assertFalse(record.exists())
			meta["data"]["project_key"] = CLI.PC.folder_key(str(PROJECT))
			for pid, live, cmd in ((42, True, "other.py"), (42, True, "/other/dashboard.py"),
			                       (42, None, D.__file__), (42, False, D.__file__), (-1, True, D.__file__)):
				record.write_text(str(pid))
				alive.return_value, command.return_value = live, cmd
				self.assertEqual(CLI.cmd_dashboard(["--stop", "--port", "8101"]), 1)
			stop.assert_not_called()
			spawn.assert_not_called()

	def test_start_stop(self):
		"""A detached start records its pid, and a failed launch reports the child exit code."""
		with patch.object(CLI, "_port_open", side_effect=[False, True]), patch.object(CLI.subprocess, "Popen") as spawn, \
		     patch.object(CLI, "time") as clock, patch.object(CLI, "_child_env", return_value={}):
			clock.time.return_value = 10
			spawn.return_value.pid = 72
			spawn.return_value.poll.return_value = None
			self.assertEqual(CLI.cmd_dashboard(["--port", "8102"]), 0)
			self.assertEqual(spawn.call_args.args[0][-2:], ["--port", "8102"])
			with patch.object(CLI.PC, "terminate") as stop, patch.object(CLI.PC, "pid_alive", return_value=True), \
			     patch.object(CLI.PC, "command_line_of", return_value=spawn.call_args.args[0][2]), patch.object(CLI, "_port_open", return_value=False):
				self.assertEqual(CLI.cmd_dashboard(["--stop"]), 0)
				stop.assert_called_once_with(72)
				self.assertEqual(CLI.cmd_dashboard(["--stop"]), 1)
			spawn.return_value.returncode = 7
			spawn.return_value.poll.return_value = 7
			self.assertEqual(CLI.cmd_dashboard([]), 1)
			self.assertIn("exited with code 7", self.out.getvalue())
			clock.sleep.assert_not_called()

	def test_bind_failures(self):
		"""An exhausted search and an occupied explicit port report a failure without waiting."""
		with patch.object(D, "_DashboardServer", side_effect=OSError("occupied")) as bind, \
		     patch.object(D, "_port_holder", return_value=""), patch.object(D, "PORT_SEARCH_COUNT", 2), \
		     patch.dict(os.environ, SESSION_MASTER_DASHBOARD_BIND_WAIT="0"), patch.object(D, "time") as clock, \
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
			self.assertEqual(pause.call_count, 5)
			run.assert_called_once()
			self.assertEqual(run.call_args.args[:2], ("new", M.REPO))
			self.assertEqual(M._read_json(M.AFTER_Q, None), [])
			record = json.loads(Path(M.AFTER_DONE).read_text())
			self.assertEqual((record["id"], record["rc"]), (2, 3))
			self.assertEqual(event.call_args.kwargs["id"], 2)

	def test_watcher_restart(self):
		"""Restart a confirmed stuck watcher, but leave an unverifiable pid alone."""
		mod = M._submod("maintenance_indexes")
		(STATE / "rag-index-watch.json").write_text('{"stopped":false,"pid":45,"every":12}')
		with patch.object(M, "_loaded_plugins", return_value=[]), patch.object(mod, "_round_age", return_value=10**6), \
		     patch.object(M.P.PC, "pid_alive", return_value=True), patch.object(M.P.PC, "command_line_of", return_value="") as cmd, \
		     patch.object(mod.subprocess, "run", return_value=Mock(stdout="started pid 61")) as run:
			self.assertIn("cannot be confirmed", mod.check_watcher(False)[1][0])
			run.assert_not_called()
			cmd.return_value = str(Path(M.KIT_DIR) / "index-watch.py") + " run"
			self.assertIn("started the index watcher", mod.check_watcher(False)[0][0])
			self.assertEqual([c.args[0][3:] for c in run.call_args_list], [["stop", "--restart"], ["start", "--every", "12"]])
			run.side_effect = OSError("missing executable")
			self.assertIn("missing executable", mod.check_watcher(False)[1][0])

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
