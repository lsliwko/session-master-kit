"""System optimisations applied at the start of a session (session-master kit submodule, lazy-loaded by master.py).

A small pack of one-time, reversible measures that touch only folders that belong to the kit: the agents' work folders
(tooling.agent_cache_dir) and the copies folder. Never the project's sources, the state folder, the home folder or a system-wide
setting; no administrator rights, no password, no security feature (an antivirus or Defender exclusion is something only the owner
can decide; `optimize --list` says so).

Items (`master.py optimize --list` shows state, effect, reason and undo of each):
  cache-tag   all systems   a standard CACHEDIR.TAG file (https://bford.info/cachedir/) in the pure cache folders; tar --exclude-caches,
                            borg, restic and other backup tools skip such folders.
  time-machine macOS        `tmutil addexclusion` on the same folders (sticky exclusion, no sudo, `man tmutil`).
  no-index    Windows       the attribute "not content indexed" on the same folders (new files inherit it).
  fast-copies all systems   report only: whether agent copies can be copy-on-write clones (copies.fast_copies).
  disk        all systems   warning when a volume of the project, copies or state folder is under disk_warn_pct or disk_warn_gb free,
                            with the kit's own largest removable folders.
  sweep       all systems   the existing clean-up of finished agents' folders (work_sweep), started in the background when due.
Dropped, because no per-folder marker could be proven to work: Spotlight on macOS (on macOS 26 `.metadata_never_index` in an ordinary
folder is ignored and only a name ending in `.noindex` works, which would mean renaming the folder) and indexers on Linux.

Rules: idempotent (a check first, the result remembered per folder and kit version in <state>/system-optimisations.json), under
BUDGET_S at session start (slow work runs in a detached low-priority child and is reported at the next start), never raises into
a session, every error becomes one line. `optimize --undo` takes back what the kit itself set.

Config (project config file): "system_optimisations": {"enabled": false, "disabled": ["disk"], "disk_warn_pct": 10, "disk_warn_gb": 20}.
Without `enabled` the answer of `setup` counts; without either it stays off. An update never switches it on.
Python standard library only."""
import json
import os
import sys
import time

M = globals().get("M")	# injected by master._submod()

ITEMS = ("cache-tag", "time-machine", "no-index", "fast-copies", "disk", "sweep")
FOLDER_ITEMS = ("cache-tag", "time-machine", "no-index")
SLOW_ITEMS = ("time-machine",)	# run an external command (about a second): done by the detached child, not inside the session start
DEFAULTS = {"enabled": None, "disabled": [], "disk_warn_pct": 10.0, "disk_warn_gb": 20.0}
BUDGET_S = 0.8	# time limit of the part that runs inside the session start
RECHECK_S = 24 * 3600	# a folder item that was fine is not checked again for this long (same kit version)
WARN_REPEAT_S = 12 * 3600	# a disk warning for the same volume is repeated after this long
TAG_SIGNATURE = "Signature: 8a477f597d28d172789f06886806bc55"
TAG_TEXT = TAG_SIGNATURE + "\n# This folder holds a cache of the session-master kit. For information about cache directory tags see\n# https://bford.info/cachedir/\n"
PROTECTED = ("ledger.jsonl", "master-inbox.jsonl", "master.json", "copies.json", "session-master-config.json", "handover.md",
             "open-questions.md", "questions.jsonl", "tasks.jsonl")

