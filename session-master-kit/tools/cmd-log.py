#!/usr/bin/env python3
"""Command log: what every session and agent ran in the shell, and which permission prompts reached the user.

The commands are logged by the plugin tools/plugins/cmd_log.py (see README.md of this folder). The log only records: it never
allows, denies or changes a command.

cmd-log.py perm                  for the host's PermissionRequest hook: log one prompt (JSON on stdin) to prompts.jsonl
cmd-log.py prompts [--since ISO|session] [--days N]   prompts that reached the user (default: since the current master's claim),
                                 grouped by why (chain or pipe first), each group with a one-line fix, then by command shape
cmd-log.py rejected              tool calls the user rejected, read from the Claude Code session transcripts of this project
cmd-log.py tail [N]              last N logged commands (who ran what)

Folder: "plugins": {"cmd_log": {"folder": "..."}} (relative to the project), default <state folder>/plugins/cmd_log."""
import argparse
import datetime
import glob
import json
import os
import re
import sys

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = os.path.dirname(KIT)


def settings():
	"""(settings of the project, its state folder, the log folder)."""
	sys.dont_write_bytecode = True
	if KIT not in sys.path:
		sys.path.insert(0, KIT)
	import kit_loader
	kit_loader.install()
	kit_loader.providers(KIT)
	from smk.providers import environment  # noqa: F401  (names the hosts' folder variables)
	from smk.project import config, folders
	cfg = config.load_config(PROJECT, KIT)
	state = folders.state_dir(PROJECT, cfg)
	own = ((cfg.get("plugins") or {}).get("cmd_log") or {}).get("folder")
	folder = os.path.join(PROJECT, os.path.expanduser(str(own))) if own else os.path.join(state, "plugins", "cmd_log")
	return cfg, state, os.path.normpath(folder)


def claude():
	"""The provider object of Claude Code, whose formats this tool reads."""
	settings()
	from smk.providers import registry
	return registry.get_provider("claude")


def _now():
	"""Local time as ISO text."""
	return datetime.datetime.now().isoformat(timespec="seconds")


def _read_lines(path):
	"""The lines of PATH, none when it cannot be read."""
	try:
		with open(path, encoding="utf-8", errors="replace") as f:
			return f.readlines()
	except OSError:
		return []


def perm():
	"""PermissionRequest hook: append the prompt. Never fails and prints nothing, so the host asks as it would without it."""
	try:
		data = json.load(sys.stdin)
		ti = data.get("tool_input") or {}
		tool = data.get("tool_name", "")
		rec = {"ts": _now(), "tool": tool}
		rec.update({k: data.get(k, "") for k in ("session_id", "agent_id", "agent_type", "cwd")})
		rec["id"] = claude().hook_call_id(data)
		rec["input"] = {"file_path": ti.get("file_path", "")} if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit") else ti
		rec["suggestions"] = data.get("permission_suggestions", "")
		folder = settings()[2]
		os.makedirs(folder, exist_ok=True)
		with open(os.path.join(folder, "prompts.jsonl"), "a", encoding="utf-8") as f:
			f.write(json.dumps(rec, ensure_ascii=False) + "\n")
	except Exception:
		pass
	return 0


def shape(cmd):
	"""Command shape for grouping: first word(s) without arguments."""
	c = cmd.strip()
	c = re.sub(r"^(\w+=\S+\s+)+", "ENV=.. ", c)
	parts = c.split()
	if not parts:
		return ""
	head = parts[0]
	if head == "ENV=..":
		head += " " + (parts[1] if len(parts) > 1 else "")
	return head


def why(cmd):
	"""Likely reason Claude Code asked although "Bash" is allowed (its safety checks)."""
	r = []
	bare = re.sub(r"'[^']*'|\"[^\"]*\"", "''", cmd)	# `;`/`|` inside quoted arguments is no chain (2026-12-07)
	if re.search(r"[;&|]{1,2}", bare.replace("2>&1", "")):
		r.append("chain/pipe/&")
	if "$(" in cmd or "`" in cmd:
		r.append("command substitution")
	if re.search(r"(^|\s)cd\s", cmd):
		r.append("cd")
	if re.search(r">\s*[/~]", cmd):
		r.append("redirect to path")
	if "<<" in cmd:
		r.append("heredoc")
	if re.search(r"(~/\.claude|/\.claude/|/etc/|/Library/)", cmd):
		r.append("path outside working dirs")
	if re.search(r"\brm\s+-\w*r", cmd):
		r.append("rm -r")
	return ", ".join(r) or "other"


# prompts are grouped by WHY, most fixable first, each group with a one-line fix
WHY_GROUPS = (
	("chain/pipe/&", "chain/pipe", "put the steps into one script below tools/jobs/ and call it by its path: one simple command per call"),
	("command substitution", "command substitution", "script file instead of $(...)/backticks (values inside the script)"),
	("cd", "cd", "absolute paths (git -C, path arguments) or a script; no cd"),
	("heredoc", "heredoc", "write the file with the Write tool, or a script file; no heredocs"),
	("redirect to path", "redirect", "the script/tool writes its own output file, or the Write tool; no shell redirects"),
	("path outside working dirs", "path outside working dirs", "keep work inside the project or its state folder; a recurring outside folder -> additionalDirectories"),
	("rm -r", "rm -r", "a script below tools/jobs/ that deletes one known folder, or ask the master"),
	("other", "other (simple command)", "allow rule in the host settings (see `suggested`)"),
)


