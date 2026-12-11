"""Monitor available disk space; block writes/commands if < 5 GB free and suggest cache cleanup."""

import os
import re
import shutil
import subprocess

version = "1.0.0"

DEFAULT_MIN_FREE_GB = 5.0
WARN_FREE_GB = 10.0
BYTES_PER_GIB = 1024 ** 3

# Allow read-only inspection and cache-clearing commands even when disk is below threshold
_CLEANUP_ALLOW_RE = re.compile(
	r"\b(df|du|disk-check|prune|cleanup|mvn\s+clean|rm\s+-rf?\b|docker\s+system\s+df|docker\s+rmi)\b",
	re.IGNORECASE,
)


def _free_gib(path):
	usage = shutil.disk_usage(path)
	return usage.free / BYTES_PER_GIB, usage.total / BYTES_PER_GIB


def _cleanup_hints():
	return (
		"Suggested cache cleanup targets: "
		"(1) Docker: `docker system df`, `docker builder prune -af`, `docker image prune -af`; "
		"(2) Maven: `mvn clean` (repo target/), stale jars in `~/.m2/repository`; "
		"(3) Logs/temp: `~/meta-analyzer-index.log`, `status-web/meta-analyzer-index/failed-operations/`; "
		"(4) macOS/Homebrew: `brew cleanup -s`, `~/Library/Caches`. "
		"Run `python3 -I session-master-kit/master.py disk-check` to see exact sizes."
	)


def _dir_size_human(path):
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
	cfg = api.config() if hasattr(api, "config") else {}
	min_gb = float(os.environ.get("DISK_GUARD_MIN_FREE_GB") or (cfg or {}).get("min_free_gb", DEFAULT_MIN_FREE_GB))
	root = getattr(api, "project_root", None) or os.getcwd()

	def status_line():
		free_gb, total_gb = _free_gib(root)
		pct_free = (free_gb / total_gb * 100.0) if total_gb else 0.0
		if free_gb < min_gb:
			return f"DISK CRITICAL: {free_gb:.2f} GiB free (< {min_gb:.1f} GiB limit)! STOP and clear caches (`master.py disk-check`)."
		if free_gb < WARN_FREE_GB:
			return f"DISK WARN: {free_gb:.1f} GiB free ({pct_free:.1f}% of {total_gb:.0f} GiB; stop threshold {min_gb:.1f} GiB)."
		return f"disk: {free_gb:.1f} GiB free ({pct_free:.1f}% of {total_gb:.0f} GiB; stop threshold {min_gb:.1f} GiB)"

	def check_hook(tool, tool_input, data):
		free_gb, _ = _free_gib(root)
		if free_gb >= min_gb:
			return None
		if tool == "Bash":
			cmd = (tool_input or {}).get("command") or ""
			if _CLEANUP_ALLOW_RE.search(cmd):
				return None
		return (
			"deny",
			f"DISK SPACE STOP: only {free_gb:.2f} GiB free (< {min_gb:.1f} GiB minimum). "
			f"Stop work until space is freed. {_cleanup_hints()}",
		)

	def disk_check_cmd(args):
		free_gb, total_gb = _free_gib(root)
		state = "CRITICAL (< stop limit)" if free_gb < min_gb else ("WARN" if free_gb < WARN_FREE_GB else "OK")
		print(f"Disk space [{state}]: {free_gb:.2f} GiB free / {total_gb:.1f} GiB total (stop threshold: {min_gb:.1f} GiB)")
		want_details = ("--details" in (args or [])) or ("-v" in (args or [])) or (free_gb < WARN_FREE_GB)
		if not want_details:
			print("(fast mode; pass `--details` for per-directory `du` and `docker system df` breakdown)")
			return
		from concurrent.futures import ThreadPoolExecutor
		candidates = [
			("Maven local repo", os.path.expanduser("~/.m2/repository")),
			("Project target (index)", os.path.join(root, "meta-analyzer-index", "target")),
			("Project target (client)", os.path.join(root, "meta-analyzer-client", "target")),
			("Project target (scratchpad)", os.path.join(root, "meta-analyzer-scratchpad", "target")),
			("App log file", os.path.expanduser("~/meta-analyzer-index.log")),
			("Homebrew cache", os.path.expanduser("~/Library/Caches/Homebrew")),
			("Docker Desktop raw data", os.path.expanduser("~/Library/Containers/com.docker.docker/Data")),
		]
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
		return f"Monitor available disk space; STOP if < {min_gb:.0f} GiB free and suggest cache cleanup (`python3 -I session-master-kit/master.py disk-check`)."

	api.hook_check(check_hook)
	api.on_claim(status_line)
	api.on_status(status_line)
	api.brief_pitfalls(pitfall)
	api.command("disk-check", disk_check_cmd, help="show free disk space and cache cleanup candidates")
