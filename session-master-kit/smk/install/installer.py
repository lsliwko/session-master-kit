#!/usr/bin/env python3
"""Install, migrate, and platform-check helpers for session-master-kit (lazy-loaded by master.py)."""
import glob
import hashlib
import itertools
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import textwrap
import time
from contextlib import ExitStack, closing, nullcontext
from pathlib import Path

from smk.base.binding import for_master
from smk.ledger import access
from smk.base import state_files, timefmt
from smk.base import platform_compat as PC
from smk.base import side_files
from smk.project import folders
from smk.project.record import Project
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

open = PC.text_open  # text files are UTF-8 on every OS (plain open() off Windows)

M = globals().get("M")


def bind(master_mod):
	"""Bind the loaded master module as M (the shared namespace of the installer functions)."""
	global M
	M = master_mod


def platform_check():
	"""`master.py platform-check`: exercises the OS helpers (lock, process table, own process, parent chain, keep-awake command).
	Prints one line each; returns 0 when everything works."""
	bad = 0

	def line(ok, what):
		"""Print one platform-check result line and count failures."""
		nonlocal bad
		bad += 0 if ok else 1
		print(("OK   " if ok else "FAIL ") + what)

	print(f"platform {PC.platform_name()}, python {sys.version.split()[0]}, state dir {M.STATE}")
	d = M.P.temp_folder(M.REPO, "check")
	try:
		p = os.path.join(d, "x.lock")
		f1, f2 = open(p, "a+"), open(p, "a+")
		M.lock_ex(f1)
		line(not M.lock_try(f2), "lock: second handle cannot take a held lock")
		M.lock_un(f1)
		line(M.lock_try(f2), "lock: free after unlock")
		M.lock_un(f2)
		f1.close()
		f2.close()
	finally:
		shutil.rmtree(d, ignore_errors=True)
	rows = M.proc_rows()
	line(len(rows) > 1, f"process table: {len(rows)} processes")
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
	for level, text in python_report(M.KIT_DIR):
		print(level.ljust(5) + text)
	return 1 if bad else 0


# ==== Python interpreter (the kit needs Python 3.12+; the version gate itself is in kit_loader.py) ====
def _hook_python(argv):
	"""(version text, path) of the hook interpreter ARGV, or None when it does not start."""
	import subprocess
	try:
		out = subprocess.run(argv + ["-I", "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3], sys.executable)"],
		                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20).stdout.decode("utf-8", "replace")
		version, path = out.strip().split(" ", 1)
		return version, path
	except (OSError, ValueError, subprocess.SubprocessError):
		return None


def python_report(dest, record=False, dry=False):
	"""[(level, line)] about the interpreters of the kit folder DEST (levels OK, INFO, WARN; nothing here fails a check).

	RECORD saves this process's interpreter as DEST's record (kit_loader.PYTHON_FILE), which a kit script started on an older Python
	runs again with, and clears the note of a stopped old run; DRY only says so."""
	folder = os.path.join(_KL.kit_state(dest), "python")
	path, old_run = os.path.join(folder, os.path.basename(_KL.PYTHON_FILE)), os.path.join(folder, os.path.basename(_KL.OLD_RUN_FILE))
	rows = [("OK", "Python %d.%d.%d (%s) runs this command" % (sys.version_info[:3] + (sys.executable,)))]
	if record:
		if not dry:
			_atomic_write(path, sys.executable + "\n")
			if os.path.isfile(old_run):
				os.unlink(old_run)
		rows.append(("INFO", "%s %s as the Python of kit scripts that start on an older Python (%s)" % (
			"would record" if dry else "recorded", sys.executable, path)))
	try:
		with open(path, encoding="utf-8") as f:
			recorded = f.read().strip()
	except (OSError, ValueError):
		recorded = ""
	if recorded and not os.path.isfile(recorded) and not (record and dry):
		rows.append(("WARN", "the recorded Python %s no longer exists: run the install again with Python 3.12+" % recorded))
	name = "py -3" if PC.is_windows() else "python3"
	hook = _hook_python(name.split())
	if PC.is_windows() and (not hook or tuple(map(int, hook[0].split(".")[:2])) < _KL.MIN_PYTHON):
		name, hook = "python", _hook_python(["python"])	# same fallback as hook.cmd
	if hook is None:
		rows.append(("WARN", "`%s` does not start: hook commands call it, put Python 3.12+ on PATH under that name" % name))
	elif tuple(int(n) for n in hook[0].split(".")[:2]) >= _KL.MIN_PYTHON:
		rows.append(("OK", "`%s` of the hook commands is Python %s (%s)" % (name, hook[0], hook[1])))
	else:
		again = os.environ.get("SESSION_MASTER_PYTHON") or (recorded if os.path.isfile(recorded) else "") or (sys.executable if record else _KL.find_python())
		rows.append(("INFO" if again else "WARN", "`%s` of the hook commands is Python %s (%s), older than %d.%d: %s" % (name, hook[0], hook[1],
		             _KL.MIN_PYTHON[0], _KL.MIN_PYTHON[1], "kit scripts start again with " + again if again else
		             "no Python 3.12+ found, hooks are skipped with a warning: install it or set SESSION_MASTER_PYTHON")))
	if os.path.isfile(old_run) and not (record and not dry):
		with open(old_run, encoding="utf-8", errors="replace") as f:
			rows.append(("WARN", "a kit script stopped on an older Python: " + f.read().strip()))
	return rows


# ==== install / migrate (10.0.0) ====
# The kit installs as ONE folder, <project>/session-master-kit/ (scripts, templates/, plus the project's own plugins/, briefs/ and
# session-master-config.json (or the older session-master.json), which an install or upgrade never touches). `migrate` moves an older install (tools/session-master/ or a forked
# folder) into it and leaves a thin forwarder at every old script path, so hooks, docs and scripts that name the old path keep working.
FORWARDER_MARK = "SESSION-MASTER-KIT FORWARDER"
_PROJECT_OWNED = ("plugins", "briefs", "session-master-config.json", "session-master.json", "session-master.example.json", ".state", "INSTRUCTIONS.md")	# in the kit folder, owned by the project: never copied or replaced (the manual: install_manual())
_NOT_PAYLOAD = ("__pycache__", ".DS_Store")
# Files that hook templates, the manual and the helper scripts name. They are copied after everything they use and put back before it, so a
# program that starts in the middle of an update finds an entry file together with the modules and the package of its own version.
ENTRY_FILES = frozenset((
	"master.py", "agent-brief-hook.py", "codex-patch-hook.py", "context-cap-hook.py", "main-context-hook.py", "reread-guard-hook.py",
	"write-gate-hook.py", "statusline.py", "dashboard.py", "kit_cli.py", "installer.py", "code-search.py", "doc-search.py", "log-search.py",
	"index-watch.py", "feedback-ledger.py", "todo-open.py", "build-stale.py", "quotes-check.py", "session-procs.py",
	"session-stats.py", "provider_quota.py", "context_tuning.py", "helper_llm.py", "model_quality.py", "shared-queue.py",
	"hook.sh", "hook.cmd", "hook_client.py", "emergency.sh", "emergency.cmd"))


def copy_rank(rel):
	"""Position of the kit file REL in an update: 0 the package smk, 1 the loader of the package, 2 other modules and data, 3 entry files,
	4 VERSION (programs that watch it restart once everything else is in place). Automatic recovery goes through the ranks backwards."""
	rel = rel.replace(os.sep, "/")
	if rel == "smk/ledger/topic_files.py":
		return -2	# question_topics imports these helpers
	if rel in ("smk/agents/brief_files.py", "smk/base/binding.py", "smk/base/suspension.py", "smk/base/trigger_words.py", "smk/cli/text_guard.py", "smk/ledger/access.py", "smk/ledger/question_topics.py"):
		return -1	# publish new import targets before their callers
	if rel == "smk/providers/__init__.py":
		return 1	# publish the registry interface only after its adapters and compatibility helpers
	if rel.startswith("smk/"):
		return 0
	return 1 if rel == "kit_loader.py" else 4 if rel == "VERSION" else 3 if rel in ENTRY_FILES else 2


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
			if rel_root == "." and re.fullmatch(r"UPGRADE-(?:[0-9]+\.){2}[0-9]+-(?:[0-9]+\.){2}[0-9]+\.md", f):
				continue	# Project upgrade history survives drift checks, pruning and recovery.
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
	rd = _kit_version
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


_SEQ = itertools.count()


def _temp_name(path):
	"""A new name for a temporary file that is moved over PATH; side_files.clean_temps knows such names."""
	return state_files.temp_name(path, _SEQ)


def _stage(path, data, mode=None):
	"""Write DATA to a temporary file and return its name; the caller replaces PATH with it (see _atomic_write)."""
	return state_files.write_file(path, data, fsync=False, mode=mode, stage=True, installer_temp=_temp_name)


def _atomic_write(path, data, mode=None):
	"""Write DATA (bytes or text) to PATH through a temporary file and replace, optionally setting the file mode."""
	state_files.write_file(path, data, fsync=False, mode=mode, installer_temp=_temp_name)


# Project-level takeover instructions are generated at provider-native skill locations where
# available. Aider uses its documented read-file workflow; Ollama skills are loaded by its host agent.
def _providers_module():
	"""Return the provider registry of this folder."""
	return _KL.providers(KIT_DIR)


_PM = _providers_module()
PROVIDER_HANDOVER_SKILLS = {p.NAME: (p.SKILL_PATH, p.SKILL_LABEL) for p in _PM.providers() if p.SKILL_PATH}
PROVIDER_SKILL_MARK = "<!-- Generated by session-master-kit"	# start of the line that marks a generated file; the kit version follows since 11.1.0


def _notes_plugin_installed(target):
	"""Return True when the master_notes plugin file is present in TARGET's session-master-kit/plugins folder."""
	return os.path.isfile(os.path.join(target, "session-master-kit", "plugins", "master_notes.py"))


