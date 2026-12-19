#!/usr/bin/env python3
"""Agent devices from fake processes, lock markers and CLI registration. No server or external clients."""
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402
sys.path.pop(0)

ROOT = sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
P = tkit.temp_project("kit-devices-")
ledger = os.path.join(P.proj, "docs", "ledger.jsonl")
P.env.update(HOME=P.tmp, USERPROFILE=P.tmp, CODEX_HOME=P.tmp, SESSION_MASTER_PROJECT_DIR=P.proj,
             MASTER_LEDGER_FILE=ledger, MASTER_NO_SELF_TEST="1", MASTER_TEST_LOAD="1", SMK_QUOTA_CACHE_ONLY="1")
os.environ.clear()
os.environ.update(P.env)
lf.append(ledger, dict(kind="t", event="add", id=1, title="Check", text="Run checks", ts="2025-01-01T00:00:00Z"))
kit = tkit.copy_kit(os.path.join(P.proj, "session-master-kit"), tkit.kit_dir(ROOT))
tkit.write(os.path.join(kit, "session-master-config.json"), json.dumps({"devices": {
	"test-box": {"label": "Test box", "hosts": ["build", "box.local", "192.0.2.3"], "locks": ["box.lock"]},
	"tablet": {"hosts": ["AB12"], "locks": ["tablet.lock"]},
}}))
D = tkit.load("dashboard", folder=kit)
M = D.M
from smk.agents.devices import devices_for_agent  # noqa: E402
from smk.dashboard import api_panels  # noqa: E402


def proc(pid, parent, cmd):
	"""One fake process with a stable start token."""
	return dict(pid=pid, ppid=parent, cmd=cmd, start=str(pid), age=1)


