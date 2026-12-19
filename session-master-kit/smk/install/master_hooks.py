"""Refresh project hook settings after a successful master claim."""
import json
from pathlib import Path
import re
import time

if __name__ == "__main__":
	# An external kit cannot infer the owning project from its installation folder.
	import os
	import runpy
	import sys
	if (len(sys.argv) < 4 or sys.argv[1] != "--project" or not Path(sys.argv[2]).is_absolute()
	    or not re.fullmatch(r"[\w.-]+\.py", sys.argv[3])):
		raise ValueError("expected --project PROJECT SCRIPT [ACTION]")
	os.environ["SESSION_MASTER_PROJECT_DIR"] = sys.argv[2]
	sys.argv = [str(Path(__file__).resolve().parents[2] / sys.argv[3])] + sys.argv[4:]
	runpy.run_path(sys.argv[0], run_name="__main__")
else:
	from smk.base import timefmt
	from smk.install import installer


def _covered_commands(settings, definitions):
	"""Keep commands already attached to a broader list of literal tool names in their original group."""
	key = next((k for k in ("hooks", "session-master") if k in definitions), None)
	current = settings.get(key, {}) if key else settings
	events = definitions[key] if key else definitions
	for event, entries in events.items():
		for entry in entries[:]:
			matcher = entry.get("matcher") or ""
			if not re.fullmatch(r"\w+(?:\|\w+)*", matcher):
				continue
			for group in current.get(event, []):
				existing = group.get("matcher") or ""
				if not re.fullmatch(r"\w+(?:\|\w+)*", existing) or not set(matcher.split("|")) < set(existing.split("|")):
					continue
				for hook in entry.get("hooks", [])[:]:
					script = installer._kit_hook_id(hook.get("command"))
					for old in group.get("hooks", []):
						if script and installer._kit_hook_id(old.get("command")) == script:
							old["command"] = hook["command"]
							entry["hooks"].remove(hook)
							break
			if entry.get("hooks") == []:
				entries.remove(entry)


def _definitions(root, kit, host, provider):
	"""Read the trusted template and bind standalone commands to the same project for installation and inspection."""
	template = kit / "templates" / ("hooks." + provider.hook_template(host) + ".example.json")
	definitions = json.loads(_read_local(template), object_pairs_hook=installer._unique_object)
	if kit.name != "session-master-kit":
		events = definitions.get("hooks") or definitions.get("session-master") or definitions
		for entries in events.values():
			for entry in entries:
				for hook in entry.get("hooks", [entry]):
					field = "bash" if "bash" in hook else "command"
					command = hook[field]
					python = command.split(" ", 1)[0]
					script, args = installer._kit_hook_id(command) or ("", "")
					locations = ("session-master-kit/%s", "../session-master-kit/%s", '"$CLAUDE_PROJECT_DIR/session-master-kit/%s"',
					             '"$GEMINI_PROJECT_DIR/session-master-kit/%s"', '"${CODEX_PROJECT_DIR:-$PWD}/session-master-kit/%s"')
					if (not script or python not in ("python", "python3") or (args and not re.fullmatch(r"[\w-]+", args))
					    or command not in {("%s -I %s %s" % (python, loc % script, args)).rstrip() for loc in locations}):
						raise ValueError("unsupported external hook command")
					hook[field] = installer._external_hook_command(python, str(kit), str(root), script, args)
					if installer._kit_hook_id(hook[field]) != (script, args):
						raise ValueError("ambiguous external hook command")
	return definitions


