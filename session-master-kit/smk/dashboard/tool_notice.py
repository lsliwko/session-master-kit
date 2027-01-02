"""Hints of the Context window panel for optional developer tools that are not found, and their Apply button.
The commands come from the fixed tables here; the page sends only a tool name and the token of the preview.
Linux commands need sudo: they are shown, never run."""
import hashlib
import os
import shutil
import subprocess
import threading
import time

from smk.base import platform_compat
from smk.dashboard import shared

PLATFORM = platform_compat.PLATFORM	# tests replace it
TTL = 600	# seconds a search for the tools is kept
LIMIT = 600	# seconds one install may take
_OUTPUT = 4000	# characters of install output that are kept

# command that is looked for -> what it is good for, project page, winget package id
TOOLS = {
	"rg": ("ripgrep: fast text search in a project tree that skips ignored files.", "https://github.com/BurntSushi/ripgrep",
	       "BurntSushi.ripgrep.MSVC"),
	"ugrep": ("ugrep: search inside archives and compressed files, and fuzzy search.", "https://github.com/Genivia/ugrep", "Genivia.ugrep"),
	"ast-grep": ("ast-grep: search and change code by its structure.", "https://github.com/ast-grep/ast-grep", "ast-grep.ast-grep"),
	"hyperfine": ("hyperfine: measures and compares the run times of commands.", "https://github.com/sharkdp/hyperfine", "sharkdp.hyperfine"),
	"gh": ("GitHub CLI: checks whether a repository is archived on GitHub.", "https://cli.github.com/", "GitHub.cli"),
}
_PACKAGE = {"rg": "ripgrep"}	# package name where it differs from the command
# Linux package manager -> (install command, tools it has no package for)
_LINUX = {"apt-get": ("apt-get install", ("ast-grep",)), "dnf": ("dnf install", ("ast-grep",)), "pacman": ("pacman -S", ()),
          "zypper": ("zypper install", ()), "apk": ("apk add", ())}

_lock = threading.Lock()	# the search
_running = threading.Lock()	# one install at a time
_found = {}	# "at", "key", "path", "missing"
_job = {}	# the last install: tool, command, running, exit_code, output, found


class Refused(Exception):
	"""Nothing was run; the text says why."""


def _ignored():
	"""The tools the "tool_hints" setting silences; None = no hints at all (also in tests and headless runs, by environment)."""
	block = shared.M.CONFIG.get("tool_hints")
	if block is False or os.environ.get("SMK_NO_TOOL_HINTS") == "1" or os.environ.get("CI"):
		return None
	names = block.get("ignore") if isinstance(block, dict) else None
	return frozenset(n for n in names if isinstance(n, str)) if isinstance(names, list) else frozenset()


def _search():
	"""{"path": the search PATH, "missing": the tools not found}; kept for TTL seconds."""
	with _lock:
		key = (PLATFORM, os.environ.get("PATH", ""), os.environ.get("SHELL", ""))
		if _found.get("key") != key or time.monotonic() - _found["at"] > TTL:
			more = platform_compat.winget_path() if PLATFORM == "win32" else platform_compat.login_path()
			path = os.pathsep.join(p for p in (key[1], more) if p)
			_found.update(key=key, at=time.monotonic(), path=path, missing=[n for n in TOOLS if not shutil.which(n, path=path)])
		return dict(_found)


def _command(name, path):
	"""(command text, argv to run or None) for the missing tool NAME."""
	package = _PACKAGE.get(name, name)
	if PLATFORM == "win32":
		args = ["install", "--id", TOOLS[name][2], "--exact", "--source", "winget", "--accept-package-agreements",
		        "--accept-source-agreements", "--disable-interactivity"]
		program, text = shutil.which("winget", path=path), "winget " + " ".join(args)
	elif PLATFORM == "darwin":
		args = ["install", package]
		program, text = shutil.which("brew", path=path), "brew " + " ".join(args)
	else:
		manager = next((m for m in _LINUX if shutil.which(m, path=path)), None)
		if not manager or name in _LINUX[manager][1]:
			return "", None
		return "sudo %s %s" % (_LINUX[manager][0], package), None
	return text, [program] + args if program else None


def _token(argv):
	return hashlib.sha256(repr(argv).encode()).hexdigest()


def hints():
	"""{"items": a hint per missing tool, "last": the last install or None}."""
	try:
		ignore = _ignored()
		if ignore is None:
			return {"items": [], "last": None}
		found = _search()
		items = []
		for name in found["missing"]:
			if name not in ignore:
				text, argv = _command(name, found["path"])
				items.append(dict(tool=name, text=TOOLS[name][0], command=text, apply=bool(argv), url="" if argv else TOOLS[name][1]))
		return {"items": items, "last": (dict(_job) or None) if _job.get("tool") not in ignore else None}
	except Exception:	# a hint must never break the panel
		return {"items": [], "last": None}


def _plan(name):
	"""(command text, argv, search PATH) of the hint for NAME that can be applied."""
	ignore = _ignored()
	if ignore is None or name not in TOOLS or name in ignore:
		raise Refused("There is no hint for this tool.")
	found = _search()
	text, argv = _command(name, found["path"]) if name in found["missing"] else ("", None)
	if not argv:
		raise Refused("This tool cannot be installed from here. Refresh the panel.")
	return text, argv, found["path"]


def preview(name):
	"""What Apply would run, and the token that Apply wants back."""
	text, argv, _ = _plan(name)
	return dict(tool=name, command=text, token=_token(argv))


def _run(argv, path, env=None, cwd=None):
	"""(exit code or None, the end of the output) of ARGV, stopped with its children after LIMIT seconds."""
	out, note = bytearray(), ""
	try:
		proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
		                        cwd=cwd, env=env or dict(os.environ, PATH=path), **shared.PC.group_kwargs())

		def read():
			for chunk in iter(lambda: proc.stdout.read1(65536), b""):
				out.extend(chunk)
				del out[:-_OUTPUT * 4]

		reader = threading.Thread(target=read, daemon=True)
		reader.start()
		try:
			code = proc.wait(timeout=LIMIT)
		except subprocess.TimeoutExpired:
			shared.PC.kill_tree(proc)
			note = "\nStopped: the install ran longer than %d s." % LIMIT
			code = proc.wait(timeout=10)
		reader.join(5)
	except (OSError, subprocess.SubprocessError) as ex:
		return None, (str(ex) + note).strip()
	return code, (bytes(out).decode("utf-8", "replace")[-_OUTPUT:] + note).strip()


def _install(name, argv, path):
	"""Run the install, search again and keep the result."""
	try:
		code, output = _run(argv, path)
		if code != 0:
			output = "\n".join(filter(None, (output, "Choose Ignore to hide this hint.")))
		with _lock:
			_found.clear()
		_job.update(running=False, exit_code=code, output=output, found=name not in _search()["missing"])
	finally:
		_job["running"] = False
		_running.release()


def apply(name, token):
	"""Start the install that the preview with TOKEN showed; the panel shows the result."""
	text, argv, path = _plan(name)
	if _token(argv) != token:
		raise Refused("The command changed since the preview: preview again.")
	if not _running.acquire(blocking=False):
		raise Refused("An install is already running.")
	_job.clear()
	_job.update(tool=name, command=text, running=True, exit_code=None, output="", found=False)
	threading.Thread(target=_install, args=(name, argv, path), daemon=True).start()
	return dict(message="Started: %s" % text)
