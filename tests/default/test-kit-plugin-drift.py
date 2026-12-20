"""Offline plugin drift checks for install previews, example records and master claims."""
import hashlib
import io
import json
import os
import sys
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit
sys.path.pop(0)


class PluginDrift(unittest.TestCase):
	"""Compare disposable checkout and project folders and exercise migration in isolation."""

	def setUp(self):
		"""Give the install and claim paths the same private state and separate kit folders."""
		fixture = tkit.temp_project("plugin-drift-")
		stack = ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(patch.dict(os.environ, fixture.env, clear=True))
		self.root = Path(fixture.proj)
		self.record = Path(fixture.state, "plugin-examples.json")
		self.kit = self.root / tkit.KIT_FOLDER
		self.plugins = self.kit / "plugins"
		self.plugins.mkdir(parents=True)
		self.config = {"state_dir": str(self.record.parent)}
		(self.kit / "session-master-config.json").write_text(json.dumps(self.config), encoding="utf-8")
		self.source = Path(fixture.tmp, "checkout", tkit.KIT_FOLDER)
		self.source.mkdir(parents=True)
		self.examples = self.source.parent / "examples" / "plugins"
		self.examples.mkdir(parents=True)
		master = tkit.load("master", register=True)
		self.installer = master._submod("installer")
		stack.enter_context(patch.object(master, "KIT_DIR", str(self.source)))
		from smk.pluginhost import drift
		self.drift = drift

	def report(self, dry=True):
		"""Run just the installer's reporting step, including its normal record handling."""
		with redirect_stdout(io.StringIO()) as output:
			self.installer.plugin_differences(str(self.root), dry=dry)
		return output.getvalue()

	def hint(self, config=None):
		"""Capture the claim hint without a checkout or a running provider."""
		with redirect_stdout(io.StringIO()) as output:
			self.drift.claim_line(str(self.root), str(self.kit), config or {}, str(self.record.parent))
		return output.getvalue()

	def test_preview(self):
		"""Check exact, new, missing and changed files alongside both hook reports."""
		templates = self.source / "templates"
		templates.mkdir()
		template = templates / "hooks.claude.example.json"
		template.write_bytes(Path(tkit.KIT, "templates", template.name).read_bytes())
		settings = self.root / ".claude" / "settings.json"
		settings.write_bytes(b'{"hooks": {}}')
		(self.plugins / "same.py").write_bytes(b"same\r\n")
		(self.examples / "same.py").write_bytes(b"same\r\n")
		self.assertEqual(self.report(), "")
		(self.examples / "new.py").write_bytes(b"new")
		(self.plugins / "custom.py").write_bytes(b"raise RuntimeError")
		(self.plugins / "changed.py").write_bytes(b"local")
		(self.examples / "changed.py").write_bytes(b"shipped")
		with patch.object(self.installer, "running_processes"):
			for hook in ("does not have", "hooks: complete, nothing to merge"):
				with redirect_stdout(io.StringIO()) as output:
					self.assertEqual(self.installer.install_kit(str(self.root), dry=True), 0)
				text = output.getvalue()
				self.assertIn(hook, text)
				self.assertNotIn("same.py", text)
				self.assertIn("new.py [missing (optional example)]", text)
				self.assertIn("custom.py [local only]", text)
				self.assertIn("changed.py [unknown baseline]", text)
				self.assertEqual(text.count(" --diff "), 1)
				self.assertFalse(self.record.exists())
				settings.write_bytes(template.read_bytes())

	def test_optional_claim(self):
		"""Keep absent examples in previews and warn only for relevant files on claim."""
		for i in range(11):
			(self.examples / ("extra%d.py" % i)).write_bytes(b"shipped")
		self.assertEqual(self.report(False).count("missing (optional example)"), 11)
		before = self.record.read_bytes()
		self.assertEqual(self.hint(), "")
		config = {"plugins": {"enabled": ["extra0"], "files": ["extra1.py"]}}
		self.assertEqual(self.hint(config).strip(), "Project plugin drift: missing: extra0.py, extra1.py")
		self.assertEqual(self.record.read_bytes(), before)

	def test_upgrade(self):
		"""Retain evidence for unchanged copies through repeated previews, upgrades and claims."""
		example, plugin = self.examples / "sample.py", self.plugins / "sample.py"
		example.write_bytes(b"one")
		plugin.write_bytes(b"one")
		self.assertEqual(self.report(False), "")
		self.assertEqual(json.loads(self.record.read_text()), {"sample.py": hashlib.sha256(b"one").hexdigest(),
		                                                      "_installed": ["sample.py"]})
		self.assertEqual(self.hint(), "")
		for step, version in enumerate((b"two", b"two", b"three")):
			example.write_bytes(version)
			before = self.record.read_bytes()
			preview = self.report()
			self.assertIn("outdated", preview)
			self.assertEqual("equals the example of the previous install" in preview, step == 0)
			self.assertIn(" --diff ", preview)
			self.assertEqual(self.report(), preview)
			self.assertEqual(self.record.read_bytes(), before)
			self.assertIn("outdated", self.report(False))
			after = self.record.read_bytes()
			hint = self.hint()
			self.assertIn("outdated: sample.py", hint)
			self.assertEqual(self.hint(), hint)
			self.assertEqual(self.record.read_bytes(), after)
			self.assertEqual(plugin.read_bytes(), b"one")
		plugin.write_bytes(b"my changes")
		self.assertIn("local edits: sample.py", self.hint())
		self.assertIn("has local edits", self.report(False))
		self.assertEqual(plugin.read_bytes(), b"my changes")
		plugin.write_bytes(example.read_bytes())
		self.assertEqual(self.hint(), "")
		self.assertEqual(self.report(), "")
		plugin.unlink()
		self.assertIn("missing", self.hint())
		self.assertIn("missing", self.report())
		self.assertFalse(plugin.exists())

	def test_stock_progress_preview_with_stale_record(self):
		"""Recognize a stock migration candidate despite an older example record, without replacing local edits."""
		progress = self.plugins / "task_progress.py"
		progress.write_bytes(b'connection = api.sqlite("task_progress.db")')
		(self.examples / progress.name).write_bytes(b"new example")
		self.record.parent.mkdir(exist_ok=True)
		self.record.write_text(json.dumps({progress.name: "f" * 64}), encoding="utf-8")
		before = self.record.read_bytes(), progress.read_bytes()
		with patch("smk.install.ledger_upgrade.hashlib") as hashes:
			hashes.sha256.return_value.hexdigest.return_value = "3ebe3f8b0a09b12ef4eb69758540a23c51cc928d9c56017af212308aa4236c11"
			self.assertIn("task_progress.py [stock plugin, will be upgraded]", self.report())
		self.assertIn("task_progress.py [has local edits]", self.report())
		self.assertEqual((self.record.read_bytes(), progress.read_bytes()), before)

	def test_progress_migration(self):
		"""Preview old stock, report the migrated exact match quietly, and preserve custom files."""
		progress = self.plugins / "task_progress.py"
		stock = b'connection = api.sqlite("task_progress.db")'
		shipped = Path(tkit.KIT).parent / "examples" / "plugins" / progress.name
		(self.examples / progress.name).write_bytes(shipped.read_bytes())
		progress.write_bytes(stock)
		example, custom = self.examples / "sample.py", self.plugins / "sample.py"
		example.write_bytes(b"new example")
		custom.write_bytes(b"local edits\r\n")
		custom.chmod(0o640)
		os.utime(custom, (100, 100))
		metadata = (custom.stat().st_mode, custom.stat().st_mtime_ns)
		self.record.parent.mkdir(exist_ok=True)
		self.record.write_text(json.dumps({progress.name: hashlib.sha256(stock).hexdigest(),
		                                   custom.name: hashlib.sha256(b"old example").hexdigest()}), encoding="utf-8")
		before = self.record.read_bytes()
		# The caller's state override belongs to another project, even when its value is set.
		caller = self.root / "caller-state"
		caller.mkdir()
		caller_record = caller / self.record.name
		caller_record.write_bytes(b'{"marker": "caller"}')
		with patch.dict(os.environ, {"SESSION_MASTER_DIR": str(caller)}), ExitStack() as stack:
			for name in ("_copy_kit", "install_manual", "running_processes", "install_provider_handover_skills", "_upgrade_notes"):
				stack.enter_context(patch.object(self.installer, name))
			with redirect_stdout(io.StringIO()) as preview:
				self.assertEqual(self.installer.install_kit(str(self.root), dry=True, report_hooks=False), 0)
			self.assertIn("task_progress.py [equals the example of the previous install (outdated)]", preview.getvalue())
			self.assertNotIn("would convert", preview.getvalue())
			self.assertEqual(progress.read_bytes(), stock)
			self.assertEqual(self.record.read_bytes(), before)
			self.assertIn("has local edits", preview.getvalue())
			local_progress = stock + b"\n# local changes"
			progress.write_bytes(local_progress)
			with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as failed:
				self.assertEqual(self.installer.install_kit(str(self.root), self_test=False, report_hooks=False), 1)
			self.assertIn("Local progress writer", failed.getvalue())
			self.assertEqual(progress.read_bytes(), local_progress)
			self.assertEqual(self.record.read_bytes(), before)
			progress.write_bytes(stock)
			with redirect_stdout(io.StringIO()) as installed:
				self.assertEqual(self.installer.install_kit(str(self.root), self_test=False, report_hooks=False), 0)
			self.assertIn("Updated stock progress plugin", installed.getvalue())
			self.assertNotIn("task_progress.py [", installed.getvalue())
			self.assertIn("sample.py [has local edits]", installed.getvalue())
		self.assertEqual(progress.read_bytes(), shipped.read_bytes())
		self.assertEqual(json.loads(self.record.read_text())[progress.name], hashlib.sha256(shipped.read_bytes()).hexdigest())
		self.assertNotIn(progress.name, self.hint())
		self.assertIn("local edits: sample.py", self.hint())
		self.assertEqual(custom.read_bytes(), b"local edits\r\n")
		self.assertEqual((custom.stat().st_mode, custom.stat().st_mtime_ns), metadata)
		self.assertEqual(caller_record.read_bytes(), b'{"marker": "caller"}')

	def test_unknown(self):
		"""Keep missing or malformed baselines distinct from proof of edits."""
		(self.plugins / "sample.py").write_bytes(b"local")
		(self.examples / "sample.py").write_bytes(b"example")
		self.assertIn("unknown baseline", self.hint())
		self.assertFalse(self.record.exists())
		self.record.parent.mkdir(exist_ok=True)
		for data in (b"{", b"[]", b'{"sample.py": null}', b'{"sample.py": "bad"}'):
			self.record.write_bytes(data)
			self.assertIn("unknown baseline", self.hint())
			self.assertIn("unknown baseline", self.report())
			self.assertEqual(self.record.read_bytes(), data)

	def test_unreadable(self):
		"""Report a non-file at a plugin path without opening it or suggesting a diff."""
		(self.examples / "sample.py").write_bytes(b"example")
		self.report(False)
		(self.plugins / "sample.py").mkdir()
		for text in (self.report(), self.hint()):
			self.assertIn("unknown (unreadable file)", text)
			self.assertNotIn("--diff", text)

	def test_config(self):
		"""Use configured directories, explicit files and enabled names without loading helpers."""
		(self.examples / "exact.py").write_bytes(b"exact")
		self.report(False)
		(self.root / "extra").mkdir()
		(self.root / "extra" / "exact.py").write_bytes(b"exact")
		(self.root / "extra" / "_shared.py").write_bytes(b"helper")
		(self.root / "custom.py").write_bytes(b"local")
		config = dict(self.config, plugins={"dirs": ["extra"], "files": ["custom.py", "absent.py"], "enabled": ["required"]})
		(self.kit / "session-master-config.json").write_text(json.dumps(config), encoding="utf-8")
		for text in (self.report(), self.hint(config)):
			self.assertIn("required.py", text)
			self.assertIn("absent.py", text)
			self.assertIn("custom.py", text)
			self.assertNotIn("exact.py", text)
			self.assertNotIn("_shared.py", text)

	def test_claim(self):
		"""Keep the hook warning, registration and plugin callbacks even if inspection fails."""
		from smk.cli import claim
		(self.plugins / "custom.py").write_bytes(b"local")
		for error in (None, PermissionError("denied")):
			with ExitStack() as stack:
				for name in ("master_lock", "inbox", "overview", "unregistered", "handover", "signals", "lessons_claim_lines"):
					stack.enter_context(patch.object(claim, name))
				claim.master_lock.take_lock.return_value = (123, 1, "fixture", [])
				claim.inbox.read_inbox.return_value = ([], 0)
				services = {name: Mock() for name in ("machine_runs", "ledger", "maintenance")}
				stack.enter_context(patch.object(claim, "_submod", side_effect=services.get))
				stack.enter_context(patch.multiple(claim.home, PROJECT=str(self.root), KIT_DIR=str(self.kit),
				                                   CONFIG={}, STATE=str(self.record.parent)))
				if error:
					stack.enter_context(patch.object(self.drift, "compare", side_effect=error))
				with redirect_stdout(io.StringIO()) as output:
					claim.claim("lead")
				self.assertIn("unavailable" if error else "custom.py", output.getvalue())
				claim.master_lock.take_lock.assert_called_once_with("lead")
				services["maintenance"].hook_warning_line.assert_called_once_with()
				services["machine_runs"].register.assert_called_once_with("lead", 123, 1, "fixture")
				claim.signals.show.assert_called_once_with("claim")


if __name__ == "__main__":
	unittest.main()
