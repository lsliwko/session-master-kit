"""RAG index keeper: makes sure session-master-kit/index-watch.py (code and docs re-index every N seconds) runs; never decides.

Install: copy this file to session-master-kit/plugins/rag_index.py. Config in session-master-kit/session-master-config.json:
  "plugins": {"rag_index": {"enabled": true, "every": 10}}
Starts the watcher on `claim`, at session start and on every user prompt when it is not running (cheap check: pid + ps).
Silent: adds no context text. Stop for good: set "enabled": false, then `python3 -I session-master-kit/index-watch.py stop`.
"""
import os
import subprocess
import sys

version = "1.0.0"
requires = ">=9.10"


def _watch():
	"""Path of index-watch.py: next to the kit (session-master-kit/plugins/../index-watch.py)."""
	return os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "index-watch.py")


def ensure(every):
	"""Run `index-watch.py start` (a no-op when the watcher runs); errors are swallowed."""
	try:
		w = _watch()
		if os.path.exists(w):
			subprocess.run([sys.executable, "-I", os.path.abspath(w), "start", "--every", str(int(every))],
			               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
	except Exception:
		pass


def register(api):
	"""Hook the keeper into claim, session start and user prompts."""
	cfg = api.config() or {}
	if cfg.get("enabled") is False:
		return
	try:
		every = int(cfg.get("every") or 10)
	except (TypeError, ValueError):
		every = 10

	def on_claim():
		"""Start the index watcher when the session is claimed."""
		ensure(every)
		return None

	def on_session(source, data):
		"""Start the index watcher at session start."""
		ensure(every)
		return None

	def on_prompt(prompt, data):
		"""Start the index watcher on a user prompt if it is not running."""
		ensure(every)
		return None

	api.on_claim(on_claim)
	api.on_session_start(on_session)
	api.on_prompt(on_prompt)
