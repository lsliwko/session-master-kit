"""Read-only device attribution for one process scan."""
import json
import os
import re
from urllib.parse import urlsplit

from smk.base import platform_compat as PC
from smk.session import home, processes


# Short options with an argument, separate or attached. Never inspect ssh's remote command.
_TAKES_VALUE = {
	"ssh": "BbcDEeFIiJLlmOoPpQRSWw",
	"scp": "cDFiJloPSX",
	"sftp": "BbDcFiJloPRsSX",
	"rsync": "BefMT@",
}


def _targets(cmd):
	"""Yield explicit remote endpoints only. Command lines are data, including shell text."""
	tool = PC.exe_name(cmd)
	if tool not in _TAKES_VALUE and tool not in ("adb", "podman"):
		return
	args = iter(PC.cmd_tokens(cmd)[1:])
	if tool == "adb":
		for arg in args:
			if arg in ("-s", "connect", "disconnect", "pair"):
				yield next(args, "")
				return
			if arg.startswith("-s") and len(arg) > 2:
				yield arg[2:]
				return
			if arg in ("-H", "-P", "-L", "-t"):
				next(args, None)
			elif not arg.startswith("-"):
				return
		return
	if tool == "podman":
		for arg in args:
			flag, _, value = arg.partition("=")
			if flag in ("--url", "--connection", "-c"):
				yield value or next(args, "")
				return
			if not arg.startswith("-"):
				return
		return
	options = True
	for arg in args:
		if options and arg == "--":
			options = False
			continue
		if options and arg.startswith("-"):
			if arg.startswith("--"):
				if arg in ("--rsh", "--port", "--password-file", "--exclude", "--include", "--filter", "--files-from"):
					next(args, None)
			else:
				for i, flag in enumerate(arg[1:], 2):
					if flag in _TAKES_VALUE[tool]:
						if i == len(arg):
							next(args, None)
						break
			continue
		if tool == "ssh":
			yield arg
			return
		# Strip transfer paths before handling user@host. A path can contain @ or further colons.
		if arg.startswith(("scp://", "sftp://", "rsync://")):
			yield arg
		elif not re.match(r"^[A-Za-z]:[/\\]", arg):
			endpoint = re.match(r"((?:[^/\\:@]+@)?(?:\[[^\]]+\]|[^/\\:@]+)):", arg)
			if endpoint:
				yield endpoint[1]
			elif tool == "sftp":
				yield arg
		if tool == "sftp":
			return


def _label(target, hosts):
	"""Prefer the configured label. Never display a login, port, path or literal address."""
	if not target:
		return ""
	try:
		if "://" in target:
			host = urlsplit(target).hostname or ""
		else:
			host = target.rsplit("@", 1)[-1]
			if host.startswith("["):
				host = host[1:].partition("]")[0]
			elif host.count(":") == 1:
				host = host.partition(":")[0]
	except ValueError:
		return ""
	host = host.rstrip(".").lower()
	if not host:
		return ""
	known = hosts.get(target.lower()) or hosts.get(host)
	if known:
		return known
	if ":" in host or re.fullmatch(r"[0-9.]+", host):
		return "remote:hidden"
	return "remote:" + host if re.fullmatch(r"[\w.-]+", host) else ""


def _markers(path):
	"""Read a bounded lock marker, including common directory lock layouts."""
	path = os.path.join(home.PROJECT, os.path.expanduser(path))
	files = ("owner", "marker", "job", "owner.json", "marker.json") if os.path.isdir(path) else ("",)
	for name in files:
		try:
			file = os.path.join(path, name) if name else path
			if os.path.isfile(file):
				with open(file, "rb") as f:
					text = f.read(4096).decode("utf-8", "replace")
				if text.lstrip().startswith("{"):
					data = json.loads(text)
					text = " ".join(str(data.get(k, "")) for k in ("job", "agent", "owner", "marker"))
				yield text
		except (OSError, ValueError):
			continue


def _strings(items):
	"""Ignore malformed configuration entries."""
	return [s for s in items if isinstance(s, str) and s] if isinstance(items, list) else []


def _scan():
	"""Resolve aliases, read markers and parse each remote process once per report."""
	config = home.CONFIG.get("devices", {})
	labels, hosts, markers = {}, {}, []
	for name, spec in config.items() if isinstance(config, dict) else ():
		if not isinstance(spec, dict):
			continue
		label = spec.get("label")
		labels[name] = label if isinstance(label, str) and label else name
		for host in _strings(spec.get("hosts")):
			hosts[host.lower()] = labels[name]
		for path in _strings(spec.get("locks")):
			markers.extend((labels[name], text) for text in _markers(path))
	try:
		rows = processes.snapshot_rows()
	except OSError:
		rows = {}
	remotes = []
	for pid, row in rows.items():
		for target in _targets(row.get("cmd") or ""):
			label = _label(target, hosts)
			if label:
				remotes.append((label, pid))
	return labels, markers, rows, remotes


def devices_for_agent(entry, cache=None):
	"""Sorted display labels for one running agent. Share an empty dict across a report, discard it with the process table."""
	if cache is None:
		cache = {}
	if "devices" not in cache:
		cache["devices"] = _scan()
	labels, markers, rows, remotes = cache["devices"]
	found = {labels.get(name, name) for name in _strings(entry.get("manual_devices"))}
	job = entry.get("agent")
	if not job:
		return sorted(found)
	match = re.compile(r"(?<![\w.-])" + re.escape(job) + r"(?![\w.-])").search
	found.update(label for label, text in markers if match(text))
	work = entry.get("work_dir")
	work_match = re.compile(r"""(?:^|[\s'"=])""" + re.escape(work.rstrip("/\\")) + r"""(?=$|[/\\\s'"])""").search if work else None
	roots = {entry[key + "_pid"]: entry.get(key + "_lstart") for key in ("launcher", "worker") if entry.get(key + "_pid")}
	for label, pid in remotes:
		# Walk up from the few remote clients. A shared session PID never owns a whole agent tree.
		seen = set()
		while pid in rows and pid not in seen and pid != entry.get("pid"):
			seen.add(pid)
			row = rows[pid]
			cmd = row.get("cmd") or ""
			if roots:
				owned = pid in roots and processes.same_start(roots[pid], row.get("start"))
			else:
				owned = match(cmd) or (work_match and work_match(cmd))
			if owned:
				found.add(label)
				break
			pid = row.get("ppid")
	return sorted(found)