INFO = {
	"cache-tag": ("write a CACHEDIR.TAG file into the work and copies folders",
	              "backup tools that honour the standard (tar --exclude-caches, borg, restic) skip rebuildable data",
	              "delete the file (only the one the kit wrote is removed)", ("darwin", "linux", "win32")),
	"time-machine": ("exclude the work and copies folders from Time Machine (sticky, no sudo)",
	                 "rebuildable copies are not backed up every hour", "tmutil removeexclusion, done by optimize --undo", ("darwin",)),
	"no-index": ("mark the work and copies folders as not content indexed",
	             "the Windows search indexer does not read thousands of changing files", "attribute cleared by optimize --undo", ("win32",)),
	"fast-copies": ("report whether agent copies are copy-on-write clones", "tells whether copies cost time and disk space",
	                "nothing is changed", ("darwin", "linux", "win32")),
	"disk": ("warn when a volume is nearly full and name the kit's largest removable folders",
	         "a full disk stops builds and agents halfway", "nothing is changed", ("darwin", "linux", "win32")),
	"sweep": ("run the clean-up of finished agents' folders in the background when it is due", "frees the space before the warning",
	          "nothing is changed (switch off with work_sweep.enabled)", ("darwin", "linux", "win32")),
}
OWNER_ONLY = ("Antivirus or Defender exclusions for the work folders speed up builds, but they lower protection: the kit never sets "
              "them; the owner can add the folders by hand.")


def settings():
	"""Return the "system_optimisations" config block with defaults (invalid values fall back)."""
	raw = M.CONFIG.get("system_optimisations")
	raw = raw if isinstance(raw, dict) else {}
	out = dict(DEFAULTS)
	if isinstance(raw.get("enabled"), bool):
		out["enabled"] = raw["enabled"]
	if isinstance(raw.get("disabled"), list):
		out["disabled"] = [str(x) for x in raw["disabled"]]
	for key in ("disk_warn_pct", "disk_warn_gb"):
		val = raw.get(key)
		if isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= val < float("inf"):
			out[key] = float(val)
	return out


def _platform():
	"""Return the platform_optimise module (loaded once, like platform_compat)."""
	return M._KL.load("smk_platform_optimise", os.path.join(M.KIT_DIR, "platform_optimise.py"), shared=True)


def _state_path():
	"""Return the path of the state file."""
	return os.path.join(M.STATE, "system-optimisations.json")


