#!/usr/bin/env python3
"""Duplicate-read guard hook (session-master kit 10.5.0, opt-in). PostToolUse hook on Read / read_file.

Tracks (file_path, mtime) reads per session in <state_dir>/reread-guard.json. When the same unchanged file is read
>= threshold times (default 3), emits a 1-line nudge suggesting `code-search.py` or `doc-search.py` instead of re-reading
the whole file into context. Always fails open (exit 0).

Config (optional) in session-master-kit/session-master.json:
  "reread_guard": {"enabled": true, "threshold": 3}
"""
import importlib.util
import json
import os
import sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
_prev_bc = sys.dont_write_bytecode
sys.dont_write_bytecode = True
_pspec = importlib.util.spec_from_file_location("session_master_providers", os.path.join(KIT_DIR, "providers.py"))
P = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(P)
sys.dont_write_bytecode = _prev_bc

PROJECT = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (P.env_project_dir() or os.getcwd())
_cfg = {}
for _p in (os.path.join(PROJECT, ".claude", "session-master.json"), os.path.join(KIT_DIR, "session-master.json")):
	try:
		with open(_p, encoding="utf-8") as _f:
			_cfg.update(json.load(_f))
	except Exception:
		pass

STATE = P.env_state_dir() or (os.path.normpath(os.path.join(PROJECT, os.path.expanduser(_cfg["state_dir"])))
                              if _cfg.get("state_dir") else
                              os.path.expanduser("~/.cache/claude-master/" + os.path.basename(os.path.abspath(PROJECT))))
GUARD_CFG = _cfg.get("reread_guard") if isinstance(_cfg.get("reread_guard"), dict) else {}
THRESHOLD = int(os.environ.get("REREAD_GUARD_THRESHOLD") or GUARD_CFG.get("threshold", 3))
LARGE_FILE_LINES = int(os.environ.get("REREAD_GUARD_LARGE_LINES") or GUARD_CFG.get("large_file_lines", 400))


def _is_doc(path):
	return path.lower().endswith((".md", ".txt", ".rst", ".adoc", ".html", ".htm"))


def _range_key(inp):
	"""Return a range suffix when a read specifies line bounds (so paginated reads aren't counted as duplicates)."""
	s = inp.get("StartLine") if inp.get("StartLine") is not None else inp.get("offset")
	e = inp.get("EndLine") if inp.get("EndLine") is not None else inp.get("limit")
	if s is None and e is None:
		return ""
	return f":{s or ''}-{e or ''}"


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
	if proto == "antigravity":
		P.queue_antigravity_nudge(STATE, sid, msg)
		print("{}")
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
	rk = _range_key(inp)
	track_key = abs_fp + rk
	sf = os.path.join(STATE, "reread-guard.json")
	try:
		with open(sf, encoding="utf-8") as f:
			st = json.load(f)
	except Exception:
		st = {}
	sess = st.setdefault(sid, {})
	rec = sess.get(track_key)
	if isinstance(rec, dict) and rec.get("mtime") == mt:
		rec["count"] = int(rec.get("count", 0)) + 1
	else:
		rec = {"mtime": mt, "count": 1}
	sess[track_key] = rec
	# keep state file bounded
	if len(st) > 25:
		for old_k in list(st.keys())[:-25]:
			st.pop(old_k, None)
	P.write_atomic(sf, json.dumps(st), fsync=False)	# 10.8.1: replace_retry (Windows sharing violations)

	rel = os.path.relpath(abs_fp, PROJECT).replace("\\", "/") if abs_fp.startswith(PROJECT) else fp
	if rec["count"] >= THRESHOLD:
		if rel.endswith("session-master-kit/master.py"):
			msg = f"REREAD GUARD: `{rel}` was read {rec['count']}x unchanged; use `python3 -I session-master-kit/master.py help <cmd>` or `plugin-api` instead of reading master.py."
		else:
			hint = "doc-search.py section/q" if _is_doc(rel) else "code-search.py outline/def/q"
			msg = f"REREAD GUARD: `{rel}{rk}` was read {rec['count']}x unchanged in this session; prefer `python3 -I session-master-kit/{hint}` to save context tokens."
		_emit_nudge(proto, data, sid, msg, "reread")
	elif rec["count"] == 1 and rel.endswith("session-master-kit/master.py"):
		msg = f"TOKEN TIP: avoid reading `{rel}` directly; run `python3 -I session-master-kit/master.py help <cmd>` or `plugin-api` instead."
		_emit_nudge(proto, data, sid, msg)
	elif rec["count"] == 1 and not rk and LARGE_FILE_LINES > 0 and not _is_doc(rel) and _count_lines_capped(abs_fp, LARGE_FILE_LINES) > LARGE_FILE_LINES:
		msg = f"LARGE FILE TIP: `{rel}` has >{LARGE_FILE_LINES} lines; next time try `python3 -I session-master-kit/code-search.py outline {rel}` or pass line ranges to save context tokens."
		_emit_nudge(proto, data, sid, msg)
	else:
		P.emit_post_tool_noop(proto)


if __name__ == "__main__":
	try:
		main()
	except Exception:
		pass
	sys.exit(0)
