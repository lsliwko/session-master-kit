"""Compare the public GitHub description with the README over IPv4."""
import json
from pathlib import Path
import socket
from unittest.mock import patch
from urllib.error import HTTPError

from itlib import ROOT, Skip, wrap


def check():
	from smk.base.platform_compat import urlopen_https
	from smk.dashboard.render import REPOSITORY_URL
	resolve = socket.getaddrinfo

	def ipv4(host, port, family=0, *args, **kwargs):
		return resolve(host, port, socket.AF_INET, *args, **kwargs)

	try:
		with patch.object(socket, "getaddrinfo", ipv4), urlopen_https(REPOSITORY_URL.replace("github.com/", "api.github.com/repos/"), timeout=4,
		        headers={"User-Agent": "session-master-kit", "Accept": "application/vnd.github+json"}) as response:
			description = json.load(response)["description"]
	except HTTPError as ex:
		with ex:
			if ex.code == 429 or (ex.code == 403 and (ex.headers.get("X-RateLimit-Remaining") == "0" or ex.headers.get("Retry-After")
			                                         or b"rate limit" in ex.read(4096).lower())):
				raise Skip(f"GitHub rate limit (HTTP {ex.code})") from ex
		raise
	except OSError as ex:
		raise Skip(f"GitHub is unreachable over IPv4: {ex}") from ex
	readme = (Path(ROOT) / "README.md").read_text(encoding="utf-8")
	intro = readme.partition("</div>")[2].strip().split("\n\n", 1)[0]
	if description != intro:
		raise AssertionError(f"GitHub About {description!r} differs from README introduction {intro!r}")
	return "GitHub About matches the README introduction"


CHECKS = [("repo_about", wrap(check))]
