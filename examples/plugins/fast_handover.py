"""Single-shot fast handover plugin (`master.py handover-start <name>`) for session-master-kit.

Replaces 6-8 separate `master.py` subprocesses at session start with one in-process call (~150-200ms):
  - Claims master (with async background stats refresh so claim never blocks on transcript parsing)
  - Prints unread inbox posts, active agents/procs, open tasks (via t-progress/t-list), open questions,
    changed files (mtime), and instant (<1ms) free disk space.
"""
import os
import shutil
import subprocess
import sys

version = "1.0.0"
BYTES_PER_GIB = 1024 ** 3


def register(api):
	"""Register the `handover-start` command."""
	kit_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	project_root = getattr(api, "project_dir", None) or os.path.dirname(kit_dir)

	def _main_mod():
		# Running inside master.py as __main__ (or imported module)
		"""Return the module that runs master.py."""
		m = sys.modules.get("__main__")
		if m and hasattr(m, "claim"):
			return m
		for mod in sys.modules.values():
			if getattr(mod, "__file__", None) and os.path.basename(mod.__file__) == "master.py" and hasattr(mod, "claim"):
				return mod
		return None

	def _spawn_async_stats():
		"""Start the statistics refresh in a detached process."""
		stats_py = os.path.join(kit_dir, "session-stats.py")
		if not os.path.isfile(stats_py):
			return
		try:
			m = _main_mod()
			subprocess.Popen(
				[sys.executable, "-I", stats_py, "record"],
				cwd=project_root,
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				stdin=subprocess.DEVNULL,
				**(m.PC.detach_kwargs() if m else {}),
			)
		except Exception:
			pass

	def cmd_handover_start(args):
		"""Print the slim handover start (optionally after refreshing the statistics with --with-stats)."""
		with_stats = "--with-stats" in args
		clean = [a for a in args if a not in ("--with-stats", "--git-full")]
		if not clean or clean[0] in ("-h", "--help"):
			print("usage: master.py handover-start <session-name> [--with-stats]")
			return 0
		name = clean[0]
		M = _main_mod()
		if M is None:
			print("error: master module not loaded", file=sys.stderr)
			return 1

		# 1. Instant disk space check (<1ms)
		try:
			u = shutil.disk_usage(project_root)
			free_gb, total_gb = u.free / BYTES_PER_GIB, u.total / BYTES_PER_GIB
			d_state = "CRITICAL (<5 GiB)" if free_gb < 5.0 else ("WARN" if free_gb < 10.0 else "OK")
			print(f"[disk] {d_state}: {free_gb:.2f} GiB free / {total_gb:.0f} GiB")
		except Exception:
			pass

		# 2. Claim master (skip blocking sync stats unless --with-stats; refresh async instead)
		prev_no_stats = os.environ.get("MASTER_NO_STATS")
		os.environ["MASTER_NO_INBOX_HINT"] = "1"	# T80: the inbox block below is the only inbox output
		if not with_stats:
			os.environ["MASTER_NO_STATS"] = "1"
		try:
			M.claim(name)
		finally:
			os.environ.pop("MASTER_NO_INBOX_HINT", None)
			if not with_stats:
				if prev_no_stats is None:
					os.environ.pop("MASTER_NO_STATS", None)
				else:
					os.environ["MASTER_NO_STATS"] = prev_no_stats
		# A failed claim must not start a background job in the existing master's workspace.
		if not with_stats:
			_spawn_async_stats()

		# 3. Unread inbox
		print("--- INBOX ---")
		try:
			M.inbox()
		except SystemExit:
			pass
		except Exception as ex:
			print(f"(inbox error: {ex})")

		# 4. Active agents & procs
		print("--- STATUS & PROCS ---")
		try:
			M.status_all()
		except SystemExit:
			pass
		try:
			M.procs_list()
		except SystemExit:
			pass

		# 5. Open tasks (prefer task_progress if registered, else t-list) & open questions
		print("--- TASKS & QUESTIONS ---")
		tp_cmd = getattr(M, "_PLUGIN_CMDS", {}).get("t-progress")
		if tp_cmd is not None:
			try:
				fn = tp_cmd["func"] if isinstance(tp_cmd, dict) else tp_cmd
				fn([])
			except SystemExit:
				pass
			except Exception:
				M.t_list()
		else:
			try:
				M.t_list()
			except SystemExit:
				pass
		try:
			M.q_list()
			M.q_list(master=True)
		except SystemExit:
			pass

		# 6. Files changed in the last 24 h (mtime, bounded walk)
		print("--- CHANGED FILES (24 h) ---")
		try:
			import time
			cutoff = time.time() - 86400
			found = []
			seen = 0
			for dirpath, dirs, files in os.walk(project_root):
				dirs[:] = [d for d in dirs if not d.startswith(".")]
				for fn in files:
					seen += 1
					if seen > 20000:
						break
					fp = os.path.join(dirpath, fn)
					try:
						if os.lstat(fp).st_mtime >= cutoff:
							found.append(os.path.relpath(fp, project_root))
					except OSError:
						pass
				if seen > 20000:
					break
			if seen > 20000:
				print("(scan stopped after 20000 files; the list may be incomplete)")
			if not found:
				print("(no files changed)")
			elif "--git-full" in args or len(found) <= 8:
				for ln in found[:30]:
					print(ln)
				if len(found) > 30:
					print(f"... ({len(found) - 30} more)")
			else:
				print(f"{len(found)} files changed (top 5 below; --git-full for more)")
				for ln in found[:5]:
					print(ln)
		except Exception as ex:
			print(f"(changed files error: {ex})")
		return 0

	api.command(
		"handover-start",
		cmd_handover_start,
		args="<session-name> [--with-stats]",
		help="single-shot fast session start: claim + inbox + status-all + procs + tasks + questions + changed files + disk",
	)
