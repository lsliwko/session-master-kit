"""The Stop hook."""
import json
import os
import re
import sys
import time

from smk.hooks import common
from smk.pluginhost import loader
from smk.session import home, self_compact
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


Q_REF = re.compile(r"\bQ\d+\b")


def asks_unnumbered_question(text):
	"""True when the text has a question line (outside code blocks / quotes) and no Q<n> anywhere."""
	if not text or Q_REF.search(text):
		return False
	fence = False
	for line in text.splitlines():
		s = line.strip()
		if s.startswith("```"):
			fence = not fence
			continue
		if fence or s.startswith(">") or len(s) < 8:
			continue
		if s.rstrip("*_`) ").endswith("?"):
			return True
	return False


def stop_hook():
	"""Stop hook: the last assistant text asks the user something without a Q<n> -> reminder (the open-questions rule)."""
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	if isinstance(data, dict):
		loader.plugin_hook_event("stop", data)	# 10.1.0: observe-only plugin event, before the built-in reminder
	if P.hook_agent_id(data):	# an Antigravity sub-agent: handover, questions and the stop chain are the master's
		P.emit_stop_reminder(proto, None)
		return
	if not data.get("stop_hook_active"):
		reasons = common.guard_reasons(data, blocking=True)	# 10.10.0: block the end of the turn once until the handover is rewritten
		if reasons:
			P.emit_stop_reminder(proto, _submod("precompact_guard").critical_text(reasons, "stop"), block=True)
			return
	if self_compact.on_stop(proto, data):
		return	# no reminder: a new turn would keep the session busy
	if data.get("stop_hook_active"):
		# A stop right after a blocked stop: block again only for plugin lines that were not part of the previous block (new
		# inbox posts, new work); repeats end the chain, so the stop can never loop.
		P.emit_stop_reminder(proto, _stop_chain_text(data, active=True), block=True)
		return
	path = data.get("transcript_path")
	if not path or not os.path.exists(os.path.expanduser(path)):
		# no readable transcript (provider without transcript_path): the question check is skipped, the plugin text still blocks
		P.emit_stop_reminder(proto, _stop_chain_text(data, active=False), block=True)
		return
	if asks_unnumbered_question(P.last_assistant_text(os.path.expanduser(path))):
		P.emit_stop_reminder(proto, home.msg("stop_hook"))
	else:
		P.emit_stop_reminder(proto, _stop_chain_text(data, active=False), block=True)


def _stop_chain_text(data, active):
	"""Plugin stop text for one stop of a stop chain (fails open). The lines that block are stored in STATE/stop-chain.json: a
	normal stop starts a new chain with its lines; a stop with stop_hook_active keeps only the lines the chain has not shown yet
	(None when there are none) and adds them to the chain."""
	text = _stop_nudge_text(data)
	lines = [l for l in (text or "").splitlines() if l.strip()]
	path = os.path.join(home.STATE, "stop-chain.json")
	shown = []
	if active:
		try:
			with open(path, encoding="utf-8") as f:
				saved = json.load(f)
			shown = [l for l in saved.get("lines") or [] if isinstance(l, str)] if isinstance(saved, dict) else []
		except (OSError, ValueError, AttributeError):
			shown = []
		lines = [l for l in lines if l not in shown]
	try:
		P.write_atomic(path, json.dumps({"lines": shown + lines, "ts": time.time()}), fsync=False)
	except Exception:
		if active:
			return None	# the chain cannot be recorded: do not risk an endless block
	return "\n".join(lines) or None


def _stop_nudge_text(data):
	"""10.8.0: texts of the plugins' on_stop callbacks (fails open)."""
	import types
	ro = types.MappingProxyType(dict(data))
	texts = common.question_reminders(data)
	for rec in loader.loaded_plugins():
		for f in rec["stop"]:
			try:
				t = loader.prompt_text(loader.plugin_call(rec, "on_stop", f, ro))
			except Exception:
				t = ""
			if t:
				texts.append(t)
	return "\n".join(texts) or None
