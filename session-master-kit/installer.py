#!/usr/bin/env python3
"""Install, migrate, and platform-check helpers for session-master-kit (lazy-loaded by master.py)."""
import json
import os
import re
import shutil
import sys
import tempfile
import time


def _load_platform_compat():
	"""Load platform_compat.py (every OS-specific call of the kit) from this folder once, shared through sys.modules."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util as _ilu
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _ilu.spec_from_file_location("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"))
			mod = _ilu.module_from_spec(spec)
			sys.modules["smk_platform_compat"] = mod
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
	return mod


PC = _load_platform_compat()

open = PC.text_open  # text files are UTF-8 on every OS (plain open() off Windows)

M = globals().get("M")


def bind(master_mod):
	"""Bind the loaded master module as M (the shared namespace of the installer functions)."""
	global M
	M = master_mod


def platform_check():
	"""`master.py platform-check`: exercises the OS helpers (lock, process table, own process, parent chain, keep-awake command).
	Prints one line each; returns 0 when everything works."""
	import tempfile
	bad = 0

	def line(ok, what):
		"""Print one platform-check result line and count failures."""
		nonlocal bad
		bad += 0 if ok else 1
		print(("OK   " if ok else "FAIL ") + what)

	print(f"platform {PC.platform_name()}, python {sys.version.split()[0]}, state dir {M.STATE}")
	with tempfile.TemporaryDirectory() as d:
		p = os.path.join(d, "x.lock")
		f1, f2 = open(p, "a+"), open(p, "a+")
		M.lock_ex(f1)
		line(not M.lock_try(f2), "lock: second handle cannot take a held lock")
		M.lock_un(f1)
		line(M.lock_try(f2), "lock: free after unlock")
		M.lock_un(f2)
		f1.close()
		f2.close()
	rows = M.proc_rows()
	line(len(rows) > 3, f"process table: {len(rows)} processes")
	me = M.proc_row(os.getpid())
	line(bool(me) and me["start"] != "" and "python" in me["cmd"].lower(), "own process found with command line and start time")
	line(M.alive(os.getpid()) and not M.alive(2 ** 22 + 12345), "alive(): own pid yes, bogus pid no")
	line(M.ps(os.getppid()) is not None, "parent process found")
	line(bool(M.exe_name(me["cmd"])) if me else False, "exe_name of own command")
	cwd = M.proc_cwd(os.getpid())
	if not PC.cwd_known():
		line(cwd is None, "cwd: not readable on this OS (command-line match is used instead)")
	else:
		line(bool(cwd) and os.path.samefile(cwd, os.getcwd()), "cwd of own process")
	sp, prov = M.session_pid_and_provider()
	print(f"INFO session pid (coding-agent CLI or $SESSION_MASTER_PID): {sp} (provider: {prov or 'none'})")
	argv = M.keepawake_argv(5)
	print("INFO keep-awake command: " + (" ".join(argv[:3]) if argv else "none on this system (no-op)"))
	return 1 if bad else 0


# ==== install / migrate (10.0.0) ====
# The kit installs as ONE folder, <project>/session-master-kit/ (scripts, templates/, plus the project's own plugins/, briefs/ and
# session-master-config.json (or the older session-master.json), which an install or upgrade never touches). `migrate` moves an older install (tools/session-master/ or a forked
# folder) into it and leaves a thin forwarder at every old script path, so hooks, docs and scripts that name the old path keep working.
FORWARDER_MARK = "SESSION-MASTER-KIT FORWARDER"
_PROJECT_OWNED = ("plugins", "briefs", "session-master-config.json", "session-master.json", "session-master.example.json", ".state")	# in the kit folder, owned by the project: never copied or replaced
_NOT_PAYLOAD = ("__pycache__", ".DS_Store")


def kit_payload(kit_dir=None):
	"""Relative paths of the kit files in KIT_DIR (scripts, VERSION, templates/...), without the project-owned entries."""
	kit_dir = kit_dir or M.KIT_DIR
	out = []
	for root, dirs, files in os.walk(kit_dir):
		rel_root = os.path.relpath(root, kit_dir)
		if rel_root == ".":
			dirs[:] = [d for d in dirs if d not in _PROJECT_OWNED and d not in _NOT_PAYLOAD]
		else:
			dirs[:] = [d for d in dirs if d not in _NOT_PAYLOAD]
		for f in files:
			if f in _NOT_PAYLOAD or f.endswith((".pyc", ".pyo")) or (rel_root == "." and f in _PROJECT_OWNED):
				continue
			out.append(os.path.normpath(os.path.join(rel_root, f)))
	return sorted(out)


def _same_file(a, b):
	"""True when both files can be read and have identical bytes."""
	try:
		with open(a, "rb") as fa, open(b, "rb") as fb:
			return fa.read() == fb.read()
	except OSError:
		return False


def drift_report(target):
	"""T80: `installer.py --drift TARGET`: compact report of kit files that differ between this kit and an installed copy
	(TARGET = project folder or its kit folder). plugins/, briefs/, .state/ and the configuration file are not compared. Exit 0 = same."""
	target = os.path.abspath(os.path.expanduser(target))
	dest = os.path.join(target, M.KIT_FOLDER) if os.path.isdir(os.path.join(target, M.KIT_FOLDER)) else target
	if not os.path.isfile(os.path.join(dest, "master.py")):
		print("drift: no kit at %s" % dest, file=sys.stderr)
		return 2
	here = set(kit_payload())
	there = set(kit_payload(dest))
	rd = lambda d: (open(os.path.join(d, "VERSION"), encoding="utf-8").read().strip() if os.path.isfile(os.path.join(d, "VERSION")) else "?")
	diff, size = [], lambda p: os.path.getsize(p)
	for rel in sorted(here & there):
		a, b = os.path.join(M.KIT_DIR, rel), os.path.join(dest, rel)
		if not _same_file(a, b):
			diff.append("%s (this %d B, installed %d B, %s)" % (rel.replace(os.sep, "/"), size(a), size(b),
			            "installed newer" if os.path.getmtime(b) > os.path.getmtime(a) else "this newer"))
	only_here = sorted(here - there)
	only_there = sorted(there - here)
	print("drift: this kit %s vs installed %s: %d differ, %d only here, %d only installed" % (rd(M.KIT_DIR), rd(dest), len(diff), len(only_here), len(only_there)))
	for d in diff:
		print("  differs: " + d)
	for rel in only_here:
		print("  only here: " + rel.replace(os.sep, "/"))
	for rel in only_there:
		print("  only installed: " + rel.replace(os.sep, "/"))
	return 1 if (diff or only_here or only_there) else 0


def _atomic_write(path, data, mode=None):
	"""Write DATA (bytes or text) to PATH through a temporary file and replace, optionally setting the file mode."""
	os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
	tmp = path + ".tmp-%d" % os.getpid()
	with open(tmp, "wb") as f:
		f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
	if mode is not None:
		PC.apply_mode(tmp, mode)
	PC.replace_atomic(tmp, path)



# Project-level takeover instructions are generated at provider-native skill locations where
# available. Aider uses its documented read-file workflow; Ollama skills are loaded by its host agent.
def _providers_module():
	"""Load providers/__init__.py (the provider registry) from this folder once, without writing bytecode."""
	mod = sys.modules.get("smk_installer_providers")
	if mod is None:
		import importlib.util as _ilu
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _ilu.spec_from_file_location("smk_installer_providers", os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers", "__init__.py"))
			mod = _ilu.module_from_spec(spec)
			sys.modules["smk_installer_providers"] = mod
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
	return mod


_PM = _providers_module()
PROVIDER_HANDOVER_SKILLS = {p.NAME: (p.SKILL_PATH, p.SKILL_LABEL) for p in _PM.providers() if p.SKILL_PATH}
PROVIDER_SKILL_MARK = "<!-- Generated by session-master-kit; edits may be replaced on kit upgrade. -->"


def _notes_plugin_installed(target):
	"""Return True when the master_notes plugin file is present in TARGET's session-master-kit/plugins folder."""
	return os.path.isfile(os.path.join(target, "session-master-kit", "plugins", "master_notes.py"))


