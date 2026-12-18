#!/usr/bin/env python3
"""Sample configuration and offline tour: the sample session-master-config.json is safe to copy (no fixed state folder, sibling source or
test command is active; two same-named projects get separate inboxes and copies; explicit paths still win; setup prints the resolved
folders) and examples/tour.py (event order, code links, empty home, no provider, nothing written)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from setup_fixture import KIT, ROOT, SetupCase

SAMPLE = ROOT / "session-master-config.json"
STATE_SNIPPET = (
	"import sys, importlib.util\n"
	"spec = importlib.util.spec_from_file_location('kit_providers', sys.argv[1] + '/providers/__init__.py')\n"
	"P = importlib.util.module_from_spec(spec); sys.modules['kit_providers'] = P; spec.loader.exec_module(P)\n"
	"project = sys.argv[2]\n"
	"cfg = P.load_config(project, project + '/session-master-kit')\n"
	"print(P.claim_state_dir(project, cfg)[0])\n")


class SampleConfig(SetupCase):
	"""The shipped sample, copied as it is, changes no location."""

	def project_with_sample(self, name, parent, text=None):
		"""Create PARENT/NAME/session-master-kit/session-master-config.json from the sample (or TEXT); return the project path."""
		project = self.base / parent / name
		(project / "session-master-kit").mkdir(parents=True)
		(project / "session-master-kit" / "session-master-config.json").write_text(text if text is not None else SAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
		return project

	def state(self, project):
		"""Return the state folder of PROJECT as a process of that project resolves and claims it."""
		return self.command(sys.executable, "-I", "-c", STATE_SNIPPET, KIT, project).strip()

	def test_no_active_location_in_sample(self):
		"""Sample: no active state_dir, copies block, test command or master-only command."""
		spec = importlib_spec()
		cfg = spec.json5_load(str(SAMPLE))
		for key in ("state_dir", "copies", "master_only_commands", "private_marker"):
			self.assertNotIn(key, cfg, key)
		self.assertNotIn("verify", cfg["feedback_ledger"])
		self.assertNotIn("heavy_commands", cfg["machine"])
		self.assertNotIn("busy", cfg["tooling"])

	def test_same_name_projects_are_separate(self):
		"""Two projects of one folder name with the sample copied get separate state folders, inboxes and copies."""
		a = self.project_with_sample("shop", "one")
		b = self.project_with_sample("shop", "two")
		sa, sb = self.state(a), self.state(b)
		self.assertNotEqual(sa, sb)
		self.assertEqual(self.state(a), sa)
		lines = {}
		for key, project in (("a", a), ("b", b)):
			out = self.setup(str(project), "--dry-run", "--provider", "claude")
			lines[key] = {l.split(": ", 1)[0]: l.split(": ", 1)[1] for l in out.splitlines() if l.startswith(("State folder: ", "Inbox: ", "Copies: "))}
			self.assertEqual(set(lines[key]), {"State folder", "Inbox", "Copies"}, out)
		for name in ("State folder", "Inbox", "Copies"):
			self.assertNotEqual(lines["a"][name], lines["b"][name], name)
		self.assertEqual(Path(lines["a"]["Inbox"]).parent, Path(lines["a"]["State folder"]))
		self.assertEqual(Path(lines["a"]["Copies"]).parts[:len(Path(lines["a"]["State folder"]).parts)], Path(lines["a"]["State folder"]).parts)

	def test_explicit_paths_win(self):
		"""Explicit state_dir and copies.dir written by the user replace the defaults."""
		fixed = str(self.base / "fixed-state")
		copies = str(self.base / "fixed-copies")
		text = SAMPLE.read_text(encoding="utf-8").replace("{\n\t// Optional display name", "{\n\tstate_dir: %s,\n\tcopies: { dir: %s },\n\t// Optional display name" % (json.dumps(fixed), json.dumps(copies + "/{job}/repo")), 1)
		self.assertIn("fixed-state", text)
		a = self.project_with_sample("shop", "one", text)
		b = self.project_with_sample("shop", "two", text)
		self.assertEqual(self.state(a), fixed)
		out = self.setup(str(b), "--dry-run", "--provider", "claude")
		self.assertIn("State folder: " + fixed, out)
		self.assertIn("Inbox: " + os.path.join(fixed, "master-inbox.jsonl"), out)
		self.assertIn("Copies: " + os.path.join(copies, "{job}", "repo"), out)


def importlib_spec():
	"""Load the providers package of the kit under a private name."""
	import importlib.util
	return tkit.load_path("kit_tour_providers", str(KIT / "providers" / "__init__.py"), register=True)


class Tour(unittest.TestCase):
	"""examples/tour.py runs offline and writes nothing."""

	def run_tour(self, tmp):
		"""Run the tour with an empty HOME and a PATH without provider programs; return the result."""
		home = Path(tmp) / "home"
		work = Path(tmp) / "work"
		home.mkdir()
		work.mkdir()
		env = {"HOME": str(home), "USERPROFILE": str(home), "PATH": str(Path(sys.executable).parent)}
		if os.name == "nt":
			env.update({k: os.environ[k] for k in ("SYSTEMROOT", "PATHEXT", "COMSPEC", "TEMP", "TMP") if k in os.environ})
		before = sorted(str(p) for p in ROOT.rglob("*") if "__pycache__" not in p.parts)
		result = subprocess.run([sys.executable, "-I", str(ROOT / "examples" / "tour.py")], cwd=str(work), env=env, capture_output=True,
		                        text=True, timeout=120)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(list(home.iterdir()), [], "the tour wrote into HOME")
		self.assertEqual(list(work.iterdir()), [], "the tour wrote into the working folder")
		self.assertEqual(before, sorted(str(p) for p in ROOT.rglob("*") if "__pycache__" not in p.parts), "the tour wrote into the checkout")
		return result.stdout

	def test_order_links_and_renderer(self):
		"""Events come in story order, every step names a kit file that exists, the end is the t-trace rendering."""
		with tempfile.TemporaryDirectory() as tmp:
			out = self.run_tour(tmp)
		order = ["task add", "agent start  csv-export-a", "task block", "Q1 add", "Q1 asked", "Q1 answer", "agent start  csv-export-b", "task merge", "task done"]
		positions = [out.index(x) for x in order]
		self.assertEqual(positions, sorted(positions))
		self.assertEqual(out.count("\nStep "), 4)
		codes = [l for l in out.splitlines() if l.startswith("  code: ")]
		self.assertEqual(len(codes), 4)
		for line in codes:
			for name in [w.strip(",") for w in line[8:].split() if w.strip(",").endswith(".py")]:
				self.assertTrue((ROOT / name).is_file(), name)
		self.assertIn("\nTIMELINE\n", out)
		for head in ("QUESTIONS", "AGENTS", "CHANGED FILES", "CHECKS"):
			self.assertIn("\n" + head + "\n", out)
		self.assertIn("Q1 answered 2031-03-05 08:30:00: Semicolon", out)

	def test_no_real_project_names(self):
		"""The invented sample names appear in the output; no path of the machine does."""
		with tempfile.TemporaryDirectory() as tmp:
			out = self.run_tour(tmp)
		self.assertNotIn(str(ROOT), out)
		self.assertNotIn(os.path.expanduser("~"), out)


if __name__ == "__main__":
	unittest.main()
