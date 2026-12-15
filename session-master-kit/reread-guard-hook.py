#!/usr/bin/env python3
"""Duplicate-read guard hook (session-master kit 10.5.0, opt-in). PostToolUse hook on Read / read_file.

Tracks (file_path, mtime) reads per session in <state_dir>/reread-guard.json. When the same unchanged file is read
>= threshold times (default 3), emits a 1-line nudge suggesting `code-search.py` or `doc-search.py` instead of re-reading
the whole file into context. Always fails open (exit 0).

Config (optional) in session-master-kit/session-master-config.json:
  "reread_guard": {"enabled": true, "threshold": 3}
"""
import json
import os
import sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
P = _KL.load("session_master_providers", os.path.join(KIT_DIR, "providers", "__init__.py"))

PROJECT = P.project_dir(KIT_DIR)
_cfg = P.load_config(PROJECT, KIT_DIR)

STATE = P.state_dir(PROJECT, _cfg)
GUARD_CFG = _cfg.get("reread_guard") if isinstance(_cfg.get("reread_guard"), dict) else {}
THRESHOLD = P.safe_int(os.environ.get("REREAD_GUARD_THRESHOLD") or GUARD_CFG.get("threshold"), 3)	# a bad value falls back: the hook must not fail
SEARCH_DIR = str(GUARD_CFG.get("search_dir") or "session-master-kit").rstrip("/")	# folder of the search tools as named in nudges
LARGE_FILE_LINES = P.safe_int(os.environ.get("REREAD_GUARD_LARGE_LINES") or GUARD_CFG.get("large_file_lines"), 400)


def _is_doc(path):
	"""True when PATH looks like prose (Markdown, text, reStructuredText, AsciiDoc, HTML), which doc-search.py serves better than code-search.py."""
	return path.lower().endswith((".md", ".txt", ".rst", ".adoc", ".html", ".htm"))


def _range_key(inp):
	"""Return a range suffix when a read specifies line bounds (so paginated reads aren't counted as duplicates)."""
	s = inp.get("StartLine") if inp.get("StartLine") is not None else inp.get("offset")
	e = inp.get("EndLine") if inp.get("EndLine") is not None else inp.get("limit")
	if s is None and e is None:
		return ""
	return f":{s or ''}-{e or ''}"


def _is_kit_module(rel):
	"""True when REL names master.py or one of its master_*.py parts inside the kit folder."""
	base = P.PC.posix_path(rel).rsplit("/", 1)[-1]
	return "session-master-kit/" in rel and (base == "master.py" or (base.startswith("master_") and base.endswith(".py")))


def _count_lines_capped(path, cap):
	"""Return line count up to cap+1 without reading huge files into memory."""
	try:
		n = 0
		with open(path, "rb") as f:
			for _ in f:
				n += 1
				if n > cap:
					return n
		return n
	except OSError:
		return 0


def _emit_nudge(proto, data, sid, msg, guard="tip"):
	"""Deliver the nudge MSG in the protocol's format (queued for the next prompt where the protocol has "queued_nudges") and record
	the guard event GUARD."""
	if P.protocol_has(proto, "queued_nudges"):
		P.queue_nudge(proto, STATE, sid, msg)
		P.emit_post_tool_noop(proto)
	else:
		P.emit_context_injection(proto, data.get("hook_event_name") or "PostToolUse", msg)
	P.record_guard_event(STATE, guard, data, _cfg.get("pricing"))


def main():
	"""Hook entry point: count repeated reads of an unchanged file (and range) per session and nudge from the threshold on.

	Applies to Read tool calls only. The counters live in reread-guard.json (bounded to 25 sessions); an edited file restarts
	its count. Disabled by REREAD_GUARD_OFF=1 or the `enabled` setting.
	"""
	if os.environ.get("REREAD_GUARD_OFF") == "1" or GUARD_CFG.get("enabled") is False:
		return
	try:
		sys.stdin.reconfigure(encoding="utf-8")
	except Exception:
		pass
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	if data.get("tool_name") != "Read":
		P.emit_post_tool_noop(proto)
		return
	inp = data.get("tool_input") or {}
	fp = inp.get("file_path") or inp.get("Path") or ""
	if not fp:
		P.emit_post_tool_noop(proto)
		return
	abs_fp = fp if os.path.isabs(fp) else os.path.abspath(os.path.join(PROJECT, fp))
	try:
		mt = int(os.path.getmtime(abs_fp))
	except OSError:
		mt = 0
	sid = str(data.get("session_id") or "default")
	if P.hook_agent_id(data):	# a sub-agent counts its own reads
		sid += ":" + P.hook_agent_id(data)
	rk = _range_key(inp)
	track_key = abs_fp + rk
	sf = os.path.join(STATE, "reread-guard.json")
	box = []

	def bump(st):
		"""Count this read of the file for the session; keep the state file bounded to 25 sessions."""
		if not isinstance(st, dict):
			st = {}
		sess = st.get(sid)
		if not isinstance(sess, dict):
			sess = st[sid] = {}
		rec = sess.get(track_key)
		if isinstance(rec, dict) and rec.get("mtime") == mt:
			rec["count"] = int(rec.get("count", 0)) + 1
		else:
			rec = {"mtime": mt, "count": 1}
		sess[track_key] = rec
		box.append(rec)
		if len(st) > 25:
			for old_k in list(st.keys())[:-25]:
				st.pop(old_k, None)
		return st
	P.locked_json_update(sf, bump)	# read-modify-write under a file lock: parallel sessions do not lose each other's counters
	rec = box[0]

	rel = P.PC.posix_path(os.path.relpath(abs_fp, PROJECT)) if P.path_inside(abs_fp, PROJECT) else fp
	if rec["count"] >= THRESHOLD:
		if _is_kit_module(rel):
			msg = f"REREAD GUARD: `{rel}` was read {rec['count']}x unchanged; use `python3 -I session-master-kit/master.py help <cmd>` or `plugin-api` instead of reading the kit's command modules."
		else:
			hint = "doc-search.py section/q" if _is_doc(rel) else "code-search.py outline/def/q"
			msg = f"REREAD GUARD: `{rel}{rk}` was read {rec['count']}x unchanged in this session; prefer `python3 -I {SEARCH_DIR}/{hint}` to save context tokens."
		_emit_nudge(proto, data, sid, msg, "reread")
	elif rec["count"] == 1 and _is_kit_module(rel):
		msg = f"TOKEN TIP: avoid reading `{rel}` directly; run `python3 -I session-master-kit/master.py help <cmd>` or `plugin-api` instead."
		_emit_nudge(proto, data, sid, msg)
	elif rec["count"] == 1 and not rk and LARGE_FILE_LINES > 0 and not _is_doc(rel) and _count_lines_capped(abs_fp, LARGE_FILE_LINES) > LARGE_FILE_LINES:
		msg = f"LARGE FILE TIP: `{rel}` has >{LARGE_FILE_LINES} lines; next time try `python3 -I {SEARCH_DIR}/code-search.py outline {rel}` or pass line ranges to save context tokens."
		_emit_nudge(proto, data, sid, msg)
	else:
		P.emit_post_tool_noop(proto)


if __name__ == "__main__":
	try:
		main()
	except Exception:
		pass
	sys.exit(0)
