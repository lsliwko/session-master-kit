"""Monitor available disk space; block writes/commands below a configurable GiB threshold and suggest cache cleanup.

Config (optional) in session-master-kit/session-master.json -> plugins.disk_space_guard:
  {
    "min_free_gb": 5.0,
    "warn_free_gb": 10.0,
    "cleanup_hints": "Run `docker system df`, `brew cleanup -s`, or clean build caches."
  }
"""

import os
import shutil

version = "1.0.0"

_DEFAULT_MIN_GB = 5.0
_DEFAULT_WARN_GB = 10.0
_DEFAULT_HINTS = (
	"Suggested cleanup targets: (1) Docker (`docker system df`, `docker builder prune -af`); "
	"(2) Package/build caches (`target/`, `node_modules/`, `~/.m2`, `~/.cache`); "
	"(3) Large logs/temp files. Run `python3 -I session-master-kit/master.py disk-check`."
)


def _disk_stats(path):
	usage = shutil.disk_usage(path)
	gib = 1024.0 ** 3
	return {
		"total_gb": usage.total / gib,
		"used_gb": usage.used / gib,
		"free_gb": usage.free / gib,
		"free_pct": (usage.free * 100.0 / usage.total) if usage.total else 0.0,
	}


def _is_cleanup_command(cmd):
	low = (cmd or "").lower()
	return any(tok in low for tok in (
		"disk-check", "df -h", "du -", "docker system prune", "docker builder prune",
		"docker image prune", "docker volume prune", "brew cleanup", "mvn clean",
		"rm -rf", "rm -f", "npm cache clean", "pip cache purge",
	))


def register(api):
	cfg = api.config({}) if hasattr(api, "config") else {}
	if not isinstance(cfg, dict):
		cfg = {}
	min_gb = float(cfg.get("min_free_gb", _DEFAULT_MIN_GB))
	warn_gb = float(cfg.get("warn_free_gb", _DEFAULT_WARN_GB))
	hints = str(cfg.get("cleanup_hints") or _DEFAULT_HINTS)

	def status_line():
		st = _disk_stats(api.project_dir)
		free_gb = st["free_gb"]
		if free_gb < min_gb:
			return f"STOP LOW DISK: {free_gb:.2f} GiB free (< {min_gb:.1f} GiB). {hints}"
		if free_gb < warn_gb:
			return f"WARN low disk: {free_gb:.2f} GiB free (stop threshold {min_gb:.1f} GiB)"
		return f"disk: {free_gb:.1f} GiB free ({st['free_pct']:.1f}% of {st['total_gb']:.0f} GiB; stop threshold {min_gb:.1f} GiB)"

	def check_hook(tool, tool_input, _data):
		if tool not in ("Bash", "Edit", "Write", "MultiEdit"):
			return None
		st = _disk_stats(api.project_dir)
		if st["free_gb"] >= min_gb:
			return None
		if tool == "Bash":
			cmd = (tool_input or {}).get("command") or ""
			if _is_cleanup_command(cmd):
				return None
		return (
			"deny",
			f"DISK SPACE GUARD: Only {st['free_gb']:.2f} GiB free (< {min_gb:.1f} GiB stop threshold). "
			f"Stop work and clear cache first. {hints}",
		)

	def cmd_disk_check(_args):
		st = _disk_stats(api.project_dir)
		state = "STOP" if st["free_gb"] < min_gb else ("WARN" if st["free_gb"] < warn_gb else "OK")
		print(f"Disk space [{state}]: {st['free_gb']:.2f} GiB free / {st['total_gb']:.1f} GiB total (stop threshold: {min_gb:.1f} GiB)")
		print(hints)
		return 1 if st["free_gb"] < min_gb else 0

	def pitfall(_job, _model, _board):
		return f"Monitor available disk space; STOP immediately if < {min_gb:.0f} GB is free (`master.py disk-check`)."

	api.command("disk-check", cmd_disk_check, help="show free disk space and cache cleanup guidance")
	api.on_claim(status_line)
	api.on_status(status_line)
	api.hook_check(check_hook)
	api.brief_pitfalls(pitfall)
