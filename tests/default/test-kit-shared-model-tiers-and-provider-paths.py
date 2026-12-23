#!/usr/bin/env python3
"""Tests that each value has one source: the model tier of dashboard.py and context_tuning.py (providers.family_tier), the state/project/
transcript folders of the registry, and lenient decoding of `ps` output in platform_compat.py.
Usage: python3 -I tests/default/test-kit-shared-model-tiers-and-provider-paths.py [KIT_ROOT]"""
import importlib.util, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"


def load(name, path):
	"""Import the module file PATH as NAME."""
	return tkit.load_path(name, str(path), register=True)


P = load("smk_one_source_providers", Path(tkit.kit_path("providers", folder=KIT)))
CT = load("smk_one_source_ct", Path(tkit.kit_path("context_tuning", folder=KIT)))
DASH = load("smk_one_source_dash", Path(tkit.kit_path("dashboard", folder=KIT)))
PC = P.PC


class Tiers(unittest.TestCase):
	"""Both tier callers decide through providers.family_tier."""

	def test_same_tier(self):
		"""dashboard._model_tier and context_tuning.model_tier agree for opus, sonnet, haiku, fable, mini, flash, nano and an unknown id."""
		tiers = P.model_tiers(None, None)
		names = ["opus", "sonnet", "haiku", "fable", "mini", "flash", "nano", "zzz-unknown"]
		got = {}
		for name in names:
			ct = CT.model_tier(name, P.infer_provider_from_model(name) or P.DEFAULT_PROVIDER, tiers)
			dash = DASH._model_tier(name)
			self.assertEqual(ct if ct != "default" else "", dash, name)
			got[name] = (ct, dash)
		for name, tier in {"opus": "top", "sonnet": "mid", "haiku": "light", "fable": "deep", "nano": "light", "zzz-unknown": ""}.items():
			self.assertEqual(P.family_tier(name), tier, name)
		self.assertEqual((P.family_tier("gemini-9-pro"), P.family_tier("gemini-9-flash"), P.family_tier("gpt-9-mini")), ("", "light", "light"))
		self.assertEqual((P.family_tier("mini"), P.family_tier("flash")), ("light", "light"))	# a provider's tier table can still say mid
		print("tiers (context_tuning, dashboard):", got)

	def test_families(self):
		"""model_family finds opus/sonnet/haiku inside a full model id."""
		self.assertEqual(P.model_family("claude-opus-4-1"), "opus")
		self.assertIsNone(P.model_family("gpt-5"))


class Folders(unittest.TestCase):
	"""The registry resolves the folders the copied expressions did."""

	def test_state_and_transcripts(self):
		"""state_dir keeps ~/.cache/claude-master/<folder>; claude_projects_dir keeps the old path rule."""
		env = {k: v for k, v in os.environ.items() if not k.endswith("_MASTER_DIR") and not k.endswith("_TRANSCRIPTS_DIR") and not k.endswith("CONFIG_DIR")}
		with mock.patch.dict(os.environ, env, clear=True):
			old = os.path.expanduser("~/.cache/claude-master/proj")
			self.assertEqual(P.state_dir("/x/proj", {}), old)
			import re
			self.assertEqual(P.claude_projects_dir("/x/proj"), os.path.join(os.path.expanduser("~/.claude"), "projects", re.sub(r"[^A-Za-z0-9]", "-", "/x/proj")))
			print("state:", old, "->", P.state_dir("/x/proj", {}))
		with mock.patch.dict(os.environ, {"CLAUDE_MASTER_DIR": "/tmp/zz"}):
			self.assertEqual(P.state_dir("/x/proj", {}), os.path.abspath("/tmp/zz"))
		with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": "/tmp/pp", "SESSION_MASTER_PROJECT_DIR": ""}):
			self.assertEqual(P.env_project_dir(), os.path.abspath("/tmp/pp"))