def _provider_handover_skill(provider, label, notes=False):
	"""Return the generated takeover skill text; step 5 names q-requests/improvements only when NOTES (master_notes installed) is true."""
	step5 = ("5. At handover, whenever capacity opens, after each completion or blocker and before ending a turn, check `master.py t-list`."
	         + (" With master_notes installed, review `q-requests` and promote or dismiss each request. Check `master.py improvements next` and run `master.py improvements queue` to link actionable notes to tasks before selecting work." if notes else ""))
	rel = PROVIDER_HANDOVER_SKILLS.get(provider, ("", ""))[0]
	# the frontmatter name of a SKILL.md equals its folder name (hosts list skills by folder)
	name = os.path.basename(os.path.dirname(rel)) if rel.endswith("/SKILL.md") else "session-master-handover-" + provider
	return "\n".join((
		"---", "name: " + name,
		"description: Take over or hand off the session-master role safely in a multi-provider project.", "---",
		PROVIDER_SKILL_MARK, "",
		"# Session-master handover — " + label, "",
		"Use this when taking over a stalled master session, switching providers, or handing the master role to another session.", "",
		"1. Read `docs/hard-rules.md` completely, then read `docs/handover.md` and `docs/open-tasks.md`.",
		"2. Identify this session using the host application's session name and provider. Claim master with `python3 -I session-master-kit/master.py claim <session-name>`.",
		"3. Review the claim output for older live sessions and unread inbox posts. Do not assume a provider's session is stopped just because its UI looks idle; communicate through `master.py post` and verify process status where possible.",
		"4. Reconcile shared state: run `inbox`, `status-all`, `t-list`, and `q-list`. Acknowledge inbox posts only after reading them. Check `lock-files` before editing shared files.",
		step5,
		"6. Start the highest-priority runnable task, including linked improvements, without waiting for a prompt. If input or approval is pending, continue independent work. Respect stop requests and safety rules. Otherwise keep going until no authorized work can advance. Log takeover findings and decisions and rewrite `docs/handover.md` after major changes.",
		"7. When handing off, post a concise status with completed work, checks, blockers, and the next action. The receiving session must claim master and reconcile its inbox before proceeding.", "",
		"Provider notes: " + " ".join(p.SKILL_NOTE for p in _PM.providers() if p.SKILL_NOTE),
		""))


