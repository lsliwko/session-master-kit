#!/usr/bin/env python3
"""Read-only GitHub Actions results of a repository.

ci-logs.py run RUN_ID               jobs and durations of one run, then the logs of its failed jobs with failure excerpts
ci-logs.py history [N]              the last N (default 30) runs of the branch: per failed job the failing tests or errors
ci-logs.py wait SHA [--minutes 30]  wait until every run of a commit has ended; exit 0 only when all succeeded
Repository: --repo OWNER/NAME, else the setting "ci_repo". Token: GH_TOKEN or GITHUB_TOKEN of the environment (reading the logs
needs one, the run list of a public repository does not); it is never printed or stored. Logs are saved in <state folder>/ci-logs/."""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = os.path.dirname(KIT)
API = "https://api.github.com"
FAIL_RE = re.compile(r"(^(FAIL|ERROR): test_\w+.*|Traceback \(most recent call last\)|AssertionError.*|\w+Error: .*|TimeoutExpired.*"
                     r"|Timeout.*|FAILED.*|##\[error\].*|::error.*|Ran \d+ tests.*|^FAILED \(.*)")


class Failed(Exception):
	"""A request that could not be answered; its text is the message for the user."""


class NoForward(urllib.request.HTTPRedirectHandler):
	"""Log downloads redirect to another host, which must not get the token."""

	def redirect_request(self, req, fp, code, msg, headers, newurl):
		"""The redirected request, without the token when the host differs."""
		new = super().redirect_request(req, fp, code, msg, headers, newurl)
		if new is not None and urllib.parse.urlsplit(newurl)[:2] != urllib.parse.urlsplit(req.full_url)[:2]:
			new.remove_header("Authorization")
		return new


def settings():
	"""(settings of the project, folder for the logs)."""
	sys.dont_write_bytecode = True
	if KIT not in sys.path:
		sys.path.insert(0, KIT)
	import kit_loader
	kit_loader.install()
	kit_loader.providers(KIT)
	from smk.providers import environment  # noqa: F401  (names the hosts' folder variables)
	from smk.project import config, folders
	cfg = config.load_config(PROJECT, KIT)
	return cfg, os.path.join(folders.state_dir(PROJECT, cfg), "ci-logs")


class Repo:
	"""One repository on one API address."""

	def __init__(self, api, name, out):
		"""API address, OWNER/NAME and the log folder."""
		self.base = "%s/repos/%s/actions" % (api.rstrip("/"), name)
		self.out = out
		self.token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""

	def get(self, path):
		"""Text of the answer to PATH."""
		headers = {"Accept": "application/vnd.github+json", "User-Agent": "ci-logs"}
		if self.token:
			headers["Authorization"] = "Bearer " + self.token
		try:
			with urllib.request.build_opener(NoForward).open(urllib.request.Request(self.base + path, headers=headers), timeout=120) as r:
				return r.read().decode("utf-8", "replace")
		except urllib.error.HTTPError as e:
			hint = "" if self.token or e.code not in (401, 403, 404) else " (set GH_TOKEN or GITHUB_TOKEN)"
			raise Failed("GitHub answered %d for %s%s" % (e.code, self.base + path, hint))
		except (urllib.error.URLError, OSError) as e:
			raise Failed("no network or no certificate: %s" % getattr(e, "reason", e))

	def data(self, path):
		"""The answer to PATH as JSON."""
		try:
			d = json.loads(self.get(path))
		except ValueError:
			d = None
		if not isinstance(d, dict):
			raise Failed("not a GitHub answer: " + self.base + path)
		return d

	def jobs(self, run_id):
		"""The jobs of a run."""
		return self.data("/runs/%s/jobs?per_page=50" % run_id).get("jobs", [])

	def job_log(self, job):
		"""(saved file, text) of the log of JOB."""
		os.makedirs(self.out, exist_ok=True)
		path = os.path.join(self.out, "%d-%d.txt" % (int(job["run_id"]), int(job["id"])))
		if not os.path.exists(path):
			text = self.get("/jobs/%d/logs" % int(job["id"]))
			with open(path, "w", encoding="utf-8") as f:
				f.write(text)
		with open(path, encoding="utf-8") as f:
			return path, f.read()


def excerpts(text, limit=40):
	"""The lines of a log that name a failure."""
	lines = [re.sub(r"^\S+Z ", "", x) for x in text.splitlines()]
	return ["%5d  %s" % (i + 1, x[:220]) for i, x in enumerate(lines) if FAIL_RE.search(x)][:limit]


def failing_tests(text):
	"""Names of the failing unittest cases in a log."""
	names = set()
	for x in text.splitlines():
		m = re.search(r"(FAIL|ERROR): (test_\w+) \(([\w.]+)\)", x)
		if m:
			names.add("%s %s.%s" % (m.group(1), m.group(3), m.group(2)))
		m = re.search(r"(test_\w+) \(([\w.]+)\)[^\n]*\.\.\. (FAIL|ERROR)", x)
		if m:
			names.add("%s %s.%s" % (m.group(3), m.group(2), m.group(1)))
		m = re.search(r"File \"[^\"]*(test[-_][\w-]+\.py)\", line (\d+), in (test_\w+)", x)
		if m:
			names.add("at %s:%s %s" % (m.group(1), m.group(2), m.group(3)))
	return sorted(names)