def _read():
	"""Return the state dict (empty when missing or unreadable)."""
	try:
		with open(_state_path(), encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else {}
	except (OSError, ValueError):
		return {}


def _write(st):
	"""Write the state file atomically; OSError when it cannot."""
	os.makedirs(M.STATE, exist_ok=True)
	tmp = _state_path() + ".tmp%d" % os.getpid()
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump(st, f, indent=1)
	M.PC.replace_atomic(tmp, _state_path())


def record_choice(state_dir, on):
	"""Store the answer of `setup` (True/False) in STATE_DIR; the config key `enabled` still wins."""
	path = os.path.join(state_dir, "system-optimisations.json")
	try:
		with open(path, encoding="utf-8") as f:
			st = json.load(f)
	except (OSError, ValueError):
		st = {}
	st = st if isinstance(st, dict) else {}
	st["choice"] = bool(on)
	os.makedirs(state_dir, exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		json.dump(st, f, indent=1)


def is_enabled(conf=None, st=None):
	"""Return True when the optimisations are switched on: config key, else the answer of setup, else off."""
	conf = conf or settings()
	if conf["enabled"] is not None:
		return conf["enabled"]
	return (st if st is not None else _read()).get("choice") is True


def _version():
	"""Return the kit version text."""
	try:
		with open(os.path.join(M.KIT_DIR, "VERSION"), encoding="utf-8") as f:
			return f.read().strip()
	except OSError:
		return "?"


def _real(p):
	"""Return the resolved absolute path of P."""
	return os.path.realpath(os.path.abspath(os.path.expanduser(p)))


def _inside(path, root):
	"""True when PATH is ROOT or below it."""
	return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def targets():
	"""Return the kit-owned folders that exist: the agents' work root and the copies folder (rebuildable data only)."""
	out = []
	work = M._work_root()
	if work:
		out.append(work)
	try:
		out.append(M._submod("copies").copies_dir())
	except Exception:
		pass
	return [p for p in dict.fromkeys(out) if os.path.isdir(p)]


def refuse_reason(path, roots=None):
	"""Return why PATH may not be touched, or None. Allowed: a kit folder (work root, copies folder) or below it, no link, and
	never the project, the state folder, the home folder or an ancestor of them, nor a folder that holds ledger-like files."""
	if os.path.islink(path):
		return "a link"
	real = _real(path)
	for name, protected in (("project", M.PROJECT), ("state folder", M.STATE), ("home folder", os.path.expanduser("~"))):
		p = _real(protected)
		if _inside(p, real):
			return "it is or holds the " + name
	if os.path.dirname(real) == real:
		return "a volume root"
	roots = [_real(r) for r in (roots if roots is not None else targets())]
	if not any(_inside(real, r) for r in roots):
		return "not a kit work or copies folder"
	try:
		held = [n for n in os.listdir(real) if n in PROTECTED]
	except OSError:
		held = []
	if held:
		return "it holds " + held[0]
	return None


class Ctx:
	"""What one run needs: the backend, the clock, the deadline and the saved state."""

	def __init__(self, backend, now=None, budget=None, conf=None, st=None):
		"""Make a context; BUDGET seconds from now is the deadline (None = no limit)."""
		self.backend = backend
		self.now = time.time() if now is None else now
		self.deadline = None if budget is None else time.monotonic() + budget
		self.conf = conf or settings()
		self.st = _read() if st is None else st
		self.version = _version()

	def out_of_time(self):
		"""True when the time limit is over."""
		return self.deadline is not None and time.monotonic() > self.deadline


def _tag_path(folder):
	"""Return the CACHEDIR.TAG path of FOLDER."""
	return os.path.join(folder, "CACHEDIR.TAG")


def _read_text(path):
	"""Return the text of PATH or None."""
	try:
		with open(path, encoding="utf-8") as f:
			return f.read(512)
	except (OSError, ValueError):
		return None


def _tag_check(ctx, folder):
	"""Return "ok" when CACHEDIR.TAG carries the signature, "todo" when missing, "foreign" when another file is in the way."""
	text = _read_text(_tag_path(folder))
	if text is None:
		return "foreign" if os.path.lexists(_tag_path(folder)) else "todo"
	return "ok" if text.startswith(TAG_SIGNATURE) else "foreign"


def _tag_apply(ctx, folder):
	"""Write CACHEDIR.TAG (exclusive create: an existing file is never overwritten)."""
	with open(_tag_path(folder), "x", encoding="utf-8") as f:
		f.write(TAG_TEXT)
	return True


def _tag_undo(ctx, folder):
	"""Delete CACHEDIR.TAG when it is exactly the kit's file."""
	if _read_text(_tag_path(folder)) == TAG_TEXT:
		os.unlink(_tag_path(folder))
		return True
	return False


def _tm_check(ctx, folder):
	"""Return "ok" when Time Machine skips FOLDER already, else "todo"."""
	return "ok" if ctx.backend.backup_excluded(folder) else "todo"


def _tm_apply(ctx, folder):
	"""Exclude FOLDER from Time Machine."""
	ctx.backend.backup_exclude(folder)
	return True


def _tm_undo(ctx, folder):
	"""Remove the exclusion the kit set."""
	ctx.backend.backup_include(folder)
	return True


def _ix_check(ctx, folder):
	"""Return "ok" when FOLDER is marked not content indexed, else "todo"."""
	return "ok" if ctx.backend.index_excluded(folder) else "todo"


def _ix_apply(ctx, folder):
	"""Mark FOLDER as not content indexed."""
	ctx.backend.index_exclude(folder)
	return True


def _ix_undo(ctx, folder):
	"""Clear the mark the kit set."""
	ctx.backend.index_include(folder)
	return True


FOLDER_FUNCS = {"cache-tag": (_tag_check, _tag_apply, _tag_undo), "time-machine": (_tm_check, _tm_apply, _tm_undo),
                "no-index": (_ix_check, _ix_apply, _ix_undo)}


def _supported(ctx, name):
	"""True when the item works on this system."""
	if name == "time-machine":
		return ctx.backend.backup_supported()
	if name == "no-index":
		return ctx.backend.index_supported()
	return True


def _active(ctx, name):
	"""True when the item is not switched off and works on this system."""
	return name not in ctx.conf["disabled"] and _supported(ctx, name)


def run_folder_items(ctx, folders, dry=False, quick=False):
	"""Check (and apply unless DRY) the folder items over FOLDERS. Return (lines, changed) where lines describe what was or would be done.

	QUICK leaves out the items that run an external command; the ones still due are counted in ctx.deferred (the child does them)."""
	lines, changed = [], 0
	ctx.deferred = getattr(ctx, "deferred", 0)
	rec = ctx.st.setdefault("folders", {})
	for folder in folders:
		why = refuse_reason(folder, folders)
		if why:
			lines.append("refused %s: %s" % (folder, why))
			continue
		for name in FOLDER_ITEMS:
			if not _active(ctx, name):
				continue
			if ctx.out_of_time():
				lines.append("time limit reached, the rest runs at the next start")
				return lines, changed
			entry = rec.setdefault(folder, {}).get(name) or {}
			if entry.get("version") == ctx.version and entry.get("ok") and ctx.now - entry.get("checked", 0) < RECHECK_S and not dry:
				continue
			if quick and name in SLOW_ITEMS:
				ctx.deferred += 1
				continue
			check, apply, _ = FOLDER_FUNCS[name]
			try:
				state = check(ctx, folder)
				if state == "foreign":
					lines.append("%s %s: another file is in the way, left alone" % (name, folder))
					rec[folder][name] = {"version": ctx.version, "ok": False, "checked": ctx.now}
				elif state == "ok":
					if not dry:
						rec[folder][name] = {"version": ctx.version, "ok": True, "checked": ctx.now, "set": bool(entry.get("set") or entry.get("tried"))}
				elif dry:
					lines.append("would %s: %s" % (name, folder))
				else:
					apply(ctx, folder)
					changed += 1
					rec[folder][name] = {"version": ctx.version, "ok": True, "checked": ctx.now, "set": True}
					lines.append("%s set: %s" % (name, folder))
			except Exception as ex:
				lines.append("%s %s failed: %s" % (name, folder, str(ex) or type(ex).__name__))
				rec.setdefault(folder, {})[name] = {"version": ctx.version, "ok": False, "checked": ctx.now, "tried": name != "cache-tag"}
	return lines, changed


def undo(ctx, dry=False):
	"""Take back what the kit set, from the record. Return the list of lines."""
	lines = []
	rec = ctx.st.get("folders") or {}
	for folder in list(rec):
		for name in list(rec[folder]):
			entry = rec[folder][name]
			if not entry.get("set") or name not in FOLDER_FUNCS:
				continue
			if dry:
				lines.append("would undo %s: %s" % (name, folder))
				continue
			try:
				if os.path.isdir(folder):
					FOLDER_FUNCS[name][2](ctx, folder)
				lines.append("%s undone: %s" % (name, folder))
				del rec[folder][name]
			except Exception as ex:
				lines.append("%s undo %s failed: %s" % (name, folder, str(ex) or type(ex).__name__))
		if not rec[folder]:
			del rec[folder]
	return lines


def fast_copies_line():
	"""Return a one-line answer of copies.fast_copies, or a note that the probe is not in this kit copy."""
	try:
		fn = getattr(M._submod("copies"), "fast_copies", None)
		if fn is None:
			return "fast copies: probe copies.fast_copies not present in this kit"
		ans = fn()
		return "fast copies: %s%s" % (ans.get("state"), " (%s)" % ans["reason"] if ans.get("reason") else "")
	except Exception as ex:
		return "fast copies: unknown (%s)" % (str(ex) or type(ex).__name__)


def _dir_size(path, deadline_s=0.5):
	"""Return the size of PATH in bytes, counted for at most DEADLINE_S seconds (a lower bound when cut)."""
	end, total, stack = time.monotonic() + deadline_s, 0, [path]
	while stack and time.monotonic() < end:
		try:
			with os.scandir(stack.pop()) as it:
				for e in it:
					if e.is_symlink():
						continue
					if e.is_dir(follow_symlinks=False):
						stack.append(e.path)
					else:
						total += e.stat(follow_symlinks=False).st_size
		except OSError:
			continue
	return total


def disk_warnings(ctx, scan=False):
	"""Return warning lines for volumes under the limits; SCAN adds the largest removable kit folders (slower, background only)."""
	disk_free = _platform().disk_free
	conf, lines, seen = ctx.conf, [], set()
	probes = [("project", M.PROJECT), ("state", M.STATE)] + [("kit folder", t) for t in targets()]
	warned = ctx.st.setdefault("warned", {})
	for label, path in probes:
		try:
			free, total = disk_free(path)
			dev = os.stat(path).st_dev if os.path.exists(path) else path
		except OSError:
			continue
		if dev in seen or not total:
			continue
		seen.add(dev)
		pct = 100.0 * free / total
		if pct >= conf["disk_warn_pct"] and free >= conf["disk_warn_gb"] * 2 ** 30:
			continue
		key = "disk:%s" % dev
		if 0 <= ctx.now - warned.get(key, 0) < WARN_REPEAT_S and not scan:
			continue
		warned[key] = ctx.now
		text = "disk of %s: %.0f %% (%.1f GB) free" % (label, pct, free / 2 ** 30)
		if scan:
			big = []
			for t in targets():
				try:
					for e in os.scandir(t):
						if e.is_dir(follow_symlinks=False):
							big.append((_dir_size(e.path, 0.3), e.path))
				except OSError:
					pass
			big.sort(reverse=True)
			if big:
				text += "; largest removable: " + ", ".join("%s %.1f GB" % (p, s / 2 ** 30) for s, p in big[:3])
		lines.append(text)
	return lines


def _sweep_due(ctx):
	"""True when the periodic clean-up is due and enabled."""
	try:
		ws = M._submod("work_sweep")
		conf = ws.settings()
		last = float((M._read_state_json(ws._state_path(), dict)).get("last") or 0)
		return conf["enabled"] and (ctx.now - last >= conf["interval_hours"] * 3600 or ws.pending())
	except Exception:
		return False


def run_sweep(ctx):
	"""Run the existing clean-up when due (master only); return its log line or None."""
	if not _sweep_due(ctx) or M.master_blocks(M.session_pid()):
		return None
	return M._submod("work_sweep").loop_step(ctx.now)


def apply_all(ctx, dry=False, background=False):
	"""Run every enabled item. BACKGROUND runs the slow ones (disk scan, sweep). Return (lines, changed)."""
	lines, changed = run_folder_items(ctx, targets(), dry)
	if "fast-copies" not in ctx.conf["disabled"] and not background:
		lines.append(fast_copies_line())
	if "disk" not in ctx.conf["disabled"]:
		lines += disk_warnings(ctx, scan=background or dry)
	if "sweep" not in ctx.conf["disabled"] and (background or dry) and not dry:
		line = run_sweep(ctx)
		if line:
			lines.append(line)
	return lines, changed


def list_items(ctx):
	"""Return the lines of `optimize --list`: per item state, effect, reason and undo; then what is dropped."""
	lines = ["system optimisations: %s (config system_optimisations.enabled or the answer of setup; update never switches it on)" %
	         ("ON" if is_enabled(ctx.conf, ctx.st) else "off")]
	for name in ITEMS:
		what, why, undo_text, systems = INFO[name]
		if name in ctx.conf["disabled"]:
			state = "switched off"
		elif not _supported(ctx, name):
			state = "not for this system"
		elif name in FOLDER_ITEMS:
			done = [f for f, d in (ctx.st.get("folders") or {}).items() if (d.get(name) or {}).get("ok")]
			state = "ok on %d folder(s)" % len(done) if done else "not applied"
		else:
			state = "active"
		lines.append("%-12s %-19s %s\n%12s why: %s\n%12s undo: %s" % (name, "[" + state + "]", what, "", why, "", undo_text))
	lines.append("Not done by the kit: " + OWNER_ONLY)
	lines.append("Dropped (not provable): Spotlight on macOS (the marker file .metadata_never_index is ignored in ordinary folders), indexers on Linux.")
	return lines


def session_line(now=None, backend=None):
	"""Return the at most one line for the session start (None when disabled, nothing changed and nothing needs attention).

	Never raises. Fast items run here under BUDGET_S; the slow ones run in a detached low-priority child, whose result
	(`pending` in the state file) is printed once at the next start."""
	try:
		conf = settings()
		st = _read()
		if not is_enabled(conf, st):
			return None
		ctx = Ctx(backend or _platform().Backend(), now, BUDGET_S, conf, st)
		lines, changed = run_folder_items(ctx, targets(), quick=True)
		pending = st.pop("pending", None) or []
		lines += pending
		lines += disk_warnings(ctx)
		wanted = ctx.deferred or ("sweep" not in conf["disabled"] and _sweep_due(ctx))
		spawn = bool(wanted and not st.get("child") and backend is None)
		if spawn:
			st["child"] = ctx.now
		elif st.get("child") and ctx.now - st["child"] > 3600:
			st.pop("child", None)
		_write(st)	# before the child starts: the child writes its result into the same file
		if spawn:
			_spawn_child()
		return ("system optimisations: " + "; ".join(lines)) if lines else None
	except Exception as ex:
		return "system optimisations: skipped (%s)" % (str(ex) or type(ex).__name__)


def _spawn_child():
	"""Start `master.py optimize --background` detached; failures are ignored."""
	try:
		M.PC.spawn_detached([sys.executable, "-I", os.path.join(M.KIT_DIR, "master.py"), "optimize", "--background"],
		                  os.path.join(M.STATE, "system-optimisations.log"))
	except Exception:
		pass


def cli(args, out=print, backend=None):
	"""`master.py optimize [--list|--dry-run|--apply|--undo]`; return the exit code. Default is --list.

	--apply and --undo work even when the switch is off (an explicit command); --background is the detached child of the session start."""
	flags = [a for a in args if a.startswith("--")]
	if len(flags) != len(args) or len(flags) > 1 or (flags and flags[0] not in ("--list", "--dry-run", "--apply", "--undo", "--background")):
		sys.stderr.write("usage: master.py optimize [--list|--dry-run|--apply|--undo]\n")
		return 2
	mode = flags[0] if flags else "--list"
	ctx = Ctx(backend or _platform().Backend(), None, None)
	if mode == "--list":
		for line in list_items(ctx):
			out(line)
		return 0
	if mode == "--undo":
		lines = undo(ctx)
		if lines:
			_write(ctx.st)
		for line in lines or ["nothing to undo"]:
			out(line)
		return 0
	dry = mode == "--dry-run"
	if mode == "--background":
		if not is_enabled(ctx.conf, ctx.st):
			return 0
		ctx.st = _read()
	lines, _ = apply_all(ctx, dry, background=mode == "--background")
	if not dry:
		ctx.st.pop("child", None)
		if mode == "--background":
			ctx.st["pending"] = lines
		_write(ctx.st)
	for line in lines or ["nothing to do"]:
		out(line)
	if dry:
		out("dry run: nothing changed")
	return 0