def install_provider_handover_skills(target, dry=False):
	"""Create or refresh generated per-provider takeover skills without replacing user-authored files."""
	notes = _notes_plugin_installed(target)
	for provider, (rel, label) in PROVIDER_HANDOVER_SKILLS.items():
		path = os.path.join(target, rel)
		data = _provider_handover_skill(provider, label, notes)
		exists = os.path.exists(path)
		existing = _read_text(path)
		if exists and PROVIDER_SKILL_MARK not in existing:
			print("kept    %s (user-authored file; generated skill not installed)" % rel)
			continue
		if existing == data:
			continue
		print("%s %s" % ("would update" if dry and exists else "would create" if dry else "update" if exists else "create", rel))
		if not dry:
			_atomic_write(path, data)


def _remove_stale_temp_files(dest, dry=False):
	"""Delete (or with DRY list) the `NAME.tmp-<pid>` files that an interrupted `_atomic_write` left in the kit folder DEST."""
	if not os.path.isdir(dest):
		return
	for root, dirs, files in os.walk(dest):
		dirs[:] = [d for d in dirs if d not in _NOT_PAYLOAD and d not in ("plugins", "briefs")]
		for f in files:
			if re.search(r"\.tmp-\d+$", f):
				path = os.path.join(root, f)
				print("%s leftover temporary file %s" % ("would remove" if dry else "remove", os.path.relpath(path, dest).replace(os.sep, "/")))
				if not dry:
					try:
						os.remove(path)
					except OSError:
						pass