def primary_why(cmd):
	"""First reason of `why(cmd)` in WHY_GROUPS order (chain/pipe first, then cd/heredoc/redirect/other)."""
	got = why(cmd).split(", ")
	for key, _, _ in WHY_GROUPS:
		if key in got:
			return key
	return "other"


def master_since(state):
	"""Claim time of the current master, else None."""
	try:
		with open(os.path.join(state, "master.json"), encoding="utf-8") as f:
			return datetime.datetime.fromisoformat(str(json.load(f)["since"])[:19])
	except (OSError, ValueError, KeyError, TypeError):
		return None


def parse_since(text, state):
	"""--since VALUE: ISO date or date-time, or `session` (= claim time of the master)."""
	if text == "session":
		since = master_since(state)
		if not since:
			raise ValueError("no master lock with a claim time")
		return since
	return datetime.datetime.fromisoformat(text)


def prompts(folder, state, days=None, since=None):
	"""Prompts that reached the user since SINCE (default: the current master's claim time; --days N = last N days), grouped by WHY
	(chain/pipe first, then cd/heredoc/redirect/other), each group with a one-line suggested fix, then by command shape."""
	path = os.path.join(folder, "prompts.jsonl")
	if not os.path.exists(path):
		print("no prompts logged yet (" + path + ")")
		return 0
	label = ""
	if since is None and days is not None:
		since = datetime.datetime.now() - datetime.timedelta(days=days)
		label = "last %d day(s)" % days
	if since is None:
		since = master_since(state)
		label = "since the current master's claim"
		if since is None:
			since = datetime.datetime.now() - datetime.timedelta(days=30)
			label = "last 30 days (no master lock)"
	groups = {}
	total = 0
	for line in _read_lines(path):
		try:
			r = json.loads(line)
			if datetime.datetime.fromisoformat(r["ts"]) < since:
				continue
		except Exception:
			continue
		total += 1
		inp = r.get("input") or {}
		if r.get("tool") == "Bash":
			w = primary_why(inp.get("command", ""))
			key = "Bash: " + shape(inp.get("command", ""))
		else:
			w = "non-Bash"
			key = r.get("tool", "?") + ": " + (inp.get("file_path") or inp.get("url") or "")
		g = groups.setdefault(w, {}).setdefault(key, {"n": 0, "ex": r, "who": set()})
		g["n"] += 1
		g["who"].add(r.get("agent_type") or "main")
	print("prompts %s (%s): %d prompt(s) in %d group(s)" % (since.isoformat(timespec="minutes"), label or "--since", total, len(groups)))
	order = [k for k, _, _ in WHY_GROUPS] + ["non-Bash"]
	names = {k: (n, fx) for k, n, fx in WHY_GROUPS}
	names["non-Bash"] = ("non-Bash tools (Write/Edit/WebFetch/...)", "recurring path or site -> allow rule or additional folder in the host settings")
	for w in order:
		if w not in groups:
			continue
		sub = groups[w]
		name, fix = names[w]
		print("== %s: %d prompt(s)  -> fix: %s" % (name.upper(), sum(g["n"] for g in sub.values()), fix))
		for key, g in sorted(sub.items(), key=lambda kv: -kv[1]["n"]):
			inp = g["ex"].get("input") or {}
			cmd = inp.get("command", "")
			print("%4d  %s  [%s]" % (g["n"], key, ",".join(sorted(g["who"]))))
			if cmd:
				print("      e.g. %s" % cmd[:200].replace("\n", " "))
				print("      why: %s" % why(cmd))
			if g["ex"].get("suggestions"):
				print("      suggested: %s" % json.dumps(g["ex"]["suggestions"])[:300])
	return 0


def rejected():
	"""Print the tool calls the user rejected."""
	n = 0
	for time_, name, inp in claude().rejected_tool_calls(PROJECT):
		n += 1
		what = str(inp.get("command") or inp.get("file_path") or "")
		print("%s  %s  %s" % (time_[:19], name, what[:200].replace("\n", " ")))
	print("rejected tool calls: %d" % n)
	return 0


def tail(folder, count):
	"""Print the last COUNT logged commands."""
	rows = []
	for path in sorted(glob.glob(os.path.join(glob.escape(folder), "[0-9]*.jsonl")), reverse=True):
		rows = _read_lines(path) + rows
		if len(rows) >= count:
			break
	for line in rows[-count:]:
		try:
			r = json.loads(line)
		except ValueError:
			continue
		print("%s  %-12s %s" % (r.get("ts", "")[11:19], (r.get("agent_type") or "main")[:12], r.get("command", "")[:200].replace("\n", " ")))
	if not rows:
		print("no commands logged yet (%s)" % folder)
	return 0


def main():
	"""Run one mode."""
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="mode", required=True)
	sub.add_parser("perm", help="log one permission prompt from stdin")
	p = sub.add_parser("prompts", help="report of the prompts")
	p.add_argument("--since", help="ISO date or date-time, or `session`")
	p.add_argument("--days", type=int, help="last N days")
	sub.add_parser("rejected", help="rejected tool calls")
	sub.add_parser("tail", help="last commands").add_argument("count", nargs="?", type=int, default=20)
	o = ap.parse_args()
	if o.mode == "perm":
		return perm()
	if o.mode == "rejected":
		return rejected()
	_cfg, state, folder = settings()
	if o.mode == "tail":
		return tail(folder, max(1, o.count))
	try:
		since = parse_since(o.since, state) if o.since else None
	except ValueError as e:
		ap.error(str(e))
	return prompts(folder, state, o.days, since)


if __name__ == "__main__":
	sys.exit(main())
