"""Metrics: the tail of an agent transcript."""
import json
import os

from smk.dashboard import metrics_sqlite


AGENT_OUTPUT_MAX_LINES = 200
AGENT_OUTPUT_MAX_BYTES = 65536
_AGENT_OUTPUT_READ_BYTES = 393216
_AGENT_OUTPUT_ARG_KEYS = ("file_path", "command", "pattern", "path", "description", "query", "url", "prompt", "name")


def _tail_bytes(path, nbytes):
	"""Return the last `nbytes` bytes of the file `path` as complete text lines; an unreadable file yields an empty list."""
	try:
		with open(path, "rb") as f:
			f.seek(0, 2)
			size = f.tell()
			f.seek(max(0, size - nbytes))
			raw = f.read()
	except OSError:
		return []
	lines = raw.decode("utf-8", "replace").splitlines()
	return lines[1:] if size > nbytes and lines else lines


def _clip(text, limit):
	"""Return `text` with whitespace runs collapsed to single spaces and cut to `limit` characters."""
	text = " ".join(str(text).split())
	return text if len(text) <= limit else text[:limit - 1] + "…"


def _tool_summary(name, args):
	"""Return a one-line summary `Name key-argument` of a tool call."""
	if isinstance(args, str):
		try:
			args = json.loads(args)
		except ValueError:
			return _clip(f"{name} {args}", 200)
	if isinstance(args, dict):
		for key in _AGENT_OUTPUT_ARG_KEYS:
			if args.get(key):
				return _clip(f"{name} {args[key]}", 200)
	return _clip(name or "tool", 200)


def _record_entries(rec):
	"""Return the log lines for one transcript record (the parts its provider names; a generic fallback for unknown shapes)."""
	if not isinstance(rec, dict):
		return []
	items = metrics_sqlite._registry().record_items(rec)
	if items is not None:
		out = []
		for kind, name, value in items:
			if kind == "text":
				out.append(f"[{name}] {_clip(value, 600)}")
			elif kind == "tool":
				out.append(f"[tool] {_tool_summary(name, value)}")
			else:
				out.append("[result] (empty)" if value is None else f"[result] {len(value)} chars: {_clip(value, 160)}")
		return out
	for key in ("content", "text", "response", "message", "output"):
		val = rec.get(key)
		if isinstance(val, str) and val.strip():
			return [f"[{str(rec.get('type') or 'event').lower()}] {_clip(val, 600)}"]
	return []


def agent_output_tail(transcript, status, max_lines=AGENT_OUTPUT_MAX_LINES, max_bytes=AGENT_OUTPUT_MAX_BYTES):
	"""Return {"lines": [...], "source": ..., "truncated": bool, "status_tail": [...]} with the newest activity of one sub-agent last.

	`transcript` is the agent's transcript path and `status` its status file path (either may be empty). Only the file tails are read.
	Each transcript record is summarised to one line (assistant text, tool call, tool result); the result is bounded to `max_lines`
	lines and `max_bytes` bytes of text. A transcript without readable records falls back to the status file tail."""
	entries = []
	if transcript and os.path.isfile(transcript):
		if transcript.endswith(".json"):
			entries = ["(this transcript format has no incremental tail; see the status file below)"]
		else:
			for raw in _tail_bytes(transcript, _AGENT_OUTPUT_READ_BYTES):
				try:
					rec = json.loads(raw)
				except ValueError:
					continue
				entries.extend(_record_entries(rec))
	status_tail = [_clip(l, 300) for l in _tail_bytes(status, 16384)[-40:]] if status and os.path.isfile(status) else []
	source = "transcript" if entries else ("status" if status_tail else "none")
	lines = entries if entries else status_tail
	truncated = len(lines) > max_lines
	lines = lines[-max_lines:]
	while lines and sum(len(l.encode("utf-8")) + 1 for l in lines) > max_bytes:
		lines = lines[1:]
		truncated = True
	return {"lines": lines, "source": source, "truncated": truncated, "status_tail": status_tail if entries else []}
