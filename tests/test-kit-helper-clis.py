#!/usr/bin/env python3
"""helper_llm.py AI CLI backends: detection, priority order, fallback on timeout / non-zero exit, disabled backends, the OpenCode
free-model filter, argv and working folder of each CLI, `helper status|ask --backend`, and the privacy line of the timing log.

Every CLI is a FAKE script (named claude, gemini, codex, opencode, ...) in a temp folder that is the only PATH entry: no real CLI and
no network is ever started. Skipped on Windows (the fakes are POSIX scripts). Usage: python3 -I test-kit-helper-clis.py [KIT_ROOT]
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))
sys.dont_write_bytecode = True
import helper_llm as H  # noqa: E402

FAKE = """#!%s
import json, os, sys, time
mode = os.environ.get("FAKE_MODE_" + os.path.basename(sys.argv[0]).upper(), "ok")
data = sys.stdin.read() if not sys.stdin.isatty() else ""
with open(os.environ["FAKE_LOG"], "a") as f:
	f.write(json.dumps({"cli": os.path.basename(sys.argv[0]), "argv": sys.argv[1:], "cwd": os.getcwd(), "stdin": data}) + "\\n")
if mode == "sleep":
	time.sleep(30)
if mode == "fail":
	sys.stderr.write("boom")
	sys.exit(7)
if mode == "empty":
	sys.exit(0)