def _provider_handover_skill(provider, label, notes=False, tasks="docs/open-tasks.md", emergency=False, questions="docs/open-questions.md"):
	"""Return the generated takeover skill text; step 5 names q-requests/improvements only when NOTES (master_notes installed) is true."""
	step5 = ("5. " + ("With master_notes enabled, review `q-requests`, promote or dismiss each, then run `improvements next` and `improvements queue` before choosing work. " if notes else "")
	         + "Reuse a fresh `t-list` for immediate selection. Refresh after queue processing, new input, changes, completions or blockers, when capacity opens and before stopping.")
	rel = PROVIDER_HANDOVER_SKILLS[provider][0]
	name = os.path.basename(os.path.dirname(rel)) if rel.endswith("/SKILL.md") else os.path.splitext(os.path.basename(rel))[0]
	if emergency:
		return "\n".join((
			"---", "name: " + name + "-emergency",
			"description: Suspend this installation and take over without starting any work.", "---",
			"%s %s; edits may be replaced on kit upgrade. -->" % (PROVIDER_SKILL_MARK, _kit_version(KIT_DIR)), "",
			"# Emergency handover — " + label, "",
			"1. Run `sh session-master-kit/emergency.sh stop` (Windows `session-master-kit/emergency.cmd stop`). Report any unconfirmed stops.",
			"2. With .smk/noservices present, run `python3 -I session-master-kit/master.py claim <session-name>` once. On Windows, replace `python3` with `py -3`, or use `python` if `py` is unavailable. If the marker is missing, stop here.",
			"3. Read `docs/hard-rules.md`, `docs/handover.md`, `%s` and `.smk/emergency/report.json`. Use task numbers only. Never repeat the triggering words." % questions,
			"4. In chat, summarize what stopped, what is still running and what was half done. Name the affected jobs and files.",
			"5. Wait for the user. Keep the marker and queue holds. Do not resume, launch services or agents, or start tasks.", ""))
	return "\n".join((
		"---", "name: " + name,
		"description: Take over or hand off the session-master role safely in a multi-provider project.", "---",
		"%s %s; edits may be replaced on kit upgrade. -->" % (PROVIDER_SKILL_MARK, _kit_version(KIT_DIR)), "",
		"# Session-master handover — " + label, "",
		"Use this when taking over a stalled master session, switching providers, or handing the master role to another session.", "",
		"If .smk/noservices or .smk/noservices.resuming exists, stop here and wait for instructions. Use the emergency handover only when requested.", "",
		"1. Read `docs/hard-rules.md` completely, then read `docs/handover.md` and `%s`." % tasks,
		"2. Use the host session name and provider. Claim once with `python3 -I session-master-kit/master.py claim <session-name>`, then run the five reads in step 4.",
		"   Use `python3 -I session-master-kit/master.py CMD` or define `m() { python3 -I session-master-kit/master.py \"$@\"; }` in the same shell call. A command string like `$M inbox` fails in zsh.",
		"3. Verify ownership. On UNKNOWN keep the lock and retry with host process access. Contact older live sessions via `post` and check their processes even if the UI looks idle. Monitor work with `proc-wait` in the background.",
		"4. Verify `inbox`, `status-all`, `t-list`, `q-list` (author turns) and `q-list --master` (your replies). The plugin can mask errors. Retry missing or failed reads separately without reclaiming. After `t-progress`, use `t-list` if exact coverage matters. The plugin adds procs, disk and a bounded file scan. Omitting `--with-stats` can start detached stats.",
		"   Read posts before `ack N`. Check `file-locks` before shared edits. Read `q-show N` before `q-reply N RESPONSE` (add `--project NAME` for Master decides). Follow up with `q-reopen N QUESTION`. Offer two or more real one-click choices or none; a confirmation or status update takes `--no-answer-needed`. Keep required chat and picture approvals. Use `q-handled N` after acting on an answer.",
		step5 + ' Use `t-amend N "extra instructions"` for related open or paused tasks only before work starts. Use `t-add` for new work or if the related task is running or done.',
		"6. Start the highest-priority runnable work, including linked improvements, without prompting. Continue independent work while awaiting input or approval. Respect stops and safety limits. Continue until no authorized work can advance. Use `heavy run -- COMMAND` for long tests and `heavy run --quiet -- COMMAND` for benchmarks. Log findings and decisions. Rewrite `docs/handover.md` after major changes.",
		"7. When handing off, post a concise status with completed work, checks, blockers, and the next action. The receiving session must claim master and reconcile its inbox before proceeding.", "",
		"Provider notes: " + " ".join(p.SKILL_NOTE for p in _PM.providers() if p.SKILL_NOTE),
		""))


def _skill_groups(home=False):
	"""Group hosts by file. Home copies may also be in the provider's own skills directory."""
	groups = {}
	for provider, (rel, _) in PROVIDER_HANDOVER_SKILLS.items():
		groups.setdefault(rel, []).append(provider)
		if home and rel.endswith("/SKILL.md"):
			for folder in _PM.provider(provider).DIRS:
				if folder.startswith("~/"):
					path = folder[2:] + "/skills/handover-session-master/SKILL.md"
					if path != rel:
						groups.setdefault(path, []).append(provider)
	return groups


def _old_skill_paths(rel):
	"""Return the earlier paths under which a handover skill was installed."""
	if "handover-session-master" not in rel:
		return
	old = "session-master-handover"
	yield rel.replace("handover-session-master", old)
	if rel.endswith("/SKILL.md"):
		for provider in PROVIDER_HANDOVER_SKILLS:
			yield rel.replace("handover-session-master", old + "-" + provider)


def _linked_skill(target, rel):
	"""Tell whether a skill path leads through a link."""
	path = os.path.join(os.path.realpath(target), rel)
	return os.path.realpath(path) != os.path.normpath(path)


def _remove_skill(target, rel, expected, dry=False):
	"""Remove a generated skill file that no link or user has changed."""
	path = os.path.join(target, rel)
	if _linked_skill(target, rel) or _read_text(path) != expected:
		return	# another install or a user changed the file during migration
	print("would remove" if dry else "remove", path)
	if not dry:
		os.unlink(path)
		if rel.endswith("/SKILL.md"):
			try:
				os.rmdir(os.path.dirname(path))
			except OSError:
				pass	# leave any other files in place


def install_provider_handover_skills(target, dry=False):
	"""Create or refresh generated per-provider takeover skills without replacing user-authored files.

	Config "takeover_skills" lists the providers whose file is created. Without it a project that has generated files gets no others,
	so files the project deleted stay away; a project without one gets the files of all providers."""
	notes = _notes_plugin_installed(target)
	config = _PM.load_config(target, os.path.join(target, "session-master-kit"))
	tooling = config.get("tooling")
	tasks = tooling.get("tasks_file") if isinstance(tooling, dict) else None
	questions = tooling.get("questions_file") if isinstance(tooling, dict) else None
	_install_skills(target, dry, notes, config.get("takeover_skills"), tasks=tasks or "docs/open-tasks.md", questions=questions or "docs/open-questions.md")
	home = os.path.expanduser("~")
	if os.path.isabs(home) and os.path.realpath(home) != os.path.realpath(target):
		_install_skills(home, dry, False, None, home=True)


def _install_self_compaction(target, provider, with_skill, dry=False):
	"""Copy the files of PROVIDER's SELF_COMPACT_FILES into the project TARGET: next to a generated handover skill (WITH_SKILL), and
	always over an older copy at that place. A folder that holds another plugin, or a linked file, stays as it is."""
	for source, folder, files in _PM.provider(provider).SELF_COMPACT_FILES:
		name = os.path.basename(folder)
		place = os.path.join(target, folder)
		present = os.path.lexists(place)
		if not present and not with_skill:
			continue
		manifest = _read_text(os.path.join(place, ".claude-plugin", "plugin.json")) or _read_text(os.path.join(place, files[0]))
		if present and '"name": "%s"' % name not in manifest:
			print("kept    %s (not the kit's %s; not installed)" % (folder, name))
			continue
		changed = False
		for rel in files:
			path = os.path.join(target, folder, rel)
			data = _read_text(os.path.join(KIT_DIR, source, rel))
			if _linked_skill(target, os.path.join(folder, rel)):
				print("kept    %s/%s (link)" % (folder, rel))
			elif _read_text(path) != data:
				changed = True
				if not dry:
					os.makedirs(os.path.dirname(path), exist_ok=True)
					_atomic_write(path, data)
		if changed:
			print(("would " if dry else "") + ("update" if present else "create"), folder)


def _emergency_path(rel):
	"""Use the same host directory and file convention as the regular handover."""
	return rel.replace("handover-session-master", "handover-session-master-emergency")


def _install_skills(target, dry, notes, wanted, home=False, tasks="docs/open-tasks.md", questions="docs/open-questions.md"):
	"""Install, update or keep the generated handover skills of the providers in a project or home folder."""
	present = _generated_skills(target, home)
	skipped = []
	for rel, hosts in _skill_groups(home).items():
		old = [r for r in _old_skill_paths(rel) if r in present]
		if home and not old and rel not in present:
			continue	# never introduce a home skill for a project install
		path = os.path.join(target, rel)
		display = path if home else rel
		create = any(p in wanted for p in hosts) if isinstance(wanted, list) else bool(old) or not present
		generated = False
		if rel not in present and not create and not os.path.lexists(path):
			skipped.extend(hosts)
		elif _linked_skill(target, rel) or (os.path.lexists(path) and rel not in present):
			print("kept    %s (user-authored file or link; generated skill not installed)" % display)
		else:
			label = ", ".join(PROVIDER_HANDOVER_SKILLS[p][1] for p in hosts)
			generated = True
			for skill in (rel, _emergency_path(rel)):
				path = os.path.join(target, skill)
				display = path if home else skill
				if _linked_skill(target, skill) or (os.path.lexists(path) and skill not in present):
					print("kept    %s (user-authored file or link; generated skill not installed)" % display)
					continue
				data = _provider_handover_skill(hosts[0], label, notes, tasks, skill != rel, questions)
				if skill not in present or present[skill][0] != data:
					print(("would " if dry else "") + ("update" if skill in present else "create"), display)
					if not dry:
						_atomic_write(path, data)
		for p in hosts:
			if not home:
				_install_self_compaction(target, p, generated, dry)
		for r in old:
			_remove_skill(target, r, present[r][0], dry)
	if skipped:
		print("takeover skills not created for: %s (to add one, list the wanted providers in the config key \"takeover_skills\")" % ", ".join(skipped))


def install_manual(target, dry=False):
	"""Copy INSTRUCTIONS.md of the kit checkout into the kit folder of the project TARGET; nothing to do when this kit is no checkout."""
	root = os.path.dirname(M.KIT_DIR)
	src, dst = os.path.join(root, "INSTRUCTIONS.md"), os.path.join(target, M.KIT_FOLDER, "INSTRUCTIONS.md")
	if not os.path.isfile(src) or _read_text(os.path.join(root, "VERSION")).strip() != _kit_version(M.KIT_DIR) or _same_file(src, dst):
		return
	print("%s %s/INSTRUCTIONS.md" % ("would copy" if dry else "updated" if os.path.exists(dst) else "new", M.KIT_FOLDER))
	if not dry:
		with open(src, "rb") as f:
			_atomic_write(dst, f.read())


def missing_hooks(target):
	"""Print the hook entries of the kit's templates that the hook settings of the project TARGET do not have; hosts without a settings file are left out.
	Return True for complete settings, False for missing entries, or None if no settings could be checked."""
	checked = missing = False
	for host, provider in _HOOK_HOSTS.items():
		prov = _PM.provider(provider)
		path = os.path.join(target, prov.hook_file(host))
		if not os.path.isfile(path):
			continue
		try:
			settings = json.loads(_read_text(path))
			template = json.loads(_read_text(os.path.join(M.KIT_DIR, "templates", "hooks." + prov.hook_template(host) + ".example.json")))
			standalone = "hooks" not in template and "session-master" not in template
			before = {line[:2] for line in _hook_lines(settings, standalone)}
			lines = [line for line in _hook_lines(_merge_hooks(settings, template), standalone) if line[:2] not in before]
		except (ValueError, AttributeError, TypeError):
			continue	# settings that are no plain JSON, or of another form
		checked = True
		if lines:
			missing = True
			print("hooks of the kit that %s does not have (optional):" % prov.hook_file(host))
			for event, _key, command in lines:
				print("  %s: %s" % (event, command))
			print("  add them all (shows the changes and asks first): python3 -I %s setup %s --provider %s" % (
				PC.quote_arg(os.path.join(M.KIT_DIR, "installer.py")), PC.quote_arg(target), host))
	return not missing if checked else None


def plugin_differences(target, dry=False):
	"""Report project plugin drift and refresh example hashes only after a successful install."""
	from smk.pluginhost import drift
	from smk.project import folders
	src = os.path.join(os.path.dirname(M.KIT_DIR), "examples", "plugins")
	dest = os.path.join(target, M.KIT_FOLDER)
	config = M.P.load_config(target, dest)
	record = os.path.join(folders.state_dir(target, config, use_environment=False), "plugin-examples.json")
	try:
		rows, updated = drift.compare(target, dest, config, record, src)
	except (OSError, ValueError, TypeError, AttributeError) as ex:
		print("Project plugin drift: unavailable (%s)" % ex)
		return
	if not dry and updated is not None:
		try:
			_atomic_write(record, json.dumps(updated, indent=1))
		except OSError:
			print("Project plugin drift: could not save example hashes")
	if not rows:
		return
	print("Project plugin drift:")
	for name, reason, path in rows:
		label = "has local edits" if reason == "local edits" else reason
		refresh = False
		if dry and name == "task_progress.py" and path:
			from smk.base.errors import KitError
			from smk.install.ledger_upgrade import Upgrade
			try:
				refresh = bool(Upgrade(target, dest, config, os.path.dirname(record))._progress_update())
			except (KitError, OSError, ValueError):
				pass  # Keep the original drift report for a custom writer or an incomplete checkout.
		line = "  %s [%s]" % (name, label)
		if path:
			line += ": python3 -I %s --diff %s %s" % (PC.quote_arg(os.path.join(M.KIT_DIR, "installer.py")),
			        PC.quote_arg(path), PC.quote_arg(os.path.join(src, name)))
		print(line)
		if refresh:
			print("    WARNING: The installer would replace task_progress.py and overwrite local edits. "
			      "No backup would remain after success. Check whether you need to reapply customizations.")


