"""The hook warnings of the Context window panel: hooks that are missing, not trusted by the host or silent in the running master
session. Read only; files are read again only when their time stamp or size changed. A case that cannot be known gives no warning."""
import os
from pathlib import Path
import re
import time
import tomllib

from smk.base.binding import for_master
from smk.base.flat import submod
from smk.dashboard import shared
from smk.session import hook_calls



class _Install:
	"""An install module loaded on the first request for hook warnings."""

	def __init__(self, place):
		self.place = place

	def __getattr__(self, name):
		from smk.install import install_check
		return getattr(for_master(install_check, submod).hook_modules()[self.place], name)


installer, master_hooks = _Install(0), _Install(1)

_HOSTS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "cursor": "Cursor", "windsurf": "Windsurf",
          "devin-desktop": "Devin Desktop", "copilot": "Copilot"}
EVERY = 60# seconds: the silent-hooks check reads the transcript at most this often
_STOPS = {	# hook name -> what does not work without it
	"hook": "commands are not checked or logged", "write-gate": "writes of sessions without the master lock are not refused",
	"codex-patch": "file patches are not checked", "agent-brief": "agent briefs are not checked", "agent-hook": "started agents are not recorded",
	"post-hook": "syntax errors after an edit are not reported", "session-hook": "a new or compacted session does not get its master notes",
	"prompt-hook": "inbox messages are not shown with your messages", "main-context": "context size notices are missing",
	"stop-hook": "the check at the end of a turn does not run", "feedback-stop": "model feedback is not recorded",
	"event-hook": "compactions and ended agents are not recorded", "reread-guard": "repeated file reads are not refused",
	"context-cap": "agents are not held to their context limit",
}
_cache = {}	# "files" -> (stamp, items); "silent" -> (stamp, time of the check, answer)


def _stamp(paths):
	"""(path, mtime, size) of each of PATHS; None for the ones that are not there."""
	out = []
	for path in paths:
		try:
			st = os.stat(path)
			out.append((str(path), st.st_mtime_ns, st.st_size))
		except OSError:
			out.append((str(path), None, None))
	return tuple(out)


def _hook_name(label):
	"""The hook.sh name of the hook LABEL ("script args") of a hook_status row."""
	return next((n for n, (script, args) in hook_calls.HOOKS.items() if " ".join((script,) + args) == label), label)


def _ignored():
	"""The names of the "hook_warnings" setting that are left out on purpose ("NAME" or "HOST:NAME"); None = no warnings at all."""
	block = shared.M.CONFIG.get("hook_warnings")
	if block is False:
		return None
	names = block.get("ignore") if isinstance(block, dict) else None
	return frozenset(n for n in names if isinstance(n, str)) if isinstance(names, list) else frozenset()


def _command(root, kit, host):
	"""The command that adds the missing hooks of HOST."""
	if kit.parent == root:
		return "python3 -I %s/installer.py setup . --provider %s" % (kit.name, host)
	return "python3 -I \"%s\" claim --me NAME" % (kit / "master.py")	# an outside kit: setup would copy the kit into the project


def _rows(root, kit, host):
	"""The hook_status rows of HOST (None when unknown); every settings file that the host reads counts."""
	provider = installer._PM.provider(installer._HOOK_HOSTS[host])
	path = root / provider.hook_file(host)
	also = [Path(p) for p in getattr(provider, "settings_files", lambda _: [])(str(root))]
	report = master_hooks.hook_status(root, kit, Path(shared.M.STATE), host, also_files=[p for p in also if p != path])["hosts"]
	return report[0]["hooks"] if report and report[0]["configured"] != "unknown" else None


def missing_rows(root, kit, host, ignore):
	"""The rows of HOST that are not configured and not left out on purpose."""
	return [r for r in _rows(root, kit, host) or [] if r["configured"] == "no"
	        and not {_hook_name(r["hook"]), "%s:%s" % (host, _hook_name(r["hook"]))} & ignore]


def ignorable(name):
	"""A host-qualified hook name that a warning can offer to ignore."""
	host, _, hook = name.partition(":")
	return host in _HOSTS and hook in hook_calls.HOOKS


def _codex_untrusted(path, rows, beat):
	"""Hook names of the kit in the Codex hook file PATH that the user has not trusted (or has switched off); [] when that is unknown."""
	home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
	try:
		with open(os.path.join(home, "config.toml"), "rb") as f:
			state = tomllib.load(f).get("hooks", {}).get("state", {})
		settings = master_hooks.json.loads(master_hooks._read_local(path))
		ours = {_hook_name(r["hook"]) for r in rows}
		found = []
		for event, groups in settings.get("hooks", {}).items():
			snake = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
			for g, group in enumerate(groups):
				for h, hook in enumerate(group.get("hooks", [])):
					nid = installer._kit_hook_id(hook.get("command"))
					name = nid and _hook_name(" ".join(p for p in nid if p))
					if name in ours:
						found.append((name, state.get("%s:%s:%d:%d" % (path, snake, g, h))))
	except (OSError, ValueError, TypeError, KeyError, AttributeError):
		return []
	# No record of this file at all, but the hooks of the session ran: the record is kept in a way the kit does not know.
	if beat and not any(str(key).startswith("%s:" % path) for key in state):
		return []
	return sorted({name for name, entry in found if not isinstance(entry, dict) or not entry.get("trusted_hash")
	               or entry.get("enabled") is False})


