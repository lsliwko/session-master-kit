"""Monitor available disk space; block writes/commands if < 5 GB free and suggest cache cleanup."""

import os
import re
import shutil
import subprocess

version = "1.0.0"

DEFAULT_MIN_FREE_GB = 5.0
WARN_FREE_GB = 10.0
BYTES_PER_GIB = 1024 ** 3

# Allow read-only inspection and cache-clearing commands even when disk is below threshold. 10.8.1: the WHOLE command must be one
# such command (no chaining, pipes, substitutions or redirects): `make build && du -sh .` is not a cleanup command.
_CLEANUP_ALLOW_RE = re.compile(
	r"^\s*(?:df(?:\s+[-\w./~]+)*|du(?:\s+[-\w./~]+)*|(?:python3?\s+(?:-I\s+)?)?\S*master\.py\s+disk-check(?:\s+--details|\s+-v)?|"
	r"docker\s+(?:system\s+df|(?:system|builder|image|container|volume)\s+prune(?:\s+-\w+)*|rmi(?:\s+[-\w.:/@]+)+)|"
	r"mvn\s+clean|brew\s+cleanup(?:\s+-s)?|rm\s+-r?f?\s+[\w./~-]+)\s*$",
	re.IGNORECASE,
)
_CHAIN_RE = re.compile(r"[;&|`\n<>]|\$\(")
_DEFAULT_CLEANUP_PATHS = [
	["Maven local repo", "~/.m2/repository"],
	["Gradle caches", "~/.gradle/caches"],
	["npm cache", "~/.npm"],
	["Homebrew cache", "~/Library/Caches/Homebrew"],
	["Docker Desktop raw data", "~/Library/Containers/com.docker.docker/Data"],
]


def _is_cleanup_command(cmd):
	"""Return True when the whole command is one allowed cache-cleanup command (no chaining or substitution)."""
	return not _CHAIN_RE.search(cmd) and bool(_CLEANUP_ALLOW_RE.match(cmd))


def _free_gib(path):
	"""Return (free, total) GiB of the disk holding PATH."""
	usage = shutil.disk_usage(path)
	return usage.free / BYTES_PER_GIB, usage.total / BYTES_PER_GIB


def _cleanup_hints():
	"""Return the text listing common cache and build directories and commands to free disk space."""
	return (
		"Suggested cache cleanup targets: "
		"(1) Docker: `docker system df`, `docker builder prune -af`, `docker image prune -af`; "
		"(2) build caches: `mvn clean` (target/), `~/.m2/repository`, `~/.gradle/caches`, `~/.npm`; "
		"(3) macOS/Homebrew: `brew cleanup -s`, `~/Library/Caches`; "
		"(4) project paths listed in plugins.disk_space_guard.cleanup_paths. "
		"Run `python3 -I session-master-kit/master.py disk-check --details` to see exact sizes."
	)


def _dir_size_human(path):
	"""Return the size of the folder PATH in a human readable unit."""
	if not os.path.exists(path):
		return None
	try:
		p = subprocess.run(["du", "-sh", path], capture_output=True, text=True, timeout=2)
		if p.returncode == 0 and p.stdout.strip():
			return p.stdout.strip().split()[0]
	except Exception:
		pass
	return None


