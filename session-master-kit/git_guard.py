#!/usr/bin/env python3
"""Read-only git launcher for agent jobs. This PATH guard prevents mistakes, it is not a security boundary."""
import os
import re
import shutil
import subprocess
import sys


READ_COMMANDS = frozenset("""
	status diff log show blame grep ls-files ls-tree ls-remote cat-file rev-parse rev-list merge-base describe
	shortlog check-ignore for-each-ref name-rev diff-tree diff-index version help archive
""".split())
UNSAFE_OPTIONS = ("--output", "--ext-diff", "--textconv", "--open-files-in-pager", "--exec", "--upload-pack", "--remote")
GLOBAL_FLAGS = ("--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs")
BRANCH_FLAGS = frozenset("--show-current --list --all --remotes --verbose --no-color -a -r -v -vv -av -rv -avv -rvv".split())
# options with which `apply --check` still changes nothing
APPLY_CHECKS = re.compile(r"--(check|reverse|verbose|quiet|stat|numstat|summary|recount|ignore-whitespace|ignore-space-change)|-[Rvq]|-[pC]\d+|"
                          r"--(directory|include|exclude|whitespace)=.*|--|[^-].*", re.S)
# before every git call: a repository names no file-system monitor program and no bare repository is picked up from the folder
SAFE = ("-c", "core.fsmonitor=false", "-c", "safe.bareRepository=explicit")
BRANCH_VALUES = ("--sort=", "--format=", "--color=", "--contains=", "--no-contains=", "--merged=", "--no-merged=", "--points-at=")


def allowed(args, home=False):
	"""Accept known global options and read commands only. Reject output and external program options, including abbreviations."""
	i = 0
	while i < len(args) and args[i].startswith("-"):
		arg = args[i]
		if arg in ("-C", "--git-dir", "--work-tree"):
			i += 2
		elif arg in GLOBAL_FLAGS or arg.startswith(("--git-dir=", "--work-tree=", "-C")):
			i += 1
		else:
			return arg in ("--version", "-v", "--help", "-h") and i == len(args) - 1
	if i == len(args):
		return True
	if i > len(args):
		return False
	command, rest = args[i], args[i + 1:]
	if command == "remote" and rest in (["-v"], ["--verbose"]):
		return True
	if command == "apply":
		return "--check" in rest[:(rest + ["--"]).index("--")] and all(APPLY_CHECKS.fullmatch(arg) for arg in rest)
	if home:
		if command == "remote":
			return rest in ([], ["-v"], ["--verbose"]) or rest[:1] == ["get-url"]
		if command == "config":
			return rest in (["--list"], ["-l"], ["list"]) or (
				len(rest) == 2 and rest[0] in ("get", "--get", "--get-all", "--get-regexp") and not rest[1].startswith("-"))
		if command == "worktree":
			return rest[:1] == ["list"]
		if command == "tag":
			return not rest or (rest[0] in ("--list", "-l") and all(not a.startswith("-") for a in rest[1:]))
		if command == "reflog" and (not rest or rest[0] == "show"):
			command = "log"
	if command == "branch":
		return all(arg in BRANCH_FLAGS or arg.startswith(BRANCH_VALUES) or
		           ("--list" in rest and not arg.startswith("-")) for arg in rest)
	if command == "symbolic-ref":
		return rest[-1:] == ["HEAD"] and all(arg in ("--short", "--quiet", "-q") for arg in rest[:-1])
	if command not in READ_COMMANDS and not (home and command in ("show-ref", "diff-files", "check-attr", "count-objects")):
		return False
	for arg in rest:
		if arg.startswith("--") and arg != "--":
			key = arg.split("=", 1)[0]
			if any(option.startswith(key) for option in UNSAFE_OPTIONS):
				return False
		elif arg.startswith("-"):
			if arg.startswith("-o") or (command == "archive" and "o" in arg) or (command == "grep" and "O" in arg):
				return False
	return True


def main(args):
	"""Forward approved arguments to the next git on PATH without a shell or optional index writes."""
	if not allowed(args):
		print("git: blocked for agents (read-only git only). Report the blocked command.", file=sys.stderr)
		return 1
	here = os.path.realpath(os.path.dirname(__file__))
	folders = [os.path.realpath(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p]
	rest = os.pathsep.join(p for p in folders if p != here)
	git = shutil.which("git", path=rest)
	if not git or os.path.dirname(git) not in rest.split(os.pathsep):
		print("git: no git found outside the agent guard on PATH", file=sys.stderr)
		return 127
	return subprocess.call([git, *SAFE, *args], env=dict(os.environ, PATH=rest, GIT_OPTIONAL_LOCKS="0", GIT_PAGER="cat"))


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