def install_kit(target, dry=False, prune=False):
	"""Install or upgrade the kit into TARGET/session-master-kit/ from this folder. Kit files are copied (changed ones replaced
	atomically; PRUNE moves installed files that are no longer part of the kit into <kit folder>/.state/pruned-<time>/ instead of only listing them);
	plugins/, briefs/ and the configuration file (session-master-config.json or the older session-master.json) of the target are never touched. Exit code 0, 2 on a usage error."""
	target = os.path.abspath(os.path.expanduser(target))
	if not os.path.isdir(target):
		print("install: no such project folder: " + target, file=sys.stderr)
		return 2
	dest = os.path.join(target, M.KIT_FOLDER)
	if os.path.normcase(os.path.abspath(dest)) == os.path.normcase(M.KIT_DIR):
		print("install: %s is this kit folder itself (run install from a kit checkout)" % dest, file=sys.stderr)
		return 2
	_remove_stale_temp_files(dest, dry)
	counts = {"new": 0, "updated": 0, "same": 0}
	for rel in kit_payload():
		src, dst = os.path.join(M.KIT_DIR, rel), os.path.join(dest, rel)
		if os.path.exists(dst) and _same_file(src, dst):
			counts["same"] += 1
			continue
		kind = "updated" if os.path.exists(dst) else "new"
		counts[kind] += 1
		print("%s %s/%s" % ("would copy" if dry else kind, M.KIT_FOLDER, rel.replace(os.sep, "/")))
		if not dry:
			with open(src, "rb") as f:
				_atomic_write(dst, f.read(), PC.mode_bits(os.stat(src)))
	print("install%s: %s -> %s (%d new, %d updated, %d unchanged; plugins/, briefs/, configuration file kept)" % (
		" --dry-run" if dry else "", M.KIT_DIR, dest, counts["new"], counts["updated"], counts["same"]))
	stale = sorted(set(kit_payload(dest)) - set(kit_payload())) if os.path.isdir(dest) else []
	if stale:
		keep = os.path.join(dest, ".state", "pruned-" + time.strftime("%Y%m%d-%H%M%S"))
		for rel in stale:
			verb = ("would move" if dry else "moved") if prune else "installed only (no longer in the kit; --prune moves it away):"
			print("%s %s/%s" % (verb, M.KIT_FOLDER, rel.replace(os.sep, "/")))
			if prune and not dry:
				os.makedirs(os.path.dirname(os.path.join(keep, rel)), exist_ok=True)
				PC.replace_atomic(os.path.join(dest, rel), os.path.join(keep, rel))
		if "providers.py" in stale and not (prune and not dry):
			print("WARNING: %s/providers.py is the registry of an older kit; the registry is now the providers/ package. A script that "
			      "loads providers.py by path keeps the old registry: move it away (master.py install PROJECT --prune) once nothing uses it." % M.KIT_FOLDER)
	old = [d for d in ("tools/session-master",) if os.path.isfile(os.path.join(target, d, "master.py"))
	       and not is_forwarder(os.path.join(target, d, "master.py"))]
	if old:
		print("OLDER INSTALL found: %s/ -> python3 -I %s/master.py migrate   (plugins, briefs, config move; forwarders at the old paths)"
		      % (old[0], M.KIT_FOLDER))
	install_provider_handover_skills(target, dry=dry)
	try:
		provider = M.session_provider()
	except Exception:
		provider = None
	prov = _PM.provider(provider)
	example = prov.HOOK_EXAMPLE if prov else ""
	if example:
		print("hooks: " + example % {"kit": M.KIT_FOLDER, "target": target})
	else:
		hints = "; ".join(p.HOOK_HINT for p in _PM.providers() if p.HOOK_HINT)
		print("hooks: provider examples are in %s/templates/; select the matching host configuration (%s)" % (M.KIT_FOLDER, hints))
	return 0


def _read_text(path):
	"""Return the text of PATH, or an empty string when it cannot be read."""
	try:
		with open(path, encoding="utf-8", errors="replace") as f:
			return f.read()
	except OSError:
		return ""


def is_forwarder(path):
	"""True when PATH is a forwarder written by migrate (the mark is in its first two lines)."""
	return FORWARDER_MARK in "\n".join(_read_text(path).split("\n")[:3])


def forwarder_text(name, rel_target):
	"""Source of a forwarder at an old path; REL_TARGET = new file relative to the forwarder's folder (forward slashes)."""
	if name.endswith(".sh"):
		return ("#!/bin/sh\n# %s (session-master-kit 10.0.0 `master.py migrate`): %s moved to %s.\n"
		        "# Runs that file with the same arguments; remove it when nothing calls this path any more.\n"
		        "exec \"$(dirname \"$0\")/%s\" \"$@\"\n" % (FORWARDER_MARK, name, M.KIT_FOLDER + "/" + name, rel_target))
	return ('#!/usr/bin/env python3\n'
	        '"""%s (session-master-kit 10.0.0 `master.py migrate`): %s moved to %s.\n'
	        'Run: runs that file with the same arguments, stdin, stdout and exit code. Imported: loads that file\'s names.\n'
	        'Remove it when nothing calls this path any more."""\n'
	        'import os, runpy, sys\n'
	        '_T = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), %r))\n'
	        'if __name__ == "__main__":\n'
	        '\tsys.argv[0] = _T\n'
	        '\trunpy.run_path(_T, run_name="__main__")\n'
	        'else:\n'
	        '\tglobals().update({k: v for k, v in runpy.run_path(_T, run_name=__name__).items() if not k.startswith("__")})\n'
	        % (FORWARDER_MARK, name, M.KIT_FOLDER + "/" + name, rel_target))


def _settings_files():
	"""Paths of the project's hook settings files of every registered provider (Provider.settings_files, project-local ones only)."""
	out = []
	for prov in _PM.iter_providers():
		out.extend(f for f in prov.settings_files(M.PROJECT) if _PM.path_inside(f, M.PROJECT) and f not in out)
	return out


