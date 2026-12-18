"""Inspect a GitHub Actions run or saved jobs JSON and a local log archive."""
import argparse
from collections import Counter
import io
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
import zipfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "session-master-kit"))
from smk.base import platform_compat as pc  # noqa: E402
sys.path.pop(0)

LIMIT = 32 * 1024 * 1024
SIGNATURE = re.compile(r"(?<!\w)(?:FAIL(?:ED)?|ERROR|[A-Za-z]+(?:Error|Exception)|timed out|timeout)(?!\w)", re.I)


def read(stream):
	"""Limit both downloaded and saved inputs."""
	data = stream.read(LIMIT + 1)
	if len(data) > LIMIT:
		raise ValueError("input exceeds 32 MiB")
	return data


def fetch(url, token, archive=False):
	"""Credentials stay on the API request. Follow one HTTPS log redirect without headers."""
	headers = {"User-Agent": "session-master-kit"}
	if token:
		headers["Authorization"] = "Bearer " + token
	try:
		with pc.urlopen_https(url, timeout=15, headers=headers) as response:
			return read(response)
	except HTTPError as exc:
		location = exc.headers.get("Location", "")
		if not archive or exc.code != 302 or urlsplit(location).scheme != "https":
			raise
	with pc.urlopen_https(location, timeout=15, headers={"User-Agent": headers["User-Agent"]}) as response:
		return read(response)


def hosted(repo, run, polls, token, logs):
	"""Poll a single explicit run, then read the latest jobs with bounded pagination."""
	if not re.fullmatch(r"[\w-]+/[\w.-]+", repo, re.ASCII) or repo.split("/")[1] in (".", "..") or run < 1:
		raise ValueError("expected OWNER/REPO and a positive run ID")
	url = f"https://api.github.com/repos/{repo}/actions/runs/{run}"
	for attempt in range(polls):
		if attempt:
			time.sleep(10)
		info = json.loads(fetch(url, token))
		if info["status"] == "completed":
			break
	jobs = []
	for page in range(1, 11):
		data = json.loads(fetch(f"{url}/jobs?per_page=100&page={page}", token))
		jobs.extend(data["jobs"])
		if page == 1:
			info["total_count"] = data["total_count"]
		if data["total_count"] != info["total_count"] or len(jobs) > info["total_count"]:
			raise ValueError("job count changed during pagination")
		if len(jobs) == info["total_count"]:
			break
	else:
		raise ValueError("job list incomplete after ten pages")
	info["jobs"] = jobs
	archive = fetch(url + "/logs", token, archive=True) if logs and info["status"] == "completed" else None
	return info, archive


def signatures(data):
	"""Count error classes per log without extracting files or echoing log messages."""
	counts = Counter()
	with zipfile.ZipFile(io.BytesIO(data)) as archive:
		files = [f for f in archive.infolist() if f.filename.endswith(".txt")]
		# Prefer combined job logs to avoid counting steps twice.
		files = [f for f in files if "/" not in f.filename] or files
		if len(files) > 2000 or sum(f.file_size for f in files) > LIMIT:
			raise ValueError("too many or oversized logs")
		for file in files:
			for line in archive.read(file).decode("utf-8", "replace").splitlines():
				match = SIGNATURE.search(re.sub(r"\b0 (?:FAIL(?:ED)?|ERROR)\b", "", line[:4096], flags=re.I))
				if match:
					key = match[0].lower()
					counts[key if key in ("fail", "failed", "error", "timed out", "timeout", "assertionerror",
					                      "valueerror", "typeerror", "oserror", "timeouterror") else "other exception"] += 1
	return counts


def label(item):
	"""Restrict terminal output to one printable line per name."""
	return "".join(c for c in str(item["name"]) if c.isprintable())[:120]


def summarize(info, archive=None):
	"""Return 0 for success, 1 for failure and 2 for incomplete results."""
	jobs = info["jobs"]
	if not jobs or len(jobs) != info.get("total_count", len(jobs)):
		raise ValueError("empty or incomplete jobs list")
	ids = [job["id"] for job in jobs if "id" in job]
	if len(ids) != len(set(ids)):
		raise ValueError("duplicate job IDs")
	status = Counter()
	for job in jobs:
		state = job.get("conclusion") or "pending"
		outcome = "PASS" if state == "success" else "SKIP" if state in ("skipped", "neutral") else "PENDING" if state == "pending" else "FAIL"
		status[outcome] += 1
		print(outcome, label(job))
		for step in job.get("steps", []):
			if step.get("conclusion") in ("failure", "timed_out", "cancelled"):
				print("  failed step", label(step))
	print(" ".join(f"{status[s]} {s}" for s in ("PASS", "FAIL", "SKIP", "PENDING")))
	if archive is not None:
		for key, count in signatures(archive).most_common():
			print("log matches", count, key)
	if status["FAIL"] or info.get("conclusion") not in (None, "success", "neutral", "skipped"):
		return 1
	return 2 if status["PENDING"] or info.get("status", "completed") != "completed" or not status["PASS"] else 0


def main():
	"""Require explicit selection for all network reads and credentials."""
	parser = argparse.ArgumentParser(description=__doc__)
	group = parser.add_mutually_exclusive_group(required=True)
	group.add_argument("--jobs", type=Path)
	group.add_argument("--repo")
	parser.add_argument("--run", type=int)
	parser.add_argument("--polls", type=int, choices=range(1, 31), default=1, metavar="1..30")
	parser.add_argument("--token-env")
	parser.add_argument("--logs", type=Path)
	parser.add_argument("--fetch-logs", action="store_true")
	args = parser.parse_args()
	try:
		if args.repo:
			if not args.run or args.logs:
				parser.error("--repo requires --run and accepts --fetch-logs")
			token = os.environ.get(args.token_env) if args.token_env else None
			if args.token_env and not token:
				print("SKIP token environment variable unset")
				return 0
			info, archive = hosted(args.repo, args.run, args.polls, token, args.fetch_logs)
		else:
			if args.run is not None or args.fetch_logs or args.token_env or args.polls != 1:
				parser.error("hosted options require --repo")
			with args.jobs.open("rb") as stream:
				info = json.loads(read(stream))
			archive = None
			if args.logs:
				with args.logs.open("rb") as stream:
					archive = read(stream)
		return summarize(info, archive)
	except HTTPError as exc:
		parser.error("HTTP %d" % exc.code)
	except (ValueError, OSError, KeyError, TypeError, AttributeError, RuntimeError, zipfile.BadZipFile) as exc:
		parser.error("cannot read CI results (%s)" % type(exc).__name__)


if __name__ == "__main__":
	sys.exit(main())
