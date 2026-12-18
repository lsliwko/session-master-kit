"""Bounded, local diagnostics for shell calls and observed permission events."""
from collections import Counter
import hashlib
import json
import os
import re

from smk.base import platform_compat as PC, timefmt
from smk.base.errors import KitError
from smk.providers.protocol import audit_ids, canonical_tool_name, permission_reason, tool_failed
from smk.providers.registry import providers


LOG = "command-audit.jsonl"
LIMIT = 1024 * 1024
PROTOCOLS = {name for provider in providers() for name in provider.PROTOCOLS}
EVENTS = ("start", "finish", "prompt", "denied", "blocked")
GATES = ("Master lock", "File lock", "Plugin check", "Built-in check")
CAUSES = ("sandbox", "policy", "path", "mode", "unknown")
SHAPES = ("simple", "chain", "pipeline", "redirect", "substitution", "multiline", "background",
          "absolute-path", "change-directory", "environment", "unknown", "file-tool", "other-tool")


def _shape(command):
	"""Classify syntax in a bounded prefix. These hints do not predict permission decisions."""
	if not isinstance(command, str) or not command:
		return "unknown"
	text = command[:4096].strip()
	for shape, pattern in (("substitution", r"\$\(|`"), ("multiline", r"\n"), ("chain", r"&&|\|\||;"),
	                       ("pipeline", r"\|"), ("redirect", r"[<>]"), ("background", r"&"),
	                       ("change-directory", r"^cd\s"), ("environment", r"^[\w]+="),
	                       ("absolute-path", r"(?:^|\s)(?:/|[a-zA-Z]:[\\/])")):
		if re.search(pattern, text):
			return shape
	return "simple"


def _cause(data):
	"""Map reported reasons to fixed labels. Never retain free text or infer a refusal from a prompt."""
	reason = permission_reason(data)
	text = reason[:512].lower() if isinstance(reason, str) else ""
	for label, words in (("sandbox", ("sandbox", "escalat")), ("path", ("path", "directory", "workspace")),
	                     ("policy", ("policy", "rule", "allowlist")), ("mode", ("mode",))):
		if any(word in text for word in words):
			return label
	return "unknown"


def _correlation(data):
	"""Hash scoped provider identifiers. Concurrent calls with identical commands must stay distinct."""
	session, agent, call = audit_ids(data)
	if not all(isinstance(v, str) and len(v) <= 512 for v in (session, agent, call)) or not session or not call:
		return None
	return hashlib.sha256(json.dumps([session, agent, call]).encode()).hexdigest()[:24]


def _log_path(state):
	"""Avoid following a redirected log or opening a device or pipe from a hook."""
	path = os.path.join(state, LOG)
	if os.path.islink(path) or (os.path.exists(path) and not os.path.isfile(path)):
		raise KitError("Command audit requires a regular local log file.")
	return path


def record(state, data, event, gate=None):
	"""Append one metadata-only event under a nonblocking lock, keeping recent complete lines on rotation."""
	tool = canonical_tool_name(data.get("tool_name"))
	protocol = data.get("_protocol")
	if event not in EVENTS or protocol not in PROTOCOLS:
		return
	if tool == "Bash":
		inp = data.get("tool_input") or {}
		shape = _shape(inp.get("command") or inp.get("cmd"))
	elif event in ("prompt", "denied", "blocked"):
		shape = "file-tool" if tool in ("Read", "Write", "Edit", "MultiEdit") else "other-tool"
	else:
		return
	row = {"ts": timefmt.format_utc(), "event": event, "protocol": protocol,
	       "id": _correlation(data), "shape": shape}
	if event == "finish":
		row["failed"] = tool_failed(data)
	elif event in ("prompt", "denied", "blocked"):
		row["cause"] = gate if gate in GATES else _cause(data)
	path = _log_path(state)
	sf = PC.state_files()
	line = json.dumps(row, separators=(",", ":")).encode()
	with sf.locked(path, 0):
		if os.path.exists(path) and os.path.getsize(path) + len(line) + 2 > LIMIT:
			with open(path, "rb") as f:
				f.seek(-(LIMIT // 2), os.SEEK_END)
				tail = f.read(LIMIT // 2).partition(b"\n")[2]
			sf.write_file(path, tail[:tail.rfind(b"\n") + 1] + line + b"\n", fsync=False)
		else:
			sf.append_jsonl(path, [line])


def summary(state):
	"""Pair retained starts and finishes once in log order. Only fixed labels can reach the report."""
	path = _log_path(state)
	try:
		with open(path, "rb") as f:
			f.seek(max(0, os.fstat(f.fileno()).st_size - LIMIT))
			raw = f.read(LIMIT)
	except FileNotFoundError:
		raw = b""
	except OSError as ex:
		raise KitError("Cannot read the command audit log.") from ex
	totals = dict.fromkeys(EVENTS, 0)
	pending, groups = Counter(), Counter()
	paired = failed = skipped = 0
	sf = PC.state_files()
	for _, row, _ in sf.parse_jsonl(raw, sf.is_object):
		if (not row or row.get("event") not in EVENTS or row.get("shape") not in SHAPES
		    or not isinstance(row.get("protocol"), str) or row["protocol"] not in PROTOCOLS):
			skipped += 1
			continue
		event, protocol = row["event"], row["protocol"]
		totals[event] += 1
		key = (protocol, row.get("id"))
		identified = isinstance(key[1], str) and re.fullmatch("[0-9a-f]{24}", key[1])
		if event == "start":
			if identified:
				pending[key] += 1
		elif event == "finish":
			failed += row.get("failed") is True
			if identified and pending[key]:
				paired += 1
				pending[key] -= 1
		else:
			cause = row.get("cause")
			groups[event, protocol, cause if cause in CAUSES + GATES else "unknown", row["shape"]] += 1
	return dict(totals, paired=paired, failed=failed, unmatched_starts=totals["start"] - paired,
	            unmatched_finishes=totals["finish"] - paired, skipped=skipped,
	            causes=[dict(event=e, protocol=p, cause=c, shape=s, count=n) for (e, p, c, s), n in groups.most_common()])


def format_report(report):
	"""Render counts followed by the most frequent permission and gate groups."""
	lines = ["Command audit (%s, retained events)" % ("enabled" if report["enabled"] else "disabled"),
	         "{start} starts, {finish} finishes ({failed} failed), {paired} paired".format(**report),
	         "Unmatched starts {unmatched_starts}, finishes {unmatched_finishes}, skipped rows {skipped}".format(**report),
	         "{prompt} permission requests, {denied} reported denials, {blocked} kit blocks".format(**report)]
	if report["causes"]:
		lines.append("Count  Event  Protocol  Cause  Command shape (top 20)")
		lines.extend("{count:5}  {event}  {protocol}  {cause}  {shape}".format(**group) for group in report["causes"][:20])
	return "\n".join(lines)