class ChildEnv(unittest.TestCase):
	"""Registry helpers for child processes, the search index folder, the host folder and the leftover providers.py notice."""

	def test_child_env(self):
		"""child_env sets the neutral and the DEFAULT_PROVIDER names for project, state and pid, and only the given ones."""
		env = P.child_env("/p", "/s", 42, base={"X": "1"})
		self.assertEqual(env, {"X": "1", "SESSION_MASTER_PROJECT_DIR": "/p", "CLAUDE_PROJECT_DIR": "/p", "SESSION_MASTER_DIR": "/s",
		                       "CLAUDE_MASTER_DIR": "/s", "SESSION_MASTER_PID": "42", "CLAUDE_SESSION_PID": "42"})
		self.assertEqual(P.child_env(project="/p", base={}), {"SESSION_MASTER_PROJECT_DIR": "/p", "CLAUDE_PROJECT_DIR": "/p"})
		self.assertIn("PATH", sorted(P.child_env(project="/p")))	# default base = os.environ

	def test_env_rag_dir(self):
		"""SESSION_MASTER_RAG_DIR wins over the CLAUDE_RAG_DIR alias; none set -> None."""
		clean = {k: v for k, v in os.environ.items() if not k.endswith("RAG_DIR")}
		with mock.patch.dict(os.environ, clean, clear=True):
			self.assertIsNone(P.env_rag_dir())
			os.environ["CLAUDE_RAG_DIR"] = "/old"
			self.assertEqual(P.env_rag_dir(), "/old")
			os.environ["SESSION_MASTER_RAG_DIR"] = "/new"
			self.assertEqual(P.env_rag_dir(), "/new")

	def test_default_project_dir(self):
		"""default_project_dir is the first project folder of DEFAULT_PROVIDER; config_paths looks there first."""
		self.assertEqual(P.default_project_dir(), P.provider(P.DEFAULT_PROVIDER).PROJECT_DIRS[0])
		with tempfile.TemporaryDirectory() as tmp:
			os.makedirs(os.path.join(tmp, P.default_project_dir()))
			cfg = os.path.join(tmp, P.default_project_dir(), "session-master-config.json")
			Path(cfg).write_text("{}", encoding="utf-8")
			self.assertEqual(P.config_paths(tmp), [cfg])

	def test_installer_leftover_providers_py(self):
		"""An install over a folder with an old providers.py says what it means (and does not delete it)."""
		with tempfile.TemporaryDirectory() as tmp:
			kit = os.path.join(tmp, "session-master-kit")
			os.makedirs(kit)
			Path(kit, "providers.py").write_text("", encoding="utf-8")
			out = subprocess.run([sys.executable, "-I", tkit.kit_path("installer", folder=KIT), "install", tmp, "--dry-run"], stdout=subprocess.PIPE,
			                     stderr=subprocess.STDOUT, universal_newlines=True).stdout
			self.assertIn("providers.py is the registry of an older kit", out)
			self.assertTrue(os.path.isfile(os.path.join(kit, "providers.py")))


@unittest.skipUnless(os.name == "posix", "ps")
class PsDecoding(unittest.TestCase):
	"""A command line that is not UTF-8 does not empty the process table."""

	def test_non_utf8_ps(self):
		"""_rows_ps keeps the rows when a command line holds invalid UTF-8 bytes."""
		line = b"  123     1       01:00 Mon Jan  1 00:00:00 2024 /bin/x \xff\xfe bad\n  124     1       01:00 Mon Jan  1 00:00:00 2024 /bin/y ok\n"
		res = subprocess.CompletedProcess([], 0, stdout=line, stderr=b"")
		real = subprocess.run

		def fake(args, **kw):
			"""Run the real subprocess.run with the kwargs, then decode the fake bytes the way the caller asked."""
			enc, err = kw.get("encoding"), kw.get("errors")
			if enc:
				return subprocess.CompletedProcess(args, 0, stdout=line.decode(enc, err or "strict"), stderr="")
			if kw.get("text"):
				return subprocess.CompletedProcess(args, 0, stdout=line.decode("utf-8"), stderr="")
			return res
		with mock.patch.object(PC.subprocess, "run", fake):
			rows = PC._rows_ps()
		self.assertEqual([r["pid"] for r in rows], [123, 124])


if __name__ == "__main__":
	unittest.main(verbosity=2)