_SELF_RESTART_FROM = (11, 1, 0)	# first kit version whose dashboard and task loop restart themselves after the kit files changed


def _version_tuple(text):
	"""(major, minor, patch) of a version text like 11.1.0, or None."""
	m = re.match(r"(\d+)\.(\d+)\.(\d+)", text or "")
	return tuple(int(x) for x in m.groups()) if m else None


def _target_states(target, dest):
	"""State folders of the project TARGET to look in: its configured or default folder (never the calling session's SESSION_MASTER_DIR) and the running files of DEST (also where kits before 15.1.0 kept them). Writes nothing."""
	from smk.project import folders
	main = folders.state_dir(target, M.P.load_config(target, dest), use_environment=False)
	return [d for d in dict.fromkeys([main, _KL.kit_state(dest), os.path.join(dest, ".state")]) if d]


def _restart_watcher(target, dest, states, dry):
	"""Replace a running index watcher of TARGET, which keeps the old code by itself; say so, with the way by hand, when that fails."""
	from smk.base import suspension
	if suspension.active(target):
		return
	def record(st):
		"""The saved record of the watcher of the state folder ST."""
		return state_files.read_json(os.path.join(st, "rag-index-watch.json"), {}, dict)

	def live(rec):
		"""True while the process of the record REC runs."""
		return type(rec.get("pid")) is int and PC.pid_alive(rec["pid"])

	state, rec = next(((st, rec) for st in states for rec in [record(st)] if live(rec)), ("", {}))
	if not rec:
		return
	pid = rec["pid"]
	if dry:
		print("index watcher (pid %d): is restarted by the install" % pid)
		return
	script = os.path.join(dest, "index-watch.py")
	env = dict(os.environ, SESSION_MASTER_DIR=state, SESSION_MASTER_PROJECT_DIR=target)
	every = rec.get("every") if isinstance(rec.get("every"), int) else 10
	try:
		r = subprocess.run([sys.executable, "-I", script, "start", "--every", str(every), "--replace-generation", str(rec.get("generation"))],
		                   cwd=target, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
		                   **PC.text_kwargs())
		out = " ".join(r.stdout.split())
	except (OSError, subprocess.SubprocessError) as ex:
		out = PC.subprocess_error(ex)
	if re.search(r"started pid \d+", out):
		print("index watcher: restarted with the new code")
		return
	now = record(state)
	if now.get("stopped") and not live(now):
		print("index watcher: was stopped by hand meanwhile and stays stopped")
		return
	def way(what):
		return "By hand, with SESSION_MASTER_DIR=%s and SESSION_MASTER_PROJECT_DIR=THE_PROJECT_WHICH_STARTED_IT: python3 -I %s %s at the home project" \
		       % (PC.quote_arg(state), PC.quote_arg(script), what)
	if live(now):
		print("index watcher (pid %d): keeps the old code, it could not be restarted (%s). %s" % (now["pid"], out[-200:], way("stop, then start")))
	else:
		print("index watcher (pid %d): was stopped, but the new one did not start (%s). %s" % (pid, out[-200:], way("start")))


def running_processes(target, dry=True):
	"""Restart the index watcher of TARGET (not with DRY) and print what the running dashboard and task loop do with the new code
	(those two are never stopped or started)."""
	dest = os.path.join(target, M.KIT_FOLDER)
	states = _target_states(target, dest)
	_restart_watcher(target, dest, states, dry)
	master = PC.quote_arg(os.path.join(dest, "master.py"))
	cli = PC.quote_arg(os.path.join(dest, "kit_cli.py"))
	try:
		kc = _KL.load("smk_kit_cli", os.path.join(M.KIT_DIR, "kit_cli.py"))
		found = kc._running_dashboard(dest, target, states)
		if found:
			port, pid = found
			print("WARNING: Stop the dashboard and all older writers before saving any version 3 data. Restart them with the updated kit.", file=sys.stderr)
			try:
				import urllib.request
				opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
				with opener.open("http://127.0.0.1:%d/api/v2/meta" % port, timeout=3) as r:
					ver = _version_tuple(json.loads(r.read().decode("utf-8"))["data"].get("kit_version"))
			except Exception:
				ver = None
			if ver and ver >= _SELF_RESTART_FROM:
				print("dashboard (pid %d, port %d): restarts itself with the new code after the install if automatic restart is enabled. Manual restart: python3 -I %s dashboard --dir %s --stop, then the same without --stop"
				      % (pid, port, cli, PC.quote_arg(target)))
			else:
				print("dashboard (pid %d, port %d): keeps the old code until it is restarted: python3 -I %s dashboard --dir %s --stop, then python3 -I %s dashboard --dir %s"
				      % (pid, port, cli, PC.quote_arg(target), cli, PC.quote_arg(target)))
	except Exception:
		pass	# no dashboard record readable: nothing to say
	rec = next((r for r in (M._read_state_json(os.path.join(st, "plugins", "task_progress", "task-loop.pid.json"), dict) for st in states) if r), {})
	pid = rec.get("pid")
	if isinstance(pid, int) and not isinstance(pid, bool) and PC.pid_alive(pid) and "task-loop" in (PC.command_line_of(pid) or ""):
		print("WARNING: Stop the old task loop before writing version 3 data.", file=sys.stderr)
		print("task loop (pid %d): a loop of kit version %d.%d.%d or newer restarts itself with the new code, an older one keeps the old code until it is restarted by the master session: python3 -I %s task-loop stop, then python3 -I %s task-loop start"
		      % ((pid,) + _SELF_RESTART_FROM + (master, master)))


def _hook_lines(settings, standalone=False):
	"""[(event, kit script and arguments or the whole command, command)] of the hook settings SETTINGS."""
	out = []
	events = settings if standalone else settings.get("hooks") or settings.get("session-master") or {}
	for event, entries in events.items():
		for entry in entries:
			for hook in entry.get("hooks", [entry]):
				command = _hook_command(hook)
				out.append((event, _kit_hook_id(command) or command, command))
	return out


def _remove_stale_temp_files(dest, dry=False):
	"""Delete (or with DRY list) the `NAME.tmp*` files that an interrupted install left in the kit folder DEST."""
	if not os.path.isdir(dest):
		return
	for root, dirs, files in os.walk(dest):
		dirs[:] = [d for d in dirs if d not in _NOT_PAYLOAD and d not in ("plugins", "briefs")]
		for f in files:
			if re.search(r"\.tmp(-\d+|(\.\d+){3})$", f):
				path = os.path.join(root, f)
				print("%s leftover temporary file %s" % ("would remove" if dry else "remove", os.path.relpath(path, dest).replace(os.sep, "/")))
				if not dry:
					try:
						os.remove(path)
					except OSError:
						pass


def _sha256(path):
	"""SHA-256 of the file PATH as hex text."""
	with open(path, "rb") as f:
		return hashlib.sha256(f.read()).hexdigest()


def _kit_version(kit_dir):
	"""Version text of the kit in KIT_DIR, or "?" without one."""
	return _read_text(os.path.join(kit_dir, "VERSION")).strip() or "?"


def _previous_dir(target, dest, legacy=False):
	"""Temporary recovery files for DEST in the state folder of TARGET. LEGACY locates interrupted pre-upgrade installs.
	The name carries a hash of DEST, because projects can share one state folder."""
	key = hashlib.sha256(os.path.normcase(os.path.realpath(dest)).encode("utf-8")).hexdigest()[:8]
	return os.path.join(M.P.state_dir(target, M.P.load_config(target, dest)), ("kit-previous-" if legacy else "kit-recovery-") + key)


def _generated_skills(target, home=False):
	"""{path: [text, modification time in ns]} of the generated takeover skill files in the project TARGET."""
	found = {}
	for name in _skill_groups(home):
		for rel in (name, _emergency_path(name), *_old_skill_paths(name)):
			path = os.path.join(target, rel)
			if not os.path.isfile(path) or _linked_skill(target, rel):
				continue
			text = _read_text(path)
			if re.search("^" + re.escape(PROVIDER_SKILL_MARK) + r"[ ;]", text, re.M):
				found[rel] = [text, os.stat(path).st_mtime_ns]
	return found


def _read_previous(store):
	"""Manifest of the kept version in STORE ({"version", "time", "files": {path: sha256}, "added": [path]}), or None without one."""
	try:
		with open(os.path.join(store, "manifest.json"), encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d["files"], dict) and isinstance(d["added"], list) else None
	except (OSError, ValueError, KeyError, TypeError):
		return None


def _keep_previous(store, dest, files, added):
	"""Copy FILES (the kit files the install may replace or move) of DEST to STORE, in place of an older kept version -> manifest.
	ADDED: files the install is about to create."""
	for old in glob.glob(glob.escape(store) + ".tmp-*"):	# left by an interrupted install
		shutil.rmtree(old, ignore_errors=True)
	tmp = store + ".tmp-%d" % os.getpid()
	os.makedirs(tmp, exist_ok=True)	# a case-sensitive target may have only additions and no replacements
	manifest = {"version": _kit_version(dest), "kit": dest, "time": timefmt.format_local(), "files": {}, "added": sorted(added)}
	for rel in files:
		copy = os.path.join(tmp, "files", rel)
		os.makedirs(os.path.dirname(copy), exist_ok=True)
		shutil.copy2(os.path.join(dest, rel), copy)
		manifest["files"][rel] = _sha256(copy)
	with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
		json.dump(manifest, f, indent=1)
	if os.path.isdir(store):
		shutil.rmtree(store)
	os.rename(tmp, store)
	return manifest


def _restore_previous(store, dest, manifest):
	"""Put the files of MANIFEST back from STORE into DEST (only differing ones, with their old times), remove the files the install added
	and compare the result -> [problem text], empty when DEST is the previous version again."""
	problems = []
	installed = set(kit_payload(dest))
	for rel, sha in sorted(manifest["files"].items(), key=lambda kv: (os.path.lexists(os.path.join(dest, kv[0])), -copy_rank(kv[0]), kv[0])):	# files that were moved away first (the old entry files need them), then entry files ... package last
		src, dst = os.path.join(store, "files", rel), os.path.join(dest, rel)
		try:
			alias = PC.case_alias(dest, rel) if rel not in installed else None
			if alias:
				PC.rename_case(dest, alias, rel)
			if os.path.isfile(dst) and _sha256(dst) == sha:
				continue
			if _sha256(src) != sha:
				raise OSError("the kept copy is damaged")
			os.makedirs(os.path.dirname(dst), exist_ok=True)
			tmp = _temp_name(dst)
			shutil.copy2(src, tmp)
			PC.replace_atomic(tmp, dst)
			if _sha256(dst) != sha:
				raise OSError("wrong content after the copy")
		except OSError as ex:
			problems.append("copy %s to %s (%s)" % (src, dst, ex))
	for rel in sorted(manifest["added"], key=lambda r: (-copy_rank(r), r)):
		path = os.path.join(dest, rel)
		if rel in manifest["files"] or not os.path.lexists(path) or PC.case_alias(dest, rel):
			continue
		try:
			os.remove(path)
		except OSError as ex:
			problems.append("delete %s (%s)" % (path, ex))
			continue
		folder = os.path.dirname(path)
		while len(folder) > len(dest) and not os.listdir(folder):
			os.rmdir(folder)
			folder = os.path.dirname(folder)
	_remove_stale_temp_files(dest)
	shutil.rmtree(os.path.join(_KL.kit_state(dest), "pycache"), ignore_errors=True)	# compiled code of the version that did not stay
	return problems