class AgentDevices(unittest.TestCase):
	"""The fixtures share one master PID. Only a worker or job-specific command can identify a device."""

	def setUp(self):
		"""Fresh registry and fake process table for every case."""
		self.job = dict(kind="agent", agent="verify", pid=10, lstart="10", owner="lead", tasks=[1], what="checks")
		self.rows = [proc(10, 1, "master verify"), proc(20, 10, "runner"), proc(21, 20, "shell")]
		self.scan = patch.object(M, "proc_rows", side_effect=lambda: self.rows)
		self.listing = self.scan.start()
		self.addCleanup(self.scan.stop)
		for probe, lookup in (("pid_alive", lambda pid: any(r["pid"] == pid for r in self.rows)),
		                      ("fresh_process_row", lambda pid: next((r for r in self.rows if r["pid"] == pid), None))):
			check = patch.object(M.PC, probe, side_effect=lookup)
			check.start()
			self.addCleanup(check.stop)
		max_age = patch.object(M, "_PROC_SNAP_MAX_AGE", float("inf"))
		max_age.start()
		self.addCleanup(max_age.stop)
		M.write_procs([])

	def cli(self, command, *args):
		"""Run a command against the isolated registry."""
		out = io.StringIO()
		with redirect_stdout(out), patch.object(M, "session_pid", return_value=10), M.proc_table_snapshot():
			self.assertTrue(M.tooling_main(command, args))
		return out.getvalue()

	def test_clients_and_identity(self):
		"""Aliases, serials, options and remote transfer endpoints under a known worker."""
		for command in ("/usr/bin/ssh -o BatchMode=yes -p 2222 user@build uptime", "scp -P 22 x u@box.local:/tmp/",
		                "rsync -az -e ssh user@build:dir .", "sftp -b batch user@build", "ssh user@192.0.2.3",
		                "rsync build::module .", "scp folder user@build:/path/a@b", "sftp user@build:inbox",
		                "podman --remote --url=ssh://user@build:22/run list", "podman --remote --connection build ps"):
			with self.subTest(command=command):
				self.rows[3:] = [proc(22, 21, command), proc(23, 10, "ssh elsewhere verify"), proc(24, 20, "adb -s AB12 shell")]
				self.assertEqual(devices_for_agent(dict(self.job, worker_pid=20, worker_lstart="20")), ["Test box", "tablet"])
				self.assertEqual(devices_for_agent(dict(self.job, launcher_pid=20, launcher_lstart="old")), [])

	def test_empty_config(self):
		"""A verified launcher needs no aliases or command-line job hints."""
		self.rows += [proc(25, 21, "ssh guest@other.example"), proc(26, 10, "ssh unrelated")]
		with patch.dict(M.CONFIG, {}, clear=True):
			entry = dict(self.job, launcher_pid=20, launcher_lstart="20", manual_devices=["camera"])
			self.assertEqual(devices_for_agent(entry), ["camera", "remote:other.example"])

	def test_fallback_and_privacy(self):
		"""Match only the named job or work folder, redact IPs and omit login names and local commands."""
		self.rows += [proc(22, 20, "run --job verify"), proc(23, 22, "ssh user@other.example date"),
		              proc(24, 20, "scp /scratch/unique/data guest@build:x"), proc(25, 20, "ssh elsewhere verify-more"),
		              proc(26, 20, "ssh unrelated"), proc(27, 22, "adb connect 192.0.2.45:5555"),
		              proc(28, 22, "sftp person@[2001:db8::1]"), proc(29, 22, "echo ssh fake"), proc(30, 22, "podman ps"),
		              proc(31, 20, "scp /scratch/unique-more/data guest@wrong:x")]
		self.assertEqual(devices_for_agent(dict(self.job, work_dir="/scratch/unique")), ["Test box", "remote:hidden", "remote:other.example"])

	def test_work_folder_boundary(self):
		"""A work folder must start at an argument boundary, including quoted and assigned paths."""
		entry = dict(self.job, work_dir="/app/")
		self.rows += [proc(22, 20, "/opt/app/bin/ssh wrong"), proc(23, 20, "scp /opt/app/log other:x"),
		              proc(24, 20, "/app/bin/ssh build"), proc(25, 20, "scp /app/log logs:x"),
		              proc(26, 20, 'run "/app"'), proc(27, 26, "ssh quoted"),
		              proc(28, 20, "run --work=/app"), proc(29, 28, "ssh assigned")]
		self.assertEqual(devices_for_agent(entry), ["Test box", "remote:assigned", "remote:logs", "remote:quoted"])

	def test_lock_markers_and_refresh(self):
		"""A directory owner and a file marker apply only to the named job and only until the next scan."""
		owner = tkit.write(os.path.join(P.proj, "box.lock", "owner"), "verify\n")
		marker = tkit.write(os.path.join(P.proj, "tablet.lock"), '{"job":"verify","note":"ver"}')
		self.addCleanup(os.remove, owner)
		self.addCleanup(os.remove, marker)
		cache = {}
		self.assertEqual(devices_for_agent(self.job, cache), ["Test box", "tablet"])
		self.assertEqual(devices_for_agent(dict(self.job, agent="ver"), cache), [])
		tkit.write(owner, "other\n")
		self.assertEqual(devices_for_agent(self.job, cache), ["Test box", "tablet"])
		self.listing.assert_called_once()
		self.assertEqual(devices_for_agent(self.job), ["tablet"])

	def test_manual_tags(self):
		"""Repeatable add, idempotent relink, manual update and clear leave automatic evidence intact."""
		args = ("--from", "lead", "verify", "checks", "--status", "docs/agent-status/verify.md")
		self.cli("agent-add", *args, "--device", "test-box", "--task", "1", "--device", "tablet")
		self.cli("agent-add", *args)
		self.cli("agent-device", "verify", "camera")
		self.cli("agent-device", "verify", "camera")
		M.write_procs([dict(M.read_procs()[0], worker_pid=20, worker_lstart="20")])
		for command in ("status-all", "procs"):
			text = self.cli(command)
			self.assertIn("[worker pid 20]", text)
			for label in ("Test box", "tablet", "camera"):
				self.assertEqual(text.count("[device: " + label + "]"), 1, text)
		self.rows.append(proc(25, 20, "ssh build verify"))
		self.cli("agent-device", "verify", "--clear")
		text = self.cli("procs")
		self.assertIn("[device: Test box]", text)
		self.assertEqual(text.count("[device:"), 1)
		self.assertNotIn("manual_devices", M.read_procs()[0])

	def test_invalid_device(self):
		"""An incomplete option or a login address must leave the registry untouched."""
		for args in (("--device",), ("--device", "--no-work-dir"), ("--device", "user@build"), ("--device", "192.0.2.3")):
			with self.assertRaises(SystemExit):
				self.cli("agent-add", "--from", "lead", "verify", "checks", "--status", "verify.md", *args)
			self.assertEqual(M.read_procs(), [])

	def test_restart(self):
		"""A fresh registration or a foreground successor must not inherit a previous run's devices."""
		M.write_procs([dict(self.job, done=True, manual_devices=["camera"])])
		self.cli("agent-add", "--from", "lead", "verify", "checks", "--status", "docs/agent-status/verify.md")
		self.assertNotIn("manual_devices", M.read_procs()[0])
		self.cli("agent-device", "verify", "camera")
		M._submod("agent_run")._record("verify", {"work_dir": P.tmp}, reopen=True)
		self.assertNotIn("manual_devices", M.read_procs()[0])

	def test_live_panels(self):
		"""One scan feeds the context, linked task and busy summary. Finished agents contribute nothing."""
		M.write_procs([dict(self.job, worker_pid=20, worker_lstart="20"), dict(self.job, worker_pid=21, worker_lstart="21", agent="second", manual_devices=["test-box", "tablet"]),
		               dict(self.job, agent="ended", done=True, manual_devices=["camera"])])
		self.rows.append(proc(24, 20, "ssh guest@build verify"))
		live = D.live_snapshot()
		self.listing.assert_called_once()
		ctx = api_panels._panel_context(live, None)["context"]
		self.assertEqual({a["name"]: a["devices"] for a in ctx["subagents"]}, {"verify": ["Test box"], "second": ["Test box", "tablet"]})
		self.assertEqual(api_panels._panel_tasks(live, None)["open"][0]["devices"], ["Test box", "tablet"])
		panel = json.loads(json.dumps(api_panels._panel_processes(live, None)))
		self.assertEqual(panel["rows"][0]["devices"], ["Test box"])
		self.assertEqual(panel["busy_devices"], [{"device": "Test box", "agents": ["second", "verify"]}, {"device": "tablet", "agents": ["second"]}])
		self.assertNotIn("guest@", json.dumps(panel))
		self.rows.pop()
		self.assertEqual(D.live_snapshot()["procs"][0]["devices"], [])
		self.assertNotIn("devices", M.read_procs()[0])


if __name__ == "__main__":
	unittest.main()
