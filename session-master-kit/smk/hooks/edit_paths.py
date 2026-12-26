"""The files that an edit call names: one reading of them for the safety checks and for the syntax check."""
import os
import re

from smk.base import platform_compat as PC


def cwd(data, repo):
	"""The folder that relative tool paths of DATA start from: the host's real working directory, anchored at REPO."""
	inp = data.get("tool_input") or {}
	folder = inp.get("workdir") or inp.get("cwd") or data.get("cwd") or os.getcwd()
	return os.path.realpath(os.path.join(repo, folder)) if isinstance(folder, str) else repo


def targets(data, repo):
	"""[(path, gone)] of the edit call DATA: its path and every file of its patch; gone = deleted, or the old place of a move."""
	inp = data.get("tool_input") or {}
	path = inp.get("file_path") or inp.get("path") or inp.get("notebook_path")
	found = [[path, False]] if isinstance(path, str) and path else []
	patch = inp.get("patch") or inp.get("input") or inp.get("command")
	if isinstance(patch, str):
		for verb, name in re.findall(r"^\*\*\* (Add File|Update File|Delete File|Move to): (.+)$", patch, re.M):
			if verb == "Move to" and found:
				found[-1][1] = True
			found.append([name, verb == "Delete File"])
	base = cwd(data, repo)
	return [(os.path.join(base, PC.posix_path(name.strip())), gone) for name, gone in found]
