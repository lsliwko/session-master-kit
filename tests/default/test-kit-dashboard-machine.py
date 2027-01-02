"""Socket-free checks for independent installations sharing one dashboard."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
import ledger_fixture as lf
from dash_request import Client


class MachineProjects(unittest.TestCase):
	"""Exercise the real machine registry and HTTP dispatcher under a private state root."""

	@classmethod
	def setUpClass(cls):
		"""Load one temporary dashboard before registering any other project."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		cls.root = Path(tmp.name).resolve()
		cls.home = cls.root / "host"
		kit = cls.home / "session-master-kit"
		shutil.copytree(Path(__file__).resolve().parents[2] / kit.name, kit,
		                ignore=shutil.ignore_patterns("plugins", ".state", "__pycache__", "session-master*.json"))
		env = {k: v for k, v in os.environ.items() if "MASTER" not in k and "PROJECT_DIR" not in k}
		env.update(HOME=str(cls.root), USERPROFILE=str(cls.root), SESSION_MASTER_STATE_ROOT=str(cls.root / "state"),
		           MASTER_NO_PLUGINS="1", MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")
		scope = patch.dict(os.environ, env, clear=True)
		scope.start()
		cls.addClassCleanup(scope.stop)
		cls.client = Client(str(kit))
		cls.m = cls.client.api.D.M
		cls.registry = cls.m._submod("machine_runs")

	def setUp(self):
		"""Give each check its own registry and an installation that must never execute."""
		base = self.root / self._testMethodName
		self.project = base / "peer"
		self.kit = self.project / "session-master-kit"
		self.kit.mkdir(parents=True)
		(self.kit / "master.py").write_text("raise AssertionError()")
		(self.kit / "session-master-config.json").write_text(json.dumps({"project_name": "Full Peer Name",
		                                                               "tooling": {"questions_file": "work/q.md"}}))
		self.docs = self.project / "work"
		self.docs.mkdir()
		env = patch.dict(os.environ, SESSION_MASTER_STATE_ROOT=str(base / "state"))
		env.start()
		self.addCleanup(env.stop)
		self.state = self.m.P.claim_state_dir(str(self.project))[0]
		self.key = "machine:" + self.m.P.project_id(str(self.project))

	def read(self, path, status=200):
		"""Check the response status and return the decoded payload."""
		code, _, raw = self.client.request("GET", "/api/v2/" + path)
		self.assertEqual(code, status, raw[:400])
		return json.loads(raw)["data" if status == 200 else "error"]

	def test_discovery(self):
		"""A late installation appears without a master and vanishes if its state changes owner."""
		self.assertNotIn(self.key, self.read("meta")["projects"])
		self.assertIn("not registered", self.read("tasks?project=peer", 400)["message"])
		self.registry.register_project(str(self.project), self.state)
		self.assertEqual(self.read("meta")["projects"][self.key], "Full Peer Name")
		self.assertFalse(self.read("panels/context?project=peer")["master"]["alive"])
		Path(self.state, "project.json").write_text(json.dumps({"path": str(self.home)}))
		self.assertNotIn(self.key, self.read("meta")["projects"])
		self.read("questions?project=" + self.key, 400)

	def test_corrupt_master_lock_is_unreadable(self):
		"""A corrupt master.json is reported as unreadable, not as no master; a missing one stays "none"."""
		self.registry.register_project(str(self.project), self.state)
		self.assertEqual(self.read("panels/context?project=peer")["master"]["state"], "none")
		Path(self.state, "master.json").write_text("{")
		master = self.read("panels/context?project=peer")["master"]
		self.assertEqual((master["state"], master["alive"]), ("unreadable", False))

	def test_independent_work(self):
		"""A scoped read uses the selected lock and ledger and cannot fall back to local IDs."""
		self.registry.register_project(str(self.project), self.state)
		Path(self.state, "master.json").write_text(json.dumps({"name": "peer-master", "pid": os.getpid()}))
		events = [dict(kind="t", id=1, event="add", title="Peer task", text="Details"),
		          dict(kind="q", id=1, event="add", title="Peer question", text="Ready?"),
		          dict(kind="q", id=1, event="answer", text="Yes")]
		lf.append(self.docs / "ledger.jsonl", *events)
		data = self.read("panels?project=" + self.key)["panels"]
		self.assertEqual(data["context"]["data"]["master"]["name"], "peer-master")
		self.assertEqual(data["tasks"]["data"]["open"][0]["title"], "Peer task")
		self.assertEqual(data["questions"]["data"]["other"][0]["answer"], "Yes")
		self.assertEqual(self.read("tasks?project=peer")["open"][0]["id"], 1)
		self.assertEqual(self.read("questions?project=peer")["open"], [])
		self.read("tasks/1?project=" + self.key, 400)
		self.read("questions/1?project=" + self.key, 400)
		self.read("tasks?project=peer&project=home", 400)
		self.assertEqual(self.client.request("POST", "/api/v2/tasks/1/close?project=" + self.key,
		                                     {"Content-Type": "application/json"}, b"{}")[0], 400)
		for field in ("project", "project_id"):
			body = json.dumps({field: self.key, "title": "Wrong ledger"}).encode()
			self.assertEqual(self.client.request("POST", "/api/v2/tasks", {"Content-Type": "application/json"}, body)[0], 400)

	def test_replay_scope(self):
		"""Evaluate the selected project's wait without borrowing or changing the serving project's runtime."""
		self.registry.register_project(str(self.project), self.state)
		from smk.ledger import host
		event = dict(kind="t", id=1, event="add", title="Wait", text="Details", on=["agent worker"])
		lf.append(self.docs / "ledger.jsonl", event)
		procs = Path(self.state, "procs.json")
		procs.write_text(json.dumps([{"kind": "agent", "agent": "worker", "ended": True}]))
		self.assertNotIn("worker", self.read("tasks?project=peer")["open"][0]["status"])
		procs.write_text("[]")
		self.assertIn("worker", self.read("tasks?project=peer")["open"][0]["status"])
		self.assertEqual(host.up("STATE"), self.m.STATE)

	def test_legacy_and_collision(self):
		"""Like-named folders keep separate IDs and ignore unconverted Markdown."""
		self.registry.register_project(str(self.project), self.state)
		(self.docs / "q.md").write_text("# Questions\n## Open\n### Q1 | Legacy\n- Question: Which?\n## Answered\n")
		second = self.project.parent / "other" / "peer"
		shutil.copytree(self.kit, second / self.kit.name)
		self.registry.register_project(str(second), self.m.P.claim_state_dir(str(second))[0])
		self.read("questions?project=peer", 400)
		self.assertEqual(self.read("questions?project=" + self.key)["open"], [])
		lf.append(self.docs / "ledger.jsonl", dict(kind="q", id=1, event="add", title="New", text="Ready?"))
		self.assertEqual(self.read("questions?project=" + self.key)["open"][0]["question"], "Ready?")
		self.assertEqual(list(self.read("meta")["machine_projects"].values()).count("Full Peer Name"), 2)

	def test_dashboard_child_root(self):
		"""The master launcher must preserve both normal sharing and explicit isolation."""
		from smk.cli import kit_commands
		with patch.dict(os.environ, clear=False), patch.object(kit_commands.subprocess, "run") as run:
			os.environ.pop("SESSION_MASTER_STATE_ROOT")
			for isolated in (False, True):
				if isolated:
					os.environ["SESSION_MASTER_DIR"] = self.state
				with self.assertRaises(SystemExit):
					kit_commands.cmd_dashboard("dashboard", [])
				env = run.call_args.kwargs["env"]
				self.assertEqual(env.get("SESSION_MASTER_STATE_ROOT"), None if isolated else self.m.P.state_root())

	def test_shared_port(self):
		"""Only a verified peer advertising this installation takes precedence over the saved private port."""
		import kit_cli
		from smk.dashboard import ownership, server, service
		self.assertEqual(os.path.basename(service._state_dir()), os.path.basename(tkit.kit_state(self.home / self.kit.name)), "the records lie outside the project")
		self.registry.register_project(str(self.home), self.m.P.claim_state_dir(str(self.home))[0])
		self.registry.register_project(str(self.project), self.state)
		marker = Path(tkit.kit_state(self.kit)) / "dashboard-8111.pid"
		marker.parent.mkdir(parents=True)
		ownership.publish(str(marker), dict(pid=42, port=8111, generation="live", server_id="current"))
		meta = {"project_key": self.m.PC.folder_key(str(self.project)), "server_id": "current"}
		with patch.object(ownership, "state_of", return_value="alive") as state_of, patch.object(server, "serve") as serve, \
		     patch("urllib.request.OpenerDirector.open") as get, contextlib.redirect_stdout(io.StringIO()) as out:
			reply = get.return_value.__enter__.return_value
			reply.read.return_value = b'{"data": null}'
			self.assertIsNone(ownership.find_shared(str(self.home), self.m.P))
			self.assertEqual(state_of.call_args.args, (ownership.read(str(marker)), 8111, str(self.project), str(self.kit / "dashboard.py")))
			reply.read.return_value = json.dumps({"data": meta}).encode()
			self.assertIsNone(ownership.find_shared(str(self.home), self.m.P))
			meta["machine_projects"] = self.read("meta")["machine_projects"]
			reply.read.return_value = json.dumps({"data": meta}).encode()
			self.assertEqual(server.main([]), 0)
			serve.assert_not_called()
			self.assertIn(":8111/v2/dashboard", out.getvalue())
			with patch.object(kit_cli, "_child_env", return_value={}), patch.object(kit_cli.server_guard, "launch") as launch:
				self.assertEqual(kit_cli.cmd_dashboard(["--dir", str(self.home)]), 0)
				launch.assert_not_called()
				launch.return_value = (dict(pid=43, port=8113), "")
				self.assertEqual(kit_cli.cmd_dashboard(["--dir", str(self.home), "--own"]), 0)	# the project's own server
				launch.assert_called_once()
				self.assertEqual(kit_cli.cmd_dashboard(["--dir", str(self.home), "--stop"]), 1)
				self.assertTrue(marker.exists())
			server.main(["--port", "8112"])
			serve.assert_called_once_with(8112, ["--port", "8112"])
			meta["server_id"] = "replaced"
			reply.read.return_value = json.dumps({"data": meta}).encode()
			self.assertIsNone(ownership.find_shared(str(self.home), self.m.P))

	def test_install(self):
		"""A preview or failed transaction must not publish the target."""
		installer = self.m._submod("installer")
		with contextlib.ExitStack() as stack:
			stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
			for name in ("_copy_kit", "_remove_stale_temp_files", "install_manual", "plugin_differences",
			             "running_processes", "install_provider_handover_skills"):
				stack.enter_context(patch.object(installer, name))
			stack.enter_context(patch.object(installer, "_with_marker", side_effect=[1, 0]))
			for dry, expected in ((True, 0), (False, 1), (False, 0)):
				self.assertEqual(installer.install_kit(str(self.project), dry=dry, report_hooks=False), expected)
				self.assertEqual(self.key in self.read("meta")["projects"], not dry and not expected)

	def test_claim(self):
		"""Claim registration refreshes an existing record without depending on the live master list."""
		with patch.object(self.m, "REPO", str(self.project)), patch.object(self.m, "STATE", self.state):
			self.registry.register("fixture", os.getpid(), None, "fixture")
		self.assertIn(self.key, self.read("meta")["projects"])
		with patch.dict(os.environ, SESSION_MASTER_STATE_ROOT="", SESSION_MASTER_DIR=self.state):
			self.assertFalse(list(self.registry.projects()))

	def test_live_fallback(self):
		"""An older registration requires a live matching lock. Damaged entries must not break discovery."""
		row = dict(project=str(self.project), state=self.state, project_id=self.m.P.project_id(str(self.project)), pid=os.getpid())
		Path(self.state, "master.json").write_text(json.dumps({"pid": row["pid"]}))
		self.registry._update("masters.json", lambda _: {"masters": [row, dict(row, state="\0", project_id="broken")]})
		with patch.object(self.registry, "_gone", return_value=False):
			self.assertIn(self.key, self.read("meta")["projects"])
			Path(self.state, "master.json").write_text("{}")
			self.assertNotIn(self.key, self.read("meta")["projects"])

	def test_quick_check(self):
		"""A healthy page or a matching display name cannot substitute for the requested installation ID."""
		from smk.dashboard import server
		home = self.read("meta")["machine_home"]
		with patch("http.client.HTTPConnection") as connection, contextlib.redirect_stdout(io.StringIO()):
			reply = connection.return_value.getresponse.return_value
			reply.status = 200
			for keys, expected in (({}, 1), ({self.key: "host"}, 1), ({home: "host"}, 0)):
				reply.read.return_value = json.dumps({"data": {"machine_projects": keys}}).encode()
				self.assertEqual(server.main(["--check", "--port", "8000"]), expected)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