def migrate(src=None, update_settings=False, dry=False):
	"""Move an older install (default tools/session-master/; --from DIR for a forked folder such as an older tools folder) into this kit
	folder: plugins/ and briefs/ files, the configuration file (+ the one in .claude/) merged into session-master-kit/
	session-master-config.json, kit scripts at the old paths replaced by forwarders, every replaced file backed up under the state dir.
	Files of the old folder that are not kit files stay where they are. Exit 0 = done (or nothing to do), 2 = usage error."""
	if os.path.basename(M.KIT_DIR) != M.KIT_FOLDER:
		print("migrate: run it with the installed %s/master.py (this one is in %s)" % (M.KIT_FOLDER, M.KIT_DIR), file=sys.stderr)
		return 2
	srcs = [src] if src else [d for d in ("tools/session-master",) if os.path.isdir(os.path.join(M.PROJECT, d))]
	if not srcs:
		print("migrate: no older install found (tools/session-master/); --from DIR names another folder")
		return 0
	rel_src = os.path.relpath(os.path.join(M.PROJECT, srcs[0]), M.PROJECT).replace(os.sep, "/").rstrip("/")
	old = os.path.join(M.PROJECT, rel_src)
	if not os.path.isdir(old) or os.path.normcase(os.path.abspath(old)) == os.path.normcase(M.KIT_DIR):
		print("migrate: not a folder (or this kit folder): " + rel_src, file=sys.stderr)
		return 2
	stamp = time.strftime("%Y%m%d-%H%M%S")
	bak = os.path.join(M.STATE, "migrate-backup", stamp)
	acts = []	# (verb, detail) lines

	def backup(path):
		"""Copy PATH into the migration backup folder (unless dry-run)."""
		if dry or not os.path.exists(path):
			return
		dst = os.path.join(bak, os.path.relpath(path, M.PROJECT))
		os.makedirs(os.path.dirname(dst), exist_ok=True)
		shutil.copy2(path, dst)

	def move_tree(name):
		"""Move the files of the old folder NAME into the kit folder, backing up replaced files."""
		s, d = os.path.join(old, name), os.path.join(M.KIT_DIR, name)
		if not os.path.isdir(s):
			return
		for root, dirs, files in os.walk(s):
			dirs[:] = [x for x in dirs if x not in _NOT_PAYLOAD]
			for f in files:
				if f in _NOT_PAYLOAD or f.endswith((".pyc", ".pyo")):
					continue
				a = os.path.join(root, f)
				b = os.path.join(d, os.path.relpath(a, s))
				r = os.path.relpath(a, M.PROJECT).replace(os.sep, "/")
				if os.path.exists(b) and not _same_file(a, b):
					acts.append(("KEPT", "%s (a different %s exists; compare by hand)" % (r, os.path.relpath(b, M.PROJECT).replace(os.sep, "/"))))
					continue
				acts.append(("move", "%s -> %s" % (r, os.path.relpath(b, M.PROJECT).replace(os.sep, "/"))))
				if not dry:
					backup(a)
					os.makedirs(os.path.dirname(b), exist_ok=True)
					if not os.path.exists(b):
						shutil.copy2(a, b)
					os.remove(a)

	move_tree("plugins")
	cbd = (M.CONFIG.get("tooling") or {}).get("briefs_dir") if isinstance(M.CONFIG.get("tooling"), dict) else None
	if not cbd or PC.posix_path(cbd).rstrip("/") == rel_src + "/briefs":	# briefs in the old default place -> kit folder
		move_tree("briefs")
	# config: old folder's session-master-config.json (or older session-master.json) and the one in .claude/ -> kit folder (kit-folder keys win); paths into the
	# old folder are rewritten to the kit folder
	new_cfg_path = M.P.config_file(M.KIT_DIR) or os.path.join(M.KIT_DIR, M.P.CONFIG_NAMES[0])
	merged = {}
	sources = [p for p in (M.P.config_file(os.path.join(M.PROJECT, M.P.default_project_dir())), M.P.config_file(old), new_cfg_path)
	           if p and os.path.isfile(p)]
	for p in sources:
		try:
			with open(p, encoding="utf-8") as f:
				d = M.P.json5_loads(f.read())
			if isinstance(d, dict):
				merged.update(d)
		except Exception as ex:
			acts.append(("KEPT", "%s (not valid JSON: %s; merge by hand)" % (os.path.relpath(p, M.PROJECT), M._oneline(ex))))
			sources = [x for x in sources if x != p]

	def repath(v):
		"""Rewrite strings (recursively) that point into the old install folder so they point into the kit folder."""
		if isinstance(v, str) and (PC.posix_path(v) == rel_src or PC.posix_path(v).startswith(rel_src + "/")):
			return M.KIT_FOLDER + PC.posix_path(v)[len(rel_src):]
		if isinstance(v, list):
			return [repath(x) for x in v]
		if isinstance(v, dict):
			return {k: repath(x) for k, x in v.items()}
		return v
	merged = repath(merged)
	old_cfgs = [p for p in sources if p != new_cfg_path]
	if old_cfgs:
		acts.append(("config", "%s -> %s" % (" + ".join(os.path.relpath(p, M.PROJECT).replace(os.sep, "/") for p in sources),
		                                      os.path.relpath(new_cfg_path, M.PROJECT).replace(os.sep, "/"))))
		if not dry:
			backup(new_cfg_path)
			_atomic_write(new_cfg_path, json.dumps(merged, indent=2) + "\n")
			for p in old_cfgs:
				backup(p)
				os.remove(p)
	# kit scripts at the old path -> forwarders; kit data files (VERSION) at the old path -> removed; other files stay
	payload = set(kit_payload())
	for f in sorted(os.listdir(old)):
		p = os.path.join(old, f)
		if not os.path.isfile(p):
			continue
		r = rel_src + "/" + f
		if f not in payload:
			if f not in ("session-master.json", "session-master-config.json"):
				acts.append(("stays", r + " (not a kit file)"))
			continue
		if is_forwarder(p):
			acts.append(("same", r + " (already a forwarder)"))
			continue
		if f.endswith((".py", ".sh")):
			rel_t = os.path.relpath(os.path.join(M.KIT_DIR, f), old).replace(os.sep, "/")
			acts.append(("forward", "%s -> %s/%s" % (r, M.KIT_FOLDER, f)))
			if not dry:
				backup(p)
				_atomic_write(p, forwarder_text(f, rel_t), PC.mode_bits(os.stat(p)))
		else:
			acts.append(("remove", r + " (kit file, now in %s/)" % M.KIT_FOLDER))
			if not dry:
				backup(p)
				os.remove(p)
	# hook commands that name the old folder
	pat = re.compile(re.escape(rel_src) + r"/([A-Za-z0-9_.-]+)")
	for sp in _settings_files():
		txt = _read_text(sp)
		hits = [m for m in pat.finditer(txt) if m.group(1) in payload]
		if not hits:
			continue
		names = sorted(set(m.group(1) for m in hits))
		if update_settings:
			acts.append(("settings", "%s: %d path(s) %s/{%s} -> %s/" % (os.path.relpath(sp, M.PROJECT), len(hits), rel_src, ",".join(names), M.KIT_FOLDER)))
			if not dry:
				new = pat.sub(lambda m: (M.KIT_FOLDER + "/" + m.group(1)) if m.group(1) in payload else m.group(0), txt)
				try:
					json.loads(new)
				except Exception as ex:
					acts.append(("KEPT", "%s (result would not be valid JSON: %s)" % (os.path.relpath(sp, M.PROJECT), M._oneline(ex))))
					continue
				backup(sp)
				_atomic_write(sp, new)
		else:
			acts.append(("hint", "%s names %d old path(s) (%s): forwarders keep them working; --update-settings rewrites them" %
			             (os.path.relpath(sp, M.PROJECT), len(hits), ", ".join(names))))
	for verb, detail in acts:
		print("%-8s %s" % (verb, detail))
	if not acts:
		print("nothing to migrate in " + rel_src)
	print("migrate%s: %s -> %s/%s" % (" --dry-run (nothing changed)" if dry else "", rel_src, M.KIT_FOLDER,
	                                  ("; backups: " + bak) if not dry and os.path.isdir(bak) else ""))
	if not dry:
		print("next: python3 -I %s/master.py plugins --check; then search docs/scripts for %s/ and switch them to %s/" % (M.KIT_FOLDER, rel_src, M.KIT_FOLDER))
	return 0
