#!/usr/bin/env python3
"""Installer-generated provider handover files and Codex session detection (stdlib only)."""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")


def load(name, path):
	"""Import the module NAME from PATH and return it."""
	spec = importlib.util.spec_from_file_location(name, path)
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


installer = load("session_master_installer", os.path.join(KIT, "installer.py"))
providers = load("session_master_providers", os.path.join(KIT, "providers.py"))
master = load("session_master_under_test", os.path.join(KIT, "master.py"))


class TestProviderHandoverSkills(unittest.TestCase):
	"""Generated provider takeover skills and Codex session detection."""
	def test_provider_map_matches_supported_providers_and_codex_skill_is_discoverable(self):
		"""The provider map equals the supported providers; the Codex skill sits at its discoverable path and names the plugin steps when asked."""
		self.assertEqual(set(installer.PROVIDER_HANDOVER_SKILLS), set(providers.PROVIDERS))
		path, _ = installer.PROVIDER_HANDOVER_SKILLS["gpt"]
		self.assertEqual(path, ".agents/skills/session-master-handover-gpt/SKILL.md")
		content = installer._provider_handover_skill("gpt", "OpenAI Codex", notes=True)
		self.assertIn("name: session-master-handover-gpt", content)
		self.assertIn("# Session-master handover — OpenAI Codex", content)
		self.assertIn("master.py claim <session-name>", content)
		self.assertIn("q-requests", content)
		self.assertIn("improvements next", content)

	def test_codex_hook_example_does_not_require_undocumented_project_env(self):
		"""Check: codex hook example does not require undocumented project env."""
		with open(os.path.join(KIT, "templates", "hooks.codex.example.json"), encoding="utf-8") as f:
			hooks = json.load(f)
		commands = []
		def collect(value):
			"""Append every `command` string found in VALUE (nested) to the commands list."""
			if isinstance(value, dict):
				commands.extend(v for k, v in value.items() if k == "command" and isinstance(v, str))
				for v in value.values(): collect(v)
			elif isinstance(value, list):
				for v in value: collect(v)
		collect(hooks)
		self.assertGreaterEqual(len(commands), 4)
		self.assertTrue(all("${CODEX_PROJECT_DIR:-$(git rev-parse --show-toplevel)}" in c for c in commands))

	def test_dry_run_install_refresh_and_preserve_user_files(self):
		"""Dry runs write nothing; installs skip user-authored files and, without master_notes, omit the plugin steps."""
		with tempfile.TemporaryDirectory(prefix="smk-handover-") as root:
			buf = io.StringIO()
			with contextlib.redirect_stdout(buf):
				installer.install_provider_handover_skills(root, dry=True)
			self.assertEqual(buf.getvalue().count("would create "), len(providers.PROVIDERS))
			self.assertEqual(os.listdir(root), [])

			manual_rel = installer.PROVIDER_HANDOVER_SKILLS["claude"][0]
			manual_path = os.path.join(root, manual_rel)
			os.makedirs(os.path.dirname(manual_path), exist_ok=True)
			with open(manual_path, "w", encoding="utf-8") as f:
				f.write("project-authored instructions\n")
			empty_rel = installer.PROVIDER_HANDOVER_SKILLS["aider"][0]
			empty_path = os.path.join(root, empty_rel)
			os.makedirs(os.path.dirname(empty_path), exist_ok=True)
			open(empty_path, "w").close()

			buf = io.StringIO()
			with contextlib.redirect_stdout(buf):
				installer.install_provider_handover_skills(root)
			self.assertIn("kept    " + manual_rel, buf.getvalue())
			self.assertIn("kept    " + empty_rel, buf.getvalue())
			with open(manual_path, encoding="utf-8") as f:
				self.assertEqual(f.read(), "project-authored instructions\n")
			self.assertEqual(os.path.getsize(empty_path), 0)
			for provider, (rel, _) in installer.PROVIDER_HANDOVER_SKILLS.items():
				path = os.path.join(root, rel)
				self.assertTrue(os.path.isfile(path), provider)
				if provider not in ("claude", "aider"):
					with open(path, encoding="utf-8") as f:
						content = f.read()
						self.assertIn(installer.PROVIDER_SKILL_MARK, content, provider)
						self.assertNotIn("q-requests", content, provider)
						self.assertNotIn("improvements next", content, provider)

			generated_rel = installer.PROVIDER_HANDOVER_SKILLS["gpt"][0]
			generated_path = os.path.join(root, generated_rel)
			with open(generated_path, "w", encoding="utf-8") as f:
				f.write(installer.PROVIDER_SKILL_MARK + "\nmanual addition\n")
			with contextlib.redirect_stdout(io.StringIO()):
				installer.install_provider_handover_skills(root)
			with open(generated_path, encoding="utf-8") as f:
				self.assertEqual(f.read(), installer._provider_handover_skill("gpt", "OpenAI Codex"))

	def test_codex_session_pid_fallback(self):
		"""Check: codex session pid fallback."""
		with mock.patch.dict(os.environ, {"CODEX_SESSION_PID": "1234", "SESSION_MASTER_PROVIDER": ""}, clear=True):
			with mock.patch.object(master, "ps", return_value=None), mock.patch.object(master, "alive", return_value=True):
				self.assertEqual(master.session_pid_and_provider(start=9999), (1234, "gpt"))


if __name__ == "__main__":
	unittest.main(verbosity=2)