def _file_items(root, kit, master_host, beat, ignore):
	"""The warnings that come from the hook files: the master host first, then other hosts that have an incomplete file."""
	items = []
	for host, owner in installer._HOOK_HOSTS.items():
		provider = installer._PM.provider(owner)
		path = root / provider.hook_file(host)
		own = host == master_host
		if not own and not path.is_file():
			continue
		rows = _rows(root, kit, host)
		if rows is None:
			continue
		missing = sorted({_hook_name(r["hook"]) for r in missing_rows(root, kit, host, ignore)})
		title = _HOSTS.get(host, host)
		if missing and not path.is_file() and all(r["configured"] == "no" for r in rows):
			items.append(dict(kind="missing", minor=False, title="No %s hooks are installed" % title,
			                  text="Commands are not checked and the master session is not watched.", command=_command(root, kit, host)))
		elif missing and own:
			items.append(dict(kind="missing", minor=False, title="Hooks missing for %s" % title,
			                  text="Without them: %s." % "; ".join(_STOPS.get(n, n) for n in missing), command=_command(root, kit, host)))
		elif missing:
			items.append(dict(kind="missing", minor=True, title="%s hooks incomplete: %s" % (title, ", ".join(missing)),
			                  text="", command=_command(root, kit, host)))
		if items and items[-1]["kind"] == "missing" and "host" not in items[-1] and missing:
			items[-1].update(host=host, apply=kit.parent == root, ignore=[f"{host}:{name}" for name in missing])
		if own and host == "codex" and path.is_file():
			untrusted = [n for n in _codex_untrusted(path, rows, beat) if n not in ignore and "codex:" + n not in ignore]
			if untrusted:
				items.append(dict(kind="untrusted", minor=False, title="Codex does not trust %d hook(s)" % len(untrusted),
				                  text="Not running: %s. Run /hooks in Codex and trust the entries." % ", ".join(untrusted), command="/hooks",
				                  ignore=[f"codex:{name}" for name in untrusted]))
	return items


def _silent(provider, sid, now):
	"""True when the running master session works but none of its prompt and post hooks ran (Provider.hook_calls_since knows it)."""
	folder = getattr(provider, "transcript_dir", None)
	if not folder or not sid or not folder(shared.M.PROJECT):
		return False
	beat, transcript = shared.M.hook_beat_path(sid), os.path.join(folder(shared.M.PROJECT), str(sid) + ".jsonl")
	try:
		if now - os.path.getmtime(beat) < EVERY * 2:	# a hook ran just now: nothing to read
			return False
	except OSError:
		pass
	stamp = _stamp((beat, transcript))
	old = _cache.get("silent")
	if old and (old[0] == stamp or (old[0][0] == stamp[0] and now - old[1] < EVERY)):
		return old[2]
	from smk.upkeep import maintenance
	answer = bool(for_master(maintenance, shared.M._submod).hook_warning())
	_cache["silent"] = stamp, now, answer
	return answer


def master_host(root, name):
	"""The hook host of the master provider NAME in the project ROOT, or None."""
	hosts = [h for h, p in installer._HOOK_HOSTS.items() if p == name]
	return next((h for h in hosts if (root / installer._PM.provider(name).hook_file(h)).is_file()), hosts[0] if hosts else None)


def warnings(master, now=None):
	"""The hook warnings for MASTER (the lock facts of the panel snapshot); [] when all is well or nothing is known."""
	try:
		ignore = _ignored()
		if ignore is None or not (master or {}).get("alive"):
			return []
		lock = shared.M.read_lock() or {}
		name, sid = lock.get("provider"), lock.get("session_id")
		provider = shared.P.get_provider(name)
		if not provider or name != master.get("provider"):
			return []
		root, kit = Path(shared.M.PROJECT).resolve(), Path(shared.M.KIT_DIR).resolve()
		host = master_host(root, name)
		beat = bool(sid) and os.path.exists(shared.M.hook_beat_path(sid))
		paths = [kit / "VERSION"]
		for h, owner in installer._HOOK_HOSTS.items():
			item = installer._PM.provider(owner)
			paths += [root / item.hook_file(h), kit / "templates" / ("hooks.%s.example.json" % item.hook_template(h))]
			paths += getattr(item, "settings_files", lambda _: [])(str(root))
		if host == "codex":
			paths.append(Path(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")) / "config.toml")
		stamp = (_stamp(paths), host, beat, ignore)
		if _cache.get("files", (None,))[0] != stamp:
			_cache["files"] = stamp, _file_items(root, kit, host, beat, ignore)
		items = list(_cache["files"][1])
		names = [f"{host}:{hook}" for hook in ("prompt-hook", "post-hook")
		         if host and hook not in ignore and f"{host}:{hook}" not in ignore]
		if (names or host is None) and _silent(provider, sid, time.time() if now is None else now):
			items.append(dict(kind="silent", minor=False, title="The hooks of the master session do not run",
			                  text="The session works, but no hook has run. Restart the master session.", command="", ignore=names))
		return items
	except Exception:	# a warning must never break the panel
		return []