def merge_file(root, kit, host, provider):
	"""Use setup's strict reader, command merge and atomic backup for one host."""
	path = root / provider.hook_file(host)
	if root not in path.parents or path.resolve() != path:
		raise ValueError("refusing linked or external settings")
	definitions = _definitions(root, kit, host, provider)
	events = definitions.get("hooks") or definitions.get("session-master") or definitions
	lines = installer._hook_lines(definitions, events is definitions)
	if not lines:
		raise ValueError("empty hook template")
	for _, key, _ in lines:
		if isinstance(key, tuple) and not (kit / key[0]).is_file():
			raise ValueError("missing hook script " + key[0])
	original = path.read_bytes() if path.exists() else None
	settings = json.loads(original, object_pairs_hook=installer._unique_object) if original is not None else {}
	_covered_commands(settings, definitions)
	merged = installer._merge_hooks(settings, definitions)
	result = "unchanged"
	if original is None or merged != json.loads(original):
		data = (json.dumps(merged, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
		installer._save_hooks(path, original, data)
		if path.read_bytes() != data:
			raise OSError("settings changed after writing")
		result = "installed" if original is None else "refreshed"
	return "%s (%d commands across %s)" % (result, len(lines), ", ".join(events))


def refresh(claim):
	"""Serialize changes with ownership transfers, then post one review receipt under the same fence."""
	from smk.session import home, inbox, locking, master_lock
	root = Path(home.PROJECT).resolve()
	kit = Path(home.KIT_DIR).resolve()
	with open(master_lock.GUARD, "a+") as guard:
		locking.lock_ex(guard)
		owner = master_lock.read_lock() or {}
		if not claim.get("fence_token") or any(owner.get(k) != claim.get(k) for k in ("pid", "name", "fence_token")):
			return
		master_lock.verify_owner_fence(owner)
		active = owner.get("provider")
		rows = ["Master hooks for %s, fence #%d." % (active or "unknown provider", owner["fence_token"])]
		if active not in installer._HOOK_HOSTS.values():
			rows.append("No automatic hook template for this provider.")
		for host, name in installer._HOOK_HOSTS.items():
			provider = installer._PM.provider(name)
			rel = provider.hook_file(host)
			if name != active and not (root / rel).is_file():
				continue
			try:
				result = merge_file(root, kit, host, provider)
			except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
				result = "FAILED (%s)" % exc
			rows.append("%s %s: %s" % (host, rel, result))
		rows.append("Inspect these project settings and review hook trust in the host. Reload if required.")
		rows.append("Run master.py hook-status for configuration, reported trust and recent execution. Supply --host-report FILE for saved host evidence.")
	inbox.post("master-hooks", "\n".join(rows), to=owner["name"], quiet=True, owner=owner)


def _read_local(path):
	"""Read at most one MiB from a regular file without following redirected settings or logs."""
	if path.resolve() != path or not path.is_file():
		raise ValueError("unavailable file")
	with path.open("rb") as stream:
		data = stream.read(1048577)
	if len(data) > 1048576:
		raise ValueError("file too large")
	return data


def _host_report(path):
	"""Index a saved host report by source, event, matcher and exact command. Ambiguous records give no evidence."""
	data = json.loads(_read_local(path.absolute()), object_pairs_hook=installer._unique_object)
	result = data.get("result", data)
	records = {}
	for group in result.get("data", [result]):
		for hook in group["hooks"]:
			if not isinstance(hook, dict) or not all(isinstance(hook.get(k), str) for k in ("sourcePath", "eventName", "command")):
				continue
			matcher = hook.get("matcher")
			if matcher is not None and not isinstance(matcher, str):
				continue
			key = (Path(hook["sourcePath"]), hook["eventName"].casefold(), matcher or "", hook["command"])
			records[key] = hook if key not in records else {}
	return records


def _timestamp(value, now):
	"""Accept UTC observation times through the instant of the check."""
	if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z", value):
		stamp = timefmt.parse_utc(value)
		if stamp is not None and 0 < stamp <= now:
			return stamp
	return 0


def _shell_activity(state, now):
	"""Return shell guard times by protocol. Both post-hook and event-hook can emit a finish record."""
	from smk.usage import command_audit
	latest = {}
	try:
		raw = _read_local(state / command_audit.LOG)
	except (OSError, ValueError, RuntimeError):
		return latest
	for line in raw.splitlines():
		try:
			row = json.loads(line, object_pairs_hook=installer._unique_object)
		except (ValueError, RecursionError):
			continue
		if not isinstance(row, dict) or not isinstance(row.get("protocol"), str) or row.get("shape") not in command_audit.SHAPES:
			continue
		if row.get("event") not in ("start", "blocked") or row["shape"] in ("file-tool", "other-tool"):
			continue
		key = row["protocol"]
		latest[key] = max(latest.get(key, 0), _timestamp(row.get("ts"), now))
	return latest


def _entries(settings, key):
	"""Yield hook identities from grouped, flat and standalone provider settings."""
	events = settings.get(key, {}) if key else settings
	for event, groups in events.items():
		if not isinstance(groups, list):
			raise ValueError("invalid event")
		for group in groups:
			hooks = group.get("hooks", [group])
			if not isinstance(hooks, list):
				raise ValueError("invalid hook list")
			for hook in hooks:
				if hook.get("type", "command") == "command":
					yield event, group.get("matcher") or "", hook.get("bash") or hook.get("command")


def _covers(current, expected):
	"""Recognize the installer's broader literal matchers without evaluating project regular expressions."""
	return current == expected or (re.fullmatch(r"\w+(?:\|\w+)*", current) and re.fullmatch(r"\w+(?:\|\w+)*", expected)
	                               and set(expected.split("|")) < set(current.split("|")))


def _hook_rows(host, path, template, settings, records, activity, now):
	"""Compare each template command independently. Only shell handlers can claim command audit evidence."""
	if "version" in template and settings.get("version") != template["version"]:
		raise ValueError("incompatible hooks version")
	key = next((k for k in ("hooks", "session-master") if k in template), None)
	current = list(_entries(settings, key))
	protocol = "devin-local" if host == "devin-desktop" else host
	rows = []
	for event, matcher, command in _entries(template, key):
		script, args = installer._kit_hook_id(command)
		matches = [m for e, m, c in current if e == event and c == command and _covers(m, matcher)]
		report = {}
		seen, source = 0, "unknown"
		if len(matches) == 1:
			report = records.get((path, event.casefold(), matches[0], command), {})
			seen = _timestamp(report.get("lastObservedAt"), now)
			if seen:
				source = "host-report"
			if (script == "master.py" and args == "hook" and activity.get(protocol, 0) > seen
			    and (event in ("pre_run_command", "beforeShellExecution", "preToolUse")
			         or re.search(r"\b(Bash|run_command|run_shell_command|exec)\b", matcher))):
				seen, source = activity[protocol], "command-audit"
		trust = report.get("trustStatus")
		enabled = report.get("enabled")
		rows.append(dict(event=event, matcher=matcher, hook=(script + " " + args).strip(), configured="yes" if matches else "no",
		                 trusted={"trusted": "yes", "untrusted": "no"}.get(trust, "unknown") if isinstance(trust, str) else "unknown",
		                 enabled="yes" if enabled is True else "no" if enabled is False else "unknown",
		                 observed=("yes" if now - seen <= 86400 else "stale") if seen else "unknown", source=source,
		                 last_observed=timefmt.format_utc(seen) if seen else "unknown"))
	return rows


def hook_status(root, kit, state, host=None, host_report=None, now=None):
	"""Inspect project settings, a host snapshot and retained audit events without invoking hooks or hosts."""
	now = time.time() if now is None else now
	activity = _shell_activity(state, now)
	records, hosts, warnings = {}, [], []
	invalid = (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError)
	if host_report:
		try:
			records = _host_report(host_report)
		except invalid:
			warnings.append("Host report unavailable or invalid. Host evidence is unknown.")
	for name, owner in installer._HOOK_HOSTS.items():
		if host and name != host:
			continue
		provider = installer._PM.provider(owner)
		rel = provider.hook_file(name)
		path = root / rel
		result = dict(host=name, path=rel, configured="unknown", hooks=[])
		try:
			if path.resolve() == path and not path.exists():
				if not host:
					continue
				result["configured"] = "no"
			else:
				definitions = _definitions(root, kit, name, provider)
				settings = json.loads(_read_local(path), object_pairs_hook=installer._unique_object)
				rows = _hook_rows(name, path, definitions, settings, records, activity, now)
				count = sum(row["configured"] == "yes" for row in rows)
				result.update(hooks=rows, configured="no" if not count else "yes" if count == len(rows) else "partial")
		except invalid:
			warnings.append(rel + " or its template is unreadable, linked or invalid.")
		hosts.append(result)
	return dict(hosts=hosts, warnings=warnings, recent_hours=24)


def cmd_hook_status(name, args):
	"""Print the read-only project hook comparison in text or JSON."""
	import argparse
	from smk.session import home
	parser = argparse.ArgumentParser(prog="master.py hook-status")
	parser.add_argument("--host", choices=sorted(installer._HOOK_HOSTS))
	parser.add_argument("--host-report", type=Path)
	parser.add_argument("--json", action="store_true")
	options = parser.parse_args(args)
	report = hook_status(Path(home.PROJECT).resolve(), Path(home.KIT_DIR).resolve(), Path(home.STATE).absolute(), options.host, options.host_report)
	if options.json:
		print(json.dumps(report))
		return
	print("Project hooks (trust and enablement from --host-report, observations from host or local audit within 24h)")
	for warning in report["warnings"]:
		print(warning)
	if not report["hosts"]:
		print("No project hook settings found.")
	for item in report["hosts"]:
		print("{host} {path} configured={configured}".format(**item))
		for row in item["hooks"]:
			print("  {event} {matcher} {hook} configured={configured} trusted={trusted} enabled={enabled} "
			      "observed={observed} last={last_observed} source={source}".format(**row))