# ==== end install / migrate ====


# Project-local hook setup. Only the explicit setup command writes provider settings.
_HOOK_HOSTS = {host: p.NAME for p in _PM.providers() for host in p.HOOK_TEMPLATE_HOSTS}	# `--provider` names -> provider ids


def _unique_object(pairs):
	"""json object_pairs_hook: build a dict and reject duplicate keys."""
	obj = dict(pairs)
	if len(obj) != len(pairs):
		raise ValueError("duplicate JSON key")
	return obj


def _merge_hooks(settings, template):
	"""Merge command lists by event and matcher without changing project command options."""
	if not isinstance(settings, dict):
		raise ValueError("settings must be a JSON object")
	if "version" in template and settings.setdefault("version", template["version"]) != template["version"]:
		raise ValueError("incompatible hooks version")
	key = "hooks" if "hooks" in template else "session-master"
	events = settings.setdefault(key, {})
	if not isinstance(events, dict):
		raise ValueError("invalid hook section")

	def validate(items):
		"""Raise ValueError unless ITEMS is a list of objects."""
		if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
			raise ValueError("invalid hook list")

	def commands(items, additions):
		"""Append each hook of ADDITIONS that is not yet present (same command) to the first group of ITEMS."""
		for group in items:
			validate(group)
		for new in additions:
			field = "bash" if "bash" in new else "command"
			if not any(old.get(field) == new[field] for group in items for old in group):
				items[0].append(new)

	for event, entries in template[key].items():
		current = events.setdefault(event, [])
		validate(current)
		for entry in entries:
			if "hooks" not in entry:
				commands([current], [entry])
				continue
			groups = [g for g in current if g.get("matcher") == entry.get("matcher")]
			if not groups:
				current.append(entry)
			else:
				commands([group.get("hooks") for group in groups], entry["hooks"])
	return settings


