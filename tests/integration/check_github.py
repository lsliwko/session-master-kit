#!/usr/bin/env python3
"""GitHub: published VERSION fetch and main archive download (read-only)."""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import itlib
from itlib import Skip, TMP, STATE, KIT, ROOT, run, spawn, kill, free_port, temp_project, env_for, master_mod, modules, wrap


def _c_github_version():
	"""The published VERSION file on GitHub is fetched by the dashboard code, parses and compares with the local VERSION."""
	proj = temp_project()
	code = "import sys;sys.path.insert(0,%r);import dashboard as D;" % os.path.join(proj, "session-master-kit") + "print(D._fetch_kit_version());print(D._KIT_FETCH_ERROR[0]);print(D._view.REPOSITORY_URL)"
	rc, out = run([sys.executable, "-I", "-c", code], env=env_for(proj), cwd=os.path.join(proj, "session-master-kit"), timeout=300)
	lines = out.strip().splitlines()
	assert rc == 0 and len(lines) >= 3, "dashboard import failed: " + out[-300:]
	latest, err, url = lines[-3], lines[-2], lines[-1]
	import re
	assert re.fullmatch(r"\d{1,9}\.\d{1,9}\.\d{1,9}", latest), "published version %r (error %s)" % (latest, err)
	with open(os.path.join(ROOT, "VERSION"), encoding="ascii") as f:
		local = f.read().strip()
	a, b = tuple(map(int, latest.split("."))), tuple(map(int, local.split(".")))
	rel = "up to date" if a == b else ("update available" if a > b else "local is ahead (unreleased)")
	return "published %s, local %s: %s (%s)" % (latest, local, rel, url)


def _c_github_remote():
	"""The main archive of the public repository downloads over HTTPS and is a zip (read-only)."""
	proj = temp_project()
	code = "import sys;sys.path.insert(0,%r);import dashboard as D;" % os.path.join(proj, "session-master-kit") + "print(D._view.REPOSITORY_URL)"
	rc, out = run([sys.executable, "-I", "-c", code], env=env_for(proj), cwd=os.path.join(proj, "session-master-kit"))
	url = out.strip().splitlines()[-1] if rc == 0 else ""
	assert url.startswith("https://"), "no repository URL: " + out[-200:]
	import platform_compat
	with platform_compat.urlopen_https(url.rstrip("/") + "/archive/refs/heads/main.zip", timeout=40) as r:
		head = r.read(4)
	assert head[:2] == b"PK", "main archive is not a zip: %r" % head
	return "main archive downloads (%s)" % url


CHECKS = [("github_version", wrap(_c_github_version)), ("github_remote", wrap(_c_github_remote))]
