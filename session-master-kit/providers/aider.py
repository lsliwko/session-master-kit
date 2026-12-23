#!/usr/bin/env python3
"""Aider: every Aider-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""

from provider_base import Provider


class AiderProvider(Provider):
	"""The Aider provider."""

	NAME = "aider"
	SELF_COMPACT_REASON = "not needed: Aider shortens its history itself"
	LABEL = "Aider"
	HOOKS_FILE = ".aider.conf.yml"
	BINS = ("aider",)
	DIRS = ("~/.aider",)
	ENVS = ("AIDER_SESSION_ID",)
	SIGN_IN_ENVS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY")	# of the models in TIERS
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ENVS
	SUBAGENT_CLI = "aider --message"
	EFFORT_LEVELS = ("low", "medium", "high")
	EFFORT_FLAG = "--reasoning-effort"
	TIERS = {"top": "sonnet", "mid": "deepseek-chat", "light": "gpt-5-mini", "deep": "opus"}
	PRICING = {
		"deepseek-chat": (0.27, 0.07, 0.27, 1.1),
		"deepseek-r1": (0.55, 0.14, 0.55, 2.19),
	}
	SKILL_PATH = ".aider/handover-session-master.md"
	SKILL_LABEL = "Aider"
	SKILL_NOTE = "Aider must load this file with `/read .aider/handover-session-master.md` or `aider --read .aider/handover-session-master.md`."
	HELPER_CLI = {"bins": ("aider",), "model": "", "model_flag": ["--model"],
	              "argv": ["--no-git", "--no-auto-commits", "--no-check-update", "--no-show-release-notes", "--no-pretty", "--no-stream",
	                       "--message", "{prompt}"]}
	HELPER_PRIORITY = 6
	MODEL_WINDOWS = {"deepseek": 128000}
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Git-scoped code edits and test fixes."}

	def model_effort_levels(self):
		"""Return the Aider aliases known to lack named reasoning levels."""
		return dict.fromkeys(("sonnet", "opus", "deepseek-chat", "deepseek-reasoner", "r1"), ())

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL, script file stem STEM) is Aider."""
		return n == "aider" or (n in ("python", "python3") and stem == "aider")


PROVIDER = AiderProvider()