def state(item):
	"""The conclusion of a run, job or step, or its status while it has none."""
	return item.get("conclusion") or item.get("status") or "unknown"


def duration(item):
	"""MmSSs between start and end, "" when unknown."""
	a, b = item.get("started_at"), item.get("completed_at")
	if not a or not b:
		return ""
	fmt = "%Y-%m-%dT%H:%M:%SZ"
	secs = int((datetime.datetime.strptime(b, fmt) - datetime.datetime.strptime(a, fmt)).total_seconds())
	return "%dm%02ds" % (secs // 60, secs % 60)


def failed_steps(job):
	"""Names of the failed steps."""
	return ", ".join(s["name"] for s in job.get("steps", []) if s.get("conclusion") == "failure")


def print_job_states(jobs, indent="    "):
	"""One line per job: state, duration and the step in progress or failed."""
	for j in jobs:
		cur = [s["name"] for s in j.get("steps", []) if s.get("conclusion") == "failure" or s.get("status") == "in_progress"]
		print("%sjob %s | %s | %s%s" % (indent, j["name"], state(j), duration(j) or "-", (" | step " + ", ".join(cur)) if cur else ""))


def cmd_run(repo, run_id):
	"""One run with the logs of its failed jobs."""
	jobs = repo.jobs(run_id)
	print_job_states(jobs, "")
	for j in jobs:
		if j.get("conclusion") != "failure":
			continue
		path, text = repo.job_log(j)
		print("== job %s | %s | failed step: %s | log %s" % (j["id"], j["name"], failed_steps(j), path))
		for t in failing_tests(text):
			print("   TEST", t)
		for e in excerpts(text):
			print("  ", e)
	return 0


def cmd_history(repo, branch, count):
	"""The last runs of BRANCH."""
	for r in repo.data("/runs?branch=%s&per_page=%d" % (urllib.parse.quote(branch), count)).get("workflow_runs", []):
		print("%s %s %-11s %s %s" % (r["id"], r["created_at"], state(r), r["head_sha"][:7], r["display_title"][:50]))
		if not r.get("conclusion"):
			print_job_states(repo.jobs(r["id"]))
			continue
		if r["conclusion"] != "failure":
			continue
		for j in repo.jobs(r["id"]):
			if j.get("conclusion") != "failure":
				continue
			try:
				text = repo.job_log(j)[1]
				tests = failing_tests(text) or ["(no test name found; last excerpt: %s)" % (excerpts(text) or ["-"])[-1].strip()]
			except Failed as e:
				tests = ["(log unavailable: %s)" % e]
			print("    job %s | step %s" % (j["name"], failed_steps(j)))
			for t in tests:
				print("      ", t)
	return 0


def cmd_wait(repo, sha, minutes, every):
	"""Wait for the runs of the commit SHA (the full 40 characters, as the API filters by them)."""
	end = time.monotonic() + minutes * 60
	while True:
		runs = repo.data("/runs?head_sha=%s&per_page=50" % sha).get("workflow_runs", [])
		line = " ".join("%s:%s:%s" % (r.get("run_number"), r.get("status"), r.get("conclusion")) for r in runs)
		print("%s %s" % (time.strftime("%H:%M:%S"), line or "no run yet"), flush=True)
		if runs and all(r.get("status") == "completed" for r in runs):
			print("RESULT " + line)
			return 0 if all(r.get("conclusion") in ("success", "skipped", "neutral") for r in runs) else 1
		if time.monotonic() >= end:
			print("RESULT timeout")
			return 1
		time.sleep(max(0.0, min(every, end - time.monotonic())))


def main():
	"""Run one mode."""
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	common = argparse.ArgumentParser(add_help=False)
	common.add_argument("--repo", help="OWNER/NAME (default: the setting ci_repo)")
	common.add_argument("--api", default=API, help="API address of a GitHub server (default: %(default)s)")
	sub = ap.add_subparsers(dest="mode", required=True)
	sub.add_parser("run", parents=[common], help="one run").add_argument("run_id", type=int)
	p = sub.add_parser("history", parents=[common], help="last runs")
	p.add_argument("count", nargs="?", type=int, default=30)
	p.add_argument("--branch", default="main")
	p = sub.add_parser("wait", parents=[common], help="wait for the runs of a commit")
	p.add_argument("sha")
	p.add_argument("--minutes", type=float, default=30)
	p.add_argument("--every", type=float, default=30, help="seconds between two looks (at least 1)")
	o = ap.parse_args()
	cfg, out = settings()
	name = str(o.repo or cfg.get("ci_repo") or "")
	if not re.fullmatch(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9_.-]+", name):
		ap.error('name the repository: --repo OWNER/NAME or the setting "ci_repo"')
	url = urllib.parse.urlsplit(o.api)
	if not (url.scheme == "https" or url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1")):
		ap.error("--api is an https address")
	if o.mode == "wait" and not re.fullmatch(r"[0-9a-f]{40}", o.sha):
		ap.error("SHA is the full commit id (40 characters)")
	repo = Repo(o.api, name, out)
	try:
		if o.mode == "run":
			return cmd_run(repo, o.run_id)
		if o.mode == "history":
			return cmd_history(repo, o.branch, max(1, min(o.count, 100)))
		return cmd_wait(repo, o.sha, o.minutes, max(1.0, o.every))
	except Failed as e:
		print("ci-logs: %s" % e, file=sys.stderr)
		return 2


if __name__ == "__main__":
	sys.exit(main())