def _save_hooks(path, original, data):
	"""Write the settings bytes `data` to `path` through a temp file, after saving the previous bytes next to it as a `.bak` copy.

	`original` is the content read earlier (None when the file did not exist); raise ValueError when the file changed since.
	"""
	if path.resolve() != path or (path.read_bytes() if path.exists() else None) != original:
		raise ValueError("settings changed while awaiting confirmation: " + str(path))
	path.parent.mkdir(parents=True, exist_ok=True)
	if original is not None:
		backup = str(path) + ".bak"
		if os.path.lexists(backup):
			backup += "." + str(time.time_ns())
		# 10.8.1: O_BINARY (Windows CRT descriptors default to text mode: LF -> CRLF, the backup would differ from the original)
		with os.fdopen(os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY | PC.O_BINARY, 0o600), "wb") as f:
			f.write(original)
		print("backup", backup)
	fd, tmp = tempfile.mkstemp(dir=str(path.parent))
	try:
		with os.fdopen(fd, "wb") as f:
			f.write(data)
		if original is not None:
			shutil.copymode(path, tmp)
		PC.replace_atomic(tmp, path)
	finally:
		if os.path.exists(tmp):
			os.unlink(tmp)


def _merge_mcp_entry(settings):
	"""Return SETTINGS (parsed `.mcp.json`) with the `session-master-search` server added; other servers and an existing entry stay as they are."""
	servers = settings.setdefault("mcpServers", {})
	if not isinstance(servers, dict):
		raise ValueError("mcpServers is not an object")
	servers.setdefault("session-master-search", {"command": "python3", "args": ["-I", "session-master-kit/search-mcp.py"]})
	return settings


def _drift(target, kit):
	"""Load the kit master when needed and print the drift report for TARGET."""
	import importlib.util
	if M is None:
		spec = importlib.util.spec_from_file_location("smk_drift_master", kit / "master.py")
		bind(importlib.util.module_from_spec(spec))
		spec.loader.exec_module(M)
	return drift_report(target)


