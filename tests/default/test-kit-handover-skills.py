#!/usr/bin/env python3
"""Installer-generated provider handover files and Codex session detection (stdlib only)."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")


load = tkit.load_path


installer = load("session_master_installer", tkit.kit_path("installer", folder=KIT))
providers = load("session_master_providers", tkit.kit_path("providers", folder=KIT))
master = load("session_master_under_test", tkit.kit_path("master", folder=KIT))


class TestProviderHandoverSkills(unittest.TestCase):
	"""Generated provider takeover skills and Codex session detection."""
	def setUp(self):
		"""Point the home folder at a temporary one."""
		home = tempfile.TemporaryDirectory(prefix="smk-home-")
		self.addCleanup(home.cleanup)
		self.home = Path(home.name)
		env = mock.patch.dict(os.environ, HOME=home.name, USERPROFILE=home.name)
		env.start()
		self.addCleanup(env.stop)

	def test_provider_map_matches_supported_providers_and_codex_skill_is_discoverable(self):
		"""The provider map equals the supported providers; the Codex skill sits at its discoverable path and names the plugin steps when asked."""
		self.assertEqual(set(installer.PROVIDER_HANDOVER_SKILLS), set(providers.PROVIDERS))
		path, _ = installer.PROVIDER_HANDOVER_SKILLS["gpt"]
		self.assertEqual(path, ".agents/skills/handover-session-master/SKILL.md")
		content = installer._provider_handover_skill("gpt", "OpenAI Codex", notes=True)
		self.assertIn("name: handover-session-master\n", content)
		self.assertIn("# Session-master handover — OpenAI Codex", content)
		self.assertIn("master.py claim <session-name>", content)
		self.assertIn("q-requests", content)
		self.assertIn("improvements next", content)
		self.assertEqual(installer.PROVIDER_HANDOVER_SKILLS["kimi"], (".kimi-code/skills/handover-session-master/SKILL.md", "Kimi Code"))

	def test_takeover_paths(self):
		"""Both notes variants retain the claim, individual reads and ownership checks."""
		for notes in (False, True):
			text = installer._provider_handover_skill("gpt", "OpenAI Codex", notes=notes)
			for fragment in ("master.py claim <session-name>",
			                 "UNKNOWN", "proc-wait", "`inbox`", "`status-all`", "`t-list`", "`t-progress`", "`q-list`",
			                 "`q-list --master`", "ack N", "file-locks", "q-show N", "q-handled N"):
				self.assertIn(fragment, text)
			self.assertEqual("improvements queue" in text, notes)
			if notes:
				self.assertLess(text.index("improvements queue"), text.rindex("`t-list`"))

	def test_role_templates(self):
		"""The sample skill delegates startup to one checklist and the brief separates dispatch from worker instructions."""
		templates = Path(KIT, "templates")
		skill = (templates / "skill-template.md").read_text(encoding="utf-8")
		checklist = (templates / "master-handoff.md").read_text(encoding="utf-8").split("## Claim checklist")[1].split("## Work cycle")[0]
		self.assertIn("Claim checklist", skill)
		for command in ("todo-open.py", "q-list --master"):
			self.assertNotIn(command, skill)
			self.assertIn(command, checklist)
		master, worker = (templates / "brief-template.md").read_text(encoding="utf-8").split("```\n")[:2]
		for fragment in ("brief-launch JOB", "tool_input", "agent-run JOB FILE"):
			self.assertIn(fragment, master)
			self.assertNotIn(fragment, worker)
		for fragment in ("heavy run -- COMMAND", "q-request", "post", "JUDGEMENT CALLS"):
			self.assertIn(fragment, worker)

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
		self.assertTrue(all("${CODEX_PROJECT_DIR:-$PWD}" in c for c in commands))

	def test_dry_run_install_refresh_and_preserve_user_files(self):
		"""Dry runs write nothing; installs skip user-authored files and, without master_notes, omit the plugin steps."""
		with tempfile.TemporaryDirectory(prefix="smk-handover-") as root:
			buf = io.StringIO()
			with contextlib.redirect_stdout(buf):
				installer.install_provider_handover_skills(root, dry=True)
			self.assertEqual(buf.getvalue().count("would create "), 17)	# 7 skill pairs, the Claude mod and two self-compaction shims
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
						self.assertIn("%s %s; edits" % (installer.PROVIDER_SKILL_MARK, installer._kit_version(KIT)), content, provider)
						self.assertNotIn("q-requests", content, provider)
						self.assertNotIn("improvements next", content, provider)
						self.assertIn('m() { python3 -I session-master-kit/master.py "$@"; }', content, provider)

			generated_rel = installer.PROVIDER_HANDOVER_SKILLS["gpt"][0]
			generated_path = os.path.join(root, generated_rel)
			original = Path(generated_path).read_text(encoding="utf-8")
			with open(generated_path, "w", encoding="utf-8") as f:
				f.write("<!-- Generated by session-master-kit; edits may be replaced on kit upgrade. -->\nmanual addition\n")	# the mark without a version (before 11.1.0)
			with contextlib.redirect_stdout(io.StringIO()):
				installer.install_provider_handover_skills(root)
			with open(generated_path, encoding="utf-8") as f:
				self.assertEqual(f.read(), original)

	def test_only_wanted_skills(self):
		"""Deleted skills stay deleted; "takeover_skills" names the providers whose file is created."""
		def run(root):
			"""Install the skills into ROOT; return the output."""
			buf = io.StringIO()
			with contextlib.redirect_stdout(buf):
				installer.install_provider_handover_skills(root)
			return buf.getvalue()
		rel = {p: v[0] for p, v in installer.PROVIDER_HANDOVER_SKILLS.items()}
		with tempfile.TemporaryDirectory(prefix="smk-handover-") as root:
			self.assertNotIn("not created", run(root))
			os.remove(os.path.join(root, rel["kiro"]))
			self.assertIn("not created for: kiro (", run(root))
			self.assertFalse(os.path.exists(os.path.join(root, rel["kiro"])))
		with tempfile.TemporaryDirectory(prefix="smk-handover-") as root:
			os.makedirs(os.path.join(root, "session-master-kit"))
			with open(os.path.join(root, "session-master-kit", "session-master-config.json"), "w") as f:
				f.write('{takeover_skills: ["claude", "gpt"]}')
			run(root)
			self.assertEqual({r for r in rel.values() if os.path.exists(os.path.join(root, r))}, {rel["claude"], rel["gpt"]})

	def test_upgrade_project_and_home_skills(self):
		"""An upgrade replaces the old generated handover skills and keeps other files."""
		def run(dry=False):
			"""Install the skills into the project; return the output."""
			buf = io.StringIO()
			with contextlib.redirect_stdout(buf):
				installer.install_provider_handover_skills(str(project), dry=dry)
			return buf.getvalue()
		with tempfile.TemporaryDirectory(prefix="smk-handover-") as root:
			project = Path(root)
			paths = {p: v[0] for p, v in installer.PROVIDER_HANDOVER_SKILLS.items()}
			shared = {"gpt", "gemini", "cursor", "cline", "windsurf", "ollama"}
			old = []
			for p, rel in paths.items():
				legacy = "session-master-handover" + ("-" + p if p in shared else "")
				for base in (project, self.home):
					path = base / rel.replace("handover-session-master", legacy)
					path.parent.mkdir(parents=True, exist_ok=True)
					path.write_text("<!-- Generated by session-master-kit; edits may be replaced on kit upgrade. -->\n")
					old.append(path)
			extra = old[0].with_name("notes.txt")
			extra.write_text("keep")
			self.assertEqual(run(True).count("would remove "), len(old))
			self.assertTrue(all(path.exists() for path in old))
			self.assertEqual(run().count("create "), 31)	# 14 skill pairs and three companion files
			self.assertFalse(any(path.exists() for path in old))
			self.assertEqual(extra.read_text(), "keep")
			for base in (project, self.home):
				for p, rel in paths.items():
					text = (base / rel).read_text(encoding="utf-8")
					emergency = (base / rel.replace("handover-session-master", "handover-session-master-emergency")).read_text(encoding="utf-8")
					self.assertIn("name: handover-session-master-emergency\n", emergency, p)
					self.assertLess(emergency.index("emergency.sh stop"), emergency.index("master.py claim"))
					self.assertIn("Wait for the user", emergency)
					self.assertNotIn("t-list", emergency)
					self.assertEqual(text.splitlines()[1], "name: handover-session-master", p)
					self.assertNotIn("session-master-handover", text)
					self.assertIn("/read .aider/handover-session-master.md", text)
					if p in shared:
						self.assertEqual(rel, ".agents/skills/handover-session-master/SKILL.md")
			self.assertEqual(run(), "")

	def test_legacy_selection_and_unmarked_files(self):
		"""Old generated skills are removed and an unmarked personal file is kept."""
		with tempfile.TemporaryDirectory(prefix="smk-handover-") as root, contextlib.redirect_stdout(io.StringIO()):
			project = Path(root)
			old = project / ".agents/skills/session-master-handover-cursor/SKILL.md"
			old.parent.mkdir(parents=True)
			old.write_text("<!-- Generated by session-master-kit 11.1.0; edits may be replaced on kit upgrade. -->\n")
			manual = self.home / ".codex/skills/session-master-handover-gpt/SKILL.md"
			manual.parent.mkdir(parents=True)
			manual.write_text("personal")
			installer.install_provider_handover_skills(root)
			self.assertFalse(old.parent.exists())
			self.assertEqual(set(project.rglob("*.md")), {project / (".agents/skills/handover-session-master%s/SKILL.md" % suffix) for suffix in ("", "-emergency")})
			self.assertEqual(manual.read_text(), "personal")
			self.assertEqual(list(self.home.rglob("*.md")), [manual])

	def test_recovery_omits_skills(self):
		"""Verify recovery backups exclude handover skills and installation replaces obsolete ones."""
		with tempfile.TemporaryDirectory(prefix="smk-handover-") as root, contextlib.redirect_stdout(io.StringIO()):
			dest = os.path.join(root, "session-master-kit")
			os.mkdir(dest)
			store = os.path.join(root, "previous")
			paths = [Path(root) / ".agents/skills" / ("session-master-handover-" + p) / "SKILL.md" for p in ("gpt", "cline")]
			home = self.home / ".codex/skills/session-master-handover-gpt/SKILL.md"
			for path in paths + [home]:
				path.parent.mkdir(parents=True)
				path.write_text("<!-- Generated by session-master-kit 11.1.0; edits may be replaced on kit upgrade. -->\n")
			before = installer._keep_previous(store, dest, [], [])
			installer.install_provider_handover_skills(root)
			self.assertFalse(any(path.exists() for path in paths + [home]))
			self.assertNotIn("skills", before)
			self.assertTrue(installer._generated_skills(root))
			self.assertTrue((self.home / ".codex/skills/handover-session-master/SKILL.md").exists())
			self.assertFalse(home.exists())

	def test_manual_and_missing_hooks(self):
		"""The manual lands in the kit folder; missing hook entries are listed until `setup` has merged them, with their own options kept."""
		kit = os.path.join(os.path.dirname(KIT), "session-master-kit")
		prov = providers.provider("claude")
		with tempfile.TemporaryDirectory(prefix="smk-handover-") as root, mock.patch.object(installer, "M", master), mock.patch.object(master, "KIT_DIR", kit):
			def run(call, *args):
				"""Return the output of CALL(root, ARGS)."""
				buf = io.StringIO()
				with contextlib.redirect_stdout(buf):
					call(root, *args)
				return buf.getvalue()
			self.assertIn("would copy", run(installer.install_manual, True))
			self.assertEqual(os.listdir(root), [])
			self.assertIn("new session-master-kit/INSTRUCTIONS.md", run(installer.install_manual))
			self.assertEqual(run(installer.install_manual), "")
			self.assertEqual(installer.kit_payload(os.path.join(root, "session-master-kit")), [])
			self.assertEqual(run(installer.missing_hooks), "")	# no settings file: nothing to compare
			path = os.path.join(root, prov.hook_file("claude"))
			os.makedirs(os.path.dirname(path))
			with open(path, "w") as f:
				f.write("{}")
			out = run(installer.missing_hooks)
			self.assertIn("PreToolUse: ", out)
			self.assertIn(" --provider claude", out)
			with open(os.path.join(kit, "templates", "hooks." + prov.hook_template("claude") + ".example.json"), encoding="utf-8") as f:
				data = json.load(f)
			data["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 99
			with open(path, "w") as f:
				json.dump(data, f)
			self.assertEqual(run(installer.missing_hooks), "")
			with open(path, "w") as f:
				f.write("not json")
			self.assertEqual(run(installer.missing_hooks), "")

	def test_codex_session_pid_fallback(self):
		"""Check: codex session pid fallback."""
		with mock.patch.dict(os.environ, {"CODEX_SESSION_PID": "1234", "SESSION_MASTER_PROVIDER": ""}, clear=True):
			with mock.patch.object(master, "ps", return_value=None), mock.patch.object(master, "alive", return_value=True):
				self.assertEqual(master.session_pid_and_provider(start=9999), (1234, "gpt"))


if __name__ == "__main__":
	unittest.main(verbosity=2)