def retired_files(dest):
	"""([unchanged], [changed]) kit paths of the files in DEST that earlier versions installed and this one no longer has (smk/install/retired.py);
	a file counts as unchanged when its SHA-256 is one that a release shipped."""
	from smk.install import retired
	unchanged, changed = [], []
	for rel, hashes in sorted(retired.RETIRED.items()):
		path = os.path.join(dest, *rel.split("/"))
		if os.path.isfile(path) and rel.replace("/", os.sep) not in set(kit_payload()):
			try:
				(unchanged if _sha256(path) in hashes else changed).append(rel.replace("/", os.sep))
			except OSError:
				changed.append(rel.replace("/", os.sep))
	return unchanged, changed


def _remove_retired(dest, files, dry=False):
	"""Report each retired file in the preview or after removing its installed copy."""
	for rel in files:
		name = M.KIT_FOLDER + "/" + rel.replace(os.sep, "/")
		if dry:
			print("would move away %s (retired; file unchanged)" % name)
			continue
		path = os.path.join(dest, rel)
		try:
			os.remove(path)
		except OSError as ex:
			print("install: retired file %s stays (%s)" % (rel, ex), file=sys.stderr)
			continue
		print("moved away %s (retired; file unchanged)" % name)
		folder = os.path.dirname(path)
		while len(folder) > len(dest) and os.path.isdir(folder) and not os.listdir(folder):
			os.rmdir(folder)
			folder = os.path.dirname(folder)


def _copy_kit(dest, dry=False, prune=False, retire=None):
	"""Copy the changed files of this kit to DEST (DRY: only list them); list or with PRUNE move away the files that left the kit.
	The files go in the order of copy_rank(). RETIRE: retired files (retired_files()) that the previous version holds; they are removed after the copy
	(None: DRY lists the unchanged ones, a real copy leaves them)."""
	counts = {"new": 0, "updated": 0, "same": 0}
	staged = []
	payload, installed = set(kit_payload()), set(kit_payload(dest))
	try:
		for rel in sorted(payload, key=lambda r: (copy_rank(r), r)):
			src, dst = os.path.join(M.KIT_DIR, rel), os.path.join(dest, rel)
			alias = PC.case_alias(dest, rel) if rel not in installed else None
			if alias:
				if alias not in installed or alias in payload:
					raise OSError("cannot install %s over %s" % (rel, alias))
				print("%scase-only rename: %s -> %s" % ("would apply " if dry else "", alias, rel))
				if not dry:
					PC.rename_case(dest, alias, rel)
			if os.path.exists(dst) and _same_file(src, dst):
				counts["same"] += 1
				continue
			kind = "updated" if os.path.exists(dst) else "new"
			counts[kind] += 1
			print("%s %s/%s" % ("would copy" if dry else kind, M.KIT_FOLDER, rel.replace(os.sep, "/")))
			if not dry:
				with open(src, "rb") as f:
					data = f.read()
				if copy_rank(rel) < 2:	# the package and its loader only add files: copied at once
					_atomic_write(dst, data, PC.mode_bits(os.stat(src)))
				else:	# modules, entry files and VERSION that replace files are all written first and swapped back to back
					staged.append((rel, dst, _stage(dst, data, PC.mode_bits(os.stat(src)))))
		for rel, dst, tmp in staged:
			PC.replace_atomic(tmp, dst)
	finally:
		for _rel, _dst, tmp in staged:
			if os.path.exists(tmp):
				os.unlink(tmp)
	if dry and retire is None and os.path.isdir(dest):
		retire = retired_files(dest)[0]
	if retire:
		retire = [r for r in retire if r not in payload and PC.case_alias(dest, r) not in payload]
		_remove_retired(dest, retire, dry)
	if not dry:
		shutil.rmtree(os.path.join(_KL.kit_state(dest), "pycache"), ignore_errors=True)	# compiled code of the previous version (kit_loader.py)
	print("install%s: %s -> %s (%d new, %d updated, %d unchanged; plugins/, briefs/, configuration file kept)" % (
		" --dry-run" if dry else "", M.KIT_DIR, dest, counts["new"], counts["updated"], counts["same"]))
	stale = sorted(set(kit_payload(dest)) - payload) if os.path.isdir(dest) else []
	if dry and retire:
		stale = [r for r in stale if r not in retire]
	if stale:
		keep = os.path.join(_KL.kit_state(dest), "pruned-" + time.strftime("%Y%m%d-%H%M%S"))
		for rel in stale:
			verb = ("would move" if dry else "moved") if prune else "installed only (no longer in the kit; --prune moves it away):"
			print("%s %s/%s" % (verb, M.KIT_FOLDER, rel.replace(os.sep, "/")))
			if prune and not dry:
				os.makedirs(os.path.dirname(os.path.join(keep, rel)), exist_ok=True)
				PC.replace_atomic(os.path.join(dest, rel), os.path.join(keep, rel))
		if "providers.py" in stale and not (prune and not dry):
			users = _providers_py_users(os.path.dirname(dest))
			print("WARNING: %s/providers.py is the registry of an older kit; the registry is now the providers/ package. A script that "
			      "loads providers.py by path keeps the old registry: move it away (master.py install PROJECT --prune) once nothing uses it.%s"
			      % (M.KIT_FOLDER, " Files that name providers.py: " + ", ".join(users) if users else ""))


def _providers_py_users(target):
	"""Relative paths (at most 10) of the *.py and *.sh files in the kit's plugins/ folder and in tools/ and scripts/ of TARGET that name providers.py.
	Hidden folders, `node_modules` and files above 200000 bytes are skipped; at most 2000 files are read."""
	limit, max_size, max_files = 10, 200000, 2000
	found, seen = [], 0
	for top in (os.path.join(M.KIT_FOLDER, "plugins"), "tools", "scripts"):
		for root, dirs, files in os.walk(os.path.join(target, top)):
			dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__"))
			for f in sorted(files):
				path = os.path.join(root, f)
				if not f.endswith((".py", ".sh")):
					continue
				seen += 1
				try:
					if seen > max_files or os.path.getsize(path) > max_size:
						continue
					if "providers.py" in _read_text(path):
						found.append(os.path.relpath(path, target).replace(os.sep, "/"))
				except OSError:
					continue
				if len(found) >= limit:
					return found
	return found


def _project_upgrade(target, dest):
	"""Use the target's configured ledger paths and state for preview and installation."""
	from smk.install.ledger_upgrade import Upgrade
	from smk.project import folders
	config = M.P.load_config(target, dest)
	return Upgrade(target, dest, config, folders.state_dir(target, config, use_environment=False))


def _seed_provider_settings(project, dry=False, hosts=()):
	"""Initialize an unconfigured project's Providers settings once, in the target's own state folder."""
	from smk.project import folders
	from smk.search import embedding_model
	from smk.usage import provider_quota
	path = project.state / "general-settings.json"
	if os.path.lexists(path) or (project.root / "tools/session-master/master.py").is_file():
		return
	if any(key in project.config for key in ("general_settings", "model_tiers", "provider_quotas", "context_cap", "main_context")):
		return
	owner = folders.state_owner(project.state)
	if owner and not folders._same_project(owner, project.root):
		return
	enabled = ["claude", "gpt", "ollama"]
	if any(_HOOK_HOSTS.get(host) == "gemini" for host in hosts):
		enabled.insert(2, "gemini")
	if dry:
		print(f"Providers: would enable {', '.join(enabled)} in {path}")
		return
	rules = {pid: dict(_PM.provider(pid).DEFAULT_RULE) for pid in ("claude", "gpt", "gemini", "opencode", "copilot")}
	# Use the shipped tier tables before any machine-local model selection.
	tiers = {pid: type(_PM.provider(pid)).TIERS for pid in ("gpt", "gemini", "opencode", "copilot")}
	settings = dict(schema=1, follow_master_only=False, enabled_providers=enabled, provider_rules=rules, model_tiers=tiers,
	                quota_thresholds=dict(provider_quota.DEFAULT_THRESHOLDS),
	                ollama_embed_model=embedding_model({}))
	with state_files.locked(str(path)):
		if not os.path.lexists(path):
			_atomic_write(str(path), json.dumps(settings, indent=2) + "\n")
			print(f"Providers: enabled {', '.join(enabled)} in {path}")


