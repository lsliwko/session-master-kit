"""The Stop hook."""
import json
import os
import re
import sys
import time

from smk.base.binding import for_master
from smk.hooks import common
from smk.pluginhost import loader
from smk.session import home, listener, master_lock, processes, self_compact
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


Q_REF = re.compile(r"\bQ\d+\b")
# Greetings and open offers of help ask for no decision. Matched against one whole question sentence.
OPEN_OFFER = re.compile(
	r"(?:(?:hi|hello|hey)(?: there)?,? )?(?:"
	r"how are you(?: doing)?(?: today)?"
	r"|(?:how|what) (?:can|may) i (?:do for you|(?:help|assist)(?: you)?(?: with)?)(?: today| next)?"
	r"|what (?:would you like|do you want) (?:me )?to (?:work on|do|start with|look at|tackle)(?: today| next| first)?"
	r"|(?:is there )?anything else(?: (?:i can|you(?:'d| would) like me to) (?:help (?:you )?with|do(?: for you)?))?"
	r"|(?:can|may) i help(?: you)? with (?:anything|something)(?: else)?"
	r"|would you like (?:any )?(?:help|assistance) with (?:anything|something)(?: else)?"
	r")\?", re.IGNORECASE)
# An open offer that asks what to do is one only when nothing was offered before it: then it asks for a choice.
ASKS_TASK = re.compile(r"\bwhat (?:would you like|do you want)\b|\bnext\b", re.IGNORECASE)
OFFERED = re.compile(r"\b(?:or|either|options?|alternatively)\b|^\s*(?:[-*+]|\d{1,2}[.)]|\(?[a-z]\))\s", re.IGNORECASE)


def asks_unnumbered_question(text):
	"""True when the text has a question line (outside code blocks / quotes) and no Q<n> anywhere."""
	if not text or Q_REF.search(text):
		return False
	fence = offered = False
	for line in text.splitlines():
		s = line.strip()
		if s.startswith("```"):
			fence = not fence
			continue
		if fence or s.startswith(">"):
			continue
		if len(s) < 8:
			offered = offered or bool(OFFERED.search(line))
			continue
		s = s.rstrip("*_`) ")
		if s.endswith("?"):
			asked = (p.strip("*_`#- ") for p in re.split(r"(?<=[.!?])\s+", s) if p.rstrip("*_`) ").endswith("?"))
			for part in asked:
				before = s[:s.find(part)]
				if not OPEN_OFFER.fullmatch(part) or ASKS_TASK.search(part) and (offered or OFFERED.search(before)):
					return True
		offered = offered or bool(OFFERED.search(line))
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
	from smk.upkeep import handover_render
	for_master(handover_render, _submod).auto_refresh(data)
	if not data.get("stop_hook_active"):
		reasons = common.guard_reasons(data, blocking=True)	# 10.10.0: block the end of the turn once until the handover is rewritten
		if reasons:
			from smk.hooks import precompact_guard
			P.emit_stop_reminder(proto, for_master(precompact_guard, _submod).critical_text(reasons, "stop"), block=True)
			return
	if self_compact.on_stop(proto, data):
		return	# no reminder: a new turn would keep the session busy
	if data.get("stop_hook_active"):
		# A stop right after a blocked stop: block again only for plugin lines that were not part of the previous block (new
		# inbox posts, new work); repeats end the chain, so the stop can never loop.
		P.emit_stop_reminder(proto, _stop_chain_text(data, active=True), block=True)
		return
	path = data.get("transcript_path")
	if proto == "copilot":
		answer = data.get("last_assistant_message") or (P.last_assistant_text(os.path.expanduser(path)) if path else "")
		text = _stop_chain_text(data, active=False)
		if asks_unnumbered_question(answer):
			text = "\n".join(line for line in (home.msg("stop_hook"), text) if line)
		P.emit_stop_reminder(proto, text, block=True)
		return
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
	sid = str(data.get("session_id") or "")
	try:
		sf = PC.state_files()
		with sf.locked(path, sf.HOOK_WAIT, suffix=".flock"):
			lines = _record_chain(path, sid, lines, active)
	except Exception:
		if active:
			return None	# the chain cannot be recorded: do not risk an endless block
	return "\n".join(lines) or None


def _record_chain(path, sid, lines, active):
	"""Record LINES in the chain of session SID in the file PATH and return those that block. The file holds the chain that
	stopped last; the chains of other sessions lie below `others` for an hour."""
	try:
		with open(path, encoding="utf-8") as f:
			saved = json.load(f)
		others = dict(saved.pop("others", {}))
		others[str(saved.get("sid", sid))] = saved
		mine = others.pop(sid, {})
		others = {k: v for k, v in others.items() if time.time() - v["ts"] < 3600}
	except (OSError, ValueError, AttributeError, KeyError, TypeError):
		mine, others = {}, {}
	shown = []
	if active:
		shown = [l for l in mine.get("lines") or [] if isinstance(l, str)]
		lines = [l for l in lines if l not in shown]
	record = {"lines": shown + lines, "ts": time.time()}
	if sid:
		record["sid"] = sid
	if others:
		record["others"] = others
	P.write_atomic(path, json.dumps(record), fsync=False)
	return lines


def _stop_nudge_text(data):
	"""10.8.0: texts of the plugins' on_stop callbacks (fails open)."""
	import types
	ro = types.MappingProxyType(dict(data))
	texts = common.question_reminders(data)
	if data.get("_protocol") == "copilot" and common._holds_master(master_lock.read_lock() or {}, data):
		from smk.hooks import main_context
		notice = main_context.unread_inbox_notice(data.get("session_id"))
		context = None if data.get("stop_hook_active") else main_context.notices("copilot", data, data)
		if context:
			texts.append(context)
		if notice and notice not in (context or ""):
			texts.append(notice)
	if not master_lock.master_blocks(processes.session_pid()):
		asked = listener.ask_once()	# once per missing listener, so a stop chain cannot loop on it
		if asked:
			texts.append(asked)
	for rec in loader.loaded_plugins():
		for f in rec["stop"]:
			try:
				t = loader.prompt_text(loader.plugin_call(rec, "on_stop", f, ro))
			except Exception:
				t = ""
			if t:
				texts.append(t)
	return "\n".join(texts) or None