def _setup(args, kit):
	"""Run `smk setup`: install the kit and merge hooks for the selected or detected hosts, with a preview and approval."""
	import argparse
	import importlib.util
	from pathlib import Path
	parser = argparse.ArgumentParser(prog="smk setup", description="Install the kit and merge project hooks in a trusted project.")
	parser.add_argument("project", nargs="?", default=".")
	parser.add_argument("--provider", action="append", choices=_HOOK_HOSTS, help="repeat to select hosts instead of detection")
	parser.add_argument("--dry-run", action="store_true")
	parser.add_argument("--mcp", action="store_true", help="also merge the session-master-search server into the project's .mcp.json")
	parser.add_argument("--yes", action="store_true", help="approve all listed changes without prompting")
	opts = parser.parse_args(args)
	root = Path(opts.project).expanduser().resolve()
	if not root.is_dir():
		parser.error("project directory does not exist")
	spec = importlib.util.spec_from_file_location("smk_setup_master", kit / "master.py")
	bind(importlib.util.module_from_spec(spec))
	spec.loader.exec_module(M)
	dest = root / M.KIT_FOLDER

	def detected(host):
		"""True when the host application of that provider is installed on this machine."""
		return _PM.provider(_HOOK_HOSTS[host]).host_detected(host)

	hosts = list(dict.fromkeys(opts.provider or [host for host in _HOOK_HOSTS if detected(host)]))
	print("Project:", root, "\nHook hosts:", ", ".join(hosts) or "none detected")
	print("Hooks execute project code. Review and approve trust separately in each host.")
	if dest != kit:
		for path in [dest / rel for rel in kit_payload()] + [root / rel for rel, _ in PROVIDER_HANDOVER_SKILLS.values()]:
			if path.resolve() != path:
				parser.error("refusing linked install path: " + str(path))
		if install_kit(str(root), dry=True):
			return 2
	changes = {}
	for host in hosts:
		rel = _PM.provider(_HOOK_HOSTS[host]).hook_file(host)
		path = root / rel
		if path.resolve() != path:
			parser.error("refusing linked settings: " + str(path))
		template = _PM.provider(_HOOK_HOSTS[host]).hook_template(host)
		definitions = json.loads((kit / "templates" / ("hooks." + template + ".example.json")).read_text(encoding="utf-8"))
		original = path.read_bytes() if path.exists() else None
		try:
			settings = json.loads(original, object_pairs_hook=_unique_object) if original is not None else {}
			merged = _merge_hooks(settings, definitions)
			if original is not None and merged == json.loads(original):
				print("unchanged", path)
				continue
			changes[path] = original, (json.dumps(merged, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
		except ValueError as e:
			parser.error(f"cannot merge {path}: {e}")
		print("merge and back up" if original is not None else "create", path)
	if opts.mcp:
		path = root / ".mcp.json"
		if path.resolve() != path:
			parser.error("refusing linked settings: " + str(path))
		original = path.read_bytes() if path.exists() else None
		try:
			settings = json.loads(original, object_pairs_hook=_unique_object) if original is not None else {}
			merged = _merge_mcp_entry(settings)
		except ValueError as e:
			parser.error(f"cannot merge {path}: {e}")
		if original is not None and merged == json.loads(original):
			print("unchanged", path)
		else:
			changes[path] = original, (json.dumps(merged, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
			print("merge and back up" if original is not None else "create", path)
	if opts.dry_run:
		return 0
	if not opts.yes and input("Apply changes? [y/N] ").strip().lower() not in ("y", "yes"):
		print("Cancelled")
		return 1
	if dest != kit and install_kit(str(root)):
		return 2
	for path, (original, data) in changes.items():
		_save_hooks(path, original, data)
	return 0


def cli():
	"""Console entry point for the wheel and the checkout's installer.py."""
	import subprocess
	from pathlib import Path
	kit = Path(__file__).resolve().parent
	args = sys.argv[1:]
	if not args or args[0] in ("-h", "--help"):
		print("smk setup [PROJECT] [--dry-run] [--provider HOST] [--yes]\n"
		      "smk install PROJECT [--dry-run]\nsmk dashboard [OPTIONS]\n"
		      "smk COMMAND [ARGS...]   Run a master.py command in a trusted project. See smk help.")
		return 0
	if args[0] == "setup":
		try:
			return _setup(args[1:], kit)
		except (OSError, ValueError, EOFError) as e:
			print("setup cancelled:", e, file=sys.stderr)
			return 2
	if args[0] == "--drift":	# T80: installer.py --drift TARGET
		if len(args) != 2:
			print("usage: installer.py --drift TARGET  (project folder or kit folder of an installed copy)", file=sys.stderr)
			return 2
		return _drift(args[1], kit)
	if args[0] == "--version":
		print((kit / "VERSION").read_text(encoding="utf-8").strip())
		return 0
	if args[0] != "install":
		cwd = Path.cwd()
		for root in (cwd, *cwd.parents):
			if (root / "session-master-kit/master.py").is_file():
				kit = root / "session-master-kit"
				break
			if (root / ".git").exists():
				break
		if not (root / "session-master-kit/master.py").is_file() and args[0] not in ("version", "help"):
			print("Run smk setup in a trusted project first.", file=sys.stderr)
			return 2
	script = "master.py"
	if args[0] == "dashboard":
		script = "dashboard.py"
		args = args[1:]
	return subprocess.call([sys.executable, "-I", str(kit / script), *args])


if __name__ == "__main__":
	sys.exit(cli())