def _choose_favicon(target, dest, dry=False):
	"""On a first install without a dashboard.favicon setting, look for the project's own icon, save it as dashboard.favicon in the kit
	folder's configuration file (a clear winner only) and say what was chosen. Never replaces a value; a failure here never fails the install."""
	from smk.install import favicon
	from smk.project import config as project_config
	try:
		settings = M.P.load_config(target, dest)
		dashboard = settings.get("dashboard")
		if isinstance(dashboard, dict) and dashboard.get("favicon"):
			return
		choice, found = favicon.find(target, M.KIT_FOLDER)
		path = project_config.config_file(dest) or os.path.join(dest, "session-master-config.json")
		hint = 'set "dashboard": { "favicon": "<path in the project>" } in %s and restart the dashboard' % path
		if choice and "dashboard" in settings:
			print("Dashboard icon: found %s but \"dashboard\" is already set; %s" % (choice, hint))
		elif choice:
			if dry:
				print("Dashboard icon: would save %s as dashboard.favicon in %s" % (choice, path))
				return
			if os.path.lexists(path):
				if os.path.islink(path):
					raise OSError("the configuration file is a link")
				with open(path, encoding="utf-8", newline="") as stream:
					text = stream.read()
				values = project_config.json5_loads(text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n"))
				if not isinstance(values, dict):
					raise ValueError("the configuration file is not an object")
				new = project_config.insert_first_field(text, values, "dashboard", {"favicon": choice})
				new = project_config.versioned(new, dict(values, dashboard={"favicon": choice}))
			else:
				new = '{\n\t"schema": 1,\n\t"dashboard": { "favicon": %s }\n}\n' % json.dumps(choice)
			_atomic_write(path, new)
			print("Dashboard icon: %s saved as dashboard.favicon in %s (restart the dashboard; browsers may keep the old icon for a day)" % (choice, path))
		else:
			print("Dashboard icon: %s" % ("several candidates fit equally: " + ", ".join(found[:5]) if found else "no project icon found"))
			print("  To choose one: " + hint)
	except Exception as ex:	# an unreadable folder or configuration only leaves the default icon
		print("Dashboard icon: skipped (%s: %s)" % (type(ex).__name__, ex))


def _used_before(project):
	"""True when anything of an earlier use of PROJECT (smk/install/ledger_upgrade.py Upgrade) is there: a configuration file, readable or not,
	a list, the ledger, its history or an archive, an older install, records that an install converts, or a ledger database."""
	from smk.project import config as project_config
	root, docs = project.root, project.root / "docs"
	found = [folder / name for folder in (project.dest, root / project_config.default_project_dir()) for name in project_config.CONFIG_NAMES]
	found += [docs / name for name in ("open-questions.md", "open-tasks.md", "ledger.jsonl", "ledger.jsonl.history", "model-quality.jsonl")]
	found += [root / "tools/session-master", project.state / "token-ledger.jsonl", project.db_path]
	# this project's own ledger database (smk/ledger/store.py), in its .smk/db, else the state folder or where the environment puts it
	own = root / folders.TEMP / folders.DATABASES
	database = hashlib.sha256(os.fsencode(str(docs / "ledger.jsonl"))).hexdigest()[:16] + ".sqlite"
	found += [own / database]
	found += [Path(state, "ledger-store", database) for state in (project.state, folders.state_dir(str(root), project.config))]
	if any(os.path.lexists(path) for path in found + project.archives()):
		return True
	# the same project reached by another spelling (a link, other letter case): each database names the ledger it was made for
	states = [folders.state_dir(str(root), project.config)]
	try:
		with os.scandir(folders.state_root()) as entries:	# every state folder, dot names too
			states += [entry.path for entry in entries]
	except FileNotFoundError:
		pass	# no state folder was made yet
	return any(folders._same_project(_ledger_of(db), str(docs / "ledger.jsonl"))
	           for store in [own] + [Path(state, "ledger-store") for state in states] for db in store.glob("*.sqlite"))


def _ledger_of(db):
	"""The ledger file that the database DB names (smk/ledger/database.py), "" when it cannot be read."""
	from smk.ledger import database
	uri = Path(db).absolute().as_uri() + "?mode=ro&immutable=1"	# nothing is written, no -wal or -shm file either
	try:
		with closing(sqlite3.connect(uri, uri=True)) as con:
			return database._meta(con).get("ledger", "")
	except (sqlite3.Error, ValueError):	# ValueError: a value that is no JSON
		return ""


def _seed_plugins(project, dry=False):
	"""On a first install into a project that was not used before: switch on the plugins master_orchestrate and project_checks by copying
	them into plugins/ (the settings of project_checks come from _seed_list_places). A file that is there stays. A failure here never
	fails the install."""
	for name, what, section in (("master_orchestrate", "the master delegates", "4.4.1"), ("project_checks", "checks of common rules", "4.4.2")):
		try:
			if _used_before(project):
				return
			path = os.path.join(project.dest, "plugins", name + ".py")
			if os.path.lexists(path):
				continue
			if dry:
				print("Plugins: would switch on %s (%s): %s" % (name, what, path))
				continue
			with open(os.path.join(M.KIT_DIR, "tools", "plugins", name + ".py"), "rb") as source:
				code = source.read()
			os.makedirs(os.path.dirname(path), exist_ok=True)
			with open(path, "xb") as out:
				out.write(code)
			print("Plugins: %s is on (%s); PLUGINS.md %s says how to switch it off" % (name, what, section))
		except Exception as ex:
			print("WARNING: the plugin %s was not switched on (%s: %s)" % (name, type(ex).__name__, ex))


def _seed_list_places(project, dry=False):
	"""On a first install into a project that was not used before: write a configuration file into the kit folder that puts the question and
	task lists below docs/tasks/ (the ledger beside them). A failure here never fails the install."""
	try:
		if _used_before(project):
			return
		path = os.path.join(project.dest, "session-master-config.json")
		if dry:
			print("Lists: would put the question and task lists below docs/tasks/, saved in " + path)
			return
		questions, tasks = "docs/tasks/open-questions.md", "docs/tasks/open-tasks.md"
		settings = {"schema": 1, "docs_first": True,	# the check of the rule "agents read the docs first" is on for a new project
		            "git_guard": True,	# agents only read
		            "plugins": {"project_checks": {name: True for name in ("links", "loose_files", "large_files", "line_ends",
		                                                                  "rule_checks", "demo_install")}},
		            "tooling": {"questions_file": questions, "tasks_file": tasks},
		            "protected_files": ["docs/handover.md", questions, tasks, "docs/tasks/ledger.jsonl"],
		            "doc_search": {"exclude": ["docs/agent-status/", questions, tasks]}}
		_atomic_write(path, json.dumps(settings, indent="\t") + "\n")
		print("Lists: the question and task lists are below docs/tasks/ (saved in %s)" % path)
	except Exception as ex:	# the lists then stay where the built-in settings name them
		print("Lists: kept in docs/ (%s: %s)" % (type(ex).__name__, ex))


def _starter_files(target, dest, project, dry=False):
	"""Add the missing starter files of docs/ and tools/ to TARGET and name what registered projects miss. Never fails the install."""
	try:
		from smk.install import install_check, scaffold
		config = M.P.load_config(target, dest)
		if dry and not kit_payload(dest) and not _used_before(project):	# as _seed_list_places will set it
			config = dict(config, tooling=dict(config.get("tooling") or {}, tasks_file="docs/tasks/open-tasks.md"))
		record = Project(target, dest, config, folders.state_dir(target, config, use_environment=False))
		scaffold.run(record, dry=dry, show_kept=False)
		for text in install_check.report_lines(record, kit=False):
			if not (dry and "project home:" in text):
				print(text)
	except Exception as ex:
		print("WARNING: starter files of docs/ and tools/ were not made (%s: %s): python3 -I %s/master.py scaffold" % (
			type(ex).__name__, ex, M.KIT_FOLDER))


def _install_checked(target, dest, prune, self_test, marker, hosts=()):
	"""Keep legacy writers out of the snapshot until code and data have switched together."""
	from smk.project import folders
	with ExitStack() as stack:
		try:
			project = upgrade = _project_upgrade(target, dest)
			state = str(upgrade.state)
			marker.seek(0)
			recover = marker.read().strip() and (upgrade.recovery / "ready").exists()
			if recover or upgrade.needed():
				owner = folders.state_owner(state)
				if owner and not folders._same_project(owner, target) and os.path.isdir(owner):
					raise ValueError(f"State folder {state} belongs to {owner}")
				upgrade.lock(stack)
				if recover:
					upgrade.restore()
				if upgrade.needed():
					access.current(M._submod)
				else:
					upgrade = None
			else:
				upgrade = None
		except (Exception, KeyboardInterrupt) as ex:
			print(f"install: cannot prepare ledger upgrade: {ex}", file=sys.stderr)
			return 1
		code = _install_files(target, dest, prune, self_test, marker, upgrade, project, hosts)
		if code == 0:
			project.cleanup_progress()
		return code


def _install_files(target, dest, prune, self_test, marker, upgrade, project, hosts=()):
	"""Copy the kit to DEST, test it and put the previous version back when that fails -> exit code (see install_kit).

	MARKER: open file install.pending in kit_loader.kit_state(DEST). It holds "first" or "upgrade" from the first copied file until DEST is complete
	again, so a killed install is recognized by the next one and by install_pending()."""
	_remove_stale_temp_files(dest)
	store, new, installed = _previous_dir(target, dest), kit_payload(), kit_payload(dest)
	added = set(new) - set(installed)
	renamed = {r: PC.case_alias(dest, r) for r in added}
	renamed = {r: old for r, old in renamed.items() if old}
	marker.seek(0)
	unfinished = marker.read().strip()
	kept = _read_previous(store) if unfinished == "upgrade" else None
	first = unfinished == "first" or not installed
	retire = retired_files(dest)[0] if installed else []	# retired files of an older version: moved out after the copy, held by the previous version
	if not installed:
		before = {"version": "none", "files": {}, "added": new}
		shutil.rmtree(store, ignore_errors=True)	# kept for an earlier installation in the same folder
	elif not upgrade and not unfinished and not added and not retire and not (prune and set(installed) - set(new)) and all(_same_file(os.path.join(M.KIT_DIR, r), os.path.join(dest, r)) for r in new):
		_copy_kit(dest)	# nothing differs: only the report
		return 0
	else:
		added.difference_update(renamed)
		try:
			if unfinished == "upgrade" and not kept:
				# Resume a pre-upgrade install without modifying its saved backup.
				legacy = _previous_dir(target, dest, legacy=True)
				kept = _read_previous(legacy)
				if kept:
					tmp = store + ".tmp-%d" % os.getpid()
					shutil.copytree(legacy, tmp)
					os.rename(tmp, store)
			if kept:	# an interrupted upgrade: DEST is a mix of versions, the version kept by that upgrade stays the previous one
				before = dict(kept, added=sorted(set(kept["added"]) | set(added)))
				_atomic_write(os.path.join(store, "manifest.json"), json.dumps(before, indent=1))
				retire = [r for r in retire if r.replace(os.sep, "/") in before["files"] or r in before["files"]]	# only files the kept version holds
			else:
				before = _keep_previous(store, dest, [r for r in installed if prune or r in new or r in retire or r in renamed.values()], added)
		except OSError as ex:
			shutil.rmtree(store + ".tmp-%d" % os.getpid(), ignore_errors=True)
			print("install: the previous version cannot be kept in %s (%s); no kit file was changed" % (store, ex), file=sys.stderr)
			return 1
	marker.seek(0)
	marker.truncate()
	marker.write("first" if first else "upgrade")
	marker.flush()
	try:
		from smk.install import kit_files
		kit_files.save_changed(dest, M.KIT_DIR, new)
		_copy_kit(dest, prune=prune, retire=retire)
		from smk.install import install_check
		failed = for_master(install_check, M._submod).run(dest, kit_payload(dest)) if self_test else []
		if self_test and not failed:
			print("self-test: the installed kit works")
		elif failed and all(reason == install_check.TIMED_OUT for _, reason in failed):
			pending = "modules, commands and hooks" if failed[0][0] == "modules" else ", ".join(name for name, _ in failed)
			print("Self-test timed out. Keeping the installed files. Checks unfinished: %s.\n"
			      "From the project folder, run: %s -I session-master-kit/master.py kit-check --self-test"
			      % (pending, PC.quote_arg(sys.executable)), file=sys.stderr)
			failed = []
		if not failed and upgrade:
			upgrade.apply()
		if not failed and first:
			_seed_provider_settings(project, hosts=hosts)
			_seed_plugins(project)	# before the lists: their file counts as an earlier use
			_seed_list_places(project)	# before the icon: that one adds to the file
			_choose_favicon(target, dest)
	except (Exception, KeyboardInterrupt) as ex:
		failed = [("install", "%s: %s" % (type(ex).__name__, ex))]
	if not failed:
		marker.seek(0)
		marker.truncate()
		if upgrade:
			upgrade.discard()
		shutil.rmtree(store, ignore_errors=True)
		return 0
	for check, reason in failed:
		print("install: FAILED %s: %s" % (check, reason), file=sys.stderr)
	if upgrade:
		try:
			upgrade.restore()
		except Exception as ex:
			print(f"install: ledger recovery failed: {ex}. Retry the install.", file=sys.stderr)
			return 3
	problems = _restore_previous(store, dest, before)
	if problems:
		print("install: the previous version (%s) could NOT be restored completely. Retry install PROJECT or restore by hand:\n  %s"
		      % (before["version"], "\n  ".join(problems)), file=sys.stderr)
		return 3
	if unfinished != "first":	# else the folder is as incomplete as before
		marker.seek(0)
		marker.truncate()
	shutil.rmtree(store, ignore_errors=True)
	print("install: version %s was not installed; %s%s" % (_kit_version(M.KIT_DIR),
	      "the copied files were removed" if not installed else "version %s is back in %s" % (before["version"], dest),
	      " (--no-self-test installs without the test)" if self_test else ""), file=sys.stderr)
	return 1


def _remove_empty_temp(top):
	"""Remove the folder TOP (.smk of a project) when it holds nothing but its .gitignore and empty folders."""
	try:
		for folder in [f for f, _, _ in os.walk(top, topdown=False)][:-1]:	# the subfolders; TOP itself is the last one
			os.rmdir(folder)	# fails for one with a file in it: then everything left stays
		ignore, names = os.path.join(top, ".gitignore"), os.listdir(top)
		if names == [".gitignore"]:
			with open(ignore, "rb") as f:
				text = f.read()
			os.remove(ignore)
			try:
				os.rmdir(top)
			except OSError:	# something came in meanwhile: the folder stays hidden from git
				with open(ignore, "wb") as f:
					f.write(text)
		elif not names:
			os.rmdir(top)
	except OSError:
		pass	# in use: it stays, hidden from git


def _with_marker(dest, action):
	"""Run ACTION(marker file) while this process alone may change the kit folder DEST -> its exit code, 2 when another install runs."""
	state, old = _KL.kit_state(dest), os.path.join(dest, ".state")
	files = [os.path.join(state, M.INSTALL_MARKER)]
	if os.path.isdir(old):	# a kit before 15.1.0: its installer and its running services look there
		files.append(os.path.join(old, M.INSTALL_MARKER))
	from smk.install import kit_files
	held, owned = [], False
	try:
		os.makedirs(state, exist_ok=True)
		for path in files:
			held.append(kit_files.lock_marker(path))
			if held[-1] is None:
				print("install: another install into %s is running" % dest, file=sys.stderr)
				return 2
		if len(held) > 1:
			_adopt_marker(held, old, state)
		owned = True
	except OSError as ex:
		print("install: cannot write the marker of a running install (%s); nothing was changed. This process needs write access to %s, or set "
		      "SESSION_MASTER_STATE_ROOT to another folder for every process that uses this kit." % (ex, state), file=sys.stderr)
		return 2
	finally:
		if not owned:
			for f in held:
				if f:
					f.close()
	try:
		return action(held[0])
	finally:
		held[0].seek(0)
		done = not held[0].read()	# text in it: DEST is not complete
		def remove_markers():
			for path in files:
				try:
					os.remove(path)
				except OSError:	# opened by another install; an empty marker means nothing
					pass

		# Removed while still locked, so that nobody locks a marker that is about to go. Windows cannot remove an open file, and after
		# closing it another install may already have written into it: there the markers stay, empty (an empty marker means nothing).
		if done and not PC.is_windows():
			remove_markers()
		elif done:
			for f in held[1:]:	# held[0] is empty; the one in the old place still says that an install runs
				f.truncate(0)
		for f in held:
			f.close()
		if done:
			for folder in (state, old, dest):	# only when the install leaves them empty
				try:
					os.rmdir(folder)
				except OSError:
					pass


def _adopt_marker(held, old, state):
	"""Take over an upgrade that an older installer did not finish (its marker text and recovery files); its services then see the marker
	of this install until it ends."""
	held[0].seek(0)
	held[1].seek(0)
	text = held[1].read()
	if text.strip() in ("first", "upgrade") and not held[0].read():
		held[0].write(text)
		held[0].flush()
		recovery = os.path.join(old, "ledger-upgrade")
		if os.path.isdir(recovery) and not os.path.lexists(os.path.join(state, "ledger-upgrade")):
			shutil.move(recovery, os.path.join(state, "ledger-upgrade"))
	if not text:
		held[1].write("running")
		held[1].flush()


def _release_notes(changelog, old, new):
	"""Collect releases in (old, new] in upgrade order, with migration instructions before other changes."""
	releases = []
	for section in re.split(r"(?m)^## ", changelog)[1:]:
		title, _, body = section.partition("\n")
		version = _version_tuple(title.lstrip("["))
		if version and old < version <= new:
			releases.append((version, body))
	guides, notes, headlines = [], [], []
	for version, body in sorted(releases):
		label = ".".join(map(str, version))
		instructions, changes = [], []
		for block in re.split(r"(?m)(?=^### )", body):
			block = block.strip()
			if not block or re.fullmatch(r"\[Release artifacts\]\(.*\)", block):
				continue
			heading = block.split("\n", 1)[0].lower() if block.startswith("### ") else ""
			guide = heading.startswith(("### upgrading", "### breaking", "### migration"))
			if guide:
				instructions.append(block)
			elif heading == "### added":
				# Additions can change existing defaults. Keep them available without obscuring migration steps.
				changes.append("<details><summary>Added</summary>\n\n" + block.partition("\n")[2].strip() + "\n\n</details>")
			else:
				changes.append(block)
			for line in re.findall(r"(?m)^(?:[-*]|\d+\.) (.+)", block):
				if "breaking" in heading or "breaking" in line.lower():
					priority = 0
				elif guide:
					priority = 1
				elif re.search(r"(?i)\b(first (?:master )?claim|hook templates?|installer|install)\b", line):
					priority = 2
				elif re.search(r"(?i)\b(defaults?|no longer|requires?|removed)\b", line):
					priority = 3
				else:
					priority = 4
				summary = re.sub(r" \([^()]*\.json[^()]*\)", "", line.replace("**", ""))
				headlines.append((priority, label, re.split(r"(?<=\.)\s", summary, 1)[0]))
		if instructions:
			guides.extend(["## " + label + " upgrade instructions"] + instructions)
		if changes:
			notes.extend(["## " + label] + changes)
	return guides + notes, headlines, len(releases)


# Blocking requirements have their own headlines so none are lost to the changelog highlight limit.
_BLOCKING_HOOK_REQUIREMENTS = (
	((12, 4, 0), "code, test and full-rules briefs now require a STOP AFTER: line (configurable via brief_hook.require_stop_after)"),
)


def _upgrade_notes(target, previous, dry):
	"""Preview or save one local upgrade guide and print blocking requirements, highlights and the version range."""
	current = _kit_version(M.KIT_DIR)
	if not all(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v) for v in (previous, current)):
		return
	old, new = _version_tuple(previous), _version_tuple(current)
	if old >= new:
		return
	root = os.path.dirname(M.KIT_DIR)
	if os.path.basename(M.KIT_DIR) == "session_master_kit":
		root = os.path.join(sys.prefix, "share", "session-master-kit")
	changelog = _read_text(os.path.join(root, "CHANGELOG.md")) if _kit_version(root) == current else ""
	notes, headlines, count = _release_notes(changelog, old, new)
	path = os.path.join(target, M.KIT_FOLDER, "UPGRADE-%s-%s.md" % (previous, current))
	title = "Upgrade from %s to %s" % (previous, current)
	if not count:
		notes.append("No matching release entries were available. Check CHANGELOG.md in the kit checkout.")
	elif not notes:
		notes.append("No upgrade instructions or changes were listed for this range.")
	data = "\n\n".join(["# " + title] + notes) + "\n"
	if os.path.lexists(path):
		print("Upgrade notes: keeping existing file " + path)
	elif dry:
		print("Upgrade notes: would write " + path)
	else:
		try:
			_atomic_write(path, data)
		except OSError as ex:
			print("WARNING: could not save upgrade notes to %s (%s). Check CHANGELOG.md in the kit checkout." % (path, ex), file=sys.stderr)
		else:
			print("Upgrade notes: " + path)
	print("  - " + title + (" (%d releases)." % count if count > 1 else "."))
	for version, requirement in _BLOCKING_HOOK_REQUIREMENTS:
		if old < version <= new:
			print("  - %s  Action required: %s" % (".".join(map(str, version)), requirement))
	selected = {}
	for priority, version, summary in sorted(headlines, key=lambda item: item[0]):
		selected.setdefault((priority, version), summary)
		if len(selected) == 4:
			break
	for (_, version), summary in selected.items():
		print("  - %s  %s" % (version, textwrap.shorten(summary, 110, placeholder="...")))
	if not selected:
		print("  - " + (notes[0] if len(notes) == 1 else "Read the upgrade instructions in the notes file."))
	if len(selected) < 2:
		print("  - Check project plugins with master.py plugins --check.")
	log = folders.existing("home", "reference", "smk-upgrade-log.md", "docs/smk-upgrade-log.md",
		Project(target, os.path.join(target, "session-master-kit"), dict(M.P.load_config(target, os.path.join(target, "session-master-kit")), projects={}), ""))
	if os.path.isfile(log):
		print("Existing project upgrade log (maintained by the project, unchanged by the installer): " + log)


