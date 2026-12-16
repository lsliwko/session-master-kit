"""Live scenarios for test-kit-helper-clis.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-helper-clis")
H = base.H
time = base.time


class HelperClis(base.HelperClis):
	"""Exercise helper fallback after an error, empty output or timeout."""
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


if __name__ == "__main__":
	cases.run(HelperClis)
