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


def _is_doc(path):
	return path.lower().endswith((".md", ".txt", ".rst", ".adoc", ".html", ".htm"))


def main():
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
	sf = os.path.join(STATE, "reread-guard.json")
	try:
		with open(sf, encoding="utf-8") as f:
			st = json.load(f)
	except Exception:
		st = {}
	sess = st.setdefault(sid, {})
	rec = sess.get(abs_fp)
	if isinstance(rec, dict) and rec.get("mtime") == mt:
		rec["count"] = int(rec.get("count", 0)) + 1
	else:
		rec = {"mtime": mt, "count": 1}
	sess[abs_fp] = rec
	# keep state file bounded
	if len(st) > 25:
		for old_k in list(st.keys())[:-25]:
			st.pop(old_k, None)
	os.makedirs(STATE, exist_ok=True)
	with open(sf + ".tmp", "w", encoding="utf-8") as f:
		json.dump(st, f)
	os.replace(sf + ".tmp", sf)

	if rec["count"] >= THRESHOLD:
		rel = os.path.relpath(abs_fp, PROJECT) if abs_fp.startswith(PROJECT) else fp
		hint = "doc-search.py section/q" if _is_doc(rel) else "code-search.py outline/def/q"
		msg = f"REREAD GUARD: `{rel}` was read {rec['count']}x unchanged in this session; prefer `python3 -I session-master-kit/{hint}` to save context tokens."
		if proto == "antigravity":
			print("{}")
		else:
			P.emit_context_injection(proto, data.get("hook_event_name") or "PostToolUse", msg)
	else:
		P.emit_post_tool_noop(proto)


if __name__ == "__main__":
	try:
		main()
	except Exception:
		pass
	sys.exit(0)