print("\\x1b[1manswer from " + os.path.basename(sys.argv[0]) + "\\x1b[0m")
"""

ENV_KEYS = ("SESSION_MASTER_HELPER_LLM", "SESSION_MASTER_OLLAMA_HOST", "OLLAMA_HOST", "SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR",
            "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "PATH") + tuple("FAKE_MODE_" + n.upper() for n in ("claude", "gemini", "codex", "opencode", "copilot", "aider"))


def cap(fn, *a):
	"""Run FN(*A) and return (return value, stdout, stderr)."""
	out, err = io.StringIO(), io.StringIO()
	with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
		rc = fn(*a)
	return rc, out.getvalue(), err.getvalue()


@unittest.skipIf(os.name == "nt", "fake CLIs are POSIX scripts")
class HelperClis(unittest.TestCase):
	"""One fake bin folder (the whole PATH) per test; fake CLIs record their argv, cwd and stdin in a log."""

	def setUp(self):
		"""Create the temp tree, write the fake CLIs and make their folder the only PATH entry."""
		self.saved = {k: os.environ.get(k) for k in ENV_KEYS}
		self.tmp = tempfile.mkdtemp(prefix="smk-clis-")
		self.bin = os.path.join(self.tmp, "bin")
		self.state = os.path.join(self.tmp, "state")
		os.makedirs(self.bin)
		self.log = os.path.join(self.tmp, "calls.jsonl")
		for k in ENV_KEYS:
			if k != "PATH":
				os.environ.pop(k, None)
		os.environ["FAKE_LOG"] = self.log
		os.environ["PATH"] = self.bin
		for name in ("claude", "gemini", "codex", "opencode", "copilot", "aider"):
			self.fake(name)
		H._WHICH.clear()

	def tearDown(self):
		"""Restore the environment and remove the temp tree."""
		for k, v in self.saved.items():
			if v is None:
				os.environ.pop(k, None)
			else:
				os.environ[k] = v
		os.environ.pop("FAKE_LOG", None)
		H._WHICH.clear()
		shutil.rmtree(self.tmp, ignore_errors=True)

	def fake(self, name):
		"""Install the fake CLI NAME in the bin folder."""
		p = os.path.join(self.bin, name)
		with open(p, "w") as f:
			f.write(FAKE % sys.executable)
		os.chmod(p, 0o755)

	def calls(self):
		"""Return the recorded fake CLI calls (oldest first)."""
		if not os.path.exists(self.log):
			return []
		with open(self.log) as f:
			return [json.loads(x) for x in f if x.strip()]

	def cfg(self, **kw):
		"""Return a helper config with the helper on, the given backends and no Ollama model."""
		d = {"enabled": True, "timeout": 20}
		d.update(kw)
		return H.helper_config({"helper_llm": d})

	def providers(self, *names):
		"""Write the Providers settings that enable NAMES (the dashboard's general-settings.json)."""
		os.makedirs(self.state, exist_ok=True)
		with open(os.path.join(self.state, "general-settings.json"), "w") as f:
			json.dump({"follow_master_only": False, "enabled_providers": list(names)}, f)

	def test_detection_and_status(self):
		"""Installed CLIs are found on PATH (cached per PATH), missing ones are not; status lists every provider."""
		os.remove(os.path.join(self.bin, "gemini"))
		H._WHICH.clear()
		self.assertTrue(H.cli_path("claude").endswith("claude"))
		self.assertIsNone(H.cli_path("gemini"))
		self.assertTrue(H.cli_path("gpt").endswith("codex"))
		self.providers("claude", "gemini")
		cfg = self.cfg(model="m")
		rows = {b["name"]: b for b in H.backend_status(cfg, self.state)}
		self.assertTrue(rows["claude"]["installed"] and rows["claude"]["enabled"] and rows["claude"]["headless"])
		self.assertFalse(rows["gemini"]["installed"])
		self.assertTrue(rows["gpt"]["installed"] and not rows["gpt"]["enabled"])
		self.assertFalse(rows["cursor"]["headless"])
		self.assertEqual([n for n in ("ollama", "claude") if rows[n]["order"]], ["ollama", "claude"])
		self.assertEqual(rows["claude"]["model"], "haiku")
		self.assertEqual(rows["opencode"].get("note"), "needs a free model")
		rc, out, _ = cap(H.cli, ["status"], {"helper_llm": {"enabled": True, "backends": ["claude"]}}, self.state, self.tmp)
		self.assertEqual(rc, 0)
		self.assertIn("backends", out)
		self.assertIn("detect only", out)

	def test_priority_order(self):
		"""The first listed backend answers; reversing the list changes who answers; ANSI codes are stripped."""
		text, name, model = H.run_chat(self.cfg(backends=["claude", "gpt"]), self.state, None, "hi")
		self.assertEqual((text, name, model), ("answer from claude", "claude", "haiku"))
		self.assertEqual(H.run_chat(self.cfg(backends=["codex", "claude"]), self.state, None, "hi")[1], "gpt")
		self.assertEqual([c["cli"] for c in self.calls()], ["claude", "codex"])

	def test_fallback_on_exit_empty_and_timeout(self):
		"""A non-zero exit, an empty answer and a timeout (process killed) each fall through to the next backend."""
		os.environ["FAKE_MODE_CLAUDE"] = "fail"
		os.environ["FAKE_MODE_GEMINI"] = "empty"
		os.environ["FAKE_MODE_CODEX"] = "sleep"
		cfg = self.cfg(backends=["claude", "gemini", "gpt", "copilot"])
		t0 = time.monotonic()
		text, name, _ = H.run_chat(cfg, self.state, None, "hi", timeout=8)
		self.assertEqual((text, name), ("answer from copilot", "copilot"))
		self.assertLess(time.monotonic() - t0, 12)
		self.assertEqual([c["cli"] for c in self.calls()], ["claude", "gemini", "codex", "copilot"])
		with self.assertRaises(H.HelperError) as cm:
			H.run_chat(self.cfg(backends=["claude", "gemini"]), self.state, None, "hi")
		self.assertIn("claude: claude exit 7", str(cm.exception))
		self.assertIn("gemini: gemini gave an empty answer", str(cm.exception))
		with self.assertRaises(H.HelperError) as cm:
			H.run_chat(self.cfg(backends=["gpt"]), self.state, None, "hi", timeout=1)
		self.assertEqual(str(cm.exception), "timeout")

	def test_disabled_and_missing_backends_skipped(self):
		"""Default order: untouched Providers settings = every installed CLI (ollama without a model is passed over); an explicit list switches the others off."""
		cfg = self.cfg()
		self.assertEqual(H.backend_list(cfg, self.state), ["ollama", "claude", "gemini", "gpt", "copilot", "aider"])
		self.assertEqual(H.run_chat(cfg, self.state, None, "hi")[1], "claude")
		self.assertEqual(len(self.calls()), 1)
		os.remove(self.log)
		self.providers("gemini", "claude")
		self.assertEqual(H.backend_list(cfg, self.state), ["ollama", "claude", "gemini"])
		self.assertEqual(H.run_chat(cfg, self.state, None, "hi")[1], "claude")
		self.assertEqual(len(self.calls()), 1)
		os.remove(os.path.join(self.bin, "claude"))
		H._WHICH.clear()
		self.assertEqual(H.backend_list(cfg, self.state), ["ollama", "gemini"])
		self.assertEqual(H.backend_list(self.cfg(backends=["claude", "aider"]), self.state), ["aider"])
		with self.assertRaises(H.HelperError) as cm:
			H.run_chat(self.cfg(backends=["claude"]), self.state, None, "hi", only="claude")
		self.assertIn("not installed", str(cm.exception))

	def test_opencode_free_models_only(self):
		"""OpenCode runs only with a free model: opencode/...-free or ...:free; anything else is refused before the CLI starts."""
		for m in ("", "anthropic/claude-x", "opencode/big-pickle", "openrouter/x-free"):
			self.assertFalse(H.is_free_model(m), m)
		for m in ("opencode/grok-code-free", "openrouter/some:free"):
			self.assertTrue(H.is_free_model(m), m)
		with self.assertRaises(H.HelperError) as cm:
			H.run_chat(self.cfg(backends=["opencode"], backend_models={"opencode": "anthropic/claude-x"}), self.state, None, "hi")
		self.assertIn("free model", str(cm.exception))
		self.assertEqual(self.calls(), [])
		text, name, model = H.run_chat(self.cfg(backends=["opencode"], backend_models={"opencode": "opencode/grok-code-free"}),
		                               self.state, None, "hi")
		self.assertEqual((name, model), ("opencode", "opencode/grok-code-free"))
		self.assertEqual(self.calls()[0]["argv"], ["run", "-m", "opencode/grok-code-free", "hi"])

	def test_argv_stdin_and_cwd(self):
		"""Each CLI gets its documented argv, the prompt on stdin or argv, system text prepended, and a temp working folder."""
		cfg = self.cfg(backends=["claude", "gpt", "gemini", "copilot", "aider"], backend_models={"gpt": "mini-x", "gemini": "flash-x"})
		for name in ("claude", "gpt", "gemini", "copilot", "aider"):
			H.run_chat(cfg, self.state, None, "PROMPT", system="SYS", only=name)
		by = {c["cli"]: c for c in self.calls()}
		self.assertEqual(by["claude"]["argv"], ["--model", "haiku", "-p", "--no-session-persistence", "--safe-mode", "--tools="])
		self.assertEqual(by["claude"]["stdin"], "SYS\n\nPROMPT")
		self.assertEqual(by["codex"]["argv"], ["exec", "-m", "mini-x", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "-"])
		self.assertEqual(by["codex"]["stdin"], "SYS\n\nPROMPT")
		self.assertEqual(by["gemini"]["argv"], ["-m", "flash-x", "-p", "SYS\n\nPROMPT"])
		self.assertIn("--deny-tool=shell", by["copilot"]["argv"])
		self.assertIn("SYS\n\nPROMPT", by["copilot"]["argv"])
		self.assertEqual(by["aider"]["argv"][-2:], ["--message", "SYS\n\nPROMPT"])
		for c in by.values():
			self.assertTrue(os.path.basename(c["cwd"]).startswith("smk-%s-helper-" % H._providers().project_id(ROOT)), c["cwd"])
			self.assertFalse(os.path.exists(c["cwd"]))

	def test_cli_ask_backend_and_privacy(self):
		"""`helper ask --backend` forces one CLI, --json names it, the log has backend and timing but never prompt or answer text."""
		raw = {"helper_llm": {"enabled": True, "backends": ["claude", "gpt"]}}
		rc, out, _ = cap(H.cli, ["ask", "--backend", "codex", "--json", "SECRETPROMPT words"], raw, self.state, self.tmp)
		self.assertEqual(rc, 0)
		d = json.loads(out)
		self.assertEqual((d["backend"], d["text"]), ("gpt", "answer from codex"))
		rc, out, _ = cap(H.cli, ["ask", "SECRETPROMPT"], raw, self.state, self.tmp)
		self.assertEqual((rc, out.strip()), (0, "answer from claude"))
		rc, _, err = cap(H.cli, ["ask", "--backend", "nonsense", "x"], raw, self.state, self.tmp)
		self.assertEqual(rc, 2)
		rc, _, err = cap(H.cli, ["ask", "x"], {"helper_llm": {"enabled": False}}, self.state, self.tmp)
		self.assertEqual(rc, 3)
		with open(os.path.join(self.state, H.LOG_FILE)) as f:
			log = f.read()
		self.assertNotIn("SECRETPROMPT", log)
		self.assertNotIn("answer from", log)
		self.assertIn('"backend":"claude"', log)
		self.assertEqual(H.latency_summary(self.state)["ask"]["ok"], 2)
		rows = {b["name"]: b for b in H.backend_status(H.helper_config(raw), self.state)}
		self.assertIsNotNone(rows["claude"]["last_ms"])

	def test_default_on_and_explicit_off(self):
		"""Installed CLIs switch the helper on without a setting; config false, env 0 and no backend at all keep it off."""
		c = H.helper_config({}, self.state)
		self.assertEqual((c["enabled"], c["enabled_source"]), (True, "auto"))
		self.assertEqual(H.helper_config({})["enabled"], False)	# no state folder given: no detection
		self.assertEqual(H.helper_config({"helper_llm": {"enabled": False}}, self.state)["enabled_source"], "config")
		self.assertFalse(H.helper_config({"helper_llm": {"enabled": False}}, self.state)["enabled"])
		os.environ["SESSION_MASTER_HELPER_LLM"] = "0"
		c = H.helper_config({}, self.state)
		self.assertEqual((c["enabled"], c["enabled_source"]), (False, "env"))
		os.environ["SESSION_MASTER_HELPER_LLM"] = "off"
		self.assertFalse(H.helper_config({"helper_llm": {"enabled": True}}, self.state)["enabled"])
		os.environ.pop("SESSION_MASTER_HELPER_LLM")
		rc, _, err = cap(H.cli, ["ask", "hello"], {}, self.state, self.tmp)	# default on: the first installed CLI answers
		self.assertEqual(rc, 0)
		self.assertEqual([c["cli"] for c in self.calls()], ["claude"])
		rc, out, _ = cap(H.cli, ["status"], {}, self.state, self.tmp)
		self.assertIn("ENABLED (automatic", out)

	def test_default_needs_an_available_backend(self):
		"""No CLI on PATH and no model: the helper stays off; a model turns it on; opencode counts only with a free model."""
		for name in ("claude", "gemini", "codex", "copilot", "aider"):
			os.remove(os.path.join(self.bin, name))
		H._WHICH.clear()
		self.assertFalse(H.helper_config({}, self.state)["enabled"])
		self.assertTrue(H.helper_config({"helper_llm": {"model": "m"}}, self.state)["enabled"])
		self.assertFalse(H.helper_config({"helper_llm": {"backend_models": {"opencode": "paid/model"}}}, self.state)["enabled"])
		on = H.helper_config({"helper_llm": {"backend_models": {"opencode": "opencode/x-free"}}}, self.state)
		self.assertEqual((on["enabled"], H.backend_list(on, self.state)), (True, ["ollama", "opencode"]))
		rc, _, err = cap(H.cli, ["ask", "x"], {}, self.state, self.tmp)
		self.assertEqual(rc, 3)
		self.assertIn("no backend", err)

	def test_providers_list_switches_clis_off(self):
		"""Untouched settings (empty list, master-only) keep every CLI; a ticked list leaves out the rest; Providers CLIs do not rerank."""
		os.makedirs(self.state, exist_ok=True)
		with open(os.path.join(self.state, "general-settings.json"), "w") as f:
			json.dump({"follow_master_only": True, "enabled_providers": []}, f)
		self.assertIsNone(H.provider_choice(self.state))
		self.assertIn("gemini", H.backend_list(self.cfg(), self.state))
		self.providers("ollama", "opencode")
		self.assertEqual(H.provider_choice(self.state), ["ollama", "opencode"])
		self.assertEqual(H.backend_list(self.cfg(), self.state), ["ollama"])
		c = H.helper_config({"helper_llm": {"backend_models": {"opencode": "opencode/x-free"}}}, self.state)
		self.assertEqual(H.backend_list(c, self.state), ["ollama", "opencode"])
		self.assertIsNone(H.search_mode(c))	# CLIs found by detection never rerank search results

	def test_config_backends(self):
		"""backends/backend_models are validated: aliases, unknown names dropped, duplicates removed, wrong types ignored."""
		c = H.helper_config({"helper_llm": {"backends": ["Codex", "claude", "claude", "nonsense", "cursor"],
		                                    "backend_models": {"codex": "m", "claude": 3}}})
		self.assertEqual(c["backends"], ["gpt", "claude"])
		self.assertEqual(c["backend_models"], {"gpt": "m"})
		self.assertEqual(H.helper_config({"helper_llm": {"backends": "claude"}})["backends"], [])
		self.assertEqual(H.helper_config({})["backends"], [])

	def test_rerank_with_cli_backend(self):
		"""Chat-mode reranking with a listed CLI backend orders the passages; a failing CLI keeps the keyword order."""
		cfg = self.cfg(backends=["claude"])
		self.assertEqual(H.search_mode(cfg), "chat")
		self.assertIsNone(H.search_mode(self.cfg()))
		with open(os.path.join(self.bin, "claude"), "w") as f:
			f.write("#!%s\nimport sys\nsys.stdin.read()\nprint('2, 1')\n" % sys.executable)
		order, note = H.rerank(cfg, self.state, "q", ["a", "b"])
		self.assertEqual(order, [1, 0])
		self.assertIn("claude", note)
		os.environ["FAKE_MODE_CODEX"] = "fail"
		order, note = H.rerank(self.cfg(backends=["gpt"]), self.state, "q", ["a", "b"])
		self.assertIsNone(order)
		self.assertIn("keyword order", note)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]], verbosity=1)