def clean_side_files(upgrade):
	"""Move or remove the side files that kits before 15.1.0 left in the project of UPGRADE (_project_upgrade), and leftovers of killed writers."""
	from smk.upkeep import side_cleanup
	gone = side_cleanup.clean(upgrade.root, upgrade.dest, upgrade.path, upgrade.quality, (upgrade.questions, upgrade.tasks), _PM.providers(), upgrade.state)
	if gone:
		print("moved %d side file(s) of an older kit out of the project, to %s" % (len(gone), os.path.dirname(_KL.kit_state(upgrade.dest))))
	lock, exports = str(upgrade.path) + ".flock", str(upgrade.path) + ".decision-exports.json"
	if os.path.isfile(lock):
		print("%s stays while an older kit may still write; the first ledger write %d minutes after its last use removes it (not when the "
		      "project and the state root lie on different file systems)" % (lock, side_files.RETIRE_SECONDS // 60))
	if os.path.isfile(exports):
		print("%s cannot be removed; its copy %s is used" % (exports, side_files.path(upgrade.path, ".decision-exports.json")))


def install_kit(target, dry=False, prune=False, self_test=True, *, report_hooks=True, hosts=()):
	"""Install or upgrade the kit into TARGET/session-master-kit/ from this folder. Kit files are copied (changed ones replaced
	atomically; PRUNE moves installed files that are no longer part of the kit into kit_loader.kit_state()/pruned-<time>/ instead of only listing them);
	plugins/, briefs/ and the configuration file (session-master-config.json or the older session-master.json) of the target are never touched.
	The replaced version is temporarily saved in the state folder and comes back when the copy or the self-test (install_check.py; SELF_TEST False skips
	it) fails; REPORT_HOOKS merges Gemini compaction hooks and lists missing hook entries. Exit code 0, 1 = failed and the previous version is back, 2 = usage error, 3 = failed
	and the kit folder is incomplete."""
	target = os.path.abspath(os.path.expanduser(target))
	if not os.path.isdir(target):
		print("install: no such project folder: " + target, file=sys.stderr)
		return 2
	dest = os.path.join(target, M.KIT_FOLDER)
	if os.path.isdir(dest) and os.path.samefile(dest, M.KIT_DIR):
		print("install: %s is this kit folder itself (run install from a kit checkout)" % dest, file=sys.stderr)
		return 2
	previous = _kit_version(dest)
	if report_hooks:
		print("install: preview only. Review the list before rerunning without --dry-run. The install runs without prompting." if dry else
		      "install: applying changes without prompting. Use --dry-run first to preview changes.")
	if dry:
		_remove_stale_temp_files(dest, True)
		from smk.install import kit_files
		kit_files.save_changed(dest, M.KIT_DIR, kit_payload(), dry=True)
		_copy_kit(dest, True, prune)
	else:
		if os.path.isfile(os.path.join(dest, "master.py")):
			print("WARNING: Drain jobs and stop older sessions, services and hooks on every machine before updating. A cached older writer can damage a version 3 ledger.", file=sys.stderr)
		had_temp = os.path.lexists(os.path.join(target, folders.TEMP))
		PC.TEMP_PLACE = folders.temp_place([target])	# from now on this process writes into TARGET
		folder = None
		if not M.P.env_state_dir():	# such a folder belongs to the calling session, not to TARGET
			try:
				folder, other = M.P.claim_state_dir(target, M.P.load_config(target, dest))
				if other:
					print(M.P.shared_state_warning(target, folder, other), file=sys.stderr)
			except OSError as ex:	# the next `claim` records it
				print("WARNING: the owner of the state folder was not recorded (%s)" % ex, file=sys.stderr)
		def change(marker):
			"""The install and its record: no other install comes between them."""
			code = _install_checked(target, dest, prune, self_test, marker, hosts)
			if code == 0:
				try:
					from smk.install import kit_files
					kit_files.record(dest, kit_payload())
				except Exception as ex:	# the install stands; without a record changed kit files are not named
					print("WARNING: the installed files were not recorded (%s: %s)" % (type(ex).__name__, ex), file=sys.stderr)
			return code
		code = _with_marker(dest, change)
		if code == 1 and not had_temp:	# the project is as before again, so without the folder this run made
			_remove_empty_temp(os.path.join(target, folders.TEMP))
		if code:
			return code
		if folder:
			from smk.jobqueue import machine_runs
			for_master(machine_runs, M._submod).register_project(target, folder)
	upgrade = _project_upgrade(target, dest)
	if dry:
		if not kit_payload(dest):
			_seed_provider_settings(upgrade, dry=True, hosts=hosts)
			_choose_favicon(target, dest, dry=True)
			_seed_plugins(upgrade, dry=True)
			_seed_list_places(upgrade, dry=True)
		from smk.base.errors import KitError
		try:
			if upgrade._data_needed():
				if upgrade.path.exists() or upgrade.archives():
					print(f"Ledger: would convert legacy data to version 2 in {upgrade.path}")
				else:
					print(f"Ledger: would import available legacy records into {upgrade.path} (version 2)")
			if upgrade.db_path.is_file():
				print(f"Ledger: would check {upgrade.db_path} and remove it only after verifying the complete import")
		except (KitError, OSError) as ex:
			print(f"WARNING: cannot preview ledger conversion ({ex})", file=sys.stderr)
	if not dry:
		clean_side_files(upgrade)
	_starter_files(target, dest, upgrade, dry)
	from smk.search import doc_keywords
	hint = doc_keywords.ide_hint(target, M.KIT_FOLDER)
	if hint:
		print(hint)
	for level, text in python_report(dest, record=True, dry=dry):
		print("python: %s %s" % (level, text))
	old = [d for d in ("tools/session-master",) if os.path.isfile(os.path.join(target, d, "master.py"))
	       and not is_forwarder(os.path.join(target, d, "master.py"))]
	if old:
		print("OLDER INSTALL found: %s/ -> python3 -I %s/master.py migrate   (plugins, briefs, config move; forwarders at the old paths)"
		      % (old[0], M.KIT_FOLDER))
	install_manual(target, dry)
	plugin_differences(target, dry)
	running_processes(target, dry)
	install_provider_handover_skills(target, dry=dry)
	_upgrade_notes(target, previous, dry)
	if not report_hooks:
		return 0
	_sync_upgrade_hooks(target, dry)
	_default_cache_lifetime(upgrade, dry)
	complete = missing_hooks(target)
	if complete is not None:
		if complete:
			print("hooks: complete, nothing to merge")
		return 0
	try:
		provider = M.session_provider()
	except Exception:
		provider = None
	prov = _PM.provider(provider)
	example = prov.HOOK_EXAMPLE if prov else ""
	if example:
		print("Optional hooks: " + example % {"kit": M.KIT_FOLDER, "target": target})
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
	Files of the old folder that are not kit files stay where they are. Exit 0 = done (or nothing to do), 2 = invalid input."""
	if os.path.basename(M.KIT_DIR) != M.KIT_FOLDER:
		print("migrate: run it with the installed %s/master.py (this one is in %s)" % (M.KIT_FOLDER, M.KIT_DIR), file=sys.stderr)
		return 2
	srcs = [src] if src else [d for d in ("tools/session-master",) if os.path.isdir(os.path.join(M.PROJECT, d))]
	if not srcs:
		print("migrate: no older install found (tools/session-master/); --from DIR names another folder")
		return 0
	rel_src = os.path.relpath(os.path.join(M.PROJECT, srcs[0]), M.PROJECT).replace(os.sep, "/").rstrip("/")
	old = os.path.join(M.PROJECT, rel_src)
	if not os.path.isdir(old) or os.path.samefile(old, M.KIT_DIR):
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
				if os.path.exists(b) and os.path.samefile(a, b):
					continue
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

	# config: old folder's session-master-config.json (or older session-master.json) and the one in .claude/ -> kit folder (kit-folder keys win); paths into the
	# old folder are rewritten to the kit folder
	new_cfg_path = M.P.config_file(M.KIT_DIR) or os.path.join(M.KIT_DIR, M.P.CONFIG_NAMES[0])
	merged = {}
	first, second = M.P.config_file(os.path.join(M.PROJECT, M.P.default_project_dir())), M.P.config_file(old)
	if first and second and os.path.realpath(first) == os.path.realpath(second):	# --from names the provider's folder
		second = None
	sources = [p for p in (first, second, new_cfg_path) if p and os.path.lexists(p)]
	for p in sources:
		try:
			if not os.path.isfile(p):
				raise ValueError("expected a regular file")
			d = M.P.json5_load(p)
			if not isinstance(d, dict):
				raise ValueError("expected a configuration object")
			from smk.base import local_rows
			local_rows.check(d, p)
			merged.update(d)
		except Exception as ex:
			if p == new_cfg_path:
				print("migrate: cannot merge into %s (%s). No files changed." % (os.path.relpath(p, M.PROJECT), M._oneline(ex)), file=sys.stderr)
				return 2
			acts.append(("KEPT", "%s (%s; merge by hand)" % (os.path.relpath(p, M.PROJECT), M._oneline(ex))))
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
	old_cfgs = [p for p in sources if not os.path.exists(new_cfg_path) or not os.path.samefile(p, new_cfg_path)]
	move_tree("plugins")
	cbd = (M.CONFIG.get("tooling") or {}).get("briefs_dir") if isinstance(M.CONFIG.get("tooling"), dict) else None
	if not cbd or PC.posix_path(cbd).rstrip("/") == rel_src + "/briefs":	# briefs in the old default place -> kit folder
		move_tree("briefs")
	if old_cfgs:
		acts.append(("config", "%s -> %s" % (" + ".join(os.path.relpath(p, M.PROJECT).replace(os.sep, "/") for p in sources),
		                                      os.path.relpath(new_cfg_path, M.PROJECT).replace(os.sep, "/"))))
		if not dry:
			backup(new_cfg_path)
			_atomic_write(new_cfg_path, json.dumps(dict(merged, schema=1), indent=2) + "\n")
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
			if f not in M.P.CONFIG_NAMES:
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
			new = pat.sub(lambda m: (M.KIT_FOLDER + "/" + m.group(1)) if m.group(1) in payload else m.group(0), txt)
			try:
				json.loads(new)
			except Exception as ex:
				acts.append(("KEPT", "%s (result would not be valid JSON: %s)" % (os.path.relpath(sp, M.PROJECT), M._oneline(ex))))
				continue
			acts.append(("settings", "%s: %d path(s) %s/{%s} -> %s/" % (os.path.relpath(sp, M.PROJECT), len(hits), rel_src, ",".join(names), M.KIT_FOLDER)))
			if not dry:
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


# Project-local hook setup and Gemini compaction hook updates.
_HOOK_HOSTS = {host: p.NAME for p in _PM.providers() for host in p.HOOK_TEMPLATE_HOSTS}	# `--provider` names -> provider ids


def _unique_object(pairs):
	"""json object_pairs_hook: build a dict and reject duplicate keys."""
	obj = dict(pairs)
	if len(obj) != len(pairs):
		raise ValueError("duplicate JSON key")
	return obj


def _external_hook_command(python, kit, project, script, args):
	"""Bind a hook from a standalone kit to one project, without relying on the host's working directory."""
	launcher = os.path.join(kit, "smk", "install", "master_hooks.py")
	def quote(path):
		"""Quote a path for a command, rejecting expansion in Windows hosts."""
		if any(c in path for c in "\r\n"):
			raise ValueError("newline in hook path")
		if PC.is_windows():
			if any(c in path for c in '"%!$' + chr(96)):
				raise ValueError("unsafe Windows hook path")
			return '"' + path.replace("\\", "/") + '"'
		return PC.quote_arg(path)
	return ("%s -I %s --project %s %s %s" % (python, quote(launcher), quote(project), script, args)).rstrip()


def _kit_hook_id(command):
	"""Return (script name, arguments) of a hook command that runs a script of the kit folder, else None."""
	if isinstance(command, str) and "/smk/install/master_hooks.py" in command and " --project " in command:
		try:
			python, isolated, launcher, flag, project, script, *args = PC.split_command(command)
			if PC.is_windows():
				launcher, project = launcher.strip('"'), project.strip('"')
			kit = os.path.dirname(os.path.dirname(os.path.dirname(launcher)))
			if (python in ("python3", "python") and os.path.isabs(kit) and os.path.isabs(project)
			    and re.fullmatch(r"[\w.-]+\.py", script) and len(args) <= 1 and all(re.fullmatch(r"[\w-]+", a) for a in args)
			    and command == _external_hook_command(python, kit, project, script, " ".join(args))):
				return script, " ".join(args)
		except ValueError:
			pass
		return None
	if isinstance(command, str) and re.match(r"sh\s", command):	# 15.0.0 launcher: `sh <kit>/hook.sh NAME` = the script of NAME
		m = re.search(r"session-master-kit/hook\.sh\"?\s+([\w-]+)\s*$", command.replace("\\", "/"))
		from smk.session import hook_calls
		hook = hook_calls.HOOKS.get(m.group(1)) if m else None
		return (hook[0], " ".join(hook[1])) if hook else None
	if not isinstance(command, str) or not re.match(r"(?:python3?|py)\s", command):
		return None
	m = re.search(r"session-master-kit/([\w.-]+\.py)\"?(.*)$", command.replace("\\", "/"))
	return (m.group(1), m.group(2).strip()) if m else None


def _matched_tools(matcher):
	"""The tool names that MATCHER runs for: None for every tool, False when it is no plain list of names (anchors allowed)."""
	if matcher in (None, "", "*", ".*", "^.*$"):
		return None
	wide = isinstance(matcher, str) and re.fullmatch(r"\^?\((?:\?:)?(\w+)\)\?(\w+)\$?", matcher)
	if wide:	# an optional prefix: `^(collaboration)?spawn_agent$`
		return {wide.group(2), wide.group(1) + wide.group(2)}
	m = isinstance(matcher, str) and re.fullmatch(r"\^?(?:\((?:\?:)?(\w+(?:\|\w+)*)\)|(\w+(?:\|\w+)*))\$?", matcher)
	return set((m.group(1) or m.group(2)).split("|")) if m else False


def _broader_matcher(current, expected):
	"""True when another group's matcher CURRENT runs for every tool of EXPECTED: its hooks are not added a second time."""
	if current == expected:
		return False
	have, want = _matched_tools(current), _matched_tools(expected)
	if have is None:
		return True
	return bool(have and want) and want <= have


_ON_FAILURE = ("onFailure", "failClosed")	# hook keys that refuse the call when the hook fails (Claude Code, Cursor)
_OLD_TIMEOUTS = (10, 5)	# hook timeouts of the templates before 15.0.0 (seconds)
_CMD_HOOK = ["/d", "/c", r"session-master-kit\hook.cmd"]


def _hook_command(hook):
	"""Recognize the native Copilot launchers by the same command as the portable template."""
	args = hook.get("args")
	if isinstance(args, list) and all(isinstance(arg, str) for arg in args):
		if hook.get("exec") == "cmd.exe" and args[:-1] == _CMD_HOOK:
			return "sh session-master-kit/hook.sh " + args[-1]
		if (hook.get("exec") == "python" and len(args) in (5, 6) and args[0] == "-I"
		    and args[1].endswith("/smk/install/master_hooks.py") and args[2] == "--project"):
			return 'python -I "%s" --project "%s" %s' % (args[1], args[3], " ".join(args[4:]))
	return hook.get("bash") or hook.get("command") or ""


def _copilot_launcher(hook, command):
	"""Use native exec on Windows. The template also covers projects moved between systems."""
	if not PC.is_windows():
		hook.pop("exec", None)
		hook.pop("args", None)
		hook["bash"] = command
		return
	hook.pop("bash", None)
	hook.pop("powershell", None)
	hook.pop("command", None)
	if command.startswith("sh session-master-kit/hook.sh "):
		hook.update(exec="cmd.exe", args=_CMD_HOOK + [command.split()[-1]])
	else:	# standalone kit bound by master_hooks._definitions
		hook.update(exec="python", args=[word.strip('"') for word in PC.split_command(command)[1:]])


def _merge_hooks(settings, template):
	"""Merge command lists by event and matcher without changing project command options."""
	if not isinstance(settings, dict):
		raise ValueError("settings must be a JSON object")
	if "version" in template and settings.setdefault("version", template["version"]) != template["version"]:
		raise ValueError("incompatible hooks version")
	key = next((key for key in ("hooks", "session-master") if key in template), None)
	events = settings.setdefault(key, {}) if key else settings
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
			defaults = {k: new[k] for k in _ON_FAILURE if k in new}
			olds = [old for group in items for old in group]
			nid = _kit_hook_id(new[field])
			if field == "bash" and nid:
				command = new[field]
				same = [old for old in olds if _kit_hook_id(_hook_command(old)) == nid]
				if not same:
					same = [new.copy()]
					items[0].extend(same)
				for old in same:
					if PC.is_windows() and old.get("powershell"):
						custom = {k: v for k, v in old.items() if k not in ("bash", "command", "exec", "args")}
						items[0].insert(items[0].index(old) + 1, custom)
					_copilot_launcher(old, command)
				continue
			exact = [old for old in olds if old.get(field) == new[field]]
			if exact:
				for old in exact:	# 15.5.0: the safety checks refuse on failure; a value that the user set stays
					for k, value in defaults.items():
						old.setdefault(k, value)
				continue
			same = [old for old in olds if nid and _kit_hook_id(old.get(field)) == nid]
			if same:
				same[0][field] = new[field]	# the kit's own hook with a changed command line is updated in place; hooks of the user are not touched
				for k, value in defaults.items():
					same[0].setdefault(k, value)
				for key in ("timeout", "timeoutSec"):	# 15.0.0: with the launcher comes its hard timeout (8 s); a timeout of the user stays
					if key in new and same[0].get(key, _OLD_TIMEOUTS[0]) in _OLD_TIMEOUTS:
						same[0][key] = new[key]
			else:
				items[0].append(new)

	for event, entries in (template[key] if key else template).items():
		current = events.setdefault(event, [])
		validate(current)
		for entry in entries:
			if "hooks" not in entry:
				commands([current], [entry])
				continue
			matcher = entry.get("matcher")
			pending = []
			# Only an exact group may receive new commands. Wider groups can supply existing ones.
			groups = [g.get("hooks") for g in current if g.get("matcher") == matcher] or [pending]
			for group in current:
				if _broader_matcher(group.get("matcher"), matcher):
					hooks = group.get("hooks", [])
					validate(hooks)
					groups.append([h for h in hooks if h.get("type", "command") == "command"
					               and re.match(r"(?:python3?|py|sh)\s", str(h.get("command", "")))])
			commands(groups, entry["hooks"])
			if pending:
				current.append(dict(entry, hooks=pending))
	return settings


def _save_hooks(path, original, data):
	"""Write the settings bytes `data` to `path` through a temp file, after keeping the previous bytes in the side folder of `path`.

	`original` is the content read earlier (None when the file did not exist); raise ValueError when the file changed since.
	"""
	if path.resolve() != path or (path.read_bytes() if path.exists() else None) != original:
		raise ValueError("settings changed while awaiting confirmation: " + str(path))
	path.parent.mkdir(parents=True, exist_ok=True)
	if original is not None:
		kept = side_files.keep(path, "old", original)
		print("backup", kept)
	mode = stat.S_IMODE(path.stat().st_mode) if original is not None else 0o600

	def replace(tmp, target):
		"""Give the new file the permissions of the old one before it takes its place."""
		os.chmod(tmp, mode)
		PC.replace_atomic(tmp, target)
	state_files.write_file(str(path), data, replace=replace)
	return None if original is None else kept


def _hook_change(path, definitions):
	"""(bytes of the hook file PATH or None, its bytes with DEFINITIONS merged in, or None when nothing would change)."""
	original = path.read_bytes() if path.exists() else None
	settings = json.loads(original, object_pairs_hook=_unique_object) if original is not None else {}
	merged = _merge_hooks(settings, definitions)
	if original is not None and merged == json.loads(original):
		return original, None
	return original, (json.dumps(merged, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def _default_cache_lifetime(project, dry=False):
	"""Write the longest prompt cache lifetime where the hosts set up in PROJECT hold none; a value found in their settings stays."""
	from smk.usage import cache_ttl, context_tuning
	try:
		changes = cache_ttl.apply_default(M.P, str(project.state), project.config, str(project.root), context_tuning.compact_config, dry_run=dry)
	except (OSError, ValueError) as ex:
		print("cache lifetime: not set: %s" % ex, file=sys.stderr)
		return
	for key, _old, new in changes:
		print("cache lifetime: %s %s = %s (dashboard, Providers -> Limits, changes it)" % ("would set" if dry else "set", key, new))


def _sync_upgrade_hooks(target, dry=False):
	"""Refresh existing Antigravity and Copilot hook files during install/upgrade."""
	for host in ("antigravity", "copilot"):
		prov = _PM.provider(_HOOK_HOSTS[host])
		path = Path(target).resolve() / prov.hook_file(host)
		if not path.exists():
			continue
		try:
			if path.resolve() != path:
				raise ValueError("refusing linked settings")
			template = Path(M.KIT_DIR) / "templates" / ("hooks." + prov.hook_template(host) + ".example.json")
			definitions = json.loads(template.read_text(encoding="utf-8"))
			if host == "antigravity":
				events = definitions["session-master"]
				definitions = {"session-master": {event: events[event] for event in ("SessionStart", "PreInvocation", "Stop")}}
			lock = nullcontext() if dry else side_files.lock(path)
			with lock:
				original = path.read_bytes()
				settings = json.loads(original, object_pairs_hook=_unique_object)
				if host == "copilot" and not any(isinstance(key, tuple) for _, key, _ in _hook_lines(settings)):
					continue	# leave unrelated hook files alone
				merged = _merge_hooks(settings, definitions)
				if merged == json.loads(original):
					continue
				data = (json.dumps(merged, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
				print("would merge" if dry else "merge and back up", path)
				if not dry:
					_save_hooks(path, original, data)
		except (OSError, ValueError, KeyError, TypeError, AttributeError) as ex:
			print("hooks: %s not changed: %s" % (path, ex), file=sys.stderr)


def _drift(target, kit):
	"""Load the kit master when needed and print the drift report for TARGET."""
	import importlib.util
	if M is None:
		spec = _KL.spec("smk_drift_master", str(kit / "master.py"))
		bind(importlib.util.module_from_spec(spec))
		spec.loader.exec_module(M)
		M.attach_facade(M)
	return drift_report(target)


def _setup(args, kit):
	"""Run `smk setup`: install the kit and merge hooks for the selected or detected hosts, with a preview and approval."""
	import argparse
	import importlib.util
	from pathlib import Path
	parser = argparse.ArgumentParser(prog="smk setup", description="Install the kit and merge project hooks in a trusted project.")
	parser.add_argument("project", nargs="?", default=".")
	choices = sorted(_HOOK_HOSTS)
	parser.add_argument("--provider", action="append", choices=choices, help="repeat to select hosts instead of detection",
	                    type=lambda host: _PM.provider("gemini").OLD_NAMES.get(host, host))
	parser.add_argument("--dry-run", action="store_true")
	parser.add_argument("--yes", action="store_true", help="approve all listed changes without prompting")
	opts = parser.parse_args(args)
	root = Path(opts.project).expanduser().resolve()
	if not root.is_dir():
		parser.error("project directory does not exist")
	spec = _KL.spec("smk_setup_master", str(kit / "master.py"))
	bind(importlib.util.module_from_spec(spec))
	spec.loader.exec_module(M)
	M.attach_facade(M)
	dest = root / M.KIT_FOLDER

	def detected(host):
		"""True when the host application of that provider is installed on this machine."""
		provider = _PM.provider(_HOOK_HOSTS[host])
		return provider and provider.host_detected(host)

	hosts = list(dict.fromkeys(opts.provider or [host for host in choices if detected(host)]))
	print("Project:", root, "\nHook hosts:", ", ".join(hosts) or "none detected")
	for line in resolved_folders(root, dest):
		print(line)
	print("Hooks execute project code. Review and approve trust separately in each host.")
	if dest != kit:
		for path in [dest / rel for rel in kit_payload()] + [root / rel for rel, _ in PROVIDER_HANDOVER_SKILLS.values()]:
			if path.resolve() != path:
				parser.error("refusing linked install path: " + str(path))
		if install_kit(str(root), dry=True, report_hooks=False, hosts=hosts):
			return 2
	changes = {}
	for host in hosts:
		rel = _PM.provider(_HOOK_HOSTS[host]).hook_file(host)
		path = root / rel
		if path.resolve() != path:
			parser.error("refusing linked settings: " + str(path))
		template = _PM.provider(_HOOK_HOSTS[host]).hook_template(host)
		definitions = json.loads((kit / "templates" / ("hooks." + template + ".example.json")).read_text(encoding="utf-8"))
		try:
			original, data = _hook_change(path, definitions)
			if data is None:
				print("unchanged", path)
				continue
			changes[path] = original, data
		except ValueError as e:
			parser.error(f"cannot merge {path}: {e}")
		print("merge and back up" if original is not None else "create", path)
	if opts.dry_run:
		return 0
	if not opts.yes and input("Apply changes? [y/N] ").strip().lower() not in ("y", "yes"):
		print("Cancelled")
		return 1
	if dest != kit and install_kit(str(root), report_hooks=False, hosts=hosts):
		return 2
	for path, (original, data) in changes.items():
		_save_hooks(path, original, data)
	_ask_system_optimisations(root, dest, opts.yes)
	return 0


def _ask_system_optimisations(root, dest, assume_yes):
	"""Ask once whether the system optimisations (`master.py optimize --list`) should run at every session start.

	Nothing is asked with --yes, without a terminal, or when the config or an earlier answer decides; no answer means off."""
	try:
		cfg = M.P.load_config(str(root), str(dest))
		block = cfg.get("system_optimisations")
		if assume_yes or not sys.stdin.isatty() or (isinstance(block, dict) and isinstance(block.get("enabled"), bool)):
			return
		state = M.P.state_dir(str(root), cfg)
		path = os.path.join(state, "system-optimisations.json")
		if os.path.exists(path):
			with open(path, encoding="utf-8") as f:
				if "choice" in json.load(f):
					return
		print("System optimisations: low-impact, reversible measures on the kit's own work and copies folders only "
		      "(cache tag file, Time Machine exclusion on macOS, not-indexed flag on Windows, disk-space warning). See: master.py optimize --list")
		answer = input("Apply them at every session start? [y/N] ").strip().lower() in ("y", "yes")
		from smk.upkeep import system_optimisations
		for_master(system_optimisations, M._submod).record_choice(state, answer)
	except (OSError, ValueError, EOFError) as ex:
		print("system optimisations: not changed (%s)" % ex)


def resolved_folders(root, dest):
	"""Return the lines `setup` prints for the folders PROJECT ROOT will use: state, inbox, copies (nothing is created)."""
	cfg = M.P.load_config(str(root), str(dest))
	state = M.P.state_dir(str(root), cfg)
	copies = cfg.get("copies") if isinstance(cfg.get("copies"), dict) else {}
	where = copies.get("dir")
	if where:
		where = os.path.expanduser(str(where))
		where = where if "{job}" in where else os.path.join(where, "{job}")
		where = os.path.normpath(where if os.path.isabs(where) else os.path.join(str(root), where))
	else:
		where = os.path.join(state, "copies", "{job}", "repo")
	return ["State folder: " + state, "Inbox: " + os.path.join(state, "master-inbox.jsonl"), "Copies: " + where]


def cli():
	"""Console entry point for the wheel and the checkout's installer.py."""
	import subprocess
	from pathlib import Path
	kit = Path(__file__).resolve().parents[2]
	args = sys.argv[1:]
	if not args or args[0] in ("-h", "--help"):
		print("smk setup [PROJECT] [--dry-run] [--provider HOST] [--yes]\n"
		      "smk install PROJECT [--dry-run] [--prune] [--no-self-test]\n"
		      "  install runs without prompting. Preview with --dry-run first. Use setup for an interactive hook merge.\nsmk dashboard [OPTIONS]\n"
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
	if args[0] == "--diff":	# installer.py --diff FILE FILE: unified diff of two plugin files
		if len(args) != 3:
			print("usage: installer.py --diff INSTALLED_FILE KIT_FILE", file=sys.stderr)
			return 2
		import difflib
		lines = [Path(a).read_text(encoding="utf-8").splitlines(True) for a in args[1:]]
		sys.stdout.writelines(difflib.unified_diff(lines[0], lines[1], args[1], args[2]))
		return 0 if lines[0] == lines[1] else 1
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