def register(api):
	"""Plugin entry point: warn about low disk space in the status line and deny tool calls below the minimum free space.

	Reads `min_free_gb` and `cleanup_paths` from the plugin config (DISK_GUARD_MIN_FREE_GB overrides the limit) and registers
	a status line, a check hook that still allows cleanup commands, and the `disk-check` command.
	"""
	cfg = api.config() if hasattr(api, "config") else {}
	min_gb = float(os.environ.get("DISK_GUARD_MIN_FREE_GB") or (cfg or {}).get("min_free_gb", DEFAULT_MIN_FREE_GB))
	root = getattr(api, "project_dir", None) or os.getcwd()	# 10.8.1: PluginAPI.project_dir (there is no project_root)
	# config "cleanup_paths": [[label, path], ...]; relative paths are under the project
	paths = (cfg or {}).get("cleanup_paths") if isinstance((cfg or {}).get("cleanup_paths"), list) else _DEFAULT_CLEANUP_PATHS

	def status_line():
		"""Return the free disk space line for the status output."""
		free_gb, total_gb = _free_gib(root)
		pct_free = (free_gb / total_gb * 100.0) if total_gb else 0.0
		if free_gb < min_gb:
			return f"DISK CRITICAL: {free_gb:.2f} GiB free (< {min_gb:.1f} GiB limit)! STOP and clear caches (`master.py disk-check`)."
		if free_gb < WARN_FREE_GB:
			return f"DISK WARN: {free_gb:.1f} GiB free ({pct_free:.1f}% of {total_gb:.0f} GiB; stop threshold {min_gb:.1f} GiB)."
		return f"disk: {free_gb:.1f} GiB free ({pct_free:.1f}% of {total_gb:.0f} GiB; stop threshold {min_gb:.1f} GiB)"

	def check_hook(tool, tool_input, data):
		"""Return a deny verdict while free space is below the minimum, except for a pure cleanup command; otherwise None."""
		free_gb, _ = _free_gib(root)
		if free_gb >= min_gb:
			return None
		if tool == "Bash":
			cmd = (tool_input or {}).get("command") or ""
			if _is_cleanup_command(cmd):
				return None
		return (
			"deny",
			f"DISK SPACE STOP: only {free_gb:.2f} GiB free (< {min_gb:.1f} GiB minimum). "
			f"Stop work until space is freed. {_cleanup_hints()}",
		)

	def disk_check_cmd(args):
		"""Print free space and its state; with `--details` (or `-v`, or when space is low) also cache sizes and Docker usage."""
		free_gb, total_gb = _free_gib(root)
		state = "CRITICAL (< stop limit)" if free_gb < min_gb else ("WARN" if free_gb < WARN_FREE_GB else "OK")
		print(f"Disk space [{state}]: {free_gb:.2f} GiB free / {total_gb:.1f} GiB total (stop threshold: {min_gb:.1f} GiB)")
		want_details = ("--details" in (args or [])) or ("-v" in (args or [])) or (free_gb < WARN_FREE_GB)
		if not want_details:
			print("(fast mode; pass `--details` for per-directory `du` and `docker system df` breakdown)")
			return
		from concurrent.futures import ThreadPoolExecutor
		candidates = []
		for item in paths:
			if isinstance(item, (list, tuple)) and len(item) == 2:
				p = os.path.expanduser(str(item[1]))
				candidates.append((str(item[0]), p if os.path.isabs(p) else os.path.join(root, p)))
		print("\nCache / build sizes:")
		with ThreadPoolExecutor(max_workers=4) as ex:
			sizes = list(ex.map(lambda c: _dir_size_human(c[1]), candidates))
		for (label, path), sz in zip(candidates, sizes):
			if sz:
				print(f"  {sz:>8s}  {label:28s} {path}")
		try:
			p = subprocess.run(["docker", "system", "df"], capture_output=True, text=True, timeout=3)
			if p.returncode == 0 and p.stdout.strip():
				print("\nDocker disk usage (`docker system df`):")
				for line in p.stdout.strip().splitlines():
					print("  " + line)
		except Exception:
			pass
		print("\n" + _cleanup_hints())

	def pitfall(_job, _model, _board):
		"""Return the brief line that asks agents to watch the free disk space."""
		return f"Monitor available disk space; STOP if < {min_gb:.0f} GiB free and suggest cache cleanup (`python3 -I session-master-kit/master.py disk-check`)."

	api.hook_check(check_hook)
	api.on_claim(status_line)
	api.on_status(status_line)
	api.brief_pitfalls(pitfall)
	api.command("disk-check", disk_check_cmd, help="show free disk space and cache cleanup candidates")
