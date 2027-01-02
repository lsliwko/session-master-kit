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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
import ledger_fixture as lf
sys.path.pop(0)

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
	                 MASTER_LEDGER_FILE=str(PROJECT / "ledger.jsonl"),
	                 SESSION_MASTER_DIR=str(STATE), CLAUDE_MASTER_DIR=str(STATE), CLAUDE_CONFIG_DIR=str(PROJECT / "config"),
	                 MASTER_NO_PLUGINS="1", MASTER_NO_CAFFEINE="1", SMK_QUOTA_CACHE_ONLY="1", REREAD_GUARD_OFF="0")
	env.start()
	unittest.addModuleCleanup(env.stop)
	lf.append(PROJECT / "ledger.jsonl", dict(kind="t", event="add", id=5, title="work"))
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
		def unguarded(cli, argv, state, project, port, env, log):
			"""Start the server without its guard (test-kit-server-guard.py covers the guard)."""
			return CLI.ownership.launch(argv, state, project, port, timeout=15, env=env), ""
		guard = patch.object(CLI.server_guard, "launch", unguarded)
		guard.start()
		self.addCleanup(guard.stop)
		self.out = io.StringIO()
		redirect = contextlib.redirect_stdout(self.out)
		redirect.__enter__()
		self.addCleanup(redirect.__exit__, None, None, None)
		from smk.dashboard import actions_questions
		for target, name, value in ((D, "_master_env", Mock(return_value=({}, {}))), (D.subprocess, "run", Mock()),
		                            (actions_questions, "_run_writer", lambda argv, payload, env, ticket: D.subprocess.run(argv, input=payload))):
			p = patch.object(target, name, value)
			p.start()
			self.addCleanup(p.stop)
		self.run_cmd = D.subprocess.run
		self.run_cmd.return_value = Mock(returncode=0, stdout="posted #23", stderr="")

	def test_unconfirmed_stop(self):
		"""Even a matching command cannot authorize a stop with a missing birth token."""
		path = Path(tkit.kit_state(Path(CLI.__file__).parent)) / "dashboard-8114.pid"
		path.parent.mkdir(parents=True, exist_ok=True)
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
			self.assertFalse((Path(tkit.kit_state(Path(CLI.__file__).parent)) / "dashboard-8115.pid").exists())

	def test_recorded_dashboard(self):
		"""Reuse a matching dashboard and discard stale records without stopping unrelated owners."""
		state = Path(tkit.kit_state(Path(CLI.__file__).parent))
		state.mkdir(parents=True, exist_ok=True)
		record = state / "dashboard-8101.pid"
		record.write_text("42")
		other = state / "dashboard-8100.pid"
		other.write_text("broken")
		self.addCleanup(other.unlink)
		meta = {"data": {"project_key": CLI.PC.folder_key(str(PROJECT))}}
		with patch.object(CLI, "_port_open", return_value=True), patch.object(CLI.PC, "pid_alive", return_value=True) as alive, \
		     patch.object(CLI.PC, "command_line_of", return_value="dashboard.py") as command, \
		     patch.object(CLI.PC, "terminate") as stop, patch.object(CLI.subprocess, "Popen") as spawn, \
		     patch.object(CLI.urllib.request.OpenerDirector, "open", side_effect=lambda *a, **k: io.BytesIO(json.dumps(meta).encode())):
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
		path = str(Path(tkit.kit_state(Path(CLI.__file__).parent)) / "dashboard-8102.pid")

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
			clock.time.return_value = clock.monotonic.return_value = 10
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
		def save_then_fail_post(cmd, **kwargs):
			"""Acknowledge the question with the writer's ticket before simulating an inbox failure."""
			if "post" in cmd:
				raise OSError("no inbox")
			receipt = f"\n{json.loads(kwargs['input'])[0]}:3\n" if "input" in kwargs else ""
			return Mock(returncode=0, stdout="ok", stderr=receipt)

		for close, args, expected in ((D._close_question, ("Q3", "  a\n b "), "a b"), (D._close_task, ("T2",), "Closed from dashboard (done)")):
			with self.subTest(close=close.__name__):
				self.run_cmd.reset_mock()
				self.run_cmd.side_effect = [Mock(returncode=1, stderr="denied")]
				self.assertEqual(close(*args), (False, "denied"))
				self.assertEqual(self.run_cmd.call_count, 1)
				self.run_cmd.side_effect = [OSError("unavailable")]
				self.assertIn("unavailable", close(*args)[1])
				self.run_cmd.side_effect = save_then_fail_post
				self.assertTrue(close(*args)[0])
				write, post = self.run_cmd.call_args_list[-2:]
				if close is D._close_question:
					ticket, *payload = json.loads(write.kwargs["input"])
					self.assertRegex(ticket, r"^[0-9a-f]{32}$")
					self.assertEqual(payload, ["close-prompt", 3, expected, None, None])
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
		with patch.object(D, "_AGENT_SOURCES", sources), patch.object(D, "shared_snapshot", side_effect=lambda **_: sources.update(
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
		self.addCleanup((STATE / "master.json").unlink)
		(STATE / "master.json").write_text('{"provider":"claude"}')
		quota = Mock()
		quota.rank_providers_by_quota.side_effect = lambda usable, quotas: usable
		quota.probe_all_providers.return_value = {"claude": {"status": "exhausted", "remaining_pct": 0, "window": "weekly"},
		                                          "gpt": {"status": "low", "remaining_pct": 12}}
		quota.resolve_thresholds.return_value = {"warn_below_pct": 5.0, "block_below_pct": 2.0}
		with patch.object(HOOK, "_FULL_CFG", {"general_settings": {"follow_master_only": True}}), \
		     patch.object(HOOK, "_load_provider_quota", return_value=quota), \
		     patch.object(HOOK.P, "local_models", return_value=("empty", [])) as models:
			text = HOOK.provider_policy_notice()
			quota.set_cache_only.assert_called_once_with(True)
			self.assertEqual(quota.probe_all_providers.call_args.kwargs["providers"], ["claude", "gpt", "ollama"])
			for piece in ("QUOTA SKIP:", "claude (0% weekly left)", "QUOTA LOW WARNING: gpt", "LOCAL MODELS UNAVAILABLE: ollama",
			              "gpt -> instructions: review changes", "DELEGATION INSTRUCTIONS: keep scope"):
				self.assertIn(piece, text)
			self.assertNotIn("LOCAL MODELS UNKNOWN", text)
			for status in ("unavailable", "timeout"):
				with self.subTest(status=status):
					models.return_value = (status, [])
					text = HOOK.provider_policy_notice()
					self.assertIn("LOCAL MODELS UNKNOWN: ollama did not answer", text)
					self.assertNotIn("LOCAL MODELS UNAVAILABLE", text)
					self.assertNotIn("ollama (", text)
			models.return_value = ("available", ["local-model"])
			quota.resolve_thresholds.return_value = {"warn_below_pct": 5.0, "block_below_pct": 2.0, "skip_exhausted": False}
			text = HOOK.provider_policy_notice()
			self.assertNotIn("QUOTA SKIP:", text)
			self.assertIn("local-model", text)
			self.assertNotIn("LOCAL MODELS UNAVAILABLE", text)

	def test_slow_local_server_still_counts(self):
		"""A loopback model server that takes 0.8 s to answer (a busy machine) lists its models; no UNKNOWN line."""
		import io
		import socket
		import urllib.request

		def slow(req, timeout=None):
			"""Answer /api/tags with one model, or time out like a server that needs 0.8 s when the caller waits less."""
			if timeout is None or timeout < 0.8:
				raise socket.timeout("timed out")
			resp = io.BytesIO(json.dumps({"models": [{"name": "slow-model:7b"}]}).encode())
			resp.status = 200
			return resp

		(STATE / "general-settings.json").write_text(json.dumps({"follow_master_only": False, "enabled_providers": ["claude", "ollama"]}))
		self.addCleanup((STATE / "master.json").unlink)
		(STATE / "master.json").write_text('{"provider":"claude"}')
		quota = Mock()
		quota.rank_providers_by_quota.side_effect = lambda usable, quotas: usable
		quota.probe_all_providers.return_value = {}
		quota.resolve_thresholds.return_value = {"warn_below_pct": 5.0, "block_below_pct": 2.0}
		env = {k: v for k, v in os.environ.items() if k != "SESSION_MASTER_OLLAMA_MODELS"}
		env["SESSION_MASTER_OLLAMA_HOST"] = "http://127.0.0.1:11434"
		with patch.dict(os.environ, env, clear=True), patch.object(HOOK, "_load_provider_quota", return_value=quota), \
		     patch.object(urllib.request, "urlopen", side_effect=slow):
			text = HOOK.provider_policy_notice()
		self.assertNotIn("LOCAL MODELS UNKNOWN", text)
		self.assertIn("slow-model:7b", text)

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

				low = "QUOTA LOW WARNING: codex (%d%% 5h left) (warn threshold <= 20%%)"
				self.assertIn(tier_notice.NOTICE, prompt("one", low % 15))
				self.assertEqual(prompt("one", low % 10), "")	# only a percentage moved: no meaningful change
				self.assertEqual(prompt("one", low % 10), "")
				self.assertEqual(prompt("one", "QUOTA SKIP: avoid delegating to exhausted provider(s): codex (2% 5h left)"),
				                 "PROVIDER UPDATE: QUOTA LOW WARNING cleared | QUOTA SKIP: avoid delegating to exhausted provider(s): codex (2% 5h left)")
				lock.write_text(json.dumps({"name": "master", "session_id": "one", "fence_token": 1}))
				self.assertIn(tier_notice.NOTICE, prompt("one", "PROVIDER ROUTING: review"))
				self.assertEqual(prompt("one", "PROVIDER ROUTING: test"), "PROVIDER UPDATE: PROVIDER ROUTING: test")
				self.assertIn(tier_notice.NOTICE, prompt("two", "DELEGATION INSTRUCTIONS: keep scope"))
				self.assertEqual(prompt("two", "DELEGATION INSTRUCTIONS: update scope"), "PROVIDER UPDATE: DELEGATION INSTRUCTIONS: update scope")
				self.assertEqual(prompt("new", "QUOTA LOW WARNING: 5%", agent_id="sub"), "")
				self.assertIn(tier_notice.NOTICE, prompt("new", "PROVIDER ROUTING: review"))
				lock.write_text(json.dumps({"name": "master", "session_id": "one", "fence_token": 2}))
				self.assertEqual(prompt("two", "PROVIDER ROUTING: test"),
				                 "PROVIDER UPDATE: DELEGATION INSTRUCTIONS cleared | PROVIDER ROUTING: test")
				self.assertIn(tier_notice.NOTICE, prompt("one", "PROVIDER ROUTING: test"))
				self.assertIn(tier_notice.NOTICE, prompt(None, "PROVIDER ROUTING: review", codex_session_id="codex"))
				self.assertEqual(prompt(None, "PROVIDER ROUTING: test", codex_session_id="codex"), "PROVIDER UPDATE: PROVIDER ROUTING: test")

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


class CompletionRuns(unittest.TestCase):
	"""Exercise same-name replacements at deterministic points during completion."""

	def setUp(self):
		"""Isolate the registries and replace process lookups and plugin dispatch."""
		from smk.agents import registry, results
		from smk.session import file_locks, running
		self.stack = contextlib.ExitStack()
		self.addCleanup(self.stack.close)
		enter = self.stack.enter_context
		tmp = Path(enter(tempfile.TemporaryDirectory(dir=STATE)))
		self.addCleanup(running.write_procs, running.read_procs())
		self.path = tmp / "ledger.jsonl"
		enter(patch.dict(os.environ, MASTER_LEDGER_FILE=str(self.path)))
		enter(patch.object(registry, "LEDGER", str(self.path)))
		lf.append(self.path, *(dict(kind="t", event="add", id=n, title="work") for n in (5, 6)))
		enter(patch.object(results.hints, "build_hint"))
		enter(patch.object(results._submod("index_use"), "done"))
		self.ledger = results._submod("ledger")
		self.emit = enter(patch.object(results.signals, "emit"))
		self.job = "repeat-worker"
		self.status = PROJECT / "docs/agent-status/repeat-worker.md"
		self.status.parent.mkdir(parents=True, exist_ok=True)
		self.status.write_text("STATUS: DONE\n")
		self.old = dict(kind="agent", agent=self.job, agent_id="worker-id", run_id="first", external=True, added="2026-01-01 12:00:00",
		                owner="owner", status="docs/agent-status/repeat-worker.md", project_id="home")
		self.new = dict(self.old, run_id="second")
		running.write_procs([self.old])

	def test_claims_after_commit(self):
		"""Register and claim under both aliases after commit, before the first claim transaction."""
		from smk.agents import results
		from smk.session import file_locks
		claims = {"a": dict(owner=self.job), "b": dict(owner="worker-id")}

		real = self.ledger.claims_transaction

		def replace(wait):
			"""Simulate takeover immediately before the claim transaction."""
			with patch.object(self.ledger, "claims_transaction", real):
				if not file_locks.read_file_locks(False):
					M.write_procs([self.new])
					file_locks.write_file_locks(claims)
			return real(wait)

		with patch.object(self.ledger, "claims_transaction", side_effect=replace):
			results.agent_done(self.job, tokens=11, run_id="first", stats=False)
		self.assertEqual(M.read_procs(), [self.new])
		self.assertEqual(file_locks.read_file_locks(False), claims)
		self.emit.assert_not_called()

	def test_retry_claims_after_takeover(self):
		"""A status sweep must recheck a done snapshot before retrying claim release."""
		from smk.agents import unregistered
		from smk.session import file_locks
		M.write_procs([dict(self.old, done=True)])
		claims = {"a": dict(owner=self.job)}

		def replace(*args, **kwargs):
			"""Replace the run before the sweep reads the file claims."""
			M.write_procs([self.new])
			return claims.copy()

		file_locks.write_file_locks(claims)
		with patch.object(file_locks, "read_file_locks", side_effect=replace):
			unregistered.sync_status_done()
		self.assertEqual(file_locks.read_file_locks(False), claims)

	def test_notification_after_takeover(self):
		"""A replacement between unlocking and notification must not receive the old completion."""
		from smk.agents import results
		results.finish_agent(self.job, "agent-done", lambda: M.write_procs([self.new]), expected=self.old)
		self.emit.assert_not_called()

	def test_report_after_takeover(self):
		"""Reusing the report path must not transfer a pending report to the next run."""
		from smk.agents import unregistered
		with patch.object(unregistered.master_lock, "read_lock", side_effect=lambda: (M.write_procs([self.new]), {"name": "master"})[1]), \
		     patch.object(unregistered.processes, "owner_state", return_value="alive"), patch.object(unregistered.inbox, "post") as post:
			unregistered.forward_done_reports()
		self.assertEqual(M.read_procs(), [self.new])
		post.assert_not_called()

	def test_task_charges(self):
		"""Charge both distinct runs once, retaining the same task and agent name."""
		from smk.agents import results
		for row, count in ((self.old, 11), (self.new, 19)):
			M.write_procs([row])
			for _ in range(2):
				results.agent_done(self.job, task="5", tokens=count, seconds=3, run_id=row["run_id"], stats=False)
		charges = [e for e in lf.facts(self.path) if e["event"] == "tokens"]
		self.assertEqual([(e.get("run_id"), e["tokens"], e["seconds"]) for e in charges], [("first", 11, 3), ("second", 19, 3)])
		self.assertEqual([call.kwargs.get("run_id") for call in self.emit.call_args_list], ["first", "second"])

	def test_late_verdict(self):
		"""Late tokens for an older run must not update a newer row with the same job."""
		from smk.agents import registry
		row = dict(agent=self.job, time="2026-01-01T12:00:00Z", run_id="first", result="partial")
		lf.put(self.path, {"R:first": dict(row, project_id="home", time="2026-01-01 12:00:00")})
		registry.token_ledger_append(self.job, dict(row, run_id="second", tokens=19), run_id="second")
		registry.token_ledger_append(self.job, dict(row, tokens=11, result="good"), run_id="first")
		rows = registry.agent_runs([json.loads(line) for line in Path(registry.LEDGER).read_text().splitlines()])
		self.assertEqual([(r.get("tokens"), r["result"]) for r in rows], [(11, "good"), (19, "partial")])

	def test_missing_tokens_ignore_name_stats(self):
		"""A run without a receipt must not use a different attempt's name-only stats."""
		from smk.agents import results
		with patch.object(results, "run_stats", return_value="99 wrong"):
			results.agent_done(self.job, task="5", run_id="first")
		self.assertNotIn("tokens", lf.runs(self.path)[0])
		self.assertEqual(lf.runs(self.path)[0]["tasks"], [5])
		self.assertIsNone(self.emit.call_args.kwargs["tokens"])

	def test_late_link_ignores_name_stats(self):
		"""A matching receipt takes precedence over a different attempt's name-only stats."""
		from smk.agents import registry, results
		registry.token_ledger_append(self.job, dict(agent=self.job, run_id="first", tokens=11), run_id="first")
		with patch.object(results, "run_stats", return_value="99 wrong"):
			results.agent_done(self.job, task="5", run_id="first")
		self.assertEqual([(e["id"], e["tokens"]) for e in lf.facts(self.path) if e["event"] == "tokens"], [(5, 11)])
		self.assertEqual(self.emit.call_args.kwargs["tokens"], 11)

	def test_distinct_dashboard_runs(self):
		"""Never match a transcript to a different run or borrow that run's tasks."""
		from smk.dashboard import metrics_runs as metrics
		M.write_procs([dict(self.new, tasks=[5])])
		old = dict(agent=self.job, run_id="first", time="2026-01-01 12:00:00", tokens=11, model="m1")
		stats = dict(agent=self.job, run_id="second", start="2026-01-01 12:00:00", kind="agent", fresh=19, model="m1")
		links = metrics._run_links([stats], [old])
		labels, matched = metrics._match_token_runs([stats], [old], links)
		self.assertEqual((links[id(old)]["tasks"], labels[id(stats)]["tasks"], matched), ([], [5], {}))

	def test_dashboard_task_charges(self):
		"""A task charge for one run must not supply the missing task of a different run."""
		from smk.dashboard import metrics_runs as metrics
		ev = dict(kind="t", event="tokens", agent=self.job, run_id="first", id=5, tokens=11)
		row = dict(agent=self.job, run_id="second", time="2026-01-01 12:00:00", tokens=19)
		out = metrics._task_events_with_run_tokens([ev], [row], {}, [], {}, {id(row): row})
		self.assertEqual(out, [ev])

	def test_ordinary_handoff(self):
		"""Keep claims and the open job on ordinary handoff, releasing them on successor completion."""
		from smk.agents import registry, results
		from smk.session import file_locks
		M.write_procs([dict(self.old, external=False)])
		self.status.write_text("STATUS: HANDOFF\n")
		claims = {"a": dict(owner=self.job), "b": dict(owner="worker-id")}
		file_locks.write_file_locks(claims)
		results.agent_done(self.job, tokens=11, stats=False)
		self.assertFalse(M.read_procs()[0].get("done"))
		self.assertEqual(file_locks.read_file_locks(False), claims)
		self.emit.assert_not_called()
		M.write_procs([dict(self.new, external=False)])
		self.status.write_text("STATUS: DONE\n")
		results.agent_done(self.job, tokens=19, stats=False)
		self.assertEqual(file_locks.read_file_locks(False), {})
		self.assertTrue(M.read_procs()[0]["done"])
		self.assertEqual([r["tokens"] for r in registry.agent_runs()], [11, 19])


	def test_ordinary_completion_replaced(self):
		"""A normal name-based close must not adopt a replacement after looking up the job."""
		from smk.agents import registry, results
		from smk.base.errors import KitError
		M.write_procs([dict(self.old, external=False)])
		resolve = results._done_tokens

		def replace(a):
			"""Swap registrations between resolution and commit."""
			resolve(a)
			M.write_procs([self.new])

		with patch.object(results, "_done_tokens", side_effect=replace), self.assertRaises(KitError):
			results.agent_done(self.job, tokens=11, stats=False)
		self.assertEqual(M.read_procs(), [self.new])
		self.assertEqual(set(lf.values(self.path)), {"T5", "T6"})
		self.emit.assert_not_called()

	def test_wait_same_second(self):
		"""A replacement with the same registration timestamp must keep its own announcement."""
		from smk.agents import overview
		old = dict(self.old, done_by="status file", what="old", ended=overview.timefmt.format_local())
		with patch.object(overview.unregistered, "sync_status_done"), patch.object(overview.signal, "signal"), \
		     patch.object(overview.running, "read_procs", side_effect=[[old], [self.new], []]), patch.object(overview.running, "write_procs"):
			overview.proc_wait([])
		self.assertNotIn("announced", self.new)
		self.emit.assert_not_called()

	def test_inbox_checks_claim_at_append(self):
		"""Take over the report path before the inbox append acquires the registry lock."""
		from smk.agents import unregistered
		from smk.session import inbox
		with patch.object(unregistered.master_lock, "read_lock", return_value={"name": "master"}), \
		     patch.object(unregistered.processes, "owner_state", return_value="alive"), \
		     patch.object(inbox.processes, "session_pid", side_effect=lambda: M.write_procs([self.new])), \
		     patch.object(inbox.master_lock, "INBOX", str(STATE / "test-inbox.jsonl")):
			self.assertEqual(unregistered.forward_done_reports(), 0)
			self.assertFalse(Path(inbox.master_lock.INBOX).exists())
		self.assertEqual(M.read_procs(), [self.new])

	def test_legacy_token_names(self):
		"""Preserve manual token deduplication and ignore corrections for a dated alias."""
		from smk.ledger import format
		event = dict(kind="t", id=5, event="tokens", agent=self.job, tokens=11)
		events = [event, dict(event, correction=True, id=6)]
		self.assertEqual(format.tasks_with_agent_tokens([5, 6], self.job + "-20260101", events, run_id="first"), [5])


	def test_task_retry_during_append(self):
		"""Simulate a second writer finishing a charge after lookup and before append."""
		from smk.ledger import field_cmds as fields
		path = STATE / "run-charges.jsonl"
		task = dict(kind="t", event="add", id=5, title="work")
		lf.append(path, task)
		append = fields.append.ledger_append

		def concurrent(events, **kwargs):
			"""Commit the competing charge before this writer enters the ledger lock."""
			append([dict(e) for e in events])
			return append(events, **kwargs)

		with patch.object(fields.places, "ledger_mode", return_value=True), patch.object(fields.places, "ledger_path", return_value=str(path)), \
		     patch.object(fields.store, "master_only_write"), patch.object(fields.views, "write_view"), \
		     patch.object(fields, "host", up=Mock(return_value=Mock(return_value=None))), patch.object(fields.append, "ledger_append", concurrent):
			fields.task_tokens_add([5], 11, agent=self.job, model="m1", seconds=3, skip_recorded=True, run_id="first")
			fields.task_tokens_add([5], None, agent=self.job, model="m1", seconds=4, skip_recorded=True, run_id="second")
			fields.task_tokens_add([5], 19, agent=self.job, model="m1", seconds=4, skip_recorded=True, run_id="second")
		charges = [v for row in lf.modules()[1].history(path) for k, v in row["put"].items() if k.endswith("/usage")]
		self.assertEqual([(e.get("tokens"), e.get("seconds")) for e in charges], [(11, 3), (None, 4), (19, 4)])

	def test_duration_after_token_report(self):
		"""A retry can fill missing time, including when another writer just recorded the tokens."""
		from smk.ledger import field_cmds as fields
		path = STATE / "duration-retry.jsonl"
		tasks = [5, 6]
		lf.append(path, *(dict(kind="t", event="add", id=n, title="work") for n in tasks))
		append = fields.append.ledger_append

		def competing(events, **kwargs):
			"""Simulate another writer recording tokens before the duration arrives."""
			append([{k: v for k, v in e.items() if k not in ("seconds", "total_seconds")} for e in events])
			return append(events, **kwargs)

		with patch.object(fields.places, "ledger_mode", return_value=True), patch.object(fields.places, "ledger_path", return_value=str(path)), \
		     patch.object(fields.store, "master_only_write"), patch.object(fields.views, "write_view"), \
		     patch.object(fields, "host", up=Mock(return_value=Mock(return_value=None))):
			for run_id in ("retry", "race"):
				with self.subTest(run_id=run_id):
					kw = dict(agent=self.job, model="m1", skip_recorded=True, run_id=run_id)
					if run_id == "retry":
						fields.task_tokens_add(tasks, 11, **kw)
					with patch.object(fields.append, "ledger_append", competing if run_id == "race" else append):
						self.assertEqual(fields.task_tokens_add(tasks, 11, seconds=5, **kw), tasks)
					self.assertIsNone(fields.task_tokens_add(tasks, 11, seconds=5, **kw))
					rows = [e for e in fields.store.ledger_events(False) if e.get("run_id") == run_id]
					self.assertEqual([(e.get("tokens"), e.get("seconds")) for e in rows], [(6, 3), (5, 2)])
					self.assertEqual([(e.get("total"), e.get("total_seconds")) for e in rows], [(11, 5)] * 2)
					totals = fields.token_sums.task_token_summary(rows)
					self.assertEqual([(totals[n]["tokens"], totals[n]["seconds"], totals[n]["tokens_missing"]) for n in tasks],
					                 [(6, 3, 0), (5, 2, 0)])

	def test_size_retries(self):
		"""One size per completed run, even with a retry. Manual size entries remain additive."""
		from smk.agents import results
		from smk.ledger import field_cmds as fields, item_facts
		path = self.path
		size = dict(files=2, plus=13, minus=5, assets=1)
		with patch.object(fields.places, "ledger_mode", return_value=True), patch.object(fields.places, "ledger_path", return_value=str(path)), \
		     patch.object(fields.store, "master_only_write"), patch.object(fields.views, "write_view"), \
		     patch.object(fields.chat, "_item_event_saved") as saved, patch.object(fields, "host", up=Mock(return_value=Mock(return_value=None))), \
		     patch.object(self.ledger, "task_tokens_add", fields.task_tokens_add), patch.object(self.ledger, "item_event", fields.item_event):
			for row in (self.old, self.new):
				M.write_procs([row])
				for _ in range(2):
					results.agent_done(self.job, task="5", tokens=11, seconds=3, run_id=row["run_id"], stats=False, **size)
			for _ in range(2):
				fields.item_event("t", 5, "size", size)
		events = lf.facts(path)
		self.assertEqual([e.get("run_id") for e in events if e["event"] == "size"], ["first", "second", None, None])
		self.assertEqual(item_facts.task_facts(events)[5]["size"], [8, 52, 20, 4])
		self.assertEqual(saved.call_count, 2)  # Manual size commands notify the item handler.
		for run in ("first", "second"):
			charge, = lf.modules()[1].history(path, key=f"R:{run}/usage")
			self.assertTrue(any(key.startswith("T5/size/") for key in charge["put"]))
		self.assertEqual([(e["tokens"], e["seconds"]) for e in events if e["event"] == "tokens"], [(11, 3)] * 2)

	def test_retry_keeps_original_tasks(self):
		"""Retrying a run after its task list changes cannot charge the same tokens to another task."""
		from smk.agents import results
		results.agent_done(self.job, task="5", tokens=11, run_id="first", stats=False)
		results.agent_done(self.job, task="6", tokens=11, run_id="first", stats=False)
		self.assertEqual(lf.runs(self.path)[0]["tasks"], [5])
		self.assertEqual([(e["id"], e["tokens"]) for e in lf.facts(self.path) if e["event"] == "tokens"], [(5, 11)])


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
		for pid in (None, 1 << 30):	# above every process number: the end of a process of that number would end the wait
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
			from smk.upkeep import batch
			M.write_procs([dict(saved, pending_history=receipt, status="docs/agent-status/stale.md")])
			with patch.object(batch, "job_ended") as listed:	# the launcher died between the record of the run and the list of the batch
				runner._recover("stale")
			listed.assert_called_once_with(receipt, os.path.join(M.PROJECT, "docs/agent-status/stale.md"))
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

	def test_foreign_watcher_record(self):
		"""A record another tool's watcher wrote into the same file (no kit role) never makes the kit start its own watcher."""
		from smk.session import services
		mod = M._submod("maintenance_indexes")
		foreign = dict(pid=45, every=10, started=1.0, last_round=2.0, last_ms=500, last_error="", stopped=False)
		path = STATE / "rag-index-watch.json"
		with patch.object(M, "_loaded_plugins", return_value=[]), patch.object(mod, "_round_age", return_value=10**6), \
		     patch.object(M.P.PC, "pid_alive", return_value=False), patch.object(M.P.PC, "process_row", return_value=None), \
		     patch.object(mod.subprocess, "run", return_value=Mock(stdout="started pid 61")) as run:
			for rec in (foreign, dict(foreign, pid=None)):
				path.write_text(json.dumps(rec))
				self.assertEqual(mod.check_watcher(False), ([], []))
				self.assertFalse(services._watch_used())
			run.assert_not_called()
			path.write_text(json.dumps(dict(pid=None, stopped=False, every=10, role="index-watch", project=M.PC.folder_key(M.PROJECT))))
			self.assertTrue(services._watch_used())	# the kit's own `stop --restart`: a start follows
			self.assertIn("started the index watcher", mod.check_watcher(False)[0][0])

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

	def test_external_reservation_with_stale_report(self):
		"""Reserve before spawning and preserve the new result across an attachment and recovery."""
		from smk.agents import external, registry, status_files
		report = "docs/agent-status/reserved.md"
		status = PROJECT / report
		status.parent.mkdir(parents=True, exist_ok=True)
		status.write_bytes(b"Old report.\r\nSTATUS: DONE\r\n")
		args = ("owner", "reserved", "worker", report)
		with patch.object(registry.processes, "proc_start_time", return_value="parent"), \
		     patch.object(CLI.PC, "process_row", return_value=dict(pid=88, ppid=1, cmd="worker", start="birth")), \
		     patch.object(CLI.PC, "pid_alive", return_value=True):
			registry.agent_add(*args, me=50, run_id="reservation")
			reserved = M.read_procs()[-1]
			with patch.object(registry.processes, "owner_state", return_value="alive"):
				self.assertEqual(registry.agent_state(reserved), "UNKNOWN")
			self.assertIsNone(status_files.status_final(report, decorated=True))
			reopened = status.read_bytes()
			with patch.object(registry.running, "write_procs", side_effect=OSError), self.assertRaises(OSError):
				registry.agent_add(*args, me=50, run_id="reservation", worker_pid=88, worker_start="birth")
			with status.open("ab") as out:
				out.write(b"STATUS: DONE\r\n")
			self.assertEqual(len(external.recover(False)[0]), 1)
			self.assertEqual(status.read_bytes(), reopened + b"STATUS: DONE\r\n")
			self.assertEqual(registry.agent_state(M.read_procs()[-1]), "FINISHING")

	def test_agent_hook_keeps_completed_report(self):
		"""A registration hook runs after dispatch and may see the current worker's report."""
		from smk.agents import registry
		report = "docs/agent-status/hooked.md"
		status = PROJECT / report
		status.parent.mkdir(parents=True, exist_ok=True)
		finished = b"Current worker.\r\nSTATUS: DONE\r\n"
		status.write_bytes(finished)
		registry.agent_add("owner", "hooked", "work", report, me=50, by="agent-hook", quiet=True)
		self.assertEqual(status.read_bytes(), finished)
		self.assertEqual(registry.agent_state(M.read_procs()[-1]), "DONE")

	def test_nested_agent_hook_cannot_take_over_registered_run(self):
		"""A nested dispatch may quote the parent report without owning its registration."""
		from smk.agents import registry
		from smk.hooks import agent
		for job, provider, pid, child in (("nested", "gpt", 51, None), ("other-session", "claude", 51, None),
		                                  ("other-provider", "gpt", 50, None), ("other-child", "claude", 50, "original"),
		                                  ("unknown-session", "claude", None, None), ("reused-pid", "claude", 50, None)):
			with self.subTest(job=job):
				report = "docs/agent-status/" + job + ".md"
				with patch.object(registry.processes, "proc_start_time", return_value="birth"):
					registry.agent_add("lead", job, "brief", report, me=50, provider=provider, agent_id=child, quiet=True)
				before = M.read_procs()
				event = dict(tool_name="Agent", hook_event_name="PostToolUse",
				             tool_input=dict(prompt="Status file: " + report), tool_response=dict(agent_id="nested-" + job))
				with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), \
				     patch.object(agent.processes, "session_pid", return_value=pid), \
				     patch.object(agent.processes, "proc_start_time", return_value="later" if job == "reused-pid" else "birth"), \
				     patch.object(agent.master_lock, "session_owner_name", return_value="lead" if pid == 50 else "nested"):
					agent.agent_hook()
				self.assertEqual(M.read_procs(), before)

	def test_explicit_restart_accepts_new_dispatch(self):
		"""A new registration after completion can bind a different child."""
		from smk.agents import registry
		report = "docs/agent-status/new-dispatch.md"
		args = ("lead", "new-dispatch", "brief", report)
		first = registry.agent_add(*args, me=50, provider="gpt", agent_id="first", quiet=True)
		status = PROJECT / report
		status.parent.mkdir(parents=True, exist_ok=True)
		status.write_bytes(b"STATUS: DONE\n")
		second = registry.agent_add(*args, me=51, provider="claude", quiet=True)
		self.assertNotEqual(first["run_id"], second["run_id"])
		registry.agent_add(*args, me=51, provider="claude", agent_id="second", by="agent-hook", quiet=True)
		row, = [e for e in M.read_procs() if e.get("status") == report]
		self.assertEqual((row["run_id"], row["agent_id"]), (second["run_id"], "second"))

	def test_late_agent_hook_keeps_reserved_completion(self):
		"""Attach the dispatched agent ID without reopening its current final report."""
		from smk.agents import registry, results
		from smk.hooks import agent
		for closed, dated in ((False, False), (True, False), (False, True), (True, True)):
			with self.subTest(closed=closed, dated=dated):
				job = "late-hook-" + str(closed).lower() + "-" + str(dated).lower()
				report = "docs/agent-status/" + job + ("-20260101" if dated else "") + ".md"
				status = PROJECT / report
				status.parent.mkdir(parents=True, exist_ok=True)
				status.write_bytes(b"Previous report.\r\nSTATUS: DONE\r\n")
				reserved = registry.agent_add("owner", job, "brief", report, me=50, quiet=True, brief_path=str(STATE / "brief.md"))
				with status.open("ab") as out:
					out.write(b"Current worker.\r\nSTATUS: DONE\r\n")
				finished = status.read_bytes()
				if closed:
					results.finish_agent(job, "status file")
				before = next(e for e in M.read_procs() if e.get("agent") == job)
				self.assertEqual(bool(before.get("done")), closed)
				event = dict(tool_name="Agent", hook_event_name="PostToolUse",
				             tool_input=dict(description="dispatch", prompt="Status file: " + report),
				             tool_response=dict(agent_id="child-" + job))
				for _ in range(2):
					with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), \
					     patch.object(agent.processes, "session_pid", return_value=50), \
					     patch.object(agent.master_lock, "session_owner_name", return_value="owner"):
						agent.agent_hook()
					row = next(e for e in M.read_procs() if e.get("agent") == job)
					self.assertEqual(row["run_id"], reserved["run_id"])
					self.assertEqual(row["agent_id"], "child-" + job)
					self.assertEqual(row.get("done"), before.get("done"))
					self.assertEqual(row.get("finished"), before.get("finished"))
					self.assertEqual(status.read_bytes(), finished)
					matches = [e for e in M.read_procs() if e.get("status") == report]
					self.assertEqual(matches, [row])

	def test_external_completion_replaced_before_accounting(self):
		"""A replaced reservation cannot write tokens or link a previous token row."""
		from smk.agents import registry, results
		from smk.base.errors import KitError
		for tokens in ("42", None):
			with self.subTest(tokens=tokens):
				job = "completion-race-" + str(tokens)
				report = "docs/agent-status/" + job + ".md"
				status = PROJECT / report
				status.parent.mkdir(parents=True, exist_ok=True)
				status.write_text("STATUS: RUNNING\n")
				old = registry.agent_add("owner", job, "worker", report, me=50, run_id=job + "-old", tasks=[5], quiet=True)
				if tokens is None:
					row = dict(agent=job, run_id=old["run_id"], project_id=old["project_id"], tokens=31)
					registry.token_ledger_append(job, row)
					old["finished_tokens"] = True
					M.write_procs([old])
				status.write_text("STATUS: DONE\n")
				ledger = Path(registry.LEDGER)
				before = ledger.read_bytes() if ledger.exists() else b""
				resolve = results._done_tokens
				replacement = dict(old, run_id=job + "-new")

				def replace(a):
					"""Replace the row between the initial read and completion accounting."""
					M.write_procs([replacement])
					resolve(a)

				with patch.object(results, "_done_tokens", side_effect=replace), \
				     patch.object(results, "_done_finish") as cleanup, self.assertRaises(KitError):
					results.agent_done(job, tokens=tokens, run_id=old["run_id"], stats=False)
				self.assertEqual(M.read_procs(), [replacement])
				self.assertEqual(ledger.read_bytes() if ledger.exists() else b"", before)
				cleanup.assert_not_called()

	def test_external_handoff_accounts_current_run(self):
		"""Run-bound handoff records the tokens and keeps the reservation open."""
		from smk.agents import registry, results
		job = "external-handoff"
		report = "docs/agent-status/" + job + ".md"
		status = PROJECT / report
		status.parent.mkdir(parents=True, exist_ok=True)
		status.write_text("STATUS: RUNNING\n")
		row = registry.agent_add("owner", job, "worker", report, me=50, run_id="handoff-attempt", quiet=True)
		status.write_text("STATUS: HANDOFF\n")
		with patch.object(results, "_done_finish"):
			results.agent_done(job, tokens="11", run_id=row["run_id"], stats=False)
		self.assertFalse(next(e for e in M.read_procs() if e.get("agent") == job).get("done"))
		self.assertEqual(registry.agent_state(row), "HANDOFF")

	def test_external_handoff_rejects_replaced_run(self):
		"""A replaced handoff cannot record tokens or clean up its successor."""
		from smk.agents import registry, results
		from smk.base.errors import KitError
		job = "handoff-race"
		report = "docs/agent-status/" + job + ".md"
		status = PROJECT / report
		status.parent.mkdir(parents=True, exist_ok=True)
		status.write_text("STATUS: RUNNING\n")
		old = registry.agent_add("owner", job, "worker", report, me=50, run_id="handoff-old", quiet=True)
		status.write_text("STATUS: HANDOFF\n")
		ledger = Path(registry.LEDGER)
		before = ledger.read_bytes() if ledger.exists() else b""
		resolve = results._done_tokens
		replacement = dict(old, run_id="handoff-new")

		def replace(a):
			"""Simulate successor registration after the old handoff was read."""
			resolve(a)
			M.write_procs([replacement])

		with patch.object(results, "_done_tokens", side_effect=replace), \
		     patch.object(results, "_done_finish") as cleanup, self.assertRaises(KitError):
			results.agent_done(job, tokens="11", run_id=old["run_id"], stats=False)
		self.assertEqual(M.read_procs(), [replacement])
		self.assertEqual(ledger.read_bytes() if ledger.exists() else b"", before)
		cleanup.assert_not_called()

	def test_external_completion_recovers_interrupted_registry_write(self):
		"""A retry after token accounting and a failed registry write counts the run once."""
		from smk.agents import registry, results
		job = "account-retry"
		report = "docs/agent-status/" + job + ".md"
		status = PROJECT / report
		status.parent.mkdir(parents=True, exist_ok=True)
		status.write_text("STATUS: RUNNING\n")
		row = registry.agent_add("owner", job, "worker", report, me=50, run_id="retry-run", quiet=True)
		status.write_text("STATUS: DONE\n")
		with patch.object(results, "_done_finish"), patch.object(results.running, "write_procs", side_effect=OSError), self.assertRaises(OSError):
			results.agent_done(job, tokens="17", run_id=row["run_id"], stats=False)
		with patch.object(results, "_done_finish"):
			results.agent_done(job, tokens="17", run_id=row["run_id"], stats=False)
			results.agent_done(job, tokens="17", run_id=row["run_id"], stats=False)
		rows = registry.agent_runs()
		rows = [r for r in rows if r.get("agent") == job]
		self.assertEqual([(r.get("run_id"), r.get("tokens")) for r in rows], [("retry-run", 17)])
		self.assertTrue(next(e for e in M.read_procs() if e.get("agent") == job)["done"])

	def test_external_completion_links_only_matching_run(self):
		"""A late task link must not borrow the previous run's tokens."""
		from smk.agents import registry, results
		job = "account-link"
		report = "docs/agent-status/" + job + ".md"
		status = PROJECT / report
		status.parent.mkdir(parents=True, exist_ok=True)
		status.write_text("STATUS: RUNNING\n")
		row = registry.agent_add("owner", job, "worker", report, me=50, run_id="link-current", quiet=True)
		for run, fields in (("link-previous", dict(tokens=99)), ("link-current", dict(result="good"))):
			registry.token_ledger_append(job, dict(fields, agent=job, run_id=run, project_id=row["project_id"]), dedupe=False)
		status.write_text("STATUS: DONE\n")
		with patch.object(results, "_done_finish"):
			results.agent_done(job, task="5", run_id=row["run_id"], stats=False)
		rows = registry.agent_runs()
		by_run = {r["run_id"]: r for r in rows if r.get("agent") == job}
		previous, current = by_run["link-previous"], by_run["link-current"]
		self.assertNotIn("tasks", previous)
		self.assertEqual(current["tasks"], [5])
		self.assertNotIn("tokens", current)

	def test_worker_attachment(self):
		"""Bind only the reserved report and a distinct, verified child of this run."""
		from smk.agents import registry
		from smk.cli import agent_commands
		from smk.base.errors import KitError
		report = "docs/agent-status/attach.md"
		args = ["--from", "lead", "attach", "check", "--status", report, "--no-work-dir", "--run-id", "attempt"]
		row = dict(pid=74, start="birth")
		with patch.object(registry.processes, "session_pid", return_value=74), patch.object(agent_commands.overview, "load_warnings"), \
		     patch.object(CLI.PC, "process_row", return_value=row), patch.object(CLI.PC, "pid_alive", return_value=True) as live:
			agent_commands.cmd_agent_add("agent-add", args)
			before = M.read_procs()
			self.assertEqual(registry.agent_state(before[-1]), "UNKNOWN")
			for fields in (["--worker-pid", "74", "--worker-start", "birth"], ["--worker-pid", "75"], ["--worker-start", "birth"]):
				with self.assertRaises(KitError):
					agent_commands.cmd_agent_add("agent-add", args + fields)
				self.assertEqual(M.read_procs(), before)
			row["pid"] = 75
			args[5] = str(PROJECT / report)
			agent_commands.cmd_agent_add("agent-add", args + ["--worker-pid", "75", "--worker-start", "birth"])
			entry = M.read_procs()[-1]
			self.assertEqual((entry["status"], entry["worker_pid"], registry.agent_state(entry)), (report, 75, "RUNNING"))
			with self.assertRaises(KitError):
				registry.agent_add("lead", "attach", "relink", "docs/agent-status/another.md", me=74, tasks=[1])
			self.assertEqual(M.read_procs()[-1], entry)
			with patch.object(registry.processes, "proc_row", return_value=row):
				live.return_value = False
				self.assertEqual(registry.agent_state(entry), "STOPPED")
				live.return_value = None
				self.assertEqual(registry.agent_state(entry), "UNKNOWN")
				with self.assertRaises(KitError):
					registry.agent_add("lead", "attach", "restart", report, me=74, tasks=[1], fresh=True)
				self.assertEqual(M.read_procs()[-1], entry)

	def test_external_recovery(self):
		"""A crash before replacement leaves recoverable evidence, without free text or automatic closure."""
		from smk.agents import external, registry
		row = dict(pid=88, ppid=1, start="start", cmd="worker")
		with patch.object(registry.processes, "proc_start_time", return_value="parent"), \
		     patch.object(CLI.PC, "process_row", return_value=row), patch.object(CLI.PC, "pid_alive", return_value=True):
			with patch.object(registry.running, "write_procs", side_effect=OSError), self.assertRaises(OSError):
				registry.agent_add("owner", "recover", "private prompt", "docs/agent-status/recover.md", me=50, tasks=[5],
				                   run_id="run", worker_pid=88, worker_start="start", model="observed", devices=["lab"], status_root=STATE,
				                   work_dir=str(STATE / "work"), job_kind="review", brief_path=str(STATE / "brief.md"))
			receipt, = (STATE / "external-launches").glob("*.json")
			self.assertNotIn("private prompt", receipt.read_text())
			self.assertEqual(len(external.recover(True)[0]), 1)
			self.assertTrue(receipt.exists())
			self.assertEqual(len(external.recover(False)[0]), 1)
			self.assertEqual(external.recover(False), ([], []))
			entry, = [r for r in registry.running.read_procs() if r.get("agent") == "recover"]
			self.assertEqual((entry["run_id"], entry["observed_model"], entry["tasks"]), ("run", "observed", [5]))
			self.assertEqual(entry["manual_devices"], ["lab"])
			self.assertEqual(entry["status_root"], str(STATE))
			self.assertEqual(entry["status"], str(STATE / "docs/agent-status/recover.md"))
			self.assertEqual((entry.get("work_dir"), entry.get("job_kind"), entry.get("brief_path")),
			                 (str(STATE / "work"), "review", str(STATE / "brief.md")))
			row["start"] = "reused"
			self.assertEqual(registry.agent_state(entry), "STOPPED")
			self.assertNotIn("done", entry)

	def test_external_conflict(self):
		"""Never restore over another run or attach a worker with an incorrect start token."""
		from smk.agents import external, registry
		from smk.base.errors import KitError
		args = ("owner", "conflict", "worker", "docs/agent-status/conflict.md")
		with patch.object(registry.processes, "proc_start_time", return_value="parent"), \
		     patch.object(CLI.PC, "process_row", return_value=dict(pid=89, ppid=1, cmd="worker", start="birth")), patch.object(CLI.PC, "pid_alive", return_value=True):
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
		     patch.object(CLI.urllib.request.OpenerDirector, "open", side_effect=[io.BytesIO(b'{"data":{"kit_version":"99.0.0"}}'), OSError()]):
			for message in ("restarts itself", "keeps the old code"):
				with contextlib.redirect_stdout(io.StringIO()) as out:
					mod.running_processes(str(PROJECT))
				self.assertIn(message, out.getvalue())


if __name__ == "__main__":
	unittest.main()
